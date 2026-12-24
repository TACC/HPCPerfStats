# HPCPerfStats monitor

`hpcperfstatsd` is the node daemon of HPCPerfStats: it collects host, network, file-system, GPU and CPU-counter metrics on each compute node and sends them as UTF-8 text payloads to a broker over RabbitMQ.
This page is for node operators first (install the RPM), then monitor developers (build, test and where every monitor doc lives).

## Install the RPM

Install an `hpcperfstatsd` RPM built for your cluster: your site's build, or one you make with [Build the RPM](docs/how-to/build-the-rpm.md).
The RPM installs the daemon `/usr/sbin/hpcperfstatsd`, its conf `/etc/hpcperfstats/hpcperfstats.conf` and the systemd unit `hpcperfstats.service`.

To install it on a node:

1. Install the package as root; its `%post` enables and starts the service:

   ```bash
   sudo dnf install ./hpcperfstatsd-<VERSION>-<RELEASE>.<ARCH>.rpm
   ```

   `<VERSION>-<RELEASE>.<ARCH>` is the file name the build printed, for example `3.1-1.el9.x86_64`.

2. Unless the RPM was built with your site conf, set `server`, `queue`, `port`, `user` and `password` in `/etc/hpcperfstats/hpcperfstats.conf` (mode `0600`; [the keys](docs/how-to/build-the-rpm.md#set-the-site-conf)).
   `cpu_counter_mode` (default `auto`; the aarch64 RPM ships `full`) picks the core PMU event set on x86 and Grace; [choose the CPU counter mode](docs/how-to/build-the-rpm.md#choose-the-cpu-counter-mode) weighs `reduced` against `full`.

3. Restart the service so it reads the conf:

   ```bash
   sudo systemctl restart hpcperfstats
   ```

4. Check that it runs and publishes:

   ```bash
   systemctl status hpcperfstats --no-pager
   journalctl -u hpcperfstats --since -15min \
     | grep -E 'abled types|RMQ .* failed'
   ```

   The unit is active, `Enabled types` lists the collectors, and no `RMQ connect/attach failed`, `RMQ queue declare/bind failed` or `RMQ publish failed` line follows.
   The daemon publishes its schema at start and its samples every `send_freq` (300 s by default).
   On the HPCPerfStats host, `podman-compose -p hpcperfstats exec rabbitmq rabbitmqctl list_queues name messages consumers` shows your `queue`.

The unit is `hpcperfstats`, not `hpcperfstatsd`, which is the package and binary name.
To roll a new RPM out to a whole cluster (consumer order, conf upgrades, switching a collector off), see [Deploy to nodes](docs/how-to/build-the-rpm.md#deploy-to-nodes); the site-wide install, including the scheduler prolog, is the [install tutorial](../docs/tutorials/install-hpcperfstats.md).

## Operate the daemon

### Unsent samples and the spool

RAM holds about two send intervals of samples (`2 * ceil(send_freq / sample_freq) + 4` entries, 24 with the default conf).
While the broker refuses sends, each sample past that window moves from RAM to the disk spool, so a long outage grows the spool, not the daemon.

- The spool lives in the dump directory: `-t <DIR>` (`--tmp`), default `/var/lib/hpcperfstats/dump`, mode `0700`.
- It holds segments `spool-<SEQ>.sfs` (16-digit sequence; 64 records or 8 MiB each) and `spool.cursor`, which names the next unsent record.
- It keeps `buffer_hours` of unsent samples (default 48, `ceil(buffer_hours * 3600 / sample_freq)` records, or the `-b <RECORDS>` count when given) and at most 2 GiB; past that the oldest segment is dropped and counted.
- Dump files `YYYY-MM-DD.sf` left by older builds are adopted at start and drained before any segment; each is deleted once fully sent.
- A healthy broker keeps the spool empty and the daemon does no spool I/O.

When the broker returns, each send tick sends cached samples oldest first within the per-tick resend budget: the spool drains first, then the RAM window (including any new `$` schema).
A clean shutdown appends the RAM ring to the spool and syncs it to disk.
After a restart the daemon resumes at `spool.cursor`; a missing or corrupt cursor resends from the start of the oldest file (logged once).
On `SIGHUP` the daemon reopens the spool only when the dump directory or the record cap changed; the files and the cursor are kept.

If a spool write fails (disk full, I/O error, permissions), the daemon logs it once, keeps samples in RAM capped at 6 h of samples (oldest overwritten), and retries the spool every 600 s.

### Hourly status line

Release builds log one `hourly status:` line to the journal.
Its spool tokens are:

| Token             | Meaning                                                                                                                                                               |
| ----------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `spooled=`        | Unsent records on disk                                                                                                                                                |
| `spool_bytes=`    | Bytes of segment and adopted dump files                                                                                                                               |
| `spool_dropped=`  | Unsent records dropped by the `buffer_hours` cap or 2 GiB guard                                                                                                       |
| `spool_fallback=` | `1` while spool writes fail and samples stay in RAM                                                                                                                   |
| `spool_bad=`      | Malformed records skipped while reading the spool                                                                                                                     |
| `spool_left_s=`   | Spool headroom in seconds (`left_s` of the last `%spool` line); computed at the last send round, so up to one send interval old, more while the broker is unreachable |

`buffered=<N>/<WINDOW>` on the same line is the RAM ring depth against the RAM window.

```bash
journalctl -u hpcperfstats --since -2h | grep 'hourly status'
```

### Memory cap

`hpcperfstats.service` sets `MemoryAccounting=yes`, `MemoryHigh=256M` (reclaim pressure) and `MemoryMax=512M` (OOM kill).
On cgroup v1 hosts (RHEL/Rocky 8 default) systemd applies only `MemoryMax`, as `memory.limit_in_bytes`: the 512M OOM cap holds and `MemoryHigh` adds no reclaim pressure.
`stat -fc %T /sys/fs/cgroup` prints `tmpfs` on v1 or hybrid and `cgroup2fs` on v2.
Page cache from spool writes counts against the cap, so the spool starts writeback after each record and drops written and consumed ranges from the cache.
After an OOM kill `Restart=always` restarts the daemon; the spool survives and only the RAM window is lost.
A memory claim about the daemon (RSS or the unit's `memory.current` under an outage) needs a run of `measurement/bin/run_memory_soak.sh`, which runs a build under the same cap with a refused broker and writes `verdict.txt`.
On cgroup v1 run it as root: a `--user` scope gets no memory controller there and reports `cap_applied=no`.
For a GPU node, run a DEBUG build with `--sighup-every SEC` (periodic conf reloads), `--conf-line 'debug_fault_inject dcgm_fetch@60+30'` (re-armed on every reload), `--shm-type nvidia_gpu` (rows and sentinel rows from the DEBUG `/dev/shm` mirror, DCGM start and attach lines in `daemon.log`) and `--mem-current-max-mib N`; `run_memory_soak.sh --help` lists the criteria and an A100 example.

## Build and test

This section is for monitor developers.
The consumer contract is `HPCPerfStats/hpcperfstats/listend.py`: it expects a stable host field and `$`-prefixed rotation lines (`.claude/rules/monitor/monitor-workspace-contract.md`).
Run these from `HPCPerfStats/monitor/`.

To build and test:

1. Build the pinned static dependencies and `hpcperfstatsd`:

   ```bash
   ./scripts/build_static_bundle.sh
   ```

2. Run the tests from the configured build tree root, not from `src/` (the Automake `tests/` subdir runs from the top of the build mirror):

   ```bash
   make -C .build-static check
   ```

   `./tests/run_tests.sh` does the same and takes another build tree as its argument.

3. Optional: after a successful pass, run `make distclean` in the same build tree (`make -C .build-static distclean`).

Foreign `scripts/cross_compile_test.sh` runs only for portable or multi-arch diffs, such as DCGM GPU code or shared `perf_util` ([cross-compile](docs/how-to/cross-compile.md)); the rules `.claude/rules/monitor/monitor-static-build-verification.md`, `.claude/rules/monitor/monitor-dual-verify-cross-and-static.md` and `.claude/rules/monitor/monitor-valgrind-cpp-linter-gate.md` set which families a change needs.

### Build accelerators

When `ccache` and/or `mold` are installed and a one-line probe works, `build_static_bundle.sh` and `run_valgrind_check.sh` compile through ccache and link with mold (`-B<prefix>/libexec/mold`, which works with EL9 GCC 11 and Clang).
Release builds (`--release` or RPM) keep the system linker unless `HPC_BUNDLE_MOLD=1`; ccache stays on because its output is identical.
`HPC_BUNDLE_CCACHE=0` or `HPC_BUNDLE_MOLD=0` turns either off.
Third-party dependency builds (`--deps-only`) use neither.
The logic is `scripts/lib/build_accel.sh`, tested by `tests/test_build_accel.sh`.

### Plan-close checks

A plan that touched monitor C, tests or scripts also runs, with no git hook:

```bash
./scripts/run_valgrind_check.sh
./scripts/run_cpp_linter.sh
```

Install the clang tools into the workspace `.venv` with `pip install -r tests/requirements-cpp-linter.txt` (on TACC, load the matching Python module first).
Logs go to `test_runs/valgrind-check-*.log` and `test_runs/cpp-linter-*.log`.

### Compiler-warning gate

`scripts/run_warning_gate.sh` is a pre-commit hook in the repository `.pre-commit-config.yaml`, and you can run it by hand:

```bash
./scripts/run_warning_gate.sh
./scripts/run_warning_gate.sh --push
```

The default (pre-commit) mode builds the default x86 config of the daemon at `-O2 -Wall -Wextra -Werror`.
`--push` (pre-push) compiles three configurations with `-Wall -Wextra -Werror`:

- The default x86 config: daemon and every make-check program.
- x86 with `--enable-debug --enable-shared-node-multi-jid`: daemon and make-check programs.
- The aarch64 Grace config (arm backend, shared node, `--enable-ib-mad-dlopen`): daemon only, built with clang `--target=aarch64-linux-gnu` and `ld.lld` against the `cross_compile_test.sh` sysroot and aarch64 prefix; nothing runs.

`--push` then links each configuration at `-O0 -ffunction-sections` with `--gc-sections --print-gc-sections`.
It fails on a non-static function that is unreachable in every configuration that compiles it and not listed in `scripts/unreachable_functions.allowlist`.
A helper that only ARM, DEBUG or shared-node code calls counts as reached; the allowlist holds functions only tests call.
The gate prints allowlist entries that some configuration reaches, or that none defines, as stale: remove a name when you delete or start calling its function.

Builds live in cached `.build-warn/<VARIANT>/` trees (gitignored, never `.build-static`), rebuilt when `configure.ac`, a `Makefile.am`, the compiler, the flags or a prefix changes.
Do not run `make` there by hand: objects built without the gate's flags look up to date to it.
Vendored and prefix headers are `-isystem`.

> [!IMPORTANT]
> The gate skips (exit 0, yellow banner) on a host without Linux, gcc, autoreconf or the static prefix `.build/prefix-static`, so commits from such hosts are not warning-checked.
> Set `HPC_WARN_GATE_REQUIRE=1` to fail instead.

Without clang, `ld.lld`, the aarch64 sysroot or prefix, `--push` still runs the x86 variants and skips only the aarch64 variant and the unreachable-function check, behind the same banner.
`PREFIX`, `ARM_SYSROOT` and `ARM_PREFIX` override the paths.
The test is `tests/test_run_warning_gate.sh`.

## Directory layout

| Path                       | Purpose                                                                                                                                                                               |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `src/`                     | Production C sources and headers (`hpcperfstatsd`, collectors, schema, buffers).                                                                                                      |
| `tests/`                   | `make check` targets: C unit drivers, shell regressions, `Makefile.am`, `run_tests.sh` ([tests/README.md](tests/README.md)).                                                          |
| `measurement/`             | Node measurement kit (cadence, overhead, jitter): [measurement/RUNBOOK.md](measurement/RUNBOOK.md); the site and pipeline kit is `tests/site_measurement/`.                           |
| `scripts/`                 | Static bundle and prefix helpers (`build_static_bundle.sh`, `ensure_dotbuild_prefix_static.sh`), RPM prepare wrappers, `run_valgrind_check.sh`, `run_cpp_linter.sh`.                  |
| `site/`                    | Per-checkout RPM site overrides: untracked `hpcperfstats.site.conf` (broker, credentials) and its tracked `.example` ([build the RPM](docs/how-to/build-the-rpm.md)).                 |
| `m4/`, `configure.ac`      | Autotools.                                                                                                                                                                            |
| `docs/`                    | Monitor docs (list below).                                                                                                                                                            |
| `python/hpcperfstats_raw/` | Standard-library Python reader for raw monitor files (`python3 -m hpcperfstats_raw summary <FILE>`); tests in `python/tests/`, run by `make check` (`tests/test_raw_data_reader.sh`). |
| `README`                   | Short plain-text pointer to this page.                                                                                                                                                |

## Add code and tests

New or extracted C helpers need `make check` coverage: register the driver in `tests/Makefile.am` and keep `monitor_unit_cppflags` there aligned with the `src/Makefile.am` `hpcperfstatsd_CPPFLAGS` defines (`.claude/rules/monitor/monitor-c-new-function-unittests.md`).

When a change moves the layout, the build or test steps, a major module or consumer-visible output, update this page or the matching page below in the same change; a test-only change updates `tests/README.md` (`.claude/rules/monitor/monitor-readme-maintenance.md`).
When a change alters what the daemon prints (a line kind, banner property, mark, tier token, schema option, sentinel code, or any type, key or device format), update [docs/RAW_DATA_FORMAT.md](docs/RAW_DATA_FORMAT.md), the reader in `python/hpcperfstats_raw/`, `docs/metric_descriptions.tsv` and the generated [docs/METRICS_REFERENCE.md](docs/METRICS_REFERENCE.md) (`scripts/gen_metrics_reference.py`) together; `make check` (`tests/test_raw_data_reader.sh`) fails when they drift (`.claude/rules/monitor/monitor-raw-data-format-docs.md`).

## Documentation

How-to guides:

- [Build the RPM](docs/how-to/build-the-rpm.md): build for your cluster, site conf, fleet scripts, deploy to nodes, debug RPMs.
- [Run a correctness campaign](docs/how-to/run-correctness-campaign.md): validators, fault injection, counter checks.
- [Profile the daemon](docs/how-to/profile-the-daemon.md): syscalls and CPU hot paths.
- [Cross-compile](docs/how-to/cross-compile.md): qemu-user smoke for another CPU family.

Explanation:

- [Design](docs/explanation/design.md): shared-node collection, two-tier sampling, privilege model.
- [x86 counters and roofline](docs/explanation/x86-counters-and-roofline.md): direct perf counters and roofline peaks.

Reference:

- [Source modules](docs/reference/source-modules.md): where each collector and subsystem lives.
- [Legacy formats](docs/reference/legacy-formats.md): decoding archives written by older monitor builds.
- [Raw data format](docs/RAW_DATA_FORMAT.md): how to read the raw stats text and the Python reader.
- [Metrics reference](docs/METRICS_REFERENCE.md): every type and key the daemon can emit, generated from the `KEYS` macros.
- [C refactor checklist](docs/C_REFACTOR_CHECKLIST.md): per-file refactor procedure.
- [Tests](tests/README.md) and the [measurement runbook](measurement/RUNBOOK.md).

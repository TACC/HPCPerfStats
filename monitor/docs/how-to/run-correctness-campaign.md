# Run the monitor correctness campaign

This page shows monitor developers and node operators how to prove, on a real compute node, that a DEBUG build of `hpcperfstatsd` emits correct messages and counters.
Use it when you validate a new build on each CPU class (Intel skx / icx / spr / spr-max / pvc-host / h100-host, AMD Milan / Genoa / Turin, Grace GB200 / GH200) or check one collector after a change.

## Prerequisites

- A DEBUG build: the debug RPM (`./scripts/prepare_rpmbuild_dirs.sh --debug-build`, see [Build the RPM](build-the-rpm.md)) or `./scripts/build_static_bundle.sh --enable-debug`.
  Only DEBUG builds write the `/dev/shm/hpcperfstatsd-debug` mirror (`schema`, `fast`, `full`) that every check reads.
- Root on an otherwise idle compute node, and the monitor checkout on that node.
- A C compiler with OpenMP for the canary loads (`module load gcc` on TACC when `cc` lacks it).
- The repo `.venv` for the Python validators.

The wire format the checks validate (line kinds, the value sentinel catalog, tier markers) is in [RAW_DATA_FORMAT.md](../RAW_DATA_FORMAT.md).

## Run the per-node campaign

`./scripts/rpm_debug_shm_verify.sh` is the one command of the campaign.
It runs, in order: optional build, install and soak of the DEBUG RPM (`preflight`), validation of the `/dev/shm` messages, the read-only node checks and the kernel multiplexing timer check, the counter-accuracy layer, the wired canary checks, the DRAM oracle and the contention check, and last the live fault injection, which restarts the daemon.
Nothing reads the terminal, every wait and external command is bounded, and loads stop on every exit including Ctrl-C.

To run it on one node:

1. From `HPCPerfStats/monitor/`, as root, build the debug RPM and run the verify in one line (`prepare_rpmbuild_dirs.sh --debug-build` prints it):

   ```bash
   rpmbuild -ba ... hpc_debug_build 1 ... \
     && ./scripts/rpm_debug_shm_verify.sh
   ```

   Or let the script build: `RPM_BUILD=1 ./scripts/rpm_debug_shm_verify.sh`.
   No exports are needed.

2. Optional: to re-validate an installed build only, run `SKIP_INSTALL=1 ./scripts/rpm_debug_shm_verify.sh`.

3. Read the result: the run exits non-zero when any check FAILed, and writes the campaign JSON (see [Read the campaign summary JSON](#read-the-campaign-summary-json)).

The soak after install runs about one `full` interval of `stress-ng --cpu 0`, then waits about `sample_freq_slow` for a second full snapshot.
The debug RPM installs `sample_freq 30` and `sample_freq_slow 60` in `/etc/hpcperfstats/hpcperfstats.conf`; the validator derives its cross-sample wait bounds from that file.
The conf is `%config(noreplace)`: an edited conf already on the node stays (rpm writes `.rpmnew`) and sets the cadence and `cpu_counter_mode` of the run.
`PACKAGED_CONF=1` installs the RPM's own conf over `HPCPERFSTATS_CONF` (mode 600, its directory created first) before `rpm -Uvh`; the campaign visits use it for the debug RPM and for the release RPM they keep on the node.
`WAIT_SHM_SECONDS` (default 300) bounds the wait for the mirror files.
`systemctl start` and `restart` return before the new daemon removes the previous daemon's `fast` and `full` (the unit is `Type=simple`).
So every step that starts or restarts the daemon (the install, the `perf_raw_flops` stop and start, `mux_timer`, `pmu_contention`, the fault injection's restore, the second mode pass) waits for a mirror whose header is later than the one present right after the restart; the first collect after a start writes `full`.

### Before handing out a pin

A campaign pin (`HPCS_COMMIT`) goes to node operators only after `scripts/campaign_pin_gate.sh` passed on the dev host on that exact commit.
A green `make check` does not prove that the node's `make dist` and `rpmbuild` work.

To gate a pin:

1. From `HPCPerfStats/monitor/` on the dev host (no root), run the gate for the commit and the cluster the node blocks are for (`stampede3`, `ls6`, `vista` or `horizon`):

   ```bash
   ./scripts/campaign_pin_gate.sh --commit <SHA> stampede3
   ```

2. Wait for the last line, `PIN GATE PASS <SHA>`, and record it with its log directory (`test_runs/pin_gate/<SHA12>_<CLUSTER>_<UTC>/`) in the campaign plan next to the pin.

3. On `PIN GATE FAIL: <STEP>`, read that step's log in the same directory, fix the cause, commit, and gate the new commit.
   Never hand out a pin whose gate failed; every new pin needs its own PASS line.

The gate exports the commit's `monitor/` tree with `git archive` into the log directory, so uncommitted edits and the checkout's fleet markers play no part, and removes the tree on every exit.
On that tree it fails on a committed `scripts/fleet/*.force`, runs `bash -n`, `shellcheck` and the usage smoke of the campaign scripts and of the sentinel job `measurement/bin/contention_sentinel_job.sh` (`--help`), then the cluster's prepare with `--debug-build` (autoreconf, configure, `make dist` with the embedded static prefix) and a site conf whose server is `pin-gate.invalid`.
It builds the debug RPM (`hpc_debug_build 1`) and the release RPM with `--define "hpc_release <REL>"`, `<REL>` being the default `HPCS_RELEASE` of `campaign_joint_node.sh` at that commit (`--release <REL>` overrides it, `--release ""` builds the spec Release).
Each RPM must list the daemon, the conf, `/etc/sysconfig/hpcperfstatsd` and the unit, carry that Release, and give `./etc/hpcperfstats/hpcperfstats.conf` to `rpm2cpio | cpio` (what `PACKAGED_CONF=1` reads) with the site server in it.
The debug conf must have the debug cadence and the `debug-verify` capabilities stash must say `debug`; the release `build-info` capabilities must say not debug and name the host's CPU backend.
The dependencies build from the pinned tarballs in `<workspace_root>/.build/src-static` (`--src-cache <DIR>`, passed on as `HPC_BUNDLE_SRC_CACHE`), with no download: a tarball missing there, or a commit whose `build_static_bundle.sh` predates `HPC_BUNDLE_SRC_CACHE`, fails the gate.
The RPMs are built for the dev host's arch; for an aarch64 cluster (`vista`, `horizon`) the gate prints a NOTE, and `cross_compile_test.sh` covers the aarch64 compile.
Tests: `tests/test_campaign_pin_gate.py`, `tests/test_build_static_bundle_src_cache.sh`.

### Roll out a wave canary first

The first node of a wave is the canary: hand out only its block.
Hand out the other nodes' blocks after the canary built and installed the debug RPM and passed pass 1, which its correctness log shows as `== prep rc=0` and `== verify rc=0`.
On the canary, from `HPCPerfStats/monitor/` (replace `<NODE>` with its short host name):

```bash
grep -E '^== (prep|verify) rc=' \
  ../test_runs/joint/<NODE>/correctness.log
```

A failure on the canary stops the wave: no other block goes out until a fixed pin passed the gate and a new canary passed its prep and pass 1.

### Run it on a campaign node

`scripts/campaign_verify_node.sh <PROFILE>` (root, any cwd) wraps the campaign for the node profiles it defines, so nobody pastes a multi-KB block: pastes over 4 KB lose lines on cluster nodes.
The profiles are examples of fleet builds: `ls6` (Lonestar6), `stampede3` (Stampede3), `vista` (Vista Grace nodes, no fleet build) and `gb200` (Horizon GB200 nodes).
On another cluster, run `rpm_debug_shm_verify.sh` directly or add a profile to the script.

It does these steps:

1. Writes `site/hpcperfstats.site.conf` from the packaged conf when missing (key names printed, never values).
2. Removes the other clusters' fleet markers, resets the packaged conf and spec, and runs `git pull --ff-only`, or with `HPCS_COMMIT=<SHA>` fetches and checks out that commit (detached) and stops before the build unless `HEAD` then matches it.
3. Checks the checkout gates, then runs the debug RPM build and `rpm_debug_shm_verify.sh` (logs in `/tmp/hps-cc-<host>/`, reports in `../test_runs/monitor/`).
   On x86_64 this verify runs with the packaged `cpu_counter_mode auto`, and an `== auto mode: <EFFECTIVE> <REQUESTED> rotated <G> (mux ... ms, tick ... ms)` line shows what the daemon resolved it to (the `$cpu_counter_mode` banner in the debug shm schema).
   Any mode other than `reduced auto` fails the run: `auto` picks `reduced` only while the `cpu` PMU mux interval is at the kernel default (one timer tick).
4. With `CPU_COUNTER_MODE` naming the arch's other mode, after a passing verify: appends `cpu_counter_mode <MODE>` to the installed conf, restarts the daemon, runs `rpm_debug_shm_verify.sh` again with `SKIP_INSTALL=1` (reports in `../test_runs/monitor/cpu_counter_mode_<MODE>/`), then restores the conf on every exit path and restarts the daemon.
   The other mode is `full` on x86_64 (the packaged conf says `auto`) and `reduced` on aarch64 (the packaged conf says `full`); `CPU_COUNTER_MODE=other` picks it, and any other value prints a skip line.
5. Runs the GPU step the node has: four `dcgmproftester` loads when `nvidia-smi -L` lists a GPU, or an idle and a stressed `intel_gpu` snapshot around `xpumcli diag -d 0 --stress --stresstime 1` when `xpumcli discovery` lists a device.

On `ls6`, a Genoa node (`lscpu` `EPYC 9xxx`) needs the Genoa `amd_umc` commit.
`gb200` needs the CC 10.0 peak row, turns the four standalone checks off, runs one tensor load (1004), and then the second mode pass with the same checks off.
Its last step erases the debug RPM after an `== erasing debug RPM` line when every step returned 0; otherwise an `== KEEP debug RPM: ...` line names the step rc values (`mode2=` is the second mode pass) and the debug RPM stays.
It removes no conf, no spool and nothing else of ours on any path; what follows the erase is the visit's step (see [Run a verification-only visit](#run-a-verification-only-visit) and [Hand a Stampede3 node back](#hand-a-stampede3-node-back)).
Tests: `tests/test_campaign_verify_node.py`.

### Run a verification-only visit

`measurement/bin/campaign_joint_node.sh --verify-only <CLUSTER>` (root, any cwd) verifies a build on one node class without the overhead measurement; a timing campaign uses the full visit in the next section.
It runs the same steps 1-6 as the full visit (detach and `tail -f` line, `HPCS_COMMIT` pin, allocation gate, `campaign_node_run.sh --check --verify-only`, `campaign.lock`, correctness in both modes with every node check), with these differences:

1. The allocation gate is 3.75 h on Stampede3 (x86_64 and aarch64): 3.5 h for correctness and the spool step, plus 15 min for the pack.
   On LS6, Vista and Horizon it is 4.5 h: 45 min more for the release build (7-14 min on the v31fit nodes, 30 min budgeted) and its install with the wait for the unit's `Config:` line.
   The worst two-pass correctness estimate is 170 min (the per-class pass times of the v31fit visits plus the windows of the node checks those visits did not run), and the spool step is bounded at 32 min at the packaged conf (26 min of outage and drain, plus up to one send interval and 30 s for the first trailer after the drain).
   `campaign_node_run.sh --check --verify-only` runs the node runner's gates without the broker keys and without an allocation minimum of its own.
   Off Stampede3 it also refuses a checkout whose effective broker (`site/hpcperfstats.site.conf` over `src/hpcperfstats.conf`, `scripts/site_conf.sh fleet-guard`) is empty or localhost (`STOP: no site broker in site/hpcperfstats.site.conf: ...`), since the release RPM the visit keeps would send nowhere.
2. The verify runs with `PACKAGED_CONF=1`, so both passes start from the debug RPM's own conf (debug cadence, packaged `cpu_counter_mode`), not from a conf an earlier campaign left on the node.
3. The verify runs with `HPCS_VERIFY_ONLY=1`.
   Each correctness pass prints `== pass <N> ... elapsed <MIN> min` (in `joint.log`).
   The verify writes the steps' verdict to `hps-cc-<host>/correctness.rc` (0 when every step passed) and the pass minutes to `hps-cc-<host>/passes`.
   After passing steps it runs `measurement/bin/spool_drain_check.sh` against the installed debug daemon (`hps-cc-<host>/spool_drain.txt`, exit status in `hps-cc-<host>/spool_drain.rc`); the spool code is the same in the debug and the release build.
   When the daemon has the spool report, the step also judges the debug daemon's `%spool v=1` trailers over the outage and after the drain, and writes the site trailer check block for [Check the spool trailer on the site](#check-the-spool-trailer-on-the-site).
   `SPOOL_CHECK=0` skips the spool step.
   The spool verdict does not decide the erase.
4. The verify then checks the erase deadline, which leaves 15 min for the pack (60 min off Stampede3, with the release build and install), and erases the debug RPM.
   When correctness failed or the deadline has passed (`STOP: allocation too short for the pack`, or `for the release install and pack`), the visit prints `STOP: the debug RPM was not erased` and passes the reason to the post step; on Stampede3 the debug RPM stays installed for the hand-back.
5. On LS6, Vista and Horizon, after the verify, pass or fail, it runs `measurement/bin/campaign_node_run.sh --verify-only <CLUSTER>` (log `../test_runs/joint/<host>/release.log`).
   It runs the full visit's bundle, `make check`, prepare and release `rpmbuild` with Release `5.v315` and the checkout's site overlay (the prepare's fleet broker guard stays in force), then `keep_release` (`measurement/lib/visit_end.sh`): the RPM is installed with its packaged conf (`PACKAGED_CONF=1`), the unit is enabled and restarted, and the step waits up to `HPCS_RELEASE_WAIT` seconds (default 120) for an active unit with the daemon's `Config:` line in its journal.
   Its last line is `== release installed: <NVRA> active`, or `== release FAIL: <WHY>; <rpm -q hpcperfstatsd>` (the `rpm -q` part says whether the node still has a package); a failure removes nothing.
   After a failed verify the release RPM replaces the kept debug RPM (the step accepts an installed package of the Version-Release it builds; `--check` still refuses one), and the verdict stays `FAIL (<REASON>; ...)` with the release result added.
   A Stampede3 node gets no release RPM.
6. It runs `measurement/bin/campaign_post_node.sh --verify-only`, which runs no check.
   It creates `measurement/results/<CAMPAIGN>_verify_<host>_<UTC>/`, judges `correctness.rc` (with the pass minutes) and `spool_drain.rc` (a missing file is `NOT_RUN`) and writes the verdict to the run directory's `verdict` file (`FAIL (<REASON>; ...)` when the debug RPM was not erased or the release step failed; `..., release installed: <NVRA> active)` after a kept release).
   When `spool_drain.txt` holds the site trailer check block, it prints the block and the verdict ends with `site trailer check pending on the site host`; that clause is information and never changes PASS or FAIL.
   It packs the run directory, `../test_runs/joint/<host>/`, this visit's release build logs, this visit's correctness reports (both modes) and `hps-cc-<host>/` into `/tmp/<CAMPAIGN>_<host>_verify.tar.zst`, and prints the `scp` command (target `HPCS_SCP_DEST`); copy it as your own user.

The post-run prints the verdict after the `scp` line as `== verify-only verdict: PASS|NOT_RUN|FAIL (correctness ... (pass 1 <MIN> min, pass 2 <MIN> min), spool drain ..., release installed: <NVRA> active)`.
It exits 1 on `FAIL`; a `NOT_RUN` or skipped step is not a failure.
The joint visit exits with that status, and the last line of `../test_runs/joint/<host>/joint.log` is `== verify-only visit: <VERDICT>` (`FAIL (exit <N>, no post-run verdict)` when the post step printed none); on Stampede3 the line `== Stampede3: hand the node back by hand (measurement/RUNBOOK.md, Hand a Stampede3 node back)` follows it.
Tests: `measurement/tests/test_campaign_joint_node.py`, `measurement/tests/test_campaign_node_run.py`, `measurement/tests/test_campaign_post_node.py`, `tests/test_campaign_verify_node.py`.

### Run the PMU contention sentinel job

Run it after a verification-only visit left the release RPM running on an x86_64 node whose `== auto mode:` line read `reduced auto ...`.
`measurement/bin/contention_sentinel_job.sh` is one Slurm job that the node's daemon covers from before its start to after its end.
The database then shows whether the job's FLOP keys carry `-13` (`PMU_CONTENDED`) while the holder runs.
It runs as your own user and needs no root:

1. Phase A runs the `scripts/canary_gemm_load.sh` double-precision GEMM on every CPU of the job (`--phase-a`, default 600 s).
   When the GEMM does not build, one busy loop per CPU runs instead (no FP work), and the summary says so.
2. Phase B keeps the load and adds a `perf stat` holder with 12 generic events (`--phase-b`, default 600 s).
   At `kernel.perf_event_paranoid` 1 or 2 the holder is `perf stat -p` on the load with user-space events; at 0 or below it is `perf stat -a`.
   `--holder task|system` picks one.
3. Phase C runs the load alone (`--phase-c`, default 900 s), so the contended CPUs clear inside the job.

Before any load it prints `STOP: ...` and exits 2 unless all of these hold:

- `rpm -q hpcperfstatsd` finds the package, and the `hpcperfstats` unit is active.
- The effective `cpu_counter_mode` is `reduced`.
  The job reads it from the daemon's `x86_core_perf: cpu_counter_mode=` begin line when your user can read the unit's journal.
  Otherwise it reads `/etc/hpcperfstats/hpcperfstats.conf`, which has mode 0600 and so is usually not readable.
  When neither shows the mode, `--assume-reduced` runs the job on the visit's `== auto mode: reduced auto` line, and the summary records that.
- Phase B lasts at least `pmu_contention_window` collects and phase C at least `pmu_contention_hold`, each plus two collects.
  The cadence comes from the daemon's `Config:` line, else from the packaged `sample_freq 30` and `pmu_contention 10/0.90/600s`.
  The message names the `--phase-b` or `--phase-c` value to pass.
- The kernel allows the holder, and `perf` is on `PATH`.

To run it:

1. From the checkout's `monitor/` on a login node, print the `sbatch` line for the node the visit used.
   Give `-p` and `-A` only when your cluster needs them; the line carries the phase, holder and thread options you give here.

   ```bash
   ./measurement/bin/contention_sentinel_job.sh --print-sbatch \
     -w <NODE> -p <PARTITION> -A <ACCOUNT>
   ```

   The time limit is the three phases plus 10 min (45 min at the defaults).

2. Run the printed `sbatch` line; Slurm writes the job's log to `hps_sentinel_<JOBID>.out` in the current directory.

3. When the job ends, paste back its summary:

   ```bash
   cat ~/hps_sentinel/<NODE>_<JOBID>/sentinel_summary.txt
   ```

The summary has the host, the job id, the UTC start of every phase, the package and the unit's invocation.
It adds the mode evidence, the cadence, the load, the holder mode with the paranoid value, `holder_counters`, `holder_held`, `daemon_covered`, `after_job` and `verdict`.
`holder_held=yes` means some of perf's own events ran below 100% of their enabled time.
The kernel multiplexed them, so the holder shared the core counters with the daemon.
`daemon_covered=yes` means the same unit invocation was active at the start and at the end of the job.
The job exits 1 with `verdict=FAIL (...)` when `perf stat` failed, no holder event ran below 100%, the load exited early or the daemon restarted.
Keep the daemon running until the `after_job` time (job end plus `send_freq` plus `sample_freq`), so the samples after the job's end reach the broker.
The next visit's `rpm -e` waits until then.
Tests: `measurement/tests/test_contention_sentinel_job.py`.

### Run correctness and the overhead profile in one visit

`measurement/bin/campaign_joint_node.sh <CLUSTER>` (root, any cwd; `stampede3`, `ls6`, `vista` or `horizon`) reserves each node type once for both campaigns:

1. Relaunches itself under `setsid nohup` and prints the `tail -f` line for `../test_runs/joint/<host>/joint.log`, so a dropped session does not stop the visit.
2. With `HPCS_COMMIT=<SHA>` and HEAD at another commit, resets the packaged `src/hpcperfstats.conf` and `hpcperfstats.spec`, fetches, checks out that commit detached and re-execs the pinned copy of the script, so every later step runs the pinned tooling; it stops with `STOP: cannot check out HPCS_COMMIT` when HEAD still does not match.
3. Refuses an allocation below 22 h (x86_64) or 25 h (aarch64): five hours of correctness (two verify passes, with the long counter-accuracy windows) above the overhead run's minimum (17 h x86_64, 20 h aarch64), which is the arch's largest harness plan plus the post-run's 60 min.
   The time left comes from `HPCS_ALLOC_LEFT`, else `squeue`, else the end time of the one job `scontrol listpids` shows on the node.
   A node with a CoreSight PMU device (`arm-cs-arch-pmu.*`) that has no driver stops here; a node without a cpufreq interface runs with `HPCS_GOVERNORS=none`.
4. Runs `measurement/bin/campaign_node_run.sh --check <CLUSTER>` (log `check.log`) and stops unless it ends with `CHECK OK`, so a node the overhead run would refuse is not touched; `HPCS_CAMPAIGN` (default `v315`) names the run and `HPCS_RELEASE` (default `5.v315`, above the fleet's 3.1-5) sets the Release of both RPMs.
   When the site file names a localhost broker, the check reads the broker keys from the node's `/etc/hpcperfstats/hpcperfstats.conf` and keeps them in `~/hps_campaign/broker.conf` (mode 600, never printed) for the overhead run after the debug RPM erase.
   Every node runner mode writes the cluster to `~/hps_campaign/cluster` for the post-run.
5. Refuses while another campaign script holds `~/hps_campaign/campaign.lock` on the node.
6. Runs `campaign_verify_node.sh` for the cluster (`horizon` uses `gb200`) with `CPU_COUNTER_MODE` set to the arch's other mode, so every class runs both modes: `full` on x86_64 after the packaged `auto`, `reduced` on aarch64 after the packaged `full` (log in `../test_runs/joint/<host>/correctness.log`).
   It sets `PACKAGED_CONF=1`, so the first pass runs on the debug RPM's own conf whatever conf the node had.
   The verify erases the debug RPM only while the overhead run's minimum plus 30 min remain, and pins `HPCS_COMMIT` again before it builds.
7. Continues only when that run erased the debug RPM, then runs `measurement/bin/campaign_node_run.sh`, which builds the release RPM and starts the detached overhead run; the run stops 60 min before the allocation ends, which leaves the post-run its time.
   When the debug RPM was not erased, or the node runner did not launch the overhead run, the visit ends with a `STOP:` line (followed by the hand-back line on Stampede3) and removes nothing.

After the overhead run, `measurement/bin/campaign_post_node.sh` (root) checks the installed release RPM and packs the visit:

1. Runs `counter_rotation_check.sh --daemon-rows` with the daemon stopped (one `OK` / `MISMATCH` verdict per core and AMD uncore begin line).
2. Runs `scripts/lib/journal_check.py --all-runs` over the release journal of the overhead run, from the epoch in the run directory's `window_start` to the rotation check (`hps-cc-<host>/release_journal.txt`, verdict in `hps-cc-<host>/journal_check.txt`; `JOURNAL_CHECK=0` skips it, and a run directory without `window_start` gives `NOT_RUN`).
   The harness writes `window_start` 1 s after it installs the RPM and its conf, so the daemon the RPM's `%post` started with the packaged conf is outside the window.
   Every leg's `Config:` line must show the harness conf's `cpu_counter_mode` and `pmu_contention=10/0.90/600s`, every leg that runs `host_cpu_hw` must log the class's begin verdicts (`HPCS_CLASS` names the class of a host outside `correctness_classes.tsv`), no forbidden line may appear, a contention WARN must name a holder (the harness's own `perf stat -p` is one), and no hourly status line may show `opa_mad_fail_delta` above 0.
   With the spool report, every hourly status line must also carry `spool_left_s=<int>` and no line may warn about `rmq_confirm_timeout` ([Run the node checks](#run-the-node-checks)).
3. Runs `measurement/bin/spool_drain_check.sh` (spool-first: the daemon behind a closed broker port spills to the disk spool and drains it oldest first once the conf is back; `hps-cc-<host>/spool_drain.txt`; `SPOOL_CHECK=0` skips it).
   The release daemon logs no trailer, so the trailer items are `NOT_RUN`; with the spool report the post-run prints the site trailer check block after the step.
   With the spool report, each broker first-fail line of the check window (publishers blocked, a nacked publish, a confirm timeout) adds one `NOTE spool_drain rmq first-fail (information only): ...` line with its count and first time; the verdict does not change.
4. Packs the run directory, the rotation report, the joint logs, the overhead launch and release build logs, this visit's correctness reports and `hps-cc-<host>/` into `/tmp/<CAMPAIGN>_<host>.tar.zst`, and prints the `scp` command (target `HPCS_SCP_DEST`, `host:dir`); copy the archive as your own user.
5. Reads the cluster from `~/hps_campaign/cluster`.
   On Stampede3 it ends with the hand-back line (see [Hand a Stampede3 node back](#hand-a-stampede3-node-back)) and exits 0.
   On the other clusters `keep_release` puts the release RPM the harness ran back on its packaged conf (the harness leaves its campaign conf installed), enables and restarts the unit and waits for its `Config:` line; its `== release installed: <NVRA> active` or `== release FAIL: ...` line is the last line and its status the exit.
   Without the record it prints the hand-back line and a `STOP:` line and exits 1.
   It refuses while the overhead harness still runs.

To retry a visit, remove our package and confs by hand (the first lines of the node's operator block, below), then run the joint script again: the rerun builds a new debug RPM, and `--check` refuses an installed package that sorts at or above the one it builds.
Tests: `measurement/tests/test_campaign_joint_node.py`, `measurement/tests/test_campaign_post_node.py`.

### Check the spool trailer on the site

A daemon with the spool report ends every message with one `%spool v=1` line ([RAW_DATA_FORMAT.md](../RAW_DATA_FORMAT.md)).
The node cannot see what the site archived, so the spool step only writes the window to check: `hps-cc-<host>/spool_drain.txt` (in the visit archive) holds a block between `== site trailer check (...)` and `== end site trailer check` with the daemon's host token, the UTC outage window and the conf's cadence.
`measurement/bin/spool_trailer_check.py` (stdlib only) then reads that host's raw archive on the site.

Prerequisites: the site host's checkout has the commit with the checker, and the visit's drained samples reached the archive (the drain ends before the visit ends).

To check one visit:

1. On the site host, change to the checkout root (`HPCPerfStats/`).

2. Run the command lines of the block from `spool_drain.txt` as root; the general form is:

   ```bash
   podman exec -i hpcperfstats_pipeline_1 python3 - \
     --host <HOST> \
     --start <START_UTC> --end <END_UTC> \
     --outage <OUTAGE_START_UTC> <OUTAGE_END_UTC> \
     --sample-period <SAMPLE_FREQ> --warmup-max-s <SECONDS> \
     < monitor/measurement/bin/spool_trailer_check.py
   ```

   The script runs in the pipeline container, so the archive path comes from the INI (`archive_dir`); outside the container pass `--archive-dir`.

3. Read the last line, `spool_trailer_check: <VERDICT> host=... messages=... trailers=... samples=...`, where `<VERDICT>` is `PASS`, `FAIL` or `NOT_RUN` (exit 0, 1 or 2).

listend writes each body verbatim and no separator of its own, so the checker cuts the files at the `%spool` lines.
It FAILs when a message has no trailer (content after the last trailer of a file, or more than `--max-samples` (10) sample headers before one trailer: two bodies merged), when a trailer follows no sample (two trailers in one body), on a missing, repeated, unknown or out-of-range token (`bind` outside `records`, `guard`, `disk`, `ram`, `warmup`, `left_s` below 0, `fallback` not 0 or 1, `cap_records` not -1 or above 0, `bind=ram` without `fallback=1`), on `bind=warmup` more than `--warmup-max-s` from a schema message, on a sample header line archived twice, and on a gap between samples above one sample period plus `--gap-slack` (default one period) across the outage.
It is `NOT_RUN` without an archive file or a sample of the host in the window.
The result is not part of the node verdict; record it beside the visit's verdict.
Tests: `measurement/tests/test_spool_trailer_check.py`.

### Before the next visit

No script removes our package, a conf or the spool (user decision 2026-12-22).
Every visit end, on every cluster, deletes only the broker key copies `~/hps_campaign/broker.conf` and `~/hps_campaign/measure.conf` (`drop_campaign_keys`): the joint visit from the verify on, on every exit that does not hand over to a launched overhead run, and the post-run on every exit after its harness check, after the journal check read `measure.conf`.
LS6, Vista and Horizon nodes keep the release package after a visit, and a later visit's `--check` refuses it (it sorts at the Release the visit builds), so each node's operator block starts with these lines as root:

```bash
rpm -e hpcperfstatsd
rm -rf /etc/hpcperfstats /etc/sysconfig/hpcperfstatsd*
```

### Hand a Stampede3 node back

A Stampede3 node leaves a visit without our package, conf or spool, so the sys admins' next fleet RPM install meets no newer campaign Release and their next daemon sends none of the visit's samples.
No script does it: after the visit's last line (`== Stampede3: hand the node back by hand ...`), and after a killed or stopped visit, run on the node as root:

```bash
systemctl stop hpcperfstats
rpm -e hpcperfstatsd
rm -rf /etc/hpcperfstats /etc/sysconfig/hpcperfstatsd*
rm -rf /var/lib/hpcperfstats/dump
rm -f ~/hps_campaign/broker.conf ~/hps_campaign/measure.conf
rmdir /var/lib/hpcperfstats 2>/dev/null || true
rpm -q hpcperfstatsd || true
```

The last line must print `package hpcperfstatsd is not installed`.
The spool's unsent samples are dropped; `rmdir` removes `/var/lib/hpcperfstats` only when it is empty.
The visit already deleted the broker key copies; the `rm -f` line is a backstop for a killed visit.
The other clusters keep the release package and its conf.

## Validate the shm messages by hand

To run the validators without the campaign script, from `HPCPerfStats/monitor/` with the DEBUG daemon running:

1. Build and write the capabilities file:

   ```bash
   ./scripts/build_static_bundle.sh --enable-debug
   make -C .build-static capabilities
   ```

2. Start `hpcperfstatsd` and wait until `schema`, `fast` and `full` have updated under `/dev/shm/hpcperfstatsd-debug`.

3. Build the expectations manifest and validate:

   ```bash
   CAPS=.build-static/monitor-build-capabilities.json
   SHM=/dev/shm/hpcperfstatsd-debug
   SLUG=$(python3 -c "import json,sys; \
     print(json.load(open(sys.argv[1]))['capability_slug'])" "$CAPS")
   EXP=".build-static/expectations_${SLUG}.json"
   python3 scripts/build_message_expectations.py \
     --capabilities "$CAPS" --shm-dir "$SHM" \
     --enable-slow-tier 1 --out "$EXP"
   python3 scripts/validate_shm_messages.py \
     --capabilities "$CAPS" --manifest "$EXP" \
     --shm-dir "$SHM" --live-spot-check \
     --report "../test_runs/monitor/validate_${SLUG}_$(date +%F).txt"
   ```

On Stampede3, prefer `./scripts/validate_stampede3_profile.sh --profile <PROFILE>` (one of skx, clx, icx, spr, h100, pvc, amd-rtx).
It adds the `__<profile>` suffix to expectations and reports and checks the queue type-presence contract (h100 requires `nvidia_gpu`, `host_ib` and `host_opa`).

`<PROFILE>` is the Stampede3 queue profile name.

### Capability slug

`monitor-build-capabilities.json` includes `capability_slug`: the compile flags plus `slowtier0` or `slowtier1`.
Stampede3 fleet DEBUG builds add `ibdyn`, `opadyn` and `intelgpu` when those macros are compiled in, plus JSON `fleet: "stampede3"` when the fleet signature matches.
Sysfs `host_opa` is always built; the `opa` and `opadyn` tokens reflect the MAD compile flags.
The same slug is compiled in (`src/monitor_capability_slug.h` via `BUILT_SOURCES` and `emit_build_capabilities.py`) and emitted on the `$` banner as `$build {capability_slug}` after `$uptime`.
Golden fixtures and expectations use the slug in their names (`tests/expected/shm_*_<slug>.txt`, `expectations_<slug>.json`, optional `__<profile>` suffix).
CI runs `tests/test_shm_message_correctness.sh`: the synthetic fixture always, live slug goldens when present, exit 77 (skip) otherwise.

### Validation layers

- Structure: schema keys, row width, tier markers, unsigned values or catalog sentinels (`scripts/lib/row_validate.py`), manifest device IDs, the listend host contract.
- Plausibility and live `/proc` / `/sys` spot checks: strict by default on debug verify.
- Cross-sample: cadence and `E`-counter monotonicity.
  The live run injects brief CPU and `/tmp` I/O (and a Lustre touch when a mount is present) so a flat counter means stuck or unused, not a quiet node; `--no-cross-sample-stimulus` turns that off.
  Sparse error or idle counters flat at 0 are silenced or aggregated; must-move canaries emit one WARN per stuck class.
- Golden diff (opt-in): copy the shm files to `tests/expected/shm_{schema,fast,full}_<slug>[__<profile>].txt` and set `GOLDEN_DIR=auto` or `GOLDEN_CHECK=1`, or `GOLDEN_DIR=/path` (with `--profile` for profile-scoped goldens).

### Sentinel layers

These layers check the value sentinels described in [RAW_DATA_FORMAT.md](../RAW_DATA_FORMAT.md); the daemon always prints them, and its banner carries `$sentinels 4`.

- The expectations manifest carries `allowed_sentinels` and `expect_not_built` per type and key: a code outside it FAILs, and a key the build cannot read that emits a value FAILs.
- `NOT_PRESENT` is checked against `/proc/vmstat`, IB / OPA sysfs counters and the hwmon power meters; `nvidia_gpu` reports SKIP (no read-only DCGM field probe).
- A key `NOT_UPDATED` in two consecutive captures FAILs with its collector site.
- `DISABLED` (`-12`) FAILs on every key: every event opens and a set that does not fit is self-rotated.
- `ROTATED_OUT` (`-14`) FAILs on a key whose live schema entry has no `G=<n>`, and on a key that reads it in more than G-1 captures one collect apart.
- `PMU_CONTENDED` (`-13`) FAILs outside the FLOP-total keys of an effective `reduced` (`fp_ops_retired` and the Intel per-width keys of its members, Grace `arm_est_flops`).
- Independent read: a live read of the source (`/proc/stat`, IB / OPA counters, `/sys/block/<dev>/stat`) between two captures must lie between the emitted values, and a gauge (node `meminfo`, hwmon power) emitted 0 in both captures while its source is non-zero FAILs.
- Consumer parse: the captures go through the consumer parser (`scripts/consumer_parse_check.py`, repo `.venv`).
- `cross_sample_validate.py` skips chain-breaking gaps, FAILs a bridgeable gap whose next value dropped, and prints `NOTE sentinel` counts per code.
  Both CPU backends (`x86perf` and `arm`) bridge `host_cpu_hw` the same way, so a `host_cpu_hw` bridge violation FAILs on every slug.
- A capture without the `$sentinels` banner reports the sentinel layers as `SKIP`, never `PASS`, and any sentinel token in it FAILs.

## Check counter accuracy

`canary_counter_check.sh --accuracy` (every architecture) is the counter-accuracy layer (`COUNTER_CHECK`, default 1).
It compares the DEBUG daemon's own numbers from the newer of the `fast` and `full` mirrors with loads whose totals are exact (`scripts/canary_gemm_load.sh`).
Each load runs between two fresh samples, so the daemon delta covers all of it.
`scripts/lib/counter_accuracy.py` holds the payload parsing, the tolerance table and the verdicts.

| Check                        | Load                                                                    | Daemon counter                                                                                                                                                                                                                             | Tolerance                                                  |
| ---------------------------- | ----------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------- |
| `mem_read`                   | `--kernel read` pinned (`taskset`) to socket-0 CPUs, `total_bytes_read` | `dram_cas_reads` x 64 B (+ SPR / EMR `hbm_cas_reads` x 32 B) per IMC / HBM row; AMD DF `dram_data_beats` (Zen2 / Zen3, read + write) or `dram_read_beats` (Zen4 / Zen5) x 64 B over every `chan<N>` row; Grace SCF `dram_cas_reads` x 64 B | 0.75-1.5                                                   |
| `mem_write`                  | `--kernel write` (`total_bytes_written`)                                | `dram_cas_writes` (+ `hbm_cas_writes`); AMD Zen4 / Zen5 `dram_write_beats` x 64 B; NOT_RUN on Zen2 / Zen3 (one combined event)                                                                                                             | 0.75-1.5                                                   |
| `mem_socket0`                | the read load                                                           | Grace `scf0` share of all SCF bytes; x86 NOT_RUN (each uncore row sums every socket)                                                                                                                                                       | >= 0.75                                                    |
| `flops_dp` / `flops_sp`      | dp / sp GEMM, `done total_flops`                                        | Intel `fp_arith_inst_retired_*` lane-weighted (scalar 1, 128b 2/4, 256b 4/8, 512b 8/16 dp/sp; FMA counts twice); AMD `fp_ops_retired`, Zen5 `amd_fp_dp_ops` (sp = total - dp; Zen3 / Zen4 total only); Grace `arm_fp_*_spec` FLOPs per op  | Intel / AMD 0.9-1.1; Grace at most 4 / 8 (128-bit SVE FMA) |
| `instructions`               | a second, short dp GEMM window                                          | `instr_retired` (else `instr_retired_any`) vs `perf stat -a -e instructions`                                                                                                                                                               | 0.95-1.05                                                  |
| `energy_pkg` / `energy_dram` | the dp GEMM window                                                      | `pkg_energy` / `dram_energy` (mJ, mod 2^32) vs powercap `energy_uj` of `package-N` / `dram` zones read every 5 s, each step mod `max_energy_range_uj` + 1 (too far apart for one wrap: `NOT_RUN`); x86 only, no AMD DRAM domain            | 0.95-1.05                                                  |

A missing source (no PMU or a sentinel on a counter key, no `perf`, no powercap, a load kernel the installed `canary_gemm_load.sh` lacks, no `taskset`) is `NOT_RUN` with the reason, never `PASS`; a `fast` payload that stops advancing is `FAIL`.
A self-rotated key (schema `G=<n>`) counts one collect in n and is scaled by wall time, so a steady load of L seconds reads within about (n - 1) x the sample interval / L of its total.
Before each window, `counter_accuracy.py load-seconds` reads the largest G among the keys that window judges and measures the sample interval over three samples, and the load runs for at least (G - 1) x interval / `CANARY_ROTATION_ERROR` (default 0.05, inside every tolerance above): 600 s at G 2 and a 30 s interval, 1200 s at G 3, 1800 s at G 4.
Each window end that reads `ROTATED_OUT` on a judged key takes that key from the next idle samples (at most G - 1).
A rotated key is then judged like any other; when the load ran shorter (cut short, or the interval could not be measured) it is `NOT_RUN` with the length it needed.
`perf stat -a -e instructions` runs only in its own short window (`COUNTER_CHECK_SECONDS`): it holds a general counter, and over a rotated FLOP window the daemon would see it as another PMU user for more than `pmu_contention_window` collects, publish `PMU_CONTENDED` on the FLOP totals that window judges (`reduced`) and re-plan its groups.
`instr_retired` is always on, so that window never grows with G.
perf counts per CPU per second (`perf stat -a -A -I 1000`, `PERF_STAT_ARGS`), and the oracle sums the counts perf scaled line by line: one aggregate count scaled by the window's totals reads low when perf's share of its counter differs between the load and the idle rest of the window, or between the loaded and the idle socket.
A CPU-second perf never counted (`<not counted>`) makes the check `NOT_RUN`; when perf's counter was shared, the line gives perf's running share too.
The `instructions` line also gives the share of their enabled time the daemon's counters ran over the window (`pmu_running_time` / `pmu_enabled_time`).
Under `MIN_RUNNING_SHARE` (40%, `scripts/lib/counter_accuracy.py`) the check is `NOT_RUN`, naming the perf_event holders found at the window start: another holder, such as `nvidia-powerd` on GB200, takes the core counters, and the collects where they never ran count nothing.
The window's own `perf` group can at most halve the share, so above the floor the counts are compared and a miss FAILs.

Extra time per node at `sample_freq 30`, against 20 s loads (the windows of a node whose judged keys do not rotate are unchanged):

| Node and mode                                      | Rotated keys the windows judge                  | Load per affected window | Added time   |
| -------------------------------------------------- | ----------------------------------------------- | ------------------------ | ------------ |
| Intel, Hyper-Threading off, `reduced`, watchdog on | the eight `fp_arith_inst_retired_*` lanes (G 3) | 1200 s (GEMM windows)    | about 40 min |
| Intel, Hyper-Threading off, `full`, watchdog on    | lanes and `fp_ops_retired` (G 2)                | 600 s (GEMM windows)     | about 20 min |
| Intel, Hyper-Threading on, `reduced`               | lanes and `fp_ops_retired` (G 4)                | 1800 s (GEMM windows)    | about 60 min |
| AMD Turin                                          | `amd_fp_dp_ops`, instructions (G 2)             | 600 s (GEMM windows)     | about 20 min |
| AMD Milan, Genoa / Turin without `amd_umc`         | DF beats (G 2)                                  | 600 s (memory windows)   | about 20 min |
| Grace `full` (packaged) or `reduced`               | `arm_fp_*_spec` (G 2)                           | 600 s (GEMM windows)     | about 20 min |

A campaign node runs the verify twice (x86_64 `auto`, then `full`; aarch64 `full`, then `reduced`), so Intel nodes add both Intel rows.
`COUNTER_CHECK_TIMEOUT` defaults to 7200 s and the campaign's verify bound to 10800 s.
Knobs: `COUNTER_CHECK_SECONDS` (shortest load, default 20), `COUNTER_CHECK_TIMEOUT` (default 7200 s) and `CANARY_ROTATION_ERROR` (rotation error a rotated window is sized for, default 0.05); the standalone script also takes `--seconds` and `--results FILE`.
`COUNTER_CHECK=0` skips the layer, and a release RPM (no DEBUG mirror) prints SKIP.
Tests: `tests/test_rpm_debug_counter_check.sh`, `tests/test_counter_accuracy_lib.py`; they stub the PMU, the loads and powercap, so only a real node proves the counters.

## Run the canary checks

The campaign runs these scripts itself; run them alone to debug one counter family.
Each runs as root on an idle node, bounds every wait and command, and stops its load on any exit.

### Generate a known load

`scripts/canary_gemm_load.sh` builds a small self-contained OpenMP GEMM (no BLAS or module) in double, single and half precision under `--prefix` (default `$HOME/hpcperfstats-gemm-load`, or `$HPCPERFSTATS_GEMM_PREFIX`) and runs it in the background with a pidfile.
Half precision needs `_Float16`: aarch64 GCC 11 has it, x86 GCC 11 does not, so `hp` is skipped there.

```bash
./scripts/canary_gemm_load.sh install
./scripts/canary_gemm_load.sh start --precision dp
./scripts/canary_gemm_load.sh status
./scripts/canary_gemm_load.sh stop
./scripts/canary_gemm_load.sh run --precision sp --seconds 600
```

`start` loads all online CPUs until `stop`; `status` prints the pid, settings and last GFLOP/s line; `run` stays in the foreground (for an sbatch script).
Load started outside Slurm is measured by the node-level checks but not attributed to a job; run it with `run` inside a Slurm job to see the CPU Multiprecision Mix pie.
Regression: `tests/test_canary_gemm_load.sh` (`check-local`, skips without OpenMP).

### Check Grace core and SCF counters

`scripts/canary_counter_check.sh` needs the debug RPM installed.
For each of `dp sp hp idle` it starts the GEMM load and measures the monitor's `host_cpu_hw` rates from `fast` against `perf stat -a` over the same window (default 120 s after 60 s warm-up, about 5 min per precision):

- O3: monitor `instr_retired` within 5% of perf `instructions`.
- slice: under each load only that precision's `arm_fp_*_spec` counts.
- accuracy: GEMM GFLOP/s divided by the monitor FP rate must not exceed the 128-bit SVE FMA ceiling (4 / 8 / 16 FLOPs per dp / sp / hp operation), with a 1% margin, or 5% when the core events ran under 50% of enabled time.
  A count scaled up from a fifth of the time scatters by a few percent run to run: dp has read 1-4% low at 20% running while sp and hp passed.
  Monitor and perf both scale by enabled / running time, so only this check catches a count that reads low while another program (for example `nvidia-powerd`) holds most counters.

When the slices self-rotate (schema `G=<n>`; the packaged aarch64 `full` rotates them in 2 groups), the window grows to (G - 1) x the measured sample interval / `CANARY_ROTATION_ERROR` (600 s at G 2 and 30 s), as in the accuracy layer.
A snapshot cell that reads `ROTATED_OUT` (`-14`) never enters a delta: it is taken from the next measured sample (at most G - 1) at that sample's own timestamp.

The precision and `--scf` perf oracles run `perf stat -a -A -I 1000` (the script's `PERF_STAT` array), one count per CPU per second.
`counter_accuracy.py perf-rates` sums the counts perf scaled on each line and divides by the window; the `--accuracy` instructions check uses the same parser.
An event with a CPU-second that perf never counted reads `NA`, and the log names it (`perf <event>: <not counted>`).
An `NA` perf rate leaves that comparison out of the summary; a run with no `instr_retired` comparison left fails, and `--scf` fails on an `NA` read or write rate.

```bash
./scripts/canary_counter_check.sh
./scripts/canary_counter_check.sh --precisions dp \
  --window 60 --warm 30
./scripts/canary_counter_check.sh --scf
./scripts/canary_counter_check.sh --sharing-only
```

The default run exits 0 only on `RESULT: PASS`.
`--scf` checks the `arm_aarch64_imc` SCF reader: a DRAM-bound dp GEMM (`--size 4096`, matrices larger than L3) compares `dram_cas_reads` / `dram_cas_writes` (64-byte transfers, summed over every `scf<N>` row) with `perf stat -a` on every `nvidia_scf_pmu_<N>` (`cmem_rd_data` 32-byte beats, `cmem_wr_total_bytes`).
Perf starts right after one daemon sample, runs until the first sample after `--window`, and is divided by its own wall time.
PASS needs read and write within 5% and at least 1 GB/s of reads.
`--sharing-only` reads the PMU sharing keys over one `--window` with no load and no perf.
Ctrl-C exits 130; the log `tee` ignores INT and TERM so the "interrupted" line is kept.
Output also goes to `$HOME/hpcperfstats-counter-check/<host>-<epoch>.log`.
Regression: `tests/test_canary_counter_check.sh` (fake shm writer, perf and load; `check-local`).

### Check x86 FLOP events

Every x86 event row in `x86_core_perf.c` is a name from the node's perf event list or a raw `cpu/event=0xNN,umask=0xMM/` spec from vendor docs, verified on that CPU class before it ships.
`scripts/perf_raw_flops_check.sh` checks them with perf only (nothing touches an MSR): per precision it runs a bounded GEMM under `perf stat` and compares the sum of weight x count with the GEMM's exact `done total_flops=` line.

- ratio: FLOPs counted by that precision's events (plus `all` events) divided by GEMM FLOPs, within `--tolerance` (default 10%) of 1.00; an undercount on AMD can mean a missing MERGE pairing.
- leak: FLOPs counted by the other precision's events, below 2% of GEMM FLOPs.

Default events: on Intel the eight `fp_arith_inst_retired.*` widths (weights 1/2/4/8 dp, 1/4/8/16 sp; FMA counts twice); on AMD `fp_ret_sse_avx_ops.all` (total FLOPs only).
Events perf cannot open are reported and skipped; a running share below 100% means multiplexing, so the result is scaled.

```bash
./scripts/perf_raw_flops_check.sh --list
./scripts/perf_raw_flops_check.sh
./scripts/perf_raw_flops_check.sh --precisions dp \
  --event 'dp-512:8:cpu/event=0xc7,umask=0x40/'
```

`--list` prints the CPU, perf version and FP events with encodings; the default run does dp then sp, 20 s each, and exits 0 only on `RESULT: PASS`.
`--event CLASS-LABEL:WEIGHT:EVENT` (repeatable) replaces the defaults: CLASS is `dp`, `sp` or `all`, WEIGHT is FLOPs per count.
Logs go to `$HOME/hpcperfstats-gemm-load/perf_raw_flops/`.
Regression: `tests/test_perf_raw_flops_check.sh` (fake perf, load and cpuinfo; `check-local`).

### Verify Grace DRAM CAS against the SCF PMUs

`./measurement/bin/verify_grace_scf_imc.sh` (Grace node, root, OpenMP compiler) stops `hpcperfstats.service` for the run and restores it on exit.
Its loads are `scripts/canary_gemm_load.sh run --kernel read` (load phase) and `--kernel write` (store phase), each 8 GiB, 8 threads, 20 s, built into `<out>/load` (or `$HPCPERFSTATS_GEMM_PREFIX`) and pinned with `taskset` to NUMA node 0.
Their `read_load done total_bytes_read=` and `write_load done total_bytes_written=` lines are the exact bytes of the timed passes (first touch is in setup).
Write-allocate fills add DRAM reads equal to the bytes written, so the store phase compares only write counters.

It checks:

- A: the SCF units through kernel `perf stat`, without the daemon: `nvidia_scf_pmu_0/cmem_rd_data/` over the read load (`units_load`, 32-byte beats) and `nvidia_scf_pmu_0/cmem_wr_total_bytes/` over the write load (`units_store`, bytes), idle subtracted (`NOT_RUN` when `perf` or the events are missing).
- B: a DEBUG daemon run as a transient unit (broker unreachable, dumps to the result dir, `/dev/shm/hpcperfstatsd-scf-verify` mirror): the `scf0` `dram_cas_reads` delta over the read load and `dram_cas_writes` delta over the write load (`daemon_store_dram_cas_writes`) match the bytes in 64-byte CAS within 0.75-1.5x while `scf1` stays below 0.25x.
- B2: with DCGM refreshing at `sample_freq`, `host_cpu_hw` user util on 8 pinned busy CPUs matches `host_cpu` `/proc/stat` user time within 5% and is not a sample behind mid-load.
- C: the DCGM NVSwitch module is denied and not mapped.

Output: `measurement/results/grace_scf_<host>_<UTC>/summary.txt` (daemon output in `daemon_output.log`, not the rate-limited journal), last line `GRACE_SCF_VERIFY_OK` or `GRACE_SCF_VERIFY_FAIL`.
Parsing and verdicts: `lib/grace_scf_verify.py` (tested in `tests/test_grace_scf_verify.py`).

### Calibrate GPU tensor peaks

`src/nvidia_gpu_estimate.c` has 0 in the HMMA and DMMA columns of CC 10.0 (GB200) and 12.0 (RTX PRO 6000), because NVIDIA publishes per-GPU tensor peaks but no per-SM rate or clock.
`measurement/bin/gpu_tensor_calibrate.sh` measures them on one GPU against the DEBUG monitor's own `nvidia_gpu` row.
It is test-only: the RPM, the spec and `rpm_debug_shm_verify.sh` never build it, and it is never linked into `hpcperfstatsd`.

To calibrate, on the GPU node with the DEBUG monitor running and the GPU otherwise idle:

1. As the user, from `HPCPerfStats/monitor/`, run `measurement/bin/gpu_tensor_calibrate.sh build`.
   It picks the newest `cuda` module >= 12.8 from `module -t spider` (`HPCPERFSTATS_CUDA_MODULES="gcc/15.3.0 cuda/13.3"` overrides; Horizon needs those), finds `nvcc` and cuBLAS (`<nvhpc>/math_libs/<TACC_CUDA_VER>/lib64`, then the CUDA tree `lib64`), and builds `bin/gpu_tensor_calibrate.cu` into `measurement/results/gpu_tensor_calibrate/` (`--prefix` to change; `build-info.txt` records modules, paths, link mode, sha256).
   It links cudart and cuBLAS statically when `libcublas_static.a`, `libcublasLt_static.a`, `libculibos.a` and `libcudart_static.a` exist, so root needs no modules; otherwise it links shared cuBLAS with an rpath and prints a `NOTE`.
   A missing module, `nvcc`, cuBLAS or `cublas_v2.h` is `NOT_RUN` (exit 3) with every path searched.
2. As root, run the exact line step 1 prints, of the form `/<checkout>/monitor/measurement/bin/gpu_tensor_calibrate.sh run`.

`run` reads `/dev/shm/hpcperfstatsd-debug` (`--shm`) for GPU `--device 0` (CUDA ordinals in PCI order, the `nvidia_gpu` row index).
It runs FP16-in / FP32-accumulate `cublasGemmEx` (HMMA) at n = 8192 and 16384 and DGEMM (DMMA) at 4096 and 8192, each for 4 sample intervals (at least `--seconds`, default 20) with 3 idle intervals between (about 31 intervals).
Each load prints its exact FLOPs (calls x 2n^3, warmup excluded) and cudaEvent-timed seconds.
`lib/gpu_calibrate_eval.py` averages `tensor_hmma_active` / `tensor_dmma_active` (%) and `gpu_sm_clock` (MHz) over samples wholly inside each load except the first, requires steady activity (5 points) and an idle pipe before and after, and computes FLOP/s / (activity x SMs x clock); the two sizes must agree within 5%.
A DGEMM that leaves `tensor_dmma_active` idle (no FP64 tensor pipe) gives `NOT_PRESENT` and a 0 column.
Output: `measurement/results/gpu_tensor_<host>_<UTC>/` (`summary.txt`, `load_*.txt`, `samples/`), ending with `ROW {major, minor, lanes, {...}},` (the `g_peaks` row to paste) and `GPU_TENSOR_CALIBRATE_OK` / `_FAIL` / `_NOT_RUN`.
On an H100 or GH200 node (sm_90) the run should reproduce the CC 9.0 row's published 4096 / 256, which checks the method.
Tests: `tests/test_gpu_toolchain.sh`, `tests/test_gpu_tensor_calibrate.sh`, `tests/test_gpu_calibrate_eval.py`.

## Run the node checks

`rpm_debug_shm_verify.sh` runs six node checks through `run_extra_check` (bounded, one row each in the campaign JSON; exit 0 PASS, 2 or 77 NOT_RUN with the last output line as the reason, anything else FAIL).
The class comes from `scripts/lib/correctness_classes.tsv` by host, else from `HPCS_CLASS`, else from the first class of the node's CPU family; the requested mode is the installed conf's `cpu_counter_mode` (`auto` without one).

Right after validation, while nothing else holds counters:

- `rotation_plan` (`scripts/lib/rotation_plan.py`): `scripts/lib/correctness_rotation.tsv` holds the expected self-rotation plan of every class x mode (core verdict per NMI watchdog state, the AMD uncore verdict per `amd_df` interval).
  The `$cpu_counter_mode` banner must print the expected effective mode and `rotated <G>`, the largest `host_cpu_hw` schema `G=` must equal that G (no `G=` when nothing rotates), the AMD uncore type must carry its expected G, and no other type may carry `G=`.
  A set left to the kernel (verdict `opened`, or no `G=` where rotation is expected) FAILs; with fewer counters than the class row (hyperthreading on, a VM) the begin line's own verdict is used and must still agree.
- `journal_check` (`scripts/lib/journal_check.py`): the journal of this daemon run.
  A release build's `Config:` line must show the conf's `cpu_counter_mode` and `pmu_contention=<window>/<threshold>/<hold>s` (a DEBUG build has no `Config:` line, so each `cpu_counter_mode` / `pmu_contention_*` key the conf sets must have its `Setting <key> to <value>` line).
  The core and AMD uncore begin verdicts must match the rotation table.
  `perf_util_rotate: ... failed`, `cannot be split into (perf) groups`, `rotation groups could not be set up` and `PMU counters shared` with no other perf_event holder FAIL; the uncore socket-coverage WARN is a NOTE when the `amd_df` / `amd_umc_<N>` cpumasks really name fewer CPUs than the node has sockets (an el8 kernel puts them on CPU 0), else a FAIL.
  Spool report: when the installed daemon has it (`spool_left_s=` in `--daemon-binary`, default `/usr/sbin/hpcperfstatsd`, or `spool_left_s=` / a `%spool v=1` trailer in the journal), every hourly status line must carry `spool_left_s=<int>` and a line that warns about `rmq_confirm_timeout` FAILs; no hourly line in the window, or an older daemon, is a `NOTE ... spool report: NOT_RUN ...` line that does not change the verdict.
  With the spool report, each broker first-fail line in the window (`RMQ broker blocks publishers (connection.blocked); sends skipped`, `RMQ broker nacked a publish; resending unacked messages`, `RMQ confirm timeout; reconnecting and resending unacked messages`) gives one `NOTE journal_check rmq first-fail (information only): <LINE>: <N> line(s), count up to <COUNT>, first at <TIME>` line.
  These notes never FAIL and never change the verdict or the exit status: a site broker in a resource alarm blocks publishers by design.
  The first time comes from the journal line; a journal read with `-o cat` has none, and the note then says `an unknown time (no timestamp in the journal)`.
- `opa_pma` (`scripts/lib/opa_pma_check.py`): a `host_opa` port whose classic sysfs data counters do not read (CN5000) must have the `reading the STL PMA over libibumad` latch line, and between two daemon samples `opapmaquery -o getdatacounters -h <HFI + 1> -p <PORT> -n <1 << PORT>` must read `port_xmit_data` / `port_rcv_data` (flits) and the packet counters inside the two samples; `NOT_RUN` without `opapmaquery`.
  An OPA100 port must have no latch line, and no hourly `opa_mad_fail_delta` may be above 0.
- `mux_timer` (`scripts/mux_timer_check.sh`): with no other perf_event holder (else `NOT_RUN` naming it), `perf record -a -e timer:hrtimer_expire_entry` for `MUX_SECONDS` (10) must show no `perf_mux_hrtimer_handler`; a begin verdict `opened` (Milan `amd_df` at a raised interval in `full` / `auto`) expects the timer instead.
  It then compares local timer interrupts per CPU per second (`LOC`, aarch64 `arch_timer`) over `MUX_LOC_SECONDS` (30) with the daemon running and stopped: more than `MUX_LOC_BOUND` (10) extra FAILs.
  Kernel rotation at the default interval added about 97 per CPU per second on GH200 and about 1000 on x86 (v31fit `counter_rotation` records), while an idle node varies by under 1.
  The unit is started again on every path.

After the canary checks:

- `dram_oracle` (`scripts/lib/dram_oracle.py`, on a node with `amd_umc_<N>` or `amd_df` PMUs; Milan has only `amd_df`): the daemon's AMD DRAM rows against `perf stat -a` on the same events over the same pinned socket-0 load, within the source's limit: 2% for Genoa / Turin `amd_umc_<N>` read and write CAS (`rdwrmask` 1 / 2), whose events fit their counters on both sides; 5% for Milan `amd_df` channel beats and the Genoa / Turin DF fallback beats without `amd_umc`, where the daemon self-rotates the DF rows and perf's count is kernel-multiplexed.
  `DRAM_ORACLE_LIMIT` sets one limit for every source; the window stays sized for a 2% rotation error in either case.
  A self-rotated row set (Milan DF, G 2) loads for (G - 1) x interval / limit (1500 s at 30 s).
- `pmu_contention` (`scripts/pmu_contention_check.sh`): appends `pmu_contention_window 2` and `pmu_contention_hold 60` to the installed conf and restarts the daemon; the conf is restored and the daemon restarted on every exit path.
  With no other holder: no `PMU counters shared` over window + 2 collects; then a pinned `perf stat -a` group of `branch-instructions` sized from the core begin line must draw a WARN naming `perf`, with `reduced` publishing `-13` on the FLOP total (`fp_ops_retired`, Grace `arm_est_flops`) and re-planning its groups, and `full` keeping its counter plan with no `-13`.
  After the holder ends, `PMU counters free again` must follow within the hold plus 2 collects (`reduced`: `FLOP keys publish again`, then `no other perf_event holder found`), the FLOP total lifetimes must not drop, and a second episode in the same hour must log no second WARN.
  When only `nvidia-powerd` holds counters (GB200), the passive variant needs the WARN naming it, `-13` in `reduced` and none in `full`; any other holder is `NOT_RUN`.

`FP_SLICES_TIMEOUT` (3600), `DRAM_ORACLE_TIMEOUT` (3600) and `PMU_CONTENTION_TIMEOUT` (2700) bound the checks whose windows grow with G or the hold; the others use `EXTRA_CHECK_TIMEOUT` (1800).
Tests: `tests/test_shm_validation_lib.py` (`RotationPlanTests`), `tests/test_node_checks.py`, `tests/test_node_check_scripts.sh`, `tests/test_rpm_debug_shm_verify.sh`.

## Inject faults

Live fault injection (`FAULT_INJECT`, default 1; `FAULT_INJECT=0` skips; release RPMs print a SKIP line) runs last.
`scripts/fault_inject_verify.sh` restarts the DEBUG daemon with `debug_fault_inject` for `FAULT_INJECT_TICKS` (3) cycles after one clean cycle on every injectable point the node has, captures the samples the plan needs, restores the conf (on every exit path), restarts the daemon, waits up to `FAULT_INJECT_WAIT_SECONDS` (900) for its first `full`, and checks:

- the mapped codes land on only the planned keys;
- values come back after release, where the read path does not latch;
- bridgeable gaps keep counters monotonic;
- every site in `sentinel_sites` fired: a never-fired site is a NOTE when `make check` forces its file (`scripts/lib/fault_ci_files.py`) or its collector is not active on the node, else FAIL.

The `debug_fault_inject` conf key forces failures as `point:subject-substring!errno@[delay+]cycles` (`@1+3`: one clean cycle so the rows exist, then three failing ones).
Fault points: `open`, `opendir` (I/O primitives), `perf_open` (event name), `perf_ioctl_enable` and `perf_ioctl_disable` (the self-rotation step; no subject, every rotator on the node), `mad_query` (HCA), `dcgm_fetch`, `nvml_fetch` (the NVML+GPM sample; the next collect uses DCGM), `hwmon_read` (meter name), `scandir` (`host_proc`), `statfs` (`host_tmpfs`) and `net_rebuild_slow` (`host_net`).

Plan rules:

- On x86 the plan adds `perf_open:instructions!16` (`EBUSY`), and with a resolved `cpu_counter_mode` a failed open of one event `fp_ops_retired` sums: the total and that event's key read `PMU_BUSY` for the whole run, never a partial sum.
  On Grace it adds `perf_open:fp_dp_spec!16`.
- When the live schema carries `G=<n>` (a self-rotated core or AMD uncore set), the plan adds `perf_ioctl_enable@1+3`, then `perf_ioctl_disable` after its resume check: the rotated keys read `READ_FAILED` for the collects whose group did not count, and values again after release.
  `ROTATED_OUT` on a key with `G=<n>` is never out of plan.
- `host_ib` points run only when a non-OPA port's `link_layer` is InfiniBand or absent, as the daemon collects, so RoCE-only nodes skip them; `perf_open` is planned from begin.
- The `/sys/class/infiniband` opendir fault runs last and alone: it stops the port walk and its directory latch lasts until the restart.
- With the slow tier a cycle writes either `fast` or `full`, so the capture reads both mirrors, numbers samples by header timestamp, and counts a code when either mirror shows it inside the entry's window; the resume check reads the first `fast` and the first `full` sample after release.
- With `nvidia_gpu` in the schema both GPU points are planned: `nvml_fetch` first, then `dcgm_fetch` after the `nvml_fetch` resume check, so on an NVML+GPM node it fires on the DCGM fallback.
- A fired `nvml_fetch` passes when, after release, every GPU row is still emitted and not frozen at the pre-fault reading, or carries `BACKEND_ERROR` on every key (DCGM unusable); vanished or frozen rows FAIL.
  The DCGM path's `NOT_PRESENT` / `READ_FAILED` / `INVALID_VALUE` keys (GPM-only `tensor_dmma_active`, fields its watch profile lacks) are not out of plan.
- A planned point that `fault_fired` reports with 0 fires (`nvml_fetch` on a DCGM-served node, `dcgm_fetch` when DCGM never fetches) is a NOTE; a daemon without `fault_fired` keeps the FAIL.
- When no planned point fired the layer is `NOT_RUN` (`fault_inject: NOT_RUN` line and `fault_inject` check in the JSON).

DEBUG builds register every `stats_set_missing*` call site in a linker-section registry and write these mirror files:

- `/dev/shm/hpcperfstatsd-debug/sentinels`: each non-OK key as `type dev key code slug errno site first_ts last_ts count`.
- `sentinel_sites`: every site with its hit count.
- `fault_fired`: each configured `debug_fault_inject` entry as `<entry> <fires>` (empty without one).

Each state transition is logged once.
In `make check`, `tests/test_fault_inject_matrix.c`, `tests/test_fault_inject_hw.c`, `_fs.c`, `_cpu.c` and the coverage twins of the collector sentinel tests (all built with `-DDEBUG`) FAIL on any linked failure site never exercised; together they link every src file with a site (`scripts/lib/fault_ci_files.py`, checked by `tests/test_fault_ci_files.sh`).
`scripts/check_sentinel_error_paths.py src` (in `make check`) flags `stats_set(..., 0)` or a silent `continue` / `return` / `goto` after a failed read; intentional cases go in `scripts/check_sentinel_error_paths.allowlist` with a reason.

## Verify the result

### Read the campaign summary JSON

Every run, an early failure included, writes one file per node next to the text reports: `test_runs/monitor/correctness_<host>_<slug>_<UTC>.json` (`scripts/lib/correctness_summary.py`; schema locked by `tests/test_correctness_summary.py`).
Schema version 1 has these fields:

- `schema_version`: `1`; bumped only on a breaking change.
- `generated_utc`: ISO-8601 UTC, seconds.
- `host`: node hostname.
- `arch`: `class` (`intel`, `amd`, `grace`, `other`), `vendor`, `family`, `model` (x86 cpuinfo; Grace implementer / part), `pmu_name` (`cpu/caps/pmu_name`, else `none`).
- `capability_slug`: slug of the installed build (`unknown` before capabilities resolve).
- `rpm_build`: `rpm -q hpcperfstatsd`.
- `debug_build`: `configure.debug` of the capabilities JSON.
- `overall`: `FAIL` when any check FAILs, else `PASS`.
- `counts`: number of checks per status.
- `checks`: every check, always all of them in inventory order, each `{name, layer, status, reason, ratio}` with status `PASS` / `FAIL` / `NOT_RUN` / `SKIP` and `ratio` the daemon / reference ratio (Grace FLOP checks: FLOPs per op) or null.

`NOT_RUN` means the check could not measure (missing source, or not reached after an earlier failure); `SKIP` means it was switched off or does not apply to the build.

### Correctness check inventory

Every correctness check in `HPCPerfStats/monitor`, and whether `rpm_debug_shm_verify.sh` runs it: a check is wired when it runs unattended as root on a compute node in bounded time.
Each entry gives what the check proves, whether it is wired, and its opt-out switch with the summary name (the `checks[].name` value, in JSON order).

- install / service / first full payload: DEBUG RPM installed, `hpcperfstats.service` active, full (and with the slow tier, fast) payloads with rows, slug resolved; the same bounded wait follows every daemon restart.
  Wired: Yes; switch (summary name): always (`preflight`).
- `validate_shm_messages.py` structure: schema, fast and full rows parse against the capability manifest; listend host contract.
  Wired: Yes; switch (summary name): always (`message_structure`).
- value sentinel layers: `$sentinels` banner, allowed codes per key, `NOT_PRESENT` checked against the live source, no key `NOT_UPDATED` twice; BeeGFS RDMA / SDP mounts read `NOT_PRESENT`.
  Wired: Yes; switch (summary name): `STRICT_SENTINELS`, `SENTINEL_PROBE_CHECK` (`sentinels`).
- plausibility: values inside plausible ranges.
  Wired: Yes; switch (summary name): `STRICT_PLAUSIBILITY` (`plausibility`).
- cross-sample: cadence, width-aware `E`-counter monotonicity, bridge validity; the stimulus touches a Lustre mount so the llite source (procfs, else debugfs on Lustre 2.15) must move.
  Wired: Yes; switch (summary name): `CROSS_SAMPLE_CHECK`, `STRICT_CROSS_SAMPLE` (`cross_sample`).
- live spot: emitted values match live `/proc`, `/sys`, `nvidia-smi` reads; `host_power_socket` uses the next fresh `fast` (else `full`) sample, NOTE when none lands within `--spot-check-max-age`.
  Wired: Yes; switch (summary name): `STRICT_LIVE_SPOT_CHECK` (`live_spot`).
- independent read: a live read of the collector's source lies between two emitted values; every `host_ib` counter is sysfs `counters/` (`sw_*`, the only MAD keys, have no host file).
  Wired: Yes; switch (summary name): `INDEPENDENT_READ_CHECK` (`independent_read`).
- consumer parse: sentinels never enter a rate, no negative delta, Codon parity when built.
  Wired: Yes; switch (summary name): `CONSUMER_PARSE_CHECK` (`consumer_parse`).
- golden diff: byte diff against a slug golden.
  Wired: Opt-in; switch (summary name): `GOLDEN_CHECK=1` / `GOLDEN_DIR` (`golden`).
- counter accuracy: daemon memory bytes, FLOPs, instructions, energy vs known loads.
  Wired: Yes; switch (summary name): `COUNTER_CHECK` (`mem_read`, `mem_write`, `mem_socket0`, `flops_dp`, `flops_sp`, `instructions`, `energy_pkg`, `energy_dram`).
- `perf_raw_flops_check.sh`: x86 perf FLOP encodings vs exact GEMM FLOPs, no daemon.
  Wired: Intel / AMD; NOT_RUN on Grace; switch (summary name): `PERF_RAW_FLOPS_CHECK` (`perf_raw_flops`).
- `canary_counter_check.sh --scf`: Grace SCF `dram_cas_*` vs perf on every `nvidia_scf_pmu_<N>` within 5%.
  Wired: Grace; NOT_RUN without SCF PMUs; switch (summary name): `SCF_PERF_CHECK` (`scf_perf`).
- `canary_counter_check.sh --sharing-only`: PMU sharing keys: running share \<= 100% on a quiet node.
  Wired: Yes; switch (summary name): `PMU_SHARING_CHECK` (`pmu_sharing`).
- `canary_counter_check.sh` precision mode: Grace precision slices, `instr_retired` within 5%, FLOPs-per-op ceiling.
  Wired: Grace `cpu_counter_mode full` pass; NOT_RUN on x86 and in the Grace reduced pass (its own `perf stat` is a holder the reduced daemon reacts to); switch (summary name): `FP_SLICES_CHECK` (`fp_slices`).
- `rotation_plan.py`: banner, schema `G=` and begin verdicts against the class rotation table.
  Wired: Yes; switch (summary name): `ROTATION_PLAN_CHECK` (`rotation_plan`).
- `journal_check.py`: `Config:` (or DEBUG `Setting`) lines, begin verdicts, no rotation / split / coverage / contention fault lines; with the spool report, `spool_left_s=` on every hourly line and no `rmq_confirm_timeout` warning.
  Wired: Yes; switch (summary name): `JOURNAL_CHECK` (`journal_check`).
- `measurement/bin/spool_trailer_check.py`: one `%spool v=1` trailer per archived message with valid tokens, warm-up only near a daemon start, no sample archived twice, no gap across the spool step's outage.
  Wired: No: reads the site's raw archive after the visit ([Check the spool trailer on the site](#check-the-spool-trailer-on-the-site)); switch (summary name): None.
- `opa_pma_check.py`: CN5000 STL PMA latch and counters bracket `opapmaquery`; OPA100 ports unlatched; no `opa_mad_fail_delta`.
  Wired: Omni-Path nodes; NOT_RUN without `host_opa` or `opapmaquery`; switch (summary name): `OPA_PMA_CHECK` (`opa_pma`).
- `mux_timer_check.sh`: no `perf_mux_hrtimer_handler` expiry and no local timer interrupt rise with the daemon running.
  Wired: Yes; NOT_RUN with another perf_event holder; switch (summary name): `MUX_TIMER_CHECK` (`mux_timer`).
- `dram_oracle.py`: AMD DRAM rows vs perf on the same `amd_umc_<N>` / `amd_df` events within 2% (UMC) or 5% (DF).
  Wired: AMD; NOT_RUN without those PMUs; switch (summary name): `DRAM_ORACLE_CHECK` (`dram_oracle`).
- `pmu_contention_check.sh`: contention WARN, `-13`, re-plan and release lines with an induced or `nvidia-powerd` holder, one WARN per hour, conf restored.
  Wired: Yes; NOT_RUN with another holder; switch (summary name): `PMU_CONTENTION_CHECK` (`pmu_contention`).
- live fault injection: forced failures map to the planned codes, values recover, gaps bridge, every site fires.
  Wired: Yes; release RPMs SKIP; switch (summary name): `FAULT_INJECT` (`fault_inject`).
- `measurement/bin/verify_grace_scf_imc.sh`: Grace SCF with perf and a transient DEBUG daemon, DCGM cadence, NVSwitch denied.
  Wired: No: stops the service and needs a build tree; switch (summary name): None.
- `validate_stampede3_profile.sh`: validate layers plus the Stampede3 type-presence contract.
  Wired: No: needs `--profile` and repeats this run's layers; switch (summary name): None.
- BeeGFS TCP byte countability: `vfs_*_bytes` equal TCP bytes to the storage servers; RDMA gives `NOT_PRESENT`.
  Wired: Partly (sentinel layer); byte-exact needs a mount and controlled I/O (`tests/test_beegfs_tcp.c`, `test_beegfs_io.c`); switch (summary name): None.
- Lustre llite procfs / debugfs source: opcode stats from procfs, else debugfs; neither gives `NOT_PRESENT`.
  Wired: Partly (cross-sample, sentinels); byte-exact needs a mount and known load; switch (summary name): None.
- `test_rabbitmq_integration.sh`: payloads survive a real broker and the consumer contract.
  Wired: No: needs a broker (`RUN_RMQ_INTEGRATION=1`); switch (summary name): None.
- `check_sentinel_error_paths.py`, `check_fault_ci_files.py`, `check_emitted_variable_names.py`, `check_unsafe_c_patterns.sh`, C unit and fault-matrix tests: source lint and unit contracts.
  Wired: No: `make check` build-tree checks; switch (summary name): None.
- `run_valgrind_check.sh`, `run_cpp_linter.sh`, `cross_compile_test.sh`, `run_warning_gate.sh`, `run_shared_node_static_check.sh`: memory safety, format, foreign builds, warnings.
  Wired: No: build-host gates; switch (summary name): None.
- measurement kit (`run_overhead_profile.sh`, `capture_jitter.sh`, `compare_schema_keys.py`, cadence capture): daemon overhead, jitter, schema keys kept between two runs.
  Wired: No: stops the daemon or compares two runs; switch (summary name): None.
- `catalog_hardware_error_packet.py`, peak SQL checks: Job Detail hardware-error coverage, roofline peaks in `host_data`.
  Wired: No: needs the database; switch (summary name): None.
- `track_cpu_peg.sh`: CPU peg triage bundle.
  Wired: No: a 20-minute capture, not pass / fail; switch (summary name): None.

### Aggregate the campaign matrix

On the dev host, `scripts/correctness_matrix.py test_runs/monitor/campaign` aggregates every node's JSON (directories are searched recursively for `correctness_*.json`; `--class-map HOST=milan-cpu` or `HOST=ls6-h100` maps an operator-picked node) into one matrix.
Both `cpu_counter_mode` passes write JSON with the same file name pattern, so aggregate each pass on its own: the packaged-mode pass over the files outside `cpu_counter_mode_<MODE>/`, and the second pass over `cpu_counter_mode_full/` with `--classes` naming the x86 classes, or `cpu_counter_mode_reduced/` with `--classes` naming the Grace classes and `--mode reduced` (the table then holds only those classes; files of hosts in other classes are listed as ignored).
`--mode <MODE>` applies the expected table's `<class>@<MODE>` rows, such as `fp_slices` NOT_RUN in the Grace reduced pass.
Rows are campaign classes, columns the checks, cells `P 1.00` / `F 0.62` / `N` / `S`.
Only files with `schema_version` 1 and `debug_build` true count, and the newest file per host wins.
`scripts/lib/correctness_classes.tsv` maps hosts to classes (unmapped hosts print as `?<host>`); hosts of one class merge with the worst status winning (FAIL > NOT_RUN > SKIP > PASS).
`scripts/lib/correctness_expected.tsv` holds the expected status per class and check (`P`, `N`, `S`, or `P/N`; override with `--expected FILE`), and every PASS ratio of a counter-accuracy check is re-checked against the `counter_accuracy.py` tolerances.
The run exits 1 on any FAIL, unexpected `NOT_RUN` / `SKIP`, ratio outside tolerance, arch mismatch or class without a file, and 2 on unreadable or invalid input; `--json` prints the result for machines.
Tests: `tests/test_correctness_matrix.py`.

## Troubleshooting

- Sentinel layers report `SKIP`: the capture has no `$sentinels` banner, so it came from a daemon that predates sentinels ([legacy formats](../reference/legacy-formats.md#value-sentinels)); capture again from the current build.
- A check is `NOT_RUN`: read its `reason` in the JSON; it names the missing source (PMU, `perf`, powercap, `taskset`, load kernel) or the earlier failure that stopped the run.
- `== KEEP debug RPM: ...` after `campaign_verify_node.sh`: a step returned non-zero; the line names each step rc, the logs are in `/tmp/hps-cc-<host>/`, and the debug RPM stays installed.
- The hourly release status line adds `sentinels: SLUG=n ...` (tokens emitted per code since the last hour, `sentinels: none` when there were none); a code that keeps rising on a release node points at the collector to check with a DEBUG run.
- To soften a run while debugging, set `CROSS_SAMPLE_CHECK=0 STRICT_PLAUSIBILITY=0 STRICT_LIVE_SPOT_CHECK=0`, or opt out of one sentinel layer with `STRICT_SENTINELS=0`, `SENTINEL_PROBE_CHECK=0`, `INDEPENDENT_READ_CHECK=0` or `CONSUMER_PARSE_CHECK=0`.

## Related

- [RAW_DATA_FORMAT.md](../RAW_DATA_FORMAT.md)
- [Build the RPM](build-the-rpm.md)
- [Profile the daemon](profile-the-daemon.md)
- [About x86 counters and roofline peaks](../explanation/x86-counters-and-roofline.md)
- [Source modules](../reference/source-modules.md)

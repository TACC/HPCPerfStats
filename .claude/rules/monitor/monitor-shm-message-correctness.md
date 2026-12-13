---
paths:
  - "monitor/scripts/build_message_expectations.py"
  - "monitor/scripts/emit_build_capabilities.py"
  - "monitor/scripts/lib/*"
  - "monitor/scripts/lib/**"
  - "monitor/scripts/rpm_debug_shm_verify.sh"
  - "monitor/scripts/validate_shm_messages.py"
  - "monitor/scripts/validate_stampede3_profile.sh"
  - "monitor/tests/expected/capabilities_*"
  - "monitor/tests/expected/capabilities_*/**"
  - "monitor/tests/expected/expectations_*"
  - "monitor/tests/expected/expectations_*/**"
  - "monitor/tests/expected/shm_*"
  - "monitor/tests/expected/shm_*/**"
  - "monitor/tests/fixtures/stampede3_lspci_profiles/**"
  - "monitor/tests/fixtures/vista_lspci_profiles/**"
  - "monitor/tests/test_shm_message_correctness.sh"
---
# Monitor: /dev/shm message correctness

/dev/shm full-message correctness harness - capability slug, validators, goldens

## Scope

- Validates full outbound monitor payloads mirrored under `HPCPERFSTATS_DEBUG_SHM_DIR` (`schema`, `fast`, `full`).
- `host_cpu_hw` keys: when the schema includes `host_cpu_hw`, `validate_shm_messages.py` requires the shared keys (`arm_int8_ops`, `arm_int16_ops`, `arm_est_flops`, scalar SP/DP, cycles, `fp_ops_retired`, `amd_fp_dp_ops`, D6 `pmu_*` times) via `lib/papi_shm_validate.py`, plus `arm_fp_{dp,sp,hp}_spec` (W=64) when capabilities record the aarch64 `arm` backend (`configure.cpu_backend == "arm"`). Grace plausibility compares W=48 `aperf` with W=64 `cpu_clock_est_cycles` modulo 2^48 (monitor-arm-direct-perf). x86 checks follow the publish table (monitor-x86-direct-perf): one event feeds two keys (`instr_retired` = `instr_retired_any`, `aperf` = `cycles_unhalted_core`, `mperf` = `cycles_unhalted_ref`), vendor-only keys are `NOT_PRESENT` on the other vendor (never `NOT_BUILT`), `fp_ops_retired` is the weighted FLOP total on Intel and AMD, and cycle / FLOP lifetimes are bounded by `pmu_enabled_time`. The per-mode check reads the effective mode and the rotation count from the `$cpu_counter_mode <eff> <req> rotated <G>` banner line (an archived `fit` reads as `reduced`; a two-field banner from an older daemon reads as `rotated 1`). No `host_cpu_hw` key may be `-12` under any mode on a current daemon. `-14` (`ROTATED_OUT`) is legal only on keys whose schema entry carries `G=<n>`, and a key never shows more than G-1 consecutive `-14`. `-13` (`PMU_CONTENDED`) is legal only on the mode's FLOP-total keys (`fp_ops_retired`, the Intel `128b_packed_double` / `512b_packed_single` keys, Grace `arm_est_flops`) under `reduced`, and FAILs on any other key or under `full`. An effective `n/a` or no banner line skips the check.
- Out of scope: listend, archive files, RabbitMQ consumer path.
- Requires DEBUG build (`--enable-debug`) for live shm capture (monitor-debug-shm).

## Capability slug

- Emitted by `scripts/emit_build_capabilities.py` -> `<builddir>/monitor-build-capabilities.json` and compile-time header `<builddir>/src/monitor_capability_slug.h` (`MONITOR_CAPABILITY_SLUG`).
- On the wire: `$` property banner includes `$build {capability_slug}` (after `$uptime`) on RabbitMQ schema rotation and DEBUG shm `schema` (shared `stats_format_emit_property_banner`). Missing `$build` is consumer-tolerant (old daemons).
- Slug must match JSON `capability_slug` for that build - do not invent a second algorithm.
- `make capabilities` in configured build tree; `BUILT_SOURCES` regenerates the header before linking `hpcperfstatsd`; `build_static_bundle.sh` invokes `make capabilities` unless `SKIP_CAPABILITIES=1`.
- Slug tokens (omit absent): `arch`, `ver`, `debug`, `hw`, `ib`, `ibdyn`, `nvgpu`, `amdgpu`, `intelgpu`, `lustre`, `beegfs`, `opa`, `opadyn`, CPU backend `x86perf|arm` (`emit_build_capabilities.py`: `configure.cpu_backend` `x86` gives `x86perf`, `arm` stays `arm`; `hw` is in every build; both backends are direct perf with bridgeable chains), `sent<N>` (catalog version, `sent4`), `slowtier0|slowtier1`. Example: `x86_64-ver3.1-hw-ib-nvgpu-intelgpu-lustre-beegfs-x86perf-sent4-slowtier1`.
- Stampede3 fleet signature -> JSON `fleet: "stampede3"` when `ib_mad_dlopen` + `opa_mad_dlopen` + `intel_gpu` and not `amd_gpu` (not a slug token).
- Lonestar6 -> `fleet: "ls6"` when `ib_mad_dlopen` and not `opa_mad_dlopen` / `intel_gpu` / `amd_gpu` / `shared_node`.
- Horizon -> `fleet: "horizon"` when `shared_node_multi_jid` + same IB/GPU shape as ls6 (first shared-node fleet).
- Fixtures use slug in filename: `expectations_<slug>.json`, `tests/expected/shm_{schema,fast,full}_<slug>.txt`.
- Profile-scoped (Stampede3 one-binary x queue): `expectations_<slug>__<profile>.json`, `shm_*_<slug>__<profile>.txt` - profile is host/run identity, not compile identity.
- Validator layer 0: manifest slug must match capabilities JSON; exit 2 on mismatch. Optional `$build` in schema body must match manifest when present.
- CI/integration: exit 77 skip when no goldens for live slug - never fall back to generic golden.

## TACC LSPCI profile fixtures

| System | In-tree path | Profiles |
| --- | --- | --- |
| Stampede3 | `tests/fixtures/stampede3_lspci_profiles/` | `skx`, `icx`, `spr`, `h100`, `pvc`, `amd-rtx` |
| Vista (future) | `tests/fixtures/vista_lspci_profiles/` | `gg`, `gh` |

Registry + type contracts: `scripts/lib/tacc_system_profiles.py`. Operator wrapper (Stampede3 only): `scripts/validate_stampede3_profile.sh --profile <name>`.

## Artifacts

| Local (gitignored) | Committed |
| --- | --- |
| `test_runs/monitor/validate_<slug>_*.txt` | `tests/expected/shm_*_<slug>.txt` |
| `test_runs/monitor/validate_<slug>__<profile>_*.txt` | `scripts/lib/*.py` |
| `test_runs/monitor/shm_snapshot_<host>_<slug>/` | `tests/fixtures/{stampede3,vista}_lspci_profiles/` |

## Data-host runbook

1. Static DEBUG build: `build_static_bundle.sh` with `--enable-debug` -> `make -C .build-static capabilities`.
2. Debug RPM: `prepare_rpmbuild_dirs.sh --debug-build` -> `rpmbuild ... && ./scripts/rpm_debug_shm_verify.sh` (install main RPM, validate shm). Debug `%install` stashes `monitor-build-capabilities.json` under `rpmbuild/debug-verify/` so verify works after EL10 rmbuild deletes `BUILD/`.
3. Run daemon; read `schema`/`fast`/`full` from shm.
4. `build_message_expectations.py --capabilities … --shm-dir … --enable-slow-tier … [--profile …] --out expectations_<slug>[__<profile>].json`.
5. `validate_shm_messages.py --capabilities … --manifest … --shm-dir … [--profile …]` (optional `--report` under `test_runs/monitor/`).
6. Stampede3 fleet (one binary x six queues): on each queue class node, `./scripts/validate_stampede3_profile.sh --profile <skx|icx|spr|h100|pvc|amd-rtx>`.
7. Cross-sample (L5): default on in `rpm_debug_shm_verify.sh` / `validate_stampede3_profile.sh` (`CROSS_SAMPLE_CHECK=0` to disable). Captures two shm reads using active `/etc/hpcperfstats/hpcperfstats.conf` timing (debug RPM: `sample_freq=30`, `sample_freq_slow=60`); checks header timestamp cadence and schema `E` counter monotonicity. Monotonicity is width-aware: a `W<64` key is emitted modulo 2^W, so a drop whose forward distance is under 2^(W-1) is a wrap, not a decrease (Grace `aperf` wraps 2^48 in ~26 h per core). CI: `--cross-sample-fixture-dir tests/expected/cross_sample_fixture`.

## Debug verify defaults

| Check | Default | Opt-out / opt-in |
| --- | --- | --- |
| Cross-sample | on | `CROSS_SAMPLE_CHECK=0` |
| Strict live spot | on | `STRICT_LIVE_SPOT_CHECK=0` |
| Strict plausibility | on | `STRICT_PLAUSIBILITY=0` |
| Strict cross-sample | on (with cross-sample) | `STRICT_CROSS_SAMPLE=0` |
| Golden byte diff | off | `GOLDEN_DIR=/path`, `GOLDEN_DIR=auto`, or `GOLDEN_CHECK=1` |
| Allowed-sentinel manifest | on (strict) | `STRICT_SENTINELS=0` |
| Sentinel capability/probe consistency | on | `SENTINEL_PROBE_CHECK=0` |
| Persistent `-1` (NOT_UPDATED in two captures) | on (FAIL, names the site) | none: an instrumentation gap is always a bug |
| Independent-read cross-check | on | `INDEPENDENT_READ_CHECK=0` |
| Sentinel bridge validity | on (with cross-sample) | follows `CROSS_SAMPLE_CHECK` |
| Fault-injection matrix + site coverage | on in `rpm_debug_shm_verify.sh` (DEBUG RPM) | `FAULT_INJECT=0` |
| Consumer-parse E2E | on when the repo `.venv` is present | `CONSUMER_PARSE_CHECK=0` |

When golden is opted in, verify resolves `${MONITOR}/tests/expected` (or the given path) and passes `--golden-dir` only if matching `shm_*_<slug>[__profile].txt` files exist; otherwise prints WARN and continues.

## Value sentinel layers

Contract: monitor-value-sentinel-contract. `lib/row_validate.py` accepts `-n` only for a catalog code (`lib/sentinel_catalog.py` reads `src/stats_sentinel.h`); `payload_parse.metric_value_at_key` returns None for a sentinel and `metric_sentinel_at_key` returns the code, so value layers never see codes. Without a `$sentinels` banner (pre-sentinel archive or synthetic fixture; current daemons always print it) the sentinel layers SKIP and any sentinel token FAILs (`lib/sentinel_validate.py`). The manifest's `allowed_sentinels` / `expect_not_built` come from `build_message_expectations.py`. Cross-sample skips the monotonic check across a non-bridgeable gap and FAILs a bridgeable gap whose next value dropped (mod 2^W) on every slug, `host_cpu_hw` included. `scripts/consumer_parse_check.py` runs a capture through the consumer's Python parse and, when the extension is built, Codon parity (SKIP otherwise). Slug goldens are checked by `tests/test_shm_message_golden.sh` (exit 77 without a golden).

## Cross-sample flags

| Flag | Purpose |
| --- | --- |
| `--cross-sample-check` | Poll for second snapshot; cadence + E-key monotonic checks |
| `--cross-sample-wait-full` | Also wait for `full` tier advance |
| `--conf PATH` | Override active conf (default: discover from running daemon / systemd) |
| `--cross-sample-fixture-dir` | Deterministic `t0/`/`t1/` + `fixture_timing.json` (CI; no stimulus) |
| `--strict-cross-sample` | Promote cadence/monotonic WARN to FAIL |
| `--no-cross-sample-stimulus` | Disable live CPU+/tmp(/Lustre) stimulus during capture (default: on for live) |

Live cross-sample fails on an `E` key that decreased, on a `host_cpu_hw` CPU whose E keys
are all flat at 0 (PMC not counting), and on must-move canaries that did not advance after
stimulus. Any other flat `E` key is one `NOTE ... (expected when idle)` line with per-type
counts, never a WARN: idle disks, cores without user time (pre-3.1 overlay builds counted user mode),
idle GPUs and unused NUMA nodes legitimately keep counters flat (c122-018 2026-11-09).

Debug RPM installed conf is never the git `src/hpcperfstats.conf` template (600s slow tier); validator reads the installed file or daemon `-c` path.

## Tests

- C: `test_stats_buffer_debug_shm.c`, `test_debug_shm_schema_mirror.c` (monitor-debug-shm).
- Shell: `test_shm_message_correctness.sh` (slug-aware), `test_validate_stampede3_profile.sh`.
- Python via repo `.venv` (python-venv-enforcement): `test_shm_validation_lib.py` (emitter fleet tokens, profile contracts, fixtures).

Cross-links: monitor-collect-tier-gating, monitor-schema-keys-headers, monitor-c-testing-standards, test-runs-output-directory, monitor-shm-validation-probe-parity (collector ↔ probe sync).

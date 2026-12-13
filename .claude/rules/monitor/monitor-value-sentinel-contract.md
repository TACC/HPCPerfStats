---
paths:
  - "monitor/scripts/check_sentinel_error_paths.*"
  - "monitor/scripts/check_sentinel_error_paths.*/**"
  - "monitor/scripts/lib/sentinel_*.py"
  - "monitor/scripts/lib/sentinel_*/**/*.py"
  - "monitor/src/**"
  - "monitor/tests/test_fault_inject_matrix.c"
  - "monitor/tests/test_stats_sentinel_catalog.c"
  - "monitor/tests/test_stats_set_missing.c"
---
# Monitor: value sentinel contract

Monitor value sentinels - a key that was not read emits a catalog code, never a stale value or 0; codes are append-only; every failure path is linted, registered and fault-tested

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory. It triggers on every `src/**` edit because every collector read is a possible sentinel site.

Catalog: `src/stats_sentinel.h` (X-macro, wire code `-n`). Consumer mirror: `hpcperfstats/lib/monitor_sentinel.py`. Prose: `docs/RAW_DATA_FORMAT.md` (catalog, wire, banner) and `docs/how-to/run-correctness-campaign.md` (validators, fault injection). Sentinels are always on: the `$` banner always carries `$sentinels <STATS_SENTINEL_CATALOG_VERSION>` (now 4), followed by `$cpu_counter_mode <effective> <requested> rotated <G>`, and the capability slug carries `sent<N>` (`sent4`). Code 12 `DISABLED` decodes archives; current daemons never emit it. Code 13 `PMU_CONTENDED` (catalog 3): another program takes the core PMU counters on this CPU, so the value would be a multiplexed estimate. It is transient and non-bridgeable, and is emitted only on the mode's FLOP-total keys (`fp_ops_retired` and, on Intel, the per-width keys of its members; `arm_est_flops`) under effective `cpu_counter_mode reduced`. Any other failure of a FLOP event wins over it (`stats_sentinel_merge`).

## Laws

1. An emitted `0` means "read, and it was 0". A key the collector could not read this cycle gets `stats_set_missing` / `stats_set_missing_all` / `stats_type_set_missing_all` with a catalog code - never `stats_set(..., 0)`, never the previous value, never a silent `continue`/`return`. Map errno with `stats_sentinel_for_errno`. Keys left untouched by a collect are NOT_UPDATED (`stats_type_mark_not_updated`).
2. Codes are append-only. Never renumber, reuse or remove an entry; keep `n <= 255` (one byte of state) and the one-entry-per-line `X(...)` layout (a drift test parses it). Appending a code bumps `STATS_SENTINEL_CATALOG_VERSION` and lands in the same task in `monitor_sentinel.py`, the Codon literals in `hpcperfstats/dbload/codon/feed_collapse.py`, `scripts/lib/sentinel_catalog.py`, `monitor/python/hpcperfstats_raw/wire.py` and the sentinel table in `monitor/docs/RAW_DATA_FORMAT.md` (monitor-raw-data-format-docs), then rerun `HPCPerfStats/scripts/docs/gen_monitor_variables_consumer_map.py` (its consumer table reads `monitor_sentinel.py`). `test_stats_sentinel_catalog.c` and the drift tests must pass.
3. Consumer first, one wire. The consumer must decode every catalog code (code 12 included) before a monitor that emits it is deployed (`monitor-consumer-schema-migration.md`). There is no legacy value wire and no conf switch for one: a leftover `emit_value_sentinels` conf line logs one info per process (one WARN when its value is 0) and is ignored. Readers and validators keep the path for captures without `$sentinels` (pre-sentinel archives, `tests/expected/synthetic_fixture/`), where no value is negative. The slug's `sent<N>` is compiled into `MONITOR_CAPABILITY_SLUG` by `scripts/emit_build_capabilities.py`.
4. Bridgeable vs chain-breaking is a reader property. Codes `{1,3,7,8,9,14}` are bridgeable only because the counter keeps running across the gap (lifetime counters re-read on recovery), or, for `ROTATED_OUT` (14), because the group's next active read is wall-scaled to span the gap. A reader that resets, re-bases or loses activity across a gap must emit a non-bridgeable code (for example `NOT_SCHEDULED` or `COUNTER_RESET`) instead. The cross-sample bridge-validity check FAILs a violation on every build: both CPU backends (`x86perf` and `arm`) read lifetime counters that bridge a gap, so no slug downgrades a `host_cpu_hw` violation to a note, and an `x86perf` build allows no `NOT_BUILT` on `host_cpu_hw`.
5. Accumulated keys never publish a partial sum. Multi-source keys (Lustre OSC/MDC across OBDs) merge with `stats_accumulate`, which keeps a failed source's code; BeeGFS publishes `NOT_PRESENT` when any storage connection is not TCP-countable (RDMA/SDP).
6. Prune only transient rows. Only types that set `st_prune_untouched` (today `proc`) free rows nobody touched this cycle; real devices keep emitting `-1` so a missing device stays visible.
7. Every failure path is linted, registered and fault-tested. `scripts/check_sentinel_error_paths.py` runs in `make check` and pre-commit; an allowlist entry needs a reason. In DEBUG every setter call site registers in the `stats_sentinel_sites` linker section; every `test_fault_inject_*` target (built with `-DDEBUG` in every build; twins add `tests/test_site_coverage.c`) FAILs on any linked site that never fired, and `scripts/lib/fault_ci_files.py` lists the files they cover; `test_fault_ci_files` FAILs when a `src` file with a site is missing from that list. A new collector file with sites therefore needs a fault target in the same task. `rpm_debug_shm_verify.sh` (`FAULT_INJECT`, default on) checks the live daemon: a never-fired site FAILs unless its file is CI-covered or its collector is inactive on the node (both NOTE). Fault points (`STATS_FAULT`) compile to 0 in release; a release `hpcperfstatsd` carries no provenance, site-registry or fault symbols.
8. Release logging stays one hourly line. `monitor_release_sentinel_summary` adds `sentinels: SLUG=n ...` (or `none`) to the hourly status; no per-tick output (`monitor-debug-vs-symbols.md`).
9. `DISABLED` and `ROTATED_OUT` are configuration, not failure. A key is never `DISABLED` (12) for lack of counters: every class-row event opens, and a set that does not fit is self-rotated (`monitor-x86-direct-perf.md` law 2). A key whose perf group is not counting this collect gets `ROTATED_OUT` (14, catalog v4, bridgeable). A failed open or read keeps its errno code. The hourly release summary (law 8) counts neither 12 nor 14. The validators' slug layer (`allowed_sentinels`) lists `ROTATED_OUT` as a candidate on the types that self-rotate (`host_cpu_hw`, AMD uncore) and the banner layer allows it only on keys whose live schema entry carries `G=<n>`, and `PMU_CONTENDED` only on the FLOP-total members under effective `reduced` (`scripts/lib/sentinel_validate.py`, `scripts/lib/papi_shm_validate.py`). `DISABLED` stays in the catalog (append-only) for archived data.

## Tests

- C: `test_stats_sentinel_catalog.c`, `test_stats_set_missing.c`, `test_collect_sentinels.c`, `test_fault_inject_{matrix,hw,fs,cpu,x86_uncore}.c` plus the `test_fault_inject_*` twins (incl. `test_fault_inject_x86_publish`, `test_fault_inject_power`), `test_site_coverage.c`, `test_debug_shm_sentinels.c`, per-collector sentinel tests (`test_ib_sentinels.c`, `test_x86_core_perf.c` / `test_x86_core_perf_bridge.c` / `test_cpu_counter_x86_publish.c` / `test_x86_uncore_perf.c` / `test_x86_rapl.c`, `test_gpu_power_sentinels.c`, `test_proc_prune_vanished.c`, `test_lustre_osc_shared_sum.c`, `test_lustre_zero_fill.c`, `test_beegfs_io.c`).
- Scripts: `test_check_sentinel_error_paths.sh`, `test_fault_ci_files.sh`, `test_fault_inject_verify.sh`, `test_shm_message_correctness.sh`, `test_independent_read_check.sh`, `test_consumer_parse_shm_capture.sh`, `test_shm_validation_lib.py`.

## Overlap

- `monitor-shm-message-correctness.md` - validator layers and verify defaults for sentinels.
- `monitor-debug-shm.md` - DEBUG `sentinels` / `sentinel_sites` files.
- `monitor-arm-direct-perf.md` (law 9) and `monitor-xpum-integration.md` - backend-specific code mapping.
- `monitor-consumer-schema-migration.md` - rollout order.
- Consumer side: `.claude/rules/host-data-value-sentinel-contract.md`.

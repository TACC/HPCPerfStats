---
paths:
  - "hpcperfstats/analysis/metrics/lib/columnar/jobframe.py"
  - "hpcperfstats/analysis/metrics/lib/metrics.py"
  - "hpcperfstats/analysis/metrics/lib/sentinel_*.py"
  - "hpcperfstats/analysis/metrics/lib/sentinel_*/**/*.py"
  - "hpcperfstats/dbload/codon/feed_collapse.py"
  - "hpcperfstats/dbload/codon/feed_collapse_capi.py"
  - "hpcperfstats/dbload/codon/pyext_ft_init.c"
  - "hpcperfstats/dbload/lib/host_data_jstamp_delta_repair.py"
  - "hpcperfstats/dbload/lib/ingest_coverage.py"
  - "hpcperfstats/dbload/lib/monitor_mark_side_ingest.py"
  - "hpcperfstats/dbload/lib/sync_timedb_parsing.py"
  - "hpcperfstats/lib/monitor_sentinel.py"
  - "hpcperfstats/site/lib/machine/admin_monitor_telemetry_health.py"
  - "hpcperfstats/tests/test_host_data_value_reader_sentinel_gate.py"
  - "hpcperfstats/tests/test_sentinel_parse_delta.py"
---
# host_data value sentinel contract

Monitor value sentinels in host_data - value < 0 is never data; one validity gate per read path; Codon/CPython parity for ingest

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

The monitor emits `-<n>` instead of a value when a key could not be read (catalog: `monitor/src/stats_sentinel.h`, mirror: `hpcperfstats/lib/monitor_sentinel.py`, consumer table: `docs/reference/monitor-variables-consumer-map.md` -> *Value sentinels*, generated from the mirror). Ingest stores the code in `host_data.value`. An emitted `0` always means "read, and it was 0".

## Laws

1. `value < 0` is never data. No reader may sum, average, max, plot, or difference a negative `host_data.value`. Rates and deltas are non-negative by construction, so the sign is the only flag; there is no separate validity column.
2. One validity gate per read path. SQL readers filter `value >= 0` (or split with `CASE WHEN value >= 0`); columnar readers use `JobFrame.sentinel` (int16 codes; `value` is NaN at those rows). Do not add a second ad-hoc gate downstream of one that already ran. `test_host_data_value_reader_sentinel_gate.py` scans readers; a new reader of `host_data.value` must pass it.
3. Ingest semantics live in both engines. Bridging (at most `ingest_sentinel_bridge_max_missed_samples`; bridgeable codes `{-1,-3,-7,-8,-9,-14}`; `-14` `ROTATED_OUT` rows do not count against that limit, but at most G-1 consecutive `-14` per key bridge (G from the key's schema option `G=<n>`), and a longer `-14` run or a job id change inside the gap breaks the chain; the `host_cpu_hw` likwid override: a monitor 3.0 `$build` slug with `likwid` and no `x86perf`, or no `$build` line, is unproven and never bridges `host_cpu_hw` (kept for 3.0 hosts and archived history), while 3.1 x86 builds read perf directly, carry `x86perf` (never `likwid`) and bridge (`monitor_sentinel.bridge_proven`, Codon `_header_bridge_flag`; tests in both corpora use a real 3.1 slug); a `$` header or restart inside the gap breaks the chain), collapse (sum valid devices only; an all-sentinel key restores its modal code, lowest magnitude on ties, replacing reducer leftovers) and the bridged arc are implemented in `sync_timedb_parsing.py` and `dbload/codon/feed_collapse.py`. Change both in the same task, keep the `test_codon_parity_registry.py` rows and the `test_sentinel_parse_delta.py` corpora green, and bake (`test_codon_canonical_parity.py` under `--ft`) before calling it done (`codon-python-parity-contract.md`).
4. Carry shape and reserved keys. Counter carry entries are 6-tuples `(value, wid, mult, time, missed, broken)`; an entry whose trailing gap holds ROTATED_OUT (-14) rows carries two more values `(rot_run, 1.0)`. Reserved keys begin with NUL: `"\0build\0"+host`, `"\0restart\0"+host`, `"\0header\0"` (bare = window-cut pending, +host = listend pending), `"\0cfg\0bridge_max"`, `"\0jid\0"+host` (last job id, 32-bit FNV-1a) and `"\0jobchg\0"+host` (last 8 job-change times). Carry keys cross the Codon C API with an explicit length, never as NUL-terminated strings (the pyext once truncated them).
5. The side table rides the marks path, not the host_data transaction. `host_sentinel_summary` rows come from `kind=sentinel` marks persisted in `persist_monitor_marks`. Writes are idempotent: replays and split flushes merge into one run when `prev` matches the stored end; a device-count change starts a new row. Failures and lost retries log at ERROR, never WARNING.
6. Audience split per request. Researchers see only `RESEARCHER_VISIBLE_CODES` (`{-2, -12}`: NOT_PRESENT and DISABLED, both static and never bridged) as no-data reasons on Job Detail, with the staff note on the monitor setting stripped (`sentinel_reasons.researcher_reason`); staff views (telemetry health, admin) see every code. `-14` is transient and staff-only (never researcher-visible). Decide per endpoint, not per code site.
7. Every per-sample reader uses the fold's sample states, not a per-row drop. A `(host, time)` sample (per device for per-device sums) is valid, bridged, or a gap; one unreadable summed event makes the whole sample a gap, never a partial sum. Static-kind codes are absent counters, not gaps. The 5-minute fold (`sentinel_samples`) and every other per-sample sum (`FrameIndex.sum_per_sample` via `sentinel_sample_mask`: plots, Type Detail, peaks, `avg_cpuusage`) share the rule. Interior transient gaps are interpolated for the fold and for series readers within `metrics_sentinel_fill_*`; peaks are never filled (`update-metrics-columnar-codon-contract.md` law 5).
8. Codes are append-only. Never renumber, reuse, or remove a code. Add a code to `stats_sentinel.h`, `monitor_sentinel.py`, the Codon literals in `feed_collapse.py`, and the wire table in `monitor/docs/RAW_DATA_FORMAT.md` in one task, then rerun `scripts/docs/gen_monitor_variables_consumer_map.py`; the catalog drift test, `test_stats_sentinel_catalog.c`, and the Codon literals test must all pass.

## Overlap

- `host-data-real-values-only.md` - ingest writes only real readings to `host_data`; inference lands in update_metrics outputs.
- `codon-python-parity-contract.md` - engine parity mechanics (registry, bake).
- `sync-timedb-parsing-collapse-vectorization.md` - collapse vectorization and carry layout.
- `gpu-host-data-source-priority.md` - DCGM blank-family sentinels are a separate, GPU-specific convention.
- `update-metrics-columnar-codon-contract.md` - JobFrame and golden corpus (`sentinel` defaults to zeros when absent).
- Monitor side: `.claude/rules/monitor/monitor-value-sentinel-contract.md`.

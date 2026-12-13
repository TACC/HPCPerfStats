---
paths:
  - "hpcperfstats/dbload/codon/**"
  - "hpcperfstats/dbload/codon/feed_collapse.py"
  - "hpcperfstats/dbload/lib/host_data_percore_collapse.py"
  - "hpcperfstats/dbload/lib/monitor_mark_side_ingest.py"
  - "hpcperfstats/dbload/lib/monitor_naming/canonical.py"
  - "hpcperfstats/dbload/lib/sync_timedb_codon_bridge.py"
  - "hpcperfstats/dbload/lib/sync_timedb_parsing.py"
  - "hpcperfstats/site/lib/machine/management/commands/collapse_percore_host_data.py"
  - "hpcperfstats/tests/test_codon_*.py"
  - "hpcperfstats/tests/test_codon_*/**/*.py"
  - "hpcperfstats/tests/test_keep_dev_type_set_parity.py"
  - "hpcperfstats/tests/test_sync_timedb.py"
  - "hpcperfstats/tests/test_sync_timedb_codon_bridge.py"
  - "tests/experiments/codon/**"
---
# sync_timedb Parsing Collapse Vectorization

sync_timedb parsing multi-dev metric collapse must use native agg or shared vectorized helpers, never groupby.apply

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Multi-`dev` metric collapse in ingest parse (`_collapse_stats_with_deltas` and helpers) must use the fastest available vectorized path. Per-group `groupby.apply` is a known ~50x regression on GPU ingest workloads. The same hot-path discipline applies to counter/arc carry state and streaming resume.

## Forbidden

- `DataFrame.groupby(...).apply(...)` for multi-`dev` metric collapse in the ingest parse path.
- Parallel collapse logic in `sync_timedb.py` - all routes go through `_collapse_stats_with_deltas`.
- Carry-state loops of the form `for key, group in groupby(...): last = group.iloc[-1]` or `first_rows.iterrows()` + `.at[...]` / per-row `index.get_loc` in `_apply_counter_deltas` / `_apply_arc_and_finalize` (RC-4; production py-spy hit in `fast_xs` / `find_common_type`).
- Streaming resume that fast-forwards with bare `fd.readline()` without feeding skipped lines through the parser (RC-0; empty `schema` silently drops every hardware stats line).
- Per-event `dict` / `{**rec}` / `DataFrame.from_records` on the hardware emit hot path - compile `!` schema once and append columnar lists.
- Extra pandas `.copy()` / `.astype(str)` / object-string `groupby` when native `sum(min_count=1)`, integer/category keys, or unix seconds until ORM suffice.
- Re-parsing `W=`/`U=` schema tokens on every value token.
- Per-line `zip(*compiled)` in `_append_compiled_stats_columns` - compiled schema must be parallel arrays (`events` / `wids` / `mults` / `units`) extended directly.
- `cols["value"].extend(float(v) for v in vals)` generator extend - materialize `[float(v) for v in vals]` once then extend.
- Prefilling every `HOST_PROC_KEYS` entry to `None` on each proc sample - sparse rows omit missing keys; `@fast` slow keys stay absent (never invent 0).
- `build_stats_dataframes` round-trip `DataFrame` -> `to_dict(orient="records")` -> peak-merge -> `DataFrame` - peak-merge the proc list, then one frame.
- Append-all `host_proc` samples then batch `dedupe_proc_stats_peak_merge` on the ingest hot path - online-collapse by `(jid, host, proc)` during `feed_line` (`_proc_by_key` / `take_proc_stats`); keep batch dedupe only for non-parser list inputs.
- Calling `schema_key_basename` on every proc sample - compile bare names at `!` into `schema_bare` / `schema_fast_bare`.
- Decoding ASCII under `_stats_file_read_lock` on rb streaming readers - use `_read_stats_line_batch_decode_after_lock` (bytes under SH, `_decode_stats_readline` after release).
- Adding Polars, PyArrow, or numba as runtime parse engines before a logged host/pipeline flamegraph shows leftover exclusive time in `feed_line` / `split` / `float`.
- Shipping a Cython `.so` by default; dual-ABI bake is required if a later gate still shows ASCII split/float as the bottleneck.

## Required - use the fastest available method

| Collapse need | Required approach |
| --- | --- |
| Sum across devs (`min_count=1`) | `_groupby_sum_min_count` |
| Keep-`dev` types (`KEEP_DEV_COLLAPSE_TYPES`: GPU `nvidia_gpu` / `amd_gpu` / `intel_gpu` plus `host_power_socket`) | Collapse group cols include `dev` (`_COLLAPSE_GROUP_COLS_WITH_DEV`) - keep per-device rows; GPUs sum/mean/max/OR only within a device, `host_power_socket` (`_KEEP_DEV_NON_GPU_TYPES`) is a plain per-socket `_groupby_sum_min_count` (never the NVIDIA kinds). Every other type on whole-node (unstamped) jobs uses `_COLLAPSE_GROUP_COLS` (no `dev`) and sets `dev=''` on output (CPU, CCM, host rows sum across devices), except shared-node stamps `dev` starting with `j:`: those group with `dev` and keep the stamp so two jobs at one second do not merge. The Codon port (`collapse_full_cols`) cuts `j:` stamps first, keeps `dev` for `KEEP_DEV_TYPES`, and blanks the rest before grouping to match. |
| Event-dispatched standard reducers (sum/max/mean) | Partition by event class -> `groupby.agg` with native reducers |
| Bitwise OR (`clocks_event_reasons`) | Duplicate keys: `_nvidia_bitwise_or_values` (`numpy.bitwise_or.reduce`) on the OR slice only. Unique keys: one column mask (NaN or DCGM blank -> 0.0; finite -> uint64 bit pattern) with no per-group call |
| Custom reducer (DCGM cluster-mean, dynamic gap) | `_collapse_dcg_cpu_power_vectorized` - explicit `for key, group in grouped` + NumPy `_cluster_mean_sum_sorted` (`reduceat`), not `apply` |
| New metric type / event class | Extend typed router in `_collapse_stats_with_deltas`; add equivalence test vs apply reference |
| Last-row-per-group carry (`carry.raw` / `carry.arc`) | `groupby(...).tail(1)` + array extract into packed 6-tuples (`(value, wid, mult, time, missed, broken)`, plus `(rot_run, 1.0)` when the trailing gap holds ROTATED_OUT (-14) rows / arc unix seconds; sentinel bridge fields and reserved NUL carry keys per `.claude/rules/host-data-value-sentinel-contract.md`) - never `group.iloc[-1]` per group or per-row inner dicts |
| First-row carry application | Index-aligned / mapped assignment (`.loc[...]` once) - never `iterrows()` + `.at[...]` or per-row `index.get_loc` |
| Streaming resume offset | Feed every line from offset 0 through `feed_line` / `feed_lines`; gate emission with parser `start_idx` (same as `parse_stats_lines`). Physical `readline` skip is forbidden. |

Arc continuity (`_ARC_GROUP_COLS`) includes `dev` so multi-GPU rates stay per-device. Node-level summary plots sum across devices in `ColumnarJobTable.get_aggregate`.

## Keep-`dev` type sets (D34, monitor round 2)

"Which stats types keep their hardware `dev`" used to live in four hand copies of the GPU list (`sync_timedb_parsing.py`, `codon/feed_collapse.py`, `monitor_mark_side_ingest.py`, `host_data_percore_collapse.py`). There is now one canonical module, `hpcperfstats/dbload/lib/monitor_naming/canonical.py`, with two sets:

| Set | Members | Used by |
| --- | --- | --- |
| `GPU_STATS_TYPES` | `nvidia_gpu`, `amd_gpu`, `intel_gpu` | shared-node stamping only (`_shared_row_dev`, `shared_dev_for_row`), DCGM blank filters, job-scoped GPU allowlist (`job_table._GPU_TYPES`, `job_host_data_scope._GPU_HOST_DATA_TYPES`) |
| `KEEP_DEV_COLLAPSE_TYPES` | GPU set + `host_power_socket` | collapse split (`_collapse_stats_with_deltas`), Codon `collapse_full_cols`, per-core repair (`percore_mask`, `collapse_percore_host_data`) |

- The Codon compile unit cannot import Python modules: `feed_collapse.py` keeps literal mirrors `GPU_TYPES` and `KEEP_DEV_TYPES`, locked by `hpcperfstats/tests/test_keep_dev_type_set_parity.py` (set equality, every Python copy `is` the canonical object, all three collapse sites keep `host_power_socket` `dev`, stamping still matches GPUs only, a `-` payload keeps socket `dev` with no `j:` stamp).
- A new keep-`dev` type updates, in the same task: `KEEP_DEV_COLLAPSE_TYPES`, the Codon `KEEP_DEV_TYPES` mirror, the parity test, and the collapse branch (plain sum vs NVIDIA kinds). Never add a type-name literal set to any other module; import the canonical set.
- Adding a type to `KEEP_DEV_COLLAPSE_TYPES` does not make it a GPU for shared-node stamping. Whether a type rides per-jid payloads is decided by the monitor's `job_emit_filter.c` (`is_gpu_type` / `is_cpu_type` / `host_mem_job`); every unlisted type goes to the node-wide `-` payload (D38), so a node-wide keep-`dev` type (`host_power_socket`) is never `j:` stamped. Consumers sum keep-`dev` rows by `dev` per (host, time), never value-dedup.

## Resume state integrity (RC-0)

Any parse that resumes at a mid-file line index must accumulate schema/state from the prefix. Reference: `parse_stats_lines` feeds all lines and gates only the digit-timestamp branch on `i >= start_idx`. The streaming entry point `parse_stats_file_streaming_incremental` (and the test-tree reference `parse_stats_file_streaming`) must match that contract. Callers must not `lines[start_idx:]` then parse with `start_idx=0` - that drops the `!` schema on small-file payload resume.

## Carry deltas: one wrap and one scale

`_apply_counter_deltas` carry assignment stores unscaled `value - prev`. Wrap (`wid`) and `* mult` run once on the full delta column. Carry deltas are unscaled until that single wrap + `* mult`. Scaling inside the carry loop double-applies `mult` (legacy `U=64B` MBW/CAS) on chunked ingest and listend.

## DCGM blanks

`_cluster_mean_sum_sorted` must nan-out DCGM blanks (`nan_out_dcgm_numeric_blanks`) before the finite filter. A `2**47` blank is missing telemetry, not a ~1.4e14 W cluster.

Rows that can carry DCGM blanks (`nvidia_gpu`, and `host_cpu_hw` / `cpu_counter_metrics` rows with a DCGM CPU power gauge event) have blank values set to NaN before the counter delta in both engines: `_apply_counter_deltas` writes NaN into the frame's `value` right after the resend dedupe (the plain, `_sentinel_deltas` and carry paths all read it), and `apply_counter_deltas_cols` reads `v` as NaN. No delta, bridged delta or carry comes from a blank. Regression: `test_sync_timedb_parsing_dcgm_blank.py`, `test_codon_dcgm_blank_parity.py::test_counter_delta_blank_parity`.

## Payload parsed row counts

Payload meta (`_parse_stats_file_payload_impl` / `_parse_stats_file_payload_impl_streaming`) must set `stats_rows_parsed` from `stats_payload_row_count` before collapse; it is reported beside `stats_rows`, and a file is quarantined as empty only when it and the proc count are both 0. Zero-host marks gate on host rows written (`stats_rows`), not on the parsed count (`.claude/rules/sync-timedb-persistence-contract.md` RC-0). Do not change the incremental combined path, which already accumulates parsed counts.

## Sample-header `jid` on host_data

Digit-line jobid belongs on stats `tags` (same value as proc `tags2`). Collapse helpers preserve `jid` with `"first"` when the column is present (`_optional_jid_first_agg`); do not add `jid` to `_COLLAPSE_GROUP_COLS*` (DB uniqueness stays time/host/type/event[/dev]). Empty delta frames include `jid`. ORM maps `"-"` -> NULL.

## Canonical helpers (`sync_timedb_parsing.py`)

- `_collapse_stats_with_deltas` - single entrypoint
- `_groupby_sum_min_count` - rest + NVIDIA sum/default slices
- `_collapse_nvidia_gpu_vectorized` - NVIDIA event-class native aggregations
- `_collapse_dcg_cpu_power_vectorized` - DCGM explicit group loop
- Apply-references `_collapse_nvidia_gpu_group` / `_collapse_dcg_cpu_power_gauge_group` and the whole-file `parse_stats_file_streaming` live in the test tree (`hpcperfstats/tests/sync_timedb_parsing_reference.py`), not in this module
- `_apply_counter_deltas` / `_apply_arc_and_finalize` - vectorized carry continuity for incremental flush; carry deltas unscaled until wrap + `* mult`; keep unix seconds until `to_pydatetime_or_none`
- `_compile_schema_tokens` - SoA (`events`/`wids`/`mults`/`units`); `_append_compiled_stats_columns` extends without `zip(*compiled)`
- `_compile_schema_bare_names` / `schema_bare` - proc basenames compiled at `!`
- `_read_stats_line_batch_decode_after_lock` - rb batch under SH; decode after release
- `IncrementalStatsParser` - compiled schema SoA + columnar `_stats_cols`; `take_stats_columns()` for production flushes; `parse_stats_lines` records adapter for tests
- `stats_payload_row_count` - parsed (pre-collapse) row count reported as `stats_rows_parsed`
- INI-gated parse-stage holds (`_held_parse_stage` / `PARSE_STAGE_HOLD_KEYS`) - measurement only; `build_df_s` is derived from `proc_merge_s`+`hw_df_s`+`proc_df_s`; never wrap the whole builder in an outer `build_df` hold
- Parse-stage campaign totals: `_add_parse_stage_s` updates the per-file ContextVar only; take `_parse_stage_campaign_lock` only in `_flush_parse_stage_campaign_from_file_acc` / campaign snapshot (never per nested hold exit on the feed line path). Nested `_held_parse_stage` must be exclusive (pause outer) so `feed_s` + `proc_merge_s` do not double-count wall

## New collapse / carry behavior

Add or extend an equivalence test (`vectorized` vs apply / row-wise reference or golden fixture) per `.claude/rules/every-error-regression-test.md` before merge.

## Overlap

- `.claude/rules/bugfix-and-perf-change-playbook.md` - perf change verification
- `.claude/rules/host-data-value-sentinel-contract.md` - sentinel bridging, valid-device collapse and modal-code restore
- `.claude/skills/duplicate-threshold-helper-mandate/SKILL.md` - shared `_groupby_sum_min_count` for sum paths
- `.claude/rules/runtime-resource-and-metrics-safety.md` - ingest hot-path resource discipline
- `.claude/rules/sync-timedb-persistence-contract.md` - zero-host mark gates on host rows written; only files with no lines are quarantined
- E6 campaign (parse_feed A/B): closed-book dominant hold is `parse_feed_s` first; ship surgical Python `feed_line` changes only after paired A/B at fixed ingest width; retain only when candidate lower CI clears the campaign files/s gate; Cython/numba still forbidden until a post-patch flamegraph shows leftover exclusive time in `feed_line` / `split` / `float`
- E7 campaign (residual proc_merge/build_df A/B): after Wave4 online `_proc_by_key`, paired A/B at width 48 for skip-redundant builder dedupe + columnar `take_proc` -> `DataFrame(copy=False)` retain=false 2026-09-19 (`e7_proc_build_ab_da062d9bdc6f45ce8a1a11f95e02ebb6.json`); product reverted, harness `--e7` kept; do not re-land that patch without a new files/s CI win or larger-cohort/flamegraph evidence

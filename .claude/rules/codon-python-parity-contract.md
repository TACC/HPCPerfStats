---
paths:
  - "hpcperfstats/analysis/metrics/codon/**"
  - "hpcperfstats/analysis/metrics/lib/columnar/codon_bridge.py"
  - "hpcperfstats/analysis/metrics/lib/columnar/jobframe.py"
  - "hpcperfstats/analysis/metrics/lib/columnar/k0_decode.py"
  - "hpcperfstats/analysis/metrics/lib/columnar/kernels.py"
  - "hpcperfstats/analysis/metrics/lib/columnar/segments.py"
  - "hpcperfstats/analysis/metrics/lib/metrics.py"
  - "hpcperfstats/analysis/metrics/lib/sentinel_*.py"
  - "hpcperfstats/analysis/metrics/lib/sentinel_*/**/*.py"
  - "hpcperfstats/dbload/codon/**"
  - "hpcperfstats/dbload/codon/feed_collapse.py"
  - "hpcperfstats/dbload/codon/feed_collapse_capi.py"
  - "hpcperfstats/dbload/codon/pyext_ft_init.c"
  - "hpcperfstats/dbload/lib/codon_process_worker.py"
  - "hpcperfstats/dbload/lib/host_data_jstamp_delta_repair.py"
  - "hpcperfstats/dbload/lib/ingest_coverage.py"
  - "hpcperfstats/dbload/lib/monitor_mark_side_ingest.py"
  - "hpcperfstats/dbload/lib/monitor_naming/canonical.py"
  - "hpcperfstats/dbload/lib/monitor_naming/legacy.py"
  - "hpcperfstats/dbload/lib/sync_timedb_codon_bridge.py"
  - "hpcperfstats/dbload/lib/sync_timedb_parsing.py"
  - "hpcperfstats/dbload/lib/sync_timedb_parsing_legacy.py"
  - "hpcperfstats/dbload/lib/sync_timedb_sample_ingest.py"
  - "hpcperfstats/lib/monitor_sentinel.py"
  - "hpcperfstats/site/lib/machine/admin_monitor_telemetry_health.py"
  - "hpcperfstats/tests/codon_file_session_fake.py"
  - "hpcperfstats/tests/test_codon_canonical_parity.py"
  - "hpcperfstats/tests/test_codon_parity_registry.py"
  - "hpcperfstats/tests/test_host_data_value_reader_sentinel_gate.py"
  - "hpcperfstats/tests/test_sentinel_parse_delta.py"
---
# Codon / Python parity contract

Codon is canonical for sync_timedb/listend parse and update_metrics reductions; every behaviour lands on the Codon and CPython/NumPy twin in the same task with a registry row and a parity test

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Canonical path

On the pipeline interpreter (`/opt/python3.14t` with the baked `.so`, `codon_parse status=enabled` / `codon_metrics status=enabled`), Codon is the canonical implementation of:

| Workload | Codon entry | CPython / NumPy twin (reference oracle) |
| --- | --- | --- |
| sync_timedb file ingest, fresh and resumed (`start_idx`) | `feed_collapse_capi` file session -> `feed_delta_collapse_arc` | `IncrementalStatsParser` + `compute_deltas_and_arc_chunk` |
| sync_timedb contents path (`parse_stats_lines`, any `start_idx`) | line batch `parse_stats_lines_codon(start_idx=)` | same |
| Legacy CTL/CTR archives | `legacy_decode_tokens` + literal eventmaps | `sync_timedb_parsing_legacy` |
| listend live samples | line batch with the per-host carry | `ingest_monitor_sample_text` CPython branch |
| update_metrics reductions | `group_reduce_c`, `residual_collapse_c`, `grid_mean_c`, `join_sorted_c`, `copy_*_c`, `sentinel_samples_c`, `sentinel_fold_c`, `fill_interior_gaps_c`, `bridge_rows_c` | `segments._np_*`, `k0_decode.decode_copy_binary_reference`, `sentinel_profile._np_*` |

The twin is the spec and the oracle: it runs when Codon is disabled at boot (host `.venv`, missing `.so`), in tests, and nowhere else. A Codon failure mid-run hard-fails (`.claude/rules/codon-sync-timedb-parse-contract.md` law 3, `.claude/rules/update-metrics-columnar-codon-contract.md` law 4); it never routes to the twin.

## Laws

1. Same-task parity. A behaviour change on either side lands on the other side in the same task: parser rules, value-count/non-numeric drops, marks and the `%jobs` arm, resume semantics, proc merge, legacy decode, collapse kinds, delta/arc carry, NaN/`-0.0`/empty-group handling, row-order sums. "Codon later" or "CPython only" is not allowed.
2. Registry row plus a parity test. Every twin pair is a `PARITY_FEATURES` row in `hpcperfstats/tests/test_codon_parity_registry.py` (feature, CPython `module:qualname`, Codon function names, `path::test` nodes). Each test runs both sides on the same input and compares outputs (sync_timedb rows via `_assert_rows_match`, rel 1e-9; metrics at the base tolerance of `.claude/rules/update-metrics-columnar-codon-contract.md` law 6, sums bit-exact). The drift guards fail when:
   - a row names a missing symbol or test;
   - a Codon `@export` is neither registered nor C-ABI plumbing (`_ABI_EXPORT`);
   - a `segments._np_*` or `sentinel_profile._np_*` reference has no row;
   - a production module outside `CPYTHON_PARSE_CALLERS` calls `IncrementalStatsParser(` / `compute_deltas_and_arc*` / `_collapse_stats_with_deltas` directly.
3. No Codon-skipping conditions. Do not add a divert condition (`if start_idx == 0`, per-type or per-file-shape gating, size thresholds) that sends canonical work to the twin. A feature Codon lacks is a gap to port, not a reason to route around it. The CPython `IncrementalStatsParser` path in a Codon-first caller exists only for the boot-disabled case.
4. Literal mirrors are locked. The Codon compile units cannot import Python, so these are literals with lock tests:
   - `GPU_TYPES` / `KEEP_DEV_TYPES` (`test_keep_dev_type_set_parity.py`);
   - `LEGACY_EVENTMAP_INT` / `LEGACY_EVENTMAP_STR` / `LEGACY_TYPE_NORMALIZE` / `LEGACY_REMOVED_SYMBOLS` / `LEGACY_HARDWARE_DECODE_TYPES` (`test_legacy_literal_tables_match_cpython`);
   - `MAX_SAMPLE_TIME_S`, `HOST_PROC_KEYS`.

   Changing the Python source of a mirror changes the literal in the same task. Regenerate the legacy tables from `sync_timedb_parsing_legacy.EVENTMAPS_BY_TYPE` rather than hand-editing them.
5. Both tiers before release.
   - Host: `pytest hpcperfstats/tests/test_codon_parity_registry.py hpcperfstats/tests/test_codon_canonical_parity.py hpcperfstats/tests/test_codon_*.py hpcperfstats/tests/test_listend_codon_divert.py`, which runs the kernel source under CPython.
   - Baked `.so`, whenever a compile unit, the pyext C or the IPC changes:
     - `podman build --target codon-build`;
     - `HPCPERFSTATS_CODON_PYEXT_DIR=<extracted codon_parse> tests/run_dev_container_pytest.sh --ft hpcperfstats/tests/test_codon_canonical_parity.py hpcperfstats/tests/test_codon_exclude_parity.py`;
     - `HPCPERFSTATS_CODON_METRICS_REQUIRED=1 … test_codon_kernels.py`.
   - Source parity alone does not prove the bake (the 2026-10-29 window-boundary bug lived only in `feed_collapse_capi`).
6. Fakes follow the kernel. Host fakes (`codon_file_session_fake` with its `iter_codon_flush_line_bundles` window splitter, `codon_worker_fake_mod`) mirror the kernel's window and gate semantics. A kernel ABI change (new kwarg, PROTO bump) updates the fakes and every monkeypatched stub in the same task.

## Resume semantics (both sides)

Headers at line indexes below `start_idx` open no sample. Marks waiting on them, and marks seen while such a header is open, are dropped, because that prefix was ingested with them. The `!` schema and the `%jobs` arm still accumulate, so the first emitted sample is stamped exactly as a full parse would stamp it. The Codon file session keeps only the last below-gate header and the `%` lines after it, and sends the bundle-relative gate to the kernel. `PROTO_VER` 6 carries `start_idx` in place of the removed `resume_byte`.

## Exceptions (closed list; adding one needs the user)

| Path | Why it stays on the twin |
| --- | --- |
| `host_data_percore_collapse` / `collapse_percore_host_data` | management command over DB frames, not ingest |
| update_metrics `jobframe.build_job_frame` sort, `series_frame`, `summary_series`, `type_detail_series`, `detail_series`, `roofline_series`, `bucket_host_means` glue | NumPy over output-sized arrays (user decision 2026-11-16: hot reductions only) |
| `parse_stats_file_streaming` | test-only reference in `hpcperfstats/tests/sync_timedb_parsing_reference.py`; no production module imports it |
| Test process pool (`HPCPERFSTATS_CODON_PROCESS_POOL=1`) line batch with `start_idx` | refuses with `RuntimeError`; production line batches are in-process |

## Overlap

- `.claude/rules/codon-sync-timedb-parse-contract.md` - bake, ABI, process pool, IPC, hard-fail
- `.claude/rules/update-metrics-columnar-codon-contract.md` - metrics kernels, tolerances, golden corpus
- `.claude/rules/sync-timedb-parsing-collapse-vectorization.md` - collapse and carry laws on both sides
- `.claude/rules/host-data-value-sentinel-contract.md` - sentinel bridge/collapse/arc semantics on both sides; carry keys cross the C API with explicit length
- `.claude/rules/shared-node-affinity-consumer-contract.md` - `%jobs` / `j:` stamp semantics
- `.claude/rules/listend-live-db-ingest-contract.md` - listend parse/write stages

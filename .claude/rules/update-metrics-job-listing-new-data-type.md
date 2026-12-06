---
paths:
  - "hpcperfstats/analysis/metrics/**"
  - "hpcperfstats/analysis/metrics/lib/**"
---
# Update Metrics Job Listing And New Data Types

New update_metrics-derived data types must gate the starting job candidate list

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## When this applies

Whenever you add extra persisted or prewarmed computation for a job that runs in the `update_metrics` pipeline (or a sibling batch scheduler with the same "which jobs to process?" contract)-for example a new artifact model, fingerprinted cache row, post-metrics prewarm stage, or second-tier store beyond `metrics_data`-not only the compute/persist path.

## Required behavior

- Extend the starting job listing (candidate selection) in the same task so jobs that need that work are not skipped when metrics alone look complete.
- Canonical entrypoints today: `hpcperfstats/analysis/metrics/update_metrics.py` -> `_iter_date_listing_pks` for the fresh 7-day window (Phase A `_jobs_queryset` cheap metrics gates, including the ingest-set `metrics_dirty_at` stamp for late host_data, + Phase B `_jobs_queryset_artifact_catchup` with `_page_rows_needing_artifact_refresh`), and `_iter_backfill_pks` for everything older (dirty pass, then `_backfill_stale_queryset`: `metrics_version IS NULL OR < METRICS_CONTRACT_VERSION`, newest first, persisted cursor in `metrics_scheduler_state`). Selection must OR in a condition equivalent to "this job is missing or stale for the new type," using the same staleness contract as persist/load (typically input fingerprint, row counts, or live vs persisted counters-match `persist_*` / `compute_*_fingerprint` semantics).
- Version stamp law (2026-10-31): any change to metric semantics (catalog members, formulas, aggregation rules, units, no-data reasons that alter stored values) must bump `METRICS_CONTRACT_VERSION` in `hpcperfstats/analysis/metrics/lib/metrics.py` in the same task. The persist stamps `job_data.metrics_version`; the backfill lane recomputes every job whose stamp is older, newest first, slot-capped behind the fresh lane (`docs/reference/update-metrics-state-machine.md` section 4.5). Rows that look complete (`md_count >= expected`, no NULL values) are otherwise never relisted, so a semantics change without a bump leaves old jobs on the old contract forever. The same bump is required for every plot/detail artifact format or Bokeh change (`job-plot-artifacts-caching.md` -> Contract bump law): Phase B artifact catch-up covers the fresh window only, so the contract bump is what rebuilds older jobs' artifacts. Do not add a per-type version column for a new derived type when the catalog version already covers it; do add the new type's existence/fingerprint gate to both listings when the type is not covered by `metrics_data` rows.
- Hot-day keyset SQL: Phase A/B day pages and the backfill lane's keyset must not embed plot/detail `encode(sha256…)` or correlated `live_distinct` `host_data` `COUNT(DISTINCT time)` in `ORDER BY … LIMIT` (both caused statement timeouts); the lane's SQL is `job_data` predicates only (`test_backfill_listing_sql_excludes_host_data_and_orders_dirty_first`). Prefer cheap existence / schema gates in SQL; run fingerprint parity and live-vs-persisted distinct on bounded pages (`≤ CHUNK_SIZE`) in Python or with a jid-bounded annotate. Existence over-include is allowed.
- If selection logic is PostgreSQL-specific (raw SQL, `jsonb`, digest expressions), document that and keep non-PostgreSQL behavior explicit (skip, degrade, or alternate predicate) so tests that monkeypatch `connections` stay honest.
- Job-list UI may still use `annotate_job_plots_artifacts_ready`; that path is not the pipeline keyset.
- Stored job-list Performance rank (`job_data.performance_sort_rank`): a value derived from metrics and artifacts, kept out of both listings. Its writers (`_persist_metrics_batch`, `persist_metrics_failed_final`, `_PrewarmPipeline._persist_detail_plot_elapsed`) call `refresh_job_performance_rank_on_commit`, and the `PerformanceRankRefresher` thread fills NULL ranks (partial index `job_data_perf_unranked_idx`) and reconciles the table in jid order. A new writer of a rank input (metrics rows, `metrics_distinct_time_count`, runtime, plot/detail artifacts) calls the on-commit refresh in its transaction; never add the rank to the Phase A/B keyset or the backfill lane. Regression: `test_job_list_performance_rank_column.py`, `test_performance_rank_refresher.py`.

## Scheduler date window (long-running process)

`main()` must not freeze `_default_metrics_date_range()` for the life of a supervisord process. When `allow_rollover=True` (no CLI `YYYY-MM-DD` start), the `global_priority` producer rebuilds `dates` and `date_states` in place when `_today_datetime().date()` is after the current window end. Do not auto-extend operator explicit start/end argv. Empty-pass / rollover logs must include `today=` / `window_start=` / `window_end=` plus cheap `job_data` counts (`all` / `rt_ge_*` / `rt_null` / `listed`); no `host_data` scan and no full-day live_distinct `.count()`. `_jobs_queryset(date, min_time, rerun)` - second arg is runtime seconds, not an end datetime. Census `listed=` is cheap Phase A only (metrics-incomplete + gate-failure), not live-refresh candidates.

## Tests

- Add or extend regression tests in the same task: at minimum compiled queryset coverage (e.g. `hpcperfstats/site/lib/machine/tests/test_update_metrics.py`) asserting the new table/SQL/fingerprint appears where appropriate, and-when on PostgreSQL-fingerprint parity or integration checks so SQL selection cannot drift from Python helpers.

## Completion bar

- A new `update_metrics`-driven data type is not complete if only the writer/prewarm path exists; the job listing must include jobs that still need that artifact or derived payload.

## Overlap

- Complements `end-to-end-feature-wiring-contract.md` (multi-layer wiring) and `job-plot-artifacts-caching.md` / `runtime-resource-and-metrics-safety.md` (artifacts, invalidation, metrics safety).
- Complements `update-metrics-batch-resilience.md` - listing/staleness gate is separate from the hostxtime chunk + timeout-split law for every new `host_data` ORM path on the compute worker.
- Complements `every-error-regression-test.md` and `test-first-discipline.md` for selector + fingerprint tests.

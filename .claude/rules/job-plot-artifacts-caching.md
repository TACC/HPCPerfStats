---
paths:
  - ".claude/rules/bokeh-layout-surface-split.md"
  - ".claude/rules/host-data-read-boundary.md"
  - ".claude/rules/job-detail-bokeh-plot-help.md"
  - "hpcperfstats/analysis/metrics/lib/plot/**"
  - "hpcperfstats/analysis/metrics/lib/plot/bokeh_job_detail_help_marker.py"
  - "hpcperfstats/analysis/metrics/lib/plot/job_detail_bokeh_plot_descriptions.py"
  - "hpcperfstats/analysis/metrics/lib/plot/roofline.py"
  - "hpcperfstats/analysis/metrics/lib/plot/summary_metric_descriptions.py"
  - "hpcperfstats/analysis/metrics/lib/plot/summaryplot.py"
  - "hpcperfstats/site/frontend/**/**/*.js"
  - "hpcperfstats/site/frontend/**/**/*.jsx"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*.js"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*.ts"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*/**/*.js"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*/**/*.ts"
  - "hpcperfstats/site/frontend/src/views/JobDetail.tsx"
  - "hpcperfstats/site/lib/machine/api.py"
  - "hpcperfstats/site/lib/machine/artifact_readiness_expressions.py"
  - "hpcperfstats/site/lib/machine/bokeh_plot_layout.py"
  - "hpcperfstats/site/lib/machine/job_detail_artifacts.py"
  - "hpcperfstats/site/lib/machine/job_plot_artifacts.py"
---
# Job Plot Artifacts And Caching

How job-level Bokeh plots are cached (Valkey + DB artifacts, metrics prewarm, invalidation)

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## User-facing contract

- The SPA still receives Bokeh `json_item` payloads (`plot_item` in JSON). Do not change that shape unless the React embed path is updated in the same task.

## Layers (read order)

1. Valkey (L1) - keys managed like `JOB_PLOTS_*` in `hpcperfstats/site/lib/machine/api.py`. `job_plots` writes every payload to Valkey whole; there is no size cap.
2. PostgreSQL (L2, durable) - model `job_plot_artifact`: one row per `(jid, plot_kind, layout)`. Payload is gzip-compressed JSON of the `json_item` dict; encoding constant `gzip_json` (`PAYLOAD_ENCODING_GZIP_JSON`).

## Canonical modules

| Concern | Location |
| --- | --- |
| Fingerprint, compress/decompress, upsert, prewarm orchestration | `hpcperfstats/site/lib/machine/job_plot_artifacts.py` |
| Plot kinds / builders | `JOB_PLOT_KINDS` -> `hpcperfstats/analysis/metrics/lib/plot` helpers |
| Zoom layout on models / JSON | `hpcperfstats/site/lib/machine/bokeh_plot_layout.py` |
| HTTP assembly + Valkey | `job_plots` in `hpcperfstats/site/lib/machine/api.py` |
| Prewarm after metrics | `hpcperfstats/analysis/metrics/update_metrics.py` -> `persist_job_plot_artifacts_for_jid` |
| Invalidate Valkey and DB rows | `invalidate_job_plot_cache_keys_for_jids` in `cache_utils.py` (ingest / sync paths; also `update_metrics.py --jid` one-shot before recompute) |

## Fingerprint and schema bumps

- `compute_plot_input_fingerprint` hashes job window, host list, persisted `metrics_distinct_time_count` only (JSON still has a `live_distinct` key set to that same persisted count - no request-time `host_data` COUNT), `bokeh.__version__`, and `APP_PLOT_ARTIFACT_SCHEMA_VERSION`.
- `job_plots` is artifact-only (Valkey L1 + `job_plot_artifact` L2). Fingerprint-matching L2 with `plot_item is None` + `unavailable_reason` is terminal unavailable, not a miss. Do not fall back to a live `jid_table` / `ColumnarJobTable` on the website (`.claude/rules/host-data-read-boundary.md`).
- Full Bokeh bump steps (JS + Python pins, CDN test pin, fixtures) live in `.claude/rules/bokeh-version-and-vendor-patch-upgrade.md`.
- When plot semantics change without a Bokeh upgrade, bump `APP_PLOT_ARTIFACT_SCHEMA_VERSION` in `job_plot_artifacts.py` so old rows are not reused.
- Contract bump law: every change to an artifact fingerprint code input (`APP_PLOT_ARTIFACT_SCHEMA_VERSION`, `APP_DETAIL_ARTIFACT_SCHEMA_VERSION`, the `bokeh==` pin, `JOB_PLOT_KINDS`, `_FSIO_FINGERPRINT_METRIC_NAMES`) also bumps `METRICS_CONTRACT_VERSION` in `metrics.py` in the same commit. Phase B artifact catch-up covers the fresh 7-day window only; older jobs are rebuilt only by the backfill lane, which relists a job when its `metrics_version` is below the contract, so a format change without the bump leaves every older job on stale plots. Regression: `test_artifact_inputs_change_only_with_a_metrics_contract_bump` (`hpcperfstats/analysis/metrics/tests/test_metrics_contract_artifact_pins.py`) pins these inputs to the contract; update its pin with the bump.
- Persisted `artifact_schema` column (nullable `IntegerField` on `job_plot_artifact` and `job_detail_artifact`): every upsert writes the current `APP_*_ARTIFACT_SCHEMA_VERSION`. This is an operator diagnostic only - fingerprint remains authoritative for cache hit/miss. Staff Job Detail exposes runtime vs stored values via `staff_artifact_contract` (`current_plot` / `current_detail` plus distinct non-null `db_plot` / `db_detail`). Legacy rows with `NULL` are omitted from those lists. Do not bump `APP_*` solely to populate this column.

## Gaps and boundaries

- Shared-node residual hostxtime rows: every co-tenant job reads its own residual (host-wide) `host_data` rows in its own columnar COPY; there is no cross-jid residual cache. Bokeh and detail artifacts stay per-jid.
- `type_detail` and similar endpoints are not the same code path as `job_plots`; they do not automatically use `job_plot_artifact`. Extend caching there explicitly if those pages are hot.
- Avoid circular imports between `api.py` and `update_metrics.py`; shared logic stays in `job_plot_artifacts` (and plot modules).
- Job Detail GPU / Multiprecision Mix are served from `job_detail_artifact` (SPA is artifact-only). After successful metrics (and for artifact-only refs), `_PrewarmPipeline` runs detail then plot persist on the same metrics in-process thread pool (`metrics_pool_processes`) so empty detail/mix rows do not stick after metrics are complete. Empty detail artifacts hide GPU/Mix even when `metrics_data` already has GPU/fp/tensor values.
- Stored job-list Performance rank: fresh plot and detail rows are rank inputs (rank 0 vs 1), so `_PrewarmPipeline._persist_detail_plot_elapsed` calls `refresh_job_performance_rank_on_commit([jid])` once after a successful persist (not on failure). Another writer of `job_plot_artifact` / `job_detail_artifact` rows must do the same; artifact invalidation (`invalidate_jid_derived_cache_keys`) leaves the stored rank alone and the rank thread's reconcile lap corrects it (`update-metrics-job-listing-new-data-type.md`).
- Peak fabric/GPU-link rates (`max_packetrate`, `max_gpu_link_gbps`) reject wrap-class poison (`~2^63`/`~2^64` counter jumps) and prefer ingest `arc` when present - see `metrics.py` `_peak_interval_rate_from_cluster_mean` / `_sane_peak_from_rates`. Summary subplot `nv_gpu_link_gbs` applies the same `_MAX_SANE_GPU_LINK_GBPS` ceiling via `summaryplot._clamp_summary_gpu_link_rates`.
- `avg_cpuusage`: node-wide `/proc/stat` util x allocated `ncores/nhosts`, summed across hosts (not raw host-wide busy-core sum).
- Multiprecision pies: fixed sizing (no SPA width-stretch); legend laid out below the figure frame.

## Tests

- Extend `hpcperfstats/site/lib/machine/tests/test_job_plot_artifacts.py` (and related API tests) when changing persist/load, fingerprint, or invalidation behavior.

## SPA Bokeh embed budget

- Default: `deferEmbedUntilVisible` (IntersectionObserver) for every embed unless there is exactly one plot on screen or the embed follows an explicit user gesture (e.g. enlarge dialog).
- Never mount N>1 simultaneous Bokeh embeds with `deferEmbedUntilVisible={false}` on list/dashboard surfaces.
- Global lock: `BokehEmbed` serializes `embed_item` via `bokehEmbedChain`; lazy-mount heavy sections (pub dashboard year/month toggle, job-list charts tab) to avoid stampeding the lock.
- List stagger: pass `embedStaggerIndex` (0, 1, 2, ...) on job-list histogram thumbs so embed starts are spaced by `LIST_EMBED_STAGGER_MS` (see `bokeh-embed-defaults.ts`).
- Unmount: abort pending embed pipelines on route/view unmount (`AbortController` + early return in lock callback) so list->detail navigation does not wait behind stale embeds.
- Progressive Job Detail merge: When `job_plots?progressive=1` returns `partial`, never flip a completed plot kind (`summary_plot` / `roofline` / `gpu_roofline`) back to loading solely because that kind's item field is omitted. Cap progressive SPA polls; fail closed with Retry.
- Pub vs Job List hist: Stabilizing Job List distribution embeds does not automatically fix `/pub/cluster-dashboard/` expansion histograms - those use `usePubExpansionPeriod` + `LazyExpansionHistogram` (`previewMode` + fingerprint-stable `initialBlock`).
- Aggregate host-chunk timeout: Summary/roofline builders call `ColumnarJobTable.get_aggregate`, which reduces the job's in-memory frame. The frame's one `host_data` read, `copy_fetch.fetch_job_frame`, must chunk hosts and time, split/retry on PostgreSQL statement timeout, and keep materialised hostxtime rows under the plot budget - see `.claude/rules/update-metrics-batch-resilience.md` (design capacity `5000×48×60`). SPA progressive merge does not fix a stuck backend fetch.
- Aggregate memo grain flags: Prewarm builds plots from the columnar table (`open_job_table` in `analysis/metrics/lib/columnar/job_table.py`), which memoises aggregates itself (`_agg_memo`; no proxy, no prefetch bundle). `ColumnarJobTable.get_aggregate` takes the grain flags as keywords (`group_by_dev`, `fill`). The memo key must include those flags (it holds `group_by_dev` and `fill`) so host-sum Summary rows and per-device GPU roofline / Grace DCGM unique-watt rows for the same type/events/conv do not collide. Staff `host_plot` reads a single-host `ColumnarJobTable` from `host_data_table` (same `get_aggregate` keywords). See `.claude/rules/gpu-host-data-source-priority.md` and `.claude/rules/monitor-analysis-architecture-sync.md`.
- Prewarm persist: `persist_job_plot_artifacts_for_jid` must probe warm L2 (fingerprint-matching payloads for all kinds) before opening the job table. Prewarm shares the titled in-process pool sized by `metrics_pool_processes` (no secondary executor / `metrics_prewarm_*` queue). Under prewarm, summary aggregate prefetch is serial (`serial_summary_aggregate_prefetch_context`) to bound RSS. The job table and its aggregate memo are per-JID task state and must become unreachable after persistence returns.

## Overlap

- Complements `.claude/rules/runtime-resource-and-metrics-safety.md` (metrics recompute) and `.claude/rules/monitor-analysis-architecture-sync.md` (plot inputs from `host_data` / `jid_table`; GPU roofline `group_by_dev=True`).
- Complements `.claude/rules/gpu-host-data-source-priority.md` (`ColumnarJobTable.get_aggregate(..., group_by_dev=True)` for GPU scatter).
- Complements `.claude/rules/interactive-ready-controls.md` (lazy-mount list/dashboard histograms; no embed in hidden tabpanels).
- Complements `.claude/rules/bokeh-version-and-vendor-patch-upgrade.md` when upgrading Bokeh.
- Complements `.claude/rules/update-metrics-job-listing-new-data-type.md` when plot artifacts imply new or changed `_jobs_queryset` candidacy.

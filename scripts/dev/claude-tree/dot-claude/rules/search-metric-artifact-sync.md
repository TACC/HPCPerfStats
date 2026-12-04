---
paths:
  - "docs/reference/monitor-variables-consumer-map.md"
  - "hpcperfstats/analysis/metrics/lib/plot/job_detail_bokeh_plot_descriptions.py"
  - "hpcperfstats/analysis/metrics/lib/plot/summary_metric_descriptions.py"
  - "hpcperfstats/site/frontend/src/utils/generate-variable-metadata-monitor-events.py"
  - "hpcperfstats/site/frontend/src/utils/jobMetricDisplayLabels.ts"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*.js"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*.ts"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*/**/*.js"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*/**/*.ts"
  - "scripts/docs/gen_monitor_variables_consumer_map.py"
---
# Search, Metrics, Artifacts, And Database Sync

Keep Extended Search aligned with metrics, artifacts, and database-backed search contracts

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

When changing any job search parameter, derived metric, prewarmed artifact/table, or database-backed filter that users can search on, update the full Extended Search contract in the same task.

## Required sync points

- **Frontend parameter registry:** update `hpcperfstats/site/frontend/src/utils/extended-search-parameters.ts` and the rendered form in `ExtendedSearch.tsx`.
- **Help text:** every search parameter and derived metric must have `VariableInfoLabel` metadata in `variableMetadata.ts`; do not rely on generic fallback text for visible search fields.
- **Derived metrics list:** Extended Search metric options must come from the same catalog as Job Detail Metrics: `job_metrics_catalog_entries()` / `metrics_list`.
- **Database filtering:** derived metric filters must query persisted/prewarmed metric rows in `metrics_data`; new searchable artifact/database tables need explicit filter logic and stale/missing-data behavior.
- **Candidate selection:** if a new prewarmed artifact/table is produced by `update_metrics`, update `_jobs_queryset` so jobs missing or stale for that data are selected.
- **Job list Performance Data:** **Metrics & Plots available** requires the same fingerprint-matching plot/detail readiness as pipeline `plots_artifacts_ready` / non-`artifact_only` (shared `annotate_job_plots_artifacts_ready`). Metrics values alone are **Metrics available**. Keep list annotate and catch-up predicate aligned.
- **Docs:** update `docs/reference/web-ui-metrics.md` (and the search step in `docs/tutorials/explore-jobs-in-the-web-ui.md`) when users see a new or changed search field, metric, or no-data behavior.

## Tests

- Add/update per-parameter frontend tests in `ExtendedSearch.test.tsx`.
- Add/update validation drift guards in `extended-search-validation.test.ts`.
- Add/update backend queryset tests in `test_job_list_queryset_build.py` for every query key that reaches `/api/jobs/`.
- Add/update `/api/home/` tests so metric options stay locked to the Job Detail catalog.

## Completion bar

A metric/artifact/database change is not complete if Job Detail can display it but Extended Search cannot offer it, explain it, or test filtering against the persisted data source.

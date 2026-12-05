---
paths:
  - "**/hpcperfstats/analysis/metrics/lib/metrics.py"
  - "**/variableMetadata.test.ts"
  - "**/variableMetadata.ts"
---
# Derived Metrics ↔ Variable Metadata Sync

Keep variableMetadata in sync when job-level derived metrics change

Job-level metrics shown in the UI are computed in `hpcperfstats/analysis/metrics/lib/metrics.py` (`Metrics.simple_metrics_list`, `Metrics.complex_metrics_list`, and `job_metrics_catalog_entries()`). Each metric name stored in `metrics_data.metric` should have a tooltip entry in the frontend.

## Canonical map

- Python catalog: `job_metrics_catalog_entries()` in `metrics.py` defines the full ordered list of `(type, metric, units)` rows.
- Frontend: `hpcperfstats/site/frontend/src/utils/variableMetadata.ts` -> object `JOB_ACCOUNTING_AND_DERIVED_METADATA` (merged into `VARIABLE_METADATA`). Every catalog `metric` string must appear there with `{ description: "..." }`.

## Required actions

When adding, renaming, or removing a derived metric in `metrics.py` (simple or complex lists, or catalog helpers):

1. Add or update the matching key in `JOB_ACCOUNTING_AND_DERIVED_METADATA` in `variableMetadata.ts` with a clear, user-facing description (units may be omitted from text if the UI already shows units).
2. Extend `hpcperfstats/site/frontend/src/utils/variableMetadata.test.ts` whenever keys are added/renamed/removed in metadata mappings; wording-only edits may skip test changes only if existing assertions still fully cover the behavior.
3. Do not rely on the generic fallback string for catalog metrics; reviewers should treat missing entries as a defect.

## Overlap

- Complements `.claude/rules/variable-metadata-monitor-contract.md` (raw monitor events vs merged `VARIABLE_METADATA`).
- `.claude/rules/variable-metadata-cross-source-sync.md` - also covers summary-plot keys (`SUMMARY_PLOT_METRIC_METADATA` ↔ `summary_metric_descriptions.py`) and doc regen.
- Complements `.claude/rules/runtime-resource-and-metrics-safety.md` when metrics changes need regression tests on the Python side.

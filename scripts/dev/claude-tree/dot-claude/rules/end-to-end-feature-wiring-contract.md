---
paths:
  - "hpcperfstats/site/lib/machine/api.py"
  - "hpcperfstats/site/lib/machine/job_list_filter_summary.py"
  - "hpcperfstats/site/lib/machine/models*"
  - "hpcperfstats/site/lib/machine/models*/**"
  - "hpcperfstats/site/lib/machine/serializers*"
  - "hpcperfstats/site/lib/machine/serializers*/**"
---
# End-To-End Feature Wiring Contract

When adding or changing data/features, wire all affected layers and tests together

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

For any new metric, counter, summary field, route behavior, or user-visible plot/table value, treat implementation as a multi-layer contract change, not a single-file patch.

## Required wiring path

- Update **source/contract layer** first (monitor payload assumptions, ingest typing, DB shape, route contract, or existing API schema).
- Update **backend assembly layer** next (analysis aggregation, API serializers/builders, caching/invalidation hooks).
- Update **frontend render layer** (React consumer, labels/tooltips, no-data surfaces, formatting policy).
- Update **frontend stack wiring** per **`frontend-stack-wiring-contract.mdc`** when the change adds routes, hooks, or Orval-backed API usage.
- Update **test coverage** in the same task:
 - unit tests for transformation/priority logic,
 - API tests for response shape and fallback behavior,
 - required E2E suites when web behavior changes.
- Update docs when behavior or test workflow changes:
 - `docs/how-to/develop/run-tests.md` and `docs/reference/test-layout.md` for test workflow/scope/dependency changes,
 - user docs when user-visible behavior changes,
 - design docs when architecture/contract decisions change.

## Consistency checks

- Keep naming and precedence consistent across layers (do not use one typename/field name in analysis and a different implicit alias in API/UI unless explicitly mapped and tested).
- Reuse existing constants/maps for ordering and priority before introducing new ad-hoc conditionals.
- Extend canonical registries (metric catalogs, metadata maps, route catalogs) instead of hardcoding isolated special cases, unless an explicit exception is documented in-code and covered by tests.

## Completion bar

- A change is not complete if users can observe the feature in one surface but not another expected surface.
- A change is not complete if contract updates are made without corresponding regression tests.

## Overlap

- Complements `monitor-analysis-architecture-sync.mdc`, `variable-metadata-*.mdc`, `job-plot-artifacts-caching.mdc`, `web-pages-e2e-test-maintenance.mdc`, and pipeline E2E maintenance rules.
- Complements **`frontend-stack-wiring-contract.mdc`** for SPA route, hook, and registry connections.
- Complements **`update-metrics-job-listing-new-data-type.mdc`** when the feature adds `update_metrics`-driven work that must also update job candidate selection.

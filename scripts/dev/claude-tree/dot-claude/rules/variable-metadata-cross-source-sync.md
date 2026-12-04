---
paths:
  - "**/docs/reference/monitor-variables-consumer-map.md"
  - "**/generate-variable-metadata-monitor-events.py"
  - "**/job_detail_bokeh_plot_descriptions.py"
  - "**/scripts/docs/gen_monitor_variables_consumer_map.py"
  - "**/summary_metric_descriptions.py"
  - "**/variableMetadata.test.ts"
  - "**/variableMetadata.ts"
  - "**/variableMetadataMonitorEvents.ts"
  - ".claude/rules/job-detail-bokeh-plot-help.md"
  - "docs/reference/monitor-variables-consumer-map.md"
  - "hpcperfstats/analysis/metrics/lib/plot/bokeh_job_detail_help_marker.py"
  - "hpcperfstats/analysis/metrics/lib/plot/job_detail_bokeh_plot_descriptions.py"
  - "hpcperfstats/analysis/metrics/lib/plot/roofline.py"
  - "hpcperfstats/analysis/metrics/lib/plot/summary_metric_descriptions.py"
  - "hpcperfstats/analysis/metrics/lib/plot/summaryplot.py"
  - "hpcperfstats/site/frontend/src/utils/generate-variable-metadata-monitor-events.py"
  - "hpcperfstats/site/frontend/src/utils/jobMetricDisplayLabels.ts"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*.js"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*.ts"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*/**/*.js"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*/**/*.ts"
  - "hpcperfstats/site/frontend/src/views/JobDetail.tsx"
  - "hpcperfstats/site/lib/machine/job_detail_artifacts.py"
  - "hpcperfstats/site/lib/machine/job_plot_artifacts.py"
  - "scripts/docs/gen_monitor_variables_consumer_map.py"
---
# Variable Metadata — Cross-Source Sync

Keep variable and metric tooltip metadata synchronized across generator, React, Python summary text, and docs

Tooltip and help text for metrics/events live in **several files**. After changing any of them, update the **downstream** artifacts and keep **paired** sources aligned.

## Source map

| Layer | Authoritative / hand-edited | Generated or paired copy |
|-------|-----------------------------|---------------------------|
| Monitor `host_data.event` names | Monitor `KEYS` macros + dbload renames (see `variable-metadata-monitor-contract.mdc`) | — |
| Per-event descriptions | `hpcperfstats/site/frontend/src/utils/generate-variable-metadata-monitor-events.py` (`DESC`, `generic()`, `collect_all_names()` extras) | `variableMetadataMonitorEvents.ts` (`MONITOR_EVENT_METADATA`) |
| Merged UI map | `variableMetadata.ts` (`JOB_ACCOUNTING_AND_DERIVED_METADATA`, `SUMMARY_PLOT_METRIC_METADATA`) spread over `MONITOR_EVENT_METADATA` | `VARIABLE_METADATA` / `getVariableTooltipContent` |
| Job catalog metrics | `metrics.py` + `variableMetadata.ts` `JOB_ACCOUNTING_*` | See `variable-metadata-derived-metrics-sync.mdc` |
| Summary subplot column help | **`variableMetadata.ts` → `SUMMARY_PLOT_METRIC_METADATA`** | **`hpcperfstats/analysis/metrics/lib/plot/summary_metric_descriptions.py` → `SUMMARY_METRIC_DESCRIPTIONS`** — **same keys, same prose** (see comment at top of `summary_metric_descriptions.py`) |
| Job Detail Bokeh plot help (roofline, multiprecision, fixed embed keys) | **`variableMetadata.ts` → `JOB_DETAIL_BOKEH_PLOT_METADATA`** | **`hpcperfstats/analysis/metrics/lib/plot/job_detail_bokeh_plot_descriptions.py` → `JOB_DETAIL_BOKEH_HELP`** — **same keys, same prose** |
| Consumer cross-reference (key -> code, sentinels, historical keys, per-type diagnostic notes) | `scripts/docs/gen_monitor_variables_consumer_map.py` (`DIAGNOSTIC_NOTES`, `HISTORICAL_KEYS`; keys from `monitor/scripts/lib/keys_catalog.py`) | `docs/reference/monitor-variables-consumer-map.md` |
| Per-key meaning, unit, width, tier | `monitor/docs/metric_descriptions.tsv` + monitor `KEYS` | `monitor/docs/METRICS_REFERENCE.md` (`monitor-raw-data-format-docs.mdc`) |

**Do not hand-edit** `variableMetadataMonitorEvents.ts` or `docs/reference/monitor-variables-consumer-map.md`; regenerate them.

## Regeneration commands (repo root = `HPCPerfStats/` with `.venv`)

After changing **`generate-variable-metadata-monitor-events.py`** or monitor-exposed event names (when editing `DESC` / generator logic):

```bash
../.venv/bin/python3 hpcperfstats/site/frontend/src/utils/generate-variable-metadata-monitor-events.py
../.venv/bin/python3 scripts/docs/gen_monitor_variables_consumer_map.py
```

Then run frontend checks that touch metadata:

```bash
cd hpcperfstats/site/frontend && npm test -- --run src/utils/variableMetadata.test.ts
```

Rerun `scripts/docs/gen_monitor_variables_consumer_map.py` after any change to monitor keys, the rename map, `monitor_sentinel.py`, the ingest skip list or a scanned consumer file that quotes a key. The `monitor-variables-consumer-map` pre-commit hook runs the generator with `--fix` on those inputs: a stale page is rewritten and the commit fails; rerun the generator in the checkout and commit the page with the other paths (under `git isolated-commit` the rewrite stays in the slot, and a named page that matches `HEAD` is dropped). `hpcperfstats/tests/test_doc_generators_fresh.py` fails while the page is stale and pins the hook's `files:` pattern to the generator inputs (`docs/reference/documentation-style.md`, "Regeneration hooks").

## Pairing rules (manual sync)

1. **`SUMMARY_PLOT_METRIC_METADATA` ↔ `SUMMARY_METRIC_DESCRIPTIONS`**  
   Any add/rename/remove of a summary subplot metric key or its description string must be applied in **both** files in the **same task**.

2. **`JOB_DETAIL_BOKEH_PLOT_METADATA` ↔ `JOB_DETAIL_BOKEH_HELP`**  
   Any add/rename/remove of a fixed Job Detail Bokeh help key (`jobDetailPlot_*`, summary overlay keys surfaced in JS) must be applied in **both** files in the **same task**. Plot builders must still call `add_job_detail_bokeh_help_marker` — the JS mirror keeps tooltip discipline aligned with Bokeh hover text. See **`job-detail-bokeh-plot-help.mdc`** for the full completion bar (marker, tests, artifact schema bumps).

3. **`JOB_ACCOUNTING_AND_DERIVED_METADATA` ↔ `metrics.py` catalog**  
   Follow `variable-metadata-derived-metrics-sync.mdc`.

4. **New monitor event names**  
   Follow `variable-metadata-monitor-contract.mdc` (generator + regen JS + regen consumer map).

## Display policy

- No scientific notation in user-visible description strings (project-wide rule).  
- Use one clear sentence per tooltip by default; add a second sentence only when needed for disambiguation. Units may be omitted only when the UI already renders units on the same surface.

## Overlap

- `variable-metadata-monitor-contract.mdc` — monitor ↔ generator ↔ `MONITOR_EVENT_METADATA`.  
- `variable-metadata-derived-metrics-sync.mdc` — `metrics.py` ↔ `JOB_ACCOUNTING_AND_DERIVED_METADATA`.  
- `job-detail-bokeh-plot-help.mdc` — screen-space `?`, tests, and artifact bumps for Job Detail Bokeh surfaces.  
- `testing-doc-sync.mdc` — if you add new test scripts or documented commands for this workflow, update `docs/how-to/develop/run-tests.md` in the same task.

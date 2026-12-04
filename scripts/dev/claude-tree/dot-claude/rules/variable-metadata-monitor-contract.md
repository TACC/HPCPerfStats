---
paths:
  - "**/docs/reference/monitor-variables-consumer-map.md"
  - "**/generate-variable-metadata-monitor-events.py"
  - "**/scripts/docs/gen_monitor_variables_consumer_map.py"
  - "**/variableMetadata.ts"
  - "**/variableMetadataMonitorEvents.ts"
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
# Variable Metadata ↔ Monitor Contract

Contract between monitor host_data events and frontend variable metadata

`host_data.event` strings are defined by the HPCPerfStats **monitor** (`HPCPerfStats/monitor/src/*.c` / `*.h` schema `KEYS` macros) and optional ingest renaming (for example AMD DF channels as `MBW_CHANNEL_*` in `hpcperfstats/dbload/lib/sync_timedb_parsing.py`).

## Canonical UI map

- **Generated module:** `hpcperfstats/site/frontend/src/utils/variableMetadataMonitorEvents.ts`  
  Export: `MONITOR_EVENT_METADATA` — each key is an event name; each value is `{ description: string }`.
- **Generator:** `hpcperfstats/site/frontend/src/utils/generate-variable-metadata-monitor-events.py`  
  Run from repo root:  
  `python3 hpcperfstats/site/frontend/src/utils/generate-variable-metadata-monitor-events.py`
- **Merged export:** `hpcperfstats/site/frontend/src/utils/variableMetadata.ts`  
  Merges `MONITOR_EVENT_METADATA` with job accounting and derived-metric entries (later keys override monitor text when both exist).

## Required actions when changing the monitor

**Do not edit** `HPCPerfStats/monitor/` under normal workspace guardrails. When monitor changes **are** approved and merged:

1. If new `KEYS` / `ARM_IMC_KEYS` / `CPU_COUNTER_METRICS_KEYS` / NFS `EVENT_KEYS` / `BYTE_KEYS` / `XPRT_KEYS` event names are added, or ingest maps new counter aliases into `host_data.event`, update the generator if needed (extra names, or `DESC` entries in the script for clarity).
2. Regenerate `variableMetadataMonitorEvents.ts` with the command above.
3. Regenerate the consumer map from repo root:
   `../.venv/bin/python3 scripts/docs/gen_monitor_variables_consumer_map.py`
   (see `variable-metadata-cross-source-sync.mdc`) and commit the page with the change; the `monitor-variables-consumer-map` pre-commit hook fails the commit while the page is stale. Per-key definitions live in `monitor/docs/METRICS_REFERENCE.md`.
4. Keep one human-readable sentence per `description` (no scientific notation in strings; project-wide display rules still apply elsewhere).

## Overlap

- Complements `monitor-analysis-architecture-sync.mdc` (analysis must follow monitor typenames). This rule is the **UI/tooltip contract** for raw and renamed **event** names.
- **`variable-metadata-cross-source-sync.mdc`** — full matrix (summary metrics, derived metrics, docs).
- Workspace guardrails: monitor sources remain read-only unless the user explicitly allows edits.

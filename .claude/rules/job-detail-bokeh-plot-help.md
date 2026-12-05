---
paths:
  - "**/JobDetail.tsx"
  - "**/bokeh_job_detail_help_marker.py"
  - "**/job_detail_artifacts.py"
  - "**/job_detail_bokeh_plot_descriptions.py"
  - "**/job_plot_artifacts.py"
  - "**/roofline.py"
  - "**/summary_metric_descriptions.py"
  - "**/summaryplot.py"
  - "**/variableMetadata.ts"
  - ".claude/rules/bokeh-layout-surface-split.md"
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
  - "hpcperfstats/site/lib/machine/bokeh_plot_layout.py"
  - "hpcperfstats/site/lib/machine/job_detail_artifacts.py"
  - "hpcperfstats/site/lib/machine/job_plot_artifacts.py"
---
# Job Detail Bokeh Plot Help (Screen-Space `?`)

Job Detail Bokeh plots must ship screen-space help, prose registry sync, tests, and artifact schema bumps

Whenever you add or materially change a Bokeh `json_item` shown on the Job Detail page (Summary grid, Roofline CPU/GPU, Multiprecision pies, Summary per-host hardware-error subplots - each error subplot must ship the screen-space `?`, or future `BokehEmbed` payloads from `job_plots` / `job_detail` / sibling API fields consumed by `JobDetail.tsx`), complete all of the following in the same task:

1. Help UI - Call `add_job_detail_bokeh_help_marker` from `hpcperfstats/analysis/metrics/lib/plot/bokeh_job_detail_help_marker.py` on the figure after primary glyphs are built. Do not ship a new plot without the same blue `?` affordance and HTML hover as other Job Detail plots. Place the Label in data coordinates at the hit corner (screen `x=-10` clips under stretch). When Bokeh markers remain unreliable after stretch, also provide a subtle SPA `VariableInfoLabel` strip (Summary tab pattern). Print: Job Detail print embeds strip the in-plot `Label(text="?")` (and help hit HoverTool) via `stripHelpMarkers` / `printCaptureLayout` so print PNGs omit the blue `?`; screen interactive help is unchanged. SPA `VariableInfoLabel` `?` is hidden separately by print CSS.
2. Definition - Add user-facing prose for what is plotted (axes, units, data source in plain language). Optional second-line researcher use when it aids interpretation. Summary metrics use `summary_metric_descriptions.py`; fixed Job Detail surfaces use `job_detail_bokeh_plot_descriptions.py` (`JOB_DETAIL_BOKEH_HELP` and accessors).
3. Registry sync - Update the Python registry and the paired `JOB_DETAIL_BOKEH_PLOT_METADATA` entry in `variableMetadata.ts` (same strings) per `.claude/rules/variable-metadata-cross-source-sync.md`.
4. Tests - Add the smallest regression that fails if the marker or serialized embed contract regresses (for example `json_item` contains screen-unit `Label` metadata, or a focused builder test).
5. Artifacts - Bump `APP_PLOT_ARTIFACT_SCHEMA_VERSION` in `job_plot_artifacts.py` and/or `APP_DETAIL_ARTIFACT_SCHEMA_VERSION` in `job_detail_artifacts.py` when serialized `json_item` or detail payloads change, per `.claude/rules/job-plot-artifacts-caching.md`.

## Cross-links

- `.claude/rules/variable-metadata-cross-source-sync.md` - summary keys + Job Detail Bokeh plot metadata pairing.
- `.claude/rules/bokeh-layout-surface-split.md` - deferral / viewport behavior for heavy embeds.
- `.claude/rules/job-plot-artifacts-caching.md` - fingerprint and schema versioning.
- `.claude/rules/web-pages-full-e2e-completion-gate.md` / `.claude/rules/web-pages-e2e-test-maintenance.md` - when SPA or served HTML contracts change.

## Overlap

- `.claude/rules/no-scientific-notation-web.md` - numeric hovers and tick policy on new plots.
- `.claude/rules/researcher-job-detail-doc-sync.md` - user-visible semantics on Job Detail surfaces.

---
paths:
  - "docs/reference/monitor-variables-consumer-map.md"
  - "docs/reference/web-ui-metrics.md"
  - "docs/tutorials/explore-jobs-in-the-web-ui.md"
  - "hpcperfstats/analysis/metrics/lib/plot/job_detail_bokeh_plot_descriptions.py"
  - "hpcperfstats/analysis/metrics/lib/plot/summary_metric_descriptions.py"
  - "hpcperfstats/site/frontend/src/components/JobListHeaderFilters.tsx"
  - "hpcperfstats/site/frontend/src/components/LayoutPub.tsx"
  - "hpcperfstats/site/frontend/src/components/NavLink.tsx"
  - "hpcperfstats/site/frontend/src/utils/extended-search-*.ts"
  - "hpcperfstats/site/frontend/src/utils/extended-search-*/**/*.ts"
  - "hpcperfstats/site/frontend/src/utils/generate-variable-metadata-monitor-events.py"
  - "hpcperfstats/site/frontend/src/utils/jobMetricDisplayLabels.ts"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*.js"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*.ts"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*/**/*.js"
  - "hpcperfstats/site/frontend/src/utils/variableMetadata*/**/*.ts"
  - "hpcperfstats/site/frontend/src/views/HostDetail.tsx"
  - "hpcperfstats/site/frontend/src/views/JobDetail.tsx"
  - "hpcperfstats/site/frontend/src/views/JobList.tsx"
  - "hpcperfstats/site/frontend/src/views/Search.tsx"
  - "hpcperfstats/site/frontend/src/views/TypeDetail.tsx"
  - "hpcperfstats/site/lib/machine/job_detail_artifacts.py"
  - "hpcperfstats/site/lib/machine/job_list_*.py"
  - "hpcperfstats/site/lib/machine/job_list_*/**/*.py"
  - "hpcperfstats/site/lib/machine/job_plot_artifacts.py"
  - "scripts/docs/gen_monitor_variables_consumer_map.py"
---
# Researcher Web UI Docs Sync

Keep the web UI tutorial and metrics reference synchronized with the job list, search, navigation and Job Detail metrics/plots/tabs, and include explicit user value rationale for every data surface

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

When anything a researcher sees on the website changes (job list, search, navigation, Job Detail), update in the same task:

- `HPCPerfStats/docs/tutorials/explore-jobs-in-the-web-ui.md` - the tutorial: one reliable path from finding a job to its tabs (search, job list, Job Detail steps, Print).
- `HPCPerfStats/docs/reference/web-ui-metrics.md` - the reference: scheduler fields, every panel and tab, the metric catalog, plot surfaces, the symptom checklist and the concept references.

Each fact lives on one of the two pages; the tutorial links to the reference heading instead of repeating a definition (`.claude/rules/docs-structure-and-style.md`).

## Trigger conditions

- Changes to job-detail API payload shape or semantics in:
  - `hpcperfstats/site/lib/machine/api.py` (`job_detail`, `job_plots`, multiprecision/detail artifacts, `metrics_list`, fsio/gpu summary fields, xalt/process/schema sections)
  - `hpcperfstats/site/lib/machine/job_plot_artifacts.py`
  - `hpcperfstats/site/lib/machine/job_detail_artifacts.py`
- Changes to Job Detail frontend tabs/panels/labels in:
  - `hpcperfstats/site/frontend/src/views/JobDetail.tsx`
  - `hpcperfstats/site/frontend/src/utils/jobMetricDisplayLabels.ts`
  - `hpcperfstats/site/frontend/src/utils/variableMetadata*.ts`
- Changes to job discovery and navigation in:
  - `hpcperfstats/site/frontend/src/views/JobList.tsx`, `Search.tsx`, `HostDetail.tsx`, `TypeDetail.tsx`
  - `hpcperfstats/site/frontend/src/components/JobListHeaderFilters.tsx`, `LayoutPub.tsx`, `NavLink.tsx`
  - `hpcperfstats/site/frontend/src/utils/extended-search-*.ts`
  - `hpcperfstats/site/lib/machine/job_list_*.py` (filters, filter summary, state groups, queue wait, performance columns)
- Changes to job metric catalog/meaning in:
  - `hpcperfstats/analysis/metrics/lib/metrics.py` (`job_metrics_catalog_entries`, metric keys/units/no-data behavior)
- Any new metric, plot, graph, table, tab, field, or unavailable/no-data behavior visible on the Job Detail page.

## Required documentation updates

1. One-to-one metric map
   - Keep the Metric catalog section of `web-ui-metrics.md` aligned one-for-one with current `jobMetricDisplayLabels` keys and active catalog metrics.
   - If a metric key is added/renamed/removed, apply the same change in the doc in the same task.
   - Keep units and names consistent with the current UI/API output.

2. Surface-level coverage
   - Document every current Job Detail surface/tab:
     - Job overview
     - Resources
     - Metrics
     - Summary plots
     - Roofline
     - Multiprecision Mix
     - Processes
     - Execution and hosts
     - Device data
   - For each surface, describe what data comes from where (artifact/API source) and any loading/unavailable behavior users can observe.

3. User value requirement (mandatory)
   - For every user-visible data element (metric, plot, table, field), explicitly answer:
     - "Why is this useful to me as a user/researcher?"
   - Keep this concrete and action-oriented:
     - what decision the signal helps make,
     - what failure/bottleneck it can detect,
     - what follow-up check/tuning action it suggests.

4. Diagnostic correctness
   - Remove stale guidance that refers to surfaces no longer on the Job Detail page.
   - Ensure recommendations match current code behavior (for example progressive plot loading, staff vs non-staff no-data messaging, and artifact-backed fields).

5. User-facing scope only (no implementation internals)
   - Keep both pages focused on using the website as a researcher/user.
   - Do not include backend construction details (API endpoint names, artifact/cache internals, pipeline/staging mechanics, model/serializer internals, storage implementation terms).
   - Do not include staff-only guidance, staff-only UI fields, or operator-only troubleshooting context.
   - If a concept is needed for user interpretation, describe behavior in UI terms only.
   - Avoid internal conformance wording in user-facing prose (for example "one-for-one with current labels").

6. Availability-note style (single warning policy)
   - Keep one general availability note near the top of each page explaining that not all data appears for every job/architecture and that missing data is reported in the UI.
   - Do not repeat per-metric/per-tab "if data is unavailable" warnings throughout the document unless a behavior is unique and materially different from the general policy.

7. No document history
   - Do not keep a document history or changelog table, and do not describe what changed or what the UI used to do; `git log` is the history. Write per `.claude/rules/docs-current-state-only.md`.

8. CS/HPC concept annotation policy (paper-style citations)
   - Any computer-science or HPC concept used in explanatory prose in `web-ui-metrics.md` carries a numbered citation that points to the Concept references table (for example `[[3]](#ref-3)`; no `<sup>`, which the Markdown lint rejects).
   - Keep external URLs out of the body prose; place canonical external links in the Concept references table only.
   - Each table row carries a stable `<a id="ref-N"></a>` anchor; keep numbers stable and update entries when concepts are added, renamed, or removed.
   - Prefer broadly reliable references (Wikipedia first when suitable; otherwise established HPC documentation such as NERSC).

9. Page shape
   - Follow the tutorial and reference templates in `docs/reference/documentation-style.md`: no table of contents and no section numbers (GitHub builds the outline), a purpose + audience line after the H1, and no "last updated" date (`git log` dates the page).
   - Headings are stable anchors: the tutorial and other pages link to `web-ui-metrics.md#<heading>`; renaming a heading means fixing those links (the layout test checks them).

10. Discovery first
   - The tutorial starts with finding jobs and reading the job list before the Job Detail steps.
   - Its first step names Extended search as the path for finding specific jobs (job ID, user, project, queue, end time window, metric thresholds).

## Validation checklist before closing

- Metric keys in `web-ui-metrics.md` match `jobMetricDisplayLabels` and the `metrics.py` catalog (staff-only metrics in `STAFF_ONLY_JOB_METRICS` excluded).
- Every currently rendered Job Detail tab/panel is represented in `web-ui-metrics.md`.
- Every documented data source includes an explicit user/researcher usefulness statement.
- No outdated tab/plot/field names remain on either page.
- No document history table or changelog prose remains.
- CS/HPC concepts in explanatory prose cite `[[N]](#ref-N)` anchors that exist in Concept references.
- The layout test (`hpcperfstats/tests/test_docs_layout.py`) passes, so every cross-page anchor resolves.
- The tutorial's first step covers Extended search for finding specific jobs.

## Overlap

- `.claude/rules/job-detail-analysis-tab-consistency.md` - SPA Job Detail analysis-tab chrome and error presentation patterns before documenting plot tabs.
- `.claude/rules/variable-metadata-cross-source-sync.md` and `.claude/rules/variable-metadata-derived-metrics-sync.md` for tooltip/metadata alignment.
- `.claude/rules/end-to-end-feature-wiring-contract.md` for multi-layer feature updates.
- `.claude/rules/testing-doc-sync.md` when testing workflow/docs also change.

---
paths:
  - "hpcperfstats/site/frontend/**"
---
# Job Detail Analysis Tab Consistency

When adding or changing a tab under **Job Detail → Analysis** (the Bootstrap nav shared by Metrics, Summary plots, Roofline, Multiprecision Mix, Processes, etc.), align presentation with existing tabs unless there is an explicit product reason not to.

## Plot tabs (Bokeh panels)

Canonical patterns live in **`hpcperfstats/site/frontend/src/views/JobDetail.tsx`** → **`renderSinglePlotPanel`** and **`PlotPanel`** → **`BokehEmbed`**.

### Structure

- **Section chrome**: Wrap each chart block in **`job-detail-single-plot-host`** / **`mb-3 w-full`**, **`h3`** title, then **`PlotPanel`** only — no intro paragraph under the title.
- **No tablist intro blurbs**: Do **not** add a secondary title or intro paragraph under the analysis tablist (anti-pattern: Roofline “CPU and GPU roofline charts for this job.”). Per-chart **`h3`** headings are required; tab-level prose under the tablist is not.
- **Embed**: Always **`PlotPanel`** (do not call **`BokehEmbed`** directly from the page for parity).

### Loading / unavailable messaging

- **Performance rank gate**: before any plot load, require `job_data.performance.sort_rank === 0`. Until then show only the gate strings (**Plots not yet completed.** for ranks 1/6; **No plots available for this job** for 2–5/missing) inside Summary plots / Roofline / Multiprecision Mix — not on Metrics.
- **Unavailable plots**: **`BokehEmbed`** shows the user-visible **`Unavailable — Data not available.`** status line for everyone; staff-only expandable detail uses **`unavailableReason`** from the API (`job_plot_artifacts` / `job_detail_artifacts` style strings — mirror **`Missing … in host_data`** / **`Missing … in job metrics`** phrasing used by summary and roofline builders).
- **Do not** drive multiprecision or other artifact-backed embed **`isLoading`** from **`detailsLoading`** when plot payloads already arrive with **`getJobDetailLight`** — that flashes misleading **Loading …** copy instead of the same unavailable surfacing as Summary/Roofline.
- Progressive **`job_plots`** tabs continue to use **`plots[key].loading`** as **`isLoadingExternal`** on **`PlotPanel`**.
- **Multi-plot readiness order**: on tabs that stack more than one Bokeh panel (**Roofline**, **Multiprecision Mix**), DOM order must put **ready** embeds (item present, not loading, no unavailable reason) before **loading**, then **unavailable/error**. Equal ranks keep catalog order (CPU before GPU). Use **`sortByPlotReadiness`** / **`job-detail-plot-readiness-order.ts`**. Summary remains a single panel (no reorder). Print may still omit unavailable blocks; do not require print snapshot reorder.

### Regression expectation

Any new plot-class tab needs **`JobDetail.test.tsx`** coverage analogous to existing Summary/Roofline/Multiprecision tests (title + plot panel present; no Host-level plot intro; unavailable messaging stable).

## Non-plot tabs

Follow neighboring tabs for typography (**`h3`** subsection headings), **`text-muted`** empty states (**Data not available.** where tables/lists would render), and role/tabpanel wiring (**`aria-labelledby`** / **`hidden`**).

### Metrics tab source subsections

- Group `metrics_list` rows by API **`type`** into ordered **`h3`** sections inside Shadcn **`Card`** chrome (same rounded family as Job overview): **CPU → GPU → File System → Network → Misc** (map in [`jobMetricSourceSections.ts`](hpcperfstats/site/frontend/src/utils/jobMetricSourceSections.ts)).
- **CPU** includes host CPU/PMC/IMC/DF/RAPL/CHA plus **`host_mem` / `host_numa`**; GPU includes `nvidia_gpu` / `amd_gpu` / **`intel_gpu`** / `gpu`; Network includes IB/OPA/Ethernet/LNET (`host_ib`, `host_opa`, `host_net`, `net`, `host_lnet`, `lnet`).
- **Always show Network** (empty body: muted **Data not available.**). **Hide** empty GPU, File System, and Misc headings.
- Preserve post-merge display order within each section (including combined DP/SP vector-width row under CPU). Two-column tables stay **per section**.
- **Valued vs non-value split:** each section’s main tables show only rows with a displayable `value`. All non-value rows (null/empty `value`, including processing errors and `"Metric not computed"`) go into a default-**closed** Shadcn **`Collapsible`** titled **Metrics not computed (N)** at the bottom of that section, reusing the same metric table layout. Omit the empty **Data not available.** paragraph when the section has only non-value rows. During Job Detail **Print** prep, force these collapsibles open (same idea as GPU inventory).
- **Value cells wrap** (`whitespace-normal` / `break-words`) so long metric values and staff `no_data_reason` text do not force a horizontal scrollbar; label/`th` column stays nowrap. Do not change shared `Table`/`TableCell` defaults for other Job Detail tables.

### Resources section Cards

- Wrap Resources blocks in **`Card`** chrome in order **Watt hours → GPU Information → Shared File Systems → Client/Server logs**.
- **GPU Information:** aggregate stats are the main surface; **GPU inventory** is a default-**closed** `Collapsible` under the aggregates.

## Print layout

Job Detail **Print** uses the browser print dialog (`window.print` → Save as PDF). Do **not** add CDN or npm PDF libraries (`jspdf` / `html2canvas`).

- **In-scope surfaces:** Job overview, Resources, Metrics, Summary plots, Roofline, Multiprecision Mix.
- **Out of scope:** Processes, Execution and hosts, Device data (mark with **`job-detail-print-out-of-scope`**; do not `keepMounted` for print).
- **Prep:** set **`data-job-detail-print="1"`** on the page wrapper; force-load multiprecision + plots; **`keepMounted`** + mount in-scope **`PlotPanel`**s even when the active tab differs; open GPU inventory collapsibles **and Metrics not computed collapsibles**; disable Bokeh viewport defer during prep so embeds can measure; pass **`previewMode`** + **`printCaptureLayout`** + staggered embeds (one-shot maximize/`window.resize` for stretch_width grids and pie label paint; **no** continuous resize listener); freeze settled plot payloads; wait until mounted targets have non-zero shadow canvases (`waitForPrintBokehCanvases` / `collectBokehCanvases`) before snapshot; **prefer Bokeh `view.export("png")`** (force-paints dual-renderer legend text) for print data URLs, with shadow-canvas composite fallback; **strip** in-plot help `Label(text="?")` / hit HoverTools on print embeds (`stripHelpMarkers`); **capture → React-state `<img>`** then dispose **only captured** Bokeh targets before **`window.print`**; **omit** unavailable/error plot blocks from print; if a plot **has data** but capture yields no snapshot, **keep the live `PlotPanel`** (never silently hide). Clearing print layout must drop **`previewMode`/`printCaptureLayout`** so a zero-size print failure cannot stick on the interactive Summary tab.
- **CSS:** screen + `@media print` rules in **`globals.css`** keyed off **`[data-job-detail-print]`** (override Base UI **`[hidden]`** on in-scope panels with `display: block !important`; hide chrome, tablist, Print button, out-of-scope panels, VariableInfoLabel **`?`** / tooltips, `.bokeh-plot-unavailable`). Print also omits the **Bokeh canvas** help `?` via embed strip (CSS cannot hide that glyph).
- **Cleanup:** `afterprint` (plus a safety timeout) clears print layout so normal tab lazy-mount resumes.
- **Tests:** **`JobDetail.test.tsx`** + **`job-detail-print.ts`** helpers; researcher doc per **`researcher-job-detail-doc-sync.mdc`**.

## Documentation

When user-visible plot-tab behavior or semantics change, update **`docs/reference/web-ui-metrics.md`** (and **`docs/tutorials/explore-jobs-in-the-web-ui.md`** when a step changes) per **`researcher-job-detail-doc-sync.mdc`**.

## Overlap

- **`researcher-job-detail-doc-sync.mdc`** — researcher-facing Job Detail docs when surfaces change.
- **`bokeh-layout-surface-split.mdc`** — **`BokehEmbed`** contract and layout defaults.
- **`react-next-ts-cursor-rule.mdc`** — SPA patterns for touched frontend files.
- **`web-pages-e2e-test-maintenance.mdc`** — Playwright/static HTML behavior updates.
- **`no-cdn-in-production.mdc`** — Print must stay browser-native (no CDN PDF stacks).

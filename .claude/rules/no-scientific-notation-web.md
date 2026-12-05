---
paths:
  - ".claude/rules/bokeh-layout-surface-split.md"
  - "hpcperfstats/analysis/metrics/lib/plot/**"
  - "hpcperfstats/site/frontend/**/**/*.js"
  - "hpcperfstats/site/frontend/**/**/*.jsx"
  - "hpcperfstats/site/lib/machine/bokeh_plot_layout.py"
---
# No Scientific Notation On Website Or Plots

Forbid scientific notation in all user-visible website text and Bokeh plots

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Scientific notation (e.g. `1.2e+10`, `1.2E-7`, `10³` / `1e10` style axis labels, `%e` / `{:e}` formatting) must not appear anywhere users see: React UI, Django-rendered HTML, Bokeh axis labels, hover tooltips, color-bar ticks, table cells, or plot titles.

## Required behavior

- React / JS: Do not use `toExponential`, `toPrecision` when the result can show `e`/`E`. Prefer `formatDecimalStandard` from `hpcperfstats/site/frontend/src/utils/formatDecimal.js`, or `Intl.NumberFormat` with `notation: "standard"`.
- Bokeh (Python): For linear numeric axes and color bars, use `BasicTickFormatter(use_scientific=False)` or `set_linear_axes_plain_numeric` / `new_plain_linear_tick_formatter` from `hpcperfstats/analysis/metrics/lib/gen/utils.py`. For log-scale axes, set `new_plain_log_tick_formatter()` on each axis (the Roofline plots in `plot/roofline.py` do; regression `test_roofline_log_axes_use_plain_decimal_ticks`), not the default `LogTickFormatter` exponent ticks. Hovers show pre-formatted string columns, never default hover numeric formatting or CustomJS: build `<name>_plain` columns with `hover_plain_columns()` / `format_plain_decimal()` (same module) and reference `@<name>_plain` in the tooltip (Summary, TypeDetail, Roofline `ai_plain` / `perf_plain`).
- Python strings shown to users: Do not use `%e`, `format(x, "e")`, or `numpy.format_float_scientific` for display. Use fixed-point or decimal/grouped formatting that never emits exponent notation.

## When adding new plots or numeric UI

- Reuse the helpers above; extend them if a new surface needs the same policy.
- If a third-party chart library is introduced, configure it explicitly for decimal/standard notation and verify tick labels and tooltips in the browser.

## Overlap

- Complements the Django plotting under `hpcperfstats/site/` / `hpcperfstats/analysis/metrics/lib/plot/`. This rule is the hard ban on scientific notation for display; other rules do not relax it.
- `react-nextjs-frontend.md` - UI code conventions and tests for the SPA; it does not relax this ban.

Dated history: `docs/history/no-scientific-notation-web-incidents.md`.

---
paths:
  - "**/hpcperfstats/analysis/**/*.py"
  - "**/hpcperfstats/site/lib/machine/**/*.py"
---
# Job Summary Metric Sanity (Rates And Percentages)

Job summary bandwidth and percentage metrics must stay physically plausible (no huge negatives)

## Problem

- **Counter wraps, resets, missing samples, or bad time bases** can produce **negative or absurd** derived values (e.g. IB/Eth/Block **MB/s or GB/s**, **Time imbal [%]** orders of magnitude outside 0–100).
- These show up on **job detail / summary** surfaces backed by aggregated metrics and `host_data`-derived logic.

## Expectations

- **Bandwidth-style rates** shown as throughput must be **non-negative** unless the product explicitly models signed flow *and* the UI labels that (default: treat as magnitude, clamp or fix upstream deltas).
- **Percentages** meant as utilization or imbalance must stay in a **documented bounded range** (default **0–100** unless a different range is explicitly documented in code and UI labels), not millions.

## Implementation guidance

- Prefer fixing **delta / aggregation** logic (correct ordering, monotonic counters, duration guards) over only clamping display.
- If clamping for display, do it **consistently** with **`no-scientific-notation-web.mdc`** formatting and keep **one** definition of the metric (avoid divergent API vs table vs plot).
- Add or extend **tests** under analysis or machine tests when changing formulas for summary columns.

## Overlap

- Complements **`runtime-resource-and-metrics-safety.mdc`** for regression tests on aggregation changes.

---
paths:
  - ".claude/rules/gpu-host-data-source-priority.md"
  - "hpcperfstats/analysis/metrics/**"
  - "hpcperfstats/analysis/metrics/lib/**"
  - "hpcperfstats/analysis/metrics/lib/gpu_job_detail_summary.py"
  - "hpcperfstats/analysis/metrics/lib/metrics.py"
  - "hpcperfstats/site/frontend/src/views/JobDetail.tsx"
  - "hpcperfstats/site/lib/machine/api.py"
  - "hpcperfstats/site/lib/machine/job_detail_artifacts.py"
---
# GPU host_data source priority

Keep GPU job-detail metrics aligned with monitor host_data source precedence

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

GPU-derived job-detail fields (including `gpu_count`, utilization summaries, and Resources inventory) must follow monitor-emitted `host_data.type` contracts and a deterministic source precedence.

## Source precedence contract

- Prefer `nvidia_gpu` when present; otherwise `amd_gpu`; otherwise `intel_gpu` (monitor PVC/XPUM path) for equivalent GPU summary fields.
- Do not merge NVIDIA, AMD, and Intel streams into a mixed synthetic GPU type for a single field unless a feature explicitly requires mixed-vendor aggregation and tests are added.
- For newly added GPU summary statistics from monitor payloads, wire the same precedence into analysis (`gpu_job_detail_summary.py`, metrics classes), API assembly, and UI rendering in the same task.

## Per-device identity (`host_data.dev`)

- GPU ingest must retain monitor `dev` through collapse and Timescale insert (`unique_together` includes `dev`; empty -> `''`, never NULL for uniqueness).
- Analysis and Job Detail inventory group by `(host, dev)`. Summary / node-level plots sum across `dev` per sample (`ColumnarJobTable.get_aggregate`). Exception: GPU roofline scatter uses `ColumnarJobTable.get_aggregate(..., group_by_dev=True)` so each point is one `(host, dev, time)` sample (not a host-wide sum of devices). CPU roofline stays hostxtime. The navy roof curve remains host-level (`host_roofline_peak`).
- `gpu_count` is a node count: collapse uses MAX across duplicate emits (never SUM of per-device copies of N -> N²).
- Legacy rows with empty `dev` are node aggregates - UI must not claim one row per GPU. On GPU roofline, empty `dev` is still one scatter bucket (`''`). On a host that also has per-device rows of the same events, the GPU stats (`FrameIndex.gpu_group_stats`, `reduce_gpu_agg_to_util_stats`) drop the `''` rows, so they never count as one more GPU.
- Per-host GPU count: `ColumnarJobTable.gpu_count_by_host` (affinity `gpu_list`, else `max(gpu_count, util devices)`) is the one rule; `gpu_count_total` sums it, and the Summary GPU util y-axis top is its largest host x 100.
- `max_gpu_power` is the peak of one GPU (`gpu_group_stats` vmax), not the peak of a host's device mean.

## DCGM blank-family sentinels

- NVIDIA DCGM blank-family values (`DCGM_FP64_BLANK` / `DCGM_INT64_BLANK` and offsets; see `hpcperfstats/lib/dcgm_blank.py` mirroring `dcgm_structs.h`) are missing telemetry, not real watts/%/bitmasks.
- Reject blanks before sum/mean/max/OR in analysis, job-detail, plots, and nvidia ingest collapse. Soft clamps without blank semantics are forbidden. Columnar GPU readers share one per-row gate, `FrameIndex._gpu_usable` (no blank, affinity device), applied before the device mean in `_pivot_rows` (pivot and cluster grids), in `raw_rows` (`job_value_mean`) and in `gpu_group_stats`; `get_aggregate` applies blank and affinity filters to GPU types at both grains. GPU `job_value_mean` callers pass `reject_dcgm_blank=True`. Regression: `test_gpu_reader_gates.py`.
- Clock-throttle decode must not print `unknown (0x…)` for blank or no-known-bit garbage masks.

## Cross-layer consistency

- Keep Django API assembly (`hpcperfstats/site/lib/machine/api.py` / `job_detail_artifacts.py`) and frontend consumers consistent for default/no-data behavior.
- Treat monitor `host_data.type` names as the contract. If monitor naming changes, update analysis/API precedence and tests together.
- When adding a new GPU summary field, also update user-facing definitions/docs in the same task.
- Complements `.claude/rules/monitor-analysis-architecture-sync.md` for host_data type alignment.

## Required tests when behavior changes

- Extend API / summary tests covering:
  - NVIDIA-only payloads
  - AMD-only payloads
  - Intel-only payloads
  - both/triple-present precedence (first vendor wins; no merge)
  - no-GPU fallback behavior
  - DCGM blank rejection where applicable
- If UI behavior changes, update web page E2E tests as required by `.claude/rules/web-pages-e2e-test-maintenance.md`.

## Overlap

- `.claude/rules/host-data-value-sentinel-contract.md` - monitor value sentinels (`value < 0`) are a separate, catalog-wide convention from the DCGM blank-family sentinels above; GPU readers apply both.
- Complements `.claude/rules/monitor-analysis-architecture-sync.md` (host_data type contracts) and `.claude/rules/variable-metadata-monitor-contract.md` (counter/event naming contract).

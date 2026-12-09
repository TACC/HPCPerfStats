"""
K3 summary series: the data half of ``SummaryPlot.plot`` over a
ColumnarJobTable.

``build_summary_series`` reproduces, column by column, the merged
``(host, time, metric…)`` frame and the ``(name, label, y_top)`` render list
that ``SummaryPlot.plot`` assembled with pandas merges, so the Bokeh layer
only turns arrays into glyphs. The spec tables (``_SUMMARY_SINGLE_SPECS``,
first-win tries, order keys, hardware-error counters) stay in
``summaryplot`` and are imported lazily to avoid an import cycle.

Attributes:
  WATT_UNIQUE_ROUND_DECIMALS: Rounding before the unique-watt collapse
    (``dcgm_cpu_power_agg``; history rows of the retired per-CPU key only).
  NODE_POWER_MODULE_COLUMNS: Module-power columns for the node estimate,
    first > 0 per row wins (new ``host_power_socket`` sum, then history).
  NODE_POWER_CPU_COLUMNS: CPU-power columns for the node estimate, first
    present per row wins (socket sum, retired DCGM key, Intel/AMD RAPL).
  RAPL_MJ_RATE_TO_W: ``arc`` of the RAPL ``*_energy`` keys (running totals
    in mJ, wrap undone at ingest) to watts.
  FREQ_GHZ_SCALE: ``freq = FREQ_GHZ_SCALE * acycles / mcycles``.
  FREQ_PLOT_MIN_MAX: ``freq`` is plotted only when its maximum exceeds this.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from hpcperfstats.analysis.metrics.lib.columnar import segments as sg
from hpcperfstats.analysis.metrics.lib.columnar.kernels import AggTable
from hpcperfstats.analysis.metrics.lib.columnar.series_frame import (
  SeriesFrame,
  inner_join,
  outer_join_sum,
)
from hpcperfstats.analysis.metrics.lib.gen.imc_cas_bw import (
  DDR_CAS_GIB,
  HBM_CAS_GIB,
)
from hpcperfstats.analysis.metrics.lib.gpu_job_detail_summary import (
  GPU_TYPE_PRECEDENCE,
)
from hpcperfstats.dbload.lib.monitor_naming.canonical import (
  AMD_DF_STATS_TYPES,
  CHA_TYPENAME_PRIORITY,
  OPA_DATA_BYTES_PER_COUNT,
)
from hpcperfstats.dbload.lib.monitor_naming.resolve import (
  amd_df_bw_event_conv_tries,
  amd_df_types_probe_order,
  dram_cas_read_write_pairs,
  events_probe_names,
  hbm_cas_read_write_pairs,
  imc_types_probe_order,
  type_probe_names,
)

WATT_UNIQUE_ROUND_DECIMALS = 3
# Node power estimate inputs, in priority order (D35; first two of each are
# ``host_power_socket`` sums, the next the retired keys kept for history).
NODE_POWER_MODULE_COLUMNS = ("sock_module_power_w", "nv_module_power_w")
NODE_POWER_CPU_COLUMNS = (
  "sock_power_w",
  "dcg_cpu_power_w",
  "watts",
  "amd_pkg_w",
)
RAPL_MJ_RATE_TO_W = 1e-3
FREQ_GHZ_SCALE = 2.7
FREQ_PLOT_MIN_MAX = 500.0


@dataclass
class SummarySeries:
  """
  Output of :func:`build_summary_series`.

  Attributes:
    frame: Merged per-host series (``host``, ``time`` base plus metric
      columns in merge order).
    render_specs: ``(name, label, y_top)`` rows in subplot order.
    metrics: ``(typ, val, events, name, conv, label)`` rows considered
      (``_summary_metric_specs`` plus ``freq`` when derived).
  """

  frame: SeriesFrame
  render_specs: list[tuple[str, str, float | None]] = field(
    default_factory=list
  )
  metrics: list[tuple[Any, ...]] = field(default_factory=list)


def _sp() -> Any:
  """
  Lazy import of ``summaryplot`` (spec tables) to avoid an import cycle.

  Returns:
    Any: The ``summaryplot`` module.

  Examples:
    >>> hasattr(_sp(), "_SUMMARY_SINGLE_SPECS")
    True
  """
  from hpcperfstats.analysis.metrics.lib.plot import summaryplot

  return summaryplot


def feasible(schema: Any, typ: str, events: Sequence[str] | None) -> bool:
  """
  Return whether the schema knows an event of ``typ`` (a read is worth it).

  ``metrics._metric_type_events_feasible`` applies the same rule.

  Args:
    schema (Any): ``jt.schema`` (dict) or anything else (= feasible).
    typ (str): Type alias.
    events (Sequence[str] | None): Event names.

  Returns:
    bool: Whether a read is worth trying.

  Examples:
    >>> feasible({"host_cpu": ["user"]}, "host_cpu", ["user"])
    True
    >>> feasible({"host_cpu": ["user"]}, "host_cpu", ["nice"])
    False
  """
  if not isinstance(schema, dict) or not schema:
    return True
  if not events:
    return any(t in schema for t in type_probe_names(typ))
  probed = set(events_probe_names(list(events), typ=typ))
  return any(
    t in schema and probed.intersection(schema[t])
    for t in type_probe_names(typ)
  )


def agg_if_feasible(
  jt: Any,
  typ: str,
  val_col: str,
  events: Sequence[str],
  conv: float,
  *,
  group_by_dev: bool = False,
) -> AggTable:
  """
  ``_get_agg_if_feasible``: first probe type with rows, or an empty table.

  Args:
    jt (Any): ColumnarJobTable.
    typ (str): Type alias.
    val_col (str): Column.
    events (Sequence[str]): Event names.
    conv (float): Multiplier.
    group_by_dev (bool): Per-device rows.

  Returns:
    AggTable: Aggregate rows.

  Examples:
    >>> agg_if_feasible(jt, "host_cpu", "arc", ["user"], 0.01)  # doctest: +SKIP
  """
  schema = jt.schema if isinstance(getattr(jt, "schema", None), dict) else {}
  if not feasible(schema, typ, events):
    return AggTable.zero(by_dev=group_by_dev)
  ev = events_probe_names(list(events), typ=typ)
  for t in type_probe_names(typ):
    if not feasible(schema, t, events):
      continue
    agg = jt.get_aggregate(t, val_col, ev, conv, group_by_dev=group_by_dev)
    if not agg.empty:
      return agg
  return AggTable.zero(by_dev=group_by_dev)


def unique_watt_sum(agg: AggTable) -> AggTable:
  """
  ``sum_unique_watt_values_per_host_time``: per ``(host, time)`` sum of
  distinct rounded finite watt paints across device rows.

  Args:
    agg (AggTable): Per-device rows (``dev_id`` set).

  Returns:
    AggTable: Host-level rows (groups without a finite paint vanish).

  Examples:
    >>> import numpy as np
    >>> t = AggTable(
    ...   np.array([0, 0, 0]),
    ...   np.array([1, 1, 1]),
    ...   np.array([45.0, 45.0, 30.0]),
    ...   np.array([1, 2, 3]),
    ... )
    >>> unique_watt_sum(t).sum_val.tolist()
    [75.0]
  """
  if agg.empty:
    return AggTable.zero()
  fin = np.isfinite(agg.sum_val)
  if not fin.any():
    return AggTable.zero()
  host = agg.host_id[fin].astype(np.int64)
  time = agg.time_us[fin].astype(np.int64)
  vals = np.round(agg.sum_val[fin], WATT_UNIQUE_ROUND_DECIMALS)
  axis = np.unique(time)
  key = sg.composite_key(host, np.searchsorted(axis, time).astype(np.int64))
  # Unique (key, value) pairs, then sum values per key.
  pair = np.unique(np.stack([key, vals.view(np.int64)], axis=1), axis=0)
  keys_u, sums, _c = sg.group_sum(pair[:, 0], pair[:, 1].view(np.float64))
  hosts = (keys_u >> sg.TIME_BITS).astype(np.int64)
  times = axis[keys_u & ((1 << sg.TIME_BITS) - 1)].astype(np.int64)
  return AggTable(hosts, times, sums)


def dcgm_cpu_power_util_agg(jt: Any, conv: float = 1.0) -> AggTable:
  """
  ``_get_dcgm_cpu_power_util_agg``: Grace socket watts without per-CPU
  replica overcount.

  Args:
    jt (Any): ColumnarJobTable.
    conv (float): Multiplier.

  Returns:
    AggTable: Host-level unique-watt sums.

  Examples:
    >>> dcgm_cpu_power_util_agg(jt)  # doctest: +SKIP
  """
  return unique_watt_sum(
    agg_if_feasible(
      jt,
      "host_cpu_hw",
      "value",
      ["dcgm_cpu_power_util_w"],
      conv,
      group_by_dev=True,
    )
  )


def bw_table(agg: AggTable) -> AggTable | None:
  """
  ``agg_sum_val_to_bw_frame``: the table itself, or None when empty or all
  non-finite.

  Args:
    agg (AggTable): Aggregate rows.

  Returns:
    AggTable | None: Usable table.

  Examples:
    >>> import numpy as np
    >>> bw_table(
    ...   AggTable(np.array([0]), np.array([1]), np.array([np.nan]))
    ... ) is None
    True
  """
  if agg.empty or not np.isfinite(agg.sum_val).any():
    return None
  return agg


def combine_bw(dram: AggTable | None, hbm: AggTable | None) -> AggTable | None:
  """
  ``combine_cas_bw_frames``: outer-join DDR and HBM and sum, or the usable
  side alone, or None.

  Args:
    dram (AggTable | None): DDR CAS bandwidth.
    hbm (AggTable | None): HBM CAS bandwidth.

  Returns:
    AggTable | None: Combined table.

  Examples:
    >>> combine_bw(None, None) is None
    True
  """
  d = bw_table(dram) if dram is not None else None
  h = bw_table(hbm) if hbm is not None else None
  if d is not None and h is not None:
    return bw_table(outer_join_sum(d, h))
  return d if d is not None else h


def weighted_event_sum(
  jt: Any,
  typ: str,
  val_col: str,
  event_weights: Sequence[tuple[str, float]],
  conv: float,
) -> AggTable:
  """
  Per-sample ``sum(weight x event)`` over the samples every read event has.

  Events without rows (absent counters) are left out; a sample missing from
  any event that has rows is dropped, never summed partially. The sum is
  clamped at 0 (a negative weight subtracts a separately scaled counter).

  Args:
    jt (Any): ColumnarJobTable.
    typ (str): Type alias.
    val_col (str): Column.
    event_weights (Sequence[tuple[str, float]]): ``(event, weight)`` pairs.
    conv (float): Multiplier applied to every event.

  Returns:
    AggTable: Weighted rows (empty when no event has rows).

  Examples:
    >>> weighted_event_sum(
    ...   jt, "host_cpu_hw", "arc", [("fp_ops_retired", 1.0)], 1e-9
    ... )  # doctest: +SKIP
  """
  out: AggTable | None = None
  for ev, weight in event_weights:
    agg = agg_if_feasible(jt, typ, val_col, [ev], conv * weight)
    if agg.empty:
      continue
    if out is None:
      out = agg
      continue
    li, ri = inner_join(out, agg)
    out = AggTable(
      out.host_id[li], out.time_us[li], out.sum_val[li] + agg.sum_val[ri]
    )
  if out is None:
    return AggTable.zero()
  return AggTable(out.host_id, out.time_us, np.maximum(out.sum_val, 0.0))


def _merge_first_full_coverage(
  frame: SeriesFrame, jt: Any, name: str, val_col: str, tries: Sequence[Any]
) -> None:
  """
  ``_merge_first_full_coverage``: first try whose column has no NaN sticks.

  Args:
    frame (SeriesFrame): Target frame.
    jt (Any): ColumnarJobTable.
    name (str): Column name.
    val_col (str): Column.
    tries (Sequence[Any]): ``(typ, events, conv[, required])`` rows;
      ``events`` of ``(event, weight)`` pairs go through
      ``weighted_event_sum``; a try is skipped unless every ``required``
      event of ``typ`` covers every sample (``weighted_event_sum`` drops an
      all-sentinel event, so a difference would silently lose its term).

  Returns:
    None

  Examples:
    >>> _merge_first_full_coverage(
    ...   frame, jt, "flops64b", "arc", []
    ... )  # doctest: +SKIP
  """
  for typ, events, conv, *required in tries:
    if any(
      np.isnan(
        frame.join_values(agg_if_feasible(jt, typ, val_col, [ev], 1.0))
      ).any()
      for ev in (required[0] if required else ())
    ):
      continue
    if events and isinstance(events[0], tuple):
      agg = weighted_event_sum(jt, typ, val_col, events, conv)
    else:
      agg = agg_if_feasible(jt, typ, val_col, list(events), conv)
    if agg.empty:
      continue
    vals = frame.join_values(agg)
    if np.isnan(vals).any():
      continue
    frame.set(name, vals)
    return


def _merge_intel_imc_cas_mbw(frame: SeriesFrame, jt: Any) -> None:
  """
  ``_merge_intel_imc_cas_mbw``: ``mbw`` from the first IMC type whose DDR
  and/or HBM CAS bandwidth covers every base row.

  Args:
    frame (SeriesFrame): Target frame.
    jt (Any): ColumnarJobTable.

  Returns:
    None

  Examples:
    >>> _merge_intel_imc_cas_mbw(frame, jt)  # doctest: +SKIP
  """
  for imc_typ in imc_types_probe_order():
    dram = None
    for read_ev, write_ev in dram_cas_read_write_pairs():
      dram = bw_table(
        agg_if_feasible(jt, imc_typ, "arc", [read_ev, write_ev], DDR_CAS_GIB)
      )
      if dram is not None:
        break
    hbm = None
    for read_ev, write_ev in hbm_cas_read_write_pairs():
      hbm = bw_table(
        agg_if_feasible(jt, imc_typ, "arc", [read_ev, write_ev], HBM_CAS_GIB)
      )
      if hbm is not None:
        break
    combined = combine_bw(dram, hbm)
    if combined is None:
      continue
    vals = frame.join_values(combined)
    if np.isnan(vals).any():
      continue
    frame.set("mbw", vals)
    return


def _merge_amd_df_mbw(frame: SeriesFrame, jt: Any) -> None:
  """
  ``_merge_amd_df_mbw``: ``amd_mbw`` from the first AMD DF type/event try
  with full coverage.

  Args:
    frame (SeriesFrame): Target frame.
    jt (Any): ColumnarJobTable.

  Returns:
    None

  Examples:
    >>> _merge_amd_df_mbw(frame, jt)  # doctest: +SKIP
  """
  for df_typ in amd_df_types_probe_order():
    tries = (
      amd_df_bw_event_conv_tries()[:1]
      if df_typ in AMD_DF_STATS_TYPES
      else amd_df_bw_event_conv_tries()[::-1]
    )
    for events, conv in tries:
      agg = agg_if_feasible(jt, df_typ, "arc", list(events), conv)
      if agg.empty:
        continue
      vals = frame.join_values(agg)
      if np.isnan(vals).any():
        continue
      frame.set("amd_mbw", vals)
      return


def _merge_mem_prefer_job(frame: SeriesFrame, jt: Any) -> None:
  """
  ``_merge_summary_mem_prefer_job``: ``mem`` from ``host_mem_job`` else
  ``host_mem`` (partial coverage accepted).

  Args:
    frame (SeriesFrame): Target frame.
    jt (Any): ColumnarJobTable.

  Returns:
    None

  Examples:
    >>> _merge_mem_prefer_job(frame, jt)  # doctest: +SKIP
  """
  conv = 1 / (1024 * 1024)
  for typ in ("host_mem_job", "host_mem"):
    agg = agg_if_feasible(jt, typ, "value", ["mem_used"], conv)
    if agg.empty:
      continue
    vals = frame.join_values(agg)
    if (~np.isnan(vals)).any():
      frame.set("mem", vals)
      return


def _merge_nvidia_gpu_util(frame: SeriesFrame, jt: Any) -> None:
  """
  ``_merge_nvidia_gpu_util_column``: ``gpu_util`` else ``utilization``,
  sparse coverage kept when any sample exists.

  Args:
    frame (SeriesFrame): Target frame.
    jt (Any): ColumnarJobTable.

  Returns:
    None

  Examples:
    >>> _merge_nvidia_gpu_util(frame, jt)  # doctest: +SKIP
  """
  sp = _sp()
  name = "nv_gpu_util"
  for events in (["gpu_util"], ["utilization"]):
    agg = agg_if_feasible(jt, "nvidia_gpu", "value", events, 1.0)
    if agg.empty:
      continue
    vals = frame.join_values(agg)
    if np.isnan(vals).any():
      keep_sparse = (
        name in sp._SUMMARY_ALLOW_PARTIAL_NULL and (~np.isnan(vals)).any()
      )
      if not keep_sparse:
        continue
    frame.set(name, vals)
    return


def _merge_cha_counter_arc_sum(frame: SeriesFrame, jt: Any) -> None:
  """
  ``_merge_cha_counter_arc_sum``: first CHA type in schema with known events.

  Args:
    frame (SeriesFrame): Target frame.
    jt (Any): ColumnarJobTable.

  Returns:
    None

  Examples:
    >>> _merge_cha_counter_arc_sum(frame, jt)  # doctest: +SKIP
  """
  schema = jt.schema if isinstance(getattr(jt, "schema", None), dict) else {}
  cha_events = _sp()._CHA_ARC_EVENTS
  for cha_typ in CHA_TYPENAME_PRIORITY:
    if cha_typ not in schema:
      continue
    have = set(schema[cha_typ])
    evs = [e for e in cha_events if e in have]
    if not evs:
      continue
    agg = agg_if_feasible(jt, cha_typ, "arc", evs, 1.0)
    if agg.empty:
      continue
    frame.set("cha_counter_arc_sum", frame.join_values(agg))
    return


def _merge_opa_fabric_if_no_ib(frame: SeriesFrame, jt: Any) -> None:
  """
  ``_merge_opa_fabric_if_no_ib_ext``: Omni-Path bytes fill ``ibbw`` when
  InfiniBand bytes are absent.

  Args:
    frame (SeriesFrame): Target frame.
    jt (Any): ColumnarJobTable.

  Returns:
    None

  Examples:
    >>> _merge_opa_fabric_if_no_ib(frame, jt)  # doctest: +SKIP
  """
  if "ibbw" in frame.columns and frame.any_finite("ibbw"):
    return
  agg = agg_if_feasible(
    jt,
    "host_opa",
    "arc",
    ["port_xmit_data", "port_rcv_data"],
    OPA_DATA_BYTES_PER_COUNT / (1024 * 1024),
  )
  if agg.empty:
    return
  frame.set("ibbw", frame.join_values(agg))


def node_power_terms(
  frame: SeriesFrame,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
  """
  Per-row inputs of the node power estimate (D35): the module reading,
  the CPU term and the NVIDIA GPU term.

  Module: the first ``NODE_POWER_MODULE_COLUMNS`` column with a reading
  > 0 on the row (``sock_module_power_w``, the sum of ``host_power_socket``
  ``module_power_w`` on GH200, else the retired ``nv_module_power_w``),
  NaN elsewhere. CPU: the first ``NODE_POWER_CPU_COLUMNS`` column present
  on the row (``sock_power_w``, the retired ``dcg_cpu_power_w``, Intel RAPL
  ``watts``, AMD RAPL ``amd_pkg_w``). GPU: ``nv_power_w`` (the sum of NVIDIA
  ``power_usage``). Missing terms are NaN.

  Args:
    frame (SeriesFrame): Frame carrying the power component columns.

  Returns:
    tuple[np.ndarray, np.ndarray, np.ndarray]: ``(module, cpu, gpu)`` float64
    arrays aligned with the frame rows.

  Examples:
    >>> import numpy as np
    >>> f = SeriesFrame.from_base(np.array([0, 0]), np.array([1, 2]), ["h"])
    >>> f.set("sock_module_power_w", np.array([0.0, 400.0]))
    >>> f.set("watts", np.array([100.0, 90.0]))
    >>> [a.tolist() for a in node_power_terms(f)]
    [[nan, 400.0], [100.0, 90.0], [nan, nan]]
  """
  n = len(frame)
  module = np.full(n, np.nan, dtype=np.float64)
  for col_name in NODE_POWER_MODULE_COLUMNS:
    mod = frame.columns.get(col_name)
    if mod is not None:
      module = np.where(np.isnan(module) & (mod > 0.0), mod, module)
  cpu = np.full(n, np.nan, dtype=np.float64)
  for col_name in NODE_POWER_CPU_COLUMNS:
    col = frame.columns.get(col_name)
    if col is not None:
      cpu = np.where(np.isnan(cpu), col, cpu)
  gv = frame.columns.get("nv_power_w")
  gpu = np.full(n, np.nan, dtype=np.float64) if gv is None else gv.copy()
  return module, cpu, gpu


def add_node_power_est_column(frame: SeriesFrame) -> None:
  """
  ``_add_node_power_est_column``: per row, a module reading > 0 alone, else
  CPU + GPU power (D35), from :func:`node_power_terms`. GPU-less nodes get
  the CPU term alone.

  Args:
    frame (SeriesFrame): Target frame (adds ``node_power_est_w``).

  Returns:
    None

  Examples:
    >>> import numpy as np
    >>> f = SeriesFrame.from_base(np.array([0, 0]), np.array([1, 2]), ["h"])
    >>> f.set("watts", np.array([100.0, np.nan]))
    >>> f.set("nv_power_w", np.array([50.0, 20.0]))
    >>> add_node_power_est_column(f)
    >>> f.columns["node_power_est_w"].tolist()
    [150.0, 20.0]
    >>> g = SeriesFrame.from_base(np.array([0]), np.array([1]), ["h"])
    >>> g.set("sock_power_w", np.array([90.0]))
    >>> add_node_power_est_column(g)
    >>> g.columns["node_power_est_w"].tolist()
    [90.0]
  """
  module, cpu, gpu = node_power_terms(frame)
  cpu_ok = np.isfinite(cpu)
  gpu_ok = np.isfinite(gpu)
  total = np.where(cpu_ok, cpu, 0.0) + np.where(gpu_ok, gpu, 0.0)
  use_sum = np.isnan(module) & (cpu_ok | gpu_ok)
  frame.set("node_power_est_w", np.where(use_sum, total, module))


def _clamp_gpu_link_rates(frame: SeriesFrame) -> None:
  """
  ``_clamp_summary_gpu_link_rates``: NaN-out wrap poison on ``nv_gpu_link_gbs``.

  Args:
    frame (SeriesFrame): Target frame.

  Returns:
    None

  Examples:
    >>> import numpy as np
    >>> f = SeriesFrame.from_base(np.array([0]), np.array([1]), ["h"])
    >>> f.set("nv_gpu_link_gbs", np.array([1e9]))
    >>> _clamp_gpu_link_rates(f)
    >>> f.columns["nv_gpu_link_gbs"].tolist()
    [nan]
  """
  col = frame.columns.get("nv_gpu_link_gbs")
  if col is None:
    return
  limit = _sp()._MAX_SANE_GPU_LINK_GBPS
  poison = (~np.isnan(col)) & (np.abs(col) > limit)
  if poison.any():
    frame.set("nv_gpu_link_gbs", np.where(poison, np.nan, col))


def _nanmax(col: np.ndarray) -> float | None:
  """
  ``Series.max()`` → None when every value is NaN.

  Args:
    col (np.ndarray): Column.

  Returns:
    float | None: Maximum.

  Examples:
    >>> import numpy as np
    >>> _nanmax(np.array([np.nan, 2.0])), _nanmax(np.array([np.nan]))
    (2.0, None)
  """
  fin = col[~np.isnan(col)]
  return float(fin.max()) if fin.size else None


def _nv_mem_used_y_top(frame: SeriesFrame) -> float | None:
  """
  ``_summary_nv_mem_used_y_range_end``.

  Args:
    frame (SeriesFrame): Summary frame.

  Returns:
    float | None: ``1.1 * max(used, total)`` or None.

  Examples:
    >>> import numpy as np
    >>> f = SeriesFrame.from_base(np.array([0]), np.array([1]), ["h"])
    >>> _nv_mem_used_y_top(f) is None
    True
  """
  if (
    "nv_mem_used_mb" not in frame.columns
    or "nv_mem_total_mb" not in frame.columns
  ):
    return None
  cands = [
    m
    for m in (
      _nanmax(frame.columns["nv_mem_used_mb"]),
      _nanmax(frame.columns["nv_mem_total_mb"]),
    )
    if m is not None
  ]
  return 1.1 * max(cands) if cands else None


def _nv_gpu_util_y_top(
  frame: SeriesFrame, gpu_count_by_host: dict[str, int]
) -> float | None:
  """
  Top of the per-host Summary GPU util plot: the largest host's GPU count
  x 100 (``ColumnarJobTable.gpu_count_by_host``, the per-host rule behind
  ``detail_gpu_count``), so no host's util sum is clipped.

  Args:
    frame (SeriesFrame): Summary frame.
    gpu_count_by_host (dict[str, int]): GPUs per host.

  Returns:
    float | None: Upper bound, or None without the util column or a
    positive count.

  Examples:
    >>> import numpy as np
    >>> f = SeriesFrame.from_base(np.array([0]), np.array([1]), ["h"])
    >>> f.set("nv_gpu_util", np.array([150.0]))
    >>> _nv_gpu_util_y_top(f, {"h": 2, "g": 4})
    400.0
  """
  if "nv_gpu_util" not in frame.columns:
    return None
  top = max(gpu_count_by_host.values(), default=0)
  return float(top) * 100.0 if top > 0 else None


def build_summary_series(jt: Any) -> SummarySeries:
  """
  Assemble the Summary frame and render list for one job.

  Args:
    jt (Any): ColumnarJobTable (``host_list``, ``schema``, aggregates).

  Returns:
    SummarySeries: Frame, render specs and the metric spec list.

  Raises:
    ValueError: ``MSG_NO_METRIC_DATA`` when the job has no ``(host, time)``
      base rows or no hosts.
    KeyError: A derived-frequency cleanup names an absent column
      (same failure as the pandas ``del df[...]``).

  Examples:
    >>> build_summary_series(jt)  # doctest: +SKIP
  """
  from hpcperfstats.analysis.metrics.lib.plot import MSG_NO_METRIC_DATA

  sp = _sp()
  ht = jt.get_host_time()
  host_list = list(getattr(jt, "host_list", []) or [])
  if ht.empty or not host_list:
    raise ValueError(MSG_NO_METRIC_DATA)
  frame = SeriesFrame.from_base(ht.host_id, ht.time_us, ht.hosts)
  schema = jt.schema if isinstance(getattr(jt, "schema", None), dict) else {}

  for typ, val, events, name, conv, _label in sp._SUMMARY_SINGLE_SPECS:
    if name == "nv_gpu_util":
      continue
    if not feasible(schema, typ, events):
      agg = AggTable.zero()
    elif name == "dcg_cpu_power_w":
      agg = dcgm_cpu_power_util_agg(jt, conv)
    else:
      agg = jt.get_aggregate(typ, val, list(events), conv)
    vals = (
      frame.join_values(agg) if not agg.empty else np.full(len(frame), np.nan)
    )
    if np.isnan(vals).any():
      keep_sparse = (
        name in sp._SUMMARY_ALLOW_PARTIAL_NULL and (~np.isnan(vals)).any()
      )
      if not keep_sparse:
        continue
    frame.set(name, vals)

  _merge_nvidia_gpu_util(frame, jt)
  _merge_mem_prefer_job(frame, jt)
  for fw in sp._SUMMARY_FIRST_WIN_SPECS:
    _merge_first_full_coverage(
      frame, jt, fw["name"], fw["val_col"], fw["tries"]
    )
  _merge_intel_imc_cas_mbw(frame, jt)
  _merge_amd_df_mbw(frame, jt)
  _merge_cha_counter_arc_sum(frame, jt)
  _merge_opa_fabric_if_no_ib(frame, jt)
  add_node_power_est_column(frame)
  _clamp_gpu_link_rates(frame)

  metrics = list(sp._summary_metric_specs())
  if "acycles" in frame.columns and "mcycles" in frame.columns:
    with np.errstate(divide="ignore", invalid="ignore"):
      frame.set(
        "freq",
        FREQ_GHZ_SCALE * frame.columns["acycles"] / frame.columns["mcycles"],
      )
    metrics.append(("freq", "arc", [], "freq", 1, "CPU freq [GHz]"))
    frame.drop("mcycles", "acycles", "instr")
  if "amd_acycles" in frame.columns and "amd_mcycles" in frame.columns:
    frame.drop("amd_mcycles", "amd_acycles", "amd_instr")

  render: list[tuple[str, str, float | None]] = []
  skip_lumped = any(
    n in frame.columns and frame.any_finite(n)
    for n in sp._SUMMARY_TENSOR_SPLIT_METRICS
  )
  gpu_counts = (
    jt.gpu_count_by_host(GPU_TYPE_PRECEDENCE)
    if "nv_gpu_util" in frame.columns
    else {}
  )
  for _typ, _val, _events, name, _conv, label in metrics:
    if name not in frame.columns:
      continue
    if name == "node_power_est_w" and not frame.any_finite(name):
      continue
    if name in sp._SUMMARY_SKIP_PLOT_METRICS:
      continue
    if name == "nv_tensor_active" and skip_lumped:
      continue
    if name == "freq":
      fmax = _nanmax(frame.columns[name])
      if fmax is None or fmax <= FREQ_PLOT_MIN_MAX:
        continue
    y_top = None
    if name == "nv_mem_used_mb":
      y_top = _nv_mem_used_y_top(frame)
    elif name == "nv_gpu_util":
      y_top = _nv_gpu_util_y_top(frame, gpu_counts)
    render.append((name, label, y_top))
  render.sort(key=lambda item: sp._summary_plot_order_key(item[0]))
  return SummarySeries(frame, render, metrics)


def hardware_error_series(
  jt: Any,
) -> list[tuple[str, str, np.ndarray, np.ndarray, np.ndarray]]:
  """
  ``_one_error_host_series`` for every Summary hardware-error counter.

  Args:
    jt (Any): ColumnarJobTable.

  Returns:
    list[tuple[str, str, np.ndarray, np.ndarray, np.ndarray]]: ``(event,
    label, host_id, time_us, rates)`` per counter with a non-zero rate.

  Examples:
    >>> hardware_error_series(jt)  # doctest: +SKIP
  """
  out = []
  for typ, event, label in _sp()._iter_hardware_error_event_specs():
    agg = agg_if_feasible(jt, typ, "arc", [event], 1.0)
    if agg.empty or not (~np.isnan(agg.sum_val)).any():
      continue
    if not np.nan_to_num(agg.sum_val, nan=0.0).any():
      continue
    out.append((event, label, agg.host_id, agg.time_us, agg.sum_val))
  return out

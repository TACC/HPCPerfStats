"""
Bokeh figures for the staff Power Usage and Efficiency of Computation page.

Pure builders: each takes the per-bucket row dicts that
``GET /api/power_efficiency/`` returns (``label`` plus the section's numeric
fields; None means no data) and returns a Bokeh model, or None when there is
nothing to draw. The site endpoint serializes the model with
``bokeh.embed.json_item``. Every linear axis uses plain-decimal ticks and
every hover reads a pre-formatted ``<name>_plain`` column, so no scientific
notation reaches the page.

Attributes:
  FIGURE_HEIGHT: Height of one figure in pixels (width stretches).
  ENERGY_EFFICIENCY_RATIO_SERIES: GFLOP per Wh lines on the efficiency axis,
    as ``(field, legend label)``.
  ENERGY_EFFICIENCY_PERCENT_SERIES: Percent lines on the use axis.
  CPU_MIX_SERIES: CPU instruction-rate series stacked in the CPU mix.
  GPU_MIX_SERIES: GPU pipe series stacked in the GPU mix (tensor splits
    stacked beside the unattributed tensor remainder, never on top of the
    lumped tensor value).
  MISSING_TEXT: Hover text for a missing value.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from bokeh.layouts import column
from bokeh.models import (
  FactorRange,
  HoverTool,
  Legend,
  LinearAxis,
  Range1d,
)
from bokeh.palettes import Category10_10
from bokeh.plotting import figure

from hpcperfstats.analysis.metrics.lib.bokeh_job_embed import figure_embed_kw
from hpcperfstats.analysis.metrics.lib.gen.utils import (
  plain_decimal_strings,
  set_linear_axes_plain_numeric,
)

FIGURE_HEIGHT = 340
MISSING_TEXT = "-"

ENERGY_EFFICIENCY_RATIO_SERIES: tuple[tuple[str, str], ...] = (
  ("cpu_gflop_per_wh", "CPU GFLOP/Wh"),
  ("gpu_gflop_per_wh", "GPU GFLOP/Wh (estimated)"),
  ("node_gflop_per_wh", "Node GFLOP/Wh (CPU + estimated GPU)"),
)
ENERGY_EFFICIENCY_PERCENT_SERIES: tuple[tuple[str, str], ...] = (
  ("cpu_allocation_use_pct", "CPU allocation use %"),
  ("gpu_util_pct", "GPU utilization % (per GPU)"),
)
CPU_MIX_SERIES: tuple[tuple[str, str], ...] = (
  ("cpu_fp64_instr", "FP64"),
  ("cpu_fp32_instr", "FP32"),
  ("cpu_fp16_instr", "FP16"),
  ("cpu_int8_ops", "INT8"),
  ("cpu_int16_ops", "INT16"),
)
GPU_MIX_SERIES: tuple[tuple[str, str], ...] = (
  ("gpu_fp64_active", "FP64 pipe"),
  ("gpu_fp32_active", "FP32 pipe"),
  ("gpu_fp16_active", "FP16 pipe"),
  ("gpu_tensor_hmma_active", "Tensor HMMA"),
  ("gpu_tensor_imma_active", "Tensor IMMA"),
  ("gpu_tensor_dmma_active", "Tensor DMMA"),
  ("gpu_tensor_unattributed_active", "Tensor (unattributed)"),
  ("gpu_integer_active", "Integer pipe"),
)


def _num(value: Any) -> float:
  """
  Coerce a row value to float, with NaN for missing or non-numeric values.

  Args:
    value (Any): Row value (number, None or anything else).

  Returns:
    float: The value, or NaN.

  Examples:
    >>> _num(None)
    nan
    >>> _num(2)
    2.0
  """
  try:
    out = float(value)
  except TypeError, ValueError:
    return math.nan
  return out if math.isfinite(out) else math.nan


def _plain(values: Sequence[float]) -> list[str]:
  """
  Hover strings for values: plain decimals, ``MISSING_TEXT`` for NaN.

  Args:
    values (Sequence[float]): Numeric values (NaN for missing).

  Returns:
    list[str]: One string per value.

  Examples:
    >>> _plain([1234.5, float("nan")])
    ['1,234.50', '-']
  """
  return [
    MISSING_TEXT if math.isnan(v) else s
    for v, s in zip(values, plain_decimal_strings(values), strict=True)
  ]


def _present(rows: Sequence[dict], field: str) -> bool:
  """
  True when at least one row has a finite value for ``field``.

  Args:
    rows (Sequence[dict]): Per-bucket rows.
    field (str): Row key.

  Returns:
    bool: Whether the series has any value.

  Examples:
    >>> _present([{"a": None}, {"a": 1}], "a")
    True
  """
  return any(not math.isnan(_num(r.get(field))) for r in rows)


def _top(values: Sequence[float], floor: float = 1.0) -> float:
  """
  Upper y bound: 10% headroom over the largest finite value, at least floor.

  Args:
    values (Sequence[float]): Values drawn on the axis.
    floor (float): Smallest bound returned (keeps an all-zero axis visible).

  Returns:
    float: Axis end.

  Examples:
    >>> _top([1.0, float("nan"), 10.0])
    11.0
    >>> _top([])
    1.0
  """
  finite = [v for v in values if not math.isnan(v)]
  return max(floor, max(finite, default=0.0) * 1.1)


def _labels(rows: Sequence[dict]) -> list[str]:
  """
  Bucket labels of the rows, in row order.

  Args:
    rows (Sequence[dict]): Per-bucket rows carrying ``label``.

  Returns:
    list[str]: Labels.

  Examples:
    >>> _labels([{"label": "2026-12-01"}])
    ['2026-12-01']
  """
  return [str(r.get("label") or "") for r in rows]


def _category_figure(
  labels: list[str], title: str, y_label: str, y_end: float
) -> Any:
  """
  A stretch-width figure with one category per bucket and y from 0.

  Args:
    labels (list[str]): Bucket labels (x factors).
    title (str): Figure title.
    y_label (str): Left axis label.
    y_end (float): Left axis end.

  Returns:
    Any: Bokeh ``figure``.

  Examples:
    >>> _category_figure(["a"], "T", "Y", 1.0).title.text
    'T'
  """
  fig = figure(
    **figure_embed_kw(
      FIGURE_HEIGHT,
      title=title,
      x_range=FactorRange(*labels),
      y_range=Range1d(0, y_end),
      y_axis_label=y_label,
      tools="pan,wheel_zoom,box_zoom,reset,save",
      toolbar_location="above",
    )
  )
  fig.xgrid.grid_line_color = None
  fig.min_border_left = 60
  fig.min_border_right = 60
  if len(labels) > 12:
    fig.xaxis.major_label_orientation = 0.9
  fig.add_layout(Legend(click_policy="hide"), "below")
  return fig


def _finish(fig: Any) -> Any:
  """
  Apply the plain-number tick policy to every linear axis and return fig.

  Args:
    fig (Any): Bokeh figure with all axes added.

  Returns:
    Any: The same figure.

  Examples:
    >>> _finish(_category_figure(["a"], "T", "Y", 1.0)).title.text
    'T'
  """
  set_linear_axes_plain_numeric(fig)
  return fig


def _hover(renderer: Any, name: str, field: str, units: str) -> HoverTool:
  """
  A hover tool for one renderer showing the bucket and the plain value.

  Args:
    renderer (Any): Glyph renderer.
    name (str): Series label.
    field (str): Source column whose ``<field>_plain`` text is shown.
    units (str): Units appended to the value.

  Returns:
    HoverTool: Tool bound to the renderer.

  Examples:
    >>> _hover(None, "Energy", "energy_kwh", "kWh").tooltips[1][0]
    'Energy'
  """
  return HoverTool(
    renderers=[renderer] if renderer is not None else "auto",
    tooltips=[("Bucket", "@label"), (name, f"@{{{field}_plain}} {units}")],
  )


def energy_efficiency_figure(rows: Sequence[dict]) -> Any | None:
  """
  Energy per bucket (bars) with efficiency lines on twin right axes.

  Bars are ``energy_kwh``. GFLOP per Wh lines (CPU, estimated GPU, node)
  share one right axis when any bucket has a value; CPU allocation use and
  per-GPU utilization share a 0-100 percent right axis. Series without
  values are left out.

  Args:
    rows (Sequence[dict]): ``energy_efficiency`` rows.

  Returns:
    Any | None: Bokeh figure, or None when there are no rows.

  Examples:
    >>> fig = energy_efficiency_figure(
    ...   [{"label": "2026-12-01", "energy_kwh": 5.0}]
    ... )
    >>> fig.title.text
    'Energy and efficiency'
    >>> energy_efficiency_figure([]) is None
    True
  """
  if not rows:
    return None
  labels = _labels(rows)
  energy = [_num(r.get("energy_kwh")) for r in rows]
  fig = _category_figure(
    labels, "Energy and efficiency", "Energy (kWh)", _top(energy)
  )
  data: dict[str, Any] = {
    "label": labels,
    "energy_kwh": energy,
    "energy_kwh_plain": _plain(energy),
  }
  for field, _name in (
    *ENERGY_EFFICIENCY_RATIO_SERIES,
    *ENERGY_EFFICIENCY_PERCENT_SERIES,
  ):
    values = [_num(r.get(field)) for r in rows]
    data[field] = values
    data[f"{field}_plain"] = _plain(values)
  bars = fig.vbar(
    x="label",
    top="energy_kwh",
    width=0.8,
    source=data,
    color=Category10_10[0],
    alpha=0.5,
    legend_label="Energy (kWh)",
  )
  fig.add_tools(_hover(bars, "Energy", "energy_kwh", "kWh"))
  color = 1
  ratio = [f for f in ENERGY_EFFICIENCY_RATIO_SERIES if _present(rows, f[0])]
  if ratio:
    end = _top([v for field, _n in ratio for v in data[field]])
    fig.extra_y_ranges["gflop_per_wh"] = Range1d(0, end)
    fig.add_layout(
      LinearAxis(y_range_name="gflop_per_wh", axis_label="GFLOP/Wh"),
      "right",
    )
  percent = [
    f for f in ENERGY_EFFICIENCY_PERCENT_SERIES if _present(rows, f[0])
  ]
  if percent:
    fig.extra_y_ranges["percent"] = Range1d(0, 100)
    fig.add_layout(
      LinearAxis(y_range_name="percent", axis_label="Use (%)"), "right"
    )
  for range_name, series, units in (
    ("gflop_per_wh", ratio, "GFLOP/Wh"),
    ("percent", percent, "%"),
  ):
    for field, name in series:
      line = fig.line(
        x="label",
        y=field,
        source=data,
        y_range_name=range_name,
        line_width=2,
        color=Category10_10[color % 10],
        legend_label=name,
      )
      fig.scatter(
        x="label",
        y=field,
        source=data,
        y_range_name=range_name,
        size=6,
        color=Category10_10[color % 10],
        legend_label=name,
      )
      fig.add_tools(_hover(line, name, field, units))
      color += 1
  return _finish(fig)


def machine_use_figure(rows: Sequence[dict]) -> Any | None:
  """
  Machine use per bucket (bars, percent) with distinct hosts on a right axis.

  Args:
    rows (Sequence[dict]): ``machine_use`` rows (``machine_use_pct``,
      ``distinct_hosts``).

  Returns:
    Any | None: Bokeh figure, or None when there are no rows.

  Examples:
    >>> fig = machine_use_figure(
    ...   [
    ...     {
    ...       "label": "2026-12-01",
    ...       "machine_use_pct": 50.0,
    ...       "distinct_hosts": 4,
    ...     }
    ...   ]
    ... )
    >>> fig.title.text
    'Machine use'
  """
  if not rows:
    return None
  labels = _labels(rows)
  use = [_num(r.get("machine_use_pct")) for r in rows]
  hosts = [_num(r.get("distinct_hosts")) for r in rows]
  data = {
    "label": labels,
    "machine_use_pct": use,
    "machine_use_pct_plain": _plain(use),
    "distinct_hosts": hosts,
    "distinct_hosts_plain": _plain(hosts),
  }
  fig = _category_figure(labels, "Machine use", "Allocated node-hours (%)", 100)
  bars = fig.vbar(
    x="label",
    top="machine_use_pct",
    width=0.8,
    source=data,
    color=Category10_10[2],
    alpha=0.6,
    legend_label="Machine use % (lower-bound capacity)",
  )
  fig.add_tools(_hover(bars, "Machine use", "machine_use_pct", "%"))
  fig.extra_y_ranges["hosts"] = Range1d(0, _top(hosts))
  fig.add_layout(
    LinearAxis(y_range_name="hosts", axis_label="Distinct hosts"), "right"
  )
  line = fig.line(
    x="label",
    y="distinct_hosts",
    source=data,
    y_range_name="hosts",
    line_width=2,
    color=Category10_10[3],
    legend_label="Distinct hosts",
  )
  fig.add_tools(_hover(line, "Distinct hosts", "distinct_hosts", ""))
  return _finish(fig)


def _gpu_mix_values(row: dict) -> dict[str, float]:
  """
  GPU pipe values of one row with the unattributed tensor remainder.

  The remainder is ``max(0, tensor - HMMA - IMMA - DMMA)`` when a split is
  positive, else the lumped tensor value, so the stack never counts tensor
  activity twice.

  Args:
    row (dict): ``precision`` row.

  Returns:
    dict[str, float]: Field to value (NaN for missing).

  Examples:
    >>> _gpu_mix_values(
    ...   {"gpu_tensor_active": 5.0, "gpu_tensor_hmma_active": 3.0}
    ... )["gpu_tensor_unattributed_active"]
    2.0
  """
  out = {field: _num(row.get(field)) for field, _n in GPU_MIX_SERIES}
  splits = [
    out[f]
    for f in (
      "gpu_tensor_hmma_active",
      "gpu_tensor_imma_active",
      "gpu_tensor_dmma_active",
    )
    if not math.isnan(out[f])
  ]
  tensor = _num(row.get("gpu_tensor_active"))
  if math.isnan(tensor):
    rest = math.nan
  elif any(v > 0 for v in splits):
    rest = max(0.0, tensor - sum(splits))
  else:
    rest = tensor
  out["gpu_tensor_unattributed_active"] = rest
  return out


def _mix_figure(
  labels: list[str],
  values: list[dict[str, float]],
  series: Sequence[tuple[str, str]],
  title: str,
  units: str,
) -> Any | None:
  """
  A 100% stacked bar of each series' share of the bucket's summed values.

  Args:
    labels (list[str]): Bucket labels.
    values (list[dict[str, float]]): Per-bucket field values.
    series (Sequence[tuple[str, str]]): ``(field, legend label)`` pairs.
    title (str): Figure title.
    units (str): Units of the raw values shown in the hover.

  Returns:
    Any | None: Figure, or None when no series has a value.

  Examples:
    >>> _mix_figure(["a"], [{"x": 1.0}], [("x", "X")], "T", "%").title.text
    'T'
    >>> _mix_figure(["a"], [{"x": float("nan")}], [("x", "X")], "T", "%")
  """
  present = [
    (f, n) for f, n in series if any(not math.isnan(v[f]) for v in values)
  ]
  if not present:
    return None
  data: dict[str, Any] = {"label": labels}
  for field, _name in present:
    raw = [v[field] for v in values]
    data[f"{field}_raw_plain"] = _plain(raw)
  for v in values:
    total = sum(v[f] for f, _n in present if not math.isnan(v[f]) and v[f] > 0)
    for field, _name in present:
      share = v[field] / total * 100.0 if total > 0 and v[field] > 0 else 0.0
      data.setdefault(field, []).append(share)
      data.setdefault(f"{field}_plain", []).append(
        plain_decimal_strings([share])[0]
      )
  fig = _category_figure(labels, title, "Share of activity (%)", 100)
  fields = [f for f, _n in present]
  renderers = fig.vbar_stack(
    fields,
    x="label",
    width=0.8,
    source=data,
    color=[Category10_10[i % 10] for i in range(len(fields))],
    legend_label=[n for _f, n in present],
  )
  for renderer, (field, name) in zip(renderers, present, strict=True):
    fig.add_tools(
      HoverTool(
        renderers=[renderer],
        tooltips=[
          ("Bucket", "@label"),
          (name, f"@{{{field}_plain}} % (@{{{field}_raw_plain}} {units})"),
        ],
      )
    )
  return _finish(fig)


def precision_mix_figure(rows: Sequence[dict]) -> Any | None:
  """
  CPU instruction mix and GPU pipe mix per bucket, as stacked share bars.

  One figure per side that has data (CPU first), in one column layout.

  Args:
    rows (Sequence[dict]): ``precision`` rows.

  Returns:
    Any | None: Bokeh column layout, or None when no series has a value.

  Examples:
    >>> lay = precision_mix_figure(
    ...   [{"label": "2026-12-01", "gpu_fp64_active": 2.0}]
    ... )
    >>> len(lay.children)
    1
  """
  if not rows:
    return None
  labels = _labels(rows)
  cpu = _mix_figure(
    labels,
    [{f: _num(r.get(f)) for f, _n in CPU_MIX_SERIES} for r in rows],
    CPU_MIX_SERIES,
    "CPU instruction mix (energy-weighted)",
    "Ginstr/s",
  )
  gpu = _mix_figure(
    labels,
    [_gpu_mix_values(r) for r in rows],
    GPU_MIX_SERIES,
    "GPU pipe mix (energy-weighted)",
    "%",
  )
  figures = [f for f in (cpu, gpu) if f is not None]
  if not figures:
    return None
  return column(*figures, sizing_mode="stretch_width")


def indicator_figure(
  labels: Sequence[str], flag_rows: Sequence[dict]
) -> Any | None:
  """
  Jobs per decoded GPU clock event reason per bucket, as stacked bars.

  Args:
    labels (Sequence[str]): Every bucket label, in order (x factors).
    flag_rows (Sequence[dict]): ``indicators`` ``flag_rows`` entries
      (``label``, ``flag_label``, ``jobs``).

  Returns:
    Any | None: Figure, or None when no bucket has a flagged job.

  Examples:
    >>> fig = indicator_figure(
    ...   ["2026-12-01"],
    ...   [{"label": "2026-12-01", "flag_label": "SW power cap", "jobs": 3}],
    ... )
    >>> fig.title.text
    'GPU clock event reasons (jobs)'
  """
  labels = list(labels)
  flags: list[str] = []
  for row in flag_rows:
    name = str(row.get("flag_label") or "")
    if name and name not in flags:
      flags.append(name)
  if not labels or not flags:
    return None
  index = {label: i for i, label in enumerate(labels)}
  keys = [f"flag_{i}" for i in range(len(flags))]
  data: dict[str, Any] = {"label": labels}
  for key in keys:
    data[key] = [0.0] * len(labels)
  for row in flag_rows:
    i = index.get(str(row.get("label") or ""))
    name = str(row.get("flag_label") or "")
    if i is None or name not in flags:
      continue
    jobs = _num(row.get("jobs"))
    if not math.isnan(jobs):
      data[keys[flags.index(name)]][i] += jobs
  totals = [sum(data[k][i] for k in keys) for i in range(len(labels))]
  for key in keys:
    data[f"{key}_plain"] = _plain(data[key])
  fig = _category_figure(
    labels, "GPU clock event reasons (jobs)", "Jobs", _top(totals)
  )
  renderers = fig.vbar_stack(
    keys,
    x="label",
    width=0.8,
    source=data,
    color=[Category10_10[i % 10] for i in range(len(keys))],
    legend_label=flags,
  )
  for renderer, key, name in zip(renderers, keys, flags, strict=True):
    fig.add_tools(_hover(renderer, name, key, "jobs"))
  return _finish(fig)

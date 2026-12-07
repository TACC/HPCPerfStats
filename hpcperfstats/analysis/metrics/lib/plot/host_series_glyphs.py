"""
Per-host line and scatter glyphs shared by the Summary and Type Detail plots.

All hosts of a figure go into one ``multi_line`` (one row per host, per-host
``line_color``) and one scatter colored by ``factor_cmap`` over host, so the
number of Bokeh models per figure does not grow with the host count.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from bokeh.models import ColumnDataSource, HoverTool
from bokeh.transform import factor_cmap

from hpcperfstats.analysis.metrics.lib.columnar.series_frame import SeriesFrame
from hpcperfstats.analysis.metrics.lib.gen.utils import (
  figure_minmax_indices,
  hover_plain_columns,
  timestamps_as_cluster_naive,
)
from hpcperfstats.analysis.metrics.lib.phase_profile import (
  phase as _profile_phase,
)
from hpcperfstats.analysis.metrics.lib.plot.hover_html import (
  hover_tooltip_html_host_time_value,
)


@dataclass(frozen=True, eq=False)
class HostAxis:
  """
  Column-independent inputs of :func:`add_host_lines_and_scatter` for one
  frame, built once and shared by every figure drawn from that frame.

  Attributes:
    frame: The frame these arrays were built from.
    times_local: Naive cluster-local time per row
      (``timestamps_as_cluster_naive``).
    names: Sorted distinct host names.
    codes: Index into ``names`` per row.
  """

  frame: SeriesFrame
  times_local: np.ndarray
  names: np.ndarray
  codes: np.ndarray

  @classmethod
  def of(cls, frame: SeriesFrame) -> HostAxis:
    """
    Build the axis of ``frame``.

    Args:
      frame (SeriesFrame): Series frame.

    Returns:
      HostAxis: Local times and host-name codes of the frame's rows.

    Examples:
      >>> HostAxis.of(
      ...   SeriesFrame.from_base(np.array([0]), np.array([0]), ["h"])
      ... ).names.tolist()
      ['h']
    """
    names, name_code = np.unique(
      np.asarray([str(h) for h in frame.hosts], dtype=object),
      return_inverse=True,
    )
    return cls(
      frame,
      timestamps_as_cluster_naive(frame.time_us),
      names,
      name_code[np.asarray(frame.host_id, dtype=np.int64)],
    )

  @classmethod
  def reuse(cls, axis: HostAxis | None, frame: SeriesFrame) -> HostAxis:
    """
    ``axis`` when it was built from ``frame`` itself, else a new axis.

    Args:
      axis (HostAxis | None): Axis kept by the caller.
      frame (SeriesFrame): Frame about to be drawn.

    Returns:
      HostAxis: An axis of ``frame``.

    Examples:
      >>> f = SeriesFrame.from_base(np.array([0]), np.array([0]), ["h"])
      >>> a = HostAxis.of(f)
      >>> HostAxis.reuse(a, f) is a
      True
    """
    return axis if axis is not None and axis.frame is frame else cls.of(frame)


def add_host_lines_and_scatter(
  plot: Any,
  frame: SeriesFrame,
  column: str,
  host_list: list[Any],
  host_colors: dict[Any, str],
  hover_label: str,
  axis: HostAxis | None = None,
) -> HostAxis:
  """
  Draw every host's series of ``column`` on ``plot`` with a data hover.

  Rows are grouped by host name once (one sort by host then time), and each
  host's series is min/max decimated under the figure point budget
  (``figure_minmax_indices``). Kept NaN samples stay in the line so
  ``multi_line`` breaks at gaps; the scatter shows the same kept rows without
  NaN, with plain-decimal hover columns (``hover_plain_columns``).

  Args:
    plot (Any): Bokeh figure to draw on.
    frame (SeriesFrame): Series frame holding ``column``.
    column (str): Value column name (also the scatter y field).
    host_list (list[Any]): Hosts in line order; a host without rows gets an
      empty line.
    host_colors (dict[Any, str]): Color per entry of ``host_list``.
    hover_label (str): Value label in the data hover tooltip.
    axis (HostAxis | None): Axis of ``frame`` from an earlier call on the
      same frame; built here when None or from another frame.

  Returns:
    HostAxis: The axis used, for the caller's next figure on ``frame``.

  Examples:
    >>> add_host_lines_and_scatter(
    ...   fig, frame, "cpu", ["h1"], {"h1": "#1f77b4"}, "CPU"
    ... )  # doctest: +SKIP
  """
  with _profile_phase("plot_series"):
    values = np.asarray(frame.columns[column], dtype=np.float64)
    axis = HostAxis.reuse(axis, frame)
    times_local, names, codes = axis.times_local, axis.names, axis.codes
    kept_by_host = {
      names[k]: kept
      for k, kept in enumerate(
        figure_minmax_indices(codes, frame.time_us, values)
      )
      if kept.size
    }

  xs_list = []
  ys_list = []
  for h in host_list:
    kept = kept_by_host.get(str(h))
    xs_list.append([] if kept is None else times_local[kept])
    ys_list.append([] if kept is None else values[kept])
  colors = [host_colors[h] for h in host_list]
  plot.multi_line(
    xs="xs",
    ys="ys",
    line_color="line_color",
    source=ColumnDataSource(
      data={"xs": xs_list, "ys": ys_list, "line_color": colors}
    ),
    line_width=1.5,
  )

  with _profile_phase("plot_series"):
    idx = np.concatenate([np.empty(0, dtype=np.int64), *kept_by_host.values()])
    idx = idx[~np.isnan(values[idx])]
    scatter_data: dict[str, Any] = {
      "host": names[codes[idx]],
      "time": times_local[idx],
      column: values[idx],
    }
    scatter_data.update(
      hover_plain_columns(times_local[idx], {column: values[idx]})
    )
  scatter = plot.scatter(
    x="time",
    y=column,
    source=ColumnDataSource(data=scatter_data),
    size=4,
    marker="circle",
    color=factor_cmap(
      "host", palette=colors, factors=[str(h) for h in host_list]
    ),
    alpha=0.9,
  )
  plot.add_tools(
    HoverTool(
      tooltips=hover_tooltip_html_host_time_value(hover_label, column),
      renderers=[scatter],
    )
  )
  return axis

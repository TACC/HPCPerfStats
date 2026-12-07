"""
Per-host line and scatter glyphs shared by the Summary and Type Detail plots.

All hosts of a figure go into one ``multi_line`` (one row per host, per-host
``line_color``) and one scatter colored by ``factor_cmap`` over host, so the
number of Bokeh models per figure does not grow with the host count.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from bokeh.models import ColumnDataSource, HoverTool
from bokeh.transform import factor_cmap

from hpcperfstats.analysis.metrics.lib.columnar.series_frame import SeriesFrame
from hpcperfstats.analysis.metrics.lib.gen.utils import (
  PLOT_MAX_POINTS_PER_HOST,
  decimate_minmax,
  hover_plain_columns,
  timestamps_as_cluster_naive,
)
from hpcperfstats.analysis.metrics.lib.phase_profile import (
  phase as _profile_phase,
)
from hpcperfstats.analysis.metrics.lib.plot.hover_html import (
  hover_tooltip_html_host_time_value,
)


def add_host_lines_and_scatter(
  plot: Any,
  frame: SeriesFrame,
  column: str,
  host_list: list[Any],
  host_colors: dict[Any, str],
  hover_label: str,
) -> None:
  """
  Draw every host's series of ``column`` on ``plot`` with a data hover.

  Rows are grouped by host name once (one sort by host then time), and each
  host's series is decimated with ``decimate_minmax`` to at most
  ``PLOT_MAX_POINTS_PER_HOST`` points. Kept NaN samples stay in the line so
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

  Returns:
    None

  Examples:
    >>> add_host_lines_and_scatter(
    ...   fig, frame, "cpu", ["h1"], {"h1": "#1f77b4"}, "CPU"
    ... )  # doctest: +SKIP
  """
  with _profile_phase("plot_series"):
    values = np.asarray(frame.columns[column], dtype=np.float64)
    times_local = timestamps_as_cluster_naive(frame.time_us)
    names, name_code = np.unique(
      np.asarray([str(h) for h in frame.hosts], dtype=object),
      return_inverse=True,
    )
    codes = name_code[np.asarray(frame.host_id, dtype=np.int64)]
    order = np.lexsort((frame.time_us, codes))
    bounds = np.concatenate(
      ([0], np.cumsum(np.bincount(codes, minlength=names.size)))
    )
    shown = np.zeros(values.size, dtype=bool)
    kept_by_host: dict[str, np.ndarray] = {}
    for k, name in enumerate(names):
      seg = order[bounds[k] : bounds[k + 1]]
      if seg.size == 0:
        continue
      kept = seg[
        decimate_minmax(
          frame.time_us[seg], values[seg], PLOT_MAX_POINTS_PER_HOST
        )
      ]
      kept_by_host[name] = kept
      shown[kept] = True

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
    idx = order[(shown & ~np.isnan(values))[order]]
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

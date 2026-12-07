"""Type Detail figures keep a fixed Bokeh model budget per figure.

``DevPlot.plot_metric`` draws every host with one ``multi_line`` and one
scatter (the Summary plot shape), so the renderer and data-source count of a
figure does not grow with the host count (256-512-host jobs exceeded the
prewarm worker limit when each host had its own source, line and scatter).
"""

from __future__ import annotations

import numpy as np
from bokeh.embed import json_item
from bokeh.models import GlyphRenderer, MultiLine, Scatter
from bokeh.palettes import d3

from hpcperfstats.analysis.metrics.lib.columnar.series_frame import (
  SeriesFrame,
)
from hpcperfstats.analysis.metrics.lib.columnar.type_detail_series import (
  TypeDetailSeries,
)
from hpcperfstats.analysis.metrics.lib.gen.utils import format_plain_decimal
from hpcperfstats.analysis.metrics.lib.plot.devplot import DevPlot

_EVENT = "rx_bytes"


def _devplot(n_hosts: int, n_samples: int = 12) -> DevPlot:
  hosts = [f"c{i:03d}" for i in range(n_hosts)]
  host_id = np.repeat(np.arange(n_hosts), n_samples)
  time_us = np.tile(
    1_700_000_000_000_000 + np.arange(n_samples, dtype=np.int64) * 60_000_000,
    n_hosts,
  )
  frame = SeriesFrame.from_base(host_id, time_us, hosts)
  rng = np.random.default_rng(7)
  frame.set(_EVENT, rng.random(frame.time_us.size) * 1.0e7)
  series = TypeDetailSeries("host_ib", frame, [(_EVENT, "MB/s")], "arc")
  dp = DevPlot(series, hosts)
  colors = d3["Category20"][20]
  dp.hc = {h: colors[i % 20] for i, h in enumerate(hosts)}
  return dp


def _glyph_renderers(fig) -> list[GlyphRenderer]:
  return [r for r in fig.renderers if isinstance(r, GlyphRenderer)]


def _json_source_count(fig) -> int:
  count = 0
  stack = [json_item(fig)["doc"]]
  while stack:
    node = stack.pop()
    if isinstance(node, dict):
      if node.get("name") == "ColumnDataSource":
        count += 1
      stack.extend(node.values())
    elif isinstance(node, list):
      stack.extend(node)
  return count


def _scatter(fig) -> GlyphRenderer:
  return next(r for r in _glyph_renderers(fig) if isinstance(r.glyph, Scatter))


def test_devplot_glyph_count_independent_of_host_count():
  budgets = []
  for n_hosts in (4, 64):
    dp = _devplot(n_hosts)
    fig = dp.plot_metric(_EVENT, "MB/s")
    renderers = _glyph_renderers(fig)
    budgets.append((len(renderers), _json_source_count(fig)))

    line = next(r for r in renderers if isinstance(r.glyph, MultiLine))
    assert len(line.data_source.data["xs"]) == n_hosts
    assert all(len(ys) == 12 for ys in line.data_source.data["ys"])
    expected_colors = [dp.hc[h] for h in dp.host_list]
    assert line.data_source.data["line_color"] == expected_colors
    scatter = _scatter(fig)
    assert set(scatter.data_source.data["host"]) == set(dp.host_list)
    mapper = scatter.glyph.fill_color.transform
    assert list(mapper.factors) == dp.host_list
    assert list(mapper.palette) == expected_colors

  assert budgets[0] == budgets[1]
  n_renderers, n_sources = budgets[0]
  assert n_renderers <= 4
  assert n_sources <= 4


def test_devplot_hover_columns_stay_plain_decimal():
  fig = _devplot(3).plot_metric(_EVENT, "MB/s")
  data = _scatter(fig).data_source.data
  plain = data[f"{_EVENT}_plain"]
  assert plain == [format_plain_decimal(v) for v in data[_EVENT]]
  assert all("e" not in s.lower() for s in plain)
  assert len(data["_hover_time"]) == len(data[_EVENT])

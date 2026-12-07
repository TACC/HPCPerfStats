"""
Per-figure plot point budget (``gen.utils.figure_minmax_indices``) on the
Summary, Type Detail and Roofline builders, and the hover string columns
(``hover_plain_columns``, Roofline ``_times_utc_text``) that format each
distinct value once with output identical to per-point formatting.
"""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pytest
from bokeh.models import ColumnDataSource

from hpcperfstats.analysis.metrics.lib.columnar.roofline_series import (
  RooflinePoints,
)
from hpcperfstats.analysis.metrics.lib.columnar.series_frame import SeriesFrame
from hpcperfstats.analysis.metrics.lib.gen import utils as u
from hpcperfstats.analysis.metrics.lib.gen.utils import (
  FIGURE_POINT_BUDGET,
  MIN_POINTS_PER_HOST,
  PLOT_MAX_POINTS_PER_HOST,
)
from hpcperfstats.analysis.metrics.lib.plot import roofline as roof

T0_US = 1_789_000_000_000_000


def _old_hover_plain_columns(times, numeric):
  """Per-point formatting as shipped before the distinct-value fast path."""
  out = {}
  if times is not None:
    out["_hover_time"] = [
      u.format_cluster_hover_datetime(t) for t in np.asarray(times).tolist()
    ]
  for name, values in numeric.items():
    out[f"{name}_plain"] = [
      u.format_plain_decimal(v)
      for v in np.asarray(values, dtype=np.float64).tolist()
    ]
  return out


def _old_times_utc_text(time_us):
  """Per-point UTC text as shipped before the distinct-value fast path."""
  out = []
  for t in np.asarray(time_us, dtype=np.int64).tolist():
    dt = datetime.fromtimestamp(t / 1_000_000.0, tz=UTC)
    text = dt.strftime("%Y-%m-%d %H:%M:%S")
    if dt.microsecond:
      text += f".{dt.microsecond:06d}"
    out.append(text + "+00:00")
  return out


def _value_cases(rng):
  mags = 10.0 ** rng.uniform(-12, 18, 4000)
  vals = mags * rng.choice([-1.0, 1.0], mags.size)
  vals[::7] = vals[3]
  specials = np.array(
    [0.0, -0.0, np.nan, -np.nan, np.inf, -np.inf, 0.005, -0.005, 0.015, 1e300]
  )
  return [
    np.concatenate((vals, specials)),
    np.array([], dtype=np.float64),
    [1, None, 2.5, -3],
    np.arange(50, dtype=np.int64),
    np.round(rng.random(5000) * 100.0, 1),
  ]


def _time_cases(rng):
  base = T0_US + np.sort(rng.integers(0, 40 * 3600 * 1_000_000, 3000))
  base[::5] = base[2]
  ms = (base // 1000).astype("datetime64[ms]")
  ms_nat = ms.copy()
  ms_nat[::11] = np.datetime64("NaT")
  return [
    u.timestamps_as_cluster_naive(base),
    ms_nat,
    base.astype("datetime64[us]"),
    (base // 1_000_000).astype("datetime64[s]"),
    base.astype("datetime64[us]").astype("datetime64[ns]"),
    (base // 60_000_000).astype("datetime64[m]"),
    (base // 86_400_000_000).astype("datetime64[D]"),
    np.array(["0001-01-01", "9999-12-31T23:59:59", "10000-01-01"], "M8[s]"),
    np.array(["NaT", "NaT"], dtype="datetime64[ms]"),
    np.array([], dtype="datetime64[ms]"),
    (base // 1000).astype(np.float64),
    [datetime(2026, 12, 7, 13, 5), None],
  ]


def _outcome(fn, *args):
  """Return value, or the exception type for inputs the formatter rejects."""
  try:
    return fn(*args)
  except Exception as exc:
    return type(exc)


@pytest.mark.parametrize("tz", ["America/Chicago", "UTC", "Asia/Kolkata"])
def test_hover_plain_columns_match_per_point_formatting(monkeypatch, tz):
  monkeypatch.setattr(u, "local_timezone", tz)
  rng = np.random.default_rng(11)
  for values in _value_cases(rng):
    assert u.hover_plain_columns(None, {"v": values}) == (
      _old_hover_plain_columns(None, {"v": values})
    )
  for times in _time_cases(rng):
    numeric = {"v": rng.random(len(times))}
    assert _outcome(u.hover_plain_columns, times, numeric) == (
      _outcome(_old_hover_plain_columns, times, numeric)
    )


def test_hover_plain_columns_format_each_distinct_minute_and_value_once(
  monkeypatch,
):
  calls = {"time": 0, "value": 0}
  fmt_time, fmt_value = u.format_cluster_hover_datetime, u.format_plain_decimal

  def count_time(value):
    calls["time"] += 1
    return fmt_time(value)

  def count_value(value, precision=2):
    calls["value"] += 1
    return fmt_value(value, precision)

  monkeypatch.setattr(u, "format_cluster_hover_datetime", count_time)
  monkeypatch.setattr(u, "format_plain_decimal", count_value)
  # 256 hosts x 200 samples, one sample a minute, hosts offset by 0-255 ms.
  time_us = (
    T0_US
    + np.arange(200, dtype=np.int64)[None, :] * 60_000_000
    + np.arange(256, dtype=np.int64)[:, None] * 1000
  ).reshape(-1)
  values = np.tile(np.arange(10, dtype=np.float64), time_us.size // 10)
  out = u.hover_plain_columns(
    u.timestamps_as_cluster_naive(time_us), {"v": values}
  )
  assert len(out["_hover_time"]) == len(out["v_plain"]) == time_us.size
  assert calls["time"] <= 201
  assert calls["value"] == 10


def test_roofline_times_utc_text_match_per_point_formatting():
  rng = np.random.default_rng(5)
  t = T0_US + rng.integers(0, 10**10, 2000)
  t[::3] = t[1]
  t[::17] = (t[::17] // 1_000_000) * 1_000_000
  for case in (t, np.array([0, 0, 1], dtype=np.int64), np.array([], np.int64)):
    assert roof._times_utc_text(case) == _old_times_utc_text(case)


def _host_frame(n_hosts: int, n_samples: int):
  hosts = [f"c{i:03d}" for i in range(n_hosts)]
  host_id = np.repeat(np.arange(n_hosts), n_samples)
  time_us = np.tile(
    T0_US + np.arange(n_samples, dtype=np.int64) * 60_000_000, n_hosts
  )
  frame = SeriesFrame.from_base(host_id, time_us, hosts)
  values = np.random.default_rng(3).random(frame.time_us.size) * 100.0
  values[5] = np.nan
  values[7] = 1000.0
  values[-3] = -50.0
  frame.set("cpu", values)
  return hosts, frame


def _glyph_sources(n_hosts: int, n_samples: int):
  from bokeh.plotting import figure

  from hpcperfstats.analysis.metrics.lib.plot.host_series_glyphs import (
    add_host_lines_and_scatter,
  )

  hosts, frame = _host_frame(n_hosts, n_samples)
  fig = figure(x_axis_type="datetime")
  add_host_lines_and_scatter(
    fig, frame, "cpu", hosts, dict.fromkeys(hosts, "#000000"), "CPU"
  )
  sources = [
    r.data_source
    for r in fig.renderers
    if isinstance(getattr(r, "data_source", None), ColumnDataSource)
  ]
  line = next(s for s in sources if "xs" in s.data)
  scatter = next(s for s in sources if "cpu" in s.data)
  return hosts, frame, line, scatter


def test_wide_figure_keeps_point_budget_and_per_host_floor():
  hosts, frame, line, scatter = _glyph_sources(256, 2000)
  per_host = [len(ys) for ys in line.data["ys"]]
  assert sum(per_host) <= FIGURE_POINT_BUDGET
  assert min(per_host) >= MIN_POINTS_PER_HOST
  assert len(scatter.data["cpu"]) <= FIGURE_POINT_BUDGET
  assert len(scatter.data["cpu_plain"]) == len(scatter.data["cpu"])
  values = frame.columns["cpu"]
  assert np.nanmax(scatter.data["cpu"]) == np.nanmax(values) == 1000.0
  assert np.nanmin(scatter.data["cpu"]) == np.nanmin(values) == -50.0
  assert np.isnan(line.data["ys"][0]).sum() == 1
  host_col = list(scatter.data["host"])
  for h in hosts:
    assert host_col.count(h) >= MIN_POINTS_PER_HOST - 1


def test_figure_floor_wins_over_budget_for_very_wide_jobs():
  """Above ``budget / floor`` hosts every host is decimated at the floor."""
  _hosts, _frame, line, _scatter = _glyph_sources(1000, 300)
  per_host = [len(ys) for ys in line.data["ys"]]
  # decimate_minmax keeps a min and a max per bucket of max_points // 3.
  assert min(per_host) >= 2 * (MIN_POINTS_PER_HOST // 3)
  assert max(per_host) <= MIN_POINTS_PER_HOST


def test_figure_at_budget_keeps_every_sample():
  n_hosts = FIGURE_POINT_BUDGET // PLOT_MAX_POINTS_PER_HOST
  _hosts, _frame, line, scatter = _glyph_sources(
    n_hosts, PLOT_MAX_POINTS_PER_HOST
  )
  assert [len(ys) for ys in line.data["ys"]] == (
    [PLOT_MAX_POINTS_PER_HOST] * n_hosts
  )
  assert len(scatter.data["cpu"]) == n_hosts * PLOT_MAX_POINTS_PER_HOST - 1


def test_uneven_figure_under_budget_keeps_per_host_cap():
  """Under the budget a long host still gets today's per-host cap."""
  counts = [10] * 39 + [3 * PLOT_MAX_POINTS_PER_HOST]
  host_id = np.repeat(np.arange(40), counts)
  time_us = np.concatenate(
    [T0_US + np.arange(c, dtype=np.int64) * 60_000_000 for c in counts]
  )
  values = np.random.default_rng(1).random(host_id.size)
  idx = u.figure_minmax_indices(host_id, time_us, values)
  assert [k.size for k in idx[:39]] == [10] * 39
  long_seg = np.flatnonzero(host_id == 39)
  expect = long_seg[
    u.decimate_minmax(
      time_us[long_seg], values[long_seg], PLOT_MAX_POINTS_PER_HOST
    )
  ]
  assert np.array_equal(idx[39], expect)


def _roofline_points(n_hosts: int, n_samples: int, dev_per_host: int = 0):
  rng = np.random.default_rng(0)
  n_dev = max(dev_per_host, 1)
  host_id = np.repeat(np.arange(n_hosts), n_samples * n_dev)
  dev = np.tile(np.repeat(np.arange(n_dev), n_samples), n_hosts)
  t = np.tile(
    T0_US + np.arange(n_samples, dtype=np.int64) * 60_000_000, n_hosts * n_dev
  )
  flops = rng.random(host_id.size) * 500 + 1
  flops[11] = 9000.0
  bw = rng.random(host_id.size) * 100 + 1
  return RooflinePoints(
    host_id,
    t,
    flops,
    bw,
    [f"c{i:03d}" for i in range(n_hosts)],
    dev if dev_per_host else None,
    [f"gpu{i}" for i in range(n_dev)] if dev_per_host else None,
  )


def _roofline_job_data(points):
  fig = roof._build_roofline_figure(
    points, peak_flops_gf=3000.0, peak_bw_gb=200.0, title="x"
  )
  return fig.renderers[1].data_source.data


def test_roofline_wide_job_keeps_point_budget_per_host_floor_and_peak():
  data = _roofline_job_data(_roofline_points(256, 2000))
  n = len(data["perf"])
  assert n <= FIGURE_POINT_BUDGET
  assert len(data["host"]) == len(data["time"]) == len(data["ai_plain"]) == n
  assert float(np.max(data["perf"])) == 9000.0
  counts = {h: data["host"].count(h) for h in set(data["host"])}
  assert len(counts) == 256
  assert min(counts.values()) >= MIN_POINTS_PER_HOST
  assert data["perf_plain"] == [u.format_plain_decimal(v) for v in data["perf"]]


def test_roofline_gpu_job_decimates_per_host_and_device():
  data = _roofline_job_data(_roofline_points(64, 2000, dev_per_host=4))
  assert len(data["perf"]) <= FIGURE_POINT_BUDGET
  pairs = list(zip(data["host"], data["dev"], strict=True))
  counts = {p: pairs.count(p) for p in set(pairs)}
  assert len(counts) == 256
  assert min(counts.values()) >= MIN_POINTS_PER_HOST


def test_roofline_job_under_budget_keeps_every_point():
  points = _roofline_points(1, 5 * PLOT_MAX_POINTS_PER_HOST)
  data = _roofline_job_data(points)
  assert len(data["perf"]) == len(points)
  assert data["time"] == _old_times_utc_text(points.time_us)
  assert data["host"] == points.host_names()

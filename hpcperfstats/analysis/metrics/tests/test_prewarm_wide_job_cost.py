"""
Wide-job prewarm cost: the base ``(host, time)`` rows are computed once per
job table (``FrameIndex.host_time_keys`` memo over
``segments.distinct_host_time_keys``), Type Detail reads each event straight
onto its base rows (``type_detail_series._base_event_reader``),
``SeriesFrame.join_values`` builds the base keys once, every figure on one
frame shares its host axis (``host_series_glyphs.HostAxis``), hover string
columns serialize in one step (``gen.utils.HoverStrings``) and the Type
Detail ``stats_data`` rows convert in one ``tolist`` call. Every
test pins identical output against the previous code path plus a call-count
or encode-count bound.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from bokeh.core.serialization import Serializer
from bokeh.embed import json_item
from bokeh.models import ColumnDataSource
from bokeh.plotting import figure

from hpcperfstats.analysis.metrics.lib.columnar import (
  kernels as kn,
  roofline_series as rs,
  segments as sg,
  series_frame as sfm,
  type_detail_series as tds,
)
from hpcperfstats.analysis.metrics.lib.columnar.kernels import AggTable
from hpcperfstats.analysis.metrics.lib.columnar.series_frame import SeriesFrame
from hpcperfstats.analysis.metrics.lib.gen import utils as u
from hpcperfstats.analysis.metrics.lib.plot import (
  devplot as dpm,
  host_series_glyphs as hsg,
)
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
)

_T0 = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)


def _rows(hosts, events, minutes, *, typ="host_cpu", devs=("-",), rng=None):
  """One sample per minute per host, event and device; offset hosts."""
  rng = rng or np.random.default_rng(0)
  out = []
  for k, h in enumerate(hosts):
    for ev in events:
      for dev in devs:
        for i in range(minutes):
          t = _T0 + timedelta(minutes=i, seconds=k)
          arc = float(rng.random() * 100.0)
          out.append((t, h, typ, ev, dev, arc * i, arc, None))
  return out


def _old_unique_keys(host_id, time_index, rows):
  return np.unique(sg.composite_key(host_id[rows], time_index[rows]))


@pytest.mark.parametrize("n_hosts,n_times,n_rows", [(3, 5, 40), (4, 1000, 9)])
def test_distinct_host_time_keys_matches_unique(n_hosts, n_times, n_rows):
  """Dense grid (first case) and sparse ``np.unique`` path (second case)."""
  rng = np.random.default_rng(n_rows)
  host = rng.integers(0, n_hosts, n_rows).astype(np.int32)
  tix = rng.integers(0, n_times, n_rows).astype(np.int32)
  mask = rng.random(n_rows) < 0.6
  every = np.ones(n_rows, dtype=bool)
  for rows in (None, mask, np.flatnonzero(mask), np.empty(0, np.int64)):
    got = sg.distinct_host_time_keys(host, tix, n_hosts, n_times, rows)
    want = _old_unique_keys(host, tix, every if rows is None else rows)
    assert got.dtype == np.int64
    assert got.tolist() == want.tolist()


def test_distinct_host_time_keys_chunks_bound_the_temporaries(monkeypatch):
  monkeypatch.setattr(sg, "DENSE_KEY_CHUNK_ROWS", 7)
  host = np.repeat(np.arange(5), 30).astype(np.int32)
  tix = np.tile(np.arange(30), 5).astype(np.int32)
  mask = (np.arange(150) % 4) != 0
  assert sg.distinct_host_time_keys(host, tix, 5, 30, mask).tolist() == (
    _old_unique_keys(host, tix, mask).tolist()
  )


def test_host_time_keys_computed_once_per_table(monkeypatch):
  """Summary, CPU and GPU Roofline and node power share one base."""
  jt = table_from_records(_rows(["a", "b", "c"], ["user", "system"], 30))
  idx = jt.index
  rows = np.flatnonzero(idx.owned)
  want = _old_unique_keys(jt.frame.host_id, idx._time_index, rows)
  calls = []
  real = sg.distinct_host_time_keys
  monkeypatch.setattr(
    sg,
    "distinct_host_time_keys",
    lambda *a, **k: calls.append(1) or real(*a, **k),
  )
  first = jt.get_host_time()
  rs.cpu_roofline_points(jt)
  rs.gpu_roofline_points(jt)
  second = jt.get_host_time()
  assert len(calls) == 1
  assert second.host_id is first.host_id
  assert not first.host_id.flags.writeable
  assert first.host_id.tolist() == (want >> sg.TIME_BITS).tolist()
  assert first.time_us.tolist() == (
    idx._time_axis[want & ((1 << sg.TIME_BITS) - 1)].tolist()
  )


def test_type_host_time_matches_searchsorted_unique():
  jt = table_from_records(
    _rows(["a", "b"], ["user"], 20) + _rows(["b"], ["used"], 15, typ="host_mem")
  )
  f = jt.frame
  idx = jt.index
  rows = idx.scoped_rows(
    "host_mem", idx.rows_for_series(idx.series_ids("host_mem", None))
  )
  tix = np.searchsorted(f.time_axis(), f.time_us[rows]).astype(np.int64)
  key = np.unique(sg.composite_key(f.host_id[rows].astype(np.int64), tix))
  hosts, times = tds.type_host_time(jt, "host_mem")
  assert hosts.tolist() == (key >> sg.TIME_BITS).tolist()
  assert times.tolist() == (
    f.time_axis()[key & ((1 << sg.TIME_BITS) - 1)].tolist()
  )


def _old_join_values(frame, agg):
  """``SeriesFrame.join_values`` before the base-key memo."""
  if agg.empty:
    return np.full(len(frame), np.nan, dtype=np.float64)
  extra = np.setdiff1d(agg.time_us, frame.time_axis)
  axis = (
    frame.time_axis if extra.size == 0 else np.union1d(frame.time_axis, extra)
  )
  base_keys = sfm._key_of(frame.host_id, frame.time_us, axis)
  agg_keys = sfm._key_of(agg.host_id, agg.time_us, axis)
  order = np.argsort(agg_keys, kind="stable")
  return sg.lookup_keys(base_keys, agg_keys[order], agg.sum_val[order])


def test_join_values_matches_previous_join_and_builds_base_keys_once(
  monkeypatch,
):
  frame = SeriesFrame.from_base(
    np.array([1, 0, 1, 0]), np.array([10, 10, 20, 30]), ["b", "a"]
  )
  cases = [
    AggTable(
      np.array([0, 1, 1]), np.array([10, 10, 20]), np.array([1.0, 2, 3])
    ),
    AggTable(np.array([1, 0]), np.array([20, 30]), np.array([5.0, -0.0])),
    AggTable(np.array([0, 1]), np.array([15, 20]), np.array([7.0, 8.0])),
    AggTable(np.array([0]), np.array([99]), np.array([1.0])),
  ]
  for agg in cases:
    got = frame.join_values(agg)
    want = _old_join_values(frame, agg)
    assert got.view(np.int64).tolist() == want.view(np.int64).tolist()
  calls = []
  real = sfm._key_of
  monkeypatch.setattr(sfm, "_key_of", lambda *a: calls.append(1) or real(*a))
  fresh = SeriesFrame.from_base(frame.host_id, frame.time_us, frame.hosts)
  for _ in range(5):
    fresh.join_values(cases[0])
  assert len(calls) == 1


def _td_rows(hosts):
  rng = np.random.default_rng(7)
  rows = _rows(hosts, ["rd", "wr"], 25, typ="lustre_llite", devs=("fs1", "fs2"))
  # Both devices of c1 "wr" read NULL at minute 5 (a 0 sample, Coalesce);
  # "rd" of c2 reads NULL on one device at minute 7 (the other one sums).
  rows = [
    (t, h, typ, ev, dev, v, a, d)
    if not (
      (ev == "wr" and h == "c1" and t.minute == 5)
      or (ev == "rd" and h == "c2" and dev == "fs1" and t.minute == 7)
    )
    else (t, h, typ, ev, dev, v, None, d)
    for t, h, typ, ev, dev, v, a, d in rows
  ]
  # "part" misses the last host, so Type Detail drops it.
  rows += _rows(hosts[:-1], ["part"], 25, typ="lustre_llite", rng=rng)
  # "sent" carries a monitor value sentinel (-5) at one interior sample.
  sent = _rows(hosts, ["sent"], 25, typ="lustre_llite", rng=rng)
  sent[10] = (*sent[10][:5], -5.0, None, None)
  return rows + sent


def _build(jt, typ, events, *, fast):
  if fast:
    return tds.build_type_detail_series(jt, typ, events)
  real = tds._base_event_reader
  tds._base_event_reader = lambda *a, **k: None
  try:
    return tds.build_type_detail_series(jt, typ, events)
  finally:
    tds._base_event_reader = real


def _bits(series):
  return {k: v.view(np.int64).tolist() for k, v in series.frame.columns.items()}


@pytest.mark.parametrize(
  "hosts,dense",
  [(["c2", "c1", "c3"], True), ([f"c{i}" for i in range(6, 0, -1)], False)],
)
def test_type_detail_reader_matches_sum_per_sample_and_skips_it(
  monkeypatch, hosts, dense
):
  """Hosts sample at offset seconds: 3 hosts fit the dense grid, 6 do not."""
  jt = table_from_records(_td_rows(hosts))
  base = len(tds.type_host_time(jt, "lustre_llite")[0])
  cells = len(jt.frame.hosts) * jt.frame.time_axis().shape[0]
  assert (cells <= 4 * base) is dense
  events = [(e, "B/s") for e in ("part", "rd", "sent", "wr")]
  slow = _build(jt, "lustre_llite", events, fast=False)
  calls = []
  real = kn.FrameIndex.sum_per_sample
  monkeypatch.setattr(
    kn.FrameIndex,
    "sum_per_sample",
    lambda self, typ, evs, *a, **k: (
      calls.append(tuple(evs)) or real(self, typ, evs, *a, **k)
    ),
  )
  fast = _build(jt, "lustre_llite", events, fast=True)
  assert _bits(fast) == _bits(slow)
  assert list(fast.frame.columns) == ["rd", "sent", "wr"]
  assert 0.0 in fast.frame.columns["wr"].tolist()
  # Only the event with sentinel rows still goes through sum_per_sample.
  assert calls == [("sent",)]


def test_type_detail_host_wide_type_keeps_sum_per_sample():
  rows = [
    (t, h, "host_mem", ev, "j:9" if i % 2 else "0", 0, v, a, d)
    for i, (t, h, _typ, ev, _dev, v, a, d) in enumerate(
      _rows(["a", "b"], ["used"], 12)
    )
  ]
  jt = table_from_records(rows, shared=True)
  assert jt.index.host_wide("host_mem")
  frame = SeriesFrame.from_base(
    *tds.type_host_time(jt, "host_mem"), jt.frame.hosts
  )
  assert tds._base_event_reader(jt, "host_mem", "value", frame) is None
  slow = _build(jt, "host_mem", [("used", "B")], fast=False)
  fast = _build(jt, "host_mem", [("used", "B")], fast=True)
  assert _bits(fast) == _bits(slow)


def _normalized(item):
  """``json.dumps`` of a ``json_item`` with model ids renumbered in order."""
  text = json.dumps(item, sort_keys=True)
  ids = {}
  return re.sub(
    r'"p\d+"', lambda m: ids.setdefault(m[0], f'"m{len(ids)}"'), text
  )


def _scatter_item(column):
  fig = figure()
  n = len(column)
  src = ColumnDataSource(
    data={"x": np.arange(n, dtype=float), "y": np.ones(n), "s": column}
  )
  fig.scatter("x", "y", source=src)
  return json_item(fig)


def test_hover_strings_serialize_like_a_list_without_per_item_encode(
  monkeypatch,
):
  strings = [f"{0.37 * i:.2f}" for i in range(2000)]
  want = _normalized(_scatter_item(list(strings)))
  encoded = []
  real = Serializer._encode_str
  monkeypatch.setattr(
    Serializer,
    "_encode_str",
    lambda self, s: encoded.append(1) or real(self, s),
  )
  got = _normalized(_scatter_item(u.HoverStrings(strings)))
  assert got == want
  assert len(encoded) < 100
  cols = u.hover_plain_columns(
    np.array(["2026-12-07T13:05"], dtype="datetime64[ms]"), {"v": [1.5]}
  )
  assert all(type(v) is u.HoverStrings for v in cols.values())


def test_hover_strings_encoder_falls_back_per_item():
  assert u._encode_hover_strings(u.HoverStrings(["a", 1.5]), Serializer()) == (
    ["a", 1.5]
  )


def _devplot_series(events):
  rows = _rows(["c2", "c1"], [e for e, _u in events], 40, typ="lustre_llite")
  jt = table_from_records(rows)
  return jt, tds.build_type_detail_series(jt, "lustre_llite", events)


def test_devplot_builds_the_host_axis_once_with_identical_output(monkeypatch):
  events = [("rd", "B/s"), ("wr", "B/s"), ("op", "1/s")]
  jt, series = _devplot_series(events)
  calls = []
  real = hsg.timestamps_as_cluster_naive
  monkeypatch.setattr(
    hsg,
    "timestamps_as_cluster_naive",
    lambda t: calls.append(1) or real(t),
  )
  _s, shared = dpm.DevPlot(series, jt.acct_host_list).plot()
  assert len(calls) == 1
  monkeypatch.setattr(
    hsg.HostAxis, "reuse", classmethod(lambda cls, axis, frame: cls.of(frame))
  )
  _s, rebuilt = dpm.DevPlot(series, jt.acct_host_list).plot()
  assert len(calls) == 1 + len(events)
  assert _normalized(json_item(shared)) == _normalized(json_item(rebuilt))


def test_host_axis_is_rebuilt_for_another_frame():
  f1 = SeriesFrame.from_base(np.array([0]), np.array([0]), ["h"])
  f2 = SeriesFrame.from_base(np.array([0]), np.array([0]), ["h"])
  axis = hsg.HostAxis.of(f1)
  assert hsg.HostAxis.reuse(axis, f1) is axis
  assert hsg.HostAxis.reuse(axis, f2).frame is f2
  assert hsg.HostAxis.reuse(None, f2).frame is f2


def _old_stats_data_rows(series):
  """``stats_data_rows`` before the one-call ``tolist`` (one float per cell)."""
  frame = series.frame
  cols = list(frame.columns)
  t0 = int(frame.time_us[0])
  dt_s = (frame.time_us.astype(np.int64) - t0) // 1_000_000
  uniq, inverse = np.unique(dt_s, return_inverse=True)
  means = []
  for name in cols:
    vals = frame.columns[name]
    fin = ~np.isnan(vals)
    sums = np.bincount(inverse[fin], weights=vals[fin], minlength=uniq.size)
    cnt = np.bincount(inverse[fin], minlength=uniq.size)
    with np.errstate(invalid="ignore", divide="ignore"):
      means.append(np.where(cnt > 0, sums / np.maximum(cnt, 1), np.nan))
  rows = [
    [tds._timedelta_str(d), [float(m[k]) for m in means]]
    for k, d in enumerate(uniq.tolist())
  ]
  return rows, cols


def test_stats_data_rows_match_per_cell_floats_and_are_not_slower():
  """Offset hosts give one stats row per distinct offset (64 x 2000 here)."""
  import time

  n_hosts, n_samples = 64, 2000
  offsets = (np.arange(n_hosts) * 7) % 60
  frame = SeriesFrame.from_base(
    np.repeat(np.arange(n_hosts), n_samples),
    (np.tile(np.arange(n_samples) * 60, n_hosts) + offsets.repeat(n_samples))
    * 1_000_000,
    [f"c{i}" for i in range(n_hosts)],
  )
  rng = np.random.default_rng(0)
  for k in range(12):
    vals = rng.random(len(frame))
    vals[rng.random(len(frame)) < 0.01] = np.nan
    vals[k] = -0.0
    frame.set(f"e{k}", vals)
  frame.set("empty", np.full(len(frame), np.nan))
  series = tds.TypeDetailSeries("x", frame)
  want = _old_stats_data_rows(series)
  got = tds.stats_data_rows(series)
  assert json.dumps(got) == json.dumps(want)
  assert all(type(v) is float for v in got[0][0][1])
  # Interleaved best-of-3 keeps a loaded runner from timing one side alone.
  old_s = new_s = float("inf")
  for _ in range(3):
    start = time.perf_counter()
    _old_stats_data_rows(series)
    old_s = min(old_s, time.perf_counter() - start)
    start = time.perf_counter()
    tds.stats_data_rows(series)
    new_s = min(new_s, time.perf_counter() - start)
  assert new_s <= old_s

"""Job-window arithmetic in real time across DST changes.

``jid_table`` hands the job window on in the site ``ZoneInfo``; on two
datetimes of one ZoneInfo ``end - start``, ``+ timedelta`` and ``<`` are
wall-clock operations. Across the 2026-11-01 fall-back and the 2026-03-08
spring-forward that gave large-job slots an hour off, uneven (or, inside
the repeated hour, missing) host x time chunks, a wrong slot delta scale
and a COPY outer window that cut off the last slots. Every site now works
on the real instants and keeps its results in the window's zone, so
windows that cross no transition give the same values as before.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from hpcperfstats.analysis.metrics.lib.columnar.copy_fetch import (
  _time_clause,
)
from hpcperfstats.analysis.metrics.lib.columnar.job_table import (
  _slot_delta_scale,
)
from hpcperfstats.analysis.metrics.lib.gen import jid_table as jt_mod

CHI = ZoneInfo("America/Chicago")
HOUR = timedelta(hours=1)
# (start, end, real hours): the first two cross one transition each.
FALL_BACK = (
  datetime(2026, 10, 31, 12, tzinfo=CHI),
  datetime(2026, 11, 2, 12, tzinfo=CHI),
  49,
)
SPRING_FORWARD = (
  datetime(2026, 3, 7, 12, tzinfo=CHI),
  datetime(2026, 3, 9, 12, tzinfo=CHI),
  47,
)
SUMMER = (
  datetime(2026, 7, 1, 12, tzinfo=CHI),
  datetime(2026, 7, 3, 12, tzinfo=CHI),
  48,
)


def _utc(dt):
  return dt.astimezone(UTC)


def _sampled(monkeypatch, start, end, n_buckets):
  """Run large-job sampling on a 10-host window with ``n_buckets`` slots."""
  inst = jt_mod.jid_table.__new__(jt_mod.jid_table)
  inst.jid = "dst"
  inst.acct_host_list = [f"n{i}" for i in range(10)]
  inst.start_time, inst.end_time = start, end
  inst._base_filter = {"time__gte": start, "time__lte": end}
  monkeypatch.setattr(
    jt_mod.cfg, "get_plot_aggregate_max_host_time_points", lambda: 1000
  )
  monkeypatch.setattr(
    jt_mod.cfg, "get_large_job_time_buckets", lambda: n_buckets
  )
  monkeypatch.setattr(
    jt_mod.cfg, "get_large_job_host_data_row_threshold", lambda: 10**12
  )
  monkeypatch.setattr(
    jt_mod, "_count_host_data_rows_for_window_cached", lambda *_a: 0
  )
  jt_mod.jid_table._apply_large_job_time_sampling_if_needed(inst)
  return inst._base_filter["time__slots"]


@pytest.mark.parametrize("window", [FALL_BACK, SPRING_FORWARD])
def test_large_job_slots_are_real_time_even_across_dst(monkeypatch, window):
  start, end, hours = window
  slots = _sampled(monkeypatch, start, end, hours)
  assert len(slots) == hours
  assert slots[0] == start
  gaps = {_utc(b) - _utc(a) for a, b in itertools.pairwise(slots)}
  assert gaps == {HOUR}
  assert _utc(slots[-1]) + HOUR == _utc(end)
  assert {s.tzinfo for s in slots} == {CHI}


def test_large_job_slots_unchanged_outside_dst(monkeypatch):
  start, end, hours = SUMMER
  slots = _sampled(monkeypatch, start, end, hours)
  assert [repr(s) for s in slots] == [
    repr(start + HOUR * i) for i in range(hours)
  ]


@pytest.mark.parametrize(
  ("start", "end", "slice_s", "n"),
  [
    (
      datetime(2026, 11, 1, 0, tzinfo=CHI),
      datetime(2026, 11, 1, 4, tzinfo=CHI),
      3600,
      5,
    ),
    (
      datetime(2026, 3, 8, 0, tzinfo=CHI),
      datetime(2026, 3, 8, 4, tzinfo=CHI),
      3600,
      3,
    ),
    # Inside the repeated hour wall time runs backwards (old code: none).
    (
      datetime(2026, 11, 1, 1, 30, tzinfo=CHI),
      datetime(2026, 11, 1, 1, 10, fold=1, tzinfo=CHI),
      600,
      4,
    ),
  ],
)
def test_time_chunks_equal_contiguous_and_cover_window(start, end, slice_s, n):
  chunks = list(
    jt_mod._iter_aggregate_time_filter_chunks(
      {"time__gte": start, "time__lte": end}, slice_s
    )
  )
  assert len(chunks) == n
  assert repr(chunks[0]["time__gte"]) == repr(start)
  assert chunks[-1]["time__lte"] is end
  for left, right in itertools.pairwise(chunks):
    assert _utc(left["time__lt"]) == _utc(right["time__gte"])
    assert _utc(left["time__lt"]) - _utc(left["time__gte"]) == timedelta(
      seconds=slice_s
    )


def test_time_chunks_unchanged_outside_dst():
  start, end = SUMMER[0], SUMMER[0] + timedelta(hours=2, minutes=30)
  chunks = list(
    jt_mod._iter_aggregate_time_filter_chunks(
      {"time__gte": start, "time__lte": end}, 3600
    )
  )
  assert repr(chunks) == repr(
    [
      {"time__gte": start, "time__lt": start + HOUR},
      {"time__gte": start + HOUR, "time__lt": start + 2 * HOUR},
      {"time__gte": start + 2 * HOUR, "time__lte": end},
    ]
  )


@pytest.mark.parametrize(
  ("gte", "lte"),
  [
    (
      datetime(2026, 11, 1, 0, 30, tzinfo=CHI),
      datetime(2026, 11, 1, 2, 30, tzinfo=CHI),
    ),
    (
      datetime(2026, 3, 8, 1, tzinfo=CHI),
      datetime(2026, 3, 8, 4, tzinfo=CHI),
    ),
  ],
)
def test_timeout_split_halves_real_time_across_dst(gte, lte):
  left, right = jt_mod._split_time_filter_for_timeout(
    {"time__gte": gte, "time__lte": lte}
  )
  assert left["time__gte"] is gte and right["time__lte"] is lte
  mid = left["time__lte"]
  assert right["time__gt"] is mid
  assert _utc(mid) - _utc(gte) == _utc(lte) - _utc(mid)
  assert mid.tzinfo is CHI


def test_timeout_split_unchanged_outside_dst():
  gte, lte = SUMMER[0], SUMMER[0] + timedelta(hours=3, microseconds=3)
  left, _right = jt_mod._split_time_filter_for_timeout(
    {"time__gte": gte, "time__lte": lte}
  )
  old_mid = gte + timedelta(seconds=(lte - gte).total_seconds() / 2.0)
  assert repr(left["time__lte"]) == repr(old_mid)


def test_one_min_sample_estimate_counts_real_minutes():
  start = datetime(2026, 11, 1, 0, 30, tzinfo=CHI)
  end = datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=CHI)
  assert jt_mod._estimate_one_min_samples_for_window(start, end) == 120
  assert jt_mod._estimate_one_min_samples_for_window(*SUMMER[:2]) == 48 * 60


def test_slot_delta_scale_uses_real_spacing_across_fall_back():
  slots = [
    datetime(2026, 11, 1, 1, 50, tzinfo=CHI),
    datetime(2026, 11, 1, 1, 20, fold=1, tzinfo=CHI),
  ]
  assert _slot_delta_scale({"time__slots": slots, "time__slot_s": 60}) == 30.0


def test_copy_outer_window_spans_first_to_last_slot_across_fall_back():
  slots = [
    datetime(2026, 11, 1, 1, 50, tzinfo=CHI),
    datetime(2026, 11, 1, 1, 5, fold=1, tzinfo=CHI),
    datetime(2026, 11, 1, 1, 35, fold=1, tzinfo=CHI),
  ]
  _sql, params = _time_clause({"time__slots": slots, "time__slot_s": 60})
  assert _utc(params[0]) == _utc(slots[0])
  assert _utc(params[1]) == _utc(slots[-1]) + timedelta(seconds=60)

"""Staff ``GET /api/power_efficiency/``: buckets, proration, weights, auth.

Pure bucket tests run on the host (``machine_unit_mock``); the aggregate
tests need PostgreSQL (``tests/run_db_pytest_workflow.sh``).
"""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext

from hpcperfstats.site.lib.machine import api_power_efficiency as pe
from hpcperfstats.site.lib.machine.models import (
  host_sentinel_summary,
  job_data,
  metrics_data,
)

NOW = datetime(2026, 12, 8, 12, tzinfo=UTC)
CHICAGO = ZoneInfo("America/Chicago")


def _at(day: int, hour: int = 0) -> datetime:
  return datetime(2026, 12, day, hour, tzinfo=UTC)


def _job(jid, start, end, hosts, metrics=None, ncores=64, **extra):
  runtime = (end - start).total_seconds()
  job = job_data.objects.create(
    jid=jid,
    submit_time=start,
    start_time=start,
    end_time=end,
    runtime=runtime,
    node_hrs=runtime / 3600.0 * len(hosts),
    nhosts=len(hosts),
    ncores=ncores,
    username="alice",
    host_list=hosts,
    **extra,
  )
  for metric, value in (metrics or {}).items():
    typ = "job"
    if isinstance(value, tuple):
      typ, value = value
    metrics_data.objects.create(
      jid=job, type=typ, metric=metric, units="", value=value
    )
  return job


def _section(name, days=3, bucket="day"):
  with override_settings(TIME_ZONE="UTC"):
    return pe.compute_power_efficiency_section(name, bucket, days, NOW)


def _by_label(body):
  return {row["label"]: row for row in body["rows"]}


# Bucketing (host)


@pytest.mark.machine_unit_mock
def test_power_efficiency_bucket_auto_rule():
  assert pe.resolve_bucket("auto", 60) == "day"
  assert pe.resolve_bucket("auto", 61) == "week"
  assert pe.resolve_bucket("auto", 365) == "week"
  assert pe.resolve_bucket("month", 7) == "month"
  assert pe.resolve_bucket("day", 365) == "day"


@pytest.mark.machine_unit_mock
def test_power_efficiency_iso_weeks_start_monday_in_site_tz():
  # 2026-12-08 12:00 UTC is 06:00 Tuesday in Chicago.
  buckets = pe.build_buckets(NOW - timedelta(days=14), NOW, "week", CHICAGO)
  assert [b.label for b in buckets] == ["2026-W48", "2026-W49", "2026-W50"]
  for b in buckets:
    assert b.nominal_start.weekday() == 0
    assert (b.nominal_start.hour, b.nominal_start.minute) == (0, 0)
  assert buckets[0].partial and buckets[-1].partial
  assert not buckets[1].partial
  assert buckets[-1].end == NOW


@pytest.mark.machine_unit_mock
def test_power_efficiency_months_and_dst_days():
  months = pe.build_buckets(NOW - timedelta(days=60), NOW, "month", CHICAGO)
  assert [b.label for b in months] == ["2026-10", "2026-11", "2026-12"]
  assert months[1].nominal_start == datetime(2026, 11, 1, tzinfo=CHICAGO)
  days = pe.build_buckets(
    datetime(2026, 11, 1, 5, tzinfo=UTC),
    datetime(2026, 11, 3, 6, tzinfo=UTC),
    "day",
    CHICAGO,
  )
  # DST ended 2026-11-01 in Chicago: that local day is 25 hours long.
  assert [b.label for b in days] == ["2026-11-01", "2026-11-02"]
  assert days[0].hours == 25.0
  assert not days[0].partial


@pytest.mark.machine_unit_mock
def test_power_efficiency_day_buckets_when_dst_skips_midnight():
  """Santiago springs forward at local midnight (2026-09-06 00:00 does not
  exist): that day starts at 01:00 local, one hour after the previous
  day's end, with no gap or overlap and a 23-hour day."""
  santiago = ZoneInfo("America/Santiago")
  days = pe.build_buckets(
    datetime(2026, 9, 5, 12, tzinfo=UTC),
    datetime(2026, 9, 8, 12, tzinfo=UTC),
    "day",
    santiago,
  )
  by_label = {b.label: b for b in days}
  skipped = by_label["2026-09-06"]
  assert skipped.nominal_start.astimezone(UTC) == datetime(
    2026, 9, 6, 4, tzinfo=UTC
  )
  # The bound is a real local time: 01:00-03:00, never 00:00-04:00.
  assert skipped.nominal_start.isoformat() == "2026-09-06T01:00:00-03:00"
  assert by_label["2026-09-05"].end.isoformat() == ("2026-09-06T01:00:00-03:00")
  assert skipped.hours == 23.0
  for prev, nxt in pairwise(days):
    assert prev.end == nxt.start
  starts = [b.nominal_start.astimezone(UTC) for b in days]
  assert starts == sorted(starts)


@pytest.mark.machine_unit_mock
def test_power_efficiency_precision_note_states_per_series_job_sets():
  ctx = {"buckets": [], "params": {}}
  with (
    patch.object(pe, "_aggregate_rows", return_value={}),
    patch.object(pe.pep, "precision_mix_figure", return_value=None),
  ):
    body = pe._precision(ctx)
  assert any(
    "only the jobs that report that metric" in note for note in body["notes"]
  )


@pytest.mark.machine_unit_mock
def test_power_efficiency_job_buckets_expand_only_overlapped_ordinals():
  """A job pairs only with the bucket ordinals its interval can touch
  (``width_bucket`` over the sorted bucket starts, then a lateral
  ``generate_series``), never a join of every bucket with every job."""
  sql = " ".join(pe._BASE_CTE.split())
  assert not re.search(r"JOIN j ON \(.*\) OR \(", sql)
  assert "FROM b JOIN j" not in sql
  assert "CROSS JOIN LATERAL generate_series(" in sql
  assert sql.count("width_bucket(") == 2
  assert "JOIN b ON b.ord = g.ord" in sql


@pytest.mark.machine_unit_mock
def test_power_efficiency_throttle_mask_sql_is_one_helper():
  """The bucket indicators and the top-jobs table decode the throttle mask
  with the same validity window and bits."""
  bucket_sql = pe._throttle_mask_sql("jm0", "max")
  assert bucket_sql in pe._indicator_cte()
  with patch.object(pe, "_query", return_value=[]) as query:
    pe._top_jobs("", {})
  top_sql = query.call_args.args[0]
  assert pe._throttle_mask_sql("m", "max_fallback") in top_sql
  for sql in (bucket_sql, top_sql):
    assert sql.count("< %(blank)s") == 4
    assert sql.count("& %(bits)s") == 2


def _energy_efficiency_aggregate(jm_rows):
  """Evaluate the real ``energy_efficiency`` aggregate SQL over ``jm`` rows
  in SQLite (same ``FILTER`` / ``NULLIF`` semantics as PostgreSQL)."""
  cols = sorted({k for row in jm_rows for k in row})
  db = sqlite3.connect(":memory:")
  db.execute(f"CREATE TABLE jm ({', '.join(cols)})")
  for row in jm_rows:
    db.execute(
      f"INSERT INTO jm VALUES ({', '.join('?' * len(cols))})",
      [row.get(c) for c in cols],
    )
  names = list(pe._ROW_SQL["energy_efficiency"])
  select = ", ".join(pe._ROW_SQL["energy_efficiency"][n] for n in names)
  values = db.execute(f"SELECT {select} FROM jm").fetchone()
  db.close()
  return dict(zip(names, values, strict=True))


@pytest.mark.machine_unit_mock
def test_power_efficiency_fleet_gflop_per_wh_weights_by_device_energy():
  """The fleet CPU / GPU GFLOP per Wh is total GFLOP over total CPU / GPU
  energy (each job's ratio weighted by its own device energy, prorated by
  overlap), not a node-energy-weighted mean of the job ratios."""
  base = {
    "frac": 1.0,
    "wh": 2000.0,
    "node_hrs": 1.0,
    "rt_s": 3600.0,
    "ncores": 64,
    "npw": None,
    "cpuusage": None,
    "gpuutil": None,
    "gpucount": None,
    "node_gflop_per_wh": None,
    "gpu_fp64_active": None,
    "cpu_flop_peak_pct": None,
  }
  # Equal node energy, so node-energy weighting would give (100 + 1) / 2.
  jobs = [
    {
      **base,
      "cpu_energy_wh": 10.0,
      "cpu_gflop_per_wh": 1000.0 / 10.0,
      "gpu_energy_wh": 100.0,
      "gpu_gflop_per_wh": 5000.0 / 100.0,
    },
    {
      **base,
      "cpu_energy_wh": 1000.0,
      "cpu_gflop_per_wh": 1000.0 / 1000.0,
      "gpu_energy_wh": None,
      "gpu_gflop_per_wh": None,
    },
  ]
  agg = _energy_efficiency_aggregate(jobs)
  assert agg["cpu_gflop_per_wh"] == pytest.approx(2000.0 / 1010.0)
  assert agg["gpu_gflop_per_wh"] == pytest.approx(50.0)
  assert agg["cpu_energy_kwh"] == pytest.approx(1.01)
  assert agg["gpu_energy_kwh"] == pytest.approx(0.1)
  # Overlap proration scales GFLOP and device energy alike: half of job B
  # in the bucket gives (1000 + 500) / (10 + 500).
  jobs[1]["frac"] = 0.5
  agg = _energy_efficiency_aggregate(jobs)
  assert agg["cpu_gflop_per_wh"] == pytest.approx(1500.0 / 510.0)
  # A ratio without its device energy is left out of the fleet ratio.
  jobs[0]["cpu_energy_wh"] = None
  agg = _energy_efficiency_aggregate(jobs)
  assert agg["cpu_gflop_per_wh"] == pytest.approx(1.0)


@pytest.mark.machine_unit_mock
def test_power_efficiency_device_energy_columns_and_note():
  """The energy_efficiency section pivots both device energy metrics, lists
  their kWh series and states the device-energy weighting."""
  assert {"cpu_energy_wh", "gpu_energy_wh"} <= set(pe._EFFICIENCY_ALIASES)
  _sql, params = pe._metric_pivot_sql(pe._EFFICIENCY_ALIASES)
  assert {"cpu_energy_wh", "gpu_energy_wh"} <= set(params["metric_names"])
  agg = {"jobs": 1, "node_hours": 1.0, "cpu_energy_kwh": 0.5}
  with (
    patch.object(pe, "_aggregate_rows", return_value={1: agg}),
    patch.object(pe.pep, "energy_efficiency_figure", return_value=None),
  ):
    body = pe._energy_efficiency(
      {
        "buckets": pe.build_buckets(_at(6), _at(7), "day", ZoneInfo("UTC")),
        "params": {},
      }
    )
  assert body["rows"][0]["cpu_energy_kwh"] == 0.5
  assert body["rows"][0]["gpu_energy_kwh"] is None
  assert "cpu_energy_kwh" in {s["key"] for s in body["series"]}
  assert any("own CPU or GPU energy" in n for n in body["notes"])


@pytest.mark.machine_unit_mock
def test_power_efficiency_days_clamp():
  assert pe.clamp_days("9999") == pe.MAX_DAYS
  assert pe.clamp_days("0") == 1
  assert pe.clamp_days(None) == pe.DEFAULT_DAYS
  assert pe.clamp_days("x") == pe.DEFAULT_DAYS


# Aggregates (PostgreSQL)


@pytest.mark.django_db
def test_power_efficiency_prorates_job_across_buckets():
  _job(
    "pe-a",
    _at(6, 12),
    _at(7, 12),
    ["c1.example.com", "c2.example.com"],
    {"job_cpu_gpu_watt_hours": 2400.0},
  )
  # Started before the window (window start is 2026-12-05 12:00).
  _job(
    "pe-b",
    _at(4, 12),
    _at(5, 18),
    ["c3"],
    {"job_cpu_gpu_watt_hours": 3000.0},
  )
  _job("pe-zero", _at(8, 1), _at(8, 1), ["c4"])
  body = _section("energy_efficiency")
  rows = _by_label(body)
  assert list(rows) == ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08"]
  assert rows["2026-12-05"]["partial"] and rows["2026-12-08"]["partial"]
  assert rows["2026-12-05"]["hours"] == 12.0
  assert rows["2026-12-06"]["node_hours"] == pytest.approx(24.0)
  assert rows["2026-12-07"]["node_hours"] == pytest.approx(24.0)
  assert rows["2026-12-06"]["energy_kwh"] == pytest.approx(1.2)
  assert rows["2026-12-07"]["energy_kwh"] == pytest.approx(1.2)
  # Only the 6 in-window hours of the 30 h job count.
  assert rows["2026-12-05"]["node_hours"] == pytest.approx(6.0)
  assert rows["2026-12-05"]["energy_kwh"] == pytest.approx(0.6)
  # A zero-runtime job counts in its bucket's jobs with no node-hours.
  assert rows["2026-12-08"]["jobs"] == 1
  assert rows["2026-12-08"]["node_hours"] == 0.0
  assert rows["2026-12-08"]["energy_kwh"] is None
  summary = _section("summary")["totals"]
  assert summary["jobs"] == 3
  assert summary["node_hours"] == pytest.approx(54.0)
  assert summary["energy_kwh"] == pytest.approx(3.0)


@pytest.mark.django_db
def test_power_efficiency_weights_and_nulls():
  _job(
    "pe-w-a",
    _at(6, 12),
    _at(7, 12),
    ["c1.example.com", "c2.example.com"],
    {
      "job_cpu_gpu_watt_hours": 2400.0,
      "avg_node_power_est_w": 400.0,
      "avg_cpuusage": 64.0,
      "avg_gpuutil": ("gpu", 150.0),
      "detail_gpu_count": ("gpu", 4.0),
      "cpu_gflop_per_wh": 5.0,
      "cpu_energy_wh": 1800.0,
      "node_gflop_per_wh": 7.0,
    },
    ncores=128,
  )
  # No energy: counts in node-hours and coverage only.
  _job(
    "pe-w-d",
    _at(6, 0),
    _at(6, 12),
    ["c1"],
    {
      "avg_node_power_est_w": 100.0,
      "avg_cpuusage": 16.0,
      "avg_gpuutil": ("gpu", 90.0),
      "detail_gpu_count": ("gpu", 1.0),
    },
  )
  body = _section("energy_efficiency")
  day = _by_label(body)["2026-12-06"]
  assert day["jobs"] == 2
  assert day["node_hours"] == pytest.approx(36.0)
  assert day["energy_kwh"] == pytest.approx(1.2)
  assert day["energy_coverage_pct"] == pytest.approx(100 * 24 / 36, rel=1e-4)
  assert day["mean_node_power_w"] == pytest.approx(300.0)
  assert day["cpu_allocation_use_pct"] == pytest.approx(
    (24 * 50 + 12 * 25) / 36, rel=1e-4
  )
  # GPU-hour weighted per-GPU utilization: (12*150 + 12*90) / (12*4 + 12*1).
  assert day["gpu_util_pct"] == pytest.approx(48.0)
  assert day["cpu_gflop_per_wh"] == pytest.approx(5.0)
  # Half of the 24 h job falls in this day: 900 Wh of its CPU energy.
  assert day["cpu_energy_kwh"] == pytest.approx(0.9)
  assert day["gpu_energy_kwh"] is None
  assert day["gpu_gflop_per_wh"] is None
  keys = {s["key"] for s in body["series"]}
  assert "cpu_gflop_per_wh" in keys and "gpu_gflop_per_wh" not in keys
  # Energy-weighted node GFLOP per Wh (covers module-power jobs too).
  assert day["node_gflop_per_wh"] == pytest.approx(7.0)
  assert "node_gflop_per_wh" in keys
  assert any("node GFLOP per Wh" in n for n in body["notes"])
  assert any("GPU GFLOP per Wh" in n for n in body["notes"])
  assert body["plot"] is not None and "doc" in body["plot"]
  empty_day = _by_label(body)["2026-12-08"]
  assert empty_day["jobs"] == 0 and empty_day["energy_kwh"] is None


@pytest.mark.django_db
def test_power_efficiency_counts_idle_gpu_jobs():
  """An idle GPU job (stored avg_gpuutil 0.0) lowers the per-GPU mean.

  The stored ``avg_gpuutil`` is the sum of the per-GPU means and an idle
  job stores 0.0, not NULL, so its GPU-hours enter the denominator and its
  top-jobs row shows 0 %.
  """
  for jid, util in (("pe-g-busy", 240.0), ("pe-g-idle", 0.0)):
    _job(
      jid,
      _at(6),
      _at(6, 12),
      ["g1"],
      {
        "job_cpu_gpu_watt_hours": 1000.0,
        "avg_gpuutil": ("gpu", util),
        "detail_gpu_count": ("gpu", 4.0),
      },
    )
  busy_only = 240.0 / 4
  # (12 h x 240 + 12 h x 0) / (12 h x 4 + 12 h x 4) GPUs.
  both = (12 * 240.0) / (12 * 4 + 12 * 4)
  assert both < busy_only
  day = _by_label(_section("energy_efficiency"))["2026-12-06"]
  assert day["gpu_util_pct"] == pytest.approx(both)
  totals = _section("summary")["totals"]
  assert totals["gpu_util_pct"] == pytest.approx(both, abs=0.01)
  top = {r["jid"]: r for r in _section("indicators")["top_jobs"]}
  assert top["pe-g-idle"]["gpu_util_pct"] == 0.0
  assert top["pe-g-busy"]["gpu_util_pct"] == pytest.approx(busy_only)


@pytest.mark.django_db
def test_power_efficiency_distinct_hosts_capacity():
  _job("pe-h-a", _at(6), _at(7), ["c1.example.com", "c2.example.com"])
  _job("pe-h-b", _at(6), _at(6, 12), ["C1"])
  rows = _by_label(_section("machine_use"))
  day = rows["2026-12-06"]
  assert day["distinct_hosts"] == 2
  assert day["capacity_node_hours"] == pytest.approx(48.0)
  assert day["machine_use_pct"] == 100.0
  assert day["over_capacity"] is True
  assert day["machine_use_raw_pct"] == pytest.approx(100 * 60 / 48)
  assert rows["2026-12-07"]["distinct_hosts"] == 0
  assert rows["2026-12-07"]["machine_use_pct"] is None
  assert _section("summary")["totals"]["distinct_hosts"] == 2


@pytest.mark.django_db
def test_power_efficiency_machine_use_below_capacity():
  _job("pe-m-a", _at(6), _at(6, 12), ["c1", "c2"])
  _job("pe-m-b", _at(6, 12), _at(7), ["c1.example.com"])
  day = _by_label(_section("machine_use"))["2026-12-06"]
  assert day["distinct_hosts"] == 2
  # 24 + 12 node-hours over 2 hosts x 24 h.
  assert day["machine_use_pct"] == pytest.approx(75.0)
  assert day["over_capacity"] is False


@pytest.mark.django_db
def test_power_efficiency_precision_energy_weighted_and_omitted():
  _job(
    "pe-p-a",
    _at(6),
    _at(6, 12),
    ["c1"],
    {"job_cpu_gpu_watt_hours": 1000.0, "avg_fp64_active": ("nvidia_gpu", 10.0)},
  )
  _job(
    "pe-p-b",
    _at(6, 12),
    _at(7),
    ["c2"],
    {"job_cpu_gpu_watt_hours": 3000.0, "avg_fp64_active": ("nvidia_gpu", 30.0)},
  )
  body = _section("precision")
  day = _by_label(body)["2026-12-06"]
  assert day["gpu_fp64_active"] == pytest.approx(25.0)
  assert day["cpu_fp64_instr"] is None
  assert [s["key"] for s in body["series"]] == ["gpu_fp64_active"]
  assert any("CPU FP64 instructions" in n for n in body["notes"])
  assert body["plot"] is not None


@pytest.mark.django_db
def test_power_efficiency_indicators_or_mask_fallback_and_sentinels():
  _job(
    "pe-i-a",
    _at(6, 12),
    _at(7, 12),
    ["c1", "c2"],
    {
      "job_cpu_gpu_watt_hours": 2400.0,
      "detail_gpu_count": ("gpu", 4.0),
      "gpu_clock_reasons_or": ("nvidia_gpu", 0x45),
      "gpu_thr_sw_power_cap_pct": ("nvidia_gpu", 10.0),
      "gpu_pcie_replays": ("nvidia_gpu", 48.0),
    },
  )
  _job(
    "pe-i-b",
    _at(6),
    _at(6, 12),
    ["c3"],
    {
      "job_cpu_gpu_watt_hours": 3000.0,
      "max_gpu_clock_event_reasons": ("nvidia_gpu", 0x8),
      "node_gflop_per_wh": 12.5,
    },
  )
  # Intel reasons are not a DCGM mask: ignored.
  _job(
    "pe-i-c",
    _at(6),
    _at(6, 12),
    ["c4"],
    {"max_gpu_clock_event_reasons": ("intel_gpu", 0x4)},
  )
  for host in ("c122-018.horizon.example.edu", "c122-018"):
    host_sentinel_summary.objects.create(
      host=host,
      type="nvidia_gpu",
      dev="0",
      event="power_usage",
      code=-7,
      start_time=_at(6),
      end_time=_at(6, 1),
      device_count=1,
      total_devices=4,
    )
  body = _section("indicators")
  day = _by_label(body)["2026-12-06"]
  assert day["throttled_jobs"] == 2
  assert day["or_source_jobs"] == 1
  assert day["fallback_source_jobs"] == 1
  assert day["gpu_thr_sw_power_cap_pct"] == pytest.approx(10.0)
  assert day["gpu_pcie_replays"] == pytest.approx(24.0)
  flags = {(r["label"], r["flag_label"]): r for r in body["flag_rows"]}
  assert set(flags) == {
    ("2026-12-06", "SW power cap"),
    ("2026-12-06", "HW thermal slowdown"),
    ("2026-12-06", "HW slowdown (temp/power/Pstate)"),
    ("2026-12-07", "SW power cap"),
    ("2026-12-07", "HW thermal slowdown"),
  }
  assert flags[("2026-12-06", "SW power cap")]["energy_kwh"] == pytest.approx(
    1.2
  )
  slowdown = flags[("2026-12-06", "HW slowdown (temp/power/Pstate)")]
  assert slowdown["fallback_jobs"] == 1
  assert not any(r["flag_label"] == "GPU idle" for r in body["flag_rows"])
  assert body["sentinel_host_count"] == 1
  (sentinel,) = body["sentinel_rows"]
  assert sentinel["code_name"] == "BACKEND_ERROR"
  assert (sentinel["runs"], sentinel["hosts"]) == (2, 1)
  top = body["top_jobs"]
  assert [j["jid"] for j in top] == ["pe-i-b", "pe-i-a"]
  assert top[1]["throttle_flags"] == ["SW power cap", "HW thermal slowdown"]
  assert top[1]["throttle_source"] == "or"
  assert top[0]["throttle_source"] == "max_fallback"
  assert top[0]["node_gflop_per_wh"] == pytest.approx(12.5)
  assert top[0]["cpu_gflop_per_wh"] is None
  assert top[1]["node_gflop_per_wh"] is None
  assert any("max_gpu_clock_event_reasons" in n for n in body["notes"])
  assert body["plot"] is not None


@pytest.mark.django_db
def test_power_efficiency_empty_window_returns_empty_buckets():
  for section in pe.SECTIONS:
    body = _section(section, days=2)
    assert body["section"] == section
    if section == "summary":
      assert body["totals"]["jobs"] == 0
      continue
    assert [r["jobs"] for r in body["rows"]] == [0, 0, 0]
    if section in ("energy_efficiency", "precision"):
      assert body["series"] == []
    if section == "indicators":
      # Counts in an empty bucket are 0, not null (OpenAPI integer).
      for key in ("gpu_jobs", "throttled_jobs", "fallback_source_jobs"):
        assert [r[key] for r in body["rows"]] == [0, 0, 0]


@pytest.mark.django_db
def test_power_efficiency_reads_no_host_data():
  _job(
    "pe-r-a",
    _at(6),
    _at(7),
    ["c1"],
    {"job_cpu_gpu_watt_hours": 100.0},
  )
  with CaptureQueriesContext(connection) as ctx:
    for section in pe.SECTIONS:
      _section(section)
  sql = "\n".join(q["sql"] for q in ctx.captured_queries)
  assert sql
  assert re.search(r"\bhost_data\b", sql) is None
  source = Path(pe.__file__).read_text(encoding="utf-8")
  assert re.search(r"\bhost_data\b|HostData", source) is None


# View status bands (PostgreSQL: real queries on an empty window)


def _get(params, session):
  request = RequestFactory().get("/api/power_efficiency/", params)
  request.session = session
  return pe.power_efficiency(request)


@pytest.mark.django_db
def test_power_efficiency_status_bands():
  staff = {"username": "ops", "is_staff": True}
  from hpcperfstats.site.lib.machine import api

  with patch.object(api, "check_for_tokens", return_value=False):
    assert _get({"section": "summary"}, {}).status_code == 401
  with patch.object(api, "check_for_tokens", return_value=True):
    denied = _get({"section": "summary"}, {"username": "u", "is_staff": False})
    assert denied.status_code == 403
    bad = _get({"section": "nope"}, staff)
    assert bad.status_code == 400
    assert bad.data["allowed"] == list(pe.SECTIONS)
    bad_bucket = _get({"section": "summary", "bucket": "year"}, staff)
    assert bad_bucket.status_code == 400
    assert bad_bucket.data["allowed"] == list(pe.BUCKET_CHOICES)
    missing = _get({}, staff)
    assert missing.status_code == 400
    with patch.object(pe, "cached_orm", side_effect=lambda _k, _t, fn: fn()):
      ok = _get({"section": "summary", "days": "9999"}, staff)
  assert ok.status_code == 200
  assert ok.data["days"] == pe.MAX_DAYS
  assert ok.data["bucket"] == "week"
  assert ok.data["bucket_requested"] == "auto"


@pytest.mark.django_db
def test_power_efficiency_cache_key_uses_resolved_bucket():
  from hpcperfstats.site.lib.machine import api

  staff = {"username": "ops", "is_staff": True}
  with (
    patch.object(api, "check_for_tokens", return_value=True),
    patch.object(pe, "cached_orm", return_value={"section": "summary"}) as c,
  ):
    response = _get({"section": "summary", "days": "61"}, staff)
  assert response.status_code == 200
  assert c.call_args.args[0] == "POWER_EFFICIENCY:summary:week:61"
  assert response.data["bucket_requested"] == "auto"


def _invalidate(page_path):
  from hpcperfstats.site.lib.machine import api

  from .csrf_test_utils import csrf_headers

  request = RequestFactory().post(
    "/api/cache/invalidate-page/",
    {"page_path": page_path},
    content_type="application/json",
    **csrf_headers(),
  )
  request.session = {"username": "ops", "is_staff": True}
  with patch.object(api, "get_valkey_client", return_value=None):
    return api.invalidate_cache_for_page(request)


@pytest.mark.machine_unit_mock
def test_power_efficiency_invalidate_page_clears_section_cache():
  from django.core.cache import cache

  from hpcperfstats.site.lib.machine import api

  staff = {"username": "ops", "is_staff": True}
  requests = (
    {"section": "summary", "days": "61"},
    {"section": "indicators", "bucket": "month", "days": "7"},
    {"section": "precision", "days": "9999"},
  )
  cache.clear()
  with (
    patch.object(api, "check_for_tokens", return_value=True),
    patch.object(
      pe,
      "compute_power_efficiency_section",
      side_effect=lambda s, b, d, _now: {"section": s, "days": d},
    ) as compute,
  ):
    for params in requests:
      assert _get(params, staff).status_code == 200
    for params in requests:
      _get(params, staff)
    assert compute.call_count == len(requests)

    other = _invalidate("/machine/jobs/")
    assert other.status_code == 200
    _get(requests[0], staff)
    assert compute.call_count == len(requests)

    response = _invalidate("/machine/power_efficiency/")
    assert response.status_code == 200
    assert response.data["page_path"] == "/machine/power_efficiency"
    for params in requests:
      assert _get(params, staff).status_code == 200
    assert compute.call_count == 2 * len(requests)

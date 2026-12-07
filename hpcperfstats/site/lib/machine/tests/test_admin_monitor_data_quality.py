"""Admin Monitor ``section=data_quality`` (Q1-Q4) with mocked SQL.

The SQL itself is exercised against PostgreSQL only by the compose DB
workflow; these tests pin the statements, parameters, bounds and the
classification of the fetched values.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.test import RequestFactory, override_settings

from hpcperfstats.site.lib.machine import admin_monitor_data_quality as dq

pytestmark = pytest.mark.django_db(databases=[])

_NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
_CACHES = {
  "default": {
    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    "LOCATION": "data-quality-tests",
  }
}


@pytest.fixture(autouse=True)
def _locmem_cache():
  from django.core.cache import cache

  with override_settings(CACHES=_CACHES, TIME_ZONE="UTC"):
    cache.clear()
    yield
    cache.clear()


@pytest.mark.parametrize(
  ("value", "higher_is_worse", "expected"),
  [
    (None, True, "unknown"),
    (5, True, "ok"),
    (15, True, "warn"),
    (120, True, "fail"),
    (99, False, "ok"),
    (95, False, "warn"),
    (80, False, "fail"),
  ],
)
def test_classify(value, higher_is_worse, expected):
  warn, fail = (15, 120) if higher_is_worse else (95, 80)
  assert (
    dq.classify(value, warn, fail, higher_is_worse=higher_is_worse) == expected
  )


def test_q1_freshness_in_minutes():
  check = dq.q1_ingest_freshness(_NOW, _NOW - timedelta(minutes=30))
  assert check["id"] == "Q1"
  assert check["unit"] == "minutes"
  assert check["value"] == 30.0
  assert (check["warn"], check["fail"]) == (15, 120)
  assert check["status"] == "warn"


def test_q1_no_recent_host_data_fails():
  check = dq.q1_ingest_freshness(_NOW, None)
  assert check["value"] is None
  assert check["status"] == "fail"
  assert "no host_data" in check["detail"]


def test_q1_future_sample_clamps_to_zero():
  check = dq.q1_ingest_freshness(_NOW, _NOW + timedelta(minutes=2))
  assert check["value"] == 0.0
  assert check["status"] == "ok"


def test_q2_completeness_percent():
  check = dq.q2_metrics_completeness(200, 150)
  assert check["value"] == 75.0
  assert check["unit"] == "%"
  assert check["status"] == "fail"
  assert dq.q2_metrics_completeness(0, 0)["status"] == "unknown"


def test_q2_counts_only_jobs_update_metrics_computes():
  """Q2 counts what update_metrics lists: runtime >= METRICS_MIN_RUNTIME_S
  or NULL (the listing's ``exclude(runtime__lt=...)``), so short jobs that
  are never computed do not pull the share down."""
  from hpcperfstats.site.lib.machine.cache_utils import METRICS_MIN_RUNTIME_S

  conn, executed = _fake_cursor([[(10, 9)]])
  with (
    patch.object(dq, "connection", conn),
    patch.object(dq.transaction, "atomic", MagicMock()),
  ):
    assert dq.fetch_metrics_completeness(_NOW) == (10, 9)
  ((sql, params),) = [(s, p) for s, p in executed if "job_data" in s]
  assert "(runtime IS NULL OR runtime >= %s)" in sql
  assert params[-1] == METRICS_MIN_RUNTIME_S


def test_q3_volume_against_weekday_median():
  check = dq.q3_volume_vs_baseline(50, [100, 90, 110, 100, 0, 100, 95, 105])
  assert check["value"] == 50.0
  assert check["status"] == "warn"
  assert dq.q3_volume_vs_baseline(5, [0] * 8)["status"] == "unknown"


def test_q4_accounting_freshness_hours():
  check = dq.q4_accounting_freshness(_NOW, _NOW - timedelta(hours=30))
  assert check["value"] == 30.0
  assert check["unit"] == "hours"
  assert check["status"] == "fail"
  assert dq.q4_accounting_freshness(_NOW, None)["status"] == "fail"


def test_q3_day_windows_use_site_timezone():
  with override_settings(TIME_ZONE="America/Chicago"):
    windows = dq.q3_day_windows(_NOW)
  assert len(windows) == dq.Q3_BASELINE_WEEKS + 1
  target_lo, target_hi = windows[0]
  # 2026-11-30 12:00 UTC is 06:00 Chicago, so the target day is 11-29.
  assert target_lo.isoformat() == "2026-11-29T00:00:00-06:00"
  assert target_hi - target_lo == timedelta(days=1)
  assert windows[1][0].date().isoformat() == "2026-11-22"
  assert windows[-1][0].date().isoformat() == "2026-10-04"


def _fake_cursor(results):
  """Cursor mock returning ``results`` (one entry per data query)."""
  cursor = MagicMock()
  queue = list(results)
  executed = []

  def execute(sql, params=None):
    executed.append((sql, params))
    if not sql.startswith("SET LOCAL"):
      cursor._next = queue.pop(0)

  cursor.execute.side_effect = execute
  cursor.fetchall.side_effect = lambda: cursor._next
  cursor.fetchone.side_effect = lambda: (cursor._next or [None])[0]
  conn = MagicMock()
  conn.vendor = "postgresql"
  conn.alias = "default"
  conn.cursor.return_value.__enter__.return_value = cursor
  return conn, executed


def test_compute_runs_bounded_sql_and_caches():
  newest_host = _NOW - timedelta(minutes=3)
  newest_end = _NOW - timedelta(hours=1)
  results = [
    [(newest_host,)],
    [(100, 99)],
    [(i + 1, 100) for i in range(dq.Q3_BASELINE_WEEKS + 1)],
    [(newest_end,)],
  ]
  conn, executed = _fake_cursor(results)
  with (
    patch.object(dq, "connection", conn),
    patch.object(dq.transaction, "atomic", MagicMock()),
  ):
    payload = dq.compute_data_quality(now=_NOW)
    again = dq.compute_data_quality(now=_NOW)
  assert again == payload
  assert [c["id"] for c in payload["checks"]] == [
    "Q1",
    "Q2",
    "Q3",
    "Q4",
  ]
  assert [c["status"] for c in payload["checks"]] == [
    "ok",
    "ok",
    "ok",
    "ok",
  ]
  assert payload["computed_at"] == _NOW.isoformat()
  data_sql = [(s, p) for s, p in executed if not s.startswith("SET LOCAL")]
  # Second call came from the cache: still four data queries in total.
  assert len(data_sql) == 4
  q1_sql, q1_params = data_sql[0]
  assert "FROM host_data" in q1_sql and "LIMIT 1" in q1_sql
  assert q1_params == [_NOW - dq.Q1_LOOKBACK, _NOW + dq.Q1_FUTURE_SKEW]
  assert "count(metrics_version)" in data_sql[1][0]
  assert data_sql[1][1] == [
    _NOW - dq.Q2_WINDOW_START,
    _NOW - dq.Q2_WINDOW_END,
    dq.METRICS_MIN_RUNTIME_S,
  ]
  assert "WITH ORDINALITY" in data_sql[2][0]
  assert "ORDER BY end_time DESC LIMIT 1" in data_sql[3][0]
  timeouts = [p for s, p in executed if "statement_timeout" in s]
  assert timeouts and all(p == [dq.STATEMENT_TIMEOUT_MS] for p in timeouts)


def test_failed_query_marks_only_that_check_unknown():
  conn, _executed = _fake_cursor([])
  ok_time = _NOW - timedelta(minutes=1)
  with (
    patch.object(dq, "connection", conn),
    patch.object(
      dq,
      "fetch_newest_host_data_time",
      side_effect=RuntimeError("canceling statement due to statement timeout"),
    ),
    patch.object(dq, "fetch_metrics_completeness", return_value=(10, 10)),
    patch.object(dq, "fetch_window_counts", return_value=[10] * 9),
    patch.object(dq, "fetch_newest_job_end_time", return_value=ok_time),
  ):
    payload = dq.compute_data_quality(force_refresh=True, now=_NOW)
  checks = payload["checks"]
  assert checks[0]["status"] == "unknown"
  assert checks[0]["detail"] == "query timed out"
  assert [c["status"] for c in checks[1:]] == ["ok", "ok", "ok"]


def test_non_postgres_reports_unknown():
  conn = MagicMock()
  conn.vendor = "sqlite"
  with patch.object(dq, "connection", conn):
    payload = dq.compute_data_quality(force_refresh=True, now=_NOW)
  assert {c["status"] for c in payload["checks"]} == {"unknown"}


def test_payload_matches_openapi_serializer():
  from hpcperfstats.site.lib.machine.openapi_serializers import (
    AdminMonitorResponseSerializer,
  )

  conn = MagicMock()
  conn.vendor = "sqlite"
  with patch.object(dq, "connection", conn):
    payload = dq.compute_data_quality(force_refresh=True, now=_NOW)
  live = {
    "data_quality": {
      "checks": [
        dq.q1_ingest_freshness(_NOW, _NOW),
        dq.q2_metrics_completeness(3, 2),
        dq.q3_volume_vs_baseline(1, [1] * 8),
        dq.q4_accounting_freshness(_NOW, None),
      ],
      "computed_at": _NOW.isoformat(),
    }
  }
  for wire in ({"data_quality": payload}, live):
    serializer = AdminMonitorResponseSerializer(data=wire)
    assert serializer.is_valid(), serializer.errors


def test_admin_monitor_section_wiring_and_refresh():
  from hpcperfstats.site.lib.machine import api

  request = RequestFactory().get(
    "/api/admin_monitor/", {"section": "data_quality", "refresh": "1"}
  )
  request.session = {"is_staff": True}
  body = {"checks": [], "computed_at": "t"}
  with (
    patch.object(api, "_require_staff", return_value=None),
    patch.object(api, "compute_data_quality", return_value=body) as compute,
    patch.object(api.cache, "delete") as delete,
  ):
    response = api.admin_monitor(request)
  assert response.status_code == 200
  assert response.data == {"data_quality": body}
  compute.assert_called_once_with(force_refresh=True)
  delete.assert_called_once_with(dq.KEY_ADMIN_DATA_QUALITY)


def test_admin_monitor_data_quality_is_staff_only():
  from hpcperfstats.site.lib.machine import api

  request = RequestFactory().get(
    "/api/admin_monitor/", {"section": "data_quality"}
  )
  denied = api.Response({"error": "no"}, status=403)
  with (
    patch.object(api, "_require_staff", return_value=denied),
    patch.object(api, "compute_data_quality") as compute,
  ):
    response = api.admin_monitor(request)
  assert response.status_code == 403
  compute.assert_not_called()

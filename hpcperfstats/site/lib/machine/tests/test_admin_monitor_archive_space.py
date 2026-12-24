"""Admin Monitor ``section=archive_space``: the published space forecast."""

from __future__ import annotations

import time
from dataclasses import asdict
from unittest.mock import patch

import pytest
from django.test import RequestFactory

from hpcperfstats.dbload.lib import archive_space_forecast as asf
from hpcperfstats.site.lib.machine import api
from hpcperfstats.site.lib.machine.openapi_serializers import (
  AdminMonitorResponseSerializer,
)

pytestmark = pytest.mark.machine_unit_mock


def _forecast(at: float) -> asf.Forecast:
  return asf.Forecast(
    at=at,
    free_bytes=2 * 10**12,
    free_rate=-1.5e6,
    reclaim_per_h=None,
    node_spool_s=172800.0,
    node_spool_reported=False,
    blocked_since=None,
    loss_s=36000.0,
    sealed_full_days=12.5,
    alerts=asf.ARCHIVE_SPACE_ALERT_KINDS,
  )


def _get(archive_dir: str) -> dict:
  request = RequestFactory().get(
    "/api/admin_monitor/", {"section": "archive_space"}
  )
  with (
    patch.object(api, "_require_staff", return_value=None),
    patch.object(api.cfg, "get_archive_dir_path", return_value=archive_dir),
  ):
    response = api.admin_monitor(request)
  assert response.status_code == 200
  return response.data


def test_section_returns_the_published_forecast_and_matches_openapi(tmp_path):
  fc = _forecast(time.time())
  asf.write_sidecar(str(tmp_path), asf.SPACE_ALERT_SIDECAR, asdict(fc))
  data = _get(str(tmp_path))
  assert data["archive_space"]["loss_s"] == 36000.0
  assert data["archive_space"]["alerts"] == list(asf.ARCHIVE_SPACE_ALERT_KINDS)
  serializer = AdminMonitorResponseSerializer(data=data)
  assert serializer.is_valid(), serializer.errors
  documented = AdminMonitorResponseSerializer().fields["archive_space"].fields
  assert set(documented) == set(data["archive_space"])


def test_section_is_null_without_a_fresh_forecast(tmp_path):
  assert _get(str(tmp_path)) == {"archive_space": None}
  old = _forecast(time.time() - asf.ALERT_STALE_S - 60)
  asf.write_sidecar(str(tmp_path), asf.SPACE_ALERT_SIDECAR, asdict(old))
  data = _get(str(tmp_path))
  assert data == {"archive_space": None}
  assert AdminMonitorResponseSerializer(data=data).is_valid()


def test_section_is_staff_only():
  request = RequestFactory().get(
    "/api/admin_monitor/", {"section": "archive_space"}
  )
  denied = api.Response({"error": "no"}, status=403)
  with (
    patch.object(api, "_require_staff", return_value=denied),
    patch.object(api, "read_alert") as read,
  ):
    response = api.admin_monitor(request)
  assert response.status_code == 403
  read.assert_not_called()

"""Staff-only job_detail fields: sample counts + artifact contract (no live DB)."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from django.test import RequestFactory

from hpcperfstats.site.lib.machine import (
  cache_utils as cu,
  job_detail_artifacts as detail_cfg,
  job_plot_artifacts as plot_cfg,
)

pytestmark = pytest.mark.machine_unit_mock

_STAFF_CONTRACT_FIXTURE = {
  "current_plot": plot_cfg.APP_PLOT_ARTIFACT_SCHEMA_VERSION,
  "current_detail": detail_cfg.APP_DETAIL_ARTIFACT_SCHEMA_VERSION,
  "db_plot": [plot_cfg.APP_PLOT_ARTIFACT_SCHEMA_VERSION],
  "db_detail": [],
}


def _patch_job_detail_for_staff_count(
  api_module, jid, metrics_distinct_time_count, detail_payload=None
):
  mock_j = MagicMock()
  mock_j.acct_host_list = ["n1.example.com"]
  mock_j.schema = {}
  mock_j.get_llite_delta_by_event.return_value = MagicMock(empty=True)
  t0 = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)
  mock_j.start_time = t0
  mock_j.end_time = t0

  job_mock = MagicMock()
  job_mock.jid = jid
  job_mock.username = "u1"
  job_mock.start_time = t0
  job_mock.end_time = t0
  job_mock.metrics_distinct_time_count = metrics_distinct_time_count

  def cached_se(key, timeout, fn):
    if key.startswith(f"{cu.KEY_JOB}:"):
      return job_mock
    if key.startswith(f"{cu.KEY_PROC_LIST}:"):
      return []
    return fn()

  vis_qs = MagicMock()
  vis_qs.exists.return_value = True

  return (
    patch.object(api_module, "_require_auth", return_value=None),
    patch.object(api_module, "job_is_shared_node", return_value=False),
    patch.object(
      api_module, "_apply_non_staff_job_visibility", return_value=vis_qs
    ),
    patch.object(
      api_module, "get_site_content_cache_timeout", return_value=3600
    ),
    patch.object(api_module, "build_job_metrics_display_list", return_value=[]),
    patch.object(
      api_module,
      "load_job_detail_artifact",
      return_value=detail_payload or {},
    ),
    patch.object(
      api_module, "compute_detail_input_fingerprint", return_value="fp"
    ),
    patch.object(api_module.cfg, "get_xalt_user", return_value=""),
    patch.object(api_module.cfg, "get_host_name_ext", return_value=""),
    patch.object(api_module, "cached_orm", side_effect=cached_se),
    patch.object(
      api_module,
      "_job_for_detail_list_serializer",
      return_value=job_mock,
    ),
    patch.object(
      api_module,
      "JobListSerializer",
      return_value=MagicMock(
        data={
          "jid": jid,
          "username": "u1",
          "sample_count": metrics_distinct_time_count,
        }
      ),
    ),
    patch.object(api_module, "local_timezone", UTC),
    patch(
      "hpcperfstats.site.lib.machine.staff_artifact_contract.staff_artifact_contract_payload",
      return_value=dict(_STAFF_CONTRACT_FIXTURE),
    ),
  )


def test_job_detail_includes_staff_metrics_distinct_time_count_for_staff():
  from hpcperfstats.site.lib.machine import api

  jid = "test-staff-sample-count-1"
  factory = RequestFactory()
  request = factory.get(f"/api/jobs/{jid}/")
  request.session = {"username": "u1", "is_staff": True}

  ctx = _patch_job_detail_for_staff_count(api, jid, 12_345)

  with ThreadPoolExecutor(max_workers=4) as executor, ExitStack() as stack:
    stack.enter_context(
      patch.object(api, "_get_small_executor", return_value=executor)
    )
    for cm in ctx:
      stack.enter_context(cm)
    response = api.job_detail(request, jid)

  assert response.status_code == 200
  assert response.data["staff_metrics_distinct_time_count"] == 12_345
  assert response.data["job_data"]["sample_count"] == 12_345
  assert response.data["staff_artifact_contract"] == _STAFF_CONTRACT_FIXTURE


def test_job_detail_includes_null_staff_metrics_distinct_time_count_for_staff():
  from hpcperfstats.site.lib.machine import api

  jid = "test-staff-sample-count-null"
  factory = RequestFactory()
  request = factory.get(f"/api/jobs/{jid}/")
  request.session = {"username": "u1", "is_staff": True}

  ctx = _patch_job_detail_for_staff_count(api, jid, None)

  with ThreadPoolExecutor(max_workers=4) as executor, ExitStack() as stack:
    stack.enter_context(
      patch.object(api, "_get_small_executor", return_value=executor)
    )
    for cm in ctx:
      stack.enter_context(cm)
    response = api.job_detail(request, jid)

  assert response.status_code == 200
  assert "staff_metrics_distinct_time_count" in response.data
  assert response.data["staff_metrics_distinct_time_count"] is None
  assert response.data["job_data"]["sample_count"] is None
  assert response.data["staff_artifact_contract"] == _STAFF_CONTRACT_FIXTURE


def test_job_detail_omits_staff_metrics_distinct_time_count_for_non_staff():
  from hpcperfstats.site.lib.machine import api

  jid = "test-staff-sample-count-2"
  factory = RequestFactory()
  request = factory.get(f"/api/jobs/{jid}/")
  request.session = {"username": "u1", "is_staff": False}

  ctx = _patch_job_detail_for_staff_count(api, jid, 99)

  with ThreadPoolExecutor(max_workers=4) as executor, ExitStack() as stack:
    stack.enter_context(
      patch.object(api, "_get_small_executor", return_value=executor)
    )
    for cm in ctx:
      stack.enter_context(cm)
    response = api.job_detail(request, jid)

  assert response.status_code == 200
  assert "staff_metrics_distinct_time_count" not in response.data
  assert "staff_artifact_contract" not in response.data
  assert "sample_count" not in response.data["job_data"]


def _gpu_detail_payload():
  return {
    "gpu_inventory": [
      {
        "host": "n1.example.com",
        "dev": "0",
        "type": "nvidia_gpu",
        "util_max": 90.0,
        "sample_count": 321,
      }
    ]
  }


def _job_detail_response(is_staff, detail_payload):
  from hpcperfstats.site.lib.machine import api

  jid = "test-gpu-inventory-sample-count"
  request = RequestFactory().get(f"/api/jobs/{jid}/")
  request.session = {"username": "u1", "is_staff": is_staff}
  ctx = _patch_job_detail_for_staff_count(api, jid, 7, detail_payload)
  with ThreadPoolExecutor(max_workers=4) as executor, ExitStack() as stack:
    stack.enter_context(
      patch.object(api, "_get_small_executor", return_value=executor)
    )
    for cm in ctx:
      stack.enter_context(cm)
    return api.job_detail(request, jid)


def test_job_detail_gpu_inventory_sample_count_kept_for_staff():
  response = _job_detail_response(True, _gpu_detail_payload())

  assert response.status_code == 200
  assert response.data["gpu_inventory"][0]["sample_count"] == 321


def test_job_detail_gpu_inventory_sample_count_omitted_for_non_staff():
  detail_payload = _gpu_detail_payload()
  response = _job_detail_response(False, detail_payload)

  assert response.status_code == 200
  row = response.data["gpu_inventory"][0]
  assert "sample_count" not in row
  assert row["util_max"] == 90.0
  # The loaded artifact is not modified; only the response copy is.
  assert detail_payload["gpu_inventory"][0]["sample_count"] == 321

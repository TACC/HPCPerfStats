"""``GET /api/power_efficiency/`` wire JSON matches its OpenAPI serializers.

Each section's body comes from the real view over PostgreSQL rows (with a
Bokeh ``json_item``), rendered to JSON and validated against the serializer
the OpenAPI ``PowerEfficiencyResponse`` maps that ``section`` to.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from django.test import RequestFactory, override_settings
from rest_framework.renderers import JSONRenderer

from hpcperfstats.site.lib.machine import (
  api_power_efficiency as pe,
  openapi_serializers as os_,
)
from hpcperfstats.site.lib.machine.models import (
  host_sentinel_summary,
  job_data,
  metrics_data,
)

SECTION_SERIALIZERS = {
  "summary": os_.PowerEfficiencySummarySerializer,
  "energy_efficiency": os_.PowerEfficiencyEnergySerializer,
  "machine_use": os_.PowerEfficiencyMachineUseSerializer,
  "precision": os_.PowerEfficiencyPrecisionSerializer,
  "indicators": os_.PowerEfficiencyIndicatorsSerializer,
}


def _seed():
  now = datetime.now(UTC)
  start = now - timedelta(hours=30)
  end = now - timedelta(hours=2)
  job = job_data.objects.create(
    jid="pe-wire-1",
    submit_time=start,
    start_time=start,
    end_time=end,
    runtime=(end - start).total_seconds(),
    node_hrs=56.0,
    nhosts=2,
    ncores=128,
    username="alice",
    host_list=["c1.example.com", "c2"],
  )
  for typ, metric, value in (
    ("job", "job_cpu_gpu_watt_hours", 5600.0),
    ("job", "cpu_energy_wh", 4000.0),
    ("job", "gpu_energy_wh", 1600.0),
    ("job", "avg_node_power_est_w", 100.0),
    ("job", "avg_cpuusage", 64.0),
    ("gpu", "avg_gpuutil", 120.0),
    ("gpu", "detail_gpu_count", 4.0),
    ("gpu", "detail_gpu_active", 3.0),
    ("nvidia_gpu", "avg_fp64_active", 12.0),
    ("nvidia_gpu", "avg_tensor_active", 20.0),
    ("nvidia_gpu", "avg_tensor_hmma_active", 15.0),
    ("nvidia_gpu", "max_gpu_clock_event_reasons", 4.0),
  ):
    metrics_data.objects.create(
      jid=job, type=typ, metric=metric, units="", value=value
    )
  host_sentinel_summary.objects.create(
    host="c2",
    type="host_cpu_hw",
    dev="",
    event="arm_est_flops",
    code=-2,
    start_time=start,
    end_time=end,
    device_count=1,
    total_devices=1,
  )


def _wire(section: str) -> dict:
  from hpcperfstats.site.lib.machine import api

  request = RequestFactory().get(
    "/api/power_efficiency/", {"section": section, "days": "3"}
  )
  request.session = {"username": "ops", "is_staff": True}
  with (
    override_settings(TIME_ZONE="America/Chicago"),
    patch.object(api, "check_for_tokens", return_value=True),
    patch.object(pe, "cached_orm", side_effect=lambda _k, _t, fn: fn()),
  ):
    response = pe.power_efficiency(request)
  assert response.status_code == 200, response.data
  return json.loads(JSONRenderer().render(response.data))


@pytest.mark.django_db
@pytest.mark.parametrize("section", list(SECTION_SERIALIZERS))
def test_power_efficiency_wire_matches_openapi_serializer(section):
  _seed()
  wire = _wire(section)
  assert wire["section"] == section
  serializer = SECTION_SERIALIZERS[section](data=wire)
  assert serializer.is_valid(), (
    f"PowerEfficiency {section} wire JSON drifted from OpenAPI: "
    f"{serializer.errors}"
  )
  if section != "summary":
    assert wire["plot"] is not None
    assert wire["plot"]["doc"]["roots"][0]["type"]
  for other, ser in SECTION_SERIALIZERS.items():
    if other != section:
      assert not ser(data=wire).is_valid(), (
        f"{section} wire must not validate as {other} (discriminator)"
      )

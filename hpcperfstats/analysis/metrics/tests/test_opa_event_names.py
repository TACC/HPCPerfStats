"""Omni-Path (``host_opa``) metrics and Summary panels read both name eras.

Monitors before 98e260658 (2026-06-04) emitted the STL Performance MAD
names (``PortXmitData`` ...); later monitors emit the snake_case KEYS of
``monitor/src/host_opa.h`` (``port_xmit_data`` ...). The analysis asked for
the CamelCase names only, so on every job after the rename the Summary
fabric bandwidth, OPA wait+cong, OPA ECN and OPA error panels and the OPA
metrics were missing (Stampede3 spr job 3798666, 2026-12-08). Code now asks
for the canonical snake_case names and the rename map's
``type_events.host_opa`` resolves the legacy ones.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpcperfstats.analysis.metrics.lib import metrics
from hpcperfstats.analysis.metrics.lib.columnar.summary_series import (
  build_summary_series,
  hardware_error_series,
)
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
)
from hpcperfstats.dbload.lib.monitor_naming.load_map import (
  type_event_renames,
)
from hpcperfstats.dbload.lib.monitor_naming.resolve import (
  events_probe_names,
)

_T0 = datetime(2026, 12, 7, 3, 37, tzinfo=UTC)
_HOST_OPA_H = (
  Path(__file__).resolve().parents[4] / "monitor" / "src" / "host_opa.h"
)

# Canonical event -> constant per-host rate (#/s); data in OPA flits.
_RATES = {
  "port_xmit_data": 4.8e8,
  "port_rcv_data": 4.7e8,
  "port_xmit_pkts": 2.1e6,
  "port_rcv_pkts": 2.2e6,
  "port_xmit_wait": 1.6e8,
  "sw_port_congestion": 5.0,
  "port_rcv_fecn": 3.0,
  "port_rcv_becn": 2.0,
  "port_error_counter_summary": 1.0,
}
_LEGACY = {
  canon: leg for leg, canon in type_event_renames()["host_opa"].items()
}
_OPA_METRICS = (
  "avg_ibbw",
  "avg_packetsize",
  "max_fabricbw",
  "max_packetrate",
  "max_opa_congestion_rate",
  "fabric_node_imbalance",
)


def _records(names: dict[str, str], minutes: int = 10) -> list[tuple]:
  """Rows on two hosts, one sample a minute, host c2 at twice c1's rate."""
  rows = []
  for host, scale in (("c1", 1.0), ("c2", 2.0)):
    for i in range(minutes + 1):
      t = _T0 + timedelta(minutes=i)
      for event, rate in _RATES.items():
        r = rate * scale
        rows.append(
          (t, host, "host_opa", names[event], "", r * 60 * i, r, None)
        )
  return rows


def _table(era: str):
  """Columnar table of OPA rows named as the ``era`` monitor named them."""
  names = {e: (_LEGACY[e] if era == "legacy" else e) for e in _RATES}
  return table_from_records(_records(names), jid="opa1")


def _metric_rows(monkeypatch, table) -> dict[str, dict]:
  """``compute_metrics`` rows of the OPA metrics, keyed by metric."""
  monkeypatch.setattr(metrics, "open_job_table", lambda job, **_kw: table)
  monkeypatch.setattr(
    metrics, "gpu_summary_tuple", lambda jt: (None, None, None, None)
  )
  monkeypatch.setattr(
    metrics, "compute_job_detail_fsio_metric_rows", lambda jt: []
  )
  monkeypatch.setattr(
    metrics, "_in_window_telemetry_bounds_for_job", lambda job: (None, None)
  )
  m = metrics.Metrics()
  m.simple_metrics_list = {
    k: v for k, v in m.simple_metrics_list.items() if k in _OPA_METRICS
  }
  m.complex_metrics_list = [
    k for k in m.complex_metrics_list if k in _OPA_METRICS
  ]
  job = SimpleNamespace(
    jid="opa1",
    telemetry_first_time=None,
    telemetry_last_time=None,
    host_data_schema_json=None,
  )
  rows = m.compute_metrics(job)["rows"]
  return {r["metric"]: r for r in rows if r["metric"] in _OPA_METRICS}


def test_rename_map_covers_every_monitor_host_opa_key():
  """Every ``host_opa.h`` KEY is the canonical name of one legacy alias."""
  keys = set(re.findall(r"X\((\w+),", _HOST_OPA_H.read_text()))
  assert keys == set(type_event_renames()["host_opa"].values())


@pytest.mark.parametrize("typ", ["host_opa", "opa"])
def test_probe_names_resolve_both_eras(typ):
  """Canonical and legacy names probe each other under either type alias."""
  assert events_probe_names(["port_xmit_wait"], typ=typ) == [
    "port_xmit_wait",
    "PortXmitWait",
  ]
  assert "port_rcv_fecn" in events_probe_names(["PortRcvFECN"], typ=typ)


@pytest.mark.parametrize("era", ["current", "legacy"])
def test_summary_draws_fabric_and_opa_panels(era):
  """Fabric BW, OPA wait+cong, OPA ECN and the OPA error panel render."""
  table = _table(era)
  series = build_summary_series(table)
  names = {name for name, _label, _top in series.render_specs}
  assert {"ibbw", "opa_wait_cong", "opa_ecn"} <= names
  errors = [ev for ev, *_ in hardware_error_series(table)]
  assert errors == ["port_error_counter_summary"]


@pytest.mark.parametrize("era", ["current", "legacy"])
def test_opa_metrics_have_values(monkeypatch, era):
  """Every OPA-backed metric gets a value on either era's names."""
  rows = _metric_rows(monkeypatch, _table(era))
  assert set(rows) == set(_OPA_METRICS)
  missing = {
    k: r.get("no_data_reason") for k, r in rows.items() if r["value"] is None
  }
  assert missing == {}


def test_opa_data_counts_are_8_byte_flits(monkeypatch):
  """Bandwidth and packet size read port_*_data as 8-byte flits in MiB.

  Stampede3 skx c492-081 2026-12-09: sysfs counters/port_xmit_data read
  9072190150415 while opapmaquery reported 9072190150483 flits (72577521
  MB), so a count is one 8-byte flit; a 4-byte factor halved every OPA
  bandwidth and packet size.
  """
  rows = _metric_rows(monkeypatch, _table("current"))
  data = _RATES["port_xmit_data"] + _RATES["port_rcv_data"]
  pkts = _RATES["port_xmit_pkts"] + _RATES["port_rcv_pkts"]
  # Mean over hosts at 1x and 2x the base rates.
  assert rows["avg_ibbw"]["value"] == pytest.approx(
    1.5 * data * 8 / 1024**2, rel=1e-6
  )
  assert rows["avg_packetsize"]["value"] == pytest.approx(
    data * 8 / (pkts * 1024**2), rel=1e-6
  )


def test_both_eras_give_the_same_metric_values(monkeypatch):
  """Renaming the events changes no metric value."""
  current = _metric_rows(monkeypatch, _table("current"))
  legacy = _metric_rows(monkeypatch, _table("legacy"))
  assert {k: r["value"] for k, r in current.items()} == pytest.approx(
    {k: r["value"] for k, r in legacy.items()}, rel=1e-12
  )

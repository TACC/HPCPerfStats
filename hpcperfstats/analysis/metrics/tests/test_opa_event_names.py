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

import numpy as np
import pytest

from hpcperfstats.analysis.metrics.lib import metrics
from hpcperfstats.analysis.metrics.lib.columnar.summary_series import (
  build_summary_series,
  hardware_error_series,
)
from hpcperfstats.analysis.metrics.lib.sentinel_reasons import SentinelRun
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
  to_time_us,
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


def _records(
  names: dict[str, str], minutes: int = 10, typ: str = "host_opa"
) -> list[tuple]:
  """Rows of ``typ`` on two hosts, a sample a minute, c2 at twice c1's rate."""
  rows = []
  for host, scale in (("c1", 1.0), ("c2", 2.0)):
    for i in range(minutes + 1):
      t = _T0 + timedelta(minutes=i)
      for event, rate in _RATES.items():
        r = rate * scale
        rows.append((t, host, typ, names[event], "", r * 60 * i, r, None))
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


_TRAFFIC = (
  "port_xmit_data",
  "port_rcv_data",
  "port_xmit_pkts",
  "port_rcv_pkts",
)


def _read_failed_table(first_failed: int, typ: str = "host_opa"):
  """Fabric rows whose traffic keys carry READ_FAILED (-3) from a minute on.

  A CN5000 port with no working source sends ``-3`` on the traffic keys
  (a monitor without the fix sent a flat 0); the other keys keep counting.
  ``typ`` is ``host_opa``, or ``host_ib`` for the same keys on InfiniBand.
  """
  failed_from = _T0 + timedelta(minutes=first_failed)
  rows = [
    (*row[:5], -3.0, None, None)
    if row[3] in _TRAFFIC and row[0] >= failed_from
    else row
    for row in _records({e: e for e in _RATES}, typ=typ)
  ]
  runs = [
    SentinelRun(
      host,
      typ,
      "",
      event,
      -3,
      to_time_us(failed_from),
      to_time_us(_T0 + timedelta(minutes=10)),
      1,
      1,
    )
    for host in ("c1", "c2")
    for event in _TRAFFIC
  ]
  return table_from_records(rows, jid="opa1", sentinel_runs=runs)


def test_read_failed_traffic_gives_no_data_reasons_not_zero(monkeypatch):
  """READ_FAILED traffic on every sample: no OPA traffic metric is a value.

  The bandwidth and packet metrics store no value and a no-data reason
  (the sentinel histogram where the metric reads one, else its generic
  reason); a flat 0 would tell researchers the job used no network.
  """
  rows = _metric_rows(monkeypatch, _read_failed_table(0))
  traffic = set(_OPA_METRICS) - {"max_opa_congestion_rate"}
  assert {k: rows[k]["value"] for k in traffic} == dict.fromkeys(traffic)
  assert all(rows[k]["no_data_reason"] for k in traffic)
  for k in ("avg_packetsize", "max_fabricbw", "max_packetrate"):
    assert rows[k]["no_data_reason"].endswith("read failed (2/2 hosts)"), k
    assert rows[k]["no_data_codes"] == {"codes": {"-3": 2}}, k


@pytest.mark.parametrize("typ", ["host_opa", "host_ib"])
def test_read_failed_reason_label_names_the_fabric_type(monkeypatch, typ):
  """The no-data reason names the canonical fabric type that read -3.

  An Omni-Path-only job read ``host_ib: read failed`` on avg_ibbw (the
  catalog type, though only host_opa was folded) and ``opa: read failed``
  on max_packetrate (the type alias); both name ``host_opa`` now, and an
  InfiniBand job still names ``host_ib``.
  """
  rows = _metric_rows(monkeypatch, _read_failed_table(0, typ=typ))
  for k in ("avg_ibbw", "avg_packetsize", "max_fabricbw", "max_packetrate"):
    assert rows[k]["no_data_reason"] == f"{typ}: read failed (2/2 hosts)", k


def test_read_failed_traffic_leaves_a_summary_fabricbw_gap():
  """READ_FAILED samples are a FabricBW gap (NaN, or no panel), never 0."""
  all_failed = build_summary_series(_read_failed_table(0))
  assert "ibbw" not in {name for name, *_ in all_failed.render_specs}
  frame = build_summary_series(_read_failed_table(6)).frame
  failed = frame.time_us >= to_time_us(_T0 + timedelta(minutes=6))
  ibbw = frame.columns["ibbw"]
  assert np.isnan(ibbw[failed]).all()
  assert (ibbw[~failed] > 0).all()


def test_both_eras_give_the_same_metric_values(monkeypatch):
  """Renaming the events changes no metric value."""
  current = _metric_rows(monkeypatch, _table("current"))
  legacy = _metric_rows(monkeypatch, _table("legacy"))
  assert {k: r["value"] for k, r in current.items()} == pytest.approx(
    {k: r["value"] for k, r in legacy.items()}, rel=1e-12
  )

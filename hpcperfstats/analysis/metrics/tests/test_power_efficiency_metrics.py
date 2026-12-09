"""Power and efficiency job metrics (METRICS_CONTRACT_VERSION 20).

``cpu_gflop_per_wh`` / ``gpu_gflop_per_wh`` divide job GFLOP by the CPU /
GPU term energy of the node power estimate, which ``cpu_energy_wh`` /
``gpu_energy_wh`` store; ``gpu_clock_reasons_or`` and the
five ``gpu_thr_*_pct`` read ``nvidia_gpu`` ``clocks_event_reasons``;
``gpu_pcie_replays`` totals ``gpu_pcie_replay_counter``;
``cpu_flop_peak_pct`` compares the CPU FLOP rate with the
``host_roofline_peak`` peak of one node. The fixtures are one-minute samples
at constant rates, so every expected value is closed-form.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

from hpcperfstats.analysis.metrics.lib import metrics
from hpcperfstats.analysis.metrics.lib.columnar.detail_series import (
  job_cpu_gpu_watt_hours,
  job_device_energy,
)
from hpcperfstats.analysis.metrics.lib.sentinel_profile import SentinelConfig
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
)
from hpcperfstats.lib.dcgm_blank import DCGM_FP64_BLANK

_T0 = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
_MINUTES = 30
_SPAN_S = _MINUTES * 60
_HOST = "c1"
_NEW = metrics._POWER_EFFICIENCY_METRICS
# Node: two 100 W sockets, two 300 W GPUs, Grace 64 GFLOP/s, GPUs 1 TFLOP/s
# each.
_SOCKET_W = 100.0
_GPU_W = 300.0
_CPU_FLOPS = 64.0e9
_GPU_FLOPS = 1.0e12
_CPU_PEAK = 6.4e12


def _counter(t, host, typ, event, dev, rate, i, first_delta=None):
  """One counter row at a constant rate (first sample: no arc)."""
  delta = first_delta if i == 0 else rate * 60
  arc = None if i == 0 else rate
  return (t, host, typ, event, dev, 1, rate * 60 * i, arc, delta)


def _gauge(t, host, typ, event, dev, value):
  """One gauge row."""
  return (t, host, typ, event, dev, 1, value, None, None)


def _node_rows(
  host=_HOST,
  *,
  module_w=0.0,
  socket_w=_SOCKET_W,
  gpu_w=_GPU_W,
  reasons=None,
  peaks=True,
  gpu_flops=True,
):
  """
  Rows of one Grace + 2 GPU node: sockets, CPU FLOPs (direct perf), GPU
  power / FLOPs / clock reasons / PCIe replays, and the CPU roofline peak.
  """
  rows = []
  for i in range(_MINUTES + 1):
    t = _T0 + timedelta(minutes=i)
    for sock in ("0", "1"):
      rows.append(
        _gauge(t, host, "host_power_socket", "socket_power_w", sock, socket_w)
      )
      rows.append(
        _gauge(t, host, "host_power_socket", "module_power_w", sock, module_w)
      )
    rows.append(
      _counter(t, host, "host_cpu_hw", "arm_est_flops", "-", _CPU_FLOPS, i)
    )
    rows.append(
      _counter(t, host, "host_cpu_hw", "pmu_enabled_time", "-", 1.0e9, i)
    )
    for dev in ("0", "1"):
      rows.append(_gauge(t, host, "nvidia_gpu", "power_usage", dev, gpu_w))
      rows.append(_gauge(t, host, "nvidia_gpu", "gpu_count", dev, 2.0))
      if gpu_flops:
        rows.append(
          _gauge(t, host, "nvidia_gpu", "gpu_flops_rate", dev, _GPU_FLOPS)
        )
      replay_rate = 2.0 / 60 if dev == "0" else 0.0
      rows.append(
        _counter(
          t, host, "nvidia_gpu", "gpu_pcie_replay_counter", dev, replay_rate, i
        )
      )
      if reasons is not None:
        value = reasons(i, dev)
        if value is not None:
          rows.append(
            _gauge(t, host, "nvidia_gpu", "clocks_event_reasons", dev, value)
          )
    if peaks:
      rows.append(
        _gauge(
          t,
          host,
          "host_roofline_peak",
          "cpu_peak_fp64_flops_per_s",
          "-",
          _CPU_PEAK,
        )
      )
  return rows


def _table(rows, **kw):
  jt = table_from_records(rows, **kw)
  jt.sentinel_config = SentinelConfig()
  return jt


def _rows_of(monkeypatch, table):
  """``compute_metrics`` rows of the new metrics (plus their inputs)."""
  monkeypatch.setattr(metrics, "open_job_table", lambda job, **_kw: table)
  monkeypatch.setattr(
    metrics, "_in_window_telemetry_bounds_for_job", lambda job: (None, None)
  )
  m = metrics.Metrics()
  m.simple_metrics_list = {
    n: spec for n, spec in m.simple_metrics_list.items() if n == "avg_flops"
  }
  m.complex_metrics_list = list(_NEW)
  job = SimpleNamespace(
    jid=table.jid, telemetry_first_time=None, telemetry_last_time=None
  )
  return {r["metric"]: r for r in m.compute_metrics(job)["rows"]}


def _value(rows, name):
  row = rows[name]
  assert row["no_data_reason"] is None, row
  return row["value"]


def test_catalog_units_and_types():
  entries = {e["metric"]: e for e in metrics.job_metrics_catalog_entries()}
  want = {
    "cpu_gflop_per_wh": ("job", "GF/Wh"),
    "gpu_gflop_per_wh": ("job", "GF/Wh"),
    "node_gflop_per_wh": ("job", "GF/Wh"),
    "cpu_energy_wh": ("job", "Wh"),
    "gpu_energy_wh": ("job", "Wh"),
    "gpu_clock_reasons_or": ("nvidia_gpu", "#"),
    "gpu_thr_sw_power_cap_pct": ("nvidia_gpu", "%"),
    "gpu_thr_hw_slowdown_pct": ("nvidia_gpu", "%"),
    "gpu_thr_sw_thermal_pct": ("nvidia_gpu", "%"),
    "gpu_thr_hw_thermal_pct": ("nvidia_gpu", "%"),
    "gpu_thr_hw_power_brake_pct": ("nvidia_gpu", "%"),
    "gpu_pcie_replays": ("nvidia_gpu", "#"),
    "cpu_flop_peak_pct": ("job", "%"),
  }
  assert set(want) == set(_NEW)
  for name, (typ, units) in want.items():
    assert (entries[name]["type"], entries[name]["units"]) == (typ, units)
    assert metrics._COMPLEX_NO_DATA_REASONS[name]
  assert metrics.METRICS_CONTRACT_VERSION == 20
  assert metrics.MIN_ENERGY_WH_FOR_RATIO == 1.0


def test_device_energy_splits_cpu_and_gpu_terms():
  jt = _table(_node_rows())
  energy = job_device_energy(jt)
  assert energy.cpu_wh == pytest.approx(2 * _SOCKET_W * _SPAN_S / 3600)
  assert energy.gpu_wh == pytest.approx(2 * _GPU_W * _SPAN_S / 3600)
  assert energy.cpu_node_s == energy.gpu_node_s == _SPAN_S
  assert energy.module_power is False
  total = job_cpu_gpu_watt_hours(jt)
  assert total == pytest.approx(energy.cpu_wh + energy.gpu_wh)
  assert energy.node_wh == total
  assert energy.node_s == _SPAN_S


def test_gflop_per_wh_formulas(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows()))
  cpu_wh = 2 * _SOCKET_W * _SPAN_S / 3600
  gpu_wh = 2 * _GPU_W * _SPAN_S / 3600
  assert _value(rows, "avg_flops") == pytest.approx(_CPU_FLOPS * 1e-9)
  assert _value(rows, "cpu_gflop_per_wh") == pytest.approx(
    _CPU_FLOPS * 1e-9 * _SPAN_S / cpu_wh
  )
  # Two GPUs at 1 TFLOP/s integrated over the GPU energy span.
  assert _value(rows, "gpu_gflop_per_wh") == pytest.approx(
    2 * _GPU_FLOPS * 1e-9 * _SPAN_S / gpu_wh
  )


def test_gflop_per_wh_null_on_module_power(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows(module_w=450.0)))
  for name in (
    "cpu_gflop_per_wh",
    "gpu_gflop_per_wh",
    "cpu_energy_wh",
    "gpu_energy_wh",
  ):
    assert rows[name]["value"] is None
    assert (
      rows[name]["no_data_reason"]
      == "module power: CPU/GPU energy not separable"
    )
    assert rows[name]["no_data_codes"] == {"codes": {}, "module_power": True}
  # Module power does not touch the other metrics.
  assert _value(rows, "cpu_flop_peak_pct") == pytest.approx(1.0)
  # The combined node ratio is defined there: (CPU + GPU) GFLOP over the
  # module energy (two 450 W sockets).
  node_wh = 2 * 450.0 * _SPAN_S / 3600
  assert _value(rows, "node_gflop_per_wh") == pytest.approx(
    (_CPU_FLOPS + 2 * _GPU_FLOPS) * 1e-9 * _SPAN_S / node_wh
  )


def test_gflop_per_wh_below_min_energy(monkeypatch):
  # 0.5 W sockets and 0.5 W GPUs over 30 min: 0.5 Wh each term.
  rows = _rows_of(monkeypatch, _table(_node_rows(socket_w=0.5, gpu_w=0.5)))
  for name in ("cpu_gflop_per_wh", "gpu_gflop_per_wh"):
    assert rows[name]["value"] is None
    assert (
      rows[name]["no_data_reason"] == metrics.ENERGY_BELOW_MIN_FOR_RATIO_MSG
    )
  assert "1 Wh" in metrics.ENERGY_BELOW_MIN_FOR_RATIO_MSG


def test_zero_energy_is_below_min_not_infinite(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows(socket_w=0.0, gpu_w=0.0)))
  for name in ("cpu_gflop_per_wh", "gpu_gflop_per_wh"):
    assert rows[name]["value"] is None
    assert (
      rows[name]["no_data_reason"] == metrics.ENERGY_BELOW_MIN_FOR_RATIO_MSG
    )
  # A measured 0 Wh is a device energy value, not no data.
  assert _value(rows, "cpu_energy_wh") == 0.0
  assert _value(rows, "gpu_energy_wh") == 0.0


def test_device_energy_metrics_are_the_ratio_denominators(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows()))
  cpu_wh = 2 * _SOCKET_W * _SPAN_S / 3600
  gpu_wh = 2 * _GPU_W * _SPAN_S / 3600
  assert _value(rows, "cpu_energy_wh") == pytest.approx(cpu_wh)
  assert _value(rows, "gpu_energy_wh") == pytest.approx(gpu_wh)
  # ratio x device energy gives back the job GFLOP, so a fleet sum of
  # ratio x energy over a sum of energy is total GFLOP over total energy.
  assert _value(rows, "cpu_gflop_per_wh") * _value(
    rows, "cpu_energy_wh"
  ) == pytest.approx(_CPU_FLOPS * 1e-9 * _SPAN_S)
  assert _value(rows, "gpu_gflop_per_wh") * _value(
    rows, "gpu_energy_wh"
  ) == pytest.approx(2 * _GPU_FLOPS * 1e-9 * _SPAN_S)
  # The 1 Wh ratio floor does not apply to the energy itself.
  small = _rows_of(monkeypatch, _table(_node_rows(socket_w=0.5, gpu_w=0.5)))
  assert _value(small, "cpu_energy_wh") == pytest.approx(0.5)
  assert _value(small, "gpu_energy_wh") == pytest.approx(0.5)


def test_gpu_energy_without_gpu_power_is_no_data(monkeypatch):
  rows = [r for r in _node_rows() if r[3] != "power_usage"]
  out = _rows_of(monkeypatch, _table(rows))
  assert out["gpu_energy_wh"]["value"] is None
  assert (
    out["gpu_energy_wh"]["no_data_reason"]
    == metrics._COMPLEX_NO_DATA_REASONS["gpu_energy_wh"]
  )
  assert _value(out, "cpu_energy_wh") == pytest.approx(
    2 * _SOCKET_W * _SPAN_S / 3600
  )


def test_gpu_gflop_per_wh_without_gpu_flops_is_no_data(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows(gpu_flops=False)))
  assert rows["gpu_gflop_per_wh"]["value"] is None
  assert (
    rows["gpu_gflop_per_wh"]["no_data_reason"]
    == (metrics._COMPLEX_NO_DATA_REASONS["gpu_gflop_per_wh"])
  )
  assert rows["cpu_gflop_per_wh"]["value"] is not None


def test_cpu_metrics_follow_avg_flops_not_measured(monkeypatch):
  # Monitor 3.0: no pmu_enabled_time, arm_est_flops a constant 0.
  rows = [
    (*r[:6], 0.0, 0.0, 0.0) if r[3] == "arm_est_flops" else r
    for r in _node_rows()
    if r[3] != "pmu_enabled_time"
  ]
  out = _rows_of(monkeypatch, _table(rows))
  for name in ("cpu_gflop_per_wh", "cpu_flop_peak_pct"):
    assert out[name]["value"] is None
    assert (
      out[name]["no_data_reason"] == metrics.NOT_MEASURED_BY_MONITOR_BUILD_MSG
    )


def test_peak_pct_formulas_and_scope(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows()))
  # Per node: 64 GFLOP/s of a 6400 GFLOP/s node FP64 peak.
  assert _value(rows, "cpu_flop_peak_pct") == pytest.approx(1.0)


def test_peak_pct_scope_is_one_node_on_multi_host_jobs(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows("c1") + _node_rows("c2")))
  assert _value(rows, "cpu_flop_peak_pct") == pytest.approx(1.0)
  # Two nodes: twice the energy and twice the node-seconds.
  assert _value(rows, "cpu_gflop_per_wh") == pytest.approx(
    _CPU_FLOPS * 1e-9 * 3600 / (2 * _SOCKET_W)
  )


def test_missing_roofline_peak_is_no_data_with_reason(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows(peaks=False)))
  row = rows["cpu_flop_peak_pct"]
  assert row["value"] is None
  assert row["no_data_reason"] == metrics.NO_ROOFLINE_PEAK_MSG
  assert row["no_data_codes"] == {
    "codes": {},
    "no_roofline_peak": True,
  }


def test_gpu_throttle_share_and_or_metrics(monkeypatch):
  def reasons(i, dev):
    if dev == "0":
      # Odd samples: SW power cap + HW thermal; even samples: idle only.
      return float(0x4 | 0x40) if i % 2 else 1.0
    # dev 1: a DCGM blank every third sample, HW power brake at i < 4,
    # no reason otherwise, a NULL at i == 30.
    if i == 30:
      return None
    if i % 3 == 0:
      return DCGM_FP64_BLANK
    return float(0x80) if i < 4 else 0.0

  rows = _rows_of(monkeypatch, _table(_node_rows(reasons=reasons)))
  dev0 = list(range(_MINUTES + 1))
  dev1 = [i for i in range(_MINUTES) if i % 3]
  n = len(dev0) + len(dev1)
  odd = sum(1 for i in dev0 if i % 2)
  brake = sum(1 for i in dev1 if i < 4)
  assert _value(rows, "gpu_clock_reasons_or") == float(0x4 | 0x40 | 0x80)
  assert _value(rows, "gpu_thr_sw_power_cap_pct") == pytest.approx(
    100.0 * odd / n
  )
  assert _value(rows, "gpu_thr_hw_thermal_pct") == pytest.approx(
    100.0 * odd / n
  )
  assert _value(rows, "gpu_thr_hw_power_brake_pct") == pytest.approx(
    100.0 * brake / n
  )
  assert _value(rows, "gpu_thr_hw_slowdown_pct") == 0.0
  assert _value(rows, "gpu_thr_sw_thermal_pct") == 0.0


def test_gpu_throttle_shares_and_or_share_one_validity_window(monkeypatch):
  """A non-blank garbage mask at or above 2**47 (1.5e15, or 1e20 that
  overflows int64) is not a sample of the shares, like the OR mask."""

  def reasons(i, dev):
    if dev == "1" and i % 2:
      return 1.5e15 if i % 4 == 1 else 1.0e20
    return float(0x4) if i < 4 else 0.0

  rows = _rows_of(monkeypatch, _table(_node_rows(reasons=reasons)))
  dev0 = list(range(_MINUTES + 1))
  dev1 = [i for i in range(_MINUTES + 1) if not i % 2]
  flagged = sum(1 for i in dev0 + dev1 if i < 4)
  assert _value(rows, "gpu_clock_reasons_or") == float(0x4)
  assert _value(rows, "gpu_thr_sw_power_cap_pct") == pytest.approx(
    100.0 * flagged / (len(dev0) + len(dev1))
  )
  for name in metrics._GPU_THROTTLE_FLAG_METRICS:
    assert 0.0 <= _value(rows, name) <= 100.0, name


def test_gpu_throttle_or_idle_only_is_zero(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows(reasons=lambda i, dev: 1.0)))
  assert _value(rows, "gpu_clock_reasons_or") == 0.0
  assert _value(rows, "gpu_thr_sw_power_cap_pct") == 0.0


def test_gpu_throttle_metrics_respect_gpu_affinity(monkeypatch):
  table = _table(
    _node_rows(reasons=lambda i, dev: float(0x8) if dev == "1" else 0.0),
    gpu_affinity_devs=["0"],
  )
  rows = _rows_of(monkeypatch, table)
  assert _value(rows, "gpu_clock_reasons_or") == 0.0
  assert _value(rows, "gpu_thr_hw_slowdown_pct") == 0.0


def test_gpu_throttle_metrics_without_reasons_are_no_data(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows()))
  for name in ("gpu_clock_reasons_or", *metrics._GPU_THROTTLE_FLAG_METRICS):
    assert rows[name]["value"] is None
    assert rows[name]["no_data_reason"]


def test_gpu_throttle_ignores_amd_and_intel_rows(monkeypatch):
  rows = [r for r in _node_rows() if r[2] != "nvidia_gpu"] + [
    _gauge(
      _T0 + timedelta(minutes=i),
      _HOST,
      "amd_gpu",
      "clocks_event_reasons",
      "0",
      4.0,
    )
    for i in range(3)
  ]
  out = _rows_of(monkeypatch, _table(rows))
  assert out["gpu_clock_reasons_or"]["value"] is None
  assert out["gpu_thr_sw_power_cap_pct"]["value"] is None


def test_gpu_pcie_replays_total(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows()))
  # dev 0: 2 replays per minute after the first sample; dev 1: none.
  assert _value(rows, "gpu_pcie_replays") == pytest.approx(2.0 * _MINUTES)


def test_new_metrics_without_gpu_or_power_store_reasons(monkeypatch):
  rows = [r for r in _node_rows() if r[2] in ("host_cpu_hw",)]
  out = _rows_of(monkeypatch, _table(rows))
  for name in _NEW:
    assert out[name]["value"] is None, name
    assert out[name]["no_data_reason"], name
  assert np.isfinite(_value(out, "avg_flops"))


def test_gpu_gflop_reads_the_rate_gauge_not_the_cumulative_counter(
  monkeypatch,
):
  # NVIDIA ingest turns any value at or above the DCGM blank into NULL, so
  # the cumulative gpu_flops counter (here past 2**47, as on any real GPU
  # minutes after daemon start) is never the GPU FLOP source.
  counter_only = _node_rows(gpu_flops=False) + [
    _counter(
      _T0 + timedelta(minutes=i),
      _HOST,
      "nvidia_gpu",
      "gpu_flops",
      "0",
      5.0e12,
      i,
      9.0e18,
    )
    for i in range(_MINUTES + 1)
  ]
  assert any(
    r[6] > DCGM_FP64_BLANK for r in counter_only if r[3] == "gpu_flops"
  )
  out = _rows_of(monkeypatch, _table(counter_only))
  assert out["gpu_gflop_per_wh"]["value"] is None
  # A blank gpu_flops_rate sample is dropped, the others integrate.
  rows = [
    (*r[:6], DCGM_FP64_BLANK, None, None)
    if r[3] == "gpu_flops_rate" and r[4] == "1"
    else r
    for r in _node_rows()
  ]
  out = _rows_of(monkeypatch, _table(rows))
  gpu_wh = 2 * _GPU_W * _SPAN_S / 3600
  assert _value(out, "gpu_gflop_per_wh") == pytest.approx(
    _GPU_FLOPS * 1e-9 * _SPAN_S / gpu_wh
  )


def test_new_metrics_have_spa_labels_and_metadata():
  from pathlib import Path

  from hpcperfstats.analysis.metrics.tests.job_metric_short_labels import (
    JOB_METRIC_SHORT_LABELS,
  )

  utils = (
    Path(__file__).resolve().parents[3] / "site" / "frontend" / "src" / "utils"
  )
  labels = (utils / "jobMetricDisplayLabels.ts").read_text(encoding="utf-8")
  meta = (utils / "variableMetadata.ts").read_text(encoding="utf-8")
  for name in _NEW:
    assert f'  {name}: "{JOB_METRIC_SHORT_LABELS[name]}",' in labels, name
    assert f"  {name}: {{\n    description:" in meta, name
  assert not set(_NEW) & metrics.STAFF_ONLY_JOB_METRICS


def test_node_gflop_per_wh_formula(monkeypatch):
  rows = _rows_of(monkeypatch, _table(_node_rows()))
  node_wh = (2 * _SOCKET_W + 2 * _GPU_W) * _SPAN_S / 3600
  assert _value(rows, "node_gflop_per_wh") == pytest.approx(
    (_CPU_FLOPS + 2 * _GPU_FLOPS) * 1e-9 * _SPAN_S / node_wh
  )
  assert _value(rows, "node_gflop_per_wh") * node_wh == pytest.approx(
    _value(rows, "cpu_gflop_per_wh") * 2 * _SOCKET_W * _SPAN_S / 3600
    + _value(rows, "gpu_gflop_per_wh") * 2 * _GPU_W * _SPAN_S / 3600
  )


def test_node_gflop_per_wh_below_min_energy(monkeypatch):
  # 0.8 W node over 30 min: 0.4 Wh.
  rows = _rows_of(monkeypatch, _table(_node_rows(socket_w=0.2, gpu_w=0.2)))
  assert rows["node_gflop_per_wh"]["value"] is None
  assert (
    rows["node_gflop_per_wh"]["no_data_reason"]
    == metrics.ENERGY_BELOW_MIN_FOR_RATIO_MSG
  )


def test_node_gflop_per_wh_counts_the_flop_source_it_has(monkeypatch):
  node_wh = (2 * _SOCKET_W + 2 * _GPU_W) * _SPAN_S / 3600
  rows = _rows_of(monkeypatch, _table(_node_rows(gpu_flops=False)))
  assert _value(rows, "node_gflop_per_wh") == pytest.approx(
    _CPU_FLOPS * 1e-9 * _SPAN_S / node_wh
  )
  # Monitor 3.0 CPU (not measured): the GPU GFLOP alone.
  cpu_3_0 = [
    (*r[:6], 0.0, 0.0, 0.0) if r[3] == "arm_est_flops" else r
    for r in _node_rows()
    if r[3] != "pmu_enabled_time"
  ]
  rows = _rows_of(monkeypatch, _table(cpu_3_0))
  assert _value(rows, "node_gflop_per_wh") == pytest.approx(
    2 * _GPU_FLOPS * 1e-9 * _SPAN_S / node_wh
  )


def test_node_gflop_per_wh_without_flop_source_keeps_the_cpu_reason(
  monkeypatch,
):
  cpu_3_0 = [
    (*r[:6], 0.0, 0.0, 0.0) if r[3] == "arm_est_flops" else r
    for r in _node_rows(gpu_flops=False)
    if r[3] != "pmu_enabled_time"
  ]
  rows = _rows_of(monkeypatch, _table(cpu_3_0))
  assert rows["node_gflop_per_wh"]["value"] is None
  assert (
    rows["node_gflop_per_wh"]["no_data_reason"]
    == metrics.NOT_MEASURED_BY_MONITOR_BUILD_MSG
  )
  no_cpu = [
    r
    for r in _node_rows(gpu_flops=False)
    if r[3] not in ("arm_est_flops", "pmu_enabled_time")
  ]
  rows = _rows_of(monkeypatch, _table(no_cpu))
  assert rows["node_gflop_per_wh"]["value"] is None
  assert (
    rows["node_gflop_per_wh"]["no_data_reason"]
    == (metrics._COMPLEX_NO_DATA_REASONS["node_gflop_per_wh"])
  )

"""Monitor 3.0 hard-zero CPU FLOP / INT keys are no data, not idle.

Monitor 3.0 emits ``arm_est_flops``, ``arm_int8_ops`` and ``arm_int16_ops``
in ``host_cpu_hw`` as a constant 0 it never measured; only the 3.1
direct-perf reader measures them, and only that reader publishes
``pmu_enabled_time``. A host without a positive ``pmu_enabled_time`` rate
therefore does not contribute to ``avg_flops`` (Grace family),
``avg_arm_int8_ops``, ``avg_arm_int16_ops``, ``flops_node_imbalance`` or the
Grace CPU roofline; with no such host the metric is None with a
researcher-visible reason. A 3.1 measured 0 stays a value.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from hpcperfstats.analysis.metrics.lib import metrics
from hpcperfstats.analysis.metrics.lib.columnar.roofline_series import (
  _arm_dcgm_flops_bw,
)
from hpcperfstats.analysis.metrics.lib.gen.cpu_fp_events import (
  INTEL_FP_ARITH_ALL_LANES,
)
from hpcperfstats.analysis.metrics.lib.gen.utils import utils as job_utils
from hpcperfstats.analysis.metrics.lib.sentinel_profile import SentinelConfig
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
)
from hpcperfstats.analysis.metrics.tests.test_metrics_pmu_contended import (
  _metric_rows,
)

_T0 = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
_MINUTES = 30
_GATED = ("avg_flops", "avg_arm_int8_ops", "avg_arm_int16_ops")
_REASON = (
  "Not measured by this monitor build "
  "(monitor 3.0 reports this counter as a constant 0)"
)
_GRACE_3_0 = {
  "arm_est_flops": 0.0,
  "arm_int8_ops": 0.0,
  "arm_int16_ops": 0.0,
  "instr_retired": 4.0e10,
  "arm_dram_bw_bytes": 2.0e10,
}
_GRACE_3_1 = {
  "arm_est_flops": 64.0e9,
  "arm_int8_ops": 2.0e9,
  "arm_int16_ops": 1.0e9,
  "instr_retired": 4.0e10,
  "arm_dram_bw_bytes": 2.0e10,
  "pmu_enabled_time": 72.0e9,
  "pmu_running_time": 36.0e9,
}


def _rows(host: str, rates: dict[str, float]) -> list[tuple]:
  """One ``host_cpu_hw`` row per minute and key, each at a constant rate."""
  rows = []
  for i in range(_MINUTES + 1):
    t = _T0 + timedelta(minutes=i)
    for key, rate in rates.items():
      arc = None if i == 0 else rate
      rows.append(
        (t, host, "host_cpu_hw", key, "-", 1, rate * 60 * i, arc, None)
      )
  return rows


def _table(rows):
  jt = table_from_records(rows)
  jt.sentinel_config = SentinelConfig()
  return jt


def _gated_rows(monkeypatch, *hosts: tuple[str, dict[str, float]]):
  rows = [r for host, rates in hosts for r in _rows(host, rates)]
  return _metric_rows(monkeypatch, _table(rows), set(_GATED))


def test_reason_wording_is_pinned():
  assert metrics.NOT_MEASURED_BY_MONITOR_BUILD_MSG == _REASON


def test_grace_3_0_hard_zeros_are_no_data_with_reason(monkeypatch):
  """3.0 Grace: hard-zero keys, real instr_retired, no pmu_enabled_time."""
  got = _gated_rows(monkeypatch, ("c1", _GRACE_3_0), ("c2", _GRACE_3_0))
  for name in _GATED:
    assert got[name]["value"] is None, name
    assert got[name]["no_data_reason"] == _REASON, name
    assert got[name]["no_data_codes"] == {
      "codes": {},
      "not_measured_by_monitor_build": True,
    }, name


def test_grace_3_1_values_unchanged_and_measured_zero_kept(monkeypatch):
  """3.1 Grace: real values read as before; a measured 0 stays 0.0."""
  got = _gated_rows(monkeypatch, ("c1", _GRACE_3_1))
  assert got["avg_flops"]["value"] == pytest.approx(64.0)
  assert got["avg_arm_int8_ops"]["value"] == pytest.approx(2.0)
  assert got["avg_arm_int16_ops"]["value"] == pytest.approx(1.0)
  idle = _GRACE_3_1 | {"arm_est_flops": 0.0, "arm_int8_ops": 0.0}
  got = _gated_rows(monkeypatch, ("c1", idle))
  assert got["avg_flops"]["value"] == 0.0
  assert got["avg_flops"]["no_data_reason"] is None
  assert got["avg_arm_int8_ops"]["value"] == 0.0


def test_mixed_job_averages_only_direct_perf_hosts(monkeypatch):
  """A 3.0 host next to a 3.1 host does not halve the job mean."""
  got = _gated_rows(monkeypatch, ("c1", _GRACE_3_0), ("c2", _GRACE_3_1))
  assert got["avg_flops"]["value"] == pytest.approx(64.0)
  assert got["avg_arm_int8_ops"]["value"] == pytest.approx(2.0)
  assert got["avg_arm_int16_ops"]["value"] == pytest.approx(1.0)


def test_x86_3_0_amd_without_fp_ops_retired_is_no_data(monkeypatch):
  """x86 3.0: no fp_ops_retired, hard-zero arm_* and Intel FP_ARITH keys."""
  amd = {
    "instr_retired": 4.0e10,
    "ls_dispatch": 1.0e10,
    "arm_est_flops": 0.0,
    "arm_int8_ops": 0.0,
    **{ev: 0.0 for ev, _w in INTEL_FP_ARITH_ALL_LANES},
  }
  got = _gated_rows(monkeypatch, ("v1", amd))
  assert got["avg_flops"]["value"] is None
  assert got["avg_flops"]["no_data_reason"] == _REASON


def test_flops_node_imbalance_3_0_is_not_all_hosts_zero():
  """3.0 hosts read no FLOPs: no data, not 'all hosts read zero'."""
  rows = _rows("c1", _GRACE_3_0) + _rows("c2", _GRACE_3_0)
  value, _typ, _units = metrics.flops_node_imbalance().compute_metric(
    job_utils(_table(rows).metrics_view())
  )
  assert value is None


def test_flops_node_imbalance_3_1_compares_measured_hosts():
  rows = _rows("c1", _GRACE_3_1) + _rows("c2", _GRACE_3_1)
  value, typ, _units = metrics.flops_node_imbalance().compute_metric(
    job_utils(_table(rows).metrics_view())
  )
  assert (value, typ) == (0.0, "host_cpu_hw")


def test_grace_cpu_roofline_skips_3_0_and_keeps_3_1():
  flops, bw = _arm_dcgm_flops_bw(_table(_rows("c1", _GRACE_3_0)), [])
  assert flops is None and bw is None
  flops, bw = _arm_dcgm_flops_bw(_table(_rows("c1", _GRACE_3_1)), [])
  assert flops is not None and not flops.empty
  assert bw is not None and not bw.empty


def test_legacy_cpu_counter_metrics_flops_keep_their_value(monkeypatch):
  """Legacy ``cpu_counter_metrics`` ARM_EST_FLOPS rows (pre-3.0 backend)
  carry no ``pmu_enabled_time`` and keep their value: the gate covers
  canonical ``host_cpu_hw`` rows only."""
  rows = [
    (t, h, "cpu_counter_metrics", "ARM_EST_FLOPS", *rest)
    for (t, h, _typ, _ev, *rest) in _rows("c1", {"arm_est_flops": 6.0e9})
  ]
  got = _metric_rows(monkeypatch, _table(rows), {"avg_flops"})["avg_flops"]
  assert got["value"] == pytest.approx(6.0)
  assert got["no_data_reason"] is None
  jt = _table(rows)
  value, typ, _units = metrics.flops_node_imbalance().compute_metric(
    job_utils(jt.metrics_view())
  )
  assert (value, typ) == (0.0, "cpu_counter_metrics")


def test_not_measured_by_monitor_build_reason_is_shown_to_researcher_and_staff(
  monkeypatch,
):
  """The reason reaches researchers and staff with the exact text."""
  from hpcperfstats.analysis.metrics.lib.sentinel_reasons import (
    researcher_visible,
  )

  row = _gated_rows(monkeypatch, ("c1", _GRACE_3_0))["avg_flops"]
  assert researcher_visible(row["no_data_codes"])
  for is_staff in (False, True):
    (shown,) = metrics.filter_staff_only_job_metrics([row], is_staff)
    assert shown["no_data_reason"] == _REASON, is_staff

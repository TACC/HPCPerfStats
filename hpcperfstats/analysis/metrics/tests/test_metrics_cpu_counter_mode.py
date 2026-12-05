"""x86 ``cpu_counter_mode`` fit / full rows in the job metrics and plots.

In ``fit`` mode the monitor opens only the events that fit the free
hardware counters: ``fp_ops_retired`` is the total FLOP rate on Intel and
AMD, and the precision keys (Intel per-width ``fp_arith_inst_retired_*``,
Zen5 ``amd_fp_dp_ops``) store the DISABLED sentinel (-12). ``full`` keeps
every key. Old rows (no -12, no Intel ``fp_ops_retired``) keep today's
values.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

from hpcperfstats.analysis.metrics.lib import metrics
from hpcperfstats.analysis.metrics.lib.columnar.roofline_series import (
  cpu_roofline_points,
)
from hpcperfstats.analysis.metrics.lib.columnar.summary_series import (
  build_summary_series,
)
from hpcperfstats.analysis.metrics.lib.gen.cpu_fp_events import (
  INTEL_FP_ARITH_DOUBLE_LANES,
  INTEL_FP_ARITH_SINGLE_LANES,
)
from hpcperfstats.analysis.metrics.lib.sentinel_reasons import (
  DISABLED_REASON,
  DISABLED_STAFF_NOTE,
)
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
)

_T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
_NOT_PRESENT = -2
_DISABLED = -12
_INTEL_KEYS = tuple(
  ev for ev, _ in INTEL_FP_ARITH_DOUBLE_LANES + INTEL_FP_ARITH_SINGLE_LANES
)
_PRECISION = (
  "avg_flops64b",
  "avg_flops32b",
  "avg_fp64_instr",
  "avg_fp32_instr",
)
_FLOP_METRICS = ("avg_flops", *_PRECISION)
_PMU = {
  "pmu_enabled_time": 9.0e9,
  "pmu_running_time": 7.0e9,
  "pmu_solo_running_time": 7.0e9,
}
# Keys monitor 3.1 emitted and the fit / full release no longer does.
_RETIRED_KEYS = {
  "mem_load_uops_retired_l1_hit": 1.0e9,
  "mem_load_uops_retired_l2_hit": 1.0e8,
  "mem_load_uops_retired_llc_hit": 1.0e7,
  "l1d_replacement": 1.0e8,
  "retired_branch_instr": 1.0e9,
  "retired_misp_branch_instr": 1.0e6,
  "ls_dispatch": 1.0e9,
}


def _records(rates, typ="host_cpu_hw", host="c1", minutes=15, switch=None):
  """One sample per minute; an int rate is that sentinel code.

  ``switch`` maps an event to ``(minute, code)``: from that minute on the
  event stores the code (a mid-job mode switch).
  """
  rows = []
  for i in range(minutes + 1):
    t = _T0 + timedelta(minutes=i)
    for event, rate in rates.items():
      code = rate if isinstance(rate, int) else None
      if switch and event in switch and i >= switch[event][0]:
        code = switch[event][1]
      if code is not None:
        rows.append((t, host, typ, event, "-", float(code), None, None))
      else:
        rows.append((t, host, typ, event, "-", rate * 60.0 * i, rate, None))
  return rows


def _metric_rows(monkeypatch, table, names):
  """Run ``compute_metrics`` on ``table`` for the simple metrics ``names``."""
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
    n: spec for n, spec in m.simple_metrics_list.items() if n in names
  }
  m.complex_metrics_list = []
  job = SimpleNamespace(
    jid="fitmode1",
    telemetry_first_time=None,
    telemetry_last_time=None,
    host_data_schema_json=None,
  )
  out = m.compute_metrics(job)
  return {r["metric"]: r for r in out["rows"] if r["metric"] in names}


def _intel(lanes, total=_NOT_PRESENT, pmu=True, **extra):
  """Intel host_cpu_hw rates: ``lanes`` per width key, AMD DP NOT_PRESENT."""
  rates = dict.fromkeys(_INTEL_KEYS, lanes)
  rates.update(fp_ops_retired=total, amd_fp_dp_ops=_NOT_PRESENT, **extra)
  if pmu:
    rates.update(_PMU)
  return rates


def _amd(total, dp, **extra):
  """AMD host_cpu_hw rates: Intel FP_ARITH keys NOT_PRESENT."""
  rates = dict.fromkeys(_INTEL_KEYS, _NOT_PRESENT)
  rates.update(_PMU, fp_ops_retired=total, amd_fp_dp_ops=dp, **extra)
  return rates


def _spr_imc(dram=1.0e9):
  """SPR IMC DDR CAS rows."""
  return _records(
    {"dram_cas_reads": dram, "dram_cas_writes": 0.0},
    typ="intel_x86_uncore_imc_spr",
  )


def _assert_not_collected(row, k, n):
  """The -12 reason alone, with the staff note and ``k/n`` hosts."""
  assert row["value"] is None
  assert row["no_data_reason"] == (
    f"{DISABLED_REASON}{DISABLED_STAFF_NOTE}: {k}/{n} hosts not collected"
  )
  assert row["no_data_codes"] == {"codes": {"-12": k}}


def test_intel_fit_total_flops_and_precision_not_collected(monkeypatch):
  """Intel fit: avg_flops = fp_ops_retired; every precision metric -12."""
  rows = _metric_rows(
    monkeypatch,
    table_from_records(_records(_intel(_DISABLED, total=44.0e9))),
    set(_FLOP_METRICS),
  )

  assert rows["avg_flops"]["value"] == pytest.approx(44.0)
  assert rows["avg_flops"]["no_data_reason"] is None
  for name in _PRECISION:
    _assert_not_collected(rows[name], 1, 1)


def test_intel_full_fp_ops_retired_matches_lane_sum(monkeypatch):
  """Intel full: the weighted total equals the lane sum; precision kept."""
  rows = _metric_rows(
    monkeypatch,
    table_from_records(_records(_intel(1.0e9, total=44.0e9))),
    set(_FLOP_METRICS),
  )

  expected = {
    "avg_flops": 44.0,
    "avg_flops64b": 15.0,
    "avg_flops32b": 29.0,
    "avg_fp64_instr": 4.0,
    "avg_fp32_instr": 4.0,
  }
  for name, value in expected.items():
    assert rows[name]["value"] == pytest.approx(value), name
    assert rows[name]["no_data_reason"] is None, name


def test_intel_fit_idle_job_is_measured_zero(monkeypatch):
  """An idle fit job stores 0 FLOP/s (zero_ok), not a gap."""
  rows = _metric_rows(
    monkeypatch,
    table_from_records(_records(_intel(_DISABLED, total=0.0))),
    {"avg_flops"},
  )

  assert rows["avg_flops"]["value"] == 0.0


def test_zen5_fit_total_flops_and_no_precision_split(monkeypatch):
  """Zen5 fit: only amd_fp_dp_ops is -12; avg_flops unchanged."""
  rows = _metric_rows(
    monkeypatch,
    table_from_records(_records(_amd(3.0e12, _DISABLED))),
    set(_FLOP_METRICS),
  )

  assert rows["avg_flops"]["value"] == pytest.approx(3000.0)
  for name in _PRECISION:
    _assert_not_collected(rows[name], 1, 1)


def test_mixed_fit_and_full_hosts_give_no_precision_value(monkeypatch):
  """One fit host: precision None with k/N, never the full host's mean."""
  table = table_from_records(
    _records(_amd(3.0e12, 1.0e12), host="c1")
    + _records(_amd(3.0e12, _DISABLED), host="c2")
  )
  rows = _metric_rows(monkeypatch, table, set(_FLOP_METRICS))

  assert rows["avg_flops"]["value"] == pytest.approx(3000.0)
  for name in _PRECISION:
    _assert_not_collected(rows[name], 1, 2)


def test_mode_switch_mid_job_is_not_filled_or_transient(monkeypatch):
  """full -> fit on one host: no interpolation, no transient note."""
  table = table_from_records(
    _records(_amd(3.0e12, 1.0e12), switch={"amd_fp_dp_ops": (8, _DISABLED)})
  )
  rows = _metric_rows(monkeypatch, table, set(_PRECISION))

  for name in _PRECISION:
    _assert_not_collected(rows[name], 1, 1)
    assert "transient" not in rows[name]["no_data_reason"]
    assert "filled" not in rows[name]["no_data_reason"]


def test_researcher_sees_disabled_reason_without_staff_note(monkeypatch):
  """Audience split: -12 is researcher-visible, the mode note is staff."""
  rows = _metric_rows(
    monkeypatch,
    table_from_records(_records(_amd(3.0e12, _DISABLED))),
    {"avg_fp64_instr"},
  )
  row = rows["avg_fp64_instr"]

  researcher = metrics.filter_staff_only_job_metrics([row], False)[0]
  staff = metrics.filter_staff_only_job_metrics([row], True)[0]

  assert researcher["no_data_reason"] == (
    f"{DISABLED_REASON}: 1/1 hosts not collected"
  )
  assert DISABLED_STAFF_NOTE in staff["no_data_reason"]


def test_precision_reason_scope_reads_host_cpu_hw_runs(monkeypatch):
  """avg_flops64b / 32b explain themselves from host_cpu_hw side runs."""
  from hpcperfstats.analysis.metrics.lib.sentinel_reasons import SentinelRun

  table = table_from_records(_records(_amd(3.0e12, _NOT_PRESENT)))
  run = SentinelRun("c1", "host_cpu_hw", "", "amd_fp_dp_ops", -2, 0, 1, 1, 1)
  monkeypatch.setattr(table, "sentinel_runs", lambda: [run])
  rows = _metric_rows(monkeypatch, table, {"avg_flops64b"})

  assert rows["avg_flops64b"]["no_data_codes"]["codes"] == {"-2": 1}


def test_intel_fit_roofline_reads_fp_ops_retired():
  """Intel roofline from a positive fp_ops_retired with IMC bandwidth."""
  table = table_from_records(
    _records(_intel(_DISABLED, total=44.0e9)) + _spr_imc()
  )

  points, reason = cpu_roofline_points(table)

  assert reason is None
  assert np.allclose(points.flops_gf, 44.0)


def test_mixed_old_and_current_intel_hosts_read_current_total_only(
  monkeypatch,
):
  """V6: older lane-only hosts beside fp_ops_retired hosts add nothing.

  c1 is an older Intel host (lanes only, no fp_ops_retired key: lane sum
  44 GF); c2 is current (fp_ops_retired 10 GF). Roofline and avg_flops are
  c2's total alone, never c1's lane sum or a mix of the two.
  """
  old = _intel(1.0e9)
  del old["fp_ops_retired"]
  current = _intel(1.0e9, total=10.0e9)

  def table():
    rows = _records(old, host="c1") + _records(current, host="c2")
    for host in ("c1", "c2"):
      rows += [(r[0], host, *r[2:]) for r in _spr_imc()]
    return table_from_records(rows)

  points, reason = cpu_roofline_points(table())
  row = _metric_rows(monkeypatch, table(), {"avg_flops"})["avg_flops"]

  assert reason is None
  assert {points.hosts[h] for h in points.host_id} == {"c2"}
  assert np.allclose(points.flops_gf, 10.0)
  assert row["value"] == pytest.approx(10.0)
  assert row["no_data_reason"] is None


def test_intel_zero_fp_ops_retired_keeps_lane_roofline():
  """A zero fp_ops_retired never beats a positive lane sum."""
  table = table_from_records(_records(_intel(1.0e9, total=0.0)) + _spr_imc())

  points, _reason = cpu_roofline_points(table)

  assert np.allclose(points.flops_gf, 44.0)


def test_summary_cpu_flops_column_and_flops32b_needs_dp():
  """cpu_flops on every x86 class; flops32b only with a real DP key."""
  intel_fit = build_summary_series(
    table_from_records(_records(_intel(_DISABLED, total=44.0e9)))
  ).frame
  assert np.allclose(intel_fit.columns["cpu_flops"], 44.0)
  assert "flops32b" not in intel_fit.columns
  assert "amd_flops" not in intel_fit.columns

  zen3 = build_summary_series(
    table_from_records(_records(_amd(2.0e12, _NOT_PRESENT)))
  ).frame
  assert np.allclose(zen3.columns["cpu_flops"], 2000.0)
  assert "flops32b" not in zen3.columns

  zen5_fit = build_summary_series(
    table_from_records(_records(_amd(2.0e12, _DISABLED)))
  ).frame
  assert "flops32b" not in zen5_fit.columns

  zen5 = build_summary_series(
    table_from_records(_records(_amd(3.0e12, 1.0e12)))
  ).frame
  assert np.allclose(zen5.columns["flops32b"], 2000.0)


def test_old_intel_rows_keep_todays_values(monkeypatch):
  """Backward compat: 3.1 Intel rows (lanes, -2 total, retired keys)."""
  old = _records(_intel(1.0e9, **_RETIRED_KEYS))
  rows = _metric_rows(monkeypatch, table_from_records(old), set(_FLOP_METRICS))
  expected = {
    "avg_flops": 44.0,
    "avg_flops64b": 15.0,
    "avg_flops32b": 29.0,
    "avg_fp64_instr": 4.0,
    "avg_fp32_instr": 4.0,
  }
  for name, value in expected.items():
    assert rows[name]["value"] == pytest.approx(value), name
    assert rows[name]["no_data_reason"] is None, name
  points, _reason = cpu_roofline_points(table_from_records(old + _spr_imc()))
  assert np.allclose(points.flops_gf, 44.0)


def test_old_intel_rows_without_any_fp_ops_retired_key(monkeypatch):
  """Backward compat: pre-3.1 key sets carry no fp_ops_retired at all."""
  rates = _intel(1.0e9)
  del rates["fp_ops_retired"]
  rows = _metric_rows(
    monkeypatch, table_from_records(_records(rates)), {"avg_flops"}
  )

  assert rows["avg_flops"]["value"] == pytest.approx(44.0)


@pytest.mark.parametrize("dp", [_NOT_PRESENT, 1.0e12])
def test_old_amd_rows_keep_todays_values(monkeypatch, dp):
  """Backward compat: Zen3 / Zen4 (-2 DP) and Zen5 rows with retired keys."""
  rows = _metric_rows(
    monkeypatch,
    table_from_records(_records(_amd(3.0e12, dp, **_RETIRED_KEYS))),
    set(_FLOP_METRICS),
  )

  assert rows["avg_flops"]["value"] == pytest.approx(3000.0)
  if dp == _NOT_PRESENT:
    for name in _PRECISION:
      assert rows[name]["value"] is None, name
      assert DISABLED_REASON not in (rows[name]["no_data_reason"] or "")
  else:
    assert rows["avg_flops64b"]["value"] == pytest.approx(1000.0)
    assert rows["avg_flops32b"]["value"] == pytest.approx(2000.0)


def test_retired_host_cpu_hw_keys_listed_without_legacy_decode():
  """The 7 retired keys are type-scoped retirements, never the flat list."""
  from hpcperfstats.dbload.lib.monitor_naming.load_map import (
    load_monitor_rename_map,
  )
  from hpcperfstats.dbload.lib.monitor_naming.resolve import (
    schema_needs_legacy_hardware_decode,
  )

  data = load_monitor_rename_map()
  assert set(data["removed_legacy_events"]["host_cpu_hw"]) == set(_RETIRED_KEYS)
  assert not set(_RETIRED_KEYS) & set(data["removed_legacy"])
  assert not schema_needs_legacy_hardware_decode(
    "host_cpu_hw", [f"{k},E,W=48" for k in (*_RETIRED_KEYS, *_INTEL_KEYS)]
  )

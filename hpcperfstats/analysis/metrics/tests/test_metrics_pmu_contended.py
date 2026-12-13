"""PMU_CONTENDED (-13) and Grace ``cpu_counter_mode reduced`` in the job metrics.

In ``reduced`` mode the monitor publishes ``fp_ops_retired`` (x86) and
``arm_est_flops`` (Grace) as PMU_CONTENDED on each CPU whose FLOP counters
another program holds. The consumer reads it as a transient gap: never
bridged, never static, never the DISABLED rule, and a host interval with any
contended CPU of the job is missing from the job's FLOP total, never a sum
of the other CPUs scaled up. Grace ``reduced`` stores DISABLED (-12) for the
five precision / int keys, which then read "not collected" like the x86
precision keys.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

from hpcperfstats.analysis.metrics.lib import metrics
from hpcperfstats.analysis.metrics.lib.columnar.type_detail_series import (
  build_type_detail_series,
)
from hpcperfstats.analysis.metrics.lib.gen.cpu_fp_events import (
  INTEL_FP_ARITH_ALL_LANES,
)
from hpcperfstats.analysis.metrics.lib.gen.utils import utils as job_utils
from hpcperfstats.analysis.metrics.lib.sentinel_profile import SentinelConfig
from hpcperfstats.analysis.metrics.lib.sentinel_reasons import (
  DISABLED_REASON,
  DISABLED_STAFF_NOTE,
  SentinelRun,
  format_histogram_reason,
  researcher_reason,
  researcher_visible,
)
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
  to_time_us,
)
from hpcperfstats.lib import monitor_sentinel as ms

_T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
_MINUTES = 30
_RATE = 64.0e9
_CONTENDED = -13
_DISABLED = -12
# Monitor 3.1 direct-perf rows carry the PMU enabled-time lifetime; the
# Grace FLOP / INT keys count only on such hosts.
_PMU_ENABLED = {"pmu_enabled_time": 72.0e9}
_CONTENDED_REASON = (
  "host_cpu_hw: PMU counters taken by another program (1/1 hosts)"
)
_GRACE_PRECISION = (
  "avg_fp64_instr",
  "avg_fp32_instr",
  "avg_fp16_instr",
  "avg_arm_int8_ops",
  "avg_arm_int16_ops",
)
_GRACE_DISABLED_KEYS = (
  "arm_fp_dp_spec",
  "arm_fp_sp_spec",
  "arm_fp_hp_spec",
  "arm_int8_ops",
  "arm_int16_ops",
)


def _t(minute: int) -> datetime:
  return _T0 + timedelta(minutes=minute)


def _flop_rows(
  *,
  event: str = "fp_ops_retired",
  host: str = "c1",
  dev: str = "-",
  owned: int = 1,
  codes: dict[int, int] | None = None,
  stored: dict[int, float] | None = None,
  extra: dict[str, float | int] | None = None,
) -> list[tuple]:
  """One collapsed ``host_cpu_hw`` row per minute.

  ``codes`` maps a minute to a sentinel the whole collapsed row carries (every
  CPU contended); ``stored`` maps a minute to the arc a partial collapse kept
  (the readable CPUs only). The row after a sentinel row has no arc (chain
  break). ``extra`` adds keys at a constant rate or as a constant code.
  """
  codes, stored, extra = codes or {}, stored or {}, extra or {}
  rows = []
  broken = False
  for i in range(_MINUTES + 1):
    t = _t(i)
    if i in codes:
      rows.append(
        (t, host, "host_cpu_hw", event, dev, owned, codes[i], None, None)
      )
      broken = True
    else:
      arc = None if i == 0 or broken else stored.get(i, _RATE)
      broken = False
      rows.append(
        (t, host, "host_cpu_hw", event, dev, owned, _RATE * 60 * i, arc, None)
      )
    for key, rate in extra.items():
      if isinstance(rate, int):
        rows.append(
          (t, host, "host_cpu_hw", key, dev, owned, float(rate), None, None)
        )
      else:
        rows.append(
          (t, host, "host_cpu_hw", key, dev, owned, rate * 60 * i, rate, None)
        )
  return rows


def _run(
  minutes: tuple[int, int],
  *,
  dev: str = "",
  n: int = 1,
  total: int = 64,
  event: str = "fp_ops_retired",
  host: str = "c1",
) -> SentinelRun:
  """A PMU_CONTENDED side run over ``minutes`` (inclusive)."""
  return SentinelRun(
    host,
    "host_cpu_hw",
    dev,
    event,
    _CONTENDED,
    to_time_us(_t(minutes[0])),
    to_time_us(_t(minutes[1])),
    n,
    total,
  )


def _table(rows, *, runs=(), shared=False, jid="1"):
  jt = table_from_records(
    rows, sentinel_runs=list(runs), shared=shared, jid=jid
  )
  jt.sentinel_config = SentinelConfig()
  return jt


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
    jid=table.jid,
    telemetry_first_time=None,
    telemetry_last_time=None,
    host_data_schema_json=None,
  )
  out = m.compute_metrics(job)
  return {r["metric"]: r for r in out["rows"] if r["metric"] in names}


def _fold(jt, event="fp_ops_retired"):
  jt.sentinel_sink.clear()
  value = jt.job_arc_value("host_cpu_hw", [event], 1e-9, host_aggregate="sum")
  return value, list(jt.sentinel_sink)


def test_catalog_code_13_is_transient_unbridged_and_staff_only():
  """Catalog v3 added PMU_CONTENDED (current catalog v4): transient, never
  bridged, staff-only."""
  entry = ms.lookup(ms.PMU_CONTENDED_CODE)
  assert ms.CATALOG_VERSION == 4
  assert (entry.code, entry.slug, entry.kind, entry.bridge) == (
    -13,
    "PMU_CONTENDED",
    "transient",
    False,
  )
  assert entry.description == "PMU counters taken by another program"
  assert ms.PMU_CONTENDED_CODE not in ms.RESEARCHER_VISIBLE_CODES
  assert {c for c, e in ms.CATALOG.items() if e.bridge} == {
    -1,
    -3,
    -7,
    -8,
    -9,
    -14,
  }


def test_contended_samples_are_transient_gaps_never_disabled():
  """Whole-host -13 rows are gap samples: the value stays, no None fold."""
  jt = _table(_flop_rows(codes={10: _CONTENDED, 11: _CONTENDED}))
  value, sink = _fold(jt)
  assert value == pytest.approx(_RATE * 1e-9)
  assert sink[0].disabled == {} and sink[0].none_reason is None
  assert sink[0].transient_codes == {_CONTENDED: 3}


def test_partial_contended_run_is_a_gap_never_a_scaled_sum():
  """One contended CPU of 64 makes the sample (and the next) missing.

  The readable CPUs kept a small arc while the contended CPU did the work;
  scaling it by 64/63 would put a dip into the FLOP total.
  """
  low = 10.0e9
  rows = _flop_rows(stored={14: low, 15: low})
  jt = _table(rows, runs=[_run((14, 14))])
  value, sink = _fold(jt)
  assert value == pytest.approx(_RATE * 1e-9)
  assert sink[0].partial_devices == {}
  assert sink[0].transient_codes == {_CONTENDED: 2}


def test_other_partial_codes_keep_the_scaled_sum():
  """Non-contended partial runs keep today's N / (N - U) scaling."""
  stored = _RATE * 61 / 64
  rows = _flop_rows(stored={14: stored})
  run = _run((14, 14), n=3)._replace(code=-3)
  value, sink = _fold(_table(rows, runs=[run]))
  assert value == pytest.approx(_RATE * 1e-9)
  assert sink[0].partial_devices == {-3: [3, 64]}


def test_shared_node_contended_run_of_another_job_is_ignored():
  """A -13 run on another job's j: series never drops this job's sample."""
  low = 10.0e9
  rows = _flop_rows(dev="j:7", stored={14: low})
  jt = _table(rows, runs=[_run((14, 14), dev="j:8")], shared=True, jid="7")
  value, sink = _fold(jt)
  assert value < _RATE * 1e-9
  assert all(q.transient_codes == {} and q.partial_devices == {} for q in sink)


def test_shared_node_contended_run_of_this_job_applies():
  """The job's own j:<jid> run makes its sample a gap."""
  low = 10.0e9
  rows = _flop_rows(dev="j:7", stored={14: low, 15: low})
  jt = _table(rows, runs=[_run((14, 14), dev="j:7")], shared=True, jid="7")
  value, sink = _fold(jt)
  assert value == pytest.approx(_RATE * 1e-9)
  assert sink[0].transient_codes == {_CONTENDED: 2}


def test_permanently_contended_host_reason_names_the_code(monkeypatch):
  """Every sample -13 (GB200 nvidia-powerd): no value, -13 staff reason."""
  rows = _flop_rows(codes=dict.fromkeys(range(_MINUTES + 1), _CONTENDED))
  run = _run((0, _MINUTES), n=64)
  table = _table(rows, runs=[run])
  row = _metric_rows(monkeypatch, table, {"avg_flops"})["avg_flops"]
  assert row["value"] is None
  assert row["no_data_reason"] == _CONTENDED_REASON
  assert row["no_data_codes"]["codes"] == {"-13": 1}
  assert not researcher_visible(row["no_data_codes"])


def test_contended_histogram_reason_text():
  """The -13 reason is the catalog description per host count."""
  assert format_histogram_reason("host_cpu_hw", {-13: {"a"}}, 4) == (
    "host_cpu_hw: PMU counters taken by another program (1/4 hosts)"
  )


def test_grace_reduced_flops_measured_precision_not_collected(monkeypatch):
  """Grace reduced: arm_est_flops is the total, the five keys are -12."""
  extra = dict.fromkeys(_GRACE_DISABLED_KEYS, _DISABLED) | _PMU_ENABLED
  rows = _flop_rows(event="arm_est_flops", extra=extra)
  names = {"avg_flops", *_GRACE_PRECISION}
  got = _metric_rows(monkeypatch, _table(rows), names)
  assert got["avg_flops"]["value"] == pytest.approx(_RATE * 1e-9)
  for name in _GRACE_PRECISION:
    row = got[name]
    assert row["value"] is None, name
    assert row["no_data_reason"] == (
      f"{DISABLED_REASON}{DISABLED_STAFF_NOTE}: 1/1 hosts not collected"
    ), name
    assert row["no_data_codes"] == {"codes": {"-12": 1}}, name


def test_grace_contended_arm_est_flops_is_a_gap(monkeypatch):
  """A partial -13 run on arm_est_flops is a gap like on x86."""
  low = 10.0e9
  rows = _flop_rows(
    event="arm_est_flops", stored={14: low, 15: low}, extra=_PMU_ENABLED
  )
  run = _run((14, 14), event="arm_est_flops", total=72)
  got = _metric_rows(monkeypatch, _table(rows, runs=[run]), {"avg_flops"})
  assert got["avg_flops"]["value"] == pytest.approx(_RATE * 1e-9)


def test_staff_note_names_reduced_and_researchers_never_see_it():
  """The staff note says reduced; archived fit notes are stripped too."""
  assert DISABLED_STAFF_NOTE == " (cpu_counter_mode reduced)"
  for note in (DISABLED_STAFF_NOTE, " (cpu_counter_mode fit)"):
    stored = f"{DISABLED_REASON}{note}: 1/2 hosts not collected"
    assert researcher_reason(stored) == (
      f"{DISABLED_REASON}: 1/2 hosts not collected"
    )


def _summed(jt, *, col="arc", fill=False):
  """``{minute: sum}`` of the Summary per-sample FLOP sum."""
  agg = jt.get_aggregate("host_cpu_hw", col, ["fp_ops_retired"], fill=fill)
  t0 = to_time_us(_T0)
  return {
    int((t - t0) // 60_000_000): v
    for t, v in zip(agg.time_us.tolist(), agg.sum_val.tolist(), strict=True)
  }


def test_summary_sum_gaps_contended_sample_and_the_next():
  """A partial -13 run is a gap in the per-sample sum (decision 31a).

  The readable CPUs' arc at minute 14 (the run) and 15 (the chain break
  after it) never enters the plot; with fill the interior gap is
  interpolated from the measured neighbours.
  """
  low = 10.0e9
  rows = _flop_rows(stored={14: low, 15: low})
  jt = _table(rows, runs=[_run((14, 14))])
  peaks = _summed(jt)
  assert 14 not in peaks and 15 not in peaks
  assert peaks[13] == pytest.approx(_RATE)
  assert peaks[16] == pytest.approx(_RATE)
  filled = _summed(jt, fill=True)
  assert filled[14] == pytest.approx(_RATE)
  assert filled[15] == pytest.approx(_RATE)


def test_summary_value_sum_gaps_only_the_contended_sample():
  """A ``value`` sum gaps the run sample; the next sample keeps its value."""
  rows = _flop_rows(stored={14: 10.0e9})
  jt = _table(rows, runs=[_run((14, 14))])
  got = _summed(jt, col="value")
  assert 14 not in got and 15 in got


def test_summary_sum_keeps_other_partial_codes_as_stored():
  """Non-contended partial runs leave the per-sample sum unscaled."""
  stored = _RATE * 61 / 64
  rows = _flop_rows(stored={14: stored})
  run = _run((14, 14), n=3)._replace(code=-3)
  got = _summed(_table(rows, runs=[run]))
  assert got[14] == pytest.approx(stored)
  assert got[15] == pytest.approx(_RATE)


def test_summary_sum_ignores_another_jobs_contended_run():
  """A -13 run on another job's j: series leaves this job's sum alone."""
  low = 10.0e9
  rows = _flop_rows(dev="j:7", stored={14: low})
  jt = _table(rows, runs=[_run((14, 14), dev="j:8")], shared=True, jid="7")
  assert _summed(jt)[14] == pytest.approx(low)


def test_type_detail_never_plots_the_contended_dip():
  """Type Detail gaps (then fills) the samples of a -13 run."""
  low = 10.0e9
  rows = _flop_rows(stored={14: low, 15: low})
  jt = _table(rows, runs=[_run((14, 14))])
  series = build_type_detail_series(
    jt, "host_cpu_hw", [("fp_ops_retired", "")], type_list=["host_cpu_hw"]
  )
  vals = series.frame.columns["fp_ops_retired"]
  assert float(np.nanmin(vals[1:])) == pytest.approx(_RATE)


def test_x86_reduced_contended_flops_reason_beats_disabled_lanes(
  monkeypatch,
):
  """-13 made avg_flops None, so the -13 reason is stored (decision 31b).

  On an Intel ``reduced`` host the precision lanes are DISABLED (-12) by
  configuration; that text must not stand for a contended FLOP total.
  """
  extra = {
    **dict.fromkeys((ev for ev, _l in INTEL_FP_ARITH_ALL_LANES), _DISABLED),
    "pmu_enabled_time": 1.0e9,
  }
  rows = _flop_rows(
    codes=dict.fromkeys(range(_MINUTES + 1), _CONTENDED), extra=extra
  )
  table = _table(rows, runs=[_run((0, _MINUTES), n=64)])
  row = _metric_rows(monkeypatch, table, {"avg_flops"})["avg_flops"]
  assert row["value"] is None
  assert row["no_data_reason"] == _CONTENDED_REASON
  assert row["no_data_codes"] == {"codes": {"-13": 1}}


def test_grace_contended_flops_reason_names_host_cpu_hw(monkeypatch):
  """The Grace -13 reason names host_cpu_hw, never amd_x86_pmc (31b)."""
  rows = _flop_rows(
    event="arm_est_flops",
    codes=dict.fromkeys(range(_MINUTES + 1), _CONTENDED),
    extra=dict.fromkeys(_GRACE_DISABLED_KEYS, _DISABLED) | _PMU_ENABLED,
  )
  run = _run((0, _MINUTES), event="arm_est_flops", n=72, total=72)
  table = _table(rows, runs=[run])
  row = _metric_rows(monkeypatch, table, {"avg_flops"})["avg_flops"]
  assert row["value"] is None
  assert row["no_data_reason"] == _CONTENDED_REASON
  assert row["no_data_codes"] == {"codes": {"-13": 1}}


def _flops_imbalance(jt):
  """``flops_node_imbalance`` of ``jt`` through its metrics view."""
  return metrics.flops_node_imbalance().compute_metric(
    job_utils(jt.metrics_view())
  )


def test_flops_node_imbalance_drops_contended_samples():
  """A host's -13 sample and the next leave the imbalance comparison.

  c2's readable CPUs kept a low arc at minutes 14 (the run) and 15 (the
  chain break after it) while both hosts did the same work; comparing that
  dip with c1 would flag the job imbalanced on a contended node.
  """
  low = 10.0e9
  rows = _flop_rows(host="c1") + _flop_rows(
    host="c2", stored={14: low, 15: low}
  )
  jt = _table(rows, runs=[_run((14, 14), host="c2")])
  assert _flops_imbalance(jt) == (0.0, "host_cpu_hw", "%")


def test_flops_node_imbalance_without_contended_runs_is_unchanged():
  """A real dip, or a non-contended partial run, still counts."""
  low = 10.0e9
  rows = _flop_rows(host="c1") + _flop_rows(
    host="c2", stored={14: low, 15: low}
  )
  plain, _typ, _units = _flops_imbalance(_table(rows))
  other = _run((14, 14), host="c2", n=3)._replace(code=-3)
  shared = _run((14, 14), host="c2", dev="j:8")
  assert plain == pytest.approx(100 * 2 * (_RATE - low) / _RATE / _MINUTES)
  for runs in ([other], [shared]):
    assert _flops_imbalance(_table(rows, runs=runs))[0] == plain

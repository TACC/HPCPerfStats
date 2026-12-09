"""AMD DF beat keys count 64-byte DRAM beats, not bytes.

The monitor's ``amd_x86_uncore_df_{rome,milan,genoa,turin}`` keys hold DF
data beats (UMC CAS counts on LIKWID Turin) in every monitor era: neither
the LIKWID collectors nor the x86perf reader scale them. Older monitors
emit one ``df`` row with ``dram_chan0_bytes`` .. ``dram_chan3_bytes``; the
current monitor emits one ``chan<N>`` row per DRAM channel with
``dram_data_beats`` (Zen2 / Zen3) or ``dram_read_beats`` /
``dram_write_beats`` (Zen4 / Zen5), sentinel values on the keys a row does
not carry. AMD memory bandwidth (``avg_mbw``, the roofline bandwidth points
and the Summary ``amd_mbw`` series) sums every beat key over every row and
multiplies by ``AMD_DF_BYTES_PER_BEAT``. The historical ``MBW_CHANNEL_*``
path keeps its own factor (2 / GiB). Genoa / Turin rows count amd_umc CAS
(Turin up to 24 rows), summed the same way. A type whose event set does not
fit its counters is DISABLED on every key: no bandwidth value anywhere, with
the AMD DF reason and the amd_df ``perf_event_mux_interval_ms`` staff note.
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
from hpcperfstats.analysis.metrics.lib.sentinel_reasons import (
  AMD_DF_DISABLED_REASON,
  AMD_DF_DISABLED_STAFF_NOTE,
  DISABLED_REASON,
  DISABLED_STAFF_NOTE,
  disabled_reason,
  researcher_reason,
)
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
)
from hpcperfstats.dbload.lib.monitor_naming import (
  canonical as canon,
  legacy as leg,
)
from hpcperfstats.dbload.lib.monitor_naming.resolve import (
  amd_df_bw_event_conv_tries,
)

_T0 = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)
_GIB = 1024**3
# Beats per second on each of the four DF channels.
_BEATS_PER_S = 1.0e8
_BEAT_GIB_S = 4 * _BEATS_PER_S * 64 / _GIB
_OLD_DF_KEYS = tuple(f"dram_chan{i}_bytes" for i in range(4))
_NOT_PRESENT = -2.0
_NOT_BUILT = -10.0


def _records(rates, typ, minutes=15, dev="-", host="c1"):
  """One sample per minute on ``host`` with constant per-key rates.

  A negative rate is a monitor sentinel: the row carries it as ``value``
  with a NULL ``arc``, as ingest stores sentinel samples.
  """
  rows = []
  for i in range(minutes + 1):
    t = _T0 + timedelta(minutes=i)
    for event, rate in rates.items():
      if rate < 0:
        rows.append((t, host, typ, event, dev, rate, None, None))
      else:
        rows.append((t, host, typ, event, dev, rate * 60.0 * i, rate, None))
  return rows


def _beat_rows(typ="amd_x86_uncore_df_genoa"):
  """Old-shape DF row ``df``: ``_BEATS_PER_S`` on each ``dram_chanN_bytes``."""
  return _records(dict.fromkeys(_OLD_DF_KEYS, _BEATS_PER_S), typ, dev="df")


def _milan_chan_rows():
  """New-shape Milan: 8 ``chan<N>`` rows of ``dram_data_beats``.

  Channel N runs at ``(N + 1) * _BEATS_PER_S``; the Zen4 read / write keys
  are NOT_PRESENT on every row.
  """
  rows = []
  for n in range(8):
    rates = {
      "dram_data_beats": (n + 1) * _BEATS_PER_S,
      "dram_read_beats": _NOT_PRESENT,
      "dram_write_beats": _NOT_PRESENT,
    }
    rows += _records(rates, "amd_x86_uncore_df_milan", dev=f"chan{n}")
  return rows


_MILAN_GIB_S = sum(range(1, 9)) * _BEATS_PER_S * 64 / _GIB


def _genoa_chan_rows():
  """New-shape Genoa: 12 ``chan<N>`` rows, read / write beats on 0-3.

  Channels 0-3 read at ``_BEATS_PER_S`` and write at half that, with
  ``dram_data_beats`` NOT_PRESENT; channels 4-11 are NOT_BUILT on every key.
  """
  rows = []
  for n in range(12):
    if n < 4:
      rates = {
        "dram_data_beats": _NOT_PRESENT,
        "dram_read_beats": _BEATS_PER_S,
        "dram_write_beats": _BEATS_PER_S / 2,
      }
    else:
      rates = dict.fromkeys(
        ("dram_data_beats", "dram_read_beats", "dram_write_beats"),
        _NOT_BUILT,
      )
    rows += _records(rates, "amd_x86_uncore_df_genoa", dev=f"chan{n}")
  return rows


_GENOA_GIB_S = 4 * 1.5 * _BEATS_PER_S * 64 / _GIB


def _avg_mbw(monkeypatch, table):
  """Run ``compute_metrics`` for ``avg_mbw`` only and return its row."""
  return _metric_row(monkeypatch, table, "avg_mbw")


def _metric_row(monkeypatch, table, metric):
  """Run ``compute_metrics`` for one simple or complex metric, return its row."""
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
  simple = m.simple_metrics_list
  m.simple_metrics_list = {metric: simple[metric]} if metric in simple else {}
  m.complex_metrics_list = [] if metric in simple else [metric]
  job = SimpleNamespace(
    jid="amddf1",
    telemetry_first_time=None,
    telemetry_last_time=None,
    host_data_schema_json=None,
  )
  rows = m.compute_metrics(job)["rows"]
  return next(r for r in rows if r["metric"] == metric)


def test_conv_tries_scale_df_beats_by_64_and_keep_legacy_mbw():
  """DF beat keys convert at 64 B / GiB; MBW_CHANNEL stays at 2 / GiB."""
  assert canon.AMD_DF_BYTES_PER_BEAT == 64
  tries = amd_df_bw_event_conv_tries()
  assert tries[0][0] == canon.AMD_DF_BEAT_EVENTS
  assert dict(tries) == {
    canon.AMD_DF_BEAT_EVENTS: pytest.approx(64.0 / _GIB),
    leg.LEGACY_AMD_DF_MBW_CHANNEL_EVENTS: pytest.approx(2.0 / _GIB),
  }


def test_beat_events_cover_new_and_old_df_keys():
  """One beat tuple: the per-channel keys and the old ``df`` row keys."""
  assert set(canon.AMD_DF_BEAT_EVENTS) == {
    "dram_data_beats",
    "dram_read_beats",
    "dram_write_beats",
    *_OLD_DF_KEYS,
  }


def test_avg_mbw_family_df_beats_are_64_bytes(monkeypatch):
  """avg_mbw = sum of beat rates x 64 B, in GiB/s."""
  row = _avg_mbw(monkeypatch, table_from_records(_beat_rows()))

  assert row["type"] == "amd_x86_uncore_df_genoa"
  assert row["value"] == pytest.approx(_BEAT_GIB_S)


def test_avg_mbw_legacy_mbw_channel_factor_unchanged(monkeypatch):
  """Historical amd_x86_uncore_df MBW_CHANNEL rows keep 2 / GiB."""
  rates = dict.fromkeys(leg.LEGACY_AMD_DF_MBW_CHANNEL_EVENTS, 1.0e9)
  table = table_from_records(_records(rates, canon.AMD_DF_TYPE))

  row = _avg_mbw(monkeypatch, table)

  n = len(leg.LEGACY_AMD_DF_MBW_CHANNEL_EVENTS)
  assert row["value"] == pytest.approx(n * 1.0e9 * 2.0 / _GIB)


def test_summary_amd_mbw_series_uses_64_bytes_per_beat():
  """Summary amd_mbw column: beat rates x 64 B / GiB per sample."""
  frame = build_summary_series(table_from_records(_beat_rows())).frame

  vals = np.asarray(frame.columns["amd_mbw"], dtype=float)
  vals = vals[np.isfinite(vals)]
  assert vals.size
  assert np.allclose(vals, _BEAT_GIB_S)


def test_amd_roofline_bandwidth_uses_64_bytes_per_beat():
  """AMD roofline bandwidth points: beat rates x 64 B / GiB."""
  flops = _records({"fp_ops_retired": 2.0e12}, canon.HOST_CPU_HW_TYPE)
  points, reason = cpu_roofline_points(
    table_from_records(flops + _beat_rows("amd_x86_uncore_df_milan"))
  )

  assert reason is None
  assert np.allclose(points.bw_gb, _BEAT_GIB_S)


def test_avg_mbw_milan_sums_all_eight_channel_rows(monkeypatch):
  """Milan chan0..chan7 dram_data_beats rows are summed, not deduped."""
  row = _avg_mbw(monkeypatch, table_from_records(_milan_chan_rows()))

  assert row["type"] == "amd_x86_uncore_df_milan"
  assert row["value"] == pytest.approx(_MILAN_GIB_S)


def test_avg_mbw_genoa_read_plus_write_excludes_sentinel_rows(monkeypatch):
  """Genoa read + write beats on chan0-3; NOT_BUILT chan4-11 add nothing."""
  row = _avg_mbw(monkeypatch, table_from_records(_genoa_chan_rows()))

  assert row["type"] == "amd_x86_uncore_df_genoa"
  assert row["value"] == pytest.approx(_GENOA_GIB_S)


def test_summary_amd_mbw_series_new_channel_rows():
  """Summary amd_mbw sums every chan<N> row's beat keys x 64 B / GiB."""
  frame = build_summary_series(table_from_records(_genoa_chan_rows())).frame

  vals = np.asarray(frame.columns["amd_mbw"], dtype=float)
  vals = vals[np.isfinite(vals)]
  assert vals.size
  assert np.allclose(vals, _GENOA_GIB_S)


def test_amd_roofline_bandwidth_new_channel_rows():
  """Roofline bandwidth points sum the Milan chan<N> rows x 64 B / GiB."""
  flops = _records({"fp_ops_retired": 2.0e12}, canon.HOST_CPU_HW_TYPE)
  points, reason = cpu_roofline_points(
    table_from_records(flops + _milan_chan_rows())
  )

  assert reason is None
  assert np.allclose(points.bw_gb, _MILAN_GIB_S)


_DISABLED = -12.0
_AMD_DF_STAFF = f"{AMD_DF_DISABLED_REASON}{AMD_DF_DISABLED_STAFF_NOTE}"


def _milan_disabled_rows(host="c1"):
  """Milan whose 8 DF events do not fit 4 counters: every key of every
  ``chan<N>`` row is DISABLED (-12) in every sample."""
  rows = []
  for n in range(8):
    rates = dict.fromkeys(
      ("dram_data_beats", "dram_read_beats", "dram_write_beats"), _DISABLED
    )
    rows += _records(
      rates, "amd_x86_uncore_df_milan", dev=f"chan{n}", host=host
    )
  return rows


def _assert_amd_df_disabled(reason, k=1, n=1):
  """The AMD DF DISABLED staff reason, not the cpu_counter_mode one."""
  assert reason == f"{_AMD_DF_STAFF}: {k}/{n} hosts not collected"
  assert DISABLED_STAFF_NOTE not in reason
  assert "perf_event_mux_interval_ms" in reason


def test_amd_df_disabled_milan_avg_mbw_no_data_with_reason(monkeypatch):
  """All-DISABLED Milan DF: avg_mbw is no data (never 0) after falling
  through every memory family, with the DF reason and staff note; the
  researcher sees the reason without the note."""
  row = _avg_mbw(monkeypatch, table_from_records(_milan_disabled_rows()))

  assert row["value"] is None
  _assert_amd_df_disabled(row["no_data_reason"])
  assert row["no_data_codes"] == {"codes": {"-12": 1}}
  researcher = metrics.filter_staff_only_job_metrics([row], False)[0]
  assert researcher["no_data_reason"] == (
    f"{AMD_DF_DISABLED_REASON}: 1/1 hosts not collected"
  )
  staff = metrics.filter_staff_only_job_metrics([row], True)[0]
  assert AMD_DF_DISABLED_STAFF_NOTE in staff["no_data_reason"]


def test_amd_df_disabled_reason_is_researcher_text_without_note():
  """researcher_reason strips the AMD DF staff note like the mode note."""
  stored = disabled_reason(2, 3, ["amd_x86_uncore_df_turin"])

  assert stored == f"{_AMD_DF_STAFF}: 2/3 hosts not collected"
  assert researcher_reason(stored) == (
    f"{AMD_DF_DISABLED_REASON}: 2/3 hosts not collected"
  )
  assert disabled_reason(1, 1, ["host_cpu_hw"]).startswith(
    f"{DISABLED_REASON}{DISABLED_STAFF_NOTE}"
  )


def test_amd_df_disabled_milan_roofline_has_no_bandwidth_points():
  """Roofline: DISABLED DF rows give no bandwidth points, and the reason
  names the DF fit and its fix instead of missing counters."""
  flops = _records({"fp_ops_retired": 2.0e12}, canon.HOST_CPU_HW_TYPE)
  points, reason = cpu_roofline_points(
    table_from_records(flops + _milan_disabled_rows())
  )

  assert points is None
  _assert_amd_df_disabled(reason)


def test_amd_df_disabled_milan_summary_amd_mbw_is_not_zero():
  """Summary amd_mbw: DISABLED DF rows draw no series, never a 0 line."""
  frame = build_summary_series(table_from_records(_milan_disabled_rows())).frame

  vals = np.asarray(frame.columns.get("amd_mbw", []), dtype=float)
  assert not np.isfinite(vals).any()


def test_amd_df_disabled_milan_dram_bw_node_imbalance_reason(monkeypatch):
  """dram_bw_node_imbalance on two all-DISABLED Milan hosts: no data with
  the DF reason (from the DISABLED folds of avg_mbw), not the generic text."""
  table = table_from_records(
    _milan_disabled_rows("c1") + _milan_disabled_rows("c2")
  )

  row = _metric_row(monkeypatch, table, "dram_bw_node_imbalance")

  assert row["value"] is None
  assert row["type"] == "imc"
  _assert_amd_df_disabled(row["no_data_reason"], 2, 2)
  assert row["no_data_codes"] == {"codes": {"-12": 2}}


def _turin_umc_rows():
  """Turin on the amd_umc PMUs: 24 ``chan<N>`` rows (one per memory
  controller), channel N reading ``(N + 1) * _BEATS_PER_S`` CAS and writing
  half that, ``dram_data_beats`` NOT_PRESENT."""
  rows = []
  for n in range(24):
    rates = {
      "dram_data_beats": _NOT_PRESENT,
      "dram_read_beats": (n + 1) * _BEATS_PER_S,
      "dram_write_beats": (n + 1) * _BEATS_PER_S / 2,
    }
    rows += _records(rates, "amd_x86_uncore_df_turin", dev=f"chan{n}")
  return rows


_TURIN_GIB_S = 1.5 * sum(range(1, 25)) * _BEATS_PER_S * 64 / _GIB


def test_amd_df_disabled_turin_24_umc_rows_summed_like_12(monkeypatch):
  """All 24 Turin UMC rows are summed (no fixed channel count): avg_mbw,
  the Summary amd_mbw series and the roofline bandwidth points."""
  rows = _turin_umc_rows()
  row = _avg_mbw(monkeypatch, table_from_records(rows))
  frame = build_summary_series(table_from_records(rows)).frame
  flops = _records({"fp_ops_retired": 2.0e12}, canon.HOST_CPU_HW_TYPE)
  points, reason = cpu_roofline_points(table_from_records(flops + rows))

  assert row["type"] == "amd_x86_uncore_df_turin"
  assert row["value"] == pytest.approx(_TURIN_GIB_S)
  vals = np.asarray(frame.columns["amd_mbw"], dtype=float)
  vals = vals[np.isfinite(vals)]
  assert vals.size and np.allclose(vals, _TURIN_GIB_S)
  assert reason is None
  assert np.allclose(points.bw_gb, _TURIN_GIB_S)


def test_metrics_contract_bumped_for_df_channel_rows():
  """Contract 16: per-channel DF rows (Milan bandwidth about 2x, no backfill)."""
  assert metrics.METRICS_CONTRACT_VERSION >= 16

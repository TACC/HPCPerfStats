"""ROTATED_OUT (-14) AMD DF channels through ingest and the metric fold.

Milan rotates its 8 DF channel events in two perf groups (G = 2): on each
collect half the ``chan<N>`` rows are -14. Ingest bridges each row before the
channel sum and writes only what the readings give: the collapsed value,
delta and arc are sums over the channels actually read, and every -14 row
records its partial-device run. The update_metrics fold counts a sample
whose unreadable devices are all -14 with an intact bridge as valid and
unscaled, at its own arc plus the bridged rate its rotated channels read at
the next sample, so ``avg_mbw`` equals the unrotated value. A -14 whose
bridge breaks (no ``G=`` option, so any -14 run breaks) keeps the
partial-device rule and the fold gaps those samples.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest import mock

import pytest

from hpcperfstats.analysis.metrics.lib.sentinel_reasons import SentinelRun
from hpcperfstats.analysis.metrics.tests.columnar_testing import (
  table_from_records,
)
from hpcperfstats.analysis.metrics.tests.test_amd_df_beat_bytes import (
  _avg_mbw,
)
from hpcperfstats.dbload.lib import sync_timedb_parsing as stp

_TYPE = "amd_x86_uncore_df_milan"
_RATE = 1.0e8
_T0 = 1_800_000_000.0
_SAMPLES = 24
_GIB = 1024**3


def _lines(rotated: bool, g_option: str = ",G=2") -> list[str]:
  """Milan DF corpus: channel N counts ``(N + 1) * _RATE`` beats per second;
  rotated, channels 0-3 read on even samples and 4-7 on odd ones."""
  lines = [
    f"!{_TYPE} dram_data_beats,E,W=48{g_option}",
    "$hpcperfstats 3.1",
    "$hostname c1",
  ]
  for k in range(_SAMPLES):
    t = _T0 + 30.0 * k
    lines.append(f"{t} J1 c1")
    for n in range(8):
      out = rotated and k > 0 and (n < 4) != (k % 2 == 0)
      v = "-14" if out else str(int((n + 1) * _RATE * 30.0 * k))
      lines.append(f"{_TYPE} chan{n} {v}")
  return lines


def _ingest(lines: list[str]) -> tuple[list[tuple], list[SentinelRun]]:
  """Rows and side-table runs of one CPython ingest flush."""
  marks: list[dict] = []
  carry = stp.DeltaCarryState()
  parser = stp.IncrementalStatsParser(0, delta_carry=carry)
  parser.feed_lines(lines)
  cols = ["time", "host", "jid", "type", "dev", "event", "value", "wid"]
  cols += ["mult", "unit", "rot_g"]
  df = stp.pd.DataFrame(
    stp.stats_payload_to_records(parser.take_stats_columns()), columns=cols
  )
  with mock.patch(
    "hpcperfstats.dbload.lib.monitor_mark_side_ingest.persist_monitor_marks",
    side_effect=marks.extend,
  ):
    out = stp.compute_deltas_and_arc_chunk(df, carry=carry)
  rows = [
    (
      datetime.fromtimestamp(float(r["time"]), tz=UTC),
      r["host"],
      r["type"],
      r["event"],
      r["dev"] or None,
      float(r["value"]),
      None if r["arc"] != r["arc"] else float(r["arc"]),
      None if r["delta"] != r["delta"] else float(r["delta"]),
    )
    for _, r in out.iterrows()
  ]
  runs = []
  for m in marks:
    typ, dev, event, code, end, n_dev, n_tot, _prev = m["jids"].split("\t")
    runs.append(
      SentinelRun(
        m["host"],
        typ,
        dev,
        event,
        int(code),
        round(float(m["time"]) * 1e6),
        round(float(end) * 1e6),
        int(n_dev),
        int(n_tot),
      )
    )
  return rows, runs


def _mbw(monkeypatch, lines: list[str]):
  rows, runs = _ingest(lines)
  return _avg_mbw(
    monkeypatch, table_from_records(rows, sentinel_runs=runs)
  ), runs


def _readings(rotated: bool) -> list[tuple[float, dict[int, float]]]:
  """``(time, {channel: reading})`` per sample of ``_lines``, -14 rows left
  out."""
  out = []
  for k in range(_SAMPLES):
    read = {}
    for n in range(8):
      if not (rotated and k > 0 and (n < 4) != (k % 2 == 0)):
        read[n] = float(int((n + 1) * _RATE * 30.0 * k))
    out.append((_T0 + 30.0 * k, read))
  return out


def test_host_data_real_values_only():
  """Ingest of a rotated G = 2 host stores only what the readings give:
  each collapsed value, delta and arc is the sum over the channels read at
  that sample (delta and rate against each channel's previous reading), no
  rotated-out channel adds a rate, and every rotated sample keeps its
  ROTATED_OUT partial-device run."""
  rows, runs = _ingest(_lines(rotated=True))

  by_time = {r[0].timestamp(): r for r in rows}
  last: dict[int, tuple[float, float]] = {}
  for t, read in _readings(rotated=True):
    row = by_time[t]
    assert row[5] == pytest.approx(sum(read.values()))
    if last:
      want_delta = sum(v - last[n][1] for n, v in read.items())
      want_arc = sum(
        (v - last[n][1]) / (t - last[n][0]) for n, v in read.items()
      )
      assert row[7] == pytest.approx(want_delta)
      assert row[6] == pytest.approx(want_arc)
    last.update({n: (t, v) for n, v in read.items()})
  assert {(r.code, r.device_count, r.total_devices) for r in runs} == {
    (-14, 4, 8)
  }
  assert min(r.start_us for r in runs) == round((_T0 + 30.0) * 1e6)
  assert max(r.end_us for r in runs) == round(
    (_T0 + 30.0 * (_SAMPLES - 1)) * 1e6
  )


def test_rotated_out_df_fold_full_bandwidth(monkeypatch):
  """The fold reads a G = 2 Milan host at the unrotated avg_mbw: a sample
  whose unreadable channels are all -14 with an intact bridge is valid and
  unscaled, its own arc plus the bridged rate its rotated channels read at
  the next sample. Only the last sample, whose rotated channels have no
  next reading in the job, keeps the partial-device gap."""
  want, ref_runs = _mbw(monkeypatch, _lines(rotated=False))
  got, runs = _mbw(monkeypatch, _lines(rotated=True))

  assert not ref_runs and runs
  full = sum(n + 1 for n in range(8)) * _RATE * 64 / _GIB
  assert want["value"] == pytest.approx(full)
  assert got["value"] == pytest.approx(want["value"])


def test_rotated_out_df_fold_broken_bridges_still_gap(monkeypatch):
  """Without ``G=`` every -14 run breaks: the rotated-out channels record a
  partial-device run (half the channels, above the partial limit), so those
  samples are not a full-bandwidth value."""
  got, runs = _mbw(monkeypatch, _lines(rotated=True, g_option=""))

  assert runs
  assert {(r.code, r.device_count, r.total_devices) for r in runs} == {
    (-14, 4, 8)
  }
  full = sum(n + 1 for n in range(8)) * _RATE * 64 / _GIB
  assert got["value"] is None or got["value"] != pytest.approx(full)

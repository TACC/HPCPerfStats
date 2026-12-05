"""Pure planner for the shared-stamp ``delta``/``arc`` repair (no database).

Job 79282 (hpcperfstats04, 2026-11-03): ingest diffed per-core counters
against each other on ``dev=j:<jid>`` rows, so ``delta``/``arc`` were a large
constant while ``value`` stayed the correct node sum. The repair recomputes
each series from consecutive values.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hpcperfstats.dbload.lib.host_data_jstamp_delta_repair import (
  EVENT_MULTIPLIER,
  SKIP_TYPES,
  WRAP_BITS,
  SeriesCarry,
  group_series,
  node_delta,
  plan_series,
)
from hpcperfstats.dbload.lib.monitor_naming.load_map import (
  load_monitor_rename_map,
)

MONITOR_SRC = Path(__file__).resolve().parents[2] / "monitor" / "src"


def _rows(values, start=0.0, step=60.0, old=(9e9, 9e9)):
  """Series rows ``(time, time_s, value, delta, arc)`` with corrupt old pairs.

  Args:
    values (list[float | None]): Node-sum values in time order.
    start (float): First Unix second.
    step (float): Seconds between samples.
    old (tuple[float, float]): Stored (corrupt) delta and arc.

  Returns:
    list[tuple]: Rows for ``plan_series``.
  """
  return [
    (i, start + i * step, v, old[0], old[1]) for i, v in enumerate(values)
  ]


def test_jid_79282_shape_is_recomputed_from_values():
  """Stored delta 1.245e8 per sample becomes the real per-minute change."""
  values = [2.2683014e8, 2.2687285e8, 2.2691421e8]
  fixes, carry = plan_series(
    "host_cpu", "user", _rows(values, old=(1.245e8, 2.11e6)), None
  )
  assert [f.time for f in fixes] == [0, 1, 2]
  # First sample of the series has no predecessor: NULL, like ingest.
  assert fixes[0].delta is None and fixes[0].arc is None
  assert fixes[1].delta == pytest.approx(values[1] - values[0])
  assert fixes[1].arc == pytest.approx((values[1] - values[0]) / 60.0)
  assert carry == SeriesCarry(120.0, values[2])


def test_unit_multiplier_scales_ib_and_block_deltas():
  """``U=4B`` / ``U=512B`` scaled delta at ingest; the stored unit lost it."""
  ib, _ = plan_series("host_ib", "port_xmit_data", _rows([0.0, 10.0]), None)
  blk, _ = plan_series("host_block", "rd_sectors", _rows([0.0, 10.0]), None)
  assert ib[1].delta == 40.0
  assert blk[1].delta == 5120.0


def test_negative_delta_is_a_wrap_only_on_48_bit_events():
  """One wrapped core on a 48-bit PMC event adds 2**48; others are gaps."""
  assert node_delta("host_cpu_hw", "instr_retired", 10.0, 5.0) == 2.0**48 - 5
  # Two cores wrapped in one interval: two multiples.
  assert node_delta("host_cpu_hw", "aperf", 2.0**49, 3.0) == 3.0
  assert node_delta("host_ib", "port_xmit_data", 10.0, 5.0) is None
  assert node_delta("host_cpu", "user", 10.0, 5.0) is None


@pytest.mark.parametrize(
  "event", ["dram_data_beats", "dram_read_beats", "dram_write_beats"]
)
def test_amd_df_channel_beat_keys_wrap_at_48_bits(event):
  """Per-channel AMD DF beat keys (``E,W=48``) wrap like the old df keys."""
  typ = "amd_x86_uncore_df_milan"
  assert node_delta(typ, event, 10.0, 5.0) == 2.0**48 - 5
  assert node_delta(typ, "dram_chan0_bytes", 10.0, 5.0) == 2.0**48 - 5


def test_rapl_energy_wrap_across_2_32_mj_is_repaired():
  """RAPL ``*_energy`` are ``E,W=32,U=mJ`` running totals modulo 2**32: a
  node value that drops across the wrap is one 2**32 step, not a gap."""
  for typ in ("intel_x86_rapl", "amd_x86_rapl"):
    prev, value = 2.0**32 - 1000.0, 500.0
    assert node_delta(typ, "pkg_energy", prev, value) == 1500.0
  # Two sockets wrapped in one interval: two 2**32 steps.
  assert node_delta("amd_x86_rapl", "pkg_energy", 2.0**33 - 10, 30.0) == 40.0
  fixes, _ = plan_series(
    "intel_x86_rapl", "dram_energy", _rows([2.0**32 - 600.0, 600.0]), None
  )
  assert fixes[1].delta == 1200.0
  assert fixes[1].arc == pytest.approx(20.0)


def test_ib_error_counter_wraps_at_32_bits_but_data_counters_do_not():
  """W=32 IB error counters wrap; port data / packets are W=64 now."""
  assert node_delta("host_ib", "symbol_error", 2.0**32 - 1, 1.0) == 2.0
  assert node_delta("host_ib", "port_xmit_data", 10.0, 5.0) is None
  assert node_delta("host_ib", "port_rcv_packets", 10.0, 5.0) is None


def test_null_value_breaks_the_series_and_dt_zero_has_no_arc():
  """A NULL value gives NULL delta for it and for the next sample."""
  fixes, _ = plan_series("host_cpu", "user", _rows([1.0, None, 5.0]), None)
  assert [(f.delta, f.arc) for f in fixes] == [(None, None)] * 3
  same_time = [(0, 0.0, 1.0, 9e9, 9e9), (1, 0.0, 4.0, 9e9, 9e9)]
  fixes, _ = plan_series("host_cpu", "user", same_time, None)
  assert fixes[1].delta == 3.0 and fixes[1].arc is None


def test_carry_continues_a_series_across_slices():
  """The next slice's first row diffs against the carried last sample."""
  _fixes, carry = plan_series("host_cpu", "user", _rows([1.0, 2.0]), None)
  later = _rows([4.0], start=120.0)
  fixes, _ = plan_series("host_cpu", "user", later, carry)
  assert (fixes[0].delta, fixes[0].arc) == (2.0, pytest.approx(2.0 / 60.0))


def test_rows_already_right_are_not_rewritten():
  """Idempotence: a second pass over repaired rows plans no fixes."""
  rows = _rows([1.0, 2.0, 4.0])
  fixes, _ = plan_series("host_cpu", "user", rows, None)
  repaired = [
    (t, ts, v, f.delta, f.arc)
    for (t, ts, v, _d, _a), f in zip(rows, fixes, strict=True)
  ]
  assert plan_series("host_cpu", "user", repaired, None)[0] == []


def test_group_series_sorts_and_skips_gpu_and_job_memory():
  """GPU types keep hardware dev; host_mem_job has one device per job."""
  rows = [
    (2, 2.0, "host_cpu", "user", 5.0, None, None),
    (1, 1.0, "host_cpu", "user", 4.0, None, None),
    (1, 1.0, "nvidia_gpu", "gpu_util", 9.0, None, None),
    (1, 1.0, "host_mem_job", "mem_used", 9.0, None, None),
  ]
  out = group_series(rows)
  assert list(out) == [("host_cpu", "user")]
  assert [r[0] for r in out[("host_cpu", "user")]] == [1, 2]
  assert {"nvidia_gpu", "amd_gpu", "intel_gpu", "host_mem_job"} <= set(
    SKIP_TYPES
  )


def _monitor_schema_options():
  """``event -> option string`` from the monitor's ``X(event, "opts", ...)``.

  Returns:
    dict[str, str]: Schema options per event name.
  """
  out = {}
  pattern = re.compile(r'X\(\s*(\w+),\s*"([^"]*)"')
  for path in list(MONITOR_SRC.glob("*.c")) + list(MONITOR_SRC.glob("*.h")):
    for event, opts in pattern.findall(path.read_text(errors="replace")):
      out[event] = opts
  return out


@pytest.mark.skipif(not MONITOR_SRC.is_dir(), reason="monitor/src absent")
def test_tables_match_the_monitor_schema_declarations():
  """Drift guard: every ``W=48`` and numeric ``U=`` event is in the tables."""
  opts = _monitor_schema_options()
  assert opts, "no X(...) schema declarations found"
  widths = {}
  for event, o in opts.items():
    m = re.search(r"(?:^|,)W=(32|48)(?:,|$)", o)
    if m:
      widths[event] = int(m.group(1))
  # Keys retired from emit keep their repair width for archived rows.
  retired = set(
    load_monitor_rename_map()["removed_legacy_events"]["host_cpu_hw"]
  )
  assert set(WRAP_BITS) - set(widths) == retired
  assert {e: WRAP_BITS[e] for e in widths} == widths
  assert {WRAP_BITS[e] for e in retired} == {48}
  numeric_units = {}
  for event, o in opts.items():
    m = re.search(r"(?:^|,)U=(\d+)[A-Za-z]", o)
    if m:
      numeric_units[event] = float(m.group(1))
  assert numeric_units == {e: m for (_t, e), m in EVENT_MULTIPLIER.items()}


def test_update_is_bounded_to_the_slice_window():
  """Regression (hpcperfstats04, 2026-11-04): the batched UPDATE joined times
  from VALUES with no constant time bounds, so TimescaleDB could not exclude
  chunks and every 1000-row batch scanned the host's whole history (37 min
  of DataFileRead on the first batch). It must carry the slice's [start, end).
  """
  import datetime as dt

  from hpcperfstats.dbload.lib.host_data_jstamp_delta_repair import RowFix
  from hpcperfstats.site.lib.machine.management.commands import (
    repair_jstamp_deltas as cmd,
  )

  a = dt.datetime(2026, 11, 3, tzinfo=dt.UTC)
  b = a + dt.timedelta(hours=6)
  fix = RowFix(a + dt.timedelta(minutes=1), "user", 1.0, 0.5)
  sql, params = cmd._update_params([("host_cpu", fix)], "h1", "j:7", a, b)
  assert "h.time >= %s AND h.time < %s" in sql
  assert params[-4:] == ["h1", "j:7", a, b]
  assert sql.count("%s") == len(params)


def test_cutoff_parses_days_and_times_as_utc():
  """--before takes a day or an ISO time; naive values are UTC."""
  import datetime as dt

  from django.core.management.base import CommandError

  from hpcperfstats.site.lib.machine.management.commands import (
    repair_jstamp_deltas as cmd,
  )

  utc = dt.UTC
  assert cmd._parse_cutoff("2026-11-04") == dt.datetime(2026, 11, 4, tzinfo=utc)
  assert cmd._parse_cutoff("2026-11-04T06:30") == dt.datetime(
    2026, 11, 4, 6, 30, tzinfo=utc
  )
  aware = cmd._parse_cutoff("2026-11-04T06:30-06:00")
  assert aware == dt.datetime(2026, 11, 4, 12, 30, tzinfo=utc)
  with pytest.raises(CommandError):
    cmd._parse_cutoff("not-a-time")


def test_repair_refuses_to_run_without_a_cutoff():
  """Regression (side-agent review, 2026-11-04): rows ingested after the
  pipeline rebuild already hold exact per-device deltas; without a cutoff
  the repair would overwrite them with float4-rounded ones. Every non-census
  run must name --before.
  """
  from django.core.management import call_command
  from django.core.management.base import CommandError

  with pytest.raises(CommandError, match="--before"):
    call_command("repair_jstamp_deltas", apply=True)
  with pytest.raises(CommandError, match="--before"):
    call_command("repair_jstamp_deltas", jid=["79282"])


def test_plan_series_leaves_sentinel_rows_and_their_successor_alone():
  """Regression: a monitor value sentinel (negative value) used to be diffed
  as data (a 48-bit 'wrap' or a negative delta). Ingest already owns the
  sentinel row and the row after it (bridge or chain break)."""
  from hpcperfstats.dbload.lib.host_data_jstamp_delta_repair import (
    SeriesCarry,
    plan_series,
  )

  rows = [
    (1, 60.0, 100.0, 60.0, 1.0),
    (2, 120.0, -3.0, None, None),
    (3, 180.0, 400.0, 300.0, 2.5),
    (4, 240.0, 460.0, 9e9, 9e9),
  ]
  fixes, carry = plan_series(
    "host_ib", "port_xmit_data", rows, SeriesCarry(0.0, 40.0)
  )
  fixed = {f.time for f in fixes}
  assert 4 in fixed
  assert fixed.isdisjoint({2, 3})
  assert carry == SeriesCarry(240.0, 460.0)

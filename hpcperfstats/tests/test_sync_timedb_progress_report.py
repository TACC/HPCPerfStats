"""Unit tests for sync_timedb 10-minute progress report helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime

from hpcperfstats.dbload.lib import (
  sync_timedb_job_store as jq,
  sync_timedb_progress_report as pr,
)


def test_format_day_progress_omits_zeros():
  ledger = pr.DayActivityLedger()
  ledger.add("gate_skip", 50)
  ledger.add("ingest_handoff", 50)
  ledger.add("ingest", 0)
  line = pr.format_day_progress_line("2025-05-05", ledger)
  assert "gate_skip=50" in line
  assert "ingest_handoff=50" in line
  assert "ingest=" not in line


def test_format_day_progress_empty_when_idle():
  assert pr.format_day_progress_line("2025-05-05", pr.DayActivityLedger()) == ""


def test_format_status_always_includes_ingest_bands():
  line = pr.format_status_line(
    band_ratios={},
    queue_deltas={},
    busy_kinds=[],
    orphan_inflight={},
  )
  assert "ingest_hot=0/0" in line
  assert "ingest_catchup=0/0" in line
  assert "idle" not in line
  assert "append=" not in line
  assert "discover=" not in line
  assert "day_close=" not in line


def test_format_status_idle_and_busy_includes_discover():
  idle = pr.format_status_line(
    band_ratios={},
    queue_deltas={},
    busy_kinds=[],
    orphan_inflight={},
  )
  assert idle == ("queue_orchestrator status ingest_hot=0/0 ingest_catchup=0/0")
  line = pr.format_status_line(
    band_ratios={"ingest_hot": {"inflight": 8, "queued": 200}},
    queue_deltas={"append": 0, "ingest_catchup": 3},
    busy_kinds=["ingest", "discover"],
    orphan_inflight={"day_close": 2, "ingest": 1},
    oldest_day="2025-05-05",
    oldest_age_s=86400,
  )
  assert "ingest_hot=8/200" in line
  assert "ingest_catchup_q_delta=3" in line
  assert "append_q_delta=" not in line
  assert "busy=ingest,discover" in line
  assert "orphan_inflight=day_close:2" in line
  assert "oldest_day=2025-05-05" in line


def test_report_due_is_false_until_the_interval():
  """A fresh window must not look due at its start time."""
  state = pr.ProgressReportState()
  assert (
    state.report_due(
      now_mono=state._window_started_mono,
      interval_s=600.0,
    )
    is False
  )
  assert (
    state.report_due(
      now_mono=state._window_started_mono + 600.0,
      interval_s=600.0,
    )
    is True
  )


def test_format_status_omits_zero_extra_meters():
  """Supervisor meters print when positive and stay off the line at zero."""
  line = pr.format_status_line(
    band_ratios={},
    queue_deltas={},
    busy_kinds=[],
    orphan_inflight={},
    extra_meters={
      "census_s": 0.0,
      "rss_mib": 0,
      "job_store_hold_s": 1.25,
      "admit_probes": 4,
    },
  )
  assert "census_s=" not in line
  assert "rss_mib=" not in line
  assert "job_store_hold_s=1.250" in line
  assert "admit_probes=4" in line
  assert line.startswith("queue_orchestrator status ingest_hot=0/0")


def test_format_status_includes_fill_block():
  line = pr.format_status_line(
    band_ratios={"ingest_hot": {"inflight": 0, "queued": 452}},
    queue_deltas={},
    busy_kinds=["append"],
    orphan_inflight={},
    fill_block="claim_none",
  )
  assert "fill_block=claim_none" in line
  assert "ingest_hot=0/452" in line


def test_progress_state_set_fill_block():
  state = pr.reset_progress_state_for_tests()
  state.set_fill_block("skip_missing")
  lines = state.emit_lines(
    band_ratios={},
    busy_kinds=[],
    census_inflight={},
    queue_depth_now={},
  )
  assert any("fill_block=skip_missing" in line for line in lines)


def test_format_queue_census_is_current_over_queued():
  census = {
    "ingest": {"queued": 2, "inflight": 1},
    "append": {"queued": 0, "inflight": 0},
    "discover": {"queued": 0, "inflight": 0},
    "day_close": {"queued": 0, "inflight": 0},
  }
  text = jq.format_queue_census(census)
  assert "ingest=1/2" in text


def test_record_prefer_day_and_emit_reset():
  state = pr.reset_progress_state_for_tests()
  state.record_day("2025-05-05", "gate_skip", 2)
  state.record_day(None, "attempt_bump", 1)
  lines = state.emit_lines(
    band_ratios={},
    busy_kinds=[],
    census_inflight={},
    queue_depth_now={},
  )
  assert any("gate_skip=2" in line for line in lines)
  assert any("attempt_bump=1" in line for line in lines)
  emitted = []
  assert state.maybe_emit_and_reset(
    now_mono=state._window_started_mono + 601.0,
    interval_s=600.0,
    band_ratios={},
    busy_kinds=[],
    census_inflight={},
    queue_depth_now={"append": 5},
    log_fn=lambda msg, flush=False: emitted.append(msg),
  )
  assert emitted
  assert not state._days


def test_resolve_oldest_queued_day_from_catchup_score():
  d = date(2025, 5, 5)
  score = jq.encode_ingest_score(
    band="catchup",
    day=d,
    today=d,
    identity="p|1|2",
  )

  class _C:
    def ingest_identities(self):
      return ["p|1|2"]

    def ingest_score(self, identity):
      del identity
      return float(score)

    def list_slice(self, kind, start, end):
      del kind, start, end
      return []

  day, age = pr.resolve_oldest_queued_day(
    _C(),
    now=datetime(2025, 5, 6, tzinfo=UTC),
  )
  assert day == "2025-05-05"
  assert age == 86400


def test_decode_catchup_calendar_day_roundtrip():
  d = date(2025, 5, 5)
  score = jq.encode_ingest_score(
    band="catchup",
    day=d,
    today=d,
    identity="a",
  )
  assert jq.decode_catchup_calendar_day(score) == d
  assert jq.decode_catchup_calendar_day(0) is None


def test_day_token_from_day_close_identity_parses_tar_path():
  assert (
    pr.day_token_from_day_close_identity(
      "/hpcperfstats/daily_archive/2026-06-07.tar",
    )
    == "2026-06-07"
  )
  assert pr.day_token_from_day_close_identity("2026-06-07") == "2026-06-07"
  assert pr.day_token_from_day_close_identity("/hpcperfst") is None


def test_resolve_oldest_queued_day_from_day_close_tar_path():
  class _C:
    def ingest_identities(self):
      return []

    def ingest_score(self, identity):
      del identity
      return None

    def list_slice(self, kind, start, end):
      del kind, start, end
      return ["/hpcperfstats/daily_archive/2026-07-15.tar"]

  day, age = pr.resolve_oldest_queued_day(
    _C(),
    now=datetime(2026, 7, 16, tzinfo=UTC),
  )
  assert day == "2026-07-15"
  assert age == 86400

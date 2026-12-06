"""sync_smoke log parser: typed records, order-free tokens, timestamps."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta, timezone

import pytest

from hpcperfstats.tests.sync_smoke_import import FIXTURES_DIR, fixture_lines

# isort: off
# sync_smoke resolves only after sync_smoke_import put it on sys.path.
from smoke_core import logparse
from smoke_core.logparse import KIND_PRECEDENCE, parse_line, parse_lines
from smoke_core.signature import LINE_KINDS
from sync_smoke.profile import PROFILE
# isort: on

_SIGS = PROFILE.line_signatures
_CST = timezone(timedelta(hours=-6))
_REAL = "hpcperfstats02_window.log"
_SYNTH = "synthetic_indicators.log"


def _by_sig(records: list[logparse.Record], sig_id: str) -> logparse.Record:
  return next(r for r in records if sig_id in r.sig_ids)


def test_kind_precedence_covers_every_line_kind() -> None:
  assert sorted(KIND_PRECEDENCE) == sorted(LINE_KINDS)


def test_real_census_line_typed_with_role_and_nanosecond_timestamp() -> None:
  line = (
    "2026-11-30T13:30:38.354668854-06:00 "
    "[sync_timedb:thread:reconstruct-coordinator] queue_orchestrator census "
    "ingest=3/0 discover=1/0 append=1711/323 day_close=2/36 "
    "total_ingested=13148 total_completed=13148 busy=ingest,append "
    "free=14.6T\n"
  )
  rec = parse_line(line, _SIGS)
  assert rec is not None
  assert rec.ts == datetime(2026, 11, 30, 13, 30, 38, 354668, tzinfo=_CST)
  assert rec.ts.tzinfo is not None
  assert rec.script == "sync_timedb"
  assert rec.role == "reconstruct-coordinator"
  assert rec.kind == "census"
  assert rec.sig_ids == ("CENSUS",)
  assert rec.message.startswith("queue_orchestrator census ingest=3/0")
  assert rec.raw == line.rstrip("\n")
  assert rec.tokens["append"] == "1711/323"
  assert rec.tokens["total_completed"] == "13148"
  assert rec.tokens["busy"] == "ingest,append"
  assert rec.level is None


def test_tokens_are_order_free() -> None:
  head = "2026-11-30T13:30:38Z [sync_timedb:main] queue_orchestrator census "
  a = parse_line(head + "ingest=1/0 total_completed=9 busy=ingest", _SIGS)
  b = parse_line(head + "busy=ingest total_completed=9 ingest=1/0", _SIGS)
  assert a is not None and b is not None
  assert a.tokens == b.tokens
  assert a.kind == b.kind == "census"


def test_first_occurrence_of_a_repeated_key_wins() -> None:
  recs = parse_lines(fixture_lines(_SYNTH), _SIGS)
  rec = next(r for r in recs if "reason=duplicate" in r.message)
  assert rec.kind == "stage_exit"
  assert rec.tokens["reason"] == "seal_slot_busy"
  assert rec.tokens["result"] == "yielded"


@pytest.mark.parametrize(
  ("stamp", "expected"),
  [
    ("2026-12-01T14:11:08Z", datetime(2026, 12, 1, 14, 11, 8, tzinfo=UTC)),
    (
      "2026-12-01T08:11:08.5-06:00",
      datetime(2026, 12, 1, 8, 11, 8, 500000, tzinfo=_CST),
    ),
    (
      "2026-12-01T08:11:08.123456789+0530",
      datetime(
        2026,
        12,
        1,
        8,
        11,
        8,
        123456,
        tzinfo=timezone(timedelta(hours=5, minutes=30)),
      ),
    ),
  ],
)
def test_timestamp_forms(stamp: str, expected: datetime) -> None:
  rec = parse_line(f"{stamp} [sync_timedb:main] hello", _SIGS)
  assert rec is not None
  assert rec.ts == expected
  assert rec.ts.utcoffset() == expected.utcoffset()


def test_crlf_line_ending_is_stripped() -> None:
  rec = parse_line("2026-12-01T08:00:00Z [sync_timedb:main] x=1\r\n", _SIGS)
  assert rec is not None
  assert rec.raw == "2026-12-01T08:00:00Z [sync_timedb:main] x=1"
  assert rec.tokens == {"x": "1"}


def test_timestamp_glued_to_text_is_not_a_timestamp() -> None:
  assert parse_line("2026-12-01T08:00:00Zgarbage", _SIGS) is None


def test_lines_without_timestamp_are_collected_not_dropped() -> None:
  unparsed: list[str] = []
  recs = parse_lines(fixture_lines(_SYNTH), _SIGS, unparsed=unparsed)
  assert unparsed == ["this line has no timestamp"]
  assert len(recs) == len(fixture_lines(_SYNTH)) - 1


def test_role_prefix_forms() -> None:
  recs = parse_lines(fixture_lines(_SYNTH), _SIGS)
  roles = {(r.script, r.role) for r in recs}
  assert ("sync_timedb", "main") in roles
  assert ("sync_timedb", "populate-pool") in roles
  assert ("sync_timedb", "worker:ingest") in roles
  assert ("listend", "amqp-consumer-0") in roles
  bare = [r for r in recs if r.script is None]
  assert [r.role for r in bare] == [None, None, None]
  assert bare[1].message == "Traceback (most recent call last):"
  assert bare[1].kind == "other"


def test_synthetic_group_e_lines_typed() -> None:
  recs = parse_lines(fixture_lines(_SYNTH), _SIGS)
  boot = _by_sig(recs, "BOOT-READY")
  assert boot.kind == "boot_ready"
  assert boot.tokens["flock"] == "held"
  assert boot.tokens["previous_exit"] == "clean"
  assert boot.tokens["exit_code"] == "143"
  starts = [r for r in recs if r.kind == "thread_start"]
  assert [r.tokens["role"] for r in starts] == [
    "populate-pool",
    "ingest-coordinator",
  ]
  census = _by_sig(recs, "CENSUS")
  assert census.tokens["census_gap_s"] == "-"
  assert census.tokens["coord_idle_s"] == "ingest:1,append:0,day_close:12"
  assert census.tokens["persist"] == "job_store:2,file_complete_mark:5:err"
  assert census.tokens["integrity"] == "10/0/3/86400"
  status = _by_sig(recs, "STATUS")
  assert status.kind == "status"
  assert status.tokens["dual_tar_zst"] == "2"
  progress = _by_sig(recs, "PROGRESS-DAY")
  assert progress.kind == "progress_day"
  assert progress.tokens["day"] == "2026-11-01"
  assert progress.tokens["sealed"] == "1"


def test_action_required_prefix_kind_and_level() -> None:
  recs = parse_lines(fixture_lines(_SYNTH), _SIGS)
  actions = [r for r in recs if r.kind == "action_required"]
  assert [r.tokens["action_required"] for r in actions] == [
    "dead_letter_terminal",
    "operator_restore_needed",
    "legacy_gz_kept",
  ]
  assert actions[2].level == "error"
  assert actions[2].tokens["reason"] == "zst_identity_changed"
  terminal = actions[0]
  assert terminal.level == "error"
  assert terminal.tokens["kind"] == "day_close"
  assert "DEAD-LETTER-TERMINAL" in terminal.sig_ids
  assert actions[1].tokens["action"] == "operator_restore_needed"


def test_error_warn_and_signature_kinds() -> None:
  recs = parse_lines(fixture_lines(_SYNTH), _SIGS)
  reverify = _by_sig(recs, "REVERIFY-EXHAUSTED")
  assert (reverify.kind, reverify.level) == ("error", "error")
  kept = _by_sig(recs, "LEGACY-GZ-KEPT")
  assert (kept.kind, kept.level) == ("error", "error")
  dl3 = next(r for r in recs if "dl3 prefix mismatch" in r.message)
  assert (dl3.kind, dl3.level) == ("warn", "warn")
  codon = _by_sig(recs, "CODON-PARSE-FAILED")
  assert (codon.kind, codon.level, codon.role) == ("error", "error", None)
  dead = [r for r in recs if r.kind == "dead_letter"]
  assert [r.tokens["kind"] for r in dead] == ["append"]
  listend = next(r for r in recs if r.script == "listend")
  assert (listend.kind, listend.level) == ("other", None)


def test_forbidden_lines_win_over_their_base_kind() -> None:
  recs = parse_lines(fixture_lines(_SYNTH), _SIGS)
  forbidden = [r for r in recs if r.kind == "forbidden"]
  assert [r.sig_ids[0] for r in forbidden] == [
    "FORBIDDEN-DEAD-LETTER-MEMBERS-STORE",
    "FORBIDDEN-WRITE-STAGE-STATEMENT-TIMEOUT",
  ]
  assert "DEAD-LETTER" in forbidden[0].sig_ids
  other_timeout = recs[-1]
  assert "job_data" in other_timeout.message
  assert other_timeout.kind == "other"


def test_info_progress_stage_stays_other() -> None:
  recs = parse_lines(fixture_lines(_SYNTH), _SIGS)
  stage = _by_sig(recs, "PROGRESS-STAGE")
  assert stage.kind == "other"
  assert stage.tokens["advancing"] == "false"
  assert stage.role == "worker:ingest"


def test_real_fixture_window() -> None:
  unparsed: list[str] = []
  recs = parse_lines(fixture_lines(_REAL), _SIGS, unparsed=unparsed)
  assert unparsed == []
  assert len(recs) == len(fixture_lines(_REAL))
  kinds = Counter(r.kind for r in recs)
  for kind in (
    "census",
    "status",
    "progress_day",
    "stage_enter",
    "stage_exit",
  ):
    assert kinds[kind] > 0, kind
  assert all(r.ts.tzinfo is not None for r in recs)
  assert [r.ts for r in recs] == sorted(r.ts for r in recs)
  census = [r for r in recs if r.kind == "census"]
  assert all(r.role == "reconstruct-coordinator" for r in census)
  assert all("total_completed" in r.tokens for r in census)
  enter = next(r for r in recs if r.kind == "stage_enter")
  assert enter.role == "day-close"
  assert set(enter.tokens) >= {"day", "stage"}
  progress = [r for r in recs if r.kind == "progress_day"]
  assert all(r.tokens["day"][:2] == "20" for r in progress)
  stage = _by_sig(recs, "PROGRESS-STAGE")
  assert stage.tokens["stage"] == "zstd_decompress"
  assert any(r.script == "listend" for r in recs)
  assert sum(1 for r in recs if r.kind in ("error", "forbidden")) == 0


def test_fixtures_stay_small() -> None:
  total = sum(p.stat().st_size for p in FIXTURES_DIR.iterdir())
  assert total < 200 * 1024, total


def test_parse_file_replaces_undecodable_bytes(tmp_path) -> None:
  path = tmp_path / "pipeline.log"
  path.write_bytes(
    b"2026-12-01T08:00:00Z [sync_timedb:main] comm=\xff\xfe x=1\n"
  )
  (rec,) = logparse.parse_file(path, _SIGS)
  assert rec.tokens["x"] == "1"
  assert "�" in rec.message

"""Unit tests for sync_timedb 10-minute progress report helpers."""

from __future__ import annotations

import ast
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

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


def test_format_status_idle_and_busy_kinds_only_filter_orphans():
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
  assert "busy=" not in line
  assert "orphan_inflight=day_close:2" in line
  assert "oldest_day=2025-05-05" in line


def test_report_due_is_false_until_the_interval():
  """A fresh window must not look due at its start time."""
  state = pr.ProgressReportState()
  # A real monotonic start such as 16020.190991501093 makes
  # (start + 600.0) - start round to just under 600.0; a whole-second start
  # keeps the sum exact, so the boundary assert below is deterministic.
  state._window_started_mono = 16020.0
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


def test_progress_state_set_fill_block():
  state = pr.reset_progress_state_for_tests()
  state.set_fill_block("skip_missing")
  assert state.fill_block() == "skip_missing"
  lines = state.emit_lines(
    band_ratios={},
    busy_kinds=[],
    census_inflight={},
    queue_depth_now={},
  )
  assert not any("fill_block=" in line for line in lines)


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


_DBLOAD_DIR = Path(pr.__file__).resolve().parent.parent


def _sync_timedb_modules() -> list[Path]:
  """Every sync_timedb* source module under hpcperfstats/dbload."""
  paths = sorted(_DBLOAD_DIR.glob("sync_timedb*.py"))
  paths += sorted((_DBLOAD_DIR / "lib").glob("sync_timedb*.py"))
  return paths


def _literal_keys(node: ast.expr) -> set[str]:
  """String literals a key argument can evaluate to (IfExp branches too)."""
  if isinstance(node, ast.Constant) and isinstance(node.value, str):
    return {node.value}
  if isinstance(node, ast.IfExp):
    return _literal_keys(node.body) | _literal_keys(node.orelse)
  return set()


def _key_arg(call: ast.Call, index: int) -> ast.expr | None:
  """Positional argument ``index`` or the ``key=`` keyword of ``call``."""
  for kw in call.keywords:
    if kw.arg == "key":
      return kw.value
  if len(call.args) > index:
    return call.args[index]
  return None


def _recorded_day_keys() -> dict[str, list[str]]:
  """
  Map each literal day key to the ``file:line`` sites that record it.

  Matches ``progress.record(day, key, ...)``, ``<x>.record_day(day, key,
  ...)`` and ``ledger.add(key, ...)`` (multi-line calls included).
  """
  sites: dict[str, list[str]] = defaultdict(list)
  for path in _sync_timedb_modules():
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
      if not isinstance(node, ast.Call):
        continue
      func = node.func
      if not isinstance(func, ast.Attribute):
        continue
      owner = func.value.id if isinstance(func.value, ast.Name) else ""
      if (func.attr, owner) == ("record", "progress") or (
        func.attr == "record_day"
      ):
        arg = _key_arg(node, 1)
      elif func.attr == "add" and owner == "ledger":
        arg = _key_arg(node, 0)
      else:
        continue
      if arg is None:
        continue
      for key in _literal_keys(arg):
        sites[key].append(f"{path.name}:{node.lineno}")
  return dict(sites)


def test_day_counter_keys_cover_all_record_calls():
  """E8: a recorded key missing from _DAY_COUNTER_KEYS is silently dropped."""
  sites = _recorded_day_keys()
  # The scan must see the known multi-line, IfExp and ledger.add callers.
  assert {"verify_failed", "gz_migrated", "gz_merged", "dead_letter"} <= set(
    sites
  )
  known = set(pr._DAY_COUNTER_KEYS)
  unknown = {k: v for k, v in sorted(sites.items()) if k not in known}
  assert not unknown, f"recorded keys missing from _DAY_COUNTER_KEYS: {unknown}"


def test_day_counter_keys_every_key_has_a_caller():
  """E8: a listed key nobody records is a token that can never appear."""
  sites = _recorded_day_keys()
  keys = list(pr._DAY_COUNTER_KEYS)
  assert len(keys) == len(set(keys)), "duplicate _DAY_COUNTER_KEYS entries"
  orphans = sorted(set(keys) - set(sites))
  assert not orphans, f"_DAY_COUNTER_KEYS with no caller: {orphans}"


def test_day_counter_keys_new_keys_reach_the_day_line():
  """E8: reconcile and legacy gz outcomes print on the day line."""
  ledger = pr.DayActivityLedger()
  for key in ("reconcile", "gz_migrated", "gz_merged"):
    ledger.add(key, 1)
  line = pr.format_day_progress_line("2026-01-01", ledger)
  assert "reconcile=1" in line
  assert "gz_migrated=1" in line
  assert "gz_merged=1" in line


def test_day_counter_keys_members_store_records_populate_counters(tmp_path):
  """E8: populate_wait / populate_degraded reach the day line."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
  )

  state = pr.reset_progress_state_for_tests()
  store = SyncTimedbArchiveMembersStore(str(tmp_path))
  store.set_ingest_tar_hot("2026-01-01", reason="populate_wait")
  store.set_ingest_tar_hot("2026-01-01", reason="populate_enqueue")
  store.set_degraded("2026-01-01")
  lines = state.emit_lines(
    band_ratios={},
    busy_kinds=[],
    census_inflight={},
    queue_depth_now={},
  )
  assert lines[0] == (
    "queue_orchestrator progress day=2026-01-01 populate_wait=1"
    " populate_degraded=1"
  )


def _touch_daily(daily, *names):
  for name in names:
    (daily / name).write_bytes(b"")


def test_rollup_archive_backlog_tokens(tmp_path):
  """E4: counts come from names alone, members are never read."""
  daily = tmp_path / "daily"
  daily.mkdir()
  _touch_daily(
    daily,
    "2026-01-01.tar.zst",  # finished day
    "2026-01-02.tar",  # open tar, seal-quiet
    "2026-01-03.tar",  # dual, seal-quiet
    "2026-01-03.tar.zst",
    "2026-01-04.tar.gz",  # legacy gz only, seal-quiet
    "2026-01-05.tar.gz",  # legacy gz beside zst
    "2026-01-05.tar.zst",
    "2026-01-09.tar",  # open tar, not quiet yet
    "2026-01-02.tar.fnctl.lock",
    "2026-01-02.tar.append_journal",
    ".sync_timedb_sealed_integrity.json",
    "notes.tar",
  )
  (daily / "2026-01-06.tar").mkdir()
  asked: list[tuple[date, str]] = []

  def quiet(day, tar):
    asked.append((day, tar))
    return day.day != 9

  counts = pr.scan_archive_backlog(str(daily), seal_quiet_fn=quiet)
  assert counts == {
    "days_open": 5,
    "days_seal_quiet": 4,
    "open_tar": 2,
    "dual_tar_zst": 1,
    "tar_gz": 2,
  }
  assert (date(2026, 1, 9), str(daily / "2026-01-09.tar")) in asked
  assert (
    pr.scan_archive_backlog(
      str(tmp_path / "missing"), seal_quiet_fn=lambda d, t: True
    )
    is None
  )


def test_rollup_archive_backlog_tokens_on_status_line(tmp_path):
  """E4: the 600 s status line prints every token, zeros included."""
  daily = tmp_path / "daily"
  daily.mkdir()
  _touch_daily(daily, "2000-01-01.tar", "2000-01-01.tar.zst")
  state = pr.ProgressReportState()
  emitted: list[str] = []
  kwargs = {
    "interval_s": 600.0,
    "band_ratios": {},
    "busy_kinds": [],
    "census_inflight": {},
    "queue_depth_now": {},
    "log_fn": lambda msg, flush=False: emitted.append(msg),
  }
  calls: list[int] = []

  def backlog():
    calls.append(1)
    return pr.scan_archive_backlog(str(daily), seal_quiet_fn=lambda d, t: True)

  assert not state.maybe_emit_and_reset(
    now_mono=state._window_started_mono, archive_backlog_fn=backlog, **kwargs
  )
  assert not calls, "no scan on a tick that does not emit"
  assert state.maybe_emit_and_reset(
    now_mono=state._window_started_mono + 601.0,
    archive_backlog_fn=backlog,
    **kwargs,
  )
  assert calls == [1]
  assert emitted[-1].endswith(
    " days_open=1 days_seal_quiet=1 open_tar=0 dual_tar_zst=1 tar_gz=0"
  )
  emitted.clear()
  assert state.maybe_emit_and_reset(
    now_mono=state._window_started_mono + 601.0,
    archive_backlog_fn=lambda: None,
    **kwargs,
  )
  assert "days_open=" not in emitted[-1]


def test_configured_archive_backlog_reads_ini_dir(tmp_path, monkeypatch):
  """E4: the default source scans the configured daily archive dir."""
  from hpcperfstats.dbload.lib import conf_parser as cfg

  _touch_daily(tmp_path, "2000-01-01.tar.gz")
  monkeypatch.setattr(cfg, "get_daily_archive_dir_path", lambda: str(tmp_path))
  monkeypatch.setattr(cfg, "get_sync_seal_quiet_hours", lambda: 60.0)
  assert pr.configured_archive_backlog() == {
    "days_open": 1,
    "days_seal_quiet": 1,
    "open_tar": 0,
    "dual_tar_zst": 0,
    "tar_gz": 1,
  }
  monkeypatch.setattr(cfg, "get_daily_archive_dir_path", lambda: "")
  assert pr.configured_archive_backlog() is None


def test_f2_row8_status_drops_tokens_the_census_carries():
  """F2 row 8: status keeps its own tokens; census-repeated ones are gone."""
  state = pr.reset_progress_state_for_tests()
  state.set_fill_block("claim_none")
  lines = state.emit_lines(
    band_ratios={
      "ingest_hot": {"inflight": 2, "queued": 9},
      "ingest_catchup": {"inflight": 1, "queued": 4},
      "append": {"inflight": 1, "queued": 3},
      "discover": {"inflight": 1, "queued": 1},
      "day_close": {"inflight": 4, "queued": 61},
    },
    busy_kinds=["ingest", "append", "discover"],
    census_inflight={"day_close": 2},
    queue_depth_now={},
    oldest_day="2025-05-05",
    oldest_age_s=86400,
    extra_meters={"rss_mib": 12},
  )
  status = [ln for ln in lines if ln.startswith("queue_orchestrator status ")]
  assert len(status) == 1
  keys = {t.split("=", 1)[0] for t in status[0].split()[2:]}
  assert keys >= {
    "ingest_hot",
    "ingest_catchup",
    "oldest_day",
    "oldest_age_s",
    "orphan_inflight",
    "rss_mib",
  }
  assert not keys & {"append", "discover", "day_close", "busy", "fill_block"}
  assert state.fill_block() == "claim_none"

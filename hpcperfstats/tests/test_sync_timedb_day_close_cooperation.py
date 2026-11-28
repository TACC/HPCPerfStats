"""Unit tests for day-close yield/defer cooperation (no live archive I/O)."""

from __future__ import annotations

import os
import time

import pytest

from hpcperfstats.dbload.lib import sync_timedb_day_close_cooperation as coop


@pytest.fixture(autouse=True)
def _clear_yield_state():
  # Current behavior: empty string normalizes to "." - clear both.
  coop.clear_day_close_yield("")
  coop.clear_day_close_yield(".")
  coop.clear_day_close_yield("/daily/2020-01-01.tar")
  yield
  coop.clear_day_close_yield("")
  coop.clear_day_close_yield(".")
  coop.clear_day_close_yield("/daily/2020-01-01.tar")


def test_tar_norm_empty_becomes_dot():
  """Empty tar paths normpath to '.' and are not treated as missing."""
  assert coop._tar_norm("") == os.path.normpath("")
  assert coop._tar_norm("") == "."
  assert coop._tar_norm(None) == "."


def test_signal_empty_tar_sets_dot_event():
  logs = []
  coop.signal_day_close_yield(
    "", reason="ingest_tar_hot", log_fn=lambda msg, **_k: logs.append(msg)
  )
  assert coop.day_close_yield_event_set("") is True
  assert coop.day_close_yield_event_set(".") is True
  assert any("yield signal tar=." in line for line in logs)


def test_signal_and_clear_named_tar():
  tar = "/daily/2020-01-01.tar"
  coop.signal_day_close_yield(tar, reason="populate_active", log_fn=None)
  assert coop.day_close_yield_event_set(tar) is True
  coop.clear_day_close_yield(tar)
  assert coop.day_close_yield_event_set(tar) is False


def test_day_close_yield_event_set_unknown_false():
  assert coop.day_close_yield_event_set("/daily/missing.tar") is False


def test_hot_path_sticky_yield_alone_does_not_abort(monkeypatch):
  tar = "/daily/2020-01-01.tar"
  coop.signal_day_close_yield(tar, reason="stale", log_fn=None)
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.calendar_date_from_daily_tar_path",
    lambda _p: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.ingest_tar_hot_for_day",
    lambda _d: False,
  )
  hot, reason = coop._hot_path_contention_reasons(tar, tgz_archive_dir="/tgz")
  assert hot is False
  assert reason == ""
  assert coop.day_close_yield_event_set(tar) is False


def test_hot_path_ingest_tar_hot(monkeypatch):
  tar = "/daily/2020-01-01.tar"
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.calendar_date_from_daily_tar_path",
    lambda _p: type("D", (), {"isoformat": lambda self: "2020-01-01"})(),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.ingest_tar_hot_for_day",
    lambda day: day == "2020-01-01",
  )
  hot, reason = coop.day_close_yield_requested(tar, tgz_archive_dir="/tgz")
  assert hot is True
  assert reason == "ingest_tar_hot"


def test_hot_path_populate_active(monkeypatch):
  tar = "/daily/2020-01-01.tar"
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.calendar_date_from_daily_tar_path",
    lambda _p: type("D", (), {"isoformat": lambda self: "2020-01-01"})(),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.ingest_tar_hot_for_day",
    lambda _d: False,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.archive_members_populate_owner_active_for_day",
    lambda day: day == "2020-01-01",
  )
  hot, reason = coop._hot_path_contention_reasons(tar, tgz_archive_dir="/tgz")
  assert hot is True
  assert reason == "populate_active"


def test_hot_path_complete_members_map_is_not_populate_active(monkeypatch):
  """H20d: a complete members map must not yield populate_active."""
  tar = "/daily/2020-01-01.tar"
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.calendar_date_from_daily_tar_path",
    lambda _p: type("D", (), {"isoformat": lambda self: "2020-01-01"})(),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.ingest_tar_hot_for_day",
    lambda _d: False,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.archive_members_populate_shows_progress_for_day",
    lambda day, tgz=None: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.archive_members_populate_owner_active_for_day",
    lambda _d: False,
  )
  hot, reason = coop._hot_path_contention_reasons(tar, tgz_archive_dir="/tgz")
  assert hot is False
  assert reason == ""


def test_should_poll_day_close_yield_boundary():
  now = time.monotonic()
  assert coop.should_poll_day_close_yield(now) is False
  assert (
    coop.should_poll_day_close_yield(
      now - coop.DAY_CLOSE_YIELD_POLL_SECONDS,
    )
    is True
  )


def test_check_day_close_yield_or_continue_skips_before_interval(monkeypatch):
  last = time.monotonic()
  monkeypatch.setattr(
    coop, "day_close_yield_requested", lambda *_a, **_k: (True, "x")
  )
  updated, requested = coop.check_day_close_yield_or_continue(
    "/daily/2020-01-01.tar",
    last_poll_monotonic=last,
  )
  assert updated == last
  assert requested is False


def test_check_day_close_yield_or_continue_raises(monkeypatch):
  monkeypatch.setattr(coop, "should_poll_day_close_yield", lambda _t: True)
  monkeypatch.setattr(
    coop,
    "day_close_yield_requested",
    lambda *_a, **_k: (True, "ingest_tar_hot"),
  )
  with pytest.raises(coop.DayCloseYieldError) as exc:
    coop.check_day_close_yield_or_continue(
      "/daily/2020-01-01.tar",
      last_poll_monotonic=0.0,
      phase="seal",
    )
  assert exc.value.reason == "ingest_tar_hot"
  assert exc.value.phase == "seal"


def test_janitor_yield_backoff_schedule_and_clear():
  """Yield reclaim backoff doubles from 30 s, caps at 300 s, clears on ACK."""
  tracker = coop.JanitorDeferTracker()
  tar = "/daily/2020-01-01.tar"
  now = 1_000_000.0
  orig = time.time
  try:
    time.time = lambda: now
    tracker.record_yield_backoff(tar)
    assert tracker.yield_backoff_active(tar, now=now + 29.9) is True
    assert tracker.yield_backoff_active(tar, now=now + 30.1) is False
    for _ in range(10):
      tracker.record_yield_backoff(tar)
    assert tracker.yield_backoff_active(tar, now=now + 299.9) is True
    assert tracker.yield_backoff_active(tar, now=now + 300.1) is False
  finally:
    time.time = orig
  assert tracker.yield_backoff_active("/missing.tar", now=now) is False
  tracker.clear_tar(tar)
  assert tracker.yield_backoff_active(tar, now=now) is False


def test_day_close_yield_ends_when_populate_waiter_times_out(
  tmp_path, monkeypatch
):
  """Starvation bound: a waiter's ``ingest_tar_hot`` lives only as long as
  its bounded populate wait, so day_close stops yielding afterwards even
  when the populate never completes.
  """
  from hpcperfstats.dbload.lib import (
    sync_timedb_archive_helpers as helpers,
    sync_timedb_archive_members_coord as coord,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
    set_process_archive_members_store,
  )

  tar = str(tmp_path / "2020-01-01.tar")
  seen = {}
  monkeypatch.setattr(
    helpers, "daily_archive_populate_source_exists", lambda _c: True
  )
  monkeypatch.setattr(
    coord, "wait_for_daily_tar_restore_before_populate", lambda *_a, **_k: None
  )
  monkeypatch.setattr(
    coord, "_enqueue_or_run_archive_members_populate", lambda *_a: None
  )

  def _wait_times_out(*_a, **_k):
    seen["during"] = coop.day_close_yield_requested(tar)
    return None

  monkeypatch.setattr(coord, "wait_for_complete_members", _wait_times_out)
  set_process_archive_members_store(
    SyncTimedbArchiveMembersStore(str(tmp_path))
  )
  try:
    with pytest.raises(coord.ArchiveMembersStoreUnavailableError):
      coord.request_archive_members_populate_and_wait(tar + ".zst")
    assert seen["during"] == (True, "ingest_tar_hot")
    assert coop.day_close_yield_requested(tar) == (False, "")
  finally:
    set_process_archive_members_store(None)


def test_daily_tar_janitor_mutation_restore_and_disqualified(monkeypatch):
  tar = "/daily/2020-01-01.tar"
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.calendar_date_from_daily_tar_path",
    lambda _p: type("D", (), {"isoformat": lambda self: "2020-01-01"})(),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.daily_tar_restore_in_progress_for_day",
    lambda day: day == "2020-01-01",
  )
  defer, reason = coop.daily_tar_janitor_mutation_should_defer(
    tar,
    tgz_archive_dir="/tgz",
    disqualified_daily_tars=set(),
  )
  assert defer is True
  assert reason == "daily_tar_restore"

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.daily_tar_restore_in_progress_for_day",
    lambda _d: False,
  )
  monkeypatch.setattr(
    coop, "_hot_path_contention_reasons", lambda *_a, **_k: (False, "")
  )
  defer, reason = coop.daily_tar_janitor_mutation_should_defer(
    tar,
    tgz_archive_dir="/tgz",
    disqualified_daily_tars={os.path.normpath(tar)},
  )
  assert defer is True
  assert reason == "inflight_append"


def test_daily_tar_janitor_chunk_in_progress_day(monkeypatch):
  tar = "/daily/2020-01-01.tar"
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.calendar_date_from_daily_tar_path",
    lambda _p: type("D", (), {"isoformat": lambda self: "2020-01-01"})(),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.daily_tar_restore_in_progress_for_day",
    lambda _d: False,
  )
  monkeypatch.setattr(
    coop, "_hot_path_contention_reasons", lambda *_a, **_k: (False, "")
  )
  defer, reason = coop.daily_tar_janitor_mutation_should_defer(
    tar,
    tgz_archive_dir="/tgz",
    disqualified_daily_tars=set(),
    chunk_in_progress=True,
    chunk_day_tokens={"2020-01-01"},
  )
  assert defer is True
  assert reason == "chunk_in_progress_day"


def test_log_helpers_none_log_fn_no_raise():
  coop.log_janitor_day_close_defer("/t", phase="seal", reason="x", log_fn=None)
  coop.log_janitor_day_close_yield("/t", phase="seal", reason="x", log_fn=None)
  logs = []
  coop.log_janitor_day_close_defer(
    "/t",
    phase="seal",
    reason="x",
    log_fn=lambda msg, **_k: logs.append(msg),
  )
  assert logs


def test_tar_drop_removes_append_journal(tmp_path, monkeypatch):
  """Dropping ``<day>.tar`` also drops its append journal (never orphaned)."""
  import hashlib
  import json

  from hpcperfstats.dbload.lib import (
    sync_timedb_archive_helpers as helpers,
    sync_timedb_tar_clone_append as tca,
  )

  tar = tmp_path / "2026-07-31.tar"
  tar.write_bytes(bytes(10240))
  zst = tmp_path / "2026-07-31.tar.zst"
  zst.write_bytes(b"sealed")
  st_ = os.stat(tar)
  open(tca.journal_path(str(tar)), "w").write(
    json.dumps(
      {
        "old_end": 0,
        "old_size": 10240,
        "st_dev": st_.st_dev,
        "st_ino": st_.st_ino,
        "tail_sha256": hashlib.sha256(b"").hexdigest(),  # empty prefix
      }
    )
  )
  monkeypatch.setattr(
    helpers,
    "_iter_archive_validation_results_stream",
    lambda targets, **_k: iter([(t, True, {}) for t in targets]),
  )
  helpers.remove_verified_uncompressed_daily_tars(
    str(tmp_path), log_fn=None, remaining_raw_by_gz={}
  )
  assert not tar.exists()
  assert not os.path.exists(tca.journal_path(str(tar)))
  assert zst.exists()

"""Every seal waits until its day has been quiet for sync_seal_quiet_hours.

hpcperfstats01/02 T2 (2026-12-10): late raw for already sealed days (monitor
nodes delivering 1-2 days late) reopened 2-3 TB days and resealed them after
every append batch (3-10 h each, ~85 h of sealing per day with 2 slots on
02), because day close was gated only by the wall-clock age of the day. On
02 sealed-only days with one late file waiting for its restore ran a no-op
day_close cycle every ~5 min. One rule now gates every seal and reseal: no
ingest or append work held for the day, and ``sync_seal_quiet_hours`` since
the later of the day's end and its last member-writing append (a stamp in
the job store snapshot that only appends move).
"""

from __future__ import annotations

import ast
import os
import time
from concurrent.futures import Future
from datetime import date
from pathlib import Path

import pytest

from hpcperfstats.dbload.lib import (
  sync_timedb_archive_helpers as ah,
  sync_timedb_job_reconstruct as jr,
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
  note_day_remainder,
  reset_day_remainder_for_tests,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.tests.test_sync_timedb_seal_after_full_discover import (
  _seal_harness,
)

DAY = date(2020, 1, 10)
DAY_TOK = DAY.isoformat()
END = jr.day_end_epoch(DAY)
DBLOAD = Path(qo.__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean_process_state(monkeypatch):
  reset_day_remainder_for_tests()
  qo._SEAL_QUIET_LOG_STATE.clear()
  qo._DAY_CLOSE_VACATE_LOG_STATE.clear()
  qo._BOOT_FULL_DISCOVER_PENDING.clear()
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.conf_parser.get_sync_seal_quiet_hours",
    lambda: 24.0,
  )
  yield
  reset_day_remainder_for_tests()
  qo._SEAL_QUIET_WAIT_DAYS = 0


def _store(tmp_path: Path) -> SyncTimedbJobStore:
  store = SyncTimedbJobStore(str(tmp_path / "archive"))
  jq.reset_job_queue_script_cache_for_tests()
  return store


def test_seal_deferred_while_an_append_is_pending(tmp_path):
  """Queued, claimed or parked ingest/append work for the day, or a live
  dead letter, keeps the day unquiet however old its last append is.
  """
  store = _store(tmp_path)
  store.note_day_appended(DAY_TOK, END - 3600)
  now = END + 100 * 3600
  assert jr.day_seal_wait_reason(DAY, job_store=store, now=now) == ""
  for kind in (jq.JOB_KIND_APPEND, jq.JOB_KIND_INGEST):
    note_day_remainder(kind, DAY_TOK, 1)
    assert (
      jr.day_seal_wait_reason(DAY, job_store=store, now=now) == "append_pending"
    )
    note_day_remainder(kind, DAY_TOK, -1)
  raw = f"/raw/h/{int(END) - 3600}"
  jq.upsert_queue_dead_letter(
    store.archive_dir,
    kind=jq.JOB_KIND_APPEND,
    identity=raw,
    attempt=1,
    reason="space_park",
  )
  assert (
    jr.day_seal_wait_reason(DAY, job_store=store, now=now) == "append_pending"
  )
  store.close()


def test_seal_deferred_within_quiet_hours_of_last_append(tmp_path):
  store = _store(tmp_path)
  last = END + 48 * 3600
  store.note_day_appended(DAY_TOK, last)
  for now in (END + 30 * 3600, last + 23.9 * 3600):
    assert jr.day_seal_wait_reason(DAY, job_store=store, now=now) == (
      "quiet_wait"
    )
  store.close()


def test_day_seals_after_quiet_hours(tmp_path):
  store = _store(tmp_path)
  last = END + 48 * 3600
  store.note_day_appended(DAY_TOK, last)
  assert jr.day_seal_wait_reason(
    DAY, job_store=store, now=last + 24 * 3600
  ) == ("")
  # A day still in progress, or ended less than the quiet hours ago, never is.
  assert jr.day_seal_wait_reason(DAY, now=END - 1) == "quiet_wait"
  assert jr.day_seal_wait_reason(DAY, now=END + 23 * 3600) == "quiet_wait"
  assert jr.day_seal_wait_reason(DAY, now=END + 24 * 3600) == ""
  store.close()


def test_last_append_survives_restart(tmp_path):
  store = _store(tmp_path)
  store.note_day_appended(DAY_TOK, END + 5.0)
  store.persist(force=True)
  store.close()
  again = _store(tmp_path)
  assert again.day_last_append(DAY_TOK) == END + 5.0
  again.close()


def test_union_rebuild_does_not_reset_last_append(tmp_path):
  """A tar rewrite that is not an append (union rebuild, dedupe, restore)
  moves the tar mtime, never the stamp, so the quiet clock keeps running.
  """
  store = _store(tmp_path)
  tar = tmp_path / f"{DAY_TOK}.tar"
  tar.write_bytes(b"x")
  store.note_day_appended(DAY_TOK, END)
  now = END + 30 * 3600
  os.utime(tar, (now - 60, now - 60))
  assert (
    jr.day_seal_wait_reason(DAY, job_store=store, tar_path=str(tar), now=now)
    == ""
  )
  callers = set()
  for path in DBLOAD.rglob("*.py"):
    tree = ast.parse(path.read_text())
    for fn in ast.walk(tree):
      if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
        continue
      for node in ast.walk(fn):
        if (
          isinstance(node, ast.Attribute) and node.attr == "note_day_appended"
        ) or (
          isinstance(node, ast.Constant) and node.value == "note_day_appended"
        ):
          callers.add(f"{path.name}:{fn.name}")
  assert callers == {
    "sync_timedb_queue_orchestrator.py:_drain_append_ready",
    "sync_timedb_job_reconstruct.py:day_seal_wait_reason",
  }
  store.close()


def test_missing_last_append_falls_back_to_tar_mtime_and_pins_it(tmp_path):
  """Days appended before the stamp existed use the open tar's mtime (never
  older than the last append) and pin it, so a later rewrite cannot move it.
  """
  store = _store(tmp_path)
  tar = tmp_path / f"{DAY_TOK}.tar"
  tar.write_bytes(b"x")
  mtime = END + 10 * 3600
  os.utime(tar, (mtime, mtime))
  now = mtime + 23 * 3600
  assert (
    jr.day_seal_wait_reason(DAY, job_store=store, tar_path=str(tar), now=now)
    == "quiet_wait"
  )
  assert store.day_last_append(DAY_TOK) == mtime
  os.utime(tar, (now, now))
  assert (
    jr.day_seal_wait_reason(
      DAY, job_store=store, tar_path=str(tar), now=mtime + 24 * 3600
    )
    == ""
  )
  store.close()


def _reseal_day(tmp_path: Path) -> tuple[Path, Path]:
  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / f"{DAY_TOK}.tar"
  tar.write_bytes(b"x")
  (daily / f"{DAY_TOK}.tar.zst").write_bytes(b"z")
  return daily, tar


def test_reseal_of_sealed_day_follows_the_quiet_rule(tmp_path, monkeypatch):
  """A sealed day restored for a late append (tar + zst) is not claimed past
  job entry while its last append is younger than the quiet hours: no
  verify, merge, dedupe or seal runs.
  """
  store = _store(tmp_path)
  daily, tar = _reseal_day(tmp_path)
  store.note_day_appended(DAY_TOK, time.time() - 3600)
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a, **k: False
  )

  def _boom(*_a, **_k):
    raise AssertionError("no day_close work before the day is quiet")

  monkeypatch.setattr(qo, "_day_close_migrate_legacy_gz", _boom)
  monkeypatch.setattr(jr, "day_close_is_complete", _boom)
  monkeypatch.setattr(ah, "seal_dirty_daily_archives", _boom)
  logs: list[str] = []
  out = qo._run_day_close_job(
    str(tar),
    tgz_archive_dir=str(daily),
    archive_data_dir=store.archive_dir,
    job_store=store,
    log_fn=lambda msg, **_k: logs.append(str(msg)),
  )
  assert out == "deferred_quiet"
  assert logs == [
    f"queue_orchestrator day_close seal_quiet_wait day={DAY_TOK}"
    " reason=quiet_wait"
  ]
  store.close()


def test_seal_stage_rechecks_quiet_and_holds_no_restore(tmp_path, monkeypatch):
  """Quiet at claim, an append lands during the claim: the seal stage
  defers before it claims a seal slot, so the day never becomes a seal-slot
  waiter and holds no sealed-day restore (DE-46).
  """
  claim, calls, logs = _seal_harness(tmp_path, monkeypatch)
  answers = iter(["", "append_pending"])
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: next(answers))
  slot_claims: list[str] = []
  monkeypatch.setattr(
    qo, "try_claim_seal_slot", lambda tar: slot_claims.append(tar) or False
  )
  assert claim() == "deferred_quiet"
  assert calls == []
  assert slot_claims == []
  assert ah.live_seal_slot_waiter_count() == 0
  assert any(
    "stage=seal result=yielded reason=seal_quiet_append_pending" in m
    for m in logs
  )


def test_sealed_only_day_with_parked_append_is_not_claimed(
  tmp_path, monkeypatch
):
  """hpcperfstats02 2026-12-10: a sealed-only day (no open tar) whose one
  late raw file waits for its append ran day_close every ~5 min. With the
  append held for the day it is not enqueued at all; the scan counts it in
  ``seal_quiet_wait=`` and logs one rate-limited deferral line.
  """
  store = _store(tmp_path)
  daily = tmp_path / "daily"
  daily.mkdir()
  (daily / f"{DAY_TOK}.tar.zst").write_bytes(b"z")
  manifests = Path(store.archive_dir) / ".sync_timedb_day_raw_removal"
  manifests.mkdir(parents=True)
  (manifests / f"{DAY_TOK}.json").write_text("{}")
  monkeypatch.setattr(qo, "_sealed_only_day_manifest_open", lambda _p: True)
  note_day_remainder(jq.JOB_KIND_APPEND, DAY_TOK, 1)
  for _ in range(3):
    n = qo._enqueue_day_closes_for_daily_dir(
      store, tgz_archive_dir=str(daily), archive_data_dir=store.archive_dir
    )
    assert n == 0
  assert store.queued_count(jq.JOB_KIND_DAY_CLOSE) == 0
  assert qo._SEAL_QUIET_WAIT_DAYS == 1
  assert " seal_quiet_wait=1" in qo.format_legacy_gz_census_token()
  waits = list(_QUIET_LINES)
  assert len(waits) == 1
  assert waits[0].endswith(f"day={DAY_TOK} reason=append_pending")
  note_day_remainder(jq.JOB_KIND_APPEND, DAY_TOK, -1)
  assert (
    qo._enqueue_day_closes_for_daily_dir(
      store, tgz_archive_dir=str(daily), archive_data_dir=store.archive_dir
    )
    == 1
  )
  assert qo._SEAL_QUIET_WAIT_DAYS == 0
  store.close()


_QUIET_LINES: list[str] = []


@pytest.fixture(autouse=True)
def _capture_log_print(monkeypatch):
  _QUIET_LINES.clear()
  monkeypatch.setattr(
    qo,
    "log_print",
    lambda msg, **_k: (
      _QUIET_LINES.append(str(msg)) if "seal_quiet_wait" in str(msg) else None
    ),
  )


def test_deferred_quiet_is_dropped_and_rescanned(tmp_path):
  """INV-NEG: ``deferred_quiet`` ACKs the claim (no requeue churn, no
  attempt); the vacate line is rate-limited; the daily-dir scan enqueues
  the day again once it is quiet (bounded retry: every idle pass).
  """
  store = _store(tmp_path)
  daily, tar = _reseal_day(tmp_path)
  ident = str(tar)
  logs: list[str] = []
  for i in range(3):
    jq.enqueue_list_job(store, kind=jq.JOB_KIND_DAY_CLOSE, identity=ident)
    claim = jq.claim_list_job(
      store, kind=jq.JOB_KIND_DAY_CLOSE, owner_token=f"n:h:b:{i}", ttl_s=60
    )
    fut: Future = Future()
    fut.set_result("deferred_quiet")
    qo._drain_day_close_ready(
      store,
      inflight={ident: fut},
      leases={ident: claim},
      archive_data_dir=store.archive_dir,
      log_fn=lambda msg, **_k: logs.append(str(msg)),
    )
    assert store.queued_count(jq.JOB_KIND_DAY_CLOSE) == 0
    assert store.inflight_count(jq.JOB_KIND_DAY_CLOSE) == 0
  assert jq.read_job_payload_field(
    store, kind=jq.JOB_KIND_DAY_CLOSE, identity=ident, name="attempt"
  ) in (None, "", "0")
  assert len([m for m in logs if "outcome=deferred_quiet" in m]) == 1
  os.utime(tar, (END, END))
  assert (
    qo._enqueue_day_closes_for_daily_dir(
      store, tgz_archive_dir=str(daily), archive_data_dir=store.archive_dir
    )
    == 1
  )
  store.close()


class _Ready:
  def __init__(self, outcome):
    self._outcome = outcome

  def ready(self):
    return True

  def get(self, timeout=0):
    del timeout
    return self._outcome


class _Claim:
  kind = jq.JOB_KIND_APPEND
  identity = "/raw/a"
  owner_token = "tok"


@pytest.mark.parametrize("appended", [0, 3])
def test_append_drain_stamps_only_member_writing_appends(
  tmp_path, monkeypatch, appended
):
  from hpcperfstats.dbload.sync_timedb import ArchiveAppendOutcome

  monkeypatch.setattr(qo.jq, "ack_job", lambda *a, **k: True)
  monkeypatch.setattr(
    qo.jr, "enqueue_cheap_day_close_if_needed", lambda *a, **k: False
  )
  store = _store(tmp_path)
  tar = f"/d/{DAY_TOK}.tar"
  before = time.time()
  qo._drain_append_ready(
    store,
    inflight={tar: _Ready(ArchiveAppendOutcome(appended=appended))},
    claims={tar: _Claim()},
    tgz_archive_dir="/d",
    archive_data_dir=store.archive_dir,
  )
  stamp = store.day_last_append(DAY_TOK)
  if appended:
    assert stamp is not None and stamp >= before
  else:
    assert stamp is None
  store.close()


def test_complete_day_close_forgets_the_stamp_once_the_tar_is_gone(tmp_path):
  store = _store(tmp_path)
  ident = str(tmp_path / f"{DAY_TOK}.tar")
  store.note_day_appended(DAY_TOK, END)
  jq.enqueue_list_job(store, kind=jq.JOB_KIND_DAY_CLOSE, identity=ident)
  claim = jq.claim_list_job(
    store, kind=jq.JOB_KIND_DAY_CLOSE, owner_token="n:h:b:1", ttl_s=60
  )
  fut: Future = Future()
  fut.set_result("complete")
  qo._drain_day_close_ready(
    store,
    inflight={ident: fut},
    leases={ident: claim},
    archive_data_dir=store.archive_dir,
    log_fn=lambda *a, **k: None,
  )
  assert store.day_last_append(DAY_TOK) is None
  store.close()


@pytest.mark.parametrize(
  ("pressure", "age_days", "pending", "want"),
  [
    (True, 3, 0, ""),
    (True, 2.9, 0, "quiet_wait"),
    (True, 5, 1, "append_pending"),
    (False, 5, 0, "quiet_wait"),
  ],
)
def test_pressure_seals_an_old_idle_day_without_the_quiet_wait(
  tmp_path, monkeypatch, pressure, age_days, pending, want
):
  """hpcperfstats02 2026-12-21: days 12-06..12-19 got appends every day, so
  the quiet clock restarted daily, nothing sealed and the disk filled. Under
  space pressure a day older than ``sync_space_pressure_seal_min_age_days``
  with no work held is quiet even right after an append; a younger day, a
  day with held work, or any day without pressure keeps the quiet wait.
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp

  monkeypatch.setattr(sp, "under_pressure", lambda *_a, **_k: pressure)
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.conf_parser.get_sync_space_pressure_seal_min_age_days",
    lambda: 3,
  )
  store = _store(tmp_path)
  now = END + age_days * 86400
  store.note_day_appended(DAY_TOK, now - 600)
  if pending:
    note_day_remainder(jq.JOB_KIND_APPEND, DAY_TOK, pending)
  assert jr.day_seal_wait_reason(DAY, job_store=store, now=now) == want
  store.close()


def test_enqueue_day_close_returns_false_on_dedupe_hit(tmp_path):
  """hpcperfstats01 2026-12-22: ``enqueue_day_close_if_needed`` returned True
  when the job-store dedupe skipped an identity already queued, so every
  ~5 s reconstruct pass counted ``reconstruct_enq=`` for a day whose reseal
  was running. Only a real push returns True."""
  store = _store(tmp_path)
  tar = str(tmp_path / f"{DAY_TOK}.tar")
  kwargs = {"calendar_day": DAY, "filesystem_complete": False}
  assert jr.enqueue_day_close_if_needed(store, tar, seal_quiet=True, **kwargs)
  assert not jr.enqueue_day_close_if_needed(
    store, tar, seal_quiet=True, **kwargs
  )
  assert store.queued_count(jq.JOB_KIND_DAY_CLOSE) == 1
  store.close()


def test_daily_dir_scan_counts_a_queued_day_once(tmp_path, monkeypatch):
  store = _store(tmp_path)
  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / f"{DAY_TOK}.tar"
  tar.write_bytes(b"t")
  os.utime(tar, (END, END))
  recorded: list[tuple[str, str]] = []
  monkeypatch.setattr(
    qo.progress, "record", lambda day, key, _n: recorded.append((day, key))
  )

  def scan() -> int:
    return qo._enqueue_day_closes_for_daily_dir(
      store, tgz_archive_dir=str(daily), archive_data_dir=store.archive_dir
    )

  assert scan() == 1
  assert scan() == 0
  assert recorded.count((DAY_TOK, "reconstruct_enq")) == 1
  assert recorded.count((DAY_TOK, "incomplete_seen")) == 1
  store.close()

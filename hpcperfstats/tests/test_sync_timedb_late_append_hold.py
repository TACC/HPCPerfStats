"""Late-segment hold of sealed-day restores at append dispatch.

hpcperfstats02 2026-12-15: replayed old samples keep arriving for days whose
tar was sealed and dropped; each late segment restored the whole multi-TB
day. The append dispatch now parks such a restore while the day's parked
bytes are under ``LATE_HOLD_MAX_SEALED_FRACTION`` of its sealed size, for at
most ``LATE_HOLD_MAX_FACTOR`` x ``sync_seal_quiet_hours`` from a persisted
first pending time.
"""

from __future__ import annotations

import json
import os
import time

from hpcperfstats.dbload.lib import (
  sync_timedb_archive_helpers as ah,
  sync_timedb_job_store as jq,
  sync_timedb_late_append_hold as lah,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.tests.sync_timedb_append_reset import reset_append_day_lists

DAY = "2026-11-16"
SEALED_BYTES = 1000
QUIET_HOURS = 24.0


def _setup(monkeypatch, tmp_path, raw_bytes: int):
  """Park one late raw file for a sealed, tar-dropped day; return submit."""
  reset_append_day_lists()
  daily = tmp_path / "daily"
  archive = tmp_path / "archive"
  daily.mkdir()
  archive.mkdir()
  (daily / f"{DAY}.tar.zst").write_bytes(b"z" * SEALED_BYTES)
  raw = tmp_path / "raw" / DAY / "late"
  raw.parent.mkdir(parents=True)
  raw.write_bytes(b"r" * raw_bytes)
  qo._APPEND_DAY_LISTS.add(
    DAY,
    jq.ClaimedJob(
      kind=jq.JOB_KIND_APPEND,
      identity=str(raw),
      owner_token="n:h:b:1",
      deadline=1.0e9,
      score=0.0,
    ),
  )
  monkeypatch.setattr(
    qo,
    "daily_tar_path_for_stats_path",
    lambda p, d: f"{d}/{p.split('/')[-2]}.tar",
  )
  monkeypatch.setattr(qo, "_discover_bg_is_busy", lambda: False)
  monkeypatch.setattr(qo, "_append_batch_need", lambda *_a: 0)
  monkeypatch.setattr(ah, "_SEAL_SLOTS_HELD", set())
  monkeypatch.setattr(ah, "_SEAL_SLOT_WAITERS", {})
  monkeypatch.setattr(ah.cfg, "get_archive_seal_parallel_workers", lambda: 1)
  monkeypatch.setattr(ah, "log_print", lambda *_a, **_k: None)
  monkeypatch.setattr(lah.cfg, "get_archive_dir_path", lambda: str(archive))
  monkeypatch.setattr(lah.cfg, "get_sync_seal_quiet_hours", lambda: QUIET_HOURS)
  logged: list[str] = []
  monkeypatch.setattr(lah, "log_print", lambda m, **_k: logged.append(m))
  submitted: list[str] = []

  class _Pool:
    def apply_async(self, _fn, args):
      submitted.append(os.path.basename(args[0][0]))
      return object()

  def submit() -> int:
    return qo._try_submit_pending_append_days(
      client=SyncTimedbJobStore(""),
      cap=4,
      inflight={},
      claims={},
      archive_pool=_Pool(),
      tgz_archive_dir=str(daily),
      batch_size=4,
      allow_partial=True,
      allowed_day=qo.space.ALL_DAYS,
    )

  sidecar = archive / ".sync_timedb_late_append_hold.json"
  return submit, submitted, sidecar, daily, logged


def _entries(sidecar) -> dict:
  return json.loads(sidecar.read_text())["entries"]


def test_late_hold_parks_a_restore_under_the_sealed_fraction(
  monkeypatch, tmp_path
):
  """50 late bytes against a 1000-byte sealed day: the restore waits."""
  submit, submitted, sidecar, _daily, logged = _setup(
    monkeypatch, tmp_path, raw_bytes=50
  )
  assert submit() == 0
  assert submitted == []
  assert qo._APPEND_DAY_LISTS.peek_len(DAY) == 1
  assert DAY in _entries(sidecar)
  assert qo.format_append_writers_census_token().endswith(" late_held=1")
  assert any(m.startswith(f"append late_hold begin day={DAY}") for m in logged)


def test_late_hold_releases_at_the_sealed_fraction(monkeypatch, tmp_path):
  """100 late bytes is 10% of the sealed size: one restore appends them."""
  submit, submitted, _sidecar, _daily, logged = _setup(
    monkeypatch, tmp_path, raw_bytes=100
  )
  assert submit() == 1
  assert submitted == [f"{DAY}.tar"]
  assert qo.format_append_writers_census_token().endswith(" late_held=0")
  assert any("reason=fraction" in m for m in logged)


def test_late_hold_releases_after_max_hold_from_persisted_first_pending(
  monkeypatch, tmp_path
):
  """A first pending time older than 2 x quiet hours releases the restore."""
  submit, submitted, sidecar, _daily, logged = _setup(
    monkeypatch, tmp_path, raw_bytes=50
  )
  old = time.time() - lah.LATE_HOLD_MAX_FACTOR * QUIET_HOURS * 3600 - 5
  sidecar.write_text(json.dumps({"schema_version": 1, "entries": {DAY: old}}))
  assert submit() == 1
  assert submitted == [f"{DAY}.tar"]
  assert any("reason=max_hold" in m for m in logged)
  assert _entries(sidecar)[DAY] == old, "kept until the tar exists again"


def test_late_hold_first_pending_survives_a_restart(monkeypatch, tmp_path):
  """A restart reloads the first pending time instead of starting over."""
  submit, _submitted, sidecar, _daily, _logged = _setup(
    monkeypatch, tmp_path, raw_bytes=50
  )
  assert submit() == 0
  first = _entries(sidecar)[DAY]
  monkeypatch.setitem(lah._STATE, "path", None)
  monkeypatch.setitem(lah._STATE, "entries", {})
  assert submit() == 0
  assert _entries(sidecar)[DAY] == first


def test_late_hold_cleared_once_the_day_is_restored(monkeypatch, tmp_path):
  """The tar restored for another reason: the batch submits, entry dropped."""
  submit, submitted, sidecar, daily, _logged = _setup(
    monkeypatch, tmp_path, raw_bytes=50
  )
  assert submit() == 0
  (daily / f"{DAY}.tar").write_bytes(b"t" * 10240)
  assert submit() == 1
  assert submitted == [f"{DAY}.tar"]
  assert DAY not in _entries(sidecar)


def test_late_hold_unreadable_sidecar_reads_as_empty(monkeypatch, tmp_path):
  """A broken sidecar starts the day's hold now (no crash, no release)."""
  submit, _submitted, sidecar, _daily, _logged = _setup(
    monkeypatch, tmp_path, raw_bytes=50
  )
  sidecar.write_text("{not json")
  assert submit() == 0
  assert DAY in _entries(sidecar)


def test_released_late_restore_still_waits_for_seal_waiters(
  monkeypatch, tmp_path
):
  """DE-46 unchanged: a released restore stays parked while a seal waits."""
  submit, submitted, _sidecar, daily, _logged = _setup(
    monkeypatch, tmp_path, raw_bytes=100
  )
  holder = daily / "2026-10-18.tar"
  waiter = daily / "2026-10-19.tar"
  for tar in (holder, waiter):
    tar.write_bytes(b"t" * 10240)
  assert ah.try_claim_seal_slot(str(holder))
  assert not ah.try_claim_seal_slot(str(waiter))
  assert submit() == 0
  assert submitted == []
  token = qo.format_append_writers_census_token()
  assert token.endswith(" restore_held=1 late_held=0")


def test_late_hold_never_applies_without_a_sealed_copy_or_with_a_tar(
  monkeypatch, tmp_path
):
  """Only a sealed, tar-dropped day can hold."""
  monkeypatch.setattr(lah.cfg, "get_archive_dir_path", lambda: str(tmp_path))
  tar = tmp_path / f"{DAY}.tar"
  assert not lah.late_hold(DAY, str(tar), 0)
  (tmp_path / f"{DAY}.tar.zst").write_bytes(b"z" * SEALED_BYTES)
  tar.write_bytes(b"t" * 10240)
  assert not lah.late_hold(DAY, str(tar), 0)

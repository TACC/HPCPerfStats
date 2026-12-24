"""Day-close does not seal until this boot's whole-archive discover finishes.

The seal can only see raw the manifest and the queues know about; it never
walks the disk (H19/H22/H24). Until the boot whole-archive walk has visited
every host, a day can still have never-ingested raw on disk that nothing
knows about, and sealing it means a 20-40 GB reseal when the walk finds it
(hpcperfstats04 2026-10-29: 09-22/09-28/09-29/10-06 resealed after the walk
reached c102-004/c102-005).
"""

import contextlib
import os
import tarfile
import time
from datetime import datetime

import pytest

from hpcperfstats.dbload.lib import (
  sync_timedb_archive_helpers as ah,
  sync_timedb_day_raw_removal as drr,
  sync_timedb_job_discover as jd,
  sync_timedb_job_reconstruct as jr,
  sync_timedb_job_store as jq,
  sync_timedb_queue_orchestrator as qo,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore

_REAL_SEAL_DIRTY = ah.seal_dirty_daily_archives


@pytest.fixture(autouse=True)
def _clear_boot_flag():
  qo._BOOT_FULL_DISCOVER_PENDING.clear()
  yield
  qo._BOOT_FULL_DISCOVER_PENDING.clear()


def _seal_harness(tmp_path, monkeypatch):
  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / "2020-01-10.tar"
  # Raw archive and daily archive are separate trees (as on the sites).
  raw_in = tmp_path / "archive" / "h" / "1578657600"
  raw_in.parent.mkdir(parents=True)
  raw_in.write_text("in tar")
  with tarfile.open(tar, "w") as tf:
    tf.add(str(raw_in), arcname=str(raw_in).lstrip("/"))
  ah.invalidate_mutable_tar_authority_members(str(tar))
  monkeypatch.setattr(jr, "day_close_is_complete", lambda *a, **k: False)
  monkeypatch.setattr(jr, "day_seal_wait_reason", lambda *a, **k: "")
  monkeypatch.setattr(
    qo, "_day_close_append_or_hot_active", lambda *a, **k: False
  )
  calls = []
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.seal_dirty_daily_archives",
    lambda *a, **k: calls.append(k["only_when_no_remaining_raw"]),
  )

  class _Coord:
    def __init__(self, **_kw):
      pass

    def phase(self, _t):
      return "verification_complete"

    def run_pre_seal_verify_sync(self, _t):
      return True

    def run_post_seal_verify_sync(self, _t):
      return False

    def apply_batch_delete(self, _t):
      return 0

    def has_closed_raw_on_disk(self, _t):
      return True

    def closed_raw_paths_on_disk(self, _t):
      return [str(raw_in)]

    def remaining_raw_paths_blocking_tar_drop(self, _t):
      return {str(tar) + ".zst": [str(raw_in)]}

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.DayRawRemovalCoordinator",
    _Coord,
  )
  # _run_day_close_job imports reconcile from the helpers module per call.
  monkeypatch.setattr(
    ah, "reconcile_open_tar_with_sealed_zst", lambda *a, **k: None
  )
  logs = []

  def _claim():
    return qo._run_day_close_job(
      "2020-01-10",
      tgz_archive_dir=str(daily),
      archive_data_dir=str(tmp_path / "archive"),
      log_fn=lambda msg, **_k: logs.append(msg),
    )

  return _claim, calls, logs


def test_seal_yields_while_boot_full_discover_is_pending(tmp_path, monkeypatch):
  """Flag set: no seal attempt, cooperative ``yielded``; cleared: seals."""
  claim, calls, logs = _seal_harness(tmp_path, monkeypatch)
  qo._BOOT_FULL_DISCOVER_PENDING.set()
  assert claim() == "yielded"
  assert calls == []
  assert any(
    "stage=seal result=yielded reason=full_discover_pending" in m for m in logs
  )
  qo._BOOT_FULL_DISCOVER_PENDING.clear()
  claim()
  assert calls == [False]


def _unarchived_harness(tmp_path, monkeypatch, found, live=()):
  claim, calls, logs = _seal_harness(tmp_path, monkeypatch)
  handed = []

  def gate(*_a):
    if found is None:
      raise OSError("open tar member read failed")
    return list(found), list(live)

  monkeypatch.setattr(drr, "unarchived_raw_for_day", gate)
  monkeypatch.setattr(
    qo,
    "_handoff_retryable_paths_to_ingest",
    lambda _c, _t, paths, **k: handed.extend(paths) or len(paths),
  )
  return claim, calls, logs, handed


def test_seal_yields_and_requeues_raw_that_is_in_no_archive(
  tmp_path, monkeypatch
):
  """04 2026-10-29: 08-25 sealed while 189 of its files were never queued."""
  late = str(tmp_path / "h" / "1578657601")
  claim, calls, logs, handed = _unarchived_harness(
    tmp_path, monkeypatch, [late]
  )
  assert claim() == "yielded"
  assert calls == []
  assert handed == [late]
  assert any(
    "stage=seal result=yielded reason=unarchived_raw n=1" in m for m in logs
  )


def test_seal_yields_when_the_unarchived_check_fails(tmp_path, monkeypatch):
  """Fail closed: an unreadable tar or a failed day scan never seals."""
  claim, calls, logs, handed = _unarchived_harness(tmp_path, monkeypatch, None)
  assert claim() == "yielded"
  assert calls == []
  assert handed == []
  assert any("reason=unarchived_raw_check_failed" in m for m in logs)


def test_seal_runs_when_every_raw_file_is_archived(tmp_path, monkeypatch):
  claim, calls, _logs, handed = _unarchived_harness(tmp_path, monkeypatch, [])
  claim()
  assert calls == [False]
  assert handed == []


def _current_segment(root, monkeypatch, day=datetime(2020, 1, 10, 1, 48)):
  """A host whose ``current`` shares its inode with a segment named for day."""
  monkeypatch.setattr(ah.cfg, "get_host_name_ext", lambda: ".x.edu")
  monkeypatch.setattr(ah.cfg, "get_sync_seal_quiet_hours", lambda: 24.0)
  host = root / "c314-123.x.edu"
  host.mkdir(parents=True)
  seg = host / str(int(day.timestamp()))
  seg.write_text("replayed samples")
  os.link(seg, host / "current")
  return str(seg)


def test_idle_current_counts_as_closed(tmp_path, monkeypatch):
  """A ``current`` with no write for ``sync_seal_quiet_hours`` is closed raw.

  hpcperfstats02 2026-12-08: c314-123 replayed 20 minutes named for
  2026-11-16 into a new ``current`` and went silent; the segment stayed
  ``current`` (so invisible to discover and day close) for a week.
  """
  seg = _current_segment(tmp_path, monkeypatch)
  day = datetime(2020, 1, 10).date()
  assert ah.stats_file_is_active_segment(seg)
  assert jd.closed_raw_paths_for_day(str(tmp_path), day) == []
  assert jd.closed_raw_paths_for_day(str(tmp_path), day, include_live=True) == [
    seg
  ]
  stale = time.time() - 25 * 3600
  os.utime(seg, (stale, stale))
  assert not ah.stats_file_is_active_segment(seg)
  assert jd.closed_raw_paths_for_day(str(tmp_path), day) == [seg]
  # A zero quiet period never makes a just-written current look closed.
  monkeypatch.setattr(ah.cfg, "get_sync_seal_quiet_hours", lambda: 0.0)
  os.utime(seg, None)
  assert ah.stats_file_is_active_segment(seg)


def test_seal_refused_while_current_segment_named_for_day(
  tmp_path, monkeypatch
):
  """Findings 12-13 regression: no seal while a live segment names the day.

  hpcperfstats02 sealed 2026-11-16 on 2026-12-13 (and dropped its tar on
  2026-12-14) while the silent node's ``current`` named for that day was on
  disk; the late segment later forced a whole-day multi-TB restore.
  """
  claim, calls, logs = _seal_harness(tmp_path, monkeypatch)
  _current_segment(tmp_path / "archive", monkeypatch)
  assert claim() == "yielded"
  assert calls == []
  assert any(
    "stage=seal result=yielded reason=unarchived_raw_gate n=1" in m
    for m in logs
  )


def _quarantined_day_raw(tmp_path, monkeypatch, failure_class):
  """A raw named for 2020-01-10 that the dead-letter path quarantined."""
  monkeypatch.setattr(ah.cfg, "get_host_name_ext", lambda: ".x.edu")
  archive = tmp_path / "archive"
  host = archive / "c1.x.edu"
  host.mkdir(parents=True)
  raw = host / str(int(datetime(2020, 1, 10, 13).timestamp()))
  raw.write_text("samples")
  assert ah.quarantine_ingest_failed_raw_path(
    str(raw),
    str(archive),
    ah.DEAD_LETTER_EXHAUSTED_QUARANTINE_REASON,
    log_fn=None,
    error_detail="x",
    failure_class=failure_class,
  )
  return os.path.join(ah.quarantine_dir_for_archive(str(archive)), "c1.x.edu")


def test_seal_refused_while_restorable_quarantine_names_the_day(
  tmp_path, monkeypatch
):
  """A code_fault quarantine of the day holds the seal and stays put.

  The boot restore moves it back; sealing first would make its append
  restore the whole sealed day. It is never handed to ingest from the
  quarantine directory.
  """
  claim, calls, logs = _seal_harness(tmp_path, monkeypatch)
  handed = []
  monkeypatch.setattr(
    qo,
    "_handoff_retryable_paths_to_ingest",
    lambda _c, _t, paths, **k: handed.extend(paths) or len(paths),
  )
  _quarantined_day_raw(tmp_path, monkeypatch, "code_fault")
  assert claim() == "yielded"
  assert calls == []
  assert handed == []
  assert any(
    "stage=seal result=yielded reason=unarchived_raw n=1" in m for m in logs
  )


def test_seal_runs_past_a_terminal_quarantine_of_the_day(tmp_path, monkeypatch):
  claim, calls, _logs = _seal_harness(tmp_path, monkeypatch)
  _quarantined_day_raw(tmp_path, monkeypatch, "exhausted")
  claim()
  assert calls == [False]


def _day_raw(tmp_path, monkeypatch, sealed=None):
  daily = tmp_path / "daily"
  daily.mkdir()
  tar = daily / "2020-01-10.tar"
  monkeypatch.setattr(qo.cfg, "get_host_name_ext", lambda: ".x.edu")
  host = tmp_path / "c1.x.edu"
  host.mkdir()
  stray = tmp_path / "notahost"
  stray.mkdir()
  noon = int(datetime(2020, 1, 10, 12).timestamp())
  in_tar, in_zst, nowhere, active = (host / str(noon + i) for i in range(4))
  other_day = host / str(noon + 86400)
  lock = host / f"{noon + 5}.fnctl.lock"
  not_a_host = stray / str(noon + 6)
  for raw in (in_tar, in_zst, nowhere, active, other_day, lock, not_a_host):
    raw.write_text("raw")
  os.link(active, host / "current")  # listend is still writing it
  with tarfile.open(tar, "w") as tf:
    tf.add(str(in_tar), arcname=str(in_tar).lstrip("/"))
  ah.invalidate_mutable_tar_authority_members(str(tar))

  def _no_shared_collect(*_a, **_k):
    raise AssertionError("seal check must not use the shared day collect")

  monkeypatch.setattr(
    ah, "build_day_scoped_closed_raw_by_gz", _no_shared_collect
  )
  members = (
    {ah.get_tar_member_name(str(in_zst)): 3} if sealed is None else sealed
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_raw_removal.sealed_members_lookup",
    lambda *_a, **_k: members,
  )
  return str(daily), str(tar), str(nowhere)


def test_unarchived_raw_is_in_neither_the_open_tar_nor_the_sealed_copy(
  tmp_path, monkeypatch
):
  _daily, tar, nowhere = _day_raw(tmp_path, monkeypatch)
  closed, _live = drr.unarchived_raw_for_day(str(tmp_path), tar)
  assert closed == [nowhere]


def test_unarchived_check_does_not_wait_on_the_shared_day_collect_lock(
  tmp_path, monkeypatch
):
  """04 2026-10-29: 08-27's seal waited 14+ min behind verify-pass collects."""
  _daily, tar, nowhere = _day_raw(tmp_path, monkeypatch)
  # A shared walk in progress would block any day-scoped collect forever.
  monkeypatch.setattr(ah._DAY_SCOPED_CLOSED_RAW_WALK, "_running", True)
  assert drr.unarchived_raw_for_day(str(tmp_path), tar)[0] == [nowhere]


def test_unarchived_check_fails_closed_on_an_unreadable_open_tar(
  tmp_path, monkeypatch
):
  _daily, tar, _nowhere = _day_raw(tmp_path, monkeypatch)
  with open(tar, "ab") as fh:
    fh.write(b"\0" * (ah.EMPTY_TAR_MAX_BYTES + 1))
  monkeypatch.setattr(
    drr, "get_mutable_tar_authority_member_map", lambda *_a, **_k: {}
  )
  with pytest.raises(OSError):
    drr.unarchived_raw_for_day(str(tmp_path), tar)


def _run_discover(tmp_path, monkeypatch, mtime_days, *, raise_exc=False):
  client = SyncTimedbJobStore("")
  jq.enqueue_list_job(
    client,
    kind=jq.JOB_KIND_DISCOVER,
    identity=qo.discover_job_identity(str(tmp_path), mtime_days),
  )

  def _walk(*_a, **_k):
    if raise_exc:
      raise RuntimeError("walk failed")
    return qo.jd.StreamingDiscoverStats(
      seen=0,
      enqueued_ingest=0,
      enqueued_append=0,
      skipped_complete=0,
      enqueued_day_close=0,
      stopped_at_capacity=False,
    )

  monkeypatch.setattr(qo, "_boot_stream_discover", _walk)
  qo._BOOT_FULL_DISCOVER_PENDING.set()
  with contextlib.suppress(RuntimeError):
    qo._run_background_discover(
      client,
      str(tmp_path),
      tgz_archive_dir=str(tmp_path / "daily"),
      log_fn=lambda *a, **k: None,
      mtime_days=1,
      startdate=None,
      enddate=None,
    )


def test_whole_archive_walk_clears_the_boot_flag(tmp_path, monkeypatch):
  _run_discover(tmp_path, monkeypatch, None)
  assert not qo._BOOT_FULL_DISCOVER_PENDING.is_set()


def test_failed_whole_archive_walk_still_clears_the_boot_flag(
  tmp_path, monkeypatch
):
  """INV-NEG terminal: a walk that raises must not hold every seal forever."""
  _run_discover(tmp_path, monkeypatch, None, raise_exc=True)
  assert not qo._BOOT_FULL_DISCOVER_PENDING.is_set()


def test_windowed_walk_keeps_the_boot_flag(tmp_path, monkeypatch):
  _run_discover(tmp_path, monkeypatch, 1)
  assert qo._BOOT_FULL_DISCOVER_PENDING.is_set()


def test_boot_sets_the_flag_with_the_whole_archive_identity():
  """Source contract: boot sets the flag where it queues the full walk."""
  import inspect

  src = inspect.getsource(qo.run_sync_timedb_queue_orchestrator)
  loop = src[src.index("for boot_mtime_days in") :][:600]
  assert "_BOOT_FULL_DISCOVER_PENDING.set()" in loop


def test_forced_whole_archive_pass_clears_the_boot_flag(tmp_path, monkeypatch):
  """run_once force pass walks on its own thread; a full walk clears too."""
  client = SyncTimedbJobStore("")
  jq.enqueue_list_job(
    client,
    kind=jq.JOB_KIND_DISCOVER,
    identity=qo.discover_job_identity(str(tmp_path), None),
  )
  monkeypatch.setattr(
    qo,
    "_boot_stream_discover",
    lambda *a, **k: qo.jd.StreamingDiscoverStats(0, 0, 0, 0),
  )
  qo._BOOT_FULL_DISCOVER_PENDING.set()
  qo._idle_reconstruct_pass(
    client,
    str(tmp_path),
    tgz_archive_dir=str(tmp_path / "daily"),
    force=True,
    mtime_days=None,
  )
  assert not qo._BOOT_FULL_DISCOVER_PENDING.is_set()


def test_seal_slot_cap_counts_tars_and_frees_on_release(monkeypatch):
  """At most archive_seal_parallel_workers tars seal at once, process-wide."""
  monkeypatch.setattr(ah.cfg, "get_archive_seal_parallel_workers", lambda: 2)
  a, b, c = "/d/2020-01-01.tar", "/d/2020-01-02.tar", "/d/2020-01-03.tar"
  try:
    assert ah.try_claim_seal_slot(a)
    assert ah.try_claim_seal_slot(b)
    assert not ah.try_claim_seal_slot(c)
    ah.release_seal_slot(a)
    assert ah.try_claim_seal_slot(c)
  finally:
    for t in (a, b, c):
      ah.release_seal_slot(t)
  assert not ah._SEAL_SLOTS_HELD


def test_seal_yields_its_day_close_slot_while_the_seal_cap_is_full(
  tmp_path, monkeypatch
):
  """hpcperfstats01 2026-11-02: four multi-TB seals shared one saturated
  volume (~50 MB/s each); none freed space for 6+ hours. With the cap full
  the day yields (no attempt bump) instead of starting another seal or
  holding a day_close slot while it waits.
  """
  claim, calls, logs = _seal_harness(tmp_path, monkeypatch)
  monkeypatch.setattr(ah.cfg, "get_archive_seal_parallel_workers", lambda: 1)
  other = "/other/2020-01-09.tar"
  assert ah.try_claim_seal_slot(other)
  try:
    assert claim() == "yielded"
    assert calls == []
    assert any(
      "stage=seal result=yielded reason=seal_slot_busy" in m for m in logs
    )
  finally:
    ah.release_seal_slot(other)
  claim()
  assert calls == [False]
  assert not ah._SEAL_SLOTS_HELD


def test_reconcile_seal_yields_its_day_close_slot_while_the_cap_is_full(
  tmp_path, monkeypatch
):
  """hpcperfstats02 2026-11-28: a reconcile seal (no zst yet) ran as a third
  ``zstd`` beside two capped seal-stage seals. With the cap full the day
  yields at ``reconcile_merge`` and starts no compress.
  """
  real_reconcile = ah.reconcile_open_tar_with_sealed_zst
  claim, calls, logs = _seal_harness(tmp_path, monkeypatch)
  monkeypatch.setattr(ah, "reconcile_open_tar_with_sealed_zst", real_reconcile)
  monkeypatch.setattr(ah.cfg, "get_archive_seal_parallel_workers", lambda: 1)
  seals = []
  monkeypatch.setattr(
    ah, "atomic_seal_tar_to_zst", lambda *a, **k: seals.append(a[0])
  )
  other = "/other/2020-01-09.tar"
  assert ah.try_claim_seal_slot(other)
  try:
    assert claim() == "yielded"
    assert seals == []
    assert calls == []
    assert any(
      "stage=reconcile_merge result=yielded reason=seal_slot_busy" in m
      for m in logs
    )
  finally:
    ah.release_seal_slot(other)
  claim()
  assert len(seals) == 1
  assert not ah._SEAL_SLOTS_HELD


def test_day_close_seal_keeps_the_tar_for_the_tar_drop_stage(
  tmp_path, monkeypatch
):
  """Q8: the in-seal drop decided from raw listed before a multi-hour compress.

  The day close seal always keeps the ``.tar``; only the ``tar_drop`` stage,
  which re-runs the raw gate after the compress, drops it.
  """
  claim, _calls, _logs, _handed = _unarchived_harness(tmp_path, monkeypatch, [])
  keep = []
  monkeypatch.setattr(
    ah,
    "seal_dirty_daily_archives",
    lambda *a, **k: keep.append(k["keep_uncompressed_tar"]),
  )
  monkeypatch.setattr(ah.cfg, "get_archive_keep_uncompressed_tar", lambda: 0)
  claim()
  assert keep == [True]


def _record_post_seal_verify(monkeypatch):
  """Count ``run_post_seal_verify_sync`` calls on the harness coordinator."""
  verifies = []
  coord_cls = drr.DayRawRemovalCoordinator
  monkeypatch.setattr(
    coord_cls,
    "run_post_seal_verify_sync",
    lambda _self, t: verifies.append(t) or False,
  )
  return verifies


def test_seal_space_denial_yields_env_enospc_without_post_seal_verify(
  tmp_path, monkeypatch
):
  """hpcperfstats02 2026-12-22: ``archive_space_admit deny op=seal`` then
  ``stage=post_seal_verify result=fail reason=verify_false``, 229 times an
  hour for 8 days. The denied seal returned the "tar absent" None, so the
  stage logged ``result=ok`` and post_seal_verify ran against a missing
  ``.tar.zst``. A denial is ``env:ENOSPC``: the day yields (no attempt
  bump), verifies nothing and records no ``sealed`` progress.
  """
  claim, _calls, logs = _seal_harness(tmp_path, monkeypatch)
  monkeypatch.setattr(ah, "seal_dirty_daily_archives", _REAL_SEAL_DIRTY)
  monkeypatch.setattr(ah, "archive_space_admit", lambda *a, **k: False)
  verifies = _record_post_seal_verify(monkeypatch)
  recorded = []
  monkeypatch.setattr(
    qo.progress, "record", lambda _d, key, n=1: recorded.append(key)
  )
  assert claim() == "yielded"
  assert verifies == []
  assert "sealed" not in recorded
  assert any("stage=seal result=yielded reason=env:ENOSPC" in m for m in logs)
  assert not any("stage=seal result=ok" in m for m in logs)
  assert not any("stage=post_seal_verify" in m for m in logs)
  assert not os.path.exists(str(tmp_path / "daily" / "2020-01-10.tar.zst"))
  assert not ah._SEAL_SLOTS_HELD


def test_reseal_space_denial_yields_env_enospc_without_post_seal_verify(
  tmp_path, monkeypatch
):
  """The post-delete reseal treats a space denial the same way as the seal."""
  claim, _calls, logs = _seal_harness(tmp_path, monkeypatch)
  coord_cls = drr.DayRawRemovalCoordinator
  monkeypatch.setattr(coord_cls, "has_closed_raw_on_disk", lambda _s, _t: False)
  monkeypatch.setattr(
    coord_cls, "remaining_raw_paths_blocking_tar_drop", lambda _s, _t: {}
  )
  seals = []

  def fake_seal(*_a, **k):
    seals.append(k)
    if len(seals) == 2:
      denied = k.get("space_denied_out")
      if denied is not None:
        denied.update(k["only_daily_tar_paths"])
    return []

  monkeypatch.setattr(ah, "seal_dirty_daily_archives", fake_seal)
  verifies = _record_post_seal_verify(monkeypatch)
  assert claim() == "yielded"
  assert len(seals) == 2
  assert len(verifies) == 1
  assert any("stage=seal result=yielded reason=env:ENOSPC" in m for m in logs)
  assert not any("reason=reseal_after_delete" in m for m in logs)


def test_reconcile_seal_space_denial_yields_env_enospc(tmp_path, monkeypatch):
  """A reconcile seal (no zst yet) refused for space yields the day at
  ``reconcile_merge``; it never reads as ``seal_failed`` or ``sealed``.
  """
  real_reconcile = ah.reconcile_open_tar_with_sealed_zst
  claim, calls, logs = _seal_harness(tmp_path, monkeypatch)
  monkeypatch.setattr(ah, "reconcile_open_tar_with_sealed_zst", real_reconcile)
  monkeypatch.setattr(
    ah, "atomic_seal_tar_to_zst", lambda *a, **k: ah.SEAL_SPACE_DENIED
  )
  assert claim() == "yielded"
  assert calls == []
  assert any(
    "stage=reconcile_merge result=yielded reason=env:ENOSPC" in m for m in logs
  )
  assert not ah._SEAL_SLOTS_HELD


@pytest.mark.parametrize(
  ("restored", "sealed", "pressure", "token"),
  [
    (True, False, False, " ahead=restored"),
    (False, True, True, " ahead=sealed"),
    (False, True, False, ""),
    (False, False, True, ""),
  ],
)
def test_seal_stage_enter_says_why_a_day_goes_first(
  tmp_path, monkeypatch, restored, sealed, pressure, token
):
  """``SYNC-STALL-SEAL-SLOT-ORDER`` reads this token off the real line."""
  claim, _calls, logs = _seal_harness(tmp_path, monkeypatch)
  monkeypatch.setattr(qo.budget, "tar_is_restored", lambda _p: restored)
  monkeypatch.setattr(qo.space, "under_pressure", lambda path="": pressure)
  if sealed:
    (tmp_path / "daily" / "2020-01-10.tar.zst").write_bytes(b"z")
  claim()
  enters = [m for m in logs if "stage_enter" in m and "stage=seal" in m]
  assert enters and enters[0].endswith(f"stage=seal{token}")

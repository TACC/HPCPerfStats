"""
In-process daily archive member maps with disk sidecars and single-flight
populate.

Complete member maps and sticky day-skip flags persist under the archive
directory. Populate locks, tar-hot, append-inflight, and restore tokens stay
in memory. Day-scoped maps live on per-calendar-day shards so concurrent
days do not serialize on one RLock; the populate job queues stay
process-wide for FIFO + ingest-hot preference.

Attributes:
  ARCHIVE_MEMBERS_STORE_DIR_KIND: Persistence registry kind for the sidecar
    directory.
  MEMBERS_DAY_SCHEMA_VERSION: Schema version written into each day file.
  SyncTimedbArchiveMembersStore: Thread-safe in-process member store.
  _DayShard: Per-calendar-day lock and maps.
  _PROCESS_STORE: Process-local store installed by the orchestrator.
  _PROCESS_STORE_LOCK: Lock covering process-local store install/get.
  _set_threading_events: Wake Events after a day-shard RLock is released.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from collections.abc import Iterable
from typing import Any

from hpcperfstats.dbload.lib import sync_timedb_progress_report as progress
from hpcperfstats.dbload.lib.sync_timedb_persistence import (
  artifact_path,
  load_persistence_document,
  save_persistence_document,
)
from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
  members_by_key,
)
from hpcperfstats.dbload.lib.sync_timedb_store_lock_timing import TimedRLock


def _set_threading_events(
  events: Iterable[threading.Event | None],
) -> None:
  """
  Wake Events collected under a day-shard RLock after release.

  Args:
    events (Iterable[threading.Event | None]): Events popped while holding
      a day lock. ``None`` entries are skipped.

  Returns:
    None

  Examples:
    >>> event = threading.Event()
    >>> _set_threading_events([event, None])
    >>> event.is_set()
    True
  """
  for event in events:
    if event is not None:
      event.set()


ARCHIVE_MEMBERS_STORE_DIR_KIND = "archive_members_store_dir"
MEMBERS_DAY_SCHEMA_VERSION = 1


class _DayShard:
  """
  Per-calendar-day maps and ``TimedRLock`` for the members store.

  The enclosing store holds a process lock only for the shard table.
  Day-scoped mutate and lookup take this shard lock so distinct days
  do not serialize.

  Attributes:
    day_token: ISO calendar day for this shard.
    lock: Day-local re-entrant lock (``members_store_day`` telem kind).
    members: Identity to member-name/size map.
    complete: Identities marked complete.
    day_skip: Sticky skip payload, or None when unset.
    degraded: True when populate-degraded is set.
    dedupe_hint: True when the day saw duplicate tar members.
    events: Populate completion events by identity.
    populate_owner: Thread ident of the populate owner by identity.
    tar_hot: In-memory ingest-tar-hot reason, or empty.
    append_inflight: True when an append is in flight.
    restore: In-memory restore owner token, or empty.
    owner_gen: Count of append and restore owners that finished for the day
      (owner progress for parked ingest claims).
    populate_source: Ephemeral populate-source token by canonical path.
  """

  def __init__(self, day_token: str) -> None:
    """
    Create an empty day shard.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      None

    Examples:
      >>> _DayShard("2026-01-01").day_token
      '2026-01-01'
    """
    self.day_token = str(day_token)
    self.lock = TimedRLock("members_store_day")
    self.members: dict[str, dict[str, int]] = {}
    self.complete: dict[str, bool] = {}
    self.day_skip: dict[str, str] | None = None
    self.degraded: bool = False
    self.dedupe_hint: bool = False
    self.events: dict[str, threading.Event] = {}
    self.populate_owner: dict[str, int] = {}
    self.tar_hot: str = ""
    self.append_inflight: bool = False
    self.restore: str = ""
    self.owner_gen: int = 0
    self.populate_source: dict[str, str] = {}


class SyncTimedbArchiveMembersStore:
  """
  Thread-safe member maps keyed by calendar day and archive identity.

  One populate owner per identity; waiters block on an Event until the
  owner stores a complete map or a sticky skip. Day-scoped state lives
  on ``_DayShard`` instances; populate job queues remain process-wide.

  Attributes:
    archive_dir: Archive data directory that owns the sidecar directory.
    _lock: Process-level lock for populate queues (compat alias).
    _populate_jobs_hot: Ingest-hot populate jobs (deque; not persisted).
    _populate_jobs_cold: Cold populate jobs (deque; not persisted).
    _populate_queued: Calendar days already queued for populate.
    _populate_running: Jobs dequeued and not yet completed or requeued.
    _populate_cv: Condition used by populate waiters and owners.
    _shards: Day token to ``_DayShard``.
    _shards_lock: Lock covering create/lookup of ``_shards`` only.
  """

  def __init__(self, archive_dir: str) -> None:
    """
    Create an empty store and reload durable day sidecars.

    Args:
      archive_dir (str): Archive data directory root.

    Returns:
      None

    Examples:
      >>> import os, shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> os.path.isdir(store._store_dir())
      True
      >>> store.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> SyncTimedbArchiveMembersStore(d).is_complete("2026-01-01", "id")
      True
      >>> shutil.rmtree(d)
    """
    self.archive_dir = str(archive_dir)
    self._shards_lock = threading.Lock()
    self._shards: dict[str, _DayShard] = {}
    # Populate FIFO + ingest-hot preference stays process-wide.
    self._lock = TimedRLock("members_store")
    self._populate_jobs_hot: deque[Any] = deque()
    self._populate_jobs_cold: deque[Any] = deque()
    self._populate_queued: set[str] = set()
    self._populate_running = 0
    self._populate_cv = threading.Condition(self._lock)
    if self.archive_dir:
      os.makedirs(self._store_dir(), exist_ok=True)
      self.load()

  def _shard(self, day_token: str) -> _DayShard:
    """
    Return the day shard, creating it under the shard-table lock.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      _DayShard: Day-local lock and maps.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store._shard("2026-01-01").day_token
      '2026-01-01'
      >>> store._shard("2026-01-01") is store._shard("2026-01-01")
      True
      >>> shutil.rmtree(d)
    """
    day = str(day_token)
    with self._shards_lock:
      shard = self._shards.get(day)
      if shard is None:
        shard = _DayShard(day)
        self._shards[day] = shard
      return shard

  def _store_dir(self) -> str:
    """
    Return the registered sidecar directory for member day files.

    Returns:
      str: Absolute directory path.

    Examples:
      >>> import os, shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store_dir = SyncTimedbArchiveMembersStore(d)._store_dir()
      >>> os.path.relpath(store_dir, d)
      '.sync_timedb_archive_members'
      >>> shutil.rmtree(d)
    """
    return artifact_path(self.archive_dir, ARCHIVE_MEMBERS_STORE_DIR_KIND)

  def _day_path(self, day_token: str) -> str:
    """
    Return the JSON sidecar path for one calendar day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      str: Absolute JSON path.

    Examples:
      >>> import os, shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> path = SyncTimedbArchiveMembersStore(d)._day_path("2026-01-01")
      >>> os.path.relpath(path, d)
      '.sync_timedb_archive_members/2026-01-01.json'
      >>> shutil.rmtree(d)
    """
    return os.path.join(self._store_dir(), f"{day_token}.json")

  def _event_locked(
    self,
    shard: _DayShard,
    identity: str,
  ) -> threading.Event:
    """
    Return the populate Event for one identity on a held day shard.

    Args:
      shard (_DayShard): Day shard (caller holds ``shard.lock``).
      identity (str): Archive identity suffix.

    Returns:
      threading.Event: Shared completion event.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> shard = store._shard("2026-01-01")
      >>> with shard.lock:
      ...   first = store._event_locked(shard, "id")
      ...   first is store._event_locked(shard, "id")
      True
      >>> isinstance(first, threading.Event)
      True
      >>> shutil.rmtree(d)
    """
    key = str(identity)
    event = shard.events.get(key)
    if event is None:
      event = threading.Event()
      shard.events[key] = event
    return event

  def _wake_and_drop_event_locked(
    self,
    shard: _DayShard,
    identity: str,
  ) -> threading.Event | None:
    """
    Drop the waiter Event for one identity; caller sets it after unlock.

    Args:
      shard (_DayShard): Day shard (caller holds ``shard.lock``).
      identity (str): Archive identity suffix.

    Returns:
      threading.Event | None: Popped Event, or None when none was stored.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> shard = store._shard("2026-01-01")
      >>> with shard.lock:
      ...   store._wake_and_drop_event_locked(shard, "id") is None
      True
      >>> with shard.lock:
      ...   event = store._event_locked(shard, "id")
      ...   store._wake_and_drop_event_locked(shard, "id") is event
      True
      >>> "id" in shard.events
      False
      >>> shutil.rmtree(d)
    """
    return shard.events.pop(str(identity), None)

  def _drop_stale_identities_locked(
    self,
    shard: _DayShard,
    keep_identity: str,
  ) -> list[threading.Event]:
    """
    Drop abandoned sibling identities after the live identity completes.

    Identity drift (T1->T2) otherwise leaves Events and incomplete maps
    for the rest of the supervisor life. Caller sets popped Events after
    releasing the day-shard RLock.

    Args:
      shard (_DayShard): Day shard (caller holds ``shard.lock``).
      keep_identity (str): Identity that just became complete.

    Returns:
      list[threading.Event]: Events to wake after the lock is released.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> shard = store._shard("2026-01-01")
      >>> with shard.lock:
      ...   shard.members["old"] = {"host/1": 1}
      ...   stale = store._event_locked(shard, "old")
      ...   store._drop_stale_identities_locked(shard, "new") == [stale]
      True
      >>> shard.members
      {}
      >>> shutil.rmtree(d)
    """
    keep = str(keep_identity)
    events: list[threading.Event] = []
    for identity in list(shard.members):
      if identity != keep and identity not in shard.populate_owner:
        shard.members.pop(identity, None)
        shard.complete.pop(identity, None)
    for identity in list(shard.events):
      if identity != keep and identity not in shard.populate_owner:
        events.append(shard.events.pop(identity))
    return events

  def try_begin_populate(self, day_token: str, identity: str) -> bool:
    """
    Become the single populate owner for one archive identity.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.

    Returns:
      bool: True when this thread should scan; False when it must wait.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.try_begin_populate("2026-01-01", "id")
      True
      >>> store.try_begin_populate("2026-01-01", "id")
      False
      >>> shutil.rmtree(d)
    """
    ident = str(identity)
    shard = self._shard(day_token)
    with shard.lock:
      if ident in shard.populate_owner:
        return False
      if shard.complete.get(ident):
        return False
      shard.populate_owner[ident] = threading.get_ident()
      self._event_locked(shard, ident).clear()
      return True

  def finish_populate(
    self,
    day_token: str,
    identity: str,
    *,
    members: dict[str, int] | None = None,
    complete: bool = False,
  ) -> None:
    """
    Publish populate results and wake waiters.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.
      members (dict[str, int] | None): Member name to size map.
      complete (bool): True when the map is authoritative.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.try_begin_populate("2026-01-01", "id")
      True
      >>> store.finish_populate(
      ...   "2026-01-01",
      ...   "id",
      ...   members={"host/1": 10},
      ...   complete=True,
      ... )
      >>> store.lookup_complete_map("2026-01-01", "id")
      {'host/1': 10}
      >>> store.populate_owner_active("2026-01-01")
      False
      >>> shutil.rmtree(d)
    """
    ident = str(identity)
    normalized = None
    if members is not None:
      normalized = {str(name): int(size) for name, size in members.items()}
    events: list[threading.Event | None] = []
    shard = self._shard(day_token)
    with shard.lock:
      if normalized is not None:
        shard.members[ident] = normalized
      if complete:
        shard.complete[ident] = True
      shard.populate_owner.pop(ident, None)
      events.append(self._wake_and_drop_event_locked(shard, ident))
      if complete:
        events.extend(
          self._drop_stale_identities_locked(shard, ident),
        )
    _set_threading_events(events)
    if complete:
      self.persist_day(day_token)

  def wait_for_complete(
    self,
    day_token: str,
    identity: str,
    *,
    timeout_s: float = 30.0,
  ) -> dict[str, int] | None:
    """
    Block until populate completes, a skip is set, or the timeout elapses.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.
      timeout_s (float): Maximum seconds to wait.

    Returns:
      dict[str, int] | None: Complete member map, or None on timeout
      or sticky skip.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.wait_for_complete("2026-01-01", "id", timeout_s=0.01) is None
      True
      >>> store.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> store.wait_for_complete("2026-01-01", "id", timeout_s=0.01)
      {'host/1': 10}
      >>> shutil.rmtree(d)
    """
    ident = str(identity)
    shard = self._shard(day_token)
    deadline = time.time() + float(timeout_s)
    while time.time() < deadline:
      members_ref = None
      with shard.lock:
        if shard.day_skip is not None:
          return None
        if shard.complete.get(ident):
          members_ref = shard.members.get(ident) or {}
        else:
          event = self._event_locked(shard, ident)
      if members_ref is not None:
        return dict(members_ref)
      remaining = deadline - time.time()
      if remaining <= 0:
        break
      event.wait(timeout=min(0.25, remaining))
    members_ref = None
    with shard.lock:
      if shard.complete.get(ident):
        members_ref = shard.members.get(ident) or {}
    if members_ref is not None:
      return dict(members_ref)
    return None

  def store_complete(
    self,
    day_token: str,
    identity: str,
    members: dict[str, int],
    *,
    saw_duplicates: bool = False,
  ) -> None:
    """
    Replace the durable member map for one identity and mark it complete.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.
      members (dict[str, int]): Member name to size map.
      saw_duplicates (bool): True when the tar listed duplicate names.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> store.lookup_member("2026-01-01", "id", "host/1")
      10
      >>> shutil.rmtree(d)
    """
    ident = str(identity)
    normalized = {str(name): int(size) for name, size in members.items()}
    events: list[threading.Event | None] = []
    shard = self._shard(day_token)
    with shard.lock:
      shard.members[ident] = normalized
      shard.complete[ident] = True
      if saw_duplicates:
        shard.dedupe_hint = True
      events.append(self._wake_and_drop_event_locked(shard, ident))
      events.extend(self._drop_stale_identities_locked(shard, ident))
    _set_threading_events(events)
    self.persist_day(day_token)

  def is_complete(self, day_token: str, identity: str) -> bool:
    """
    Return True when the identity has a complete durable map.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.

    Returns:
      bool: True when the map is complete.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.is_complete("2026-01-01", "id")
      False
      >>> store.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> store.is_complete("2026-01-01", "id")
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      return bool(shard.complete.get(str(identity)))

  def lookup_member(
    self,
    day_token: str,
    identity: str,
    name: str,
  ) -> int | None:
    """
    Return one member size from a complete or partial map.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.
      name (str): Archive member name.

    Returns:
      int | None: Stored size, or None when missing or the day is
      sticky-skipped.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.lookup_member("2026-01-01", "id", "host/1") is None
      True
      >>> store.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> store.lookup_member("2026-01-01", "id", "host/1")
      10
      >>> store.set_day_skip("2026-01-01", kind="read_error")
      >>> store.lookup_member("2026-01-01", "id", "host/1") is None
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      if shard.day_skip is not None:
        return None
      members = shard.members.get(str(identity))
      if members is None:
        return None
      size = members.get(str(name))
      return None if size is None else int(size)

  def set_day_skip(
    self,
    day_token: str,
    *,
    kind: str,
    detail: str = "",
  ) -> None:
    """
    Persist a sticky ingest skip for one calendar day.

    Args:
      day_token (str): ISO calendar day.
      kind (str): Skip classification such as read_error.
      detail (str): Short diagnostic text.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_day_skip("2026-01-01", kind="read_error", detail="eof")
      >>> reloaded = SyncTimedbArchiveMembersStore(d)
      >>> reloaded.get_day_skip("2026-01-01")
      {'kind': 'read_error', 'detail': 'eof'}
      >>> shutil.rmtree(d)
    """
    events: list[threading.Event] = []
    shard = self._shard(day_token)
    with shard.lock:
      shard.day_skip = {
        "kind": str(kind),
        "detail": str(detail),
        # G3: age of the flag, so a stale one is re-validated (not forever).
        "set_at": time.time(),
      }
      events.extend(list(shard.events.values()))
      shard.events.clear()
    _set_threading_events(events)
    self.persist_day(day_token)

  def get_day_skip(self, day_token: str) -> dict[str, str] | None:
    """
    Return the sticky skip payload for a calendar day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      dict[str, str] | None: kind/detail payload, or None when unset.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.get_day_skip("2026-01-01") is None
      True
      >>> store.set_day_skip("2026-01-01", kind="zst_frame_invalid")
      >>> store.get_day_skip("2026-01-01")["kind"]
      'zst_frame_invalid'
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      payload = shard.day_skip
    if payload is None:
      return None
    return dict(payload)

  def touch_day_skip(self, day_token: str) -> None:
    """
    Restart the G3 re-validation clock after a re-check that still failed.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_day_skip("2026-01-01", kind="read_error")
      >>> before = store.get_day_skip("2026-01-01")["set_at"]
      >>> store.touch_day_skip("2026-01-01")
      >>> store.get_day_skip("2026-01-01")["set_at"] >= before
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      if shard.day_skip is None:
        return
      shard.day_skip = dict(shard.day_skip, set_at=time.time())
    self.persist_day(day_token)

  def clear_day_skip(self, day_token: str) -> None:
    """
    Clear the persisted sticky skip for one calendar day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_day_skip("2026-01-01", kind="read_error")
      >>> store.clear_day_skip("2026-01-01")
      >>> SyncTimedbArchiveMembersStore(d).get_day_skip("2026-01-01") is None
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      shard.day_skip = None
    self.persist_day(day_token)

  def lookup_complete_map(
    self,
    day_token: str,
    identity: str,
  ) -> dict[str, int] | None:
    """
    Return a copy of a complete member map, or None when incomplete.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.

    Returns:
      dict[str, int] | None: Complete map, or None.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.lookup_complete_map("2026-01-01", "id") is None
      True
      >>> store.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> store.lookup_complete_map("2026-01-01", "id")
      {'host/1': 10}
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      ident = str(identity)
      if not shard.complete.get(ident):
        return None
      members_ref = shard.members.get(ident) or {}
    return dict(members_ref)

  def is_fully_warm(self, day_token: str, identity: str) -> bool:
    """
    Return True when a complete non-empty member map is present.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.

    Returns:
      bool: True when complete and the map has at least one member.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.store_complete("2026-01-01", "empty", {})
      >>> store.is_fully_warm("2026-01-01", "empty")
      False
      >>> store.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> store.is_fully_warm("2026-01-01", "id")
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      ident = str(identity)
      if not shard.complete.get(ident):
        return False
      members = shard.members.get(ident)
      return bool(members)

  def merge_members(
    self,
    day_token: str,
    identity: str,
    member_map: dict[str, int],
    *,
    saw_duplicates: bool = False,
  ) -> bool:
    """
    Merge appended sizes into a complete map and persist.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.
      member_map (dict[str, int]): Newly appended member sizes.
      saw_duplicates (bool): True when the append listed duplicate names.

    Returns:
      bool: True when a complete map was updated.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> store.merge_members("2026-01-01", "id", {"host/1": 5, "host/2": 7})
      True
      >>> sorted(store.lookup_complete_map("2026-01-01", "id").items())
      [('host/1', 10), ('host/2', 7)]
      >>> store.merge_members("2026-01-01", "id", {})
      False
      >>> shutil.rmtree(d)
    """
    if not member_map:
      return False
    ident = str(identity)
    incoming = {str(name): int(size) for name, size in member_map.items()}
    shard = self._shard(day_token)
    while True:
      with shard.lock:
        members_ref = shard.members.get(ident)
      current = dict(members_ref) if members_ref is not None else {}
      for name, size_i in incoming.items():
        prev = current.get(name)
        if prev is None or size_i > int(prev):
          current[name] = size_i
      events: list[threading.Event | None] = []
      with shard.lock:
        if shard.members.get(ident) is not members_ref:
          continue
        shard.members[ident] = current
        shard.complete[ident] = True
        if saw_duplicates:
          shard.dedupe_hint = True
        shard.degraded = False
        events.append(
          self._wake_and_drop_event_locked(shard, ident),
        )
        events.extend(
          self._drop_stale_identities_locked(shard, ident),
        )
      _set_threading_events(events)
      self.persist_day(day_token)
      return True

  def clear_incomplete(self, day_token: str, identity: str) -> None:
    """
    Drop a non-complete identity map without touching complete peers.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.try_begin_populate("2026-01-01", "id")
      True
      >>> store.clear_incomplete("2026-01-01", "id")
      >>> store.populate_owner_active("2026-01-01")
      False
      >>> shutil.rmtree(d)
    """
    ident = str(identity)
    event = None
    shard = self._shard(day_token)
    with shard.lock:
      if shard.complete.get(ident):
        return
      shard.members.pop(ident, None)
      shard.populate_owner.pop(ident, None)
      event = self._wake_and_drop_event_locked(shard, ident)
    _set_threading_events([event])

  def set_degraded(self, day_token: str) -> None:
    """
    Persist a populate-degraded flag for one calendar day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_degraded("2026-01-01")
      >>> SyncTimedbArchiveMembersStore(d).is_degraded("2026-01-01")
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      shard.degraded = True
    self.persist_day(day_token)
    progress.record(day_token, "populate_degraded", 1)

  def clear_degraded(self, day_token: str) -> None:
    """
    Clear the persisted populate-degraded flag for one calendar day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_degraded("2026-01-01")
      >>> store.clear_degraded("2026-01-01")
      >>> SyncTimedbArchiveMembersStore(d).is_degraded("2026-01-01")
      False
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      shard.degraded = False
    self.persist_day(day_token)

  def is_degraded(self, day_token: str) -> bool:
    """
    Return True when the day is marked populate-degraded.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      bool: True when degraded is set.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.is_degraded("2026-01-01")
      False
      >>> store.set_degraded("2026-01-01")
      >>> store.is_degraded("2026-01-01")
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      return bool(shard.degraded)

  def set_populate_source(self, canonical: str, source: str) -> None:
    """
    Record an ephemeral populate-source token for one canonical path.

    Args:
      canonical (str): Canonical daily archive path.
      source (str): Token such as tar_populated or sealed_populated.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_populate_source("/d/2026-01-01.tar", "tar_populated")
      >>> store.consume_populate_source("/d/2026-01-01.tar")
      'tar_populated'
      >>> shutil.rmtree(d)
    """
    day = self._day_token_from_canonical(canonical)
    shard = self._shard(day)
    with shard.lock:
      shard.populate_source[str(canonical)] = str(source)

  def consume_populate_source(self, canonical: str) -> str | None:
    """
    Pop the populate-source token for one canonical path.

    Args:
      canonical (str): Canonical daily archive path.

    Returns:
      str | None: Stored token, or None when unset.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_populate_source("/d/2026-01-01.tar", "sealed_populated")
      >>> store.consume_populate_source("/d/2026-01-01.tar")
      'sealed_populated'
      >>> store.consume_populate_source("/d/2026-01-01.tar") is None
      True
      >>> shutil.rmtree(d)
    """
    day = self._day_token_from_canonical(canonical)
    shard = self._shard(day)
    with shard.lock:
      value = shard.populate_source.pop(str(canonical), None)
      return None if value is None else str(value)

  def _day_token_from_canonical(self, canonical: str) -> str:
    """
    Best-effort calendar day from a canonical archive basename.

    Args:
      canonical (str): Canonical daily archive path.

    Returns:
      str: ISO day token, or the basename stem when no date is found.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store._day_token_from_canonical("/d/2026-01-01.tar.zst")
      '2026-01-01'
      >>> store._day_token_from_canonical("/d/notes.txt")
      'notes.txt'
      >>> shutil.rmtree(d)
    """
    base = os.path.basename(str(canonical))
    for suffix in (".tar.zst", ".tar.gz", ".tar"):
      if base.endswith(suffix):
        return base[: -len(suffix)]
    return base or "unknown"

  def _drop_populate_source_locked(self, shard: _DayShard) -> None:
    """
    Drop ephemeral populate-source tokens on one day shard.

    Args:
      shard (_DayShard): Day shard (caller holds ``shard.lock``).

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_populate_source("/d/2026-01-01.tar", "tar_populated")
      >>> shard = store._shard("2026-01-01")
      >>> with shard.lock:
      ...   store._drop_populate_source_locked(shard)
      >>> shard.populate_source
      {}
      >>> shutil.rmtree(d)
    """
    shard.populate_source.clear()

  def enqueue_populate(self, job: Any) -> bool:
    """
    Enqueue one in-process populate job, deduped per calendar day.

    Args:
      job (Any): Populate job payload with optional day_token.

    Returns:
      bool: True when the job was newly queued.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.enqueue_populate({"day_token": "2026-01-01"})
      True
      >>> store.enqueue_populate({"day_token": "2026-01-01"})
      False
      >>> shutil.rmtree(d)
    """
    day = ""
    if isinstance(job, dict):
      day = str(job.get("day_token") or "")
    hot_rank = self._populate_job_hot_rank(job)
    with self._populate_cv:
      if day and day in self._populate_queued:
        return False
      if day:
        self._populate_queued.add(day)
      self._enqueue_populate_job_locked(job, hot_rank=hot_rank)
      self._populate_cv.notify()
    return True

  def _enqueue_populate_job_locked(
    self,
    job: Any,
    *,
    hot_rank: int | None = None,
  ) -> None:
    """
    Append one populate job to the hot or cold deque by ingest-hot rank.

    Args:
      job (Any): Populate job payload.
      hot_rank (int | None): Precomputed prefer rank, or None to
        resolve from the day shard under a separate lock.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> with store._populate_cv:
      ...   store._enqueue_populate_job_locked({"day_token": "a"}, hot_rank=0)
      ...   store._enqueue_populate_job_locked({"day_token": "b"}, hot_rank=2)
      >>> list(store._populate_jobs_cold), list(store._populate_jobs_hot)
      ([{'day_token': 'a'}], [{'day_token': 'b'}])
      >>> shutil.rmtree(d)
    """
    rank = 0 if hot_rank is None else int(hot_rank)
    if rank > 0:
      self._populate_jobs_hot.append(job)
    else:
      self._populate_jobs_cold.append(job)

  def _populate_queue_empty_locked(self) -> bool:
    """
    Return True when both populate deques are empty.

    Returns:
      bool: True when no populate jobs are queued.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> with store._populate_cv:
      ...   store._populate_queue_empty_locked()
      True
      >>> store.enqueue_populate({"day_token": "2026-01-01"})
      True
      >>> with store._populate_cv:
      ...   store._populate_queue_empty_locked()
      False
      >>> shutil.rmtree(d)
    """
    return not self._populate_jobs_hot and not self._populate_jobs_cold

  def _populate_job_hot_rank(self, job: Any) -> int:
    """
    Return ingest-hot prefer rank for one queued populate job.

    Args:
      job (Any): Populate job payload.

    Returns:
      int: Prefer rank (0 when the day is not ingest-hot).

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store._populate_job_hot_rank({"day_token": "2026-01-01"})
      0
      >>> store.set_ingest_tar_hot("2026-01-01", reason="populate_wait")
      >>> store._populate_job_hot_rank({"day_token": "2026-01-01"})
      2
      >>> shutil.rmtree(d)
    """
    if not isinstance(job, dict):
      return 0
    day = str(job.get("day_token") or "")
    if not day:
      return 0
    reason = self.ingest_tar_hot_reason(day)
    return {
      "chunk_prewarm": 3,
      "populate_wait": 2,
      "populate_enqueue": 1,
    }.get(reason, 0)

  def dequeue_populate(self, *, timeout_s: float = 1.0) -> Any:
    """
    Pop one in-process populate job, preferring ingest-hot days.

    Args:
      timeout_s (float): Seconds to block.

    Returns:
      Any: Job payload, or None on timeout.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.dequeue_populate(timeout_s=0.01) is None
      True
      >>> store.enqueue_populate({"day_token": "2026-01-01"})
      True
      >>> store.set_ingest_tar_hot("2026-01-02", reason="populate_wait")
      >>> store.enqueue_populate({"day_token": "2026-01-02"})
      True
      >>> store.dequeue_populate(timeout_s=0.01)
      {'day_token': '2026-01-02'}
      >>> shutil.rmtree(d)
    """
    deadline = time.time() + max(0.0, float(timeout_s))
    with self._populate_cv:
      while self._populate_queue_empty_locked():
        remaining = deadline - time.time()
        if remaining <= 0:
          return None
        self._populate_cv.wait(timeout=remaining)
      self._populate_running += 1
      if self._populate_jobs_hot:
        return self._populate_jobs_hot.popleft()
      return self._populate_jobs_cold.popleft()

  def complete_populate_job(self, job: Any) -> None:
    """
    Drop the ephemeral queued-day flag after a successful populate.

    Args:
      job (Any): Finished populate job payload.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> job = {"day_token": "2026-01-01"}
      >>> store.enqueue_populate(job)
      True
      >>> store.dequeue_populate(timeout_s=0.01) == job
      True
      >>> store.complete_populate_job(job)
      >>> store.enqueue_populate(job)
      True
      >>> shutil.rmtree(d)
    """
    with self._lock:
      self._populate_running = max(0, self._populate_running - 1)
      if isinstance(job, dict) and job.get("day_token"):
        self._populate_queued.discard(str(job["day_token"]))

  def requeue_populate_job(self, job: Any) -> None:
    """
    Return a failed populate job to the in-process queue.

    Args:
      job (Any): Populate job payload.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.requeue_populate_job({"day_token": "2026-01-01"})
      >>> store.dequeue_populate(timeout_s=0.01)
      {'day_token': '2026-01-01'}
      >>> shutil.rmtree(d)
    """
    if not isinstance(job, dict):
      return
    hot_rank = self._populate_job_hot_rank(job)
    with self._populate_cv:
      self._populate_running = max(0, self._populate_running - 1)
      self._enqueue_populate_job_locked(job, hot_rank=hot_rank)
      self._populate_cv.notify()

  def populate_queue_depth(self) -> tuple[int, int]:
    """
    Return ``(pending, running)`` populate jobs.

    Returns:
      tuple[int, int]: Jobs waiting in the queues, and jobs a worker
      dequeued and has not completed or requeued.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.enqueue_populate({"day_token": "2026-01-01"})
      True
      >>> store.enqueue_populate({"day_token": "2026-01-02"})
      True
      >>> job = store.dequeue_populate(timeout_s=0.01)
      >>> store.populate_queue_depth()
      (1, 1)
      >>> store.complete_populate_job(job)
      >>> store.populate_queue_depth()
      (1, 0)
      >>> shutil.rmtree(d)
    """
    with self._lock:
      pending = len(self._populate_jobs_hot) + len(self._populate_jobs_cold)
      return pending, self._populate_running

  def invalidate(self, day_token: str, identity: str) -> None:
    """
    Drop one identity map without touching the job-store snapshot.

    Args:
      day_token (str): ISO calendar day.
      identity (str): Archive identity suffix.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> store.invalidate("2026-01-01", "id")
      >>> store.is_complete("2026-01-01", "id")
      False
      >>> SyncTimedbArchiveMembersStore(d).is_complete("2026-01-01", "id")
      False
      >>> shutil.rmtree(d)
    """
    ident = str(identity)
    event = None
    shard = self._shard(day_token)
    with shard.lock:
      shard.members.pop(ident, None)
      shard.complete.pop(ident, None)
      shard.populate_owner.pop(ident, None)
      self._drop_populate_source_locked(shard)
      event = self._wake_and_drop_event_locked(shard, ident)
    _set_threading_events([event])
    self.persist_day(day_token)

  def set_ingest_tar_hot(self, day_token: str, *, reason: str) -> None:
    """
    Mark a calendar day as ingest-tar-hot in memory only.

    A ``populate_enqueue`` reason is kept only when the day is not already
    hot, so it never downgrades a waiter's ``populate_wait``.

    Args:
      day_token (str): ISO calendar day.
      reason (str): Hot reason such as populate or chunk_prewarm.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_ingest_tar_hot("2026-01-01", reason="populate_wait")
      >>> store.set_ingest_tar_hot("2026-01-01", reason="populate_enqueue")
      >>> store.ingest_tar_hot_reason("2026-01-01")
      'populate_wait'
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      # ``populate_enqueue`` is the one marker the populate worker clears, so
      # it never replaces a reason owned by a live waiter or prewarm.
      if reason != "populate_enqueue" or not shard.tar_hot:
        shard.tar_hot = str(reason)
    if reason == "populate_wait":
      progress.record(day_token, "populate_wait", 1)

  def ingest_tar_hot_reason(self, day_token: str) -> str:
    """
    Return the in-memory ingest-tar-hot reason, or empty when unset.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      str: Reason string, or empty.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.ingest_tar_hot_reason("2026-01-01")
      ''
      >>> store.set_ingest_tar_hot("2026-01-01", reason="chunk_prewarm")
      >>> store.ingest_tar_hot_reason("2026-01-01")
      'chunk_prewarm'
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      return str(shard.tar_hot)

  def clear_ingest_tar_hot(self, day_token: str) -> None:
    """
    Drop the in-memory ingest-tar-hot flag for one calendar day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_ingest_tar_hot("2026-01-01", reason="populate_wait")
      >>> store.clear_ingest_tar_hot("2026-01-01")
      >>> store.ingest_tar_hot("2026-01-01")
      False
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      shard.tar_hot = ""

  def ingest_tar_hot(self, day_token: str) -> bool:
    """
    Return True when the day is marked ingest-tar-hot.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      bool: True when a hot reason is set.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.ingest_tar_hot("2026-01-01")
      False
      >>> store.set_ingest_tar_hot("2026-01-01", reason="populate_enqueue")
      >>> store.ingest_tar_hot("2026-01-01")
      True
      >>> shutil.rmtree(d)
    """
    return bool(self.ingest_tar_hot_reason(day_token))

  def set_append_inflight(self, day_token: str) -> None:
    """
    Mark an in-memory append in flight for one calendar day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_append_inflight("2026-01-01")
      >>> store.append_inflight("2026-01-01")
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      shard.append_inflight = True

  def clear_append_inflight(self, day_token: str) -> None:
    """
    Drop the in-memory append-inflight flag for one calendar day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_append_inflight("2026-01-01")
      >>> store.clear_append_inflight("2026-01-01")
      >>> store.append_inflight("2026-01-01")
      False
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      shard.owner_gen += int(shard.append_inflight)
      shard.append_inflight = False

  def append_inflight(self, day_token: str) -> bool:
    """
    Return True when an append is in flight for the day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      bool: True when the in-memory append flag is set.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.append_inflight("2026-01-01")
      False
      >>> store.set_append_inflight("2026-01-01")
      >>> store.append_inflight("2026-01-01")
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      return bool(shard.append_inflight)

  def persist_day(self, day_token: str) -> None:
    """
    Write one calendar day's durable maps to the sidecar directory.

    Snapshot identity refs and cheap flags under the day lock, then
    copy giant member maps and persist after the lock is released.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      None

    Examples:
      >>> import os, shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.persist_day("2026-01-01")
      >>> os.path.isfile(store._day_path("2026-01-01"))
      True
      >>> shutil.rmtree(d)
    """
    day = str(day_token)
    shard = self._shard(day)
    with shard.lock:
      snapshots = tuple(
        (identity, members)
        for identity, members in shard.members.items()
        if shard.complete.get(identity)
      )
      skip = shard.day_skip
      if isinstance(skip, dict):
        skip = dict(skip)
      degraded = bool(shard.degraded)
      dedupe = bool(shard.dedupe_hint)
    payload = {
      "schema_version": MEMBERS_DAY_SCHEMA_VERSION,
      "day_token": day,
      "identities": {
        identity: {"members": dict(members), "complete": True}
        for identity, members in snapshots
      },
      "day_skip": skip,
      "degraded": degraded,
      "dedupe_hint": dedupe,
    }
    path = self._day_path(day)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    save_persistence_document(path, "archive_members_day", payload)

  def load(self) -> None:
    """
    Reload durable day sidecars from the registered directory.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> reader = SyncTimedbArchiveMembersStore(d)
      >>> writer = SyncTimedbArchiveMembersStore(d)
      >>> writer.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> reader.lookup_complete_map("2026-01-01", "id") is None
      True
      >>> reader.load()
      >>> reader.lookup_complete_map("2026-01-01", "id")
      {'host/1': 10}
      >>> shutil.rmtree(d)
    """
    store_dir = self._store_dir()
    if not os.path.isdir(store_dir):
      return
    for name in os.listdir(store_dir):
      if not name.endswith(".json"):
        continue
      path = os.path.join(store_dir, name)
      raw = load_persistence_document(
        path,
        "archive_members_day",
        default={},
      )
      if not isinstance(raw, dict):
        continue
      day = str(raw.get("day_token") or name[:-5])
      identities = raw.get("identities") or {}
      skip = raw.get("day_skip")
      skip_payload = None
      if isinstance(skip, dict) and skip.get("kind"):
        skip_payload = {
          "kind": str(skip.get("kind")),
          "detail": str(skip.get("detail") or ""),
        }
      members_ready: dict[str, dict[str, int]] = {}
      if isinstance(identities, dict):
        for identity, body in identities.items():
          if not isinstance(body, dict) or not body.get("complete"):
            continue
          members = body.get("members") or {}
          # Day files written before members were keyed by <node>/<epoch>
          # (get_tar_member_name) hold full names; re-key on load.
          members_ready[str(identity)] = members_by_key(members)
      shard = self._shard(day)
      with shard.lock:
        if skip_payload is not None:
          shard.day_skip = skip_payload
        if raw.get("degraded"):
          shard.degraded = True
        if raw.get("dedupe_hint"):
          shard.dedupe_hint = True
        shard.members.update(members_ready)
        for identity in members_ready:
          shard.complete[identity] = True

  def try_acquire_restore(self, day_token: str, token: str) -> bool:
    """
    Become the in-memory restore owner for one calendar day.

    Args:
      day_token (str): ISO calendar day.
      token (str): Owner token.

    Returns:
      bool: True when this caller now owns restore.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.try_acquire_restore("2026-01-01", "t1")
      True
      >>> store.try_acquire_restore("2026-01-01", "t2")
      False
      >>> shutil.rmtree(d)
    """
    day = str(day_token)
    if not day or day == "unknown":
      return False
    shard = self._shard(day)
    with shard.lock:
      current = shard.restore
      if current and current != str(token):
        return False
      shard.restore = str(token)
      return True

  def renew_restore(self, day_token: str, token: str) -> bool:
    """
    Refresh an owned in-memory restore token.

    Args:
      day_token (str): ISO calendar day.
      token (str): Owner token.

    Returns:
      bool: True when this caller still owns restore.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.try_acquire_restore("2026-01-01", "t1")
      True
      >>> store.renew_restore("2026-01-01", "t1")
      True
      >>> store.renew_restore("2026-01-01", "t2")
      False
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      return shard.restore == str(token)

  def clear_restore(self, day_token: str, token: str | None = None) -> None:
    """
    Drop the in-memory restore token when the owner matches.

    Args:
      day_token (str): ISO calendar day.
      token (str | None): Owner token, or None to force-clear.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.try_acquire_restore("2026-01-01", "t1")
      True
      >>> store.clear_restore("2026-01-01", "t2")
      >>> store.restore_in_progress("2026-01-01")
      True
      >>> store.clear_restore("2026-01-01", "t1")
      >>> store.restore_in_progress("2026-01-01")
      False
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      if shard.restore and (token is None or shard.restore == str(token)):
        shard.restore = ""
        shard.owner_gen += 1

  def restore_in_progress(self, day_token: str) -> bool:
    """
    Return True when an in-memory restore token is set.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      bool: True when restore is owned.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.restore_in_progress("2026-01-01")
      False
      >>> store.try_acquire_restore("2026-01-01", "t1")
      True
      >>> store.restore_in_progress("2026-01-01")
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      return bool(shard.restore)

  def owner_progress(self, day_token: str) -> tuple[bool, int]:
    """
    Return whether the day has a live archive owner, and its generation.

    A live owner is an in-flight append, a restore token or a populate
    owner. The generation counts append and restore owners that finished,
    so a changed value means the owner advanced even when the next append
    already holds the day again.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      tuple[bool, int]: ``(live owner, owner generation)``.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.set_append_inflight("2026-01-01")
      >>> store.owner_progress("2026-01-01")
      (True, 0)
      >>> store.clear_append_inflight("2026-01-01")
      >>> store.owner_progress("2026-01-01")
      (False, 1)
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      live = shard.append_inflight or shard.restore or shard.populate_owner
      return (bool(live), shard.owner_gen)

  def restore_reason(self, day_token: str) -> str:
    """
    Return the in-memory restore token, or empty when unset.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      str: Owner token, or empty.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.restore_reason("2026-01-01")
      ''
      >>> store.try_acquire_restore("2026-01-01", "t1")
      True
      >>> store.restore_reason("2026-01-01")
      't1'
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      return str(shard.restore)

  def complete_identity_count(self, day_token: str) -> int:
    """
    Return how many identities are marked complete for one day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      int: Count of complete identities.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.complete_identity_count("2026-01-01")
      0
      >>> store.store_complete("2026-01-01", "id", {"host/1": 10})
      >>> store.complete_identity_count("2026-01-01")
      1
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      return sum(1 for flag in shard.complete.values() if flag)

  def populate_owner_active(self, day_token: str) -> bool:
    """
    Return True when any populate owner is set for the day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      bool: True when a populate owner thread holds this day.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.populate_owner_active("2026-01-01")
      False
      >>> store.try_begin_populate("2026-01-01", "id")
      True
      >>> store.populate_owner_active("2026-01-01")
      True
      >>> shutil.rmtree(d)
    """
    shard = self._shard(day_token)
    with shard.lock:
      return bool(shard.populate_owner)

  def any_complete_identity(self, day_token: str) -> bool:
    """
    Return True when at least one identity is complete for the day.

    Args:
      day_token (str): ISO calendar day.

    Returns:
      bool: True when any complete flag is set.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> store = SyncTimedbArchiveMembersStore(d)
      >>> store.any_complete_identity("2026-01-01")
      False
      >>> store.store_complete("2026-01-01", "id", {})
      >>> store.any_complete_identity("2026-01-01")
      True
      >>> shutil.rmtree(d)
    """
    return self.complete_identity_count(day_token) > 0


_PROCESS_STORE: SyncTimedbArchiveMembersStore | None = None
_PROCESS_STORE_LOCK = threading.Lock()


def set_process_archive_members_store(
  store: SyncTimedbArchiveMembersStore | None,
) -> None:
  """
  Install the process-wide archive members store.

  Args:
    store (SyncTimedbArchiveMembersStore | None): Store instance, or None.

  Returns:
    None

  Examples:
    >>> import shutil, tempfile
    >>> d = tempfile.mkdtemp()
    >>> prev = get_process_archive_members_store()
    >>> store = SyncTimedbArchiveMembersStore(d)
    >>> set_process_archive_members_store(store)
    >>> get_process_archive_members_store() is store
    True
    >>> set_process_archive_members_store(prev)
    >>> shutil.rmtree(d)
  """
  global _PROCESS_STORE
  with _PROCESS_STORE_LOCK:
    _PROCESS_STORE = store


def get_process_archive_members_store() -> SyncTimedbArchiveMembersStore | None:
  """
  Return the process-wide archive members store, or None when unset.

  Returns:
    SyncTimedbArchiveMembersStore | None: Installed store.

  Examples:
    >>> prev = get_process_archive_members_store()
    >>> set_process_archive_members_store(None)
    >>> get_process_archive_members_store() is None
    True
    >>> set_process_archive_members_store(prev)
  """
  with _PROCESS_STORE_LOCK:
    return _PROCESS_STORE


def require_process_archive_members_store() -> SyncTimedbArchiveMembersStore:
  """
  Return the process-wide store, or raise when it is not installed.

  Returns:
    SyncTimedbArchiveMembersStore: Installed store.

  Raises:
    RuntimeError: No process-wide store has been installed.

  Examples:
    >>> import shutil, tempfile
    >>> d = tempfile.mkdtemp()
    >>> prev = get_process_archive_members_store()
    >>> set_process_archive_members_store(None)
    >>> require_process_archive_members_store()
    Traceback (most recent call last):
    ...
    RuntimeError: archive members store is not installed
    >>> store = SyncTimedbArchiveMembersStore(d)
    >>> set_process_archive_members_store(store)
    >>> require_process_archive_members_store() is store
    True
    >>> set_process_archive_members_store(prev)
    >>> shutil.rmtree(d)
  """
  store = get_process_archive_members_store()
  if store is None:
    raise RuntimeError("archive members store is not installed")
  return store

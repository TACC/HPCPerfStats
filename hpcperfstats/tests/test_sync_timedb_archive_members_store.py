"""In-process archive-members store: single-flight populate and sticky skip."""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Mapping

import pytest

from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
  SyncTimedbArchiveMembersStore,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.dbload.lib.sync_timedb_persistence import (
  PERSISTENCE_ARTIFACT_REGISTRY,
)


def _flat_shard_field(store, field: str) -> dict:
  """Flatten one per-identity shard map into ``{(day, identity): value}``."""
  out = {}
  with store._shards_lock:
    shards = list(store._shards.items())
  for day, shard in shards:
    with shard.lock:
      for identity, value in getattr(shard, field).items():
        out[(day, identity)] = value
  return out


def _run_populate_worker_entry(monkeypatch, shutdown) -> None:
  """Run the populate worker loop without leaking its per-thread state.

  ``_populate_pool_worker_entry`` sets the ``populate-pool`` kind (a
  ContextVar) and the diagnostics registry for the thread it runs on; in
  production that is a pool thread, here it is the test thread, so a later
  test on the same thread would be allowed to scan.
  """
  from hpcperfstats.dbload.lib import (
    sync_timedb_ingest_worker_diagnostics as diag,
    sync_timedb_populate_pool as pp,
  )

  monkeypatch.setattr(diag, "_registry", diag._registry)
  contextvars.copy_context().run(
    pp._populate_pool_worker_entry, "t", None, shutdown
  )


@pytest.mark.django_db(databases=[])
def test_single_flight_second_waiter_does_not_scan(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  scans = []
  started = threading.Event()
  release = threading.Event()

  def winner() -> None:
    assert store.try_begin_populate("2026-08-01", "id-a")
    started.set()
    release.wait(timeout=2)
    store.finish_populate(
      "2026-08-01",
      "id-a",
      members={"host/1": 10},
      complete=True,
    )
    scans.append("winner")

  def waiter() -> None:
    started.wait(timeout=2)
    assert not store.try_begin_populate("2026-08-01", "id-a")
    members = store.wait_for_complete(
      "2026-08-01",
      "id-a",
      timeout_s=2.0,
    )
    assert members == {"host/1": 10}
    scans.append("waiter")

  threads = [
    threading.Thread(target=winner),
    threading.Thread(target=waiter),
  ]
  for thread in threads:
    thread.start()
  time.sleep(0.05)
  release.set()
  for thread in threads:
    thread.join(timeout=3)
  assert scans.count("winner") == 1
  assert scans.count("waiter") == 1


@pytest.mark.django_db(databases=[])
def test_sticky_day_skip_survives_reload(tmp_path):
  archive = str(tmp_path / "archive")
  store = SyncTimedbArchiveMembersStore(archive)
  store.set_day_skip("2026-08-02", kind="read_error", detail="zstd")
  store.persist_day("2026-08-02")
  revived = SyncTimedbArchiveMembersStore(archive)
  skip = revived.get_day_skip("2026-08-02")
  assert skip is not None
  assert skip["kind"] == "read_error"
  assert revived.lookup_member("2026-08-02", "id-a", "host/1") is None


@pytest.mark.django_db(databases=[])
def test_complete_members_round_trip_and_point_lookup(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  store.store_complete(
    "2026-08-03",
    "id-a",
    {"host/1": 11, "host/2": 22},
  )
  assert store.is_complete("2026-08-03", "id-a")
  assert store.lookup_member("2026-08-03", "id-a", "host/2") == 22
  store.invalidate("2026-08-03", "id-a")
  assert not store.is_complete("2026-08-03", "id-a")
  assert store.lookup_member("2026-08-03", "id-a", "host/2") is None


@pytest.mark.django_db(databases=[])
def test_ephemeral_flags_do_not_persist(tmp_path):
  archive = str(tmp_path / "archive")
  store = SyncTimedbArchiveMembersStore(archive)
  store.set_ingest_tar_hot("2026-08-04", reason="populate")
  store.set_append_inflight("2026-08-04")
  store.store_complete("2026-08-04", "id-a", {"host/1": 1})
  revived = SyncTimedbArchiveMembersStore(archive)
  assert revived.is_complete("2026-08-04", "id-a")
  assert not revived.ingest_tar_hot("2026-08-04")
  assert not revived.append_inflight("2026-08-04")


@pytest.mark.django_db(databases=[])
def test_invalidate_members_does_not_wipe_job_store(tmp_path):
  archive = str(tmp_path / "archive")
  jobs = SyncTimedbJobStore(archive)
  jobs.zadd_ingest("/raw/keep", 1.0)
  jobs.persist(force=True)
  members = SyncTimedbArchiveMembersStore(archive)
  members.store_complete("2026-08-05", "id-a", {"host/1": 1})
  members.invalidate("2026-08-05", "id-a")
  revived_jobs = SyncTimedbJobStore(archive)
  assert "/raw/keep" in revived_jobs.ingest_identities()
  members_dir = PERSISTENCE_ARTIFACT_REGISTRY["archive_members_store_dir"]
  assert members_dir == ".sync_timedb_archive_members"


@pytest.mark.django_db(databases=[])
def test_finish_and_invalidate_drop_unused_events_and_ephemeral_flags(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  assert store.try_begin_populate("2026-08-06", "id-a")
  store.set_ingest_tar_hot("2026-08-06", reason="populate")
  store.set_append_inflight("2026-08-06")
  store.finish_populate(
    "2026-08-06",
    "id-a",
    members={"host/1": 1},
    complete=True,
  )
  assert not _flat_shard_field(store, "events")
  assert not _flat_shard_field(store, "populate_owner")
  store.clear_ingest_tar_hot("2026-08-06")
  store.clear_append_inflight("2026-08-06")
  assert not store.ingest_tar_hot("2026-08-06")
  assert not store.append_inflight("2026-08-06")
  store.invalidate("2026-08-06", "id-a")
  assert not _flat_shard_field(store, "events")


@pytest.mark.django_db(databases=[])
def test_populate_source_dropped_without_consume(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  canonical = "/daily/2026-08-08.tar.zst"
  store.set_populate_source(canonical, "tar_populated")
  store.invalidate("2026-08-08", "id-a")
  assert store.consume_populate_source(canonical) is None
  store.set_populate_source(canonical, "sealed_populated")
  store.finish_populate("2026-08-08", "id-a", members={}, complete=True)
  assert store.consume_populate_source(canonical) == "sealed_populated"
  assert store.consume_populate_source(canonical) is None


@pytest.mark.django_db(databases=[])
def test_complete_identity_drops_stale_sibling_events_and_incomplete_maps(
  tmp_path,
):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  assert store.wait_for_complete("2026-08-10", "id-t1", timeout_s=0.01) is None
  assert ("2026-08-10", "id-t1") in _flat_shard_field(store, "events")
  store.finish_populate(
    "2026-08-10",
    "id-t1",
    members={"host/stale": 1},
    complete=False,
  )
  assert store.try_begin_populate("2026-08-10", "id-t2")
  store.finish_populate(
    "2026-08-10",
    "id-t2",
    members={"host/1": 2},
    complete=True,
  )
  assert ("2026-08-10", "id-t1") not in _flat_shard_field(store, "events")
  assert ("2026-08-10", "id-t1") not in _flat_shard_field(store, "members")
  assert not store.is_complete("2026-08-10", "id-t1")
  assert store.is_complete("2026-08-10", "id-t2")
  assert store.lookup_member("2026-08-10", "id-t2", "host/1") == 2


@pytest.mark.django_db(databases=[])
def test_merge_complete_identity_drops_stale_sibling_events_and_incomplete_maps(
  tmp_path,
):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  store.store_complete("2026-08-11", "id-t2", {"host/old": 1})
  store.finish_populate(
    "2026-08-11",
    "id-t3",
    members={"host/stale2": 1},
    complete=False,
  )
  assert store.wait_for_complete("2026-08-11", "id-t3", timeout_s=0.01) is None
  assert ("2026-08-11", "id-t3") in _flat_shard_field(store, "events")
  assert ("2026-08-11", "id-t3") in _flat_shard_field(store, "members")
  assert store.merge_members("2026-08-11", "id-t2", {"host/new": 2})
  assert ("2026-08-11", "id-t3") not in _flat_shard_field(store, "events")
  assert ("2026-08-11", "id-t3") not in _flat_shard_field(store, "members")
  assert store.is_complete("2026-08-11", "id-t2")
  assert store.lookup_member("2026-08-11", "id-t2", "host/old") == 1
  assert store.lookup_member("2026-08-11", "id-t2", "host/new") == 2


@pytest.mark.django_db(databases=[])
def test_incomplete_maps_are_not_reloaded(tmp_path):
  archive = str(tmp_path / "archive")
  store = SyncTimedbArchiveMembersStore(archive)
  store.finish_populate(
    "2026-08-09",
    "id-partial",
    members={"host/1": 1},
    complete=False,
  )
  store.store_complete("2026-08-09", "id-full", {"host/2": 2})
  revived = SyncTimedbArchiveMembersStore(archive)
  assert not revived.is_complete("2026-08-09", "id-partial")
  assert revived.lookup_member("2026-08-09", "id-partial", "host/1") is None
  assert revived.is_complete("2026-08-09", "id-full")
  assert revived.lookup_member("2026-08-09", "id-full", "host/2") == 2


@pytest.mark.django_db(databases=[])
def test_degraded_survives_reload(tmp_path):
  archive = str(tmp_path / "archive")
  store = SyncTimedbArchiveMembersStore(archive)
  store.set_degraded("2026-08-10")
  revived = SyncTimedbArchiveMembersStore(archive)
  assert revived.is_degraded("2026-08-10")
  revived.clear_degraded("2026-08-10")
  again = SyncTimedbArchiveMembersStore(archive)
  assert not again.is_degraded("2026-08-10")


class _SlowMemberMap(Mapping):
  """Mapping whose iteration sleeps so persist copy can be timed vs the RLock."""

  def __init__(self, data, started, hold_s=0.4):
    self._data = dict(data)
    self._started = started
    self._hold_s = hold_s

  def __iter__(self):
    self._started.set()
    time.sleep(self._hold_s)
    return iter(self._data)

  def __getitem__(self, key):
    return self._data[key]

  def __len__(self):
    return len(self._data)


@pytest.mark.django_db(databases=[])
def test_persist_day_copy_releases_lock(tmp_path):
  """Giant persist copy must not serialize ingest waiters on the day RLock."""
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  day = "2026-09-01"
  started = threading.Event()
  slow = _SlowMemberMap({"host/1": 11}, started, hold_s=0.5)
  shard = store._shard(day)
  with shard.lock:
    shard.members["id-a"] = slow
    shard.complete["id-a"] = True
  acquired = []

  def persist() -> None:
    store.persist_day(day)

  def waiter() -> None:
    assert started.wait(timeout=2)
    got = shard.lock.acquire(timeout=0.05)
    acquired.append(got)
    if got:
      shard.lock.release()

  persist_thread = threading.Thread(target=persist)
  waiter_thread = threading.Thread(target=waiter)
  persist_thread.start()
  waiter_thread.start()
  persist_thread.join(timeout=3)
  waiter_thread.join(timeout=3)
  assert acquired == [True]
  revived = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  assert revived.lookup_member(day, "id-a", "host/1") == 11


@pytest.mark.django_db(databases=[])
def test_lookup_complete_map_copy_releases_lock(tmp_path):
  """lookup_complete_map must copy the map after releasing the day RLock."""
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  day = "2026-09-01"
  started = threading.Event()
  slow = _SlowMemberMap({"host/1": 11}, started, hold_s=0.5)
  shard = store._shard(day)
  with shard.lock:
    shard.members["id-a"] = slow
    shard.complete["id-a"] = True
  acquired = []

  def lookup() -> None:
    assert store.lookup_complete_map(day, "id-a") == {"host/1": 11}

  def waiter() -> None:
    assert started.wait(timeout=2)
    got = shard.lock.acquire(timeout=0.05)
    acquired.append(got)
    if got:
      shard.lock.release()

  lookup_thread = threading.Thread(target=lookup)
  waiter_thread = threading.Thread(target=waiter)
  lookup_thread.start()
  waiter_thread.start()
  lookup_thread.join(timeout=3)
  waiter_thread.join(timeout=3)
  assert acquired == [True]


@pytest.mark.django_db(databases=[])
def test_wait_for_complete_copy_releases_lock(tmp_path):
  """wait_for_complete success path must copy after releasing the day RLock."""
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  day = "2026-09-01"
  started = threading.Event()
  slow = _SlowMemberMap({"host/1": 11}, started, hold_s=0.5)
  shard = store._shard(day)
  with shard.lock:
    shard.members["id-a"] = slow
    shard.complete["id-a"] = True
  acquired = []

  def wait() -> None:
    assert store.wait_for_complete(
      day,
      "id-a",
      timeout_s=2.0,
    ) == {"host/1": 11}

  def waiter() -> None:
    assert started.wait(timeout=2)
    got = shard.lock.acquire(timeout=0.05)
    acquired.append(got)
    if got:
      shard.lock.release()

  wait_thread = threading.Thread(target=wait)
  waiter_thread = threading.Thread(target=waiter)
  wait_thread.start()
  waiter_thread.start()
  wait_thread.join(timeout=3)
  waiter_thread.join(timeout=3)
  assert acquired == [True]


def _lock_hold_waiter(lock, started, timeout=0.05):
  acquired = []

  def waiter() -> None:
    assert started.wait(timeout=2)
    got = lock.acquire(timeout=timeout)
    acquired.append(got)
    if got:
      lock.release()

  return acquired, waiter


class _SlowItems(dict):
  """Dict whose items() sleeps so normalize CPU can be timed vs RLock."""

  def __init__(self, data, started, hold_s=0.4):
    super().__init__(data)
    self._started = started
    self._hold_s = hold_s

  def items(self):
    self._started.set()
    time.sleep(self._hold_s)
    return list(super().items())


class _SlowEvent(threading.Event):
  """Event whose set() sleeps so waiters can probe the store RLock."""

  def __init__(self, started, hold_s=0.4):
    super().__init__()
    self._started = started
    self._hold_s = hold_s

  def set(self):
    self._started.set()
    time.sleep(self._hold_s)
    super().set()


@pytest.mark.django_db(databases=[])
def test_finish_populate_lock_hold_normalizes_before_rlock(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  day = "2026-09-01"
  assert store.try_begin_populate(day, "id-a")
  started = threading.Event()
  acquired, waiter = _lock_hold_waiter(store._shard(day).lock, started)
  slow = _SlowItems({"host/1": 11}, started)

  def finish() -> None:
    store.finish_populate(
      day,
      "id-a",
      members=slow,
      complete=True,
    )

  finish_thread = threading.Thread(target=finish)
  waiter_thread = threading.Thread(target=waiter)
  finish_thread.start()
  waiter_thread.start()
  finish_thread.join(timeout=3)
  waiter_thread.join(timeout=3)
  assert acquired == [True]
  assert store.lookup_member(day, "id-a", "host/1") == 11


@pytest.mark.django_db(databases=[])
def test_store_complete_lock_hold_normalizes_before_rlock(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  day = "2026-09-01"
  started = threading.Event()
  acquired, waiter = _lock_hold_waiter(store._shard(day).lock, started)
  slow = _SlowItems({"host/1": 11}, started)

  def complete() -> None:
    store.store_complete(day, "id-a", slow)

  complete_thread = threading.Thread(target=complete)
  waiter_thread = threading.Thread(target=waiter)
  complete_thread.start()
  waiter_thread.start()
  complete_thread.join(timeout=3)
  waiter_thread.join(timeout=3)
  assert acquired == [True]
  assert store.lookup_complete_map(day, "id-a") == {"host/1": 11}


@pytest.mark.django_db(databases=[])
def test_merge_members_lock_hold_cas_none_first_key(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  assert store.merge_members("2026-09-01", "id-a", {"host/1": 11}) is True
  assert store.lookup_complete_map("2026-09-01", "id-a") == {"host/1": 11}


@pytest.mark.django_db(databases=[])
def test_merge_members_lock_hold_concurrent_cas(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  errors = []

  def merge_one(name: str, size: int) -> None:
    try:
      store.merge_members("2026-09-01", "id-a", {name: size})
    except Exception as exc:
      errors.append(exc)

  t1 = threading.Thread(target=merge_one, args=("host/1", 11))
  t2 = threading.Thread(target=merge_one, args=("host/2", 22))
  t1.start()
  t2.start()
  t1.join(timeout=3)
  t2.join(timeout=3)
  assert errors == []
  got = store.lookup_complete_map("2026-09-01", "id-a")
  assert got == {"host/1": 11, "host/2": 22}


@pytest.mark.django_db(databases=[])
def test_merge_members_lock_hold_copy_releases_lock(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  day = "2026-09-01"
  started = threading.Event()
  slow = _SlowMemberMap({"host/1": 11}, started, hold_s=0.5)
  shard = store._shard(day)
  with shard.lock:
    shard.members["id-a"] = slow
    shard.complete["id-a"] = True
  acquired, waiter = _lock_hold_waiter(shard.lock, started)

  def merge() -> None:
    assert store.merge_members(day, "id-a", {"host/2": 22}) is True

  merge_thread = threading.Thread(target=merge)
  waiter_thread = threading.Thread(target=waiter)
  merge_thread.start()
  waiter_thread.start()
  merge_thread.join(timeout=3)
  waiter_thread.join(timeout=3)
  assert acquired == [True]
  assert store.lookup_complete_map(day, "id-a") == {
    "host/1": 11,
    "host/2": 22,
  }


@pytest.mark.django_db(databases=[])
def test_members_load_hydrate_lock_hold_builds_outside_rlock(
  tmp_path,
  monkeypatch,
):
  archive = str(tmp_path / "archive")
  store = SyncTimedbArchiveMembersStore(archive)
  day = "2026-09-01"
  started = threading.Event()
  acquired, waiter = _lock_hold_waiter(store._shard(day).lock, started)

  def fake_isdir(_path: str) -> bool:
    return True

  def fake_listdir(_path: str) -> list[str]:
    return ["2026-09-01.json"]

  def fake_load(_path: str, _kind: str, default=None):
    return {
      "day_token": day,
      "identities": {
        "id-a": {
          "complete": True,
          "members": _SlowMemberMap({"host/1": 11}, started),
        },
      },
    }

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_store.os.path.isdir",
    fake_isdir,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_store.os.listdir",
    fake_listdir,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_store.load_persistence_document",
    fake_load,
  )
  load_thread = threading.Thread(target=store.load)
  waiter_thread = threading.Thread(target=waiter)
  load_thread.start()
  waiter_thread.start()
  load_thread.join(timeout=3)
  waiter_thread.join(timeout=3)
  assert acquired == [True]
  assert store.lookup_member(day, "id-a", "host/1") == 11


@pytest.mark.django_db(databases=[])
def test_get_day_skip_lock_hold_copies_after_release(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  day = "2026-09-01"
  started = threading.Event()

  class SlowSkip(Mapping):
    def __init__(self, data):
      self._data = dict(data)

    def __iter__(self):
      started.set()
      time.sleep(0.4)
      return iter(self._data)

    def __getitem__(self, key):
      return self._data[key]

    def __len__(self):
      return len(self._data)

  slow = SlowSkip({"kind": "read_error", "detail": "x"})
  shard = store._shard(day)
  with shard.lock:
    shard.day_skip = slow
  acquired, waiter = _lock_hold_waiter(shard.lock, started)

  def lookup() -> None:
    assert store.get_day_skip(day) == {
      "kind": "read_error",
      "detail": "x",
    }

  lookup_thread = threading.Thread(target=lookup)
  waiter_thread = threading.Thread(target=waiter)
  lookup_thread.start()
  waiter_thread.start()
  lookup_thread.join(timeout=3)
  waiter_thread.join(timeout=3)
  assert acquired == [True]


@pytest.mark.django_db(databases=[])
def test_event_set_lock_hold_after_release(tmp_path):
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  day = "2026-09-01"
  assert store.try_begin_populate(day, "id-a")
  started = threading.Event()
  slow_event = _SlowEvent(started)
  shard = store._shard(day)
  with shard.lock:
    shard.events["id-a"] = slow_event
  acquired, waiter = _lock_hold_waiter(shard.lock, started)

  def finish() -> None:
    store.finish_populate(
      day,
      "id-a",
      members={"host/1": 11},
      complete=True,
    )

  finish_thread = threading.Thread(target=finish)
  waiter_thread = threading.Thread(target=waiter)
  finish_thread.start()
  waiter_thread.start()
  finish_thread.join(timeout=3)
  waiter_thread.join(timeout=3)
  assert acquired == [True]
  assert slow_event.is_set()


@pytest.mark.django_db(databases=[])
def test_dequeue_populate_prefers_hot_over_cold_without_scan(tmp_path):
  """Hot deque popleft must beat cold without an O(n) rank scan."""
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  assert store.enqueue_populate({"day_token": "2026-01-01", "kind": "cold"})
  store.set_ingest_tar_hot("2026-01-02", reason="chunk_prewarm")
  assert store.enqueue_populate({"day_token": "2026-01-02", "kind": "hot"})
  store.set_ingest_tar_hot("2026-01-03", reason="populate_wait")
  assert store.enqueue_populate({"day_token": "2026-01-03", "kind": "hot2"})
  first = store.dequeue_populate(timeout_s=0.05)
  second = store.dequeue_populate(timeout_s=0.05)
  third = store.dequeue_populate(timeout_s=0.05)
  assert first["day_token"] == "2026-01-02"
  assert second["day_token"] == "2026-01-03"
  assert third["day_token"] == "2026-01-01"
  assert store.dequeue_populate(timeout_s=0.01) is None
  assert store._populate_queue_empty_locked()


@pytest.mark.django_db(databases=[])
def test_distinct_calendar_days_lock_concurrently(tmp_path):
  """Two calendar-day shards must not serialize on one process RLock."""
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  day_a = "2026-09-01"
  day_b = "2026-09-02"
  held_a = threading.Event()
  held_b = threading.Event()
  release_a = threading.Event()
  release_b = threading.Event()
  errors: list[BaseException] = []

  def hold_day(
    day: str, held: threading.Event, release: threading.Event
  ) -> None:
    try:
      with store._shard(day).lock:
        held.set()
        assert release.wait(timeout=2)
    except BaseException as exc:
      errors.append(exc)

  t_a = threading.Thread(
    target=hold_day,
    args=(day_a, held_a, release_a),
  )
  t_b = threading.Thread(
    target=hold_day,
    args=(day_b, held_b, release_b),
  )
  t_a.start()
  t_b.start()
  assert held_a.wait(timeout=1)
  assert held_b.wait(timeout=1)
  release_a.set()
  release_b.set()
  t_a.join(timeout=2)
  t_b.join(timeout=2)
  assert errors == []
  assert store._shard(day_a).lock is not store._shard(day_b).lock
  assert store._shard(day_a).lock is not store._lock


@pytest.mark.django_db(databases=[])
def test_warm_lookup_across_shards(tmp_path):
  """Warm point lookup and complete-map copy still work per day shard."""
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  store.store_complete("2026-09-01", "id-a", {"host/1": 11})
  store.store_complete("2026-09-02", "id-b", {"host/2": 22})
  assert store.is_fully_warm("2026-09-01", "id-a")
  assert store.is_fully_warm("2026-09-02", "id-b")
  assert store.lookup_member("2026-09-01", "id-a", "host/1") == 11
  assert store.lookup_member("2026-09-02", "id-b", "host/2") == 22
  assert store.lookup_complete_map("2026-09-01", "id-a") == {"host/1": 11}
  assert store.lookup_member("2026-09-01", "id-b", "host/2") is None
  assert store.lookup_member("2026-09-02", "id-a", "host/1") is None


def test_populate_pool_clears_tar_hot(tmp_path, monkeypatch):
  """DE-7: the populate worker clears the ``populate_enqueue`` hot marker."""
  import threading

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.lib.sync_timedb_archive_members_coord as coord
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    get_worker_pool_kind,
  )

  store = SyncTimedbArchiveMembersStore(str(tmp_path))
  set_process_archive_members_store(store)
  shutdown = threading.Event()
  jobs = [{"canonical": "/d/2026-10-17.tar.zst", "day_token": "2026-10-17"}]

  def _claim(timeout_s=1.0):
    if jobs:
      return jobs.pop()
    shutdown.set()
    return None

  monkeypatch.setattr(coord, "archive_members_populate_queue_claim", _claim)
  monkeypatch.setattr(coord, "complete_populate_queue_job", lambda job: None)
  monkeypatch.setattr(
    helpers, "execute_archive_members_populate_for_canonical", lambda c: {}
  )
  try:
    coord.set_ingest_tar_hot("2026-10-17", reason="populate_enqueue")
    coord.set_ingest_tar_hot("2026-10-18", reason="populate_wait")
    assert coord.ingest_tar_hot_for_day("2026-10-17")
    _run_populate_worker_entry(monkeypatch, shutdown)
    assert get_worker_pool_kind() is None, "worker pool kind leaked"
    assert not coord.ingest_tar_hot_for_day("2026-10-17")
    assert coord.ingest_tar_hot_for_day("2026-10-18"), "waiter owns its marker"
  finally:
    set_process_archive_members_store(None)


def test_enqueue_keeps_waiter_populate_wait_hot_reason(tmp_path, monkeypatch):
  """A waiter's ``populate_wait`` survives its own enqueue and the worker.

  ``request_archive_members_populate_and_wait`` sets ``populate_wait`` and
  then enqueues through ``enqueue_archive_members_populate``; the enqueue
  must not downgrade the reason to ``populate_enqueue``, or the populate
  worker clears the day while the waiter still waits.
  """
  import threading

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.lib.sync_timedb_archive_members_coord as coord
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
    set_process_archive_members_store,
  )

  store = SyncTimedbArchiveMembersStore(str(tmp_path))
  set_process_archive_members_store(store)
  shutdown = threading.Event()
  monkeypatch.setattr(
    helpers, "execute_archive_members_populate_for_canonical", lambda c: {}
  )
  try:
    coord.set_ingest_tar_hot("2026-10-20", reason="populate_wait")
    assert coord.enqueue_archive_members_populate(
      "/d/2026-10-20.tar.zst", "2026-10-20"
    )
    assert coord.ingest_tar_hot_reason_for_day("2026-10-20") == (
      "populate_wait"
    )
    claim = coord.archive_members_populate_queue_claim

    def _claim_once(timeout_s=1.0):
      job = claim(timeout_s=0.01)
      if job is None:
        shutdown.set()
      return job

    monkeypatch.setattr(
      coord, "archive_members_populate_queue_claim", _claim_once
    )
    _run_populate_worker_entry(monkeypatch, shutdown)
    assert coord.ingest_tar_hot_reason_for_day("2026-10-20") == (
      "populate_wait"
    ), "the waiter still waits; only its finally may clear the day"
    coord.enqueue_archive_members_populate(
      "/d/2026-10-21.tar.zst", "2026-10-21"
    )
    assert coord.ingest_tar_hot_reason_for_day("2026-10-21") == (
      "populate_enqueue"
    ), "a cold probe with no waiter still marks the day for the worker"
  finally:
    set_process_archive_members_store(None)


def test_populate_requeue_attempts_capped(tmp_path, monkeypatch):
  """DE-16: a populate job that always fails stops after the attempt ceiling."""
  import threading

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.lib.sync_timedb_archive_members_coord as coord
  from hpcperfstats.dbload.lib import conf_parser as cfg

  monkeypatch.setattr(cfg, "get_sync_archive_retry_max_attempts", lambda: 3)
  shutdown = threading.Event()
  queue = [{"canonical": "/d/2026-10-19.tar.zst", "day_token": "2026-10-19"}]
  seen = {"runs": 0, "requeue": 0, "complete": 0}

  def _claim(timeout_s=1.0):
    if queue:
      return queue.pop()
    shutdown.set()
    return None

  def _requeue(job):
    seen["requeue"] += 1
    queue.append(job)

  def _fail(_c):
    seen["runs"] += 1
    raise RuntimeError("populate always fails")

  monkeypatch.setattr(coord, "archive_members_populate_queue_claim", _claim)
  monkeypatch.setattr(coord, "requeue_populate_queue_job", _requeue)
  monkeypatch.setattr(
    coord,
    "complete_populate_queue_job",
    lambda job: seen.__setitem__("complete", seen["complete"] + 1),
  )
  monkeypatch.setattr(
    helpers, "execute_archive_members_populate_for_canonical", _fail
  )
  _run_populate_worker_entry(monkeypatch, shutdown)
  assert seen == {"runs": 3, "requeue": 2, "complete": 1}

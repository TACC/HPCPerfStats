"""Concurrent regression coverage for FT-safe process-local caches."""

from __future__ import annotations

import threading
import time
from pathlib import Path


def test_ingest_readiness_caches_expose_ft_safe_locks() -> None:
  """
  Head/path readiness caches must expose RLocks for free-threaded access.
  """
  import threading

  from hpcperfstats.dbload.lib import sync_timedb_ingest_readiness as ready

  assert isinstance(ready._HEAD_DB_CACHE_LOCK, type(threading.RLock()))
  assert isinstance(ready._PATH_READY_CACHE_LOCK, type(threading.RLock()))
  ready.reset_sync_ingest_readiness_caches()
  errors: list[BaseException] = []
  barrier = threading.Barrier(8)

  def _worker(idx: int) -> None:
    try:
      barrier.wait(timeout=5)
      for n in range(50):
        key = (f"host{idx % 3}", n % 10)
        now = time.time()
        with ready._HEAD_DB_CACHE_LOCK:
          ready._HEAD_DB_CACHE[key] = {
            "present": True,
            "checked_at": now,
          }
          ready._trim_head_db_cache()
        fp = (f"/tmp/p{idx % 4}", n, n)
        with ready._PATH_READY_CACHE_LOCK:
          ready._PATH_READY_CACHE[fp] = {
            "ready": True,
            "checked_at": now,
          }
          ready._trim_path_ready_cache()
        if n % 7 == 0:
          ready.reset_sync_ingest_readiness_caches()
    except BaseException as exc:
      errors.append(exc)

  threads = [
    threading.Thread(target=_worker, args=(i,), name=f"ready-cache-{i}")
    for i in range(8)
  ]
  for thread in threads:
    thread.start()
  for thread in threads:
    thread.join(timeout=30)
  assert not errors, errors
  ready.reset_sync_ingest_readiness_caches()


def test_host_itimes_caches_expose_ft_safe_locks() -> None:
  """
  Host itimes caches must expose RLocks for free-threaded access.
  """
  import threading

  from hpcperfstats.dbload.lib import sync_timedb_host_itimes as itimes

  assert isinstance(itimes._HOST_ITIMES_CACHE_LOCK, type(threading.RLock()))
  assert isinstance(
    itimes._HOST_SECOND_PRESENT_CACHE_LOCK,
    type(threading.RLock()),
  )
  itimes.reset_host_itimes_caches()
  errors: list[BaseException] = []
  barrier = threading.Barrier(8)

  def _worker(idx: int) -> None:
    try:
      barrier.wait(timeout=5)
      for n in range(50):
        key = (f"h{idx % 3}", n, n + 1)
        now = time.time()
        with itimes._HOST_ITIMES_CACHE_LOCK:
          itimes._HOST_ITIMES_CACHE[key] = {
            "times": (n,),
            "checked_at": now,
          }
          if len(itimes._HOST_ITIMES_CACHE) > 10:
            drop = next(iter(itimes._HOST_ITIMES_CACHE))
            itimes._HOST_ITIMES_CACHE.pop(drop, None)
        with itimes._HOST_SECOND_PRESENT_CACHE_LOCK:
          itimes._HOST_SECOND_PRESENT_CACHE[("h", n)] = (True, now)
        if n % 11 == 0:
          itimes.reset_host_itimes_caches()
    except BaseException as exc:
      errors.append(exc)

  threads = [
    threading.Thread(target=_worker, args=(i,), name=f"itimes-cache-{i}")
    for i in range(8)
  ]
  for thread in threads:
    thread.start()
  for thread in threads:
    thread.join(timeout=30)
  assert not errors, errors
  itimes.reset_host_itimes_caches()


def test_daily_archive_members_l1_cache_concurrent(
  monkeypatch, tmp_path: Path
) -> None:
  """
  Concurrent L1 members get/set/invalidate/merge must not raise.
  """
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  helpers.clear_daily_archive_members_cache()
  day = tmp_path / "2024-01-01.tar.zst"
  day.write_bytes(b"x")
  monkeypatch.setattr(
    helpers,
    "_daily_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    helpers,
    "_daily_archive_members_cache_key",
    lambda canonical: (canonical, "id"),
  )
  monkeypatch.setattr(
    helpers,
    "normalize_daily_compressed_path",
    lambda path: str(path),
  )
  errors: list[BaseException] = []
  barrier = threading.Barrier(8)
  path = str(day)

  def _worker(idx: int) -> None:
    try:
      barrier.wait(timeout=5)
      for n in range(40):
        helpers._store_daily_archive_members_cache(
          path,
          {f"m{n}": n + idx},
        )
        helpers._lookup_daily_archive_members_cache(path)
        helpers.merge_daily_archive_members_l1_cache(
          path,
          {f"m{n}": n + 1},
        )
        if n % 5 == 0:
          helpers.invalidate_daily_archive_members_cache(path)
        if n % 9 == 0:
          helpers.clear_daily_archive_members_cache()
    except BaseException as exc:
      errors.append(exc)

  threads = [
    threading.Thread(target=_worker, args=(i,), name=f"l1-cache-{i}")
    for i in range(8)
  ]
  for thread in threads:
    thread.start()
  for thread in threads:
    thread.join(timeout=30)
  assert not errors, errors
  helpers.clear_daily_archive_members_cache()


def test_daily_archive_members_l1_exposes_ft_safe_lock() -> None:
  """Daily archive L1 members cache must expose an RLock."""
  import threading

  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  assert isinstance(
    helpers._DAILY_ARCHIVE_MEMBERS_CACHE_LOCK,
    type(threading.RLock()),
  )
  assert isinstance(
    helpers._MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK,
    type(threading.RLock()),
  )


def test_unused_mark_entries_cache_module_is_removed() -> None:
  """Marks keep their master in the write-behind helper; the separate mark
  entries L1 cache had no importer and is gone."""
  import importlib.util

  assert (
    importlib.util.find_spec(
      "hpcperfstats.dbload.lib.sync_timedb_mark_entries_cache"
    )
    is None
  )

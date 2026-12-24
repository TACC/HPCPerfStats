"""Thread-safe calendar-day lists of claimed tar-append identities.

Attributes:
  AppendDayClaimLists: Process-local day -> deque helper (coordinator only).
  _DAY_REMAINDER_LOCK: Mutex for the in-memory day remainder maps.
  _DAY_APPEND_LEFT: Calendar day -> queued append jobs still unacked.
  _DAY_INGEST_LEFT: Calendar day -> queued ingest jobs still unacked.
  _DRIFT_SEEN: ``(kind, day, counter, store count)`` mismatches the last
    ``correct_day_remainders`` pass found.
"""

from __future__ import annotations

import os
import threading
from collections import deque
from itertools import islice
from typing import Any


class AppendDayClaimLists:
  """
  Process-local day -> deque of append claims.

  The job-store append LIST remains durable SoT. This structure only
  groups claims already taken by the append-coordinator. Empty day keys
  are deleted. Spawn workers must not mutate an instance.

  Args:
    lock (threading.Lock | None): Optional shared lock (tests inject).

  Attributes:
    _lock: Mutex covering the day map.
    _days: Calendar day ``YYYY-MM-DD`` -> claim deque.
    _sizes: Parked identity -> raw file size, filled by ``batch_bytes`` and
      dropped when the claim is popped (a closed raw file does not grow).
  """

  def __init__(self, lock: threading.Lock | None = None) -> None:
    """
    Create an empty day-keyed claim map.

    Args:
      lock (threading.Lock | None): Optional lock; default is a new Lock.

    Returns:
      None

    Examples:
      >>> AppendDayClaimLists().peek_len("2026-08-01")
      0
    """
    self._lock = lock if lock is not None else threading.Lock()
    self._days: dict[str, deque[Any]] = {}
    self._sizes: dict[str, int] = {}

  def add(self, day: str, claim: Any) -> None:
    """
    Append ``claim`` under ``day``, creating the deque when needed.

    Args:
      day (str): Calendar day ``YYYY-MM-DD``.
      claim (Any): Claimed append job (identity + lease token).

    Returns:
      None

    Examples:
      >>> lists = AppendDayClaimLists()
      >>> lists.add("2026-08-01", "c1")
      >>> lists.peek_len("2026-08-01")
      1
    """
    key = str(day or "")
    if not key:
      return
    with self._lock:
      bucket = self._days.get(key)
      if bucket is None:
        bucket = deque()
        self._days[key] = bucket
      bucket.append(claim)

  def pop_batch(self, day: str, n: int) -> list[Any]:
    """
    Pop up to ``n`` claims from ``day``; delete the key when empty.

    Args:
      day (str): Calendar day ``YYYY-MM-DD``.
      n (int): Maximum claims to pop (clamped to >= 0).

    Returns:
      list[Any]: Claims in FIFO order (may be shorter than ``n``).

    Examples:
      >>> lists = AppendDayClaimLists()
      >>> lists.add("2026-08-01", "a")
      >>> lists.add("2026-08-01", "b")
      >>> lists.pop_batch("2026-08-01", 2)
      ['a', 'b']
      >>> lists.peek_len("2026-08-01")
      0
    """
    key = str(day or "")
    take = max(0, int(n))
    if not key or take == 0:
      return []
    out: list[Any] = []
    with self._lock:
      bucket = self._days.get(key)
      if bucket is None:
        return []
      while take > 0 and bucket:
        out.append(bucket.popleft())
        self._sizes.pop(str(getattr(out[-1], "identity", "") or ""), None)
        take -= 1
      if not bucket:
        del self._days[key]
    return out

  def peek_len(self, day: str) -> int:
    """
    Return the claim count for ``day`` without popping.

    Args:
      day (str): Calendar day ``YYYY-MM-DD``.

    Returns:
      int: Length of that day's deque, or 0 when the key is absent.

    Examples:
      >>> AppendDayClaimLists().peek_len("missing")
      0
    """
    key = str(day or "")
    with self._lock:
      bucket = self._days.get(key)
      return 0 if bucket is None else len(bucket)

  def peek_batch(self, day: str, n: int) -> list[Any]:
    """
    Return up to ``n`` oldest claims for ``day`` without popping them.

    Args:
      day (str): Calendar day ``YYYY-MM-DD``.
      n (int): Maximum claims to return (clamped to >= 0).

    Returns:
      list[Any]: Claims in FIFO order (may be shorter than ``n``).

    Examples:
      >>> lists = AppendDayClaimLists()
      >>> lists.add("2026-06-01", "a")
      >>> lists.peek_batch("2026-06-01", 5), lists.peek_len("2026-06-01")
      (['a'], 1)
    """
    key = str(day or "")
    with self._lock:
      bucket = self._days.get(key)
      return [] if bucket is None else list(islice(bucket, max(0, int(n))))

  def batch_bytes(self, day: str, n: int) -> int:
    """
    Return the raw bytes of the next ``n`` claims of ``day``.

    Each size is read once while the claim is parked (the space gate asks
    every tick under pressure); a file that cannot be read counts 0 and is
    read again next time.

    Args:
      day (str): Calendar day ``YYYY-MM-DD``.
      n (int): Number of oldest claims to measure.

    Returns:
      int: Sum of their file sizes.

    Examples:
      >>> lists = AppendDayClaimLists()
      >>> lists.add("2026-06-01", type("C", (), {"identity": "/nope"})())
      >>> lists.batch_bytes("2026-06-01", 5)
      0
    """
    idents = [
      str(getattr(c, "identity", "") or "") for c in self.peek_batch(day, n)
    ]
    with self._lock:
      known = {i: self._sizes[i] for i in idents if i in self._sizes}
    for ident in set(idents) - set(known):
      try:
        known[ident] = int(os.path.getsize(ident))
      except OSError:
        continue
      with self._lock:
        self._sizes[ident] = known[ident]
    return sum(known.get(i, 0) for i in idents)

  def peek_first(self, day: str) -> Any:
    """
    Return the oldest claim for ``day`` without popping.

    Args:
      day (str): Calendar day ``YYYY-MM-DD``.

    Returns:
      Any: First claim, or ``None`` when the day key is absent.

    Examples:
      >>> AppendDayClaimLists().peek_first("missing") is None
      True
    """
    key = str(day or "")
    with self._lock:
      bucket = self._days.get(key)
      if not bucket:
        return None
      return bucket[0]

  def day_keys(self) -> tuple[str, ...]:
    """
    Return day keys that currently have at least one claim.

    Returns:
      tuple[str, ...]: Snapshot of non-empty day keys.

    Examples:
      >>> AppendDayClaimLists().day_keys()
      ()
    """
    with self._lock:
      return tuple(self._days.keys())

  def claim_identities(self) -> tuple[str, ...]:
    """
    Return stats-file identities held in every day list.

    Args:
      None

    Returns:
      tuple[str, ...]: Identities currently parked, oldest day-key order.

    Examples:
      >>> lists = AppendDayClaimLists()
      >>> lists.add("2026-08-01", type("C", (), {"identity": "/raw/a"})())
      >>> lists.claim_identities()
      ('/raw/a',)
    """
    with self._lock:
      out: list[str] = []
      for bucket in self._days.values():
        for claim in bucket:
          ident = str(getattr(claim, "identity", "") or "")
          if ident:
            out.append(ident)
      return tuple(out)

  def clear(self) -> None:
    """
    Drop every day key (tests / coordinator restart in-process).

    Returns:
      None

    Examples:
      >>> lists = AppendDayClaimLists()
      >>> lists.add("2026-08-01", "c")
      >>> lists.clear()
      >>> lists.day_keys()
      ()
    """
    with self._lock:
      self._days.clear()
      self._sizes.clear()


_DAY_REMAINDER_LOCK = threading.Lock()
_DAY_APPEND_LEFT: dict[str, int] = {}
_DAY_INGEST_LEFT: dict[str, int] = {}
_DRIFT_SEEN: set[tuple[str, str, int, int]] = set()


def note_day_remainder(kind: str, day: str, delta: int) -> None:
  """
  Adjust the in-memory count of queued ingest or append jobs for one day.

  Args:
    kind (str): ``ingest`` or ``append``.
    day (str): Calendar day ``YYYY-MM-DD``.
    delta (int): ``+1`` on enqueue, ``-1`` on ack or dead-letter.

  Returns:
    None

  Examples:
    >>> reset_day_remainder_for_tests()
    >>> note_day_remainder("append", "2026-08-01", 1)
    >>> day_remainder("append", "2026-08-01")
    1
  """
  key = str(day or "")
  which = str(kind or "")
  if not key or which not in ("ingest", "append") or int(delta) == 0:
    return
  bucket = _DAY_APPEND_LEFT if which == "append" else _DAY_INGEST_LEFT
  with _DAY_REMAINDER_LOCK:
    cur = bucket.get(key, 0) + int(delta)
    if cur <= 0:
      bucket.pop(key, None)
    else:
      bucket[key] = cur


def day_remainder(kind: str, day: str) -> int:
  """
  Return the in-memory queued-job count for one day and kind.

  Args:
    kind (str): ``ingest`` or ``append``.
    day (str): Calendar day ``YYYY-MM-DD``.

  Returns:
    int: Count, or 0 when the day is absent.

  Examples:
    >>> day_remainder("append", "missing")
    0
  """
  key = str(day or "")
  which = str(kind or "")
  if not key or which not in ("ingest", "append"):
    return 0
  bucket = _DAY_APPEND_LEFT if which == "append" else _DAY_INGEST_LEFT
  with _DAY_REMAINDER_LOCK:
    return int(bucket.get(key, 0))


def remainder_day_for_identity(identity: str) -> str | None:
  """
  Return the calendar day that owns ``identity`` in the remainder counter.

  DE-32: increments and decrements must agree, and must agree with the
  day-close entry gate (``_calendar_day_for_ingest_path``). All three use the
  daily-tar day of the raw path: filename epoch, else mtime; never the parsed
  first sample, which can fall on another day than the file name.

  Args:
    identity (str): Ingest or append identity (bare path; a legacy
      ``path|size|mtime`` suffix is stripped).

  Returns:
    str | None: ``YYYY-MM-DD``, or None when unresolved.

  Examples:
    >>> remainder_day_for_identity("/no/such/dir/not-an-epoch") is None
    True
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _derive_stats_path_date,
  )

  text = str(identity or "")
  path = text.rsplit("|", 2)[0] if "|" in text else text
  if not path:
    return None
  day = _derive_stats_path_date(path, None)
  return day.isoformat() if day is not None else None


def _count_store_jobs_by_day(job_store: Any) -> dict[str, dict[str, int]]:
  """
  Count the store's queued plus in-flight ingest and append jobs per day.

  Args:
    job_store (Any): ``SyncTimedbJobStore``, or None.

  Returns:
    dict[str, dict[str, int]]: ``ingest`` and ``append`` -> day -> jobs.

  Examples:
    >>> _count_store_jobs_by_day(None)
    {'ingest': {}, 'append': {}}
  """
  counts: dict[str, dict[str, int]] = {"ingest": {}, "append": {}}
  if job_store is None:
    return counts
  inflight = getattr(job_store, "_inflight", None) or {}
  queued = {
    "ingest": list(job_store.ingest_identities() or []),
    "append": list(job_store.list_slice("append", 0, -1) or []),
  }
  for kind, idents in queued.items():
    for ident in set(idents) | set(inflight.get(kind) or {}):
      day = remainder_day_for_identity(ident)
      if day:
        counts[kind][day] = counts[kind].get(day, 0) + 1
  return counts


def correct_day_remainders(job_store: Any) -> list[tuple[str, str, int, int]]:
  """
  Set day counters that stay wrong to the job store's own count.

  A lost decrement keeps a day ``append_pending`` (never sealed), a lost
  increment lets it seal early, and nothing else recounts until a restart. A
  job moves between store and counter in two steps, so only a mismatch two
  consecutive passes saw unchanged is corrected.

  Args:
    job_store (Any): ``SyncTimedbJobStore``, or None (nothing is corrected).

  Returns:
    list[tuple[str, str, int, int]]: ``(kind, day, was, now)`` corrected.

  Examples:
    >>> correct_day_remainders(None)
    []
  """
  if job_store is None:
    return []
  live = _count_store_jobs_by_day(job_store)
  fixed = []
  with _DAY_REMAINDER_LOCK:
    drift = {
      (kind, day, bucket.get(day, 0), live[kind].get(day, 0))
      for kind, bucket in (
        ("append", _DAY_APPEND_LEFT),
        ("ingest", _DAY_INGEST_LEFT),
      )
      for day in bucket.keys() | live[kind].keys()
      if bucket.get(day, 0) != live[kind].get(day, 0)
    }
    for kind, day, was, now in sorted(drift & _DRIFT_SEEN):
      bucket = _DAY_APPEND_LEFT if kind == "append" else _DAY_INGEST_LEFT
      if now:
        bucket[day] = now
      else:
        bucket.pop(day, None)
      fixed.append((kind, day, was, now))
    _DRIFT_SEEN.clear()
    _DRIFT_SEEN.update(drift.difference(fixed))
  return fixed


def rebuild_day_remainders_from_job_store(job_store: Any) -> dict[str, int]:
  """
  Recount queued plus in-flight ingest and append jobs per day from the store.

  The counter is memory-only; after a restart it read zero while the persisted
  job store still held work (DE-32). Call once at boot, before day close
  claims, so per-day gates see the real backlog.

  Args:
    job_store (Any): ``SyncTimedbJobStore`` (needs ``ingest_identities``,
      ``list_slice`` and the ``_inflight`` map).

  Returns:
    dict[str, int]: ``{"ingest": n, "append": n}`` identities counted.

  Examples:
    >>> rebuild_day_remainders_from_job_store(None)
    {'ingest': 0, 'append': 0}
  """
  counts = _count_store_jobs_by_day(job_store)
  with _DAY_REMAINDER_LOCK:
    _DAY_APPEND_LEFT.clear()
    _DAY_INGEST_LEFT.clear()
    _DAY_APPEND_LEFT.update(counts["append"])
    _DAY_INGEST_LEFT.update(counts["ingest"])
  return {kind: sum(by_day.values()) for kind, by_day in counts.items()}


def reset_day_remainder_for_tests() -> None:
  """
  Clear process-local day remainder counts.

  Returns:
    None

  Examples:
    >>> note_day_remainder("ingest", "2026-08-01", 1)
    >>> reset_day_remainder_for_tests()
    >>> day_remainder("ingest", "2026-08-01")
    0
  """
  with _DAY_REMAINDER_LOCK:
    _DAY_APPEND_LEFT.clear()
    _DAY_INGEST_LEFT.clear()

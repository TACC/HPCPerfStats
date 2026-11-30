"""
Shared host_data timestamp probes for sync_timedb ingest and archive gate.

Attributes:
  HOST_ITIMES_SET_OVERFLOW: Attribute.
  _HOST_ITIMES_CACHE: Attribute.
  _HOST_ITIMES_CACHE_LOCK: FT-safe RLock for host itimes L1 cache.
  _HOST_ITIMES_CACHE_MAX_ENTRIES: Attribute.
  _HOST_ITIMES_CACHE_REFRESH_SECONDS: Attribute.
  _HOST_ITIMES_CHUNK_HOURS: Attribute.
  _HOST_ITIMES_SET_OVERFLOW: Attribute.
  _HOST_SECOND_PRESENT_CACHE: Attribute.
  _HOST_SECOND_PRESENT_CACHE_LOCK: FT-safe RLock for second-present L1 cache.
  _HOST_SECOND_PRESENT_CACHE_MAX_ENTRIES: Attribute.
  _HOST_SECOND_PRESENT_CACHE_TTL_S: Attribute.
  _ITIMES_TIMEOUT_WARNED: Attribute.
  _ITIMES_TIMEOUT_WARNED_LOCK: FT-safe RLock for timeout-warned set.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from django.db.utils import DatabaseError, OperationalError

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.dbload.lib.db_unavailable import (
  is_query_bounded_failure_error,
)
from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.site.lib.machine.models import host_data

HOST_ITIMES_SET_OVERFLOW = object()

_HOST_ITIMES_CACHE = {}
_HOST_ITIMES_CACHE_LOCK = threading.RLock()
_HOST_ITIMES_CACHE_REFRESH_SECONDS = 20
_HOST_ITIMES_CACHE_MAX_ENTRIES = 2000
_HOST_SECOND_PRESENT_CACHE = {}
_HOST_SECOND_PRESENT_CACHE_LOCK = threading.RLock()
_HOST_SECOND_PRESENT_CACHE_TTL_S = 60
_HOST_SECOND_PRESENT_CACHE_MAX_ENTRIES = 50000
# Non-overlapping sub-windows for wide itimes scans (hours).
_HOST_ITIMES_CHUNK_HOURS = 24
_ITIMES_TIMEOUT_WARNED = set()
_ITIMES_TIMEOUT_WARNED_LOCK = threading.RLock()

# Back-compat alias for sync_timedb module attribute re-exports.
_HOST_ITIMES_SET_OVERFLOW = HOST_ITIMES_SET_OVERFLOW


def reset_host_itimes_caches() -> None:
  """
  Clear per-process itimes caches between sync_timedb sessions.

  Returns:
    None

  Examples:
    >>> reset_host_itimes_caches()  # doctest: +SKIP
  """
  with _HOST_ITIMES_CACHE_LOCK:
    _HOST_ITIMES_CACHE.clear()
  with _HOST_SECOND_PRESENT_CACHE_LOCK:
    _HOST_SECOND_PRESENT_CACHE.clear()
  with _ITIMES_TIMEOUT_WARNED_LOCK:
    _ITIMES_TIMEOUT_WARNED.clear()


def _log_itimes_query_bounded_failure(
  hostname: Any,
  ts_low: Any,
  ts_high: Any,
  exc: Any,
) -> None:
  """
  Internal helper to log the itimes query bounded failure.

  Warns once per ``(hostname, ts_low, ts_high)`` window per process; repeat
  failures for the same window log nothing.

  Args:
    hostname (Any): Hostname passed to this helper.
    ts_low (Any): Window start (``datetime``).
    ts_high (Any): Window end (``datetime``).
    exc (Any): Exception instance being classified or logged.

  Returns:
    None

  Examples:
    >>> import contextlib, io
    >>> from datetime import datetime, timezone
    >>> lo = datetime(2026, 8, 20, tzinfo=timezone.utc)
    >>> hi = datetime(2026, 8, 21, tzinfo=timezone.utc)
    >>> buf = io.StringIO()
    >>> with contextlib.redirect_stdout(buf):
    ...   for _ in range(2):
    ...     _log_itimes_query_bounded_failure(
    ...       "c101-001", lo, hi, TimeoutError("statement timeout")
    ...     )
    >>> lines = buf.getvalue().splitlines()
    >>> len(lines)
    1
    >>> print(lines[0].split("] ", 1)[1])  # doctest: +NORMALIZE_WHITESPACE
    WARN: host_itimes scan query bounded failure host=c101-001
      window=2026-08-20T00:00:00+00:00..2026-08-21T00:00:00+00:00:
      statement timeout
    >>> _ITIMES_TIMEOUT_WARNED.discard(
    ...   ("c101-001", int(lo.timestamp()), int(hi.timestamp()))
    ... )
  """
  warn_key = (hostname, int(ts_low.timestamp()), int(ts_high.timestamp()))
  with _ITIMES_TIMEOUT_WARNED_LOCK:
    if warn_key in _ITIMES_TIMEOUT_WARNED:
      return
    _ITIMES_TIMEOUT_WARNED.add(warn_key)
  log_print(
    f"WARN: host_itimes scan query bounded failure host={hostname} window={ts_low.isoformat()}..{ts_high.isoformat()}: {exc}",
    flush=True,
  )


def _iter_host_itimes_chunk_bounds(ts_low: Any, ts_high: Any) -> Iterator[Any]:
  """
  Yield ``(chunk_low, chunk_high)`` pairs covering ``[ts_low, ts_high)``.

  Args:
    ts_low (Any): Ts low passed to this helper.
    ts_high (Any): Ts high passed to this helper.

  Yields:
    Iterator[Any]: Value produced by this call (type depends on inputs).

  Examples:
    >>> _iter_host_itimes_chunk_bounds(None, None)  # doctest: +SKIP
  """
  span = ts_high - ts_low
  if span <= timedelta(hours=_HOST_ITIMES_CHUNK_HOURS):
    yield ts_low, ts_high
    return
  chunk = timedelta(hours=_HOST_ITIMES_CHUNK_HOURS)
  cur = ts_low
  while cur < ts_high:
    nxt = min(cur + chunk, ts_high)
    yield cur, nxt
    cur = nxt


def _collect_distinct_unix_seconds(
  hostname: Any,
  ts_low: Any,
  ts_high: Any,
  itimes_set: Any,
) -> Any:
  """
  Populate ``itimes_set`` from DB; return ``HOST_ITIMES_SET_OVERFLOW`` when.

    over.

    cap.

  Args:
    hostname (Any): Hostname passed to this helper.
    ts_low (Any): Ts low passed to this helper.
    ts_high (Any): Ts high passed to this helper.
    itimes_set (Any): Itimes set passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _collect_distinct_unix_seconds(None, None, None, None)  # doctest: +SKIP
  """
  qs_times = (
    host_data.objects.filter(
      host=hostname,
      time__gte=ts_low,
      time__lt=ts_high,
    )
    .values_list("time", flat=True)
    .distinct()
  )
  max_timestamps = cfg.get_sync_host_itimes_cache_max_timestamps_per_entry()
  for dt in qs_times.iterator():
    if dt is None:
      continue
    if dt.tzinfo is None:
      dt = dt.replace(tzinfo=UTC)
    itimes_set.add(int(dt.timestamp()))
    if len(itimes_set) > max_timestamps:
      return HOST_ITIMES_SET_OVERFLOW
  return None


def host_recent_timestamps_cached(
  hostname: Any,
  ts_low: Any,
  ts_high: Any,
) -> Any:
  """
  Return cached distinct Unix seconds for ``hostname`` in ``[ts_low, ts_high)``.

  Args:
    hostname (Any): Hostname passed to this helper.
    ts_low (Any): Ts low passed to this helper.
    ts_high (Any): Ts high passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Raised when ``host_recent_timestamps_cached`` hits a
    ``Exception`` failure path.

  Examples:
    >>> host_recent_timestamps_cached(None, None, None)  # doctest: +SKIP
  """
  key = (hostname, int(ts_low.timestamp()), int(ts_high.timestamp()))
  now = time.time()
  with _HOST_ITIMES_CACHE_LOCK:
    cached = _HOST_ITIMES_CACHE.get(key)
    if cached and (
      now - cached["checked_at"] <= _HOST_ITIMES_CACHE_REFRESH_SECONDS
    ):
      return set(cached["times"])
  itimes_set = set()
  try:
    for chunk_low, chunk_high in _iter_host_itimes_chunk_bounds(
      ts_low, ts_high
    ):
      overflow = _collect_distinct_unix_seconds(
        hostname,
        chunk_low,
        chunk_high,
        itimes_set,
      )
      if overflow is HOST_ITIMES_SET_OVERFLOW:
        return HOST_ITIMES_SET_OVERFLOW
  except (OperationalError, DatabaseError) as exc:
    if is_query_bounded_failure_error(exc):
      _log_itimes_query_bounded_failure(hostname, ts_low, ts_high, exc)
      return HOST_ITIMES_SET_OVERFLOW
    raise
  max_timestamps = cfg.get_sync_host_itimes_cache_max_timestamps_per_entry()
  with _HOST_ITIMES_CACHE_LOCK:
    if len(itimes_set) <= max_timestamps:
      _HOST_ITIMES_CACHE[key] = {
        "times": tuple(itimes_set),
        "checked_at": now,
      }
    if len(_HOST_ITIMES_CACHE) > _HOST_ITIMES_CACHE_MAX_ENTRIES:
      oldest_keys = sorted(
        _HOST_ITIMES_CACHE.keys(),
        key=lambda k: _HOST_ITIMES_CACHE[k]["checked_at"],
      )[:100]
      for drop_key in oldest_keys:
        _HOST_ITIMES_CACHE.pop(drop_key, None)
  return itimes_set


def host_timestamp_second_present_in_db(host: Any, unix_second: Any) -> Any:
  """
  Per-(host, second) exists probe when host_itimes cache overflows.

  Args:
    host (Any): Host passed to this helper.
    unix_second (Any): Unix second passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> host_timestamp_second_present_in_db(None, None)  # doctest: +SKIP
  """
  key = (str(host).strip(), int(unix_second))
  now = time.time()
  with _HOST_SECOND_PRESENT_CACHE_LOCK:
    cached = _HOST_SECOND_PRESENT_CACHE.get(key)
    if cached and (now - cached[1] <= _HOST_SECOND_PRESENT_CACHE_TTL_S):
      return cached[0]
  ts_low = datetime.fromtimestamp(int(unix_second), tz=UTC)
  ts_high = ts_low + timedelta(seconds=1)
  present = host_data.objects.filter(
    host=key[0],
    time__gte=ts_low,
    time__lt=ts_high,
  ).exists()
  with _HOST_SECOND_PRESENT_CACHE_LOCK:
    _HOST_SECOND_PRESENT_CACHE[key] = (present, now)
    if len(_HOST_SECOND_PRESENT_CACHE) > _HOST_SECOND_PRESENT_CACHE_MAX_ENTRIES:
      oldest = sorted(
        _HOST_SECOND_PRESENT_CACHE.keys(),
        key=lambda k: _HOST_SECOND_PRESENT_CACHE[k][1],
      )[:1000]
      for drop_key in oldest:
        _HOST_SECOND_PRESENT_CACHE.pop(drop_key, None)
  return present


def host_timestamp_seconds_present_batch(
  pairs: Iterable[tuple[Any, Any]],
) -> dict[tuple[str, int], bool]:
  """
  Batched ``(host, unix_second)`` presence probe (one SQL round trip).

  Oracle for this helper is sequential ``host_timestamp_second_present_in_db``
  calls on the same pairs.

  Args:
    pairs (Iterable[tuple[Any, Any]]): Host and Unix-second pairs.

  Returns:
    dict[tuple[str, int], bool]: Presence map keyed by ``(host, unix_second)``.

  Examples:
    >>> host_timestamp_seconds_present_batch([])  # doctest: +SKIP
    {}
  """
  normalized: list[tuple[str, int]] = []
  seen: set[tuple[str, int]] = set()
  for host, unix_second in pairs:
    key = (str(host).strip(), int(unix_second))
    if key in seen:
      continue
    seen.add(key)
    normalized.append(key)
  if not normalized:
    return {}
  now = time.time()
  out: dict[tuple[str, int], bool] = {}
  with _HOST_SECOND_PRESENT_CACHE_LOCK:
    pending: list[tuple[str, int]] = []
    for key in normalized:
      cached = _HOST_SECOND_PRESENT_CACHE.get(key)
      if cached and (now - cached[1] <= _HOST_SECOND_PRESENT_CACHE_TTL_S):
        out[key] = cached[0]
      else:
        pending.append(key)
  if not pending:
    return out
  from django.db import connection

  hosts = [k[0] for k in pending]
  seconds = [k[1] for k in pending]
  sql = """
    WITH probes AS (
      SELECT * FROM unnest(%s::text[], %s::bigint[]) AS t(host, unix_second)
    )
    SELECT p.host, p.unix_second,
      EXISTS (
        SELECT 1 FROM host_data hd
        WHERE hd.host = p.host
          AND hd.time >= to_timestamp(p.unix_second)
          AND hd.time < to_timestamp(p.unix_second + 1)
      ) AS present
    FROM probes p
  """
  with connection.cursor() as cursor:
    cursor.execute(sql, [hosts, seconds])
    for host, unix_second, present in cursor.fetchall():
      key = (str(host).strip(), int(unix_second))
      out[key] = bool(present)
      with _HOST_SECOND_PRESENT_CACHE_LOCK:
        _HOST_SECOND_PRESENT_CACHE[key] = (out[key], now)
        if (
          len(_HOST_SECOND_PRESENT_CACHE)
          > _HOST_SECOND_PRESENT_CACHE_MAX_ENTRIES
        ):
          oldest = sorted(
            _HOST_SECOND_PRESENT_CACHE.keys(),
            key=lambda k: _HOST_SECOND_PRESENT_CACHE[k][1],
          )[:1000]
          for drop_key in oldest:
            _HOST_SECOND_PRESENT_CACHE.pop(drop_key, None)
  return out


def host_sampled_timestamp_seconds_all_present(
  host: Any,
  unix_seconds: int,
) -> Any:
  """
  Return whether every Unix second in ``unix_seconds`` exists for ``host`` in.

    DB.

  Args:
    host (Any): Host passed to this helper.
    unix_seconds (int): Integer value for unix seconds.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> host_sampled_timestamp_seconds_all_present(None, 0)  # doctest: +SKIP
  """
  if not unix_seconds:
    return False
  host_key = str(host).strip()
  seconds = {int(s) for s in unix_seconds}
  ts_low = datetime.fromtimestamp(min(seconds), tz=UTC)
  ts_high = datetime.fromtimestamp(max(seconds), tz=UTC) + timedelta(seconds=1)
  itimes_set = host_recent_timestamps_cached(host_key, ts_low, ts_high)
  if itimes_set is HOST_ITIMES_SET_OVERFLOW:
    batch = host_timestamp_seconds_present_batch(
      (host_key, unix_second) for unix_second in seconds
    )
    return all(
      batch.get((host_key, unix_second), False) for unix_second in seconds
    )
  return all(unix_second in itimes_set for unix_second in seconds)

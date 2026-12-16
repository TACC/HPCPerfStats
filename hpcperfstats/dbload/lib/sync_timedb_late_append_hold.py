"""
Late-segment hold for sealed, tar-dropped days at append dispatch.

A raw segment that arrives for a day whose tar was sealed and dropped can be
appended only after a restore of the whole day (multi-TB on a busy site).
The append dispatch keeps that restore parked while the day's parked late
bytes are under ``LATE_HOLD_MAX_SEALED_FRACTION`` of its sealed file size,
and for at most ``LATE_HOLD_MAX_FACTOR`` x ``sync_seal_quiet_hours`` from the
day's first pending time, so one restore appends a batch of late segments.
The first pending time per day survives restarts in
``.sync_timedb_late_append_hold.json`` (registry kind ``late_append_hold``);
an entry is dropped once the day's tar exists again. Only the
append-coordinator thread calls in, and it writes the sidecar only when a
day starts or ends a hold.

Attributes:
  LATE_HOLD_MAX_SEALED_FRACTION: Parked late bytes, as a fraction of the
    sealed ``.tar.zst`` (else ``.tar.gz``) size, at which a restore releases.
  LATE_HOLD_MAX_FACTOR: Multiple of ``sync_seal_quiet_hours``, counted from
    the day's first pending time, after which a restore releases.
  _LOCK: Guard for ``_STATE``.
  _STATE: Cached sidecar ``path``, its ``{day: first_pending_at}``
    ``entries``, and the days whose release this process already logged.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.dbload.lib.archive_compress import compressed_sibling_paths
from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.sync_timedb_persistence import (
  artifact_path,
  load_persistence_document,
  save_persistence_document,
)

LATE_HOLD_MAX_SEALED_FRACTION = 0.10
LATE_HOLD_MAX_FACTOR = 2
_LOCK = threading.Lock()
_STATE: dict[str, Any] = {"path": None, "entries": {}, "released": set()}


def _entries_locked() -> tuple[str, dict[str, float]]:
  """
  Return the sidecar path and its cached entries, loading them once.

  The caller holds ``_LOCK``. A new archive directory (another path)
  reloads; a missing or unreadable file reads as no entries.

  Returns:
    tuple[str, dict[str, float]]: Sidecar path and ``{day: first_pending_at}``.

  Examples:
    >>> with _LOCK:
    ...   isinstance(_entries_locked()[1], dict)  # doctest: +SKIP
    True
  """
  path = artifact_path(cfg.get_archive_dir_path(), "late_append_hold")
  if _STATE["path"] != path:
    doc = load_persistence_document(path, "late_append_hold")
    entries: dict[str, float] = {}
    for day, ts in (doc.get("entries") or {}).items():
      try:
        entries[str(day)] = float(ts)
      except TypeError, ValueError:
        continue
    _STATE.update(path=path, entries=entries, released=set())
  return _STATE["path"], _STATE["entries"]


def _save_locked(path: str, entries: dict[str, float]) -> None:
  """
  Persist the entries; a failed write keeps the in-memory copy and WARNs.

  Args:
    path (str): Sidecar path.
    entries (dict[str, float]): ``{day: first_pending_at}``.

  Returns:
    None

  Examples:
    >>> _save_locked("/nonexistent/x.json", {})  # doctest: +SKIP
  """
  try:
    save_persistence_document(path, "late_append_hold", {"entries": entries})
  except OSError as exc:
    log_print(
      f"WARN: append late_hold save failed path={path} err={exc!r}",
      flush=True,
    )


def _sealed_size(tar_path: str) -> int:
  """
  Return the size of the day's sealed copy, or 0 when it has none.

  Args:
    tar_path (str): Daily ``YYYY-MM-DD.tar`` path.

  Returns:
    int: ``.tar.zst`` size, else ``.tar.gz`` size, else 0.

  Examples:
    >>> _sealed_size("/nonexistent/2026-01-02.tar")
    0
  """
  for path in compressed_sibling_paths(tar_path):
    try:
      return int(os.path.getsize(path))
    except OSError:
      continue
  return 0


def late_hold(
  day: str,
  tar_path: str,
  pending_bytes: int,
  *,
  now: float | None = None,
) -> bool:
  """
  Return True while a restore of sealed ``day`` for late segments waits.

  A day holds only while its tar is missing and a sealed copy exists. The
  first call for a day records its first pending time (persisted, logged
  once as ``append late_hold begin``). The hold ends when ``pending_bytes``
  reach ``LATE_HOLD_MAX_SEALED_FRACTION`` of the sealed size, or
  ``LATE_HOLD_MAX_FACTOR`` x ``sync_seal_quiet_hours`` after the first
  pending time (logged once per process as ``append late_hold release``);
  the entry stays until ``clear_late_hold``.

  Args:
    day (str): Calendar day ``YYYY-MM-DD``.
    tar_path (str): The day's daily tar path.
    pending_bytes (int): Raw bytes of the day's parked append claims.
    now (float | None): Unix time; None reads the clock.

  Returns:
    bool: True to keep the restore parked.

  Examples:
    >>> late_hold("2026-01-02", "/nonexistent/2026-01-02.tar", 0)
    False
  """
  sealed = _sealed_size(tar_path)
  if sealed <= 0 or os.path.isfile(tar_path):
    return False
  now = time.time() if now is None else float(now)
  with _LOCK:
    path, entries = _entries_locked()
    first = entries.get(day)
    if first is None:
      first = entries[day] = now
      _save_locked(path, entries)
      log_print(
        f"append late_hold begin day={day} pending_bytes={pending_bytes} "
        f"sealed_bytes={sealed}",
        flush=True,
      )
    max_hold_s = LATE_HOLD_MAX_FACTOR * cfg.get_sync_seal_quiet_hours() * 3600
    if pending_bytes >= LATE_HOLD_MAX_SEALED_FRACTION * sealed:
      reason = "fraction"
    elif now - first >= max_hold_s:
      reason = "max_hold"
    else:
      return True
    if day not in _STATE["released"]:
      _STATE["released"].add(day)
      log_print(
        f"append late_hold release day={day} reason={reason} "
        f"held_s={int(now - first)} pending_bytes={pending_bytes}",
        flush=True,
      )
  return False


def clear_late_hold(day: str) -> None:
  """
  Forget ``day``'s hold once its tar exists again (restored for any reason).

  Args:
    day (str): Calendar day ``YYYY-MM-DD``.

  Returns:
    None

  Examples:
    >>> clear_late_hold("2026-01-02")  # doctest: +SKIP
  """
  with _LOCK:
    path, entries = _entries_locked()
    _STATE["released"].discard(day)
    if entries.pop(day, None) is not None:
      _save_locked(path, entries)

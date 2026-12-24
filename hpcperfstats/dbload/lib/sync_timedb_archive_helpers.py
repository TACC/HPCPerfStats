"""
Pure helpers for sync_timedb archiving, tar utilities, and file discovery (no
Django). Used by sync_timedb and by unit tests.

Attributes:
  ARCHIVE_SKIP_ACTIVE_SEGMENT: Attribute.
  ARCHIVE_SKIP_DAY_INGEST_SKIP_PREFIX: Attribute.
  ARCHIVE_SKIP_MEMBER_EXISTS: Attribute.
  ARCHIVE_SKIP_MISSING_PATH: Attribute.
  ARCHIVE_SKIP_UNRESOLVED_DAY: Attribute.
  INGEST_PARSE_FAILED_QUARANTINE_REASON: Attribute.
  DEAD_LETTER_EXHAUSTED_QUARANTINE_REASON: Quarantine ``reason`` of a dead
    letter that exhausted its cooldown cycles.
  SEAL_NEEDS_MERGE: ``atomic_seal_tar_to_zst`` result when the tar lacks a
    member key of the existing zst, or holds it smaller: the seal never
    overwrites, and day_close routes the day to the reconcile union merge.
  SEAL_SPACE_DENIED: ``atomic_seal_tar_to_zst`` result when
    ``archive_space_admit`` refused the seal (``env:ENOSPC``): nothing was
    written, and day_close yields the day instead of verifying a seal.
  _SMALLER_COPY_LOG_STATE: Rate-limit state of the smaller-copy append line.
  SEAL_TAR_MISSING: ``atomic_seal_tar_to_zst`` result without a tar.
  SEAL_TAR_UNREADABLE: The tar failed its readability check; day_close repairs
    it.
  SEAL_TRANSIENT_ZST: The existing zst could not be judged, or changed during
    the seal; the next claim tries again.
  SEAL_ZST_EXCEEDS_TAR: The existing zst's member bytes are above the tar's
    although every key is covered; never overwritten.
  GZ_PROOF_MULTISET: Gz unlink gate proof for a convert: the placed zst is
    byte-identical to the gz (ordered listing, duplicates included).
  GZ_PROOF_CHOSEN: Gz unlink gate proof for a drop or merge: the placed zst
    holds the chosen copy of every expected member key.
  _GZ_STREAM_CHUNK: Read size of the gate's archive hashing streams.
  _ZSTD_MAGIC: First four bytes of a zstd frame.
  _GZIP_MAGIC: First two bytes of a gzip stream.
  _GZ_GATE_LOG_INTERVAL_S: Minimum seconds between two ``legacy gz kept``
    ERROR lines for one gz identity.
  _GZ_GATE_LOG_STATE: Rate-limit state of those ERROR lines.
  _PRESERVED_SKIP_LOG_STATE: Rate-limit state of the sealed-archive ingest
    ``skipped preserved copies`` line, keyed by day.
  _PRESERVED_SKIP_LOG_INTERVAL_S: Seconds between two such lines for a day.
  _GZ_GATE_LOG_STATE_MAX: Bound on ``_GZ_GATE_LOG_STATE`` keys.
  SKIP_KIND_OPEN_TAR_GNU_TVF_FAILED: Sticky skip kind when open daily tar GNU tvf fails.
  SKIP_KIND_READ_ERROR: Attribute.
  SKIP_KIND_TAR_TRUNCATED: Attribute.
  SKIP_KIND_ZST_FRAME_INVALID: Attribute.
  QUARANTINE_CODE_FAULT_REASONS: Dead-letter reasons (exception names) that
    are our own code faults; their terminal quarantine stays restorable.
  QUARANTINE_EMPTY_MARKERS: ``error_detail`` text of an empty-payload file.
  QUARANTINE_PARSE_MARKERS: ``error_detail`` text of explicit parse failures.
  QUARANTINE_TERMINAL_CLASSES: Quarantine classes never auto-restored.
  SEAL_OUTPUT_FRACTION: First-seal admission cap, zst bytes = tar / N
    (never below the measured ratio; the estimate when the site has no
    measured zst/tar ratio).
  SEAL_RATIO_MARGIN: Safety factor on the site's measured zst/tar ratio for
    a first-seal admission.
  ZST_RESTORE_EXPANSION_FACTOR: Restore admission estimate, tar = zst * N.
  _SPACE_RESERVATION_IDS: Unique suffixes for ``archive_space_reserved``
    reservation keys.
  SALVAGE_DIRNAME: Directory (beside the daily tars) for salvage backups.
  _TVR_LINE_RE: Parser for GNU ``tar -tvR`` block-prefixed lines.
  PRE_RESTORE_INFIX: Basename infix of the renamed copy a corrupt-tar
    restore keeps until post-seal parity passes (DL-1).
  STREAM_ARCHIVE_TASK: Attribute.
  SYNC_TIMEDB_UNPARSABLE_RAW_DIRNAME: Attribute.
  SYNC_TIMEDB_UNPARSABLE_RAW_MANIFEST_BASENAME: Attribute.
  _UNPARSABLE_RAW_MANIFEST_LOCK: Held by every quarantine move (file move
    to manifest save) and by ``restore_restorable_quarantines``.
  _RESTORABLE_QUARANTINE_BY_DAY: Per quarantine manifest path, its file
    identity and the restorable entries by file-name day
    (``restorable_quarantine_paths_for_day``).
  _RESTORABLE_QUARANTINE_BY_DAY_LOCK: Guards
    ``_RESTORABLE_QUARANTINE_BY_DAY``.
  _DAILY_ARCHIVE_MEMBERS_CACHE: Attribute.
  _DAILY_ARCHIVE_MEMBERS_CACHE_LOCK: FT-safe RLock for L1 members cache.
  _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE: Attribute.
  _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK: FT-safe RLock for mutable-tar cache.
  _DAILY_GZ_BASENAME_RE: Attribute.
  _DAILY_ISO_DATE_RE: Attribute.
  _DAILY_TAR_BASENAME_RE: Attribute.
  _DAILY_ZST_BASENAME_RE: Attribute.
  _DAY_SCOPED_CLOSED_RAW_WALK: Shared batched raw-tree walk for
    ``build_day_scoped_closed_raw_by_gz`` (``_BatchedClosedRawWalk``).
  _MEMBER_KEY_COLLISION_WARNED: Archives whose listing already logged a
    member key collision (one WARN per archive per process).
  _TAR_EXTRACT_BENIGN_STDERR_RE: GNU tar stderr lines that do not fail a
    name-list extract (a listed key not in the archive, and the closing
    status line it causes).
  _SEALING_TARS: Normalized daily ``.tar`` paths whose seal holds the write
    lock right now (in-process; see ``tar_sealing``).
  _SEALING_TARS_LOCK: Guards ``_SEALING_TARS``.
  _SEAL_SLOTS_HELD: Normalized daily ``.tar`` paths holding one of the
    ``seal_slot_cap`` process-wide seal slots.
  _SEAL_SLOTS_STALLED: Held slots whose stage stalled (not counted to the cap).
  _SEAL_SLOT_WAITERS: Seal slot keys refused while every slot was held, by
    key: ``day``, ``order`` (sort key), ``refused_at`` (monotonic time of the
    last refusal) and ``logged_for`` (reserved day already logged for this key).
  _SEAL_SLOT_KEY_DAY_RE: Leading ``YYYY-MM-DD`` of a seal slot key basename.
  _FNCTL_POPULATE_RETRY_DELAYS_S: Attribute.
  _INGEST_SKIPPED_CALENDAR_DAYS: Attribute.
  _INGEST_SKIPPED_CALENDAR_DAYS_MAX: Attribute.
  _LOGGED_ARCHIVE_DAY_INGEST_SKIP: Attribute.
  _LOGGED_ARCHIVE_DAY_INGEST_SKIP_MAX: Attribute.
  RECONCILE_STALL_WARN_S: Attribute.
  RECONCILE_STALL_YIELD_S: Attribute.
  _TAR_NUMBERED_BACKUP_RE: Suffix GNU ``tar --backup=numbered`` gives an
    earlier copy of a repeated member name.
  UNION_APPEND_BATCH_MEMBERS: Members the union merge appends per hold of
    the daily tar's write lock.
  RECONCILE_STAGE_PROGRESS_LOG_INTERVAL_S: Attribute.
  _reconcile_stage_progress_log_state: Attribute.
  EMPTY_TAR_MAX_BYTES: Largest daily tar that can hold no member (only
    end-of-archive NUL padding); a bigger tar whose member read returned
    nothing is a failed scan, not an empty tar.
  LIVE_SEGMENT_IDLE_FLOOR_S: Floor of ``live_segment_idle_s``, so a
    ``sync_seal_quiet_hours`` of 0 never makes every ``current`` look closed.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import itertools
import math
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, NamedTuple

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.dbload.lib import archive_space_budget as asb
from hpcperfstats.dbload.lib.archive_compress import (
  DAILY_ARCHIVE_ZST_SUFFIX,
  archive_member_maps_equivalent,
  classify_daily_tar_zst_reconcile,
  compressed_sibling_paths,
  daily_compressed_path_for_date,
  daily_tar_path_from_compressed,
  detect_compressed_format,
  normalize_daily_compressed_path,
  sum_member_bytes,
)
from hpcperfstats.dbload.lib.file_locking import (
  _maybe_reset_stale_lock_file,
  file_read_lock_wait,
  file_write_lock,
)
from hpcperfstats.dbload.lib.print_utils import janitorial_logging, log_print
from hpcperfstats.dbload.lib.sync_timedb_job_store import (
  JOB_KIND_APPEND,
  JOB_KIND_INGEST,
  remove_queue_dead_letter,
)
from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
  CORRUPT,
  MISSING,
  READABLE,
  TRANSIENT,
  action_required_tag,
  is_environment_error,
  is_space_error,
  stderr_reports_environment_error,
)
from hpcperfstats.dbload.lib.sync_timedb_parsing import (
  parse_first_timestamp_line,
)
from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
  archive_identity,
  members_by_key,
  sealed_member_map_source,
  sealed_members_lookup,
  site_zst_tar_ratio,
  write_sealed_member_map,
)
from hpcperfstats.dbload.lib.sync_timedb_session_executor import (
  iter_bounded_thread_pool,
)
from hpcperfstats.dbload.lib.sync_timedb_tar_clone_append import (
  _fsync_dir,
  journal_path,
  recover_interrupted_append,
)
from hpcperfstats.dbload.lib.zstd_cli import (
  _gnu_tvf_pipeline_rc,
  _tar_dest_is_nonempty,
  _thread_args,
  decompress_compressed_to_tar,
  drop_page_cache_for_paths,
  zstd_compress_tar_to_file,
  zstd_compressed_archive_pipe_rc,
  zstd_executable,
  zstd_gzip_supported,
  zstd_test,
)

_SEALING_TARS: set[str] = set()
_MEMBER_KEY_COLLISION_WARNED: set[str] = set()
_SEALING_TARS_LOCK = threading.Lock()
_SEAL_SLOTS_HELD: set[str] = set()
_SEAL_SLOTS_STALLED: set[str] = set()
_SEAL_SLOT_WAITERS: dict[str, dict[str, Any]] = {}
_SEAL_SLOT_KEY_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


@contextlib.contextmanager
def tar_sealing(tar_path: str) -> Iterator[None]:
  """
  Mark ``tar_path`` as being sealed for the duration of the ``with`` block.

  The seal holds the tar's write lock for the whole zstd compress (hours on
  a multi-TB tar), and day-close dedupe holds it for its whole rewrite.
  Readers that would otherwise wait on that lock (discover's open-tar member
  read, append dispatch) ask ``tar_seal_in_progress`` and skip the day
  instead. The mark clears on exit, success or failure.

  Args:
    tar_path (str): Daily ``.tar`` path being sealed.

  Yields:
    None: Control while the mark is set.

  Examples:
    >>> with tar_sealing("/d/2026-07-31.tar"):
    ...   tar_seal_in_progress("/d/2026-07-31.tar")
    True
    >>> tar_seal_in_progress("/d/2026-07-31.tar")
    False
  """
  key = os.path.normpath(str(tar_path or ""))
  with _SEALING_TARS_LOCK:
    _SEALING_TARS.add(key)
  try:
    yield
  finally:
    with _SEALING_TARS_LOCK:
      _SEALING_TARS.discard(key)


def seal_slot_cap() -> int:
  """
  Return how many seals may run at once in the process.

  ``archive_seal_parallel_workers``; under space pressure, when only a
  finished seal gives space back, a quarter of the usable CPUs up to
  ``asb.SEAL_SLOTS_PRESSURE_MAX`` when that is more. Usable CPUs are the
  configured cores within the process affinity (the container's cpuset).

  Returns:
    int: At least 1.

  Examples:
    >>> seal_slot_cap() >= 1
    True
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp

  configured = max(1, int(cfg.get_archive_seal_parallel_workers()))
  if not sp.under_pressure():
    return configured
  cores = min(int(cfg.get_effective_cores()), os.process_cpu_count() or 1)
  return max(configured, min(cores // 4, asb.SEAL_SLOTS_PRESSURE_MAX))


def day_reclaim_order(tar_path: str, *, pressure: bool) -> tuple[bool, bool]:
  """
  Return how soon closing a day gives space back, soonest sorting first.

  One key for the day_close LIST and the seal slots, so a day claimed first
  is not refused for a day behind it. A restored tar holds unshared bytes and
  counts against ``RESTORED_TAR_CAP``. Under space pressure a day already
  sealed (its ``.tar.zst`` is newer than its tar) needs only a check before
  its tar drops, while an unsealed one compresses first.

  Args:
    tar_path (str): Daily ``.tar`` path, or a DL-3 prefix slot key.
    pressure (bool): Whether space pressure holds.

  Returns:
    tuple[bool, bool]: ``(not restored, seal still to run)``; the second is
    False without pressure.

  Examples:
    >>> day_reclaim_order("/nonexistent/2026-07-30.tar", pressure=False)
    (True, False)
    >>> day_reclaim_order("/nonexistent/2026-07-30.tar", pressure=True)
    (True, True)
  """
  unsealed = False
  if pressure:
    try:
      zst_mtime = os.stat(f"{tar_path}.zst").st_mtime
      unsealed = zst_mtime < os.stat(tar_path).st_mtime
    except OSError:
      unsealed = True
  return not asb.tar_is_restored(tar_path), unsealed


def _oldest_seal_slot_waiter_locked() -> str | None:
  """
  Return the key of the first waiter whose archive is still on disk.

  Caller holds ``_SEALING_TARS_LOCK``. A waiter whose files are all gone
  (no ``.tar``, ``.tar.gz`` or ``.tar.zst``; the part of a DL-3 prefix key
  before ``#``) is dropped here, so a day that will never seal cannot keep
  a slot reserved. The order is the one recorded at its last refusal:
  ``day_reclaim_order``, then day, then key.

  Returns:
    str | None: First live waiter key, or None when there is none.

  Examples:
    >>> _oldest_seal_slot_waiter_locked() is None
    True
  """
  for key in sorted(
    _SEAL_SLOT_WAITERS, key=lambda k: _SEAL_SLOT_WAITERS[k]["order"]
  ):
    if _seal_slot_waiter_on_disk(key):
      return key
    del _SEAL_SLOT_WAITERS[key]
  return None


def _seal_slot_waiter_on_disk(key: str) -> bool:
  """
  Return True while a seal slot waiter's archive still has a file on disk.

  Checks the ``.tar``, ``.tar.gz`` and ``.tar.zst`` of the key's archive
  path (the part of a DL-3 prefix key before ``#``).

  Args:
    key (str): Waiter key in ``_SEAL_SLOT_WAITERS``.

  Returns:
    bool: False when every file of the archive is gone.

  Examples:
    >>> _seal_slot_waiter_on_disk("/nonexistent/2026-07-30.tar")
    False
  """
  path = key.split("#", 1)[0]
  return any(os.path.exists(p) for p in (path, path + ".gz", path + ".zst"))


def live_seal_slot_waiter_count() -> int:
  """
  Return how many seal slot waiters still have their archive on disk.

  Drops every waiter whose files are all gone first (the same pruning as
  the oldest-waiter pick), so a day that will never seal is not counted.
  Append dispatch holds sealed-day restores while this is above 0.

  Returns:
    int: Live waiters.

  Examples:
    >>> live_seal_slot_waiter_count() >= 0
    True
  """
  with _SEALING_TARS_LOCK:
    gone = [k for k in _SEAL_SLOT_WAITERS if not _seal_slot_waiter_on_disk(k)]
    for key in gone:
      del _SEAL_SLOT_WAITERS[key]
    return len(_SEAL_SLOT_WAITERS)


def try_claim_seal_slot(tar_path: str) -> bool:
  """
  Take one of the ``seal_slot_cap`` process-wide seal slots.

  Seals are disk-bound: on a saturated shared volume four multi-TB seals at
  ~50 MB/s each freed nothing for 6+ hours (hpcperfstats01 2026-11-02),
  while the same seals one or two at a time free each tar's space sooner for
  the same total time. Non-blocking, so a day close that cannot seal now
  yields its slot instead of waiting. A tar already holding a slot gets it
  again (no second slot).

  A refused claim records the key as a waiter (day from the basename), and
  a free slot goes only to the first live waiter (``day_reclaim_order``,
  then the oldest day), or to a claimant ordered before every waiter, so a
  yielded day in its backoff cannot lose every release to newer days
  (hpcperfstats02 2026-10-19, refused 46 times). A claim refused for a
  waiter ahead of it logs one line per reserved day. Waiters leave on a
  claim, on ``drop_seal_slot_waiter`` or when their files are gone; never
  on age.

  Args:
    tar_path (str): Daily ``.tar`` path about to be sealed, or another slot
      key that starts with the archive path (``<zst>#dl3_prefix``).

  Returns:
    bool: True when the tar holds a slot; release with ``release_seal_slot``.

  Examples:
    >>> try_claim_seal_slot("/d/2026-07-30.tar")  # doctest: +SKIP
    True
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp
  from hpcperfstats.dbload.lib.sync_timedb_liveness import stage_heartbeat

  key = os.path.normpath(str(tar_path or ""))
  match = _SEAL_SLOT_KEY_DAY_RE.match(os.path.basename(key))
  day = match.group(0) if match else "9999-12-31"
  cap = seal_slot_cap()
  order = (*day_reclaim_order(key, pressure=sp.under_pressure()), day, key)
  # The checks before a claim can be slow and silent; the claim is progress.
  stage_heartbeat()
  with _SEALING_TARS_LOCK:
    if key in _SEAL_SLOTS_HELD:
      return True
    free = len(_SEAL_SLOTS_HELD - _SEAL_SLOTS_STALLED) < cap
    oldest = _oldest_seal_slot_waiter_locked() if free else None
    reserved = None if oldest is None else _SEAL_SLOT_WAITERS[oldest]["day"]
    if free and (
      oldest in (None, key) or order < _SEAL_SLOT_WAITERS[oldest]["order"]
    ):
      _SEAL_SLOTS_HELD.add(key)
      _SEAL_SLOT_WAITERS.pop(key, None)
      return True
    waiter = _SEAL_SLOT_WAITERS.setdefault(key, {"day": day, "logged_for": ""})
    waiter["order"] = order
    waiter["refused_at"] = time.monotonic()
    log_reserved = free and waiter["logged_for"] != reserved
    if log_reserved:
      waiter["logged_for"] = reserved
    waiters = len(_SEAL_SLOT_WAITERS)
  if log_reserved:
    log_print(
      f"INFO: seal_slot reserved_for={reserved} refused={key} "
      f"waiters={waiters}",
      flush=True,
    )
  return False


def release_seal_slot(tar_path: str) -> None:
  """
  Give back the seal slot ``try_claim_seal_slot`` took (no-op when none).

  Args:
    tar_path (str): Daily ``.tar`` path.

  Returns:
    None

  Examples:
    >>> release_seal_slot("/d/2026-07-30.tar")
  """
  with _SEALING_TARS_LOCK:
    key = os.path.normpath(str(tar_path or ""))
    _SEAL_SLOTS_HELD.discard(key)
    _SEAL_SLOTS_STALLED.discard(key)


def set_stalled_seal_slots(tar_paths: Iterable[str]) -> None:
  """
  Set which held seal slots do not count towards the cap.

  A stalled seal keeps its slot, so the next day can seal beside it; when it
  advances again the next call counts it and new claims wait for the cap.

  Args:
    tar_paths (Iterable[str]): Daily ``.tar`` paths whose stage is stalled.

  Returns:
    None

  Examples:
    >>> set_stalled_seal_slots([])
  """
  keys = {os.path.normpath(p) for p in tar_paths}
  with _SEALING_TARS_LOCK:
    _SEAL_SLOTS_STALLED.clear()
    _SEAL_SLOTS_STALLED.update(keys & _SEAL_SLOTS_HELD)


def drop_seal_slot_waiter(
  tar_path: str, *, refused_before: float | None = None
) -> None:
  """
  Remove a seal slot waiter whose day_close claim ended without a refusal.

  The day_close drain calls this for every finished claim with the claim's
  monotonic start time: a waiter refused during that claim keeps its place
  (it yielded ``seal_slot_busy``), any other end (complete, error, dead
  letter, a yield at another stage) removes it, so a day that is not
  waiting for a slot never reserves one.

  Args:
    tar_path (str): Daily ``.tar`` path (day_close identity).
    refused_before (float | None): Claim start (``time.monotonic``); None
      removes the waiter unconditionally.

  Returns:
    None

  Examples:
    >>> drop_seal_slot_waiter("/d/2026-07-30.tar")
  """
  key = os.path.normpath(str(tar_path or ""))
  with _SEALING_TARS_LOCK:
    waiter = _SEAL_SLOT_WAITERS.get(key)
    if waiter and (
      refused_before is None or waiter["refused_at"] < refused_before
    ):
      del _SEAL_SLOT_WAITERS[key]


def seal_slot_reserved_for(tar_path: str) -> bool:
  """
  Return True when a slot is free and ``tar_path`` is the oldest waiter.

  The day_close fill claims such a day through its yield backoff, so a
  reserved slot does not stay idle for the length of the yield backoff.

  Args:
    tar_path (str): Daily ``.tar`` path (day_close identity).

  Returns:
    bool: Whether the next free seal slot is held for this day.

  Examples:
    >>> seal_slot_reserved_for("/d/2026-07-30.tar")
    False
  """
  key = os.path.normpath(str(tar_path or ""))
  cap = seal_slot_cap()
  with _SEALING_TARS_LOCK:
    if (
      key not in _SEAL_SLOT_WAITERS
      or len(_SEAL_SLOTS_HELD - _SEAL_SLOTS_STALLED) >= cap
    ):
      return False
    return _oldest_seal_slot_waiter_locked() == key


def seal_slot_census_token() -> str:
  """
  Return the census tokens for days waiting on a seal slot.

  Returns:
    str: ``seal_slot_waiters=<N> seal_slot_oldest_waiter=<DAY|->``.

  Examples:
    >>> seal_slot_census_token().split()[0].split("=")[0]
    'seal_slot_waiters'
  """
  with _SEALING_TARS_LOCK:
    days = [w["day"] for w in _SEAL_SLOT_WAITERS.values()]
  return (
    f"seal_slot_waiters={len(days)} "
    f"seal_slot_oldest_waiter={min(days, default='-')}"
  )


def tar_seal_in_progress(tar_path: str) -> bool:
  """
  Return True while this process is sealing ``tar_path`` (see ``tar_sealing``).

  Args:
    tar_path (str): Daily ``.tar`` path.

  Returns:
    bool: True when a seal holds the tar's write lock in this process.

  Examples:
    >>> tar_seal_in_progress("/d/2026-08-01.tar")
    False
  """
  with _SEALING_TARS_LOCK:
    return os.path.normpath(str(tar_path or "")) in _SEALING_TARS


def get_archive_zstd_thread_count() -> Any:
  """
  Current archive zstd ``-T`` setting (0 → ``-T0``). Read at call time for ini.

    freshness.

  Returns:
    Any: Open return polymorphism from ``get_archive_zstd_thread_count``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Examples:
    >>> get_archive_zstd_thread_count()  # doctest: +SKIP
  """
  return cfg.get_archive_zstd_threads()


def get_ingest_zstd_thread_count() -> Any:
  """
  Current ingest/populate zstd ``-T`` setting (default 4 → ``-T4``).

  Returns:
    Any: Open return polymorphism from ``get_ingest_zstd_thread_count``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Examples:
    >>> get_ingest_zstd_thread_count()  # doctest: +SKIP
  """
  return cfg.get_ingest_zstd_threads()


def zstd_thread_count_for(archive_threads: bool) -> int:
  """
  Pick the zstd ``-T`` count for an archive or an ingest decompress.

  Archive work (seal, restore, census scans) uses ``archive_zstd_threads``
  (default 0, all cores); ingest/populate sealed streams use
  ``ingest_zstd_threads`` (default 4) so many workers cannot each take every
  core.

  Args:
    archive_threads (bool): True for archive work, False for ingest/populate.

  Returns:
    int: Thread count for ``zstd -T``.

  Examples:
    >>> zstd_thread_count_for(False)  # doctest: +SKIP
  """
  if archive_threads:
    return get_archive_zstd_thread_count()
  return get_ingest_zstd_thread_count()


def _normalize_daily_tar_path_set(paths: Any) -> Any:
  """
  Return a frozenset of normalized daily ``.tar`` paths (empty for None).

  Args:
    paths (Any): Iterable of filesystem paths as strings.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _normalize_daily_tar_path_set(None)  # doctest: +SKIP
  """
  if not paths:
    return frozenset()
  return frozenset(os.path.normpath(p) for p in paths)


def daily_tar_path_in_maintenance_scope(
  tar_path: str,
  *,
  skip_daily_tar_paths: Any | None = None,
  only_daily_tar_paths: Any | None = None,
) -> Any:
  """
  True when ``tar_path`` should be included in a scoped maintenance pass.

  Args:
    tar_path (str): String for tar path.
    skip_daily_tar_paths (Any | None): One of ``Any``, ``None``.
    only_daily_tar_paths (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> daily_tar_path_in_maintenance_scope("x", None, None)  # doctest: +SKIP
  """
  normalized = os.path.normpath(tar_path)
  only_set = _normalize_daily_tar_path_set(only_daily_tar_paths)
  if only_set and normalized not in only_set:
    return False
  skip_set = _normalize_daily_tar_path_set(skip_daily_tar_paths)
  return not (skip_set and normalized in skip_set)


def _derive_stats_path_date(
  stats_path: str,
  first_ts: Any | None = None,
) -> Any:
  """
  Best-effort calendar date for a raw stats file.

  Prefers the parsed first timestamp (same value archival buckets by), then the
  numeric filename epoch, then file mtime. Returns ``None`` if none resolve.

  Args:
    stats_path (str): String for stats path.
    first_ts (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _derive_stats_path_date("x", None)  # doctest: +SKIP
  """
  if first_ts is not None:
    try:
      return datetime.fromtimestamp(float(first_ts)).date()
    except TypeError, ValueError, OSError, OverflowError:
      pass
  try:
    return datetime.fromtimestamp(int(os.path.basename(stats_path))).date()
  except TypeError, ValueError, OSError, OverflowError:
    pass
  try:
    return datetime.fromtimestamp(int(os.path.getmtime(stats_path))).date()
  except OSError, OverflowError, ValueError:
    return None


def _daily_tar_path_for_date(tgz_archive_dir: str, file_date: Any) -> Any:
  """
  Normalized ``YYYY-MM-DD.tar`` path for ``file_date`` under.

    ``tgz_archive_dir``.

  Args:
    tgz_archive_dir (str): String for tgz archive dir.
    file_date (Any): File date passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _daily_tar_path_for_date("x", None)  # doctest: +SKIP
  """
  return os.path.normpath(
    daily_tar_path_from_compressed(
      daily_compressed_path_for_date(tgz_archive_dir, file_date),
    )
  )


def calendar_date_from_daily_tar_path(tar_path: str) -> Any:
  """
  Return ``date`` parsed from ``YYYY-MM-DD.tar`` basename, or ``None``.

  Args:
    tar_path (str): String for tar path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> calendar_date_from_daily_tar_path("x")  # doctest: +SKIP
  """
  base = os.path.basename(str(tar_path or ""))
  if not base.endswith(".tar"):
    return None
  try:
    return datetime.strptime(base[:-4], "%Y-%m-%d").date()
  except ValueError:
    return None


def free_bytes_for_path(path: str) -> Any:
  """
  Free bytes on the filesystem containing ``path`` (0 on error).

  Args:
    path (str): String for path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> free_bytes_for_path("x")  # doctest: +SKIP
  """
  try:
    target = os.path.dirname(os.path.abspath(path)) or os.sep
    return int(shutil.disk_usage(target).free)
  except OSError, ValueError, TypeError:
    return 0


ZST_RESTORE_EXPANSION_FACTOR = 12
SEAL_OUTPUT_FRACTION = 3
SEAL_RATIO_MARGIN = 2
_SPACE_RESERVATION_IDS = itertools.count()


def archive_space_admit(
  path: str,
  bytes_needed: int,
  *,
  op: str,
  log_fn: Any = log_print,
) -> bool:
  """
  Admit a space-consuming archive operation only above the free reserve (A16).

  Reseal, restore, rebuild, repair, pax convert and salvage write a new copy
  before the old one can go; a short write at ``ENOSPC`` mid-append is the
  leading cause of 01's truncated tars. An operation is admitted only when the
  archive filesystem keeps ``sync_archive_min_free_bytes`` free *after*
  ``bytes_needed`` and the bytes other admitted work still holds
  (``sync_timedb_space_pressure.reserved_bytes``, the ledger
  ``fits_hard_reserve`` reads). A seal also counts what the broker may still
  buffer on this filesystem as used (``broker_growth_bytes``). Callers go
  through ``archive_space_reserved``, which reserves the admitted bytes until
  the operation ends. Under space pressure every op but ``seal`` is refused
  outright: the seal is what gives space back. A denial is an environment
  condition (``env:ENOSPC``): the caller defers, never fails, repairs, or sets
  ``day_skip``. Space-releasing steps (raw delete against the sealed copy, tar
  drop) never call this.

  Args:
    path (str): Path on the archive filesystem (the file being rewritten).
    bytes_needed (int): Estimated new bytes the operation writes.
    op (str): Operation label for the log line.
    log_fn (Any): Logger callable.

  Returns:
    bool: True when admitted.

  Examples:
    >>> archive_space_admit("/", 0, op="probe", log_fn=None) in (True, False)
    True
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp

  # Under space pressure only the seal may write (it is what frees space);
  # rebuilds, repairs, dedupe copies and restores wait for 2X free.
  if op != "seal" and int(bytes_needed) > 0 and sp.under_pressure(path):
    sp.log_deny(op, path, int(bytes_needed), reason="space_pressure")
    return False
  free = free_bytes_for_path(path)
  reserve = int(cfg.get_sync_archive_min_free_bytes())
  held = sp.reserved_bytes()
  broker = asb.broker_growth_bytes(path, free - held) if op == "seal" else 0
  if free - held - broker - max(0, int(bytes_needed)) >= reserve:
    return True
  if log_fn:
    log_fn(
      f"WARNING: archive_space_admit deny op={op} path={path} "
      f"need={int(bytes_needed)} free={free} reserved={held} "
      f"broker_growth={broker} reserve={reserve} reason=env:ENOSPC",
      flush=True,
    )
  return False


@contextlib.contextmanager
def archive_space_reserved(
  path: str,
  bytes_needed: int,
  *,
  op: str,
  log_fn: Any = log_print,
  grow_path: str = "",
) -> Iterator[bool]:
  """
  Admit an archive operation and hold its bytes until the block exits.

  The ``archive_space_admit`` check and the reservation run under
  ``ADMIT_LOCK``, so two concurrent operations (two seals) never both pass
  on the same free bytes; the reservation is released in ``finally``
  (success, failure, yield or exception), so it never leaks.

  Args:
    path (str): Path on the archive filesystem (the file being rewritten).
    bytes_needed (int): Estimated new bytes the operation writes.
    op (str): Operation label for logs.
    log_fn (Any): Logger callable.
    grow_path (str): File the operation writes (its growth is already in
      ``free``, so the reservation shrinks as it grows); ``""`` holds the
      full reservation until release.

  Yields:
    bool: True when admitted (bytes reserved), False when refused.

  Examples:
    >>> with archive_space_reserved("/", 0, op="probe", log_fn=None) as ok:
    ...   ok in (True, False)
    True
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp

  need = max(0, int(bytes_needed))
  key = f"{op}:{path}:{next(_SPACE_RESERVATION_IDS)}"
  with sp.ADMIT_LOCK:
    admitted = archive_space_admit(path, need, op=op, log_fn=log_fn)
    if admitted:
      sp.reserve(key, need, tar_path=grow_path)
  try:
    yield admitted
  finally:
    sp.release(key)


def stats_path_aligned_to_daily_tar(
  stats_path: str,
  tar_norm: Any,
  *,
  tgz_archive_dir: str,
) -> Any:
  """
  True when filename/mtime calendar day for ``stats_path`` maps to ``tar_norm``.

  Intentionally omits first-timestamp overrides so first_ts misbuckets cannot
  pin the wrong calendar day (same law as checkpoint unprocessed alignment).

  Args:
    stats_path (str): String for stats path.
    tar_norm (Any): Tar norm passed to this helper.
    tgz_archive_dir (str): String for tgz archive dir.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> stats_path_aligned_to_daily_tar("x", None, "x")  # doctest: +SKIP
  """
  tar_key = os.path.normpath(str(tar_norm or ""))
  if not tar_key or not tgz_archive_dir or not stats_path:
    return False
  return tar_key in daily_tar_paths_for_stats_paths(
    [stats_path],
    tgz_archive_dir,
  )


def filter_remaining_raw_aligned_to_tar(
  remaining_by_gz: Any,
  tar_norm: Any,
  *,
  tgz_archive_dir: str,
) -> Any:
  """
  Keep only remaining-raw paths whose filename/mtime day maps to ``tar_norm``.

  Census maps may key paths under a tar via first_ts while the filename epoch
  belongs to another calendar day. Those cross-day misbuckets must not block
  FS-complete / needs_work / tar-drop for the wrong day.

  Args:
    remaining_by_gz (Any): Remaining by gz passed to this helper.
    tar_norm (Any): Tar norm passed to this helper.
    tgz_archive_dir (str): String for tgz archive dir.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> filter_remaining_raw_aligned_to_tar(None, None, "x")  # doctest: +SKIP
  """
  tar_key = os.path.normpath(str(tar_norm or ""))
  if not remaining_by_gz or not tar_key or not tgz_archive_dir:
    return {}
  filtered = {}
  for gz_key, raw_list in remaining_by_gz.items():
    blockers = [
      path
      for path in (raw_list or ())
      if path
      and stats_path_aligned_to_daily_tar(
        path,
        tar_key,
        tgz_archive_dir=tgz_archive_dir,
      )
    ]
    if blockers:
      filtered[gz_key] = blockers
  return filtered


def daily_tar_path_for_stats_path(
  stats_path: str,
  tgz_archive_dir: str,
  first_ts: Any | None = None,
) -> Any:
  """
  Normalized daily ``.tar`` path for a raw stats file.

  Args:
    stats_path (str): String for stats path.
    tgz_archive_dir (str): String for tgz archive dir.
    first_ts (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> daily_tar_path_for_stats_path("x", "x", None)  # doctest: +SKIP
  """
  file_date = _derive_stats_path_date(stats_path, first_ts)
  if file_date is None or not tgz_archive_dir:
    return None
  return _daily_tar_path_for_date(tgz_archive_dir, file_date)


ARCHIVE_SKIP_MEMBER_EXISTS = "member_exists"
ARCHIVE_SKIP_MISSING_PATH = "missing_path"
ARCHIVE_SKIP_ACTIVE_SEGMENT = "active_segment"
ARCHIVE_SKIP_UNRESOLVED_DAY = "unresolved_day"
ARCHIVE_SKIP_DAY_INGEST_SKIP_PREFIX = "day_ingest_skip:"


def _day_ingest_skip_archive_token(kind: Any) -> Any:
  """
  Internal helper to handle day ingest skip archive token.

  Args:
    kind (Any): Mode or kind token selecting a code path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _day_ingest_skip_archive_token(None)  # doctest: +SKIP
  """
  return f"{ARCHIVE_SKIP_DAY_INGEST_SKIP_PREFIX}{kind}"


def raw_stats_path_tar_append_decision(
  stats_path: str,
  tgz_archive_dir: str,
) -> Any:
  """
  Return ``(needs_append, skip_reason)`` for closed raw tar-append lookup.

  ``skip_reason`` is empty when ``needs_append`` is True. When append is not
  needed, ``skip_reason`` is a stable token for per-file ingest logs. The
  member is looked up in the archive of the file-name day, the day append
  routing (``daily_tar_path_for_stats_path``), raw removal and the day close
  raw gate use; a first sample on another day never picks the archive.

  Args:
    stats_path (str): String for stats path.
    tgz_archive_dir (str): String for tgz archive dir.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Raised when ``raw_stats_path_tar_append_decision`` hits a
    ``Exception`` failure path.

  Examples:
    >>> raw_stats_path_tar_append_decision("/nonexistent/1", "/d")
    (False, 'missing_path')
  """
  if not stats_path or not os.path.isfile(stats_path):
    return False, ARCHIVE_SKIP_MISSING_PATH
  if stats_file_is_active_segment(stats_path):
    return False, ARCHIVE_SKIP_ACTIVE_SEGMENT
  file_date = _derive_stats_path_date(stats_path)
  if file_date is None:
    return False, ARCHIVE_SKIP_UNRESOLVED_DAY
  compressed_path = daily_compressed_path_for_date(tgz_archive_dir, file_date)
  member_name = get_tar_member_name(stats_path)
  try:
    expected_size = os.path.getsize(stats_path)
  except OSError:
    return True, ""
  try:
    if daily_archive_has_member_with_size(
      compressed_path,
      member_name,
      expected_size,
      raw_path=stats_path,
    ):
      return False, ARCHIVE_SKIP_MEMBER_EXISTS
  except Exception as exc:
    from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
      ArchiveDayIngestSkipError,
    )

    if isinstance(exc, ArchiveDayIngestSkipError):
      _log_archive_day_ingest_skip_once(exc)
      return False, _day_ingest_skip_archive_token(exc.kind)
    raise
  return True, ""


def raw_stats_path_needs_tar_append(
  stats_path: str,
  tgz_archive_dir: str,
) -> Any:
  """
  True when closed raw exists on disk but is not a matching tar member.

  Uses the same DL-3 coverage rule as ``filter_files_to_add_to_archive``
  (equal size, or a larger copy with a proven prefix). Returns ``False`` when the path is
  missing, active (same inode as ``current``), or its calendar day cannot be
  resolved.

  Args:
    stats_path (str): String for stats path.
    tgz_archive_dir (str): String for tgz archive dir.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> raw_stats_path_needs_tar_append("/nonexistent/1", "/d")
    False
  """
  needs_append, _skip_reason = raw_stats_path_tar_append_decision(
    stats_path,
    tgz_archive_dir,
  )
  return needs_append


def daily_tar_paths_for_stats_paths(
  paths: Any,
  tgz_archive_dir: str,
  first_timestamp_by_path: Any | None = None,
) -> Any:
  """
  Map raw stats paths to the daily ``.tar`` path each would archive into.

  Args:
    paths (Any): Iterable of filesystem paths as strings.
    tgz_archive_dir (str): String for tgz archive dir.
    first_timestamp_by_path (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> daily_tar_paths_for_stats_paths(None, "x", None)  # doctest: +SKIP
  """
  if not paths:
    return frozenset()
  fmap = first_timestamp_by_path or {}
  tar_paths = set()
  for path in paths:
    file_date = _derive_stats_path_date(path, fmap.get(path))
    if file_date is None:
      continue
    tar_paths.add(_daily_tar_path_for_date(tgz_archive_dir, file_date))
  return frozenset(tar_paths)


SYNC_TIMEDB_UNPARSABLE_RAW_DIRNAME = ".sync_timedb_unparsable_raw"
SYNC_TIMEDB_UNPARSABLE_RAW_MANIFEST_BASENAME = (
  ".sync_timedb_unparsable_raw.json"
)
INGEST_PARSE_FAILED_QUARANTINE_REASON = "ingest_parse_failed"
DEAD_LETTER_EXHAUSTED_QUARANTINE_REASON = "dead_letter_exhausted"


def quarantine_dir_for_archive(archive_data_dir: str) -> Any:
  """
  Root directory for quarantined unparsable closed raw stats.

  Args:
    archive_data_dir (str): String for archive data dir.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> quarantine_dir_for_archive("x")  # doctest: +SKIP
  """
  return os.path.join(
    os.path.normpath(archive_data_dir or ""),
    SYNC_TIMEDB_UNPARSABLE_RAW_DIRNAME,
  )


def manifest_path_for_archive(archive_data_dir: str) -> Any:
  """
  JSON manifest path for unparsable raw quarantine moves.

  Args:
    archive_data_dir (str): String for archive data dir.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> manifest_path_for_archive("x")  # doctest: +SKIP
  """
  return os.path.join(
    os.path.normpath(archive_data_dir or ""),
    SYNC_TIMEDB_UNPARSABLE_RAW_MANIFEST_BASENAME,
  )


def _load_unparsable_raw_manifest(path: str) -> Any:
  """
  Internal helper to load the unparsable raw manifest.

  Args:
    path (str): String for path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _load_unparsable_raw_manifest("x")  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_persistence import (
    load_persistence_document,
  )

  raw = load_persistence_document(path, "unparsable_raw", default=[])
  if not isinstance(raw, list):
    return []
  return [item for item in raw if isinstance(item, dict)]


def _save_unparsable_raw_manifest_atomic(path: str, entries: Any) -> None:
  """
  Internal helper to save the unparsable raw manifest atomic.

  Args:
    path (str): String for path.
    entries (Any): Entries passed to this helper.

  Returns:
    None

  Examples:
    >>> _save_unparsable_raw_manifest_atomic("x", None)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_persistence import (
    save_persistence_document,
  )

  save_persistence_document(path, "unparsable_raw", list(entries or []))


def _quarantined_original_paths_from_manifest(manifest_entries: Any) -> Any:
  """
  Internal helper to handle quarantined original paths from manifest.

  Args:
    manifest_entries (Any): Manifest entries passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _quarantined_original_paths_from_manifest(None)  # doctest: +SKIP
  """
  originals = set()
  for item in manifest_entries or []:
    original = str(item.get("original_path", "")).strip()
    if original:
      originals.add(os.path.normpath(original))
  return originals


def _quarantine_dest_path(
  archive_data_dir: str,
  quarantine_root: Any,
  original_path: str,
) -> Any:
  """
  Internal helper to handle quarantine dest path.

  Args:
    archive_data_dir (str): String for archive data dir.
    quarantine_root (Any): Quarantine root passed to this helper.
    original_path (str): String for original path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _quarantine_dest_path("x", None, "x")  # doctest: +SKIP
  """
  archive_norm = os.path.normpath(archive_data_dir)
  original_norm = os.path.normpath(original_path)
  prefix = archive_norm + os.sep
  if original_norm.startswith(prefix):
    rel = original_norm[len(prefix) :]
  else:
    rel = os.path.basename(original_norm)
  return os.path.join(quarantine_root, rel)


def _closed_raw_eligible_for_quarantine(path_norm: Any) -> Any:
  """
  True when ``path_norm`` is a closed raw stats file that may be quarantined.

  Args:
    path_norm (Any): Path norm passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _closed_raw_eligible_for_quarantine(None)  # doctest: +SKIP
  """
  if not path_norm:
    return False
  from hpcperfstats.dbload.lib.sync_timedb_stats_find import (
    is_internal_archive_stats_path,
  )

  if is_internal_archive_stats_path(str(path_norm)):
    return False
  base = os.path.basename(path_norm)
  if base.startswith("current"):
    return False
  return not stats_file_is_active_segment(path_norm)


QUARANTINE_PARSE_MARKERS = (
  "initial_timestamp_not_found",
  "initial_host_not_found",
)
QUARANTINE_EMPTY_MARKERS = ("empty stats and proc_stats",)
QUARANTINE_TERMINAL_CLASSES = frozenset({"parse", "empty", "exhausted"})
# RuntimeError is the Codon bridge's hard-fail type (worker, IPC, pyext).
QUARANTINE_CODE_FAULT_REASONS = frozenset(
  {
    "TypeError",
    "ValueError",
    "AttributeError",
    "KeyError",
    "IndexError",
    "RuntimeError",
  }
)


def quarantine_failure_class_for_detail(error_detail: Any) -> str:
  """
  Classify a quarantine ``error_detail`` into a ``failure_class`` (A3).

  Only the parser's own explicit failure markers are true file defects
  (``parse`` / ``empty``); anything else (TypeError text, write-stage
  shutdown, empty detail) was a code or environment fault and is restorable.

  Args:
    error_detail (Any): Free-text detail stored with the entry.

  Returns:
    str: ``parse``, ``empty``, or ``code_fault``.

  Examples:
    >>> quarantine_failure_class_for_detail("empty stats and proc_stats")
    'empty'
    >>> quarantine_failure_class_for_detail("cannot unpack non-iterable int")
    'code_fault'
  """
  text = str(error_detail or "")
  if any(m in text for m in QUARANTINE_EMPTY_MARKERS):
    return "empty"
  if any(m in text for m in QUARANTINE_PARSE_MARKERS):
    return "parse"
  return "code_fault"


def _quarantine_entry_is_code_fault_dead_letter(entry: dict) -> bool:
  """
  True for a dead letter exhausted by a code fault, whatever its class.

  Such a file never reached the DB, so the restore moves it back even
  into a sealed-only day.

  Args:
    entry (dict): Quarantine manifest entry.

  Returns:
    bool: True when ``reason`` is ``dead_letter_exhausted`` and
    ``error_detail`` is in ``QUARANTINE_CODE_FAULT_REASONS``.

  Examples:
    >>> _quarantine_entry_is_code_fault_dead_letter(
    ...   {"reason": "dead_letter_exhausted", "error_detail": "TypeError"}
    ... )
    True
  """
  return (
    entry.get("reason") == DEAD_LETTER_EXHAUSTED_QUARANTINE_REASON
    and entry.get("error_detail") in QUARANTINE_CODE_FAULT_REASONS
  )


def quarantine_entry_is_restorable(entry: dict) -> bool:
  """
  True when the restore would move this quarantine entry back.

  ``code_fault`` and ``env_<type>`` entries are restorable; ``parse``,
  ``empty`` and ``exhausted`` are terminal unless the entry is a dead letter
  exhausted by a code fault. A legacy entry without ``failure_class`` is
  classed from its ``error_detail``.

  Args:
    entry (dict): Quarantine manifest entry.

  Returns:
    bool: True for a restorable entry.

  Examples:
    >>> quarantine_entry_is_restorable({"failure_class": "env_EIO"})
    True
    >>> quarantine_entry_is_restorable({"failure_class": "exhausted"})
    False
  """
  klass = str(entry.get("failure_class") or "") or (
    quarantine_failure_class_for_detail(entry.get("error_detail"))
  )
  return klass not in QUARANTINE_TERMINAL_CLASSES or (
    _quarantine_entry_is_code_fault_dead_letter(entry)
  )


_UNPARSABLE_RAW_MANIFEST_LOCK = threading.Lock()
_RESTORABLE_QUARANTINE_BY_DAY: dict[str, tuple[tuple, dict]] = {}
_RESTORABLE_QUARANTINE_BY_DAY_LOCK = threading.Lock()


def restorable_quarantine_paths_for_day(
  archive_data_dir: str, day: date
) -> list[str]:
  """
  List the quarantined files of ``day`` that the restore would move back.

  An entry counts when ``quarantine_entry_is_restorable`` holds, its
  ``original_path`` names ``day`` (file-name day, as the day close raw gate
  lists raw), the original is absent and the quarantined file exists (the
  restore's own conditions). The manifest is read once per file identity
  (device, inode, size, mtime) and memoized per manifest path, so a gate
  call costs one ``stat`` of the manifest plus two per entry of the day.

  Args:
    archive_data_dir (str): Raw stats archive root.
    day (date): Calendar day.

  Returns:
    list[str]: Quarantined file paths (under the quarantine directory).

  Raises:
    OSError: When the manifest exists but cannot be stat'ed.
    ValueError: When the manifest exists but cannot be read or parsed.

  Examples:
    >>> restorable_quarantine_paths_for_day("/nonexistent", date(2026, 1, 2))
    []
  """
  manifest_path = manifest_path_for_archive(archive_data_dir)
  try:
    st = os.stat(manifest_path)
  except FileNotFoundError:
    return []
  identity = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
  with _RESTORABLE_QUARANTINE_BY_DAY_LOCK:
    memo = _RESTORABLE_QUARANTINE_BY_DAY.get(manifest_path)
  if memo is None or memo[0] != identity:
    from hpcperfstats.dbload.lib.sync_timedb_persistence import (
      load_persistence_document,
    )

    by_day: dict[date, list[tuple[str, str]]] = defaultdict(list)
    for entry in load_persistence_document(
      manifest_path, "unparsable_raw", default=[], strict=True
    ):
      if not isinstance(entry, dict) or not quarantine_entry_is_restorable(
        entry
      ):
        continue
      original = str(entry.get("original_path") or "")
      file_day = original and _derive_stats_path_date(original)
      if file_day:
        by_day[file_day].append(
          (
            os.path.normpath(original),
            os.path.normpath(str(entry.get("quarantined_path") or "")),
          )
        )
    memo = (identity, dict(by_day))
    with _RESTORABLE_QUARANTINE_BY_DAY_LOCK:
      _RESTORABLE_QUARANTINE_BY_DAY[manifest_path] = memo
  return [
    qpath
    for original, qpath in memo[1].get(day, ())
    if not os.path.exists(original) and os.path.isfile(qpath)
  ]


def restore_restorable_quarantines(
  archive_data_dir: str,
  tgz_archive_dir: str,
  *,
  log_fn: Any = log_print,
  report_only: bool = False,
  boot: bool = True,
) -> dict[str, int]:
  """
  Move non-parse quarantines back to their original path (A3).

  Restores manifest entries whose ``failure_class`` (derived for legacy
  entries) is not terminal and, at boot, orphan files in the quarantine
  directory that have no manifest entry. Boot calls it before the pools
  start; the idle reconstruct pass calls it again with ``boot=False`` (no
  orphan walk, no log line; the caller logs what it restored), so a day the
  raw gate holds for a restorable quarantine clears without a restart. The
  whole read-move-write runs under ``_UNPARSABLE_RAW_MANIFEST_LOCK``, the
  lock every quarantine move holds from its file move to its manifest save,
  so a runtime call never loses a new entry or takes a file mid-quarantine
  for an orphan. A file is moved back only when its original
  path is absent (never overwrite) and the day is not sealed-only (an open
  ``.tar`` exists or the day has no archive yet); a sealed-only day already
  closed, so the file is left for the operator. A dead letter exhausted by
  a code fault (``QUARANTINE_CODE_FAULT_REASONS`` in ``error_detail``, even
  when its stored class is ``exhausted``) never reached the DB, so it is
  restored into a sealed-only day too, which reopens and reseals. Each
  restore drops the path's ingest and append dead letters (a terminal one
  blocks re-queueing). Boot discover re-enqueues restored files; a truly
  broken one re-quarantines through the bounded dead-letter cycle.

  Args:
    archive_data_dir (str): Archive data root (quarantine lives under it).
    tgz_archive_dir (str): Daily archive directory.
    log_fn (Any): Logger callable.
    report_only (bool): Log what would be restored and change nothing.
    boot (bool): Boot call: also restore orphan files and log the
      ``quarantine boot restore`` line.

  Returns:
    dict[str, int]: ``restored``, ``kept_terminal`` and ``skipped`` counts.

  Examples:
    >>> restore_restorable_quarantines("/nonexistent", "/nonexistent")
    {'restored': 0, 'kept_terminal': 0, 'skipped': 0}
  """
  counts = {"restored": 0, "kept_terminal": 0, "skipped": 0}
  manifest_path = manifest_path_for_archive(archive_data_dir)
  quarantine_root = quarantine_dir_for_archive(archive_data_dir)
  if not os.path.isdir(quarantine_root):
    return counts
  with _UNPARSABLE_RAW_MANIFEST_LOCK:
    entries = _load_unparsable_raw_manifest(manifest_path)
    known = {
      os.path.normpath(str(e.get("quarantined_path") or ""))
      for e in entries
      if isinstance(e, dict)
    }
    candidates: list[tuple[dict | None, str, str, bool]] = []
    for e in entries:
      if not isinstance(e, dict):
        continue
      if not quarantine_entry_is_restorable(e):
        counts["kept_terminal"] += 1
        continue
      candidates.append(
        (
          e,
          os.path.normpath(str(e.get("quarantined_path") or "")),
          os.path.normpath(str(e.get("original_path") or "")),
          _quarantine_entry_is_code_fault_dead_letter(e),
        )
      )
    for dirpath, _dirs, files in os.walk(quarantine_root) if boot else ():
      for name in files:
        qpath = os.path.normpath(os.path.join(dirpath, name))
        if qpath not in known:
          rel = os.path.relpath(qpath, quarantine_root)
          candidates.append(
            (
              None,
              qpath,
              os.path.join(os.path.normpath(archive_data_dir), rel),
              False,
            )
          )
    restored_entries: list[dict] = []
    for entry, qpath, original, into_sealed_day in candidates:
      day_tar = daily_tar_path_for_stats_path(original, tgz_archive_dir)
      sealed_only = bool(
        not into_sealed_day
        and day_tar
        and not os.path.isfile(day_tar)
        and any(os.path.isfile(p) for p in compressed_sibling_paths(day_tar))
      )
      if (
        not os.path.isfile(qpath)
        or not original
        or os.path.exists(original)
        or sealed_only
      ):
        counts["skipped"] += 1
        continue
      if report_only:
        if log_fn:
          log_fn(
            f"INFO: dead_end report would restore {qpath} -> {original}",
            flush=True,
          )
        continue
      try:
        os.makedirs(os.path.dirname(original), exist_ok=True)
        shutil.move(qpath, original)
      except OSError as exc:
        counts["skipped"] += 1
        if log_fn:
          log_fn(
            f"WARNING: quarantine restore failed {qpath}: {exc}", flush=True
          )
        continue
      counts["restored"] += 1
      for kind in (JOB_KIND_INGEST, JOB_KIND_APPEND):
        remove_queue_dead_letter(archive_data_dir, kind=kind, identity=original)
      if entry is not None:
        restored_entries.append(entry)
    if restored_entries:
      keep = [e for e in entries if not any(e is r for r in restored_entries)]
      _save_unparsable_raw_manifest_atomic(manifest_path, keep)
  if boot and log_fn and any(counts.values()):
    log_fn(
      "INFO: quarantine boot restore "
      + " ".join(f"{k}={v}" for k, v in counts.items()),
      flush=True,
    )
  return counts


def _quarantine_one_closed_raw_path(
  path_norm: Any,
  archive_data_dir: str,
  reason: Any,
  *,
  manifest_path: str,
  manifest_entries: Any,
  already_quarantined: Any,
  quarantine_root: Any,
  log_fn: Any = log_print,
  error_detail: Any | None = None,
  failure_class: str = "",
) -> Any:
  """
  Move one closed raw path into DLO when present on disk. Return True if.

    handled.

  Args:
    path_norm (Any): Path norm passed to this helper.
    archive_data_dir (str): String for archive data dir.
    reason (Any): Reason passed to this helper.
    manifest_path (str): String for manifest path.
    manifest_entries (Any): Manifest entries passed to this helper.
    already_quarantined (Any): Already quarantined passed to this helper.
    quarantine_root (Any): Quarantine root passed to this helper.
    log_fn (Any): Callable invoked by this helper.
    error_detail (Any | None): One of ``Any``, ``None``.
    failure_class (str): ``parse`` / ``empty`` / ``exhausted`` /
      ``env_<type>`` / ``code_fault``; empty derives it from ``error_detail``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _quarantine_one_closed_raw_path(0)  # doctest: +SKIP
  """
  # DE-3: a manifest entry for a path that is on disk again is stale; move
  # the file (dropping the entry) instead of reporting it handled.
  if path_norm in already_quarantined:
    if not os.path.isfile(path_norm):
      return True
    manifest_entries[:] = [
      e
      for e in manifest_entries
      if not (isinstance(e, dict) and e.get("original_path") == path_norm)
    ]
    already_quarantined.discard(path_norm)
  if not _closed_raw_eligible_for_quarantine(path_norm):
    return False
  # DE-4: a destination collision gets a ``.N`` suffix instead of failing.
  base_dest = _quarantine_dest_path(
    archive_data_dir, quarantine_root, path_norm
  )
  dest_path = base_dest
  suffix = 0
  while os.path.exists(dest_path):
    suffix += 1
    dest_path = f"{base_dest}.{suffix}"
  try:
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    with file_write_lock(path_norm):
      if not os.path.isfile(path_norm):
        return path_norm in already_quarantined
      try:
        shutil.move(path_norm, dest_path)
      except OSError as exc:
        if log_fn:
          log_fn(
            f"Unparsable raw quarantine failed path={path_norm}: {exc}",
            flush=True,
          )
        return False
      entry = {
        "original_path": path_norm,
        "quarantined_path": os.path.normpath(dest_path),
        "quarantined_at": time.time(),
        "reason": reason,
        "failure_class": failure_class
        or quarantine_failure_class_for_detail(error_detail),
      }
      if error_detail:
        entry["error_detail"] = str(error_detail)
      manifest_entries.append(entry)
      try:
        _save_unparsable_raw_manifest_atomic(manifest_path, manifest_entries)
      except OSError as exc:
        manifest_entries.pop()
        with contextlib.suppress(OSError):
          shutil.move(dest_path, path_norm)
        if log_fn:
          log_fn(
            f"Unparsable raw quarantine manifest save failed path={path_norm}: {exc}",
            flush=True,
          )
        return False
      already_quarantined.add(path_norm)
      if log_fn:
        log_fn(
          f"Quarantined unparsable raw stats {path_norm} -> {dest_path}",
          flush=True,
        )
      return True
  except OSError as exc:
    if log_fn:
      log_fn(
        f"Unparsable raw quarantine failed path={path_norm}: {exc}",
        flush=True,
      )
    return False


def quarantine_ingest_failed_raw_path(
  path: str,
  archive_data_dir: str,
  reason: Any,
  *,
  log_fn: Any = log_print,
  error_detail: Any | None = None,
  failure_class: str = "",
) -> Any:
  """
  Move one ingest-failed closed raw path into DLO; return True when handled.

  Args:
    path (str): String for path.
    archive_data_dir (str): String for archive data dir.
    reason (Any): Reason passed to this helper.
    log_fn (Any): Callable invoked by this helper.
    error_detail (Any | None): One of ``Any``, ``None``.
    failure_class (str): Structured class recorded on the manifest entry
      (empty derives it from ``error_detail``).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> d = tempfile.mkdtemp()
    >>> raw = os.path.join(d, "c401-001", "1700000000")
    >>> os.makedirs(os.path.dirname(raw))
    >>> with open(raw, "w") as f:
    ...   _ = f.write("junk")
    >>> quarantine_ingest_failed_raw_path(
    ...   raw,
    ...   d,
    ...   "parse_failed",
    ...   log_fn=None,
    ...   error_detail="initial_timestamp_not_found",
    ... )
    True
    >>> moved = os.path.join(
    ...   quarantine_dir_for_archive(d), "c401-001", "1700000000"
    ... )
    >>> os.path.exists(raw), os.path.isfile(moved)
    (False, True)
    >>> quarantine_ingest_failed_raw_path("", d, "parse_failed")
    False
    >>> shutil.rmtree(d)
  """
  if not path or not archive_data_dir:
    return False
  manifest_path = manifest_path_for_archive(archive_data_dir)
  with _UNPARSABLE_RAW_MANIFEST_LOCK:
    manifest_entries = _load_unparsable_raw_manifest(manifest_path)
    return _quarantine_one_closed_raw_path(
      os.path.normpath(path),
      archive_data_dir,
      reason,
      manifest_path=manifest_path,
      manifest_entries=manifest_entries,
      already_quarantined=_quarantined_original_paths_from_manifest(
        manifest_entries
      ),
      quarantine_root=quarantine_dir_for_archive(archive_data_dir),
      log_fn=log_fn,
      error_detail=error_detail,
      failure_class=failure_class,
    )


def _checkpoint_entry_fingerprint(path: str) -> Any:
  """
  Return ``{size, mtime}`` for restart-safe checkpoint matching.

  Args:
    path (str): String for path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _checkpoint_entry_fingerprint("x")  # doctest: +SKIP
  """
  try:
    return {
      "size": int(os.path.getsize(path)),
      "mtime": int(os.path.getmtime(path)),
    }
  except OSError:
    return None


def _load_checkpoint_entries(checkpoint_path: str) -> Any:
  """
  Load checkpoint entries (path/size/mtime); return [] on invalid.

  Args:
    checkpoint_path (str): String for checkpoint path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _load_checkpoint_entries("x")  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_persistence import (
    load_persistence_document,
  )

  raw = load_persistence_document(
    checkpoint_path, "ingest_checkpoint", default=[]
  )
  if not isinstance(raw, list):
    return []
  entries = []
  for item in raw:
    if not isinstance(item, dict):
      continue
    path = item.get("path")
    size = item.get("size")
    mtime = item.get("mtime")
    if not isinstance(path, str):
      continue
    try:
      size = int(size)
      mtime = int(mtime)
    except TypeError, ValueError:
      continue
    entries.append({"path": path, "size": size, "mtime": mtime})
  return entries


def load_checkpoint_path_set(checkpoint_path: str) -> Any:
  """
  Return paths present in checkpoint whose on-disk size/mtime still match.

  Args:
    checkpoint_path (str): String for checkpoint path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> load_checkpoint_path_set("x")  # doctest: +SKIP
  """
  matched = set()
  for entry in _load_checkpoint_entries(checkpoint_path):
    fp = _checkpoint_entry_fingerprint(entry["path"])
    if fp is None:
      continue
    if fp["size"] == entry["size"] and fp["mtime"] == entry["mtime"]:
      matched.add(entry["path"])
  return matched


def daily_tar_path_for_calendar_day(
  tgz_archive_dir: str,
  calendar_day_iso: Any,
) -> Any:
  """
  Return normalized daily ``.tar`` path for ``YYYY-MM-DD``.

  Args:
    tgz_archive_dir (str): String for tgz archive dir.
    calendar_day_iso (Any): Calendar day iso passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> daily_tar_path_for_calendar_day("x", None)  # doctest: +SKIP
  """
  day = str(calendar_day_iso or "").strip()
  if not day or not tgz_archive_dir:
    return ""
  return os.path.normpath(os.path.join(tgz_archive_dir, day + ".tar"))


def day_close_filesystem_complete(
  tar_path: str,
  *,
  remaining_raw_by_gz: Any | None = None,
  use_blocking_remaining: bool = True,
  tgz_archive_dir: Any | None = None,
) -> Any:
  """
  True when sealed-only day has no mutable ``.tar`` and no blocking remaining.

    raw.

  When ``remaining_raw_by_gz`` is omitted and ``use_blocking_remaining`` is
    True,
  builds the quarantine-aware blocking map for ``tar_path``. Explicit remaining
  maps are filtered to filename/mtime-aligned paths only so first_ts misbuckets
  cannot keep ``fs_complete`` false for the wrong calendar day.

  Args:
    tar_path (str): String for tar path.
    remaining_raw_by_gz (Any | None): One of ``Any``, ``None``.
    use_blocking_remaining (bool): Whether to enable use blocking remaining.
    tgz_archive_dir (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> day_close_filesystem_complete("x", None, True, None)  # doctest: +SKIP
  """
  tar_norm = os.path.normpath(str(tar_path or ""))
  if not tar_norm:
    return False
  if os.path.isfile(tar_norm):
    return False
  zst_path, gz_path = compressed_sibling_paths(tar_norm)
  if not (os.path.isfile(zst_path) or os.path.isfile(gz_path)):
    return False
  remaining = remaining_raw_by_gz
  if remaining is None and use_blocking_remaining:
    from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import (
      remaining_raw_blocking_day_incomplete,
    )

    remaining = remaining_raw_blocking_day_incomplete(tar_norm)
  elif remaining:
    archive_dir = tgz_archive_dir or os.path.dirname(tar_norm)
    remaining = filter_remaining_raw_aligned_to_tar(
      remaining,
      tar_norm,
      tgz_archive_dir=archive_dir,
    )
  return not remaining_raw_by_gz_has_paths_on_disk(remaining, zst_path)


def merge_daily_archive_members_l1_cache(
  canonical: Any,
  member_map: Any,
) -> None:
  """
  Merge appended tar members into the per-process L1 map when present.

  Args:
    canonical (Any): Canonical passed to this helper.
    member_map (Any): Member map passed to this helper.

  Returns:
    None

  Examples:
    >>> merge_daily_archive_members_l1_cache(None, None)  # doctest: +SKIP
  """
  if not member_map:
    return
  canonical = normalize_daily_compressed_path(canonical)
  cache_key = _daily_archive_members_cache_key(canonical)
  with _DAILY_ARCHIVE_MEMBERS_CACHE_LOCK:
    cached = _DAILY_ARCHIVE_MEMBERS_CACHE.get(cache_key)
    if cached is None:
      return
    for name, size in member_map.items():
      size_i = int(size)
      prev = cached.get(name)
      if prev is None or size_i > prev:
        cached[name] = size_i


def build_tar_append_member_map(
  stats_paths: Any, member_names: dict[str, str] | None = None
) -> Any:
  """
  Member key -> byte size for paths successfully appended to a daily tar.

  A path appended under a stored name (a ``.vN`` preservation copy) is
  keyed by that name's member key.

  Args:
    stats_paths (Any): Iterable of filesystem paths as strings.
    member_names (dict[str, str] | None): Raw path -> stored member name for
      the paths not stored under their own name.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> build_tar_append_member_map(None)  # doctest: +SKIP
  """
  member_map = {}
  for path in stats_paths or ():
    if not path:
      continue
    try:
      name = (member_names or {}).get(path, path)
      member_map[get_tar_member_name(name)] = int(os.path.getsize(path))
    except OSError:
      continue
  return member_map


_DAILY_TAR_BASENAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.tar$")
_DAILY_ZST_BASENAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.tar\.zst$")
_DAILY_GZ_BASENAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.tar\.gz$")
_DAILY_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

STREAM_ARCHIVE_TASK = "stream_archive"

SEAL_NEEDS_MERGE = "needs_merge"
SEAL_SPACE_DENIED = "space_denied"
_SMALLER_COPY_LOG_STATE: dict[str, list[float]] = {}
SEAL_TAR_MISSING = "tar_missing"
SEAL_TAR_UNREADABLE = "tar_unreadable"
SEAL_TRANSIENT_ZST = "transient_zst_read"
SEAL_ZST_EXCEEDS_TAR = "zst_exceeds_tar"
GZ_PROOF_MULTISET = "multiset"
GZ_PROOF_CHOSEN = "chosen_set"
_GZ_STREAM_CHUNK = 8 << 20
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_GZIP_MAGIC = b"\x1f\x8b"
_GZ_GATE_LOG_INTERVAL_S = 3600.0
_GZ_GATE_LOG_STATE_MAX = 4096
_GZ_GATE_LOG_STATE: dict[str, list[float]] = {}
_PRESERVED_SKIP_LOG_STATE: dict[str, list[float]] = {}
_PRESERVED_SKIP_LOG_INTERVAL_S = 86400.0


def _get_archive_validation_worker_count(
  total_items: Any,
  *,
  env_key: str = "SYNC_ARCHIVE_VALIDATION_WORKERS",
  configured_fn: Any = None,
) -> Any:
  """
  Bounded worker count for archive read/validation fanout.

  Args:
    total_items (Any): Total items passed to this helper.
    env_key (str): Environment override for the worker cap.
    configured_fn (Any): INI getter for the worker cap. Default is
      ``get_sync_archive_validation_max_workers``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _get_archive_validation_worker_count(None)  # doctest: +SKIP
  """
  if total_items <= 0:
    return 1
  getter = configured_fn or cfg.get_sync_archive_validation_max_workers
  env = os.environ.get(env_key, "").strip()
  if env:
    try:
      configured = max(1, int(env))
    except ValueError:
      configured = max(1, int(getter()))
  else:
    configured = max(1, int(getter()))
  return max(1, min(total_items, configured))


def _iter_archive_validation_results_stream(
  gz_paths: Any,
  *,
  log_fn: Any = log_print,
  validation_cache: Any | None = None,
  allow_auto_seal: bool = True,
) -> Iterator[Any]:
  """
  Yield ``(gz_path, ok, members)`` as validations complete.

  - Keeps apply stage serial by yielding one completed result at a time.
  - Uses bounded thread fanout for read/validation only.
  - Uses shared validation_cache only on serial path (thread-safe by design).

  Args:
    gz_paths (Any): Iterable of filesystem paths as strings.
    log_fn (Any): Callable invoked by this helper.
    validation_cache (Any | None): One of ``Any``, ``None``.
    allow_auto_seal (bool): Boolean flag for allow auto seal.

  Yields:
    Iterator[Any]: Value produced by this call (type depends on inputs).

  Examples:
    >>> from unittest import mock
    >>> list(_iter_archive_validation_results_stream([]))
    []
    >>> sealed = "/nonexistent/2024-01-02.tar.zst"
    >>> env = {"SYNC_ARCHIVE_VALIDATION_WORKERS": "1"}
    >>> with mock.patch.dict(os.environ, env):
    ...   rows = list(
    ...     _iter_archive_validation_results_stream([sealed], log_fn=print)
    ...   )
    Skipping removal: sealed archive missing: /nonexistent/2024-01-02.tar.zst
    >>> rows
    [('/nonexistent/2024-01-02.tar.zst', False, None)]
  """
  gz_paths = list(gz_paths)
  if not gz_paths:
    return
  workers = _get_archive_validation_worker_count(len(gz_paths))
  if workers <= 1:
    for gz_path in gz_paths:
      ok, members = validate_sealed_daily_archive_for_raw_removal(
        gz_path,
        log_fn=log_fn,
        validation_cache=validation_cache,
        allow_auto_seal=allow_auto_seal,
      )
      yield gz_path, ok, members
    return

  _validate_one = lambda gz_path: validate_sealed_daily_archive_for_raw_removal(
    gz_path,
    log_fn=log_fn,
    validation_cache=None,
    allow_auto_seal=allow_auto_seal,
  )

  for gz_path, packed, err in iter_bounded_thread_pool(
    gz_paths,
    _validate_one,
    max_workers=workers,
    thread_role="archive-validation",
  ):
    if err is not None:
      if log_fn:
        log_fn(
          f"Skipping removal: validation worker error for {gz_path} ({err})",
          flush=True,
        )
      ok, members = False, None
    else:
      ok, members = packed
    yield gz_path, ok, members


def _log_archive_validation_summary(
  *,
  log_fn: Any,
  validation_targets_count: int,
  workers: int,
  success_count: int,
  failed_count: int,
  validation_started: Any,
  validation_cache: Any,
) -> None:
  """
  Internal helper to log the archive validation summary.

  Args:
    log_fn (Any): Callable invoked by this helper.
    validation_targets_count (int): Integer value for validation targets
    count.
    workers (int): Integer value for workers.
    success_count (int): Integer value for success count.
    failed_count (int): Integer value for failed count.
    validation_started (Any): Validation started passed to this helper.
    validation_cache (Any): Validation cache passed to this helper.

  Returns:
    None

  Examples:
    >>> _log_archive_validation_summary(
    ...   log_fn=print,
    ...   validation_targets_count=3,
    ...   workers=2,
    ...   success_count=2,
    ...   failed_count=1,
    ...   validation_started=time.time(),
    ...   validation_cache={"hits": 1, "misses": 2},
    ... )  # doctest: +ELLIPSIS +NORMALIZE_WHITESPACE
    Archive validation parallel summary archives=3 workers=2 success=2
      failed=1 elapsed_s=...
    Archive validation cache summary hits=1 misses=2
  """
  if not log_fn:
    return
  log_fn(
    f"Archive validation parallel summary archives={validation_targets_count} workers={workers} success={success_count} failed={failed_count} elapsed_s={max(0.0, time.time() - validation_started):.3f}",
    flush=True,
  )
  log_fn(
    f"Archive validation cache summary hits={int(validation_cache['hits'])} misses={int(validation_cache['misses'])}",
    flush=True,
  )


def _remove_read_lock_sidecar(target_path: str) -> None:
  """
  Best-effort cleanup for helper read-lock sidecars.

  Removes the sidecar only when an exclusive probe proves nobody holds it
  (unlinking while holding the probe lock). An unconditional ``os.remove``
  deleted the sidecar of a live write lock, so the next contender locked a
  new inode and ran next to the holder (04 2026-10-28: appends during a seal).

  Args:
    target_path (str): String for target path.

  Returns:
    None

  Examples:
    >>> _remove_read_lock_sidecar("/nonexistent/x")
  """
  _maybe_reset_stale_lock_file(target_path, time.time(), 0)


def read_stats_file_head_identity(
  stats_fname: Any,
  parse_first_ts_fn: Any | None = None,
) -> Any:
  """
  Return ``(host, timestamp_utc)`` from the first stats timestamp line in the.

    file.

  ``host`` is the monitor hostname token from file content (same as
    ``host_data.host``
  after ingest), not the archive subdirectory name in ``stats_fname``.

  Args:
    stats_fname (Any): Stats fname passed to this helper.
    parse_first_ts_fn (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> read_stats_file_head_identity(None, None)  # doctest: +SKIP
  """
  if parse_first_ts_fn is None:
    parse_first_ts_fn = parse_first_timestamp_line
  try:
    with file_read_lock_wait(stats_fname):
      with open(stats_fname) as f:
        head = []
        for line in f:
          head.append(line)
          stripped = line.lstrip()
          if stripped and stripped[0].isdigit():
            break
  except OSError:
    return None, None
  finally:
    _remove_read_lock_sidecar(stats_fname)
  t, _jid, host = parse_first_ts_fn(head)
  if t is None or not host:
    return None, None
  from datetime import datetime

  # Gate and duplicate detection bucket by Unix second; ingest may store subseconds.
  timestamp_utc = datetime.fromtimestamp(int(float(t)), tz=UTC)
  return str(host).strip(), timestamp_utc


def read_stats_file_tail_identity(stats_fname: Any) -> Any:
  """
  Return ``(host, timestamp_utc)`` from the last stats timestamp line (EOF-.

    backward).

  Uses a bounded tail read (no full-file load). ``host`` is the monitor hostname
  token from file content (same as ``host_data.host`` after ingest).

  Args:
    stats_fname (Any): Stats fname passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> read_stats_file_tail_identity(None)  # doctest: +SKIP
  """
  from datetime import datetime

  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    parse_last_timestamp_line_streaming,
  )

  t, _jid, host = parse_last_timestamp_line_streaming(stats_fname)
  if t is None or not host:
    return None, None
  timestamp_utc = datetime.fromtimestamp(int(float(t)), tz=UTC)
  return str(host).strip(), timestamp_utc


def _read_first_timestamp_from_stats_file(
  stats_fname: Any,
  parse_first_ts_fn: Any,
) -> Any:
  """
  Read minimal file head and parse first stats timestamp string.

  Args:
    stats_fname (Any): Stats fname passed to this helper.
    parse_first_ts_fn (Any): Callable invoked by this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _read_first_timestamp_from_stats_file(None, None)  # doctest: +SKIP
  """
  _host, timestamp_utc = read_stats_file_head_identity(
    stats_fname, parse_first_ts_fn
  )
  if timestamp_utc is None:
    return None
  return str(int(timestamp_utc.timestamp()))


def get_tar_member_name(file_path: str) -> str:
  """
  Return the member key of a raw path or tar member name: ``<node>/<epoch>``.

  Members are compared by their last two path components, so every prefix
  spelling of one raw file (``./hpcperfstats/archive/...``,
  ``hpcperfstats/archive/...``, ``/./...``, another archive root) is one key.
  Names written into tars stay full paths (the clone append header).

  Args:
    file_path (str): Raw stats path or stored tar member name.

  Returns:
    str: Last two components of the normalized path (fewer when shorter).

  Examples:
    >>> get_tar_member_name("./hpcperfstats/archive/c001.vista/1757912400")
    'c001.vista/1757912400'
    >>> get_tar_member_name("/a//b")
    'a/b'
  """
  parts = os.path.normpath(file_path).strip("/").split("/")
  return "/".join(parts[-2:])


def _member_key_rows(
  tar_path: str, rows: list[tuple[str, int]]
) -> list[tuple[str, int]]:
  """
  Re-key tar listing rows by ``get_tar_member_name``.

  Two different stored names with one key log one WARN per archive naming
  both; consumers keep the largest size for the key.

  Args:
    tar_path (str): Archive the rows were listed from.
    rows (list[tuple[str, int]]): ``(stored name, size)`` in archive order.

  Returns:
    list[tuple[str, int]]: ``(key, size)`` in archive order.

  Examples:
    >>> tar = "/nonexistent/member-key-collision.tar"
    >>> rows = [("./a/h/1", 3), ("a/h/1", 5)]
    >>> _member_key_rows(tar, rows)  # doctest: +ELLIPSIS +NORMALIZE_WHITESPACE
    [...] WARN: tar member key collision
      tar=/nonexistent/member-key-collision.tar key=h/1
      names=./a/h/1,a/h/1 (largest size kept)
    [('h/1', 3), ('h/1', 5)]
    >>> _member_key_rows(tar, rows)
    [('h/1', 3), ('h/1', 5)]
  """
  first: dict[str, str] = {}
  out: list[tuple[str, int]] = []
  for name, size in rows:
    key = get_tar_member_name(name)
    seen = first.setdefault(key, name)
    if seen != name and tar_path not in _MEMBER_KEY_COLLISION_WARNED:
      _MEMBER_KEY_COLLISION_WARNED.add(tar_path)
      log_print(
        f"WARN: tar member key collision tar={tar_path} key={key} "
        f"names={seen},{name} (largest size kept)",
        flush=True,
      )
    out.append((key, size))
  return out


def _tar_list_executable() -> Any:
  """
  GNU/BSD ``tar`` for ``tar tf`` integrity checks (same family as append).

  Returns:
    Any: Open return polymorphism from ``_tar_list_executable``: concrete type
    depends on inputs and branch (mapping, scalar, handle, or ``None``-like
    empty).

  Examples:
    >>> _tar_list_executable()  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib import zstd_cli

  return zstd_cli._tar_list_executable()


def _iter_tar_members(tf: Any) -> Iterator[Any]:
  """
  Yield tar members without forcing a full in-memory member list.

  Args:
    tf (Any): Tf passed to this helper.

  Yields:
    Iterator[Any]: Value produced by this call (type depends on inputs).

  Examples:
    >>> _iter_tar_members(None)  # doctest: +SKIP
  """
  try:
    iterator = iter(tf)
  except TypeError:
    iterator = tf.getmembers()
  yield from iterator


def probe_tar_archive_readability(
  tar_path: str,
  *,
  assume_write_lock_held: bool = False,
) -> str:
  """
  Classify ``tar_path`` as readable, corrupt, transient, or missing (DE-29).

  Full scan via ``tar tf`` (or ``zstd -d -c | tar tf -`` for sealed files).
  A probe that fails because the **host** misbehaved (``EAGAIN`` spawning the
  child, ``ENOMEM``/``ENOSPC``…, a child killed by a signal, or stderr naming
  one of those errnos) is ``transient``: callers must defer and must not
  repair, restore from sealed, or persist ``day_skip`` on it. Only a clean
  non-zero exit of the listing itself is ``corrupt``.

  When ``assume_write_lock_held`` is True, skip ``file_read_lock_wait`` (caller
  holds ``file_write_lock`` on ``tar_path``).

  Args:
    tar_path (str): Open ``.tar`` or sealed ``.tar.zst`` / ``.tar.gz`` path.
    assume_write_lock_held (bool): Caller already holds the write lock.

  Returns:
    str: ``READABLE``, ``CORRUPT``, ``TRANSIENT`` or ``MISSING`` from
    ``sync_timedb_negative_states``.

  Raises:
    TimeoutError: Read-lock wait timed out (callers already treat it as a
      defer).
    Exception: The same ``TimeoutError`` re-raised bare from the lock wait.

  Examples:
    >>> probe_tar_archive_readability("/nonexistent.tar")
    'missing'
  """
  if not os.path.isfile(tar_path):
    return MISSING
  tar_bin = _tar_list_executable()

  def _locked_scan() -> str:
    """
    Run the listing and map its result to a readability class.

    Returns:
      str: Readability class.

    Examples:
      >>> _locked_scan()  # doctest: +SKIP
      'readable'
    """
    if detect_compressed_format(tar_path) in ("zst", "gz"):
      rc = zstd_compressed_archive_pipe_rc(
        tar_path, get_archive_zstd_thread_count()
      )
      return READABLE if rc == 0 else TRANSIENT if rc < 0 else CORRUPT
    proc = subprocess.run(
      [tar_bin, "tf", tar_path],
      capture_output=True,
      text=True,
      check=False,
    )
    if proc.returncode == 0:
      return READABLE
    if proc.returncode < 0 or stderr_reports_environment_error(proc.stderr):
      return TRANSIENT
    return CORRUPT

  try:
    if assume_write_lock_held:
      return _locked_scan()
    with _archive_file_read_lock_wait(tar_path):
      return _locked_scan()
  except FileNotFoundError:
    return MISSING if not os.path.isfile(tar_path) else TRANSIENT
  except TimeoutError:
    raise
  except OSError as exc:
    return TRANSIENT if is_environment_error(exc) else CORRUPT
  except subprocess.SubprocessError:
    return TRANSIENT


def verify_tar_archive_readable(
  tar_path: str,
  *,
  assume_write_lock_held: bool = False,
) -> bool:
  """
  Return True if ``tar_path`` is a readable archive (full scan via ``tar tf``).

  Boolean view of ``probe_tar_archive_readability``. Destructive callers
  (repair, restore from sealed, ``day_skip``) must use the probe instead so a
  transient failure is never treated as corruption.

  Args:
    tar_path (str): String for tar path.
    assume_write_lock_held (bool): Boolean flag for assume write lock held.

  Returns:
    bool: True only for ``READABLE``.

  Raises:
    TimeoutError: Read-lock wait timed out.

  Examples:
    >>> verify_tar_archive_readable("/nonexistent.tar")
    False
  """
  return (
    probe_tar_archive_readability(
      tar_path, assume_write_lock_held=assume_write_lock_held
    )
    == READABLE
  )


def _archive_file_identity(path: str) -> Any:
  """
  Return ``(mtime_ns, size)`` for cache keying, or ``None`` if missing.

  Args:
    path (str): String for path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _archive_file_identity("x")  # doctest: +SKIP
  """
  if not os.path.isfile(path):
    return None
  st = os.stat(path)
  return (int(st.st_mtime_ns), int(st.st_size))


def _build_archive_validation_cache_key(compressed_path: str) -> Any:
  """
  Internal helper to build the archive validation cache key.

  Args:
    compressed_path (str): String for compressed path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _build_archive_validation_cache_key("x")  # doctest: +SKIP
  """
  tar_path = daily_tar_path_from_compressed(compressed_path)
  return (
    compressed_path,
    _archive_file_identity(compressed_path),
    _archive_file_identity(tar_path),
  )


_DAILY_ARCHIVE_MEMBERS_CACHE = {}
_DAILY_ARCHIVE_MEMBERS_CACHE_LOCK = threading.RLock()
_MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE: dict[
  str, tuple[int | None, int | None, dict[str, int]]
] = {}
_MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK = threading.RLock()


def _trim_mutable_tar_authority_members_cache() -> None:
  """
  Cap the shared open-tar authority cache to the L1 max-entry budget.

  Thread-pool ingest/archive share this map in the supervisor heap, so
  unused days must be dropped instead of growing for process lifetime.

  Returns:
    None

  Examples:
    >>> _trim_mutable_tar_authority_members_cache()  # doctest: +SKIP
  """
  max_entries = cfg.get_sync_archive_members_cache_max_entries()
  with _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK:
    while len(_MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE) > max_entries:
      oldest_key = next(iter(_MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE))
      _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE.pop(oldest_key, None)


def clear_mutable_tar_authority_members_cache() -> None:
  """
  Clear per-process open-tar authority maps (tests and worker reset).

  Returns:
    None

  Examples:
    >>> clear_mutable_tar_authority_members_cache()  # doctest: +SKIP
  """
  with _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK:
    _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE.clear()


def invalidate_mutable_tar_authority_members(tar_path: str) -> None:
  """
  Drop one open-tar authority map after the on-disk ``.tar`` mutates.

  Args:
    tar_path (str): Path to ``YYYY-MM-DD.tar``.

  Returns:
    None

  Examples:
    >>> invalidate_mutable_tar_authority_members("")  # doctest: +SKIP
  """
  tar_norm = os.path.normpath(str(tar_path or ""))
  if not tar_norm:
    return
  with _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK:
    _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE.pop(tar_norm, None)


def get_mutable_tar_authority_member_map(tar_path: str) -> dict[str, int]:
  """
  Return file member sizes from a mutable daily ``.tar`` on disk.

  Bypasses L1/store member caches so append and handoff partition agree with
  the open tar Branch C uses for reclassify. A cached map is reused only when
  ``st_size`` and ``st_mtime_ns`` still match the file.

  Args:
    tar_path (str): Path to ``YYYY-MM-DD.tar``.

  Returns:
    dict[str, int]: Member name to byte size (largest when duplicated).

  Raises:
    RuntimeError: GNU ``tar tvf`` failed on a present daily tar.
    Exception: Other read/lock failures are swallowed into an empty map
      (not re-raised).

  Examples:
    >>> get_mutable_tar_authority_member_map("")  # doctest: +SKIP
  """
  tar_norm = os.path.normpath(str(tar_path or ""))
  if not tar_norm:
    return {}
  present = os.path.isfile(tar_norm)
  size: int | None = None
  mtime_ns: int | None = None
  if present:
    try:
      st = os.stat(tar_norm)
      size = int(st.st_size)
      mtime_ns = int(st.st_mtime_ns)
    except OSError:
      present = False
  with _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK:
    cached = _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE.get(tar_norm)
    if (
      isinstance(cached, tuple)
      and len(cached) == 3
      and cached[0] == size
      and cached[1] == mtime_ns
      and isinstance(cached[2], dict)
    ):
      return cached[2]
  if not present:
    with _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK:
      _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE[tar_norm] = (None, None, {})
    _trim_mutable_tar_authority_members_cache()
    return {}
  members: dict[str, int] = {}
  try:
    with file_read_lock_wait(tar_norm):
      members = _read_tar_file_member_sizes_unlocked(tar_norm)
      try:
        st_after = os.stat(tar_norm)
        size = int(st_after.st_size)
        mtime_ns = int(st_after.st_mtime_ns)
      except OSError:
        pass
  except RuntimeError:
    raise
  except Exception:
    # A lock timeout is not an empty tar: never cache it as the authority
    # (04 2026-10-29: cached {} made appends re-add every file mid-seal).
    members = {}
    size = None
  finally:
    _remove_read_lock_sidecar(tar_norm)
  if size is None or mtime_ns is None:
    with _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK:
      _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE.pop(tar_norm, None)
    return members
  stored = dict(members)
  with _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK:
    _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE[tar_norm] = (size, mtime_ns, stored)
  _trim_mutable_tar_authority_members_cache()
  return stored


def update_mutable_tar_authority_after_append(
  tar_path: str,
  appended_members: dict[str, int],
) -> bool:
  """
  Merge appended members into the open-tar map and stamp the post-append stat.

  A missing prior map is dropped so the next lookup scans. Largest size wins
  when a name is already cached.

  Args:
    tar_path (str): Path to ``YYYY-MM-DD.tar``.
    appended_members (dict[str, int]): Member name to byte size just appended.

  Returns:
    bool: True when the in-place map was stored.

  Examples:
    >>> update_mutable_tar_authority_after_append("", {})
    False
  """
  tar_norm = os.path.normpath(str(tar_path or ""))
  if not tar_norm or not os.path.isfile(tar_norm):
    invalidate_mutable_tar_authority_members(tar_norm)
    return False
  try:
    st = os.stat(tar_norm)
    size = int(st.st_size)
    mtime_ns = int(st.st_mtime_ns)
  except OSError:
    invalidate_mutable_tar_authority_members(tar_norm)
    return False
  with _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK:
    cached = _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE.get(tar_norm)
    if not (
      isinstance(cached, tuple)
      and len(cached) == 3
      and isinstance(cached[2], dict)
    ):
      _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE.pop(tar_norm, None)
      return False
    merged = dict(cached[2])
    for name, raw_size in (appended_members or {}).items():
      try:
        size_i = int(raw_size)
      except TypeError, ValueError:
        continue
      prev = merged.get(str(name))
      if prev is None or size_i > int(prev):
        merged[str(name)] = size_i
    _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE[tar_norm] = (size, mtime_ns, merged)
  _trim_mutable_tar_authority_members_cache()
  return True


def maybe_invalidate_open_tar_store_divergence_for_append_batch(
  archive_fname: str,
  stats_files: Any,
  store_members: Any,
  open_members: Any,
  *,
  log_fn: Any = log_print,
) -> bool:
  """
  Log and invalidate when warm members store claims batch members the open tar lacks.

  Args:
    archive_fname (str): Daily compressed archive path (``.tar.zst`` / ``.gz``).
    stats_files (Any): Raw stats paths in the current append batch.
    store_members (Any): Warm members store member map.
    open_members (Any): Authoritative open-tar member map.
    log_fn (Any): Logger callable.

  Returns:
    bool: True when divergence was detected and invalidate ran.

  Examples:
    >>> maybe_invalidate_open_tar_store_divergence_for_append_batch(
    ...   "",
    ...   [],
    ...   {},
    ...   {},
    ... )  # doctest: +SKIP
  """
  if not store_members or not stats_files:
    return False
  store_only_n = 0
  open_only_n = 0
  for path in stats_files:
    member_name = get_tar_member_name(path)
    try:
      expected_size = int(os.path.getsize(path))
    except OSError:
      continue
    store_hit = store_members.get(member_name) == expected_size
    open_hit = open_members.get(member_name) == expected_size
    if store_hit and not open_hit:
      store_only_n += 1
    elif open_hit and not store_hit:
      open_only_n += 1
  if store_only_n <= 0 and open_only_n <= 0:
    return False
  day_date = calendar_date_from_daily_tar_path(
    daily_tar_path_from_compressed(archive_fname),
  )
  day_token = day_date.isoformat() if day_date is not None else "?"
  if log_fn:
    log_fn(
      f"INFO: archive_append open_tar_store_divergence day={day_token} store_only_n={store_only_n} open_only_n={open_only_n}",
      flush=True,
    )
  invalidate_after_daily_tar_mutation(
    archive_fname,
    reason="open_tar_divergence",
  )
  return True


def clear_daily_archive_members_cache() -> None:
  """
  Clear per-process daily archive member maps (tests and worker reset).

  Returns:
    None

  Examples:
    >>> clear_daily_archive_members_cache()  # doctest: +SKIP
  """
  with _DAILY_ARCHIVE_MEMBERS_CACHE_LOCK:
    _DAILY_ARCHIVE_MEMBERS_CACHE.clear()
  clear_mutable_tar_authority_members_cache()
  _INGEST_SKIPPED_CALENDAR_DAYS.clear()
  _LOGGED_ARCHIVE_DAY_INGEST_SKIP.clear()


def invalidate_after_daily_tar_mutation(
  daily_tar_or_compressed_path: str,
  *,
  reason: Any | None = None,
  log_fn: Any | None = None,
) -> None:
  """
  Canonical hook after mutating a daily archive (append, dedupe, seal,.

    bootstrap, restore).

  Accepts ``YYYY-MM-DD.tar``, ``.tar.zst``, or legacy ``.tar.gz``; invalidates
    L1
  and members-store maps for the canonical daily compressed key.

  Args:
    daily_tar_or_compressed_path (str): daily tar or compressed path as
    ``str``.
    reason (Any | None): One of ``Any``, ``None``.
    log_fn (Any | None): One of ``Any``, ``None``.

  Returns:
    None

  Examples:
    >>> invalidate_after_daily_tar_mutation("x", None, None)  # doctest: +SKIP
  """
  if not daily_tar_or_compressed_path:
    return
  canonical = normalize_daily_compressed_path(
    os.path.normpath(daily_tar_or_compressed_path),
  )
  invalidate_daily_archive_members_cache(canonical)
  if log_fn and reason:
    log_fn(
      f"Archive members cache invalidated path={canonical} reason={reason}",
      flush=True,
    )


def invalidate_daily_archive_members_cache(compressed_path: str) -> None:
  """
  Drop cached member maps for a daily archive (append, seal, identity change).

  Args:
    compressed_path (str): String for compressed path.

  Returns:
    None

  Examples:
    >>> invalidate_daily_archive_members_cache("d.tar.zst")  # doctest: +SKIP
  """
  if not compressed_path:
    return
  canonical = normalize_daily_compressed_path(compressed_path)
  with _DAILY_ARCHIVE_MEMBERS_CACHE_LOCK:
    drop_keys = [
      key for key in _DAILY_ARCHIVE_MEMBERS_CACHE if key[0] == canonical
    ]
    for key in drop_keys:
      _DAILY_ARCHIVE_MEMBERS_CACHE.pop(key, None)
  tar_path = daily_tar_path_from_compressed(canonical)
  with _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE_LOCK:
    _MUTABLE_TAR_AUTHORITY_MEMBERS_CACHE.pop(os.path.normpath(tar_path), None)
  try:
    from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
      invalidate_archive_members,
    )

    for key in drop_keys:
      invalidate_archive_members(key)
    if not drop_keys:
      invalidate_archive_members(_daily_archive_members_cache_key(canonical))
  except Exception:
    pass


def _daily_archive_members_cache_enabled() -> Any:
  """
  Internal helper to handle daily archive members cache enabled.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _daily_archive_members_cache_enabled()  # doctest: +SKIP
  """
  return cfg.get_sync_archive_members_cache_enabled()


def _trim_daily_archive_members_cache() -> None:
  """
  Internal helper to handle trim daily archive members cache.

  Returns:
    None

  Examples:
    >>> _trim_daily_archive_members_cache()  # doctest: +SKIP
  """
  max_entries = cfg.get_sync_archive_members_cache_max_entries()
  with _DAILY_ARCHIVE_MEMBERS_CACHE_LOCK:
    while len(_DAILY_ARCHIVE_MEMBERS_CACHE) > max_entries:
      oldest_key = next(iter(_DAILY_ARCHIVE_MEMBERS_CACHE))
      _DAILY_ARCHIVE_MEMBERS_CACHE.pop(oldest_key, None)


def _daily_archive_members_cache_key(canonical_zst_path: str) -> Any:
  """
  Cache key keyed by canonical ``.tar.zst`` path and on-disk archive identities.

  Args:
    canonical_zst_path (str): String for canonical zst path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _daily_archive_members_cache_key("x")  # doctest: +SKIP
  """
  tar_path = daily_tar_path_from_compressed(canonical_zst_path)
  zst_path, gz_path = compressed_sibling_paths(tar_path)
  if os.path.isfile(zst_path):
    sealed_identity = _archive_file_identity(zst_path)
  elif os.path.isfile(gz_path):
    sealed_identity = _archive_file_identity(gz_path)
  else:
    sealed_identity = None
  return (
    canonical_zst_path,
    sealed_identity,
    _archive_file_identity(tar_path),
  )


def _resolve_sealed_daily_archive_path(compressed_path: str) -> Any:
  """
  Return on-disk sealed path (``.tar.zst`` or legacy ``.tar.gz``), if any.

  Args:
    compressed_path (str): String for compressed path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _resolve_sealed_daily_archive_path("x")  # doctest: +SKIP
  """
  if detect_compressed_format(compressed_path) is not None and os.path.isfile(
    compressed_path,
  ):
    return compressed_path
  canonical = normalize_daily_compressed_path(compressed_path)
  tar_path = daily_tar_path_from_compressed(canonical)
  zst_path, gz_path = compressed_sibling_paths(tar_path)
  if os.path.isfile(zst_path):
    return zst_path
  if os.path.isfile(gz_path):
    return gz_path
  return None


def daily_archive_populate_source_exists(compressed_path: str) -> Any:
  """
  True when a calendar day has a sealed archive and/or mutable ``.tar`` on disk.

  Args:
    compressed_path (str): String for compressed path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> daily_archive_populate_source_exists("x")  # doctest: +SKIP
  """
  canonical = normalize_daily_compressed_path(compressed_path)
  sealed_path = _resolve_sealed_daily_archive_path(canonical)
  tar_path = daily_tar_path_from_compressed(canonical)
  return sealed_path is not None or os.path.isfile(tar_path)


def _lookup_daily_archive_members_cache(compressed_path: str) -> Any:
  """
  Internal helper to handle lookup daily archive members cache.

  Args:
    compressed_path (str): String for compressed path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _lookup_daily_archive_members_cache("x")  # doctest: +SKIP
  """
  if not _daily_archive_members_cache_enabled():
    return None
  canonical = normalize_daily_compressed_path(compressed_path)
  cache_key = _daily_archive_members_cache_key(canonical)
  with _DAILY_ARCHIVE_MEMBERS_CACHE_LOCK:
    cached = _DAILY_ARCHIVE_MEMBERS_CACHE.get(cache_key)
    if cached is None:
      return None
    return dict(cached)


def _store_daily_archive_members_cache(
  compressed_path: str,
  members: Any,
) -> None:
  """
  Internal helper to handle store daily archive members cache.

  Args:
    compressed_path (str): String for compressed path.
    members (Any): Iterable of filesystem paths as strings.

  Returns:
    None

  Examples:
    >>> _store_daily_archive_members_cache("x", None)  # doctest: +SKIP
  """
  if not _daily_archive_members_cache_enabled():
    return
  canonical = normalize_daily_compressed_path(compressed_path)
  cache_key = _daily_archive_members_cache_key(canonical)
  with _DAILY_ARCHIVE_MEMBERS_CACHE_LOCK:
    _DAILY_ARCHIVE_MEMBERS_CACHE[cache_key] = dict(members)
  _trim_daily_archive_members_cache()


def _daily_archive_member_match_via_store(
  canonical: Any,
  compressed_path: str,
  member_name: Any,
  expected_size: int,
) -> Any:
  """
  Ingest duplicate-check via the in-process members store before a local scan.

  Returns ``None`` when the caller should fall back to a mutable ``.tar``
  scan (no sealed archive and the store map is not warm).

  Args:
    canonical (Any): Canonical daily archive path.
    compressed_path (str): Compressed sibling path used for the cache key.
    member_name (Any): Archive member basename to match.
    expected_size (int): Expected member byte size.

  Returns:
    Any: ``True``/``False`` when the store can answer; ``None`` to scan tar.

  Examples:
    >>> _daily_archive_member_match_via_store(None, "x", None, 0)
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
    member_match_when_warm,
    members_cache_is_fully_warm,
  )

  if not daily_archive_populate_source_exists(compressed_path):
    return None
  cache_key = _daily_archive_members_cache_key(canonical)
  keys = build_archive_members_keys(cache_key)
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    update_worker_substage,
  )

  update_worker_substage(
    "archive_member_lookup",
    lookup_mode="hget",
  )
  warm_match = member_match_when_warm(
    keys,
    member_name,
    expected_size,
  )
  if warm_match is not None:
    return warm_match
  sealed_path = _resolve_sealed_daily_archive_path(compressed_path)
  if sealed_path is None:
    if members_cache_is_fully_warm(keys):
      return False
    return None
  return _member_match_via_store_or_sealed_point(
    canonical,
    cache_key,
    keys,
    sealed_path,
    member_name,
    expected_size,
  )


def daily_archive_has_member_with_size(
  compressed_path: str,
  member_name: Any,
  expected_size: int,
  raw_path: str | None = None,
) -> Any:
  """
  True when the daily archive covers ``member_name`` of ``expected_size``.

  Coverage is DL-3's (``raw_member_coverage``): the same size, or (with
  ``raw_path``) a larger copy whose first ``expected_size`` bytes the
  prefix worker proved are the raw's. The open tar is authoritative when it
  exists; a sealed-only day answers from the L1 cache, the members store
  point lookup, or a members scan, and a larger sealed copy's size comes
  from the T0 sealed member map.

  Args:
    compressed_path (str): String for compressed path.
    member_name (Any): Member name passed to this helper.
    expected_size (int): Raw file size.
    raw_path (str | None): Raw stats file (needed for a prefix proof).

  Returns:
    Any: True when covered.

  Raises:
    Exception: Raised when ``daily_archive_has_member_with_size`` hits a
    ``Exception`` failure path.

  Examples:
    >>> daily_archive_has_member_with_size("x", None, 0)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
    COVERED,
    raw_coverage_in_members,
    sealed_members_lookup,
  )

  def _covers(members: dict[str, int], archive: str | None) -> bool:
    """
    Apply DL-3 coverage (preservation copies included) to one member map.

    Args:
      members (dict[str, int]): Member key to size of ``archive``.
      archive (str | None): Archive the map describes.

    Returns:
      bool: True when covered.

    Examples:
      >>> # nested helper of daily_archive_has_member_with_size
      >>> None is None
      True
    """
    if raw_path is None:
      return members.get(member_name) == expected_size
    return raw_coverage_in_members(raw_path, members, archive) == COVERED

  canonical = normalize_daily_compressed_path(compressed_path)
  tar_path = daily_tar_path_from_compressed(canonical)
  if os.path.isfile(tar_path):
    _ensure_open_tar_readable_for_ingest_lookup(
      tar_path,
      caller="ingest_membership",
      compressed_canonical=canonical,
    )
    open_members = get_mutable_tar_authority_member_map(tar_path)
    return _covers(open_members, tar_path)
  if not daily_archive_populate_source_exists(canonical):
    return False
  sealed_path = _resolve_sealed_daily_archive_path(compressed_path)
  members = _lookup_daily_archive_members_cache(compressed_path)
  if members is None:
    store_match = _daily_archive_member_match_via_store(
      canonical,
      compressed_path,
      member_name,
      expected_size,
    )
    if store_match:
      return True
    if store_match is None:
      members = get_existing_archive_members_for_daily_archive(compressed_path)
    else:
      members = (
        sealed_members_lookup(sealed_path, request_rebuild=False)
        if sealed_path
        else None
      ) or {}
  return _covers(members, sealed_path)


class _MemberStreamEarlyExit(Exception):
  """
  Stop streaming after a single-member point lookup match.
  """


_INGEST_SKIPPED_CALENDAR_DAYS = OrderedDict()
_INGEST_SKIPPED_CALENDAR_DAYS_MAX = 512
_LOGGED_ARCHIVE_DAY_INGEST_SKIP = set()
_LOGGED_ARCHIVE_DAY_INGEST_SKIP_MAX = 256

SKIP_KIND_ZST_FRAME_INVALID = "zst_frame_invalid"
SKIP_KIND_TAR_TRUNCATED = "tar_truncated_or_unreadable"
SKIP_KIND_OPEN_TAR_GNU_TVF_FAILED = "open_tar_gnu_tvf_failed"
SKIP_KIND_READ_ERROR = "read_error"


def _is_fnctl_read_lock_timeout_error(exc: Any) -> Any:
  """
  True when ``file_read_lock_wait`` timed out (transient append contention).

  Args:
    exc (Any): Exception instance being classified or logged.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _is_fnctl_read_lock_timeout_error(None)  # doctest: +SKIP
  """
  if exc is None:
    return False
  if isinstance(exc, TimeoutError):
    return True
  msg = str(exc).lower()
  return "timed out waiting" in msg and "fnctl.lock" in msg


def _is_fnctl_read_lock_timeout_detail(detail: Any) -> Any:
  """
  Internal helper to check if fnctl read lock timeout detail.

  Args:
    detail (Any): Detail passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _is_fnctl_read_lock_timeout_detail(None)  # doctest: +SKIP
  """
  return bool(detail) and _is_fnctl_read_lock_timeout_error(detail)


_FNCTL_POPULATE_RETRY_DELAYS_S = (2.0, 5.0)


def _archive_members_fnctl_read_lock_timeout_seconds() -> Any:
  """
  Internal helper to archive the members fnctl read lock timeout seconds.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _archive_members_fnctl_read_lock_timeout_seconds()  # doctest: +SKIP
  """
  return cfg.get_sync_archive_members_fnctl_read_lock_timeout_seconds()


@contextlib.contextmanager
def _archive_file_read_lock_wait(target_path: str) -> Iterator[Any]:
  """
  Shared read-lock wait for archive populate/verify (INI-backed timeout).

  Best-effort unlinks the read-lock sidecar after release (parity with tar
  populate) so sealed-stream ``*.tar.zst.fnctl.lock`` files do not accumulate.

  Args:
    target_path (str): String for target path.

  Yields:
    Iterator[Any]: Value produced by this call (type depends on inputs).

  Examples:
    >>> _archive_file_read_lock_wait("x")  # doctest: +SKIP
  """
  try:
    with file_read_lock_wait(
      target_path,
      timeout_seconds=_archive_members_fnctl_read_lock_timeout_seconds(),
    ):
      yield
  finally:
    _remove_read_lock_sidecar(target_path)


def _populate_tar_file_read_lock_wait(target_path: str) -> Any:
  """
  Tar populate read-lock wait — bounded by populate_max_seconds when set.

  Args:
    target_path (str): String for target path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _populate_tar_file_read_lock_wait("x")  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    wait_for_daily_tar_restore_before_populate,
  )

  wait_for_daily_tar_restore_before_populate(target_path, log_fn=log_print)
  max_s = cfg.get_sync_archive_members_populate_max_seconds()
  timeout = (
    float(max_s)
    if max_s > 0
    else float(
      _archive_members_fnctl_read_lock_timeout_seconds(),
    )
  )
  return file_read_lock_wait(target_path, timeout_seconds=timeout)


def _populate_should_use_tar_scan(
  tar_path: str,
  zst_path: str,
  gz_path: str,
  sealed_path: str,
) -> Any:
  """
  Return ``(use_tar, reason)`` for populate source selection.

  Args:
    tar_path (str): String for tar path.
    zst_path (str): String for zst path.
    gz_path (str): String for gz path.
    sealed_path (str): String for sealed path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _populate_should_use_tar_scan("x", "x", "x", "x")  # doctest: +SKIP
  """
  del zst_path, gz_path, sealed_path
  if os.path.isfile(tar_path):
    return True, "tar_exists"
  return False, None


def _log_populate_source_decision(
  day_token: Any,
  tar_path: str,
  zst_path: str,
  gz_path: str,
  sealed_path: str,
) -> None:
  """
  Internal helper to log the populate source decision.

  Args:
    day_token (Any): Day token passed to this helper.
    tar_path (str): String for tar path.
    zst_path (str): String for zst path.
    gz_path (str): String for gz path.
    sealed_path (str): String for sealed path.

  Returns:
    None

  Examples:
    >>> d = tempfile.mkdtemp()
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> _log_populate_source_decision(
    ...   "2024-01-02", tar, tar + ".zst", tar + ".gz", ""
    ... )  # doctest: +ELLIPSIS +NORMALIZE_WHITESPACE
    [...] INFO: populate_source_decision day=2024-01-02 dirty=False
      sealed_exists=False use_tar=False reason=sealed_only
      tar=...2024-01-02.tar sealed=
    >>> with tarfile.open(tar, "w"):
    ...   pass
    >>> _log_populate_source_decision(
    ...   "2024-01-02", tar, tar + ".zst", tar + ".gz", ""
    ... )  # doctest: +ELLIPSIS +NORMALIZE_WHITESPACE
    [...] INFO: populate_source_decision day=2024-01-02 dirty=True
      sealed_exists=False use_tar=True reason=tar_exists
      tar=...2024-01-02.tar sealed=
    >>> shutil.rmtree(d)
  """
  use_tar, reason = _populate_should_use_tar_scan(
    tar_path,
    zst_path,
    gz_path,
    sealed_path,
  )
  dirty = (
    is_daily_tar_sealed_dirty(tar_path, zst_path, gz_path)
    if os.path.isfile(
      tar_path,
    )
    else False
  )
  sealed_exists = bool(sealed_path and os.path.isfile(sealed_path))
  log_print(
    f"INFO: populate_source_decision day={day_token} dirty={dirty} sealed_exists={sealed_exists} use_tar={use_tar} reason={reason or ('sealed_only' if not use_tar else 'tar_exists')} tar={tar_path} sealed={sealed_path or ''}",
    flush=True,
  )


def _resolve_sealed_path_for_day_token(day_token: Any) -> Any:
  """
  Internal helper to resolve the sealed path for day token.

  Args:
    day_token (Any): Day token passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _resolve_sealed_path_for_day_token(None)  # doctest: +SKIP
  """
  if not day_token or day_token == "unknown":
    return ""
  daily_dir = cfg.get_daily_archive_dir_path()
  if not daily_dir:
    return ""
  tar_path = os.path.join(daily_dir, f"{day_token}.tar")
  zst_path, gz_path = compressed_sibling_paths(tar_path)
  if os.path.isfile(zst_path):
    return zst_path
  if os.path.isfile(gz_path):
    return gz_path
  return ""


def classify_sealed_archive_stream_failure(
  sealed_path: str,
  stream_error: Any | None = None,
) -> Any:
  """
  Classify sealed archive stream failure (single-flight populate winner only).

  Args:
    sealed_path (str): String for sealed path.
    stream_error (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> classify_sealed_archive_stream_failure("x", None)  # doctest: +SKIP
  """
  import subprocess

  from hpcperfstats.dbload.lib import zstd_cli

  stream_detail = ""
  if stream_error is not None:
    stream_detail = str(stream_error).strip()[:500]

  is_zst = detect_compressed_format(
    sealed_path
  ) == DAILY_ARCHIVE_ZST_SUFFIX or str(sealed_path).endswith(
    DAILY_ARCHIVE_ZST_SUFFIX
  )
  if is_zst:
    try:
      zstd_cli.zstd_test(
        sealed_path,
        get_ingest_zstd_thread_count(),
      )
      detail = stream_detail or "tar stream unreadable"
      return SKIP_KIND_TAR_TRUNCATED, detail
    except subprocess.CalledProcessError as exc:
      zst_err = (getattr(exc, "stderr", None) or str(exc)).strip()[:500]
      # A signal-killed zstd -t never judged the frames (DE-29: transient).
      if exc.returncode < 0:
        return SKIP_KIND_READ_ERROR, zst_err
      return SKIP_KIND_ZST_FRAME_INVALID, zst_err
    except Exception as exc:
      return SKIP_KIND_READ_ERROR, str(exc)[:500]

  if stream_detail:
    lowered = stream_detail.lower()
    # GNU tar (production) and bsdtar (dev macOS) word an unreadable or
    # truncated archive differently: GNU emits "rmtlseek" when the tail is
    # off a record boundary, "unexpected eof" when it is on one, and "does
    # not look like a tar archive" when the tail is shorter than one header
    # block.
    truncated_markers = (
      "unexpected end",
      "eof",
      "tarerror",
      "truncated",
      "unrecognized archive format",
      "rmtlseek",
      "not stopped at a record boundary",
      "does not look like a tar archive",
      "error opening archive",
    )
    if any(marker in lowered for marker in truncated_markers):
      return SKIP_KIND_TAR_TRUNCATED, stream_detail
  return SKIP_KIND_READ_ERROR, stream_detail or "archive stream unreadable"


def _cache_ingest_skipped_calendar_day(
  day_token: Any,
  kind: Any,
  detail: Any,
  sealed_path: str,
) -> None:
  """
  Internal helper to handle cache ingest skipped calendar day.

  Args:
    day_token (Any): Day token passed to this helper.
    kind (Any): Mode or kind token selecting a code path.
    detail (Any): Detail passed to this helper.
    sealed_path (str): String for sealed path.

  Returns:
    None

  Examples:
    >>> _cache_ingest_skipped_calendar_day(None, None, None, "x")
  """
  if day_token in _INGEST_SKIPPED_CALENDAR_DAYS:
    _INGEST_SKIPPED_CALENDAR_DAYS.move_to_end(day_token)
  _INGEST_SKIPPED_CALENDAR_DAYS[day_token] = (kind, detail, sealed_path)
  while len(_INGEST_SKIPPED_CALENDAR_DAYS) > _INGEST_SKIPPED_CALENDAR_DAYS_MAX:
    _INGEST_SKIPPED_CALENDAR_DAYS.popitem(last=False)


def _raise_if_ingest_day_skipped(
  keys: Any,
  sealed_path: str,
  client: Any,
) -> None:
  """
  Internal helper to handle raise if ingest day skipped.

  Args:
    keys (Any): Keys passed to this helper.
    sealed_path (str): String for sealed path.
    client (Any): Live handle (pool, client, or connection).

  Returns:
    None

  Raises:
    ArchiveDayIngestSkipError: Raised when ``_raise_if_ingest_day_skipped``
    hits a ``ArchiveDayIngestSkipError`` failure path.

  Examples:
    >>> _raise_if_ingest_day_skipped(None, "x", None)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveDayIngestSkipError,
    get_archive_day_ingest_skip,
  )

  cached = _INGEST_SKIPPED_CALENDAR_DAYS.get(keys.day_token)
  if cached is not None:
    kind, detail, cached_path = cached
    resolved = (
      cached_path
      or sealed_path
      or _resolve_sealed_path_for_day_token(
        keys.day_token,
      )
    )
    raise ArchiveDayIngestSkipError(
      keys.day_token,
      resolved,
      kind,
      detail,
    )
  skip = get_archive_day_ingest_skip(keys)
  if skip is not None:
    if isinstance(skip, dict):
      kind = skip.get("kind")
      detail = skip.get("detail", "")
    else:
      kind, detail = skip
    resolved = sealed_path or _resolve_sealed_path_for_day_token(keys.day_token)
    _cache_ingest_skipped_calendar_day(keys.day_token, kind, detail, resolved)
    raise ArchiveDayIngestSkipError(keys.day_token, resolved, kind, detail)


def mark_archive_day_ingest_skip_and_raise(
  sealed_path: str,
  keys: Any,
  client: Any,
  stream_error: Any | None = None,
) -> None:
  """
  Mark archive day ingest skip and raise.

  Args:
    sealed_path (str): String for sealed path.
    keys (Any): Keys passed to this helper.
    client (Any): Live handle (pool, client, or connection).
    stream_error (Any | None): One of ``Any``, ``None``.

  Returns:
    None

  Raises:
    ArchiveDayIngestSkipError: Raised when
    ``mark_archive_day_ingest_skip_and_raise`` hits a
    ``ArchiveDayIngestSkipError`` failure path.
    ArchiveMembersStoreUnavailableError: Raised when
    ``mark_archive_day_ingest_skip_and_raise`` hits a
    ``ArchiveMembersStoreUnavailableError`` failure path.

  Examples:
    An environment errno (here ENOSPC) is transient: it raises
    ``ArchiveMembersStoreUnavailableError`` and sets no day skip.

    >>> import errno
    >>> from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ...   build_archive_members_keys,
    ... )
    >>> sealed = "/nonexistent/2024-01-02.tar.zst"
    >>> keys = build_archive_members_keys((sealed, None, None))
    >>> try:
    ...   mark_archive_day_ingest_skip_and_raise(
    ...     sealed, keys, None, OSError(errno.ENOSPC, "No space left")
    ...   )
    ... except Exception as exc:
    ...   print(type(exc).__name__)
    ...   print(exc)  # doctest: +NORMALIZE_WHITESPACE
    ArchiveMembersStoreUnavailableError
    transient sealed populate read day=2024-01-02 kind=zst_frame_invalid
      path=/nonexistent/2024-01-02.tar.zst
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    _SELF_INGEST_TAR_HOT_REASONS,
    ArchiveDayIngestSkipError,
    ArchiveMembersStoreUnavailableError,
    archive_append_inflight_for_day,
    ingest_tar_hot_for_day,
    ingest_tar_hot_reason_for_day,
    set_archive_day_ingest_skip,
  )

  kind, detail = classify_sealed_archive_stream_failure(
    sealed_path, stream_error
  )
  if kind == SKIP_KIND_READ_ERROR and (
    _is_fnctl_read_lock_timeout_error(stream_error)
    or _is_fnctl_read_lock_timeout_detail(detail)
  ):
    raise ArchiveMembersStoreUnavailableError(
      f"transient fnctl read lock timeout during sealed populate day={keys.day_token} path={sealed_path or ''}",
    )
  # DE-6b / DE-31: an environment errno (EAGAIN spawning zstd, ENOSPC...) or a
  # read that raced a sealed rewrite is not a day defect; re-probe once and
  # never persist a sticky day_skip for it.
  if (
    is_environment_error(stream_error)
    or stderr_reports_environment_error(detail)
    or (
      # zst_frame_invalid: zstd -t already read the whole file and failed, so
      # a re-probe would only decompress it again to fail the same way.
      kind != SKIP_KIND_ZST_FRAME_INVALID
      and sealed_path
      and os.path.isfile(sealed_path)
      and probe_tar_archive_readability(sealed_path) in (READABLE, TRANSIENT)
    )
  ):
    raise ArchiveMembersStoreUnavailableError(
      f"transient sealed populate read day={keys.day_token} kind={kind} path={sealed_path or ''}",
    )
  if kind == SKIP_KIND_TAR_TRUNCATED and not (
    sealed_path and os.path.isfile(sealed_path)
  ):
    day_token = keys.day_token
    tar_path = ""
    if day_token and day_token != "unknown":
      daily_dir = cfg.get_daily_archive_dir_path()
      if daily_dir:
        tar_path = os.path.join(daily_dir, f"{day_token}.tar")
    sealed_sibling = _resolve_sealed_path_for_day_token(day_token)
    # True append (or non-self hot) is transient Unavailable; no day-skip.
    if day_token and archive_append_inflight_for_day(day_token):
      raise ArchiveMembersStoreUnavailableError(
        f"transient tar populate EOF during hot/append activity day={day_token}",
      )
    # Self-hot alone + sealed sibling: prefer sealed populate (not forever-transient).
    if day_token and sealed_sibling and os.path.isfile(sealed_sibling):
      raise ArchiveMembersStoreUnavailableError(
        f"tar populate EOF prefer sealed fallback day={day_token}",
      )
    if day_token and ingest_tar_hot_for_day(day_token):
      hot_reason = ingest_tar_hot_reason_for_day(day_token)
      if hot_reason and hot_reason not in _SELF_INGEST_TAR_HOT_REASONS:
        raise ArchiveMembersStoreUnavailableError(
          f"transient tar populate EOF during hot/append activity day={day_token}",
        )
      # Self-hot only without sealed: fall through to readable / sticky skip.
    if tar_path and os.path.isfile(tar_path):
      try:
        if verify_tar_archive_readable(tar_path):
          raise ArchiveMembersStoreUnavailableError(
            f"transient tar populate EOF while mutable tar readable day={day_token}",
          )
      except TimeoutError:
        raise ArchiveMembersStoreUnavailableError(
          f"transient tar populate EOF during fnctl contention day={day_token}",
        ) from None
  resolved_sealed = sealed_path or _resolve_sealed_path_for_day_token(
    keys.day_token
  )
  set_archive_day_ingest_skip(keys, kind=kind, detail=detail, client=client)
  _cache_ingest_skipped_calendar_day(
    keys.day_token,
    kind,
    detail,
    resolved_sealed,
  )
  raise ArchiveDayIngestSkipError(
    keys.day_token,
    resolved_sealed,
    kind,
    detail,
  )


def _log_archive_day_ingest_skip_once(exc: Any) -> None:
  """
  Internal helper to log the archive day ingest skip once.

  Args:
    exc (Any): Exception instance being classified or logged.

  Returns:
    None

  Examples:
    >>> _log_archive_day_ingest_skip_once(None)  # doctest: +SKIP
  """
  if (
    len(_LOGGED_ARCHIVE_DAY_INGEST_SKIP) >= _LOGGED_ARCHIVE_DAY_INGEST_SKIP_MAX
  ):
    _LOGGED_ARCHIVE_DAY_INGEST_SKIP.clear()
  if exc.day_token in _LOGGED_ARCHIVE_DAY_INGEST_SKIP:
    return
  _LOGGED_ARCHIVE_DAY_INGEST_SKIP.add(exc.day_token)
  if exc.kind == SKIP_KIND_TAR_TRUNCATED:
    reason_phrase = (
      f"tar_truncated_or_unreadable (zstd -t passed; tar stream: {exc.detail})"
    )
  elif exc.kind == SKIP_KIND_ZST_FRAME_INVALID:
    reason_phrase = f"zst_frame_invalid (zstd -t failed: {exc.detail})"
  elif exc.kind == SKIP_KIND_OPEN_TAR_GNU_TVF_FAILED:
    reason_phrase = f"open_tar_gnu_tvf_failed ({exc.detail})"
  else:
    reason_phrase = f"{exc.kind} ({exc.detail})"
  log_print(
    f"ERROR: daily sealed archive unusable for ingest lookup: sealed_path={exc.sealed_path} day={exc.day_token} reason={reason_phrase}; skipping tar-append duplicate-check for all raw stats files on this day until the archive is repaired",
    flush=True,
  )


def _member_match_via_store_or_sealed_point(
  canonical: Any,
  cache_key: Any,
  keys: Any,
  sealed_path: str,
  member_name: Any,
  expected_size: int,
) -> Any:
  """
  Point duplicate-check via the members store, then populate-and-wait.

  Args:
    canonical (Any): Canonical daily archive path.
    cache_key (Any): Unused leftover cache-key argument.
    keys (Any): Archive-members day handle.
    sealed_path (str): Sealed archive path for skip errors.
    member_name (Any): Archive member basename to match.
    expected_size (int): Expected member byte size.

  Returns:
    Any: ``True``/``False`` after store lookup or populate wait.

  Raises:
    ArchiveDayIngestSkipError: Raised when the calendar day is sticky-skipped.
    ArchiveMembersStoreUnavailableError: Raised when populate cannot complete.
    Exception: Re-raised skip errors after a failed populate wait.

  Examples:
    >>> _member_match_via_store_or_sealed_point(  # doctest: +SKIP
    ...   "x",
    ...   None,
    ...   None,
    ...   "x",
    ...   "m",
    ...   0,
    ... )
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveDayIngestSkipError,
    ArchiveMembersStoreUnavailableError,
    archive_members_populate_shows_progress_for_day,
    member_match_when_warm,
    populate_degraded_is_set,
    request_archive_members_populate_and_wait,
    wait_for_member_match,
  )

  del cache_key
  expected_size = int(expected_size)
  _raise_if_ingest_day_skipped(keys, sealed_path, None)

  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    update_worker_substage,
  )

  update_worker_substage(
    "archive_member_lookup",
    lookup_mode="hget",
  )
  warm_match = member_match_when_warm(
    keys,
    member_name,
    expected_size,
  )
  if warm_match is not None:
    return warm_match

  if populate_degraded_is_set(keys) or (
    archive_members_populate_shows_progress_for_day(keys.day_token)
  ):
    _raise_if_ingest_day_skipped(keys, sealed_path, None)
    update_worker_substage(
      "archive_member_lookup",
      lookup_mode="store_wait",
    )
    try:
      members = request_archive_members_populate_and_wait(canonical)
      size = members.get(member_name)
      if size is None:
        return False
      return int(size) == expected_size
    except ArchiveDayIngestSkipError:
      raise
    except ArchiveMembersStoreUnavailableError:
      _raise_if_ingest_day_skipped(keys, sealed_path, None)
      return wait_for_member_match(
        keys,
        member_name,
        expected_size,
        sealed_path=sealed_path,
        respect_ingest_deadline=False,
        canonical=canonical,
      )

  try:
    members = request_archive_members_populate_and_wait(canonical)
    return members.get(member_name) == expected_size
  except ArchiveDayIngestSkipError:
    raise
  except ArchiveMembersStoreUnavailableError:
    _raise_if_ingest_day_skipped(keys, sealed_path, None)
    return wait_for_member_match(
      keys,
      member_name,
      expected_size,
      sealed_path=sealed_path,
      respect_ingest_deadline=False,
      canonical=canonical,
    )


def _stream_compressed_archive_members(
  compressed_path: str,
  on_member: Any | None = None,
  *,
  archive_threads: bool = True,
  already_locked: bool = False,
  defer_on_member: bool = True,
) -> Any:
  """
  Stream file members from a sealed archive.

  ``on_member(name, size)`` is invoked for each file member when provided.
  Returns ``(readable, members_dict, saw_duplicate_names, stream_error)``.

  Full-walk / populate callers keep the default ``defer_on_member=True`` so
  callbacks run after the shared read lock is released. Size lookups that
  raise ``_MemberStreamEarlyExit`` must pass ``defer_on_member=False``.

  Args:
    compressed_path (str): String for compressed path.
    on_member (Any | None): One of ``Any``, ``None``.
    archive_threads (bool): Archive (True) or ingest (False) zstd threads.
    already_locked (bool): Skip the shared fnctl wait when the caller already
    holds the exclusive write lock on ``compressed_path``.
    defer_on_member (bool): Invoke ``on_member`` after releasing the shared
      read lock (default True). Pass False when the callback may raise
      ``_MemberStreamEarlyExit``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Raised when ``_stream_compressed_archive_members`` hits a
    ``Exception`` failure path.

  Examples:
    >>> _stream_compressed_archive_members("x", None, True)  # doctest: +SKIP
  """
  if detect_compressed_format(compressed_path) is None or not os.path.isfile(
    compressed_path,
  ):
    return False, {}, False, None
  lock_cm = (
    contextlib.nullcontext()
    if already_locked
    else _archive_file_read_lock_wait(compressed_path)
  )
  result = (False, {}, False, None)
  try:
    with lock_cm:
      tvf_rows, rc, stderr_text = _run_gnu_tvf_file_members(
        compressed_path,
        archive_threads=archive_threads,
      )
      if rc != 0:
        # A negative rc (signalled child) never judged the stream.
        err = (ChildProcessError if rc < 0 else RuntimeError)(
          f"gnu tar tvf failed rc={rc} stderr={stderr_text!r}",
        )
        result = (False, {}, False, err)
      else:
        members: dict[str, int] = {}
        seen_names: set[str] = set()
        saw_duplicates = False
        for name, size_i in tvf_rows:
          if name in seen_names:
            saw_duplicates = True
          seen_names.add(name)
          prev = members.get(name)
          size_int = int(size_i)
          if prev is None or size_int > prev:
            members[name] = size_int
          if on_member is not None and not defer_on_member:
            on_member(name, size_int)
        result = (True, members, saw_duplicates, None)
    if defer_on_member and on_member is not None and result[0]:
      for name, size in result[1].items():
        on_member(name, size)
    return result
  except _MemberStreamEarlyExit:
    raise
  except Exception as exc:
    from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
      ArchiveMembersStoreUnavailableError,
    )

    if isinstance(exc, ArchiveMembersStoreUnavailableError):
      raise
    log_print(
      f"WARNING: sealed archive member stream failed for {compressed_path}: {exc}",
      flush=True,
    )
    return False, {}, False, exc


def _scan_compressed_archive_members_and_readable(
  compressed_path: str,
  *,
  archive_threads: bool = True,
  already_locked: bool = False,
) -> Any:
  """
  Return ``(readable, members)`` from one streamed zstd/gzip pass.

  Args:
    compressed_path (str): String for compressed path.
    archive_threads (bool): Archive (True) or ingest (False) zstd threads.
    already_locked (bool): Skip the shared fnctl wait when the caller already
    holds the exclusive write lock on ``compressed_path``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> d = tempfile.mkdtemp()
    >>> os.makedirs(os.path.join(d, "src", "c401"))
    >>> with open(os.path.join(d, "src", "c401", "1700000000"), "w") as f:
    ...   _ = f.write("hello")
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> with tarfile.open(tar, "w") as tf:
    ...   tf.add(os.path.join(d, "src", "c401"), arcname="c401")
    >>> _ = subprocess.run(["zstd", "-q", tar, "-o", tar + ".zst"], check=True)
    >>> _scan_compressed_archive_members_and_readable(tar + ".zst")
    (True, {'c401/1700000000': 5})
    >>> _scan_compressed_archive_members_and_readable(
    ...   os.path.join(d, "2024-01-03.tar.zst")
    ... )
    (False, {})
    >>> shutil.rmtree(d)
  """
  readable, members, _duplicates, _stream_error = (
    _stream_compressed_archive_members(
      compressed_path,
      archive_threads=archive_threads,
      already_locked=already_locked,
    )
  )
  return readable, members


def _sealed_archive_members_via_store_or_scan(
  sealed_path: str,
  *,
  archive_threads: bool = True,
) -> Any:
  """
  Return ``(readable, members)`` for sealed-side raw-removal / validation reads.

  Sealed-only days use the same single-flight populate path as ingest prewarm
  and duplicate-check (at most one ``zstd -d -c`` per calendar day).

  With a sibling tar the persisted **sealed member map** (written at seal
  after ``zstd -t``, keyed by the sealed file identity) answers first, so a
  frozen day's validation does not re-stream a multi-GB zst on every claim;
  a missing or stale map falls back to one stream, which then refreshes it.

  **Sibling-tar exemption (data safety).** Every caller of this helper compares
  the sealed archive against another object: day-close reconcile vs the open
  tar, raw-removal validation vs the open tar, seal-skip equivalence, and
  legacy gz drop. The per-day members store answers with the **open tar**
  whenever a sibling ``YYYY-MM-DD.tar`` exists (``populate_source=tar``), so
  routing those comparisons through the store compares the tar against itself:
  divergence becomes undetectable, ``reconcile_open_tar_with_sealed_zst``
  classifies ``noop/already_equivalent`` and then deletes a tar holding
  members the sealed archive does not have. When a sibling tar exists, read
  the sealed archive directly so the comparison sees real sealed bytes. The
  ingest hot path does not call this helper, so the single-flight guarantee
  in ``.claude/rules/sync-timedb-ingest-pool-io-coordination.md`` is unaffected.

  Args:
    sealed_path (str): String for sealed path.
    archive_threads (bool): Use ``archive_zstd_threads`` (True) or
      ``ingest_zstd_threads`` (False) for a direct sealed scan.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Raised when store lookup fails for a reason other than
      sticky day skip.

  Examples:
    >>> _sealed_archive_members_via_store_or_scan("x", True)  # doctest: +SKIP
  """
  sealed_path = os.path.normpath(str(sealed_path or ""))
  if not sealed_path or not os.path.isfile(sealed_path):
    return False, {}
  if os.path.isfile(daily_tar_path_from_compressed(sealed_path)):
    mapped = sealed_members_lookup(sealed_path, request_rebuild=False)
    if mapped is not None:
      return True, dict(mapped)
    before = archive_identity(sealed_path)
    readable, members = _scan_compressed_archive_members_and_readable(
      sealed_path,
      archive_threads=archive_threads,
    )
    if readable:
      write_sealed_member_map(
        sealed_path, dict(members), source="rebuild", identity=before
      )
    return readable, members
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveDayIngestSkipError,
  )

  try:
    members = get_existing_archive_members_for_daily_archive(sealed_path)
  except ArchiveDayIngestSkipError:
    return False, {}
  if members is None:
    return False, {}
  return True, dict(members)


def validate_sealed_daily_archive_for_raw_removal(
  archive_compressed_path: str,
  log_fn: Any = log_print,
  *,
  validation_cache: Any | None = None,
  allow_auto_seal: bool = True,
) -> Any:
  """
  Validate uncompressed tar (if present) then sealed ``.tar.zst`` (or legacy.

    ``.tar.gz``).

  Order: (1) readable ``YYYY-MM-DD.tar`` and member sizes if it exists;
  (2) readable sealed archive and member sizes from compressed file only;
  (3) if both exist, dicts must be equal. Returns ``(True, members)`` for use
  with ``get_verified_files_to_remove``, or ``(False, None)``.

  When ``allow_auto_seal`` is false (janitor raw-remove ticks, which must not
    run a
  second seal in the same pass), a missing sealed archive is not created here;
    the
  day is skipped instead.

  Args:
    archive_compressed_path (str): String for archive compressed path.
    log_fn (Any): Callable invoked by this helper.
    validation_cache (Any | None): One of ``Any``, ``None``.
    allow_auto_seal (bool): Boolean flag for allow auto seal.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> validate_sealed_daily_archive_for_raw_removal(
    ...   "/nonexistent/notes.txt", print
    ... )  # doctest: +NORMALIZE_WHITESPACE
    Skipping removal validation: not a daily compressed archive:
      /nonexistent/notes.txt
    (False, None)
    >>> validate_sealed_daily_archive_for_raw_removal(
    ...   "/nonexistent/2024-01-02.tar.zst", print, allow_auto_seal=False
    ... )  # doctest: +NORMALIZE_WHITESPACE
    Skipping removal: sealed archive missing:
      /nonexistent/2024-01-02.tar.zst
    (False, None)
  """
  _log_skip = lambda msg: log_fn(msg, flush=True) if log_fn else None
  fmt = detect_compressed_format(archive_compressed_path)
  if fmt not in ("zst", "gz"):
    _log_skip(
      f"Skipping removal validation: not a daily compressed archive: {archive_compressed_path}",
    )
    return False, None
  sealed_path = archive_compressed_path
  tar_path = daily_tar_path_from_compressed(sealed_path)
  cache_key = None
  if validation_cache is not None:
    cache_key = _build_archive_validation_cache_key(sealed_path)
    cached = validation_cache.get(cache_key)
    if cached is not None:
      validation_cache["hits"] = int(validation_cache.get("hits", 0)) + 1
      cached_members = (
        dict(cached["members"]) if cached["members"] is not None else None
      )
      return bool(cached["ok"]), cached_members
    validation_cache["misses"] = int(validation_cache.get("misses", 0)) + 1
  members_tar = None
  if os.path.isfile(tar_path):
    if not restore_tar_from_sealed_if_unreadable(
      tar_path,
      get_archive_zstd_thread_count(),
      log_fn=log_fn,
    ):
      _log_skip(f"Skipping removal: uncompressed tar failed check: {tar_path}")
      return False, None
    members_tar = get_existing_archive_members(tar_path)
    if not members_tar:
      _log_skip(
        f"Skipping removal: uncompressed tar has no file members: {tar_path}",
      )
      return False, None

  zst_path, _gz_path = compressed_sibling_paths(tar_path)
  if not os.path.isfile(sealed_path):
    if members_tar is None:
      _log_skip(f"Skipping removal: sealed archive missing: {sealed_path}")
      return False, None
    if not allow_auto_seal:
      _log_skip(
        f"Skipping removal: sealed archive missing and auto-seal disabled (janitor seal already ran this pass): {tar_path}",
      )
      return False, None
    _log_skip(
      f"Sealed archive missing; creating from valid uncompressed tar: {tar_path}",
    )
    try:
      sealed = atomic_seal_tar_to_zst(
        tar_path,
        zst_path,
        num_threads=get_archive_zstd_thread_count(),
        compress_level=cfg.get_archive_zstd_level(),
        keep_uncompressed_tar=cfg.get_archive_keep_uncompressed_tar(),
        log_fn=log_fn,
      )
      if isinstance(sealed, str):
        _log_skip(f"Skipping removal: auto-seal refused ({sealed}) {tar_path}")
        return False, None
      sealed_path = zst_path
      sealed_readable, members_sealed = (
        _sealed_archive_members_via_store_or_scan(
          sealed_path,
        )
      )
      if not sealed_readable or members_sealed != members_tar:
        _log_skip(
          f"Skipping removal: auto-seal member mismatch for {sealed_path} (tar count={len(members_tar)} sealed count={len(members_sealed)})",
        )
        return False, None
    except (OSError, subprocess.CalledProcessError) as exc:
      _log_skip(
        f"Skipping removal: failed to seal tar into zstd for {tar_path} ({exc})",
      )
      return False, None

  sealed_readable, members_sealed = _sealed_archive_members_via_store_or_scan(
    sealed_path,
  )
  if not sealed_readable:
    _log_skip(
      f"Skipping removal: sealed archive failed integrity check: {sealed_path}",
    )
    result = (False, None)
    if validation_cache is not None:
      validation_cache[cache_key] = {"ok": result[0], "members": result[1]}
    return result

  if members_tar is not None:
    if members_tar != members_sealed:
      _log_skip(
        f"Skipping removal: tar vs sealed member mismatch for {sealed_path} (uncompressed count={len(members_tar)} sealed count={len(members_sealed)})",
      )
      result = (False, None)
      if validation_cache is not None:
        validation_cache[cache_key] = {"ok": result[0], "members": result[1]}
      return result
    result = (True, members_tar)
    if validation_cache is not None:
      validation_cache[cache_key] = {
        "ok": result[0],
        "members": dict(result[1]),
      }
    return result

  result = (True, members_sealed)
  if validation_cache is not None:
    validation_cache[cache_key] = {"ok": result[0], "members": dict(result[1])}
  return result


def ensure_daily_tar_restored_for_append(
  tar_path: str,
  zstd_threads: Any,
  *,
  wait_for_other_owner: bool = True,
  space_gate: str,
) -> Any:
  """
  Return True when sibling ``.tar`` exists or was restored from sealed backup.

  When no sealed ``.tar.zst`` / ``.tar.gz`` sibling exists, returns True so the
  caller may bootstrap a fresh ``.tar``. Returns False when a sealed sibling
  remains but restore did not produce ``tar_path``. When the space gate
  (``sync_timedb_space_pressure.admit_restore``) refuses the restore it
  returns the falsy ``sp.SPACE_DENIED`` (an ``env:ENOSPC`` defer, never a
  repair failure or ``day_skip``).

  ``wait_for_other_owner=False`` (day-close pre_seal) returns False immediately
  when another thread holds the exclusive restore lease, so the worker can
  defer without blocking a day-close slot for the full decompress.

  Args:
    tar_path (str): String for tar path.
    zstd_threads (Any): Zstd threads passed to this helper.
    wait_for_other_owner (bool): Boolean flag for wait for other owner.
    space_gate (str): Required. ``growth`` (denied under space pressure),
      ``finish`` (day close; hard reserve, and under pressure the restore
      slot: one sealed day expanded at a time) or ``off`` (append path,
      gated at dispatch).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> ensure_daily_tar_restored_for_append("x", None, True)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp

  if _tar_dest_is_nonempty(tar_path):
    return True
  if not sp.admit_restore(tar_path, space_gate):
    return sp.SPACE_DENIED
  # The append path ("off") holds its own reservation from dispatch; any
  # other admitted restore reserves its bytes here for the decompress.
  need = 0 if space_gate == "off" else sp.restore_bytes_estimate(tar_path)
  with sp.reserving(f"restore:{tar_path}", need, tar_path=tar_path):
    zst_path, gz_path = compressed_sibling_paths(tar_path)
    sealed = (
      zst_path
      if os.path.isfile(zst_path)
      else (gz_path if os.path.isfile(gz_path) else "")
    )
    if sealed:
      log_print(
        f"INFO: archive decompress restore begin tar={tar_path} from={sealed}",
        flush=True,
      )
    for sealed_src in (zst_path, gz_path):
      if not os.path.isfile(sealed_src):
        continue
      if decompress_compressed_to_tar(
        sealed_src,
        tar_path,
        zstd_threads,
        wait_for_other_owner=wait_for_other_owner,
      ):
        log_print(
          f"INFO: archive decompress restore tar={tar_path} from={sealed_src}",
          flush=True,
        )
        return True
  return not (os.path.isfile(zst_path) or os.path.isfile(gz_path))


PRE_RESTORE_INFIX = ".pre-restore."


def _tar_readable_prefix_covered_by_sealed(
  tar_path: str,
  sealed_paths: Any,
) -> tuple[bool, str]:
  """
  Return whether every readable-prefix member of ``tar_path`` is sealed (DL-1).

  Lists the unreadable tar's prefix with GNU ``tar tvf`` (T1: seek-based on an
  uncompressed tar, stops at the first bad header) and checks each member,
  name and size, against the persisted **sealed member map** (T0). The open
  tar may hold members appended after the last seal; overwriting it with the
  older sealed copy would discard them. No zst is decompressed here: without a
  valid map the answer is "not proven" and a background map rebuild is queued.

  Args:
    tar_path (str): Unreadable open daily ``.tar``.
    sealed_paths (Any): Candidate sealed siblings (``.tar.zst`` then
      ``.tar.gz``); the first existing one is checked.

  Returns:
    tuple[bool, str]: ``(covered, reason)``; ``reason`` names why not.

  Examples:
    >>> _tar_readable_prefix_covered_by_sealed("/nonexistent.tar", [])
    (True, 'no_tar')
  """
  if not os.path.isfile(tar_path):
    return True, "no_tar"
  sealed = next((p for p in sealed_paths if p and os.path.isfile(p)), "")
  if not sealed:
    return False, "no_sealed"
  occurrences, _rc, _err = _run_gnu_tvf_file_members(tar_path)
  if not occurrences:
    return True, "empty_prefix"
  members = sealed_members_lookup(sealed)
  if members is None:
    return False, "sealed_map_pending"
  for name, size in occurrences:
    if members.get(name) != int(size):
      return False, f"prefix_member_not_sealed:{name}"
  return True, "prefix_sealed"


def replace_corrupt_tar_from_compressed_backup(
  tar_path: str,
  zst_path: str,
  gz_path: str,
  zstd_threads: Any,
) -> Any:
  """
  Restore a corrupt ``tar_path`` from ``.tar.zst`` or legacy ``.gz``.

  Writes a sibling ``.rebuild.tmp`` **outside** the exclusive write lock,
  then ``os.replace`` onto ``tar_path`` under a short ``file_write_lock``
  only after decompress returns True. Never unlinks ``tar_path`` before a
  verified replacement exists.

  **DL-1 (no destructive restore).** The restore runs only when every member
  of the corrupt tar's readable prefix is in the sealed member map with the
  same size (``_tar_readable_prefix_covered_by_sealed``); otherwise the tar is
  left untouched (salvage handles it). Even then the old tar is **renamed**
  to ``<tar>.pre-restore.<ts>`` rather than overwritten, and day close removes
  that copy only after the next post-seal parity passes.

  Returns True when ``os.replace`` installed a replacement, or when no
  sealed backup exists (``tar_path`` is left as-is). Returns False when a
  sealed ``.tar.zst`` or ``.tar.gz`` exists but restore did not replace
  ``tar_path``.

  Args:
    tar_path (str): String for tar path.
    zst_path (str): String for zst path.
    gz_path (str): String for gz path.
    zstd_threads (Any): Zstd threads passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: The filesystem filled up during the restore (ENOSPC); the
      corrupt tar stays.

  Examples:
    With no sealed backup the tar is left as-is and the call returns True:

    >>> d = tempfile.mkdtemp()
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> with open(tar, "wb") as f:
    ...   _ = f.write(b"garbage")
    >>> replace_corrupt_tar_from_compressed_backup(
    ...   tar, tar + ".zst", tar + ".gz", 1
    ... )
    True
    >>> sorted(os.listdir(d)), os.path.getsize(tar)
    (['2024-01-02.tar'], 7)
    >>> shutil.rmtree(d)
  """
  covered, why = _tar_readable_prefix_covered_by_sealed(
    tar_path, (zst_path, gz_path)
  )
  if not covered and why != "no_sealed":
    log_print(
      f"WARN: corrupt tar restore refused tar={tar_path} reason={why} "
      "gate=dl1_restore tier=T1",
      flush=True,
    )
    return False
  sealed_src = next((p for p in (zst_path, gz_path) if os.path.isfile(p)), "")
  with archive_space_reserved(
    tar_path,
    os.path.getsize(sealed_src) * ZST_RESTORE_EXPANSION_FACTOR
    if sealed_src
    else 0,
    op="restore_corrupt_tar",
  ) as admitted:
    if sealed_src and not admitted:
      return False
    # Its own name: a kept `<tar>.decomp.tmp` is a restore's resume point.
    rebuild = tar_path + ".rebuild.tmp"
    try:
      if os.path.exists(rebuild):
        os.remove(rebuild)
    except OSError:
      pass
    restored = False
    try:
      for sealed_src in (zst_path, gz_path):
        if not os.path.isfile(sealed_src):
          continue
        if decompress_compressed_to_tar(
          sealed_src,
          rebuild,
          zstd_threads,
          restore_reason="corrupt_tar",
          restore_caller="replace_corrupt_tar_from_compressed_backup",
          already_locked=False,
        ):
          restored = True
          break
      if not restored:
        try:
          if os.path.exists(rebuild):
            os.remove(rebuild)
        except OSError:
          pass
        return not (os.path.isfile(zst_path) or os.path.isfile(gz_path))
      with file_write_lock(tar_path):
        recover_interrupted_append(tar_path, log_fn=log_print)
        if not os.path.isfile(rebuild):
          return False
        if os.path.isfile(tar_path):
          os.replace(
            tar_path, f"{tar_path}{PRE_RESTORE_INFIX}{int(time.time())}"
          )
        os.replace(rebuild, tar_path)
        return True
    except TimeoutError:
      return False
    except OSError as exc:
      if is_space_error(exc):
        raise
      return False


def remove_pre_restore_tar_copies(
  tar_path: str,
  log_fn: Any = log_print,
) -> int:
  """
  Delete ``<tar>.pre-restore.*`` copies once post-seal parity has passed.

  Called by day close only after the sealed archive was re-verified equal to
  the open tar, so the sealed copy now holds every member the old tar had.

  Args:
    tar_path (str): Open daily ``.tar`` path.
    log_fn (Any): Logger callable.

  Returns:
    int: Number of copies removed.

  Examples:
    >>> remove_pre_restore_tar_copies("/nonexistent/2026-01-01.tar")
    0
  """
  folder = os.path.dirname(tar_path) or "."
  prefix = os.path.basename(tar_path) + PRE_RESTORE_INFIX
  removed = 0
  try:
    names = os.listdir(folder)
  except OSError:
    return 0
  for name in names:
    if not name.startswith(prefix):
      continue
    try:
      os.remove(os.path.join(folder, name))
      removed += 1
      if log_fn:
        log_fn(f"Removed pre-restore tar copy after parity: {name}", flush=True)
    except OSError:
      pass
  return removed


def restore_tar_from_sealed_if_unreadable(
  tar_path: str,
  zstd_threads: Any,
  *,
  log_fn: Any = log_print,
) -> Any:
  """
  Verify ``tar_path`` readable; restore from sealed sibling when corrupt.

  Returns True when ``tar_path`` is readable after (optional) restore.
  Returns False when unreadable and restore failed or tar is absent.

  Args:
    tar_path (str): String for tar path.
    zstd_threads (Any): Zstd threads passed to this helper.
    log_fn (Any): Callable invoked by this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> restore_tar_from_sealed_if_unreadable("x", None, None)  # doctest: +SKIP
  """
  if not tar_path or not os.path.isfile(tar_path):
    return False
  state = probe_tar_archive_readability(tar_path)
  if state == READABLE:
    return True
  if state != CORRUPT:
    if log_fn:
      log_fn(
        f"Tar readability probe {state}; deferring restore: {tar_path}",
        flush=True,
      )
    return False
  salvaged = _salvage_open_tar_for_ensure(tar_path, zstd_threads, log_fn=log_fn)
  if salvaged is not None:
    return bool(salvaged.readable) and verify_tar_archive_readable(tar_path)
  zst_path, gz_path = compressed_sibling_paths(tar_path)
  if replace_corrupt_tar_from_compressed_backup(
    tar_path,
    zst_path,
    gz_path,
    zstd_threads,
  ) and verify_tar_archive_readable(tar_path):
    if log_fn:
      log_fn(
        f"Restored unreadable tar from sealed backup: {tar_path}",
        flush=True,
      )
    return True
  if log_fn:
    log_fn(
      f"Tar unreadable and sealed restore failed: {tar_path}",
      flush=True,
    )
  return False


def _gnu_sealed_decompress_cmd(
  archive_path: str,
  thread_count: Any,
) -> list[str] | None:
  """
  Build ``zstd -d -c`` argv for a sealed ``.tar.zst`` / ``.tar.gz``.

  Args:
    archive_path (str): Sealed archive path.
    thread_count (Any): Zstd ``-T`` thread count for the decompress child.

  Returns:
    list[str] | None: Decompress command argv, or ``None`` when unsupported.

  Examples:
    >>> cmd = _gnu_sealed_decompress_cmd("/d/2024-01-02.tar.zst", 4)
    >>> os.path.basename(cmd[0]), cmd[1:]
    ('zstd', ['-d', '-c', '-T4', '-q', '/d/2024-01-02.tar.zst'])
    >>> _gnu_sealed_decompress_cmd("/d/2024-01-02.tar.gz", 4)[1:3]
    ['-d', '--format=gzip']
    >>> print(_gnu_sealed_decompress_cmd("/d/notes.txt", 4))
    None
  """
  fmt = detect_compressed_format(archive_path)
  if fmt not in ("zst", "gz"):
    return None
  from hpcperfstats.dbload.lib.zstd_cli import (
    _thread_args,
    zstd_executable,
  )

  zstd_bin = zstd_executable()
  if fmt == "zst" and shutil.which("zstd"):
    return [
      zstd_bin,
      "-d",
      "-c",
      *_thread_args(thread_count),
      "-q",
      archive_path,
    ]
  if fmt == "gz" and zstd_gzip_supported():
    return [
      zstd_bin,
      "-d",
      "--format=gzip",
      "-c",
      *_thread_args(thread_count),
      "-q",
      archive_path,
    ]
  return None


def _run_gnu_tvf_file_members(
  tar_path: str,
  *,
  archive_threads: bool = True,
) -> tuple[list[tuple[str, int]], int, str]:
  """
  Run ``tar tvf`` (plain or sealed decompress pipe) and parse file members.

  Args:
    tar_path (str): Uncompressed daily ``.tar`` or sealed ``.tar.zst`` /
      ``.tar.gz``.
    archive_threads (bool): Archive (True) or ingest (False) zstd threads.

  Returns:
    tuple[list[tuple[str, int]], int, str]: Occurrences ``(key, size)``
    (``get_tar_member_name`` keys) in archive order, exit code (negative
    when a child was signalled; a sealed pipe folds both children through
    ``_gnu_tvf_pipeline_rc``), and stderr text.

  Raises:
    RuntimeError: When the child stdout pipe is missing.

  Examples:
    >>> _run_gnu_tvf_file_members("/missing.tar")  # doctest: +SKIP
  """
  if not os.path.isfile(tar_path):
    return [], 1, ""
  tar_bin = _tar_list_executable()
  fmt = detect_compressed_format(tar_path)
  occurrences: list[tuple[str, int]] = []
  if fmt in ("zst", "gz"):
    decompress_cmd = _gnu_sealed_decompress_cmd(
      tar_path,
      zstd_thread_count_for(archive_threads),
    )
    if decompress_cmd is None:
      return [], 1, "unsupported compressed archive format"
    p_decomp = subprocess.Popen(
      decompress_cmd,
      stdout=subprocess.PIPE,
      stderr=subprocess.PIPE,
      text=True,
    )
    try:
      p_tar = subprocess.Popen(
        [tar_bin, "tvf", "-"],
        stdin=p_decomp.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
      )
    except (FileNotFoundError, OSError) as exc:
      p_decomp.kill()
      with contextlib.suppress(OSError, subprocess.SubprocessError):
        p_decomp.wait(timeout=30)
      return [], 1, str(exc)
    if p_decomp.stdout is not None:
      p_decomp.stdout.close()
    stderr_text = ""
    try:
      if p_tar.stdout is None:
        raise RuntimeError("subprocess stdout pipe missing")
      for raw_line in p_tar.stdout:
        parsed = _parse_tar_tvf_size_and_name(raw_line)
        if parsed is None:
          continue
        occurrences.append(parsed)
    finally:
      tar_stderr = ""
      if p_tar.stderr is not None:
        tar_stderr = p_tar.stderr.read() or ""
      tar_rc = p_tar.wait()
      decomp_stderr = ""
      try:
        _out, decomp_stderr = p_decomp.communicate(timeout=30)
      except OSError, subprocess.SubprocessError:
        p_decomp.kill()
        with contextlib.suppress(OSError, subprocess.SubprocessError):
          p_decomp.wait(timeout=30)
      stderr_text = (tar_stderr or "") + (decomp_stderr or "")
      rc = _gnu_tvf_pipeline_rc(tar_rc, p_decomp.returncode)
    return _member_key_rows(tar_path, occurrences), rc, stderr_text

  proc = subprocess.Popen(
    [tar_bin, "tvf", tar_path],
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
  )
  try:
    if proc.stdout is None:
      raise RuntimeError("subprocess stdout pipe missing")
    for raw_line in proc.stdout:
      parsed = _parse_tar_tvf_size_and_name(raw_line)
      if parsed is None:
        continue
      occurrences.append(parsed)
  finally:
    stderr_text = ""
    if proc.stderr is not None:
      stderr_text = proc.stderr.read() or ""
    rc = proc.wait()
  return _member_key_rows(tar_path, occurrences), rc, stderr_text


def _parse_tar_tvf_size_and_name(line: str) -> tuple[str, int] | None:
  """
  Parse one ``tar tvf`` listing line into ``(member_name, size)``.

  Accepts GNU ``user/group`` listings and BSD ``uid gid`` listings.

  Args:
    line (str): One verbose tar list line.

  Returns:
    tuple[str, int] | None: Member name and byte size, or ``None`` when
    the line is not a file member listing.

  Examples:
    >>> _parse_tar_tvf_size_and_name(
    ...   "-rw-r--r-- 0/0 12 2026-01-01 00:00 host/file"
    ... )
    ('host/file', 12)
  """
  text = str(line or "").rstrip()
  if not text or text.startswith("tar:"):
    return None
  if text[:1] not in ("-", "d", "l", "h"):
    return None
  if text.startswith(("d", "l")):
    return None
  parts = text.split()
  if len(parts) < 6:
    return None
  if "/" in parts[1]:
    # GNU: mode owner/group size YYYY-MM-DD HH:MM name
    size_idx = 2
    name_idx = 5
  elif len(parts) >= 9:
    # BSD/libarchive: mode links owner group size Mon DD YYYY|HH:MM name,
    # for both named (`0 sharrell wheel 12 Sep 3 13:20`) and numeric
    # (`0 0 0 2 Dec 31 1969`) owner listings. This must be checked *before*
    # the 8-field form below: a numeric-owner BSD line also satisfies that
    # test and would read size from the gid column, yielding size 0 and a
    # name prefixed with the year -- a silently empty member map.
    size_idx = 4
    name_idx = 8
  elif (
    len(parts) >= 8
    and parts[1].isdigit()
    and parts[2].isdigit()
    and parts[3].isdigit()
  ):
    # BSD without the links column: mode owner group size Mon DD HH:MM name
    size_idx = 3
    name_idx = 7
  else:
    return None
  if size_idx >= len(parts) or name_idx >= len(parts):
    return None
  try:
    size = int(parts[size_idx])
  except ValueError:
    return None
  name = " ".join(parts[name_idx:])
  if not name:
    return None
  return (os.path.normpath(name), size)


def _read_tar_file_member_sizes_unlocked(tar_path: str) -> Any:
  """
  Read file member name -> max size from ``tar_path`` without a read lock.

  Caller must hold ``file_write_lock(tar_path)`` or otherwise exclude writers.

  Args:
    tar_path (str): String for tar path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    RuntimeError: GNU ``tar tvf`` exited non-zero (truncated or unreadable).

  Examples:
    >>> _read_tar_file_member_sizes_unlocked("x")  # doctest: +SKIP
  """
  if not os.path.isfile(tar_path):
    return {}
  occurrences, rc, stderr = _run_gnu_tvf_file_members(tar_path)
  if rc != 0:
    raise RuntimeError(
      f"gnu tar tvf failed path={tar_path} rc={rc} stderr={stderr[:200]}"
    )
  by_name: dict[str, list[int]] = defaultdict(list)
  for name, size in occurrences:
    by_name[name].append(size)
  return {name: max(sizes) for name, sizes in by_name.items()}


def get_existing_archive_members(tar_path: str) -> Any:
  """
  Read tar at tar_path and return dict of member name -> size for **file**.

    members.

  If the same path appears multiple times (e.g. repeated append passes), the
  reported size is the **largest** among those entries so verification matches
  the preferred retained copy after deduplication.

  Args:
    tar_path (str): String for tar path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> get_existing_archive_members("x")  # doctest: +SKIP
  """
  if not os.path.exists(tar_path):
    return {}
  zst_path, gz_path = compressed_sibling_paths(tar_path)
  canonical = None
  if os.path.isfile(zst_path):
    canonical = normalize_daily_compressed_path(zst_path)
  elif os.path.isfile(gz_path):
    canonical = normalize_daily_compressed_path(gz_path)
  if canonical is not None:
    cached = _lookup_daily_archive_members_cache(canonical)
    if cached is not None:
      return cached
  members = {}
  try:
    with file_read_lock_wait(tar_path):
      members = _read_tar_file_member_sizes_unlocked(tar_path)
  except Exception:
    return {}
  finally:
    _remove_read_lock_sidecar(tar_path)
  if canonical is not None:
    _store_daily_archive_members_cache(canonical, members)
  return members


def consume_archive_members_populate_source(
  canonical: Any,
  default: Any | None = None,
) -> Any:
  """
  Pop last populate source token for prewarm summary (``tar_populated`` /.

    ``sealed_populated``).

  Default is ``None`` so callers can distinguish a recorded populate from a
    silent miss (do not invent ``prewarmed`` when the store stayed empty).

  Args:
    canonical (Any): Canonical passed to this helper.
    default (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> consume_archive_members_populate_source(None, None)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    get_process_archive_members_store,
  )

  store = get_process_archive_members_store()
  if store is None:
    return default
  value = store.consume_populate_source(
    normalize_daily_compressed_path(canonical),
  )
  return default if value is None else value


def _record_archive_members_populate_source(
  canonical: Any,
  source: Any,
) -> None:
  """
  Internal helper to handle record archive members populate source.

  Args:
    canonical (Any): Canonical passed to this helper.
    source (Any): Source passed to this helper.

  Returns:
    None

  Examples:
    >>> _record_archive_members_populate_source(None, None)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    get_process_archive_members_store,
  )

  store = get_process_archive_members_store()
  if store is None:
    return
  store.set_populate_source(
    normalize_daily_compressed_path(canonical),
    str(source),
  )


def _ensure_populate_scan_allowed() -> None:
  """
  Internal helper to ensure the populate scan allowed.

  Returns:
    None

  Raises:
    ArchiveMembersStoreUnavailableError: Raised when
    ``_ensure_populate_scan_allowed`` hits a
    ``ArchiveMembersStoreUnavailableError`` failure path.

  Examples:
    >>> _ensure_populate_scan_allowed()  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    get_worker_pool_kind,
    may_run_archive_members_populate_scan,
  )

  if not may_run_archive_members_populate_scan():
    raise ArchiveMembersStoreUnavailableError(
      f"archive members populate scan forbidden for pool_kind={get_worker_pool_kind()}",
    )


def _clear_stale_day_ingest_skip_if_tar_repaired(
  keys: Any,
  tar_path: str,
  zst_path: str,
  gz_path: str,
  sealed_path: str,
) -> None:
  """
  Drop a sticky skip (and degraded) once the authoritative archive reads.

  Args:
    keys (Any): Archive-members day handle.
    tar_path (str): Daily tar path.
    zst_path (str): Sealed zst sibling path.
    gz_path (str): Legacy gzip sibling path.
    sealed_path (str): Resolved sealed path, or empty when absent.

  Returns:
    None

  Examples:
    >>> _clear_stale_day_ingest_skip_if_tar_repaired(  # doctest: +SKIP
    ...   None,
    ...   "x",
    ...   "y",
    ...   "z",
    ...   "",
    ... )
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    clear_archive_day_ingest_skip,
    get_archive_day_ingest_skip,
    get_process_archive_members_store,
    populate_degraded_is_set,
  )

  if keys.day_token == "unknown":
    return
  skip = get_archive_day_ingest_skip(keys)
  if skip is None:
    return
  # A4/DE-6: the clear is gated on the authoritative archive itself (open
  # tar when present, else the sealed file), not on "no sealed sibling", so
  # sealed-only days and repaired open tars both get their flag back.
  if os.path.isfile(tar_path):
    authoritative = tar_path
  elif sealed_path and os.path.isfile(sealed_path):
    # G3: re-checking a sealed file streams it (T2), so only a flag older
    # than ``sync_negative_flag_revalidate_s`` is re-validated; a still-bad
    # file restarts the clock. Concurrent waiters never re-stream (RD-01).
    age_s = time.time() - float((skip or {}).get("set_at") or 0.0)
    revalidate_s = float(cfg.get_sync_negative_flag_revalidate_s())
    if revalidate_s <= 0 or age_s < revalidate_s:
      return
    authoritative = sealed_path
  else:
    return
  try:
    state = probe_tar_archive_readability(authoritative)
  except TimeoutError:
    return
  if state != READABLE:
    if authoritative == sealed_path:
      store = get_process_archive_members_store()
      if store is not None:
        store.touch_day_skip(keys.day_token)
    return
  clear_archive_day_ingest_skip(keys)
  _INGEST_SKIPPED_CALENDAR_DAYS.pop(keys.day_token, None)
  _LOGGED_ARCHIVE_DAY_INGEST_SKIP.discard(keys.day_token)
  if populate_degraded_is_set(keys):
    store = get_process_archive_members_store()
    if store is not None:
      store.clear_degraded(keys.day_token)
  log_print(
    f"INFO: cleared stale archive_day_ingest_skip day={keys.day_token} "
    f"archive={authoritative} (authoritative archive readable)",
    flush=True,
  )


def _build_populate_source_decision(
  day_token: Any,
  tar_path: str,
  zst_path: str,
  gz_path: str,
  sealed_path: str,
) -> Any:
  """
  Internal helper to build the populate source decision.

  Args:
    day_token (Any): Day token passed to this helper.
    tar_path (str): String for tar path.
    zst_path (str): String for zst path.
    gz_path (str): String for gz path.
    sealed_path (str): String for sealed path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _build_populate_source_decision(
    ...   "2024-01-02",
    ...   "/d/2024-01-02.tar",
    ...   "/d/2024-01-02.tar.zst",
    ...   "/d/2024-01-02.tar.gz",
    ...   None,
    ... )  # doctest: +NORMALIZE_WHITESPACE
    {'day_token': '2024-01-02', 'tar_path': '/d/2024-01-02.tar',
     'zst_path': '/d/2024-01-02.tar.zst', 'gz_path': '/d/2024-01-02.tar.gz',
     'sealed_path': ''}
  """
  return {
    "day_token": day_token,
    "tar_path": tar_path,
    "zst_path": zst_path,
    "gz_path": gz_path,
    "sealed_path": sealed_path or "",
  }


def _populate_members_from_sealed_scan(
  sealed_path: str,
  cache_key: Any,
  tar_path: Any | None = None,
) -> Any:
  """
  Internal helper to populate the members store from sealed scan.

  Args:
    sealed_path (str): String for sealed path.
    cache_key (Any): Cache key passed to this helper.
    tar_path (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Raised when ``_populate_members_from_sealed_scan`` hits a
    ``Exception`` failure path.

  Examples:
    Only populate-pool threads may scan; any other thread is refused:

    >>> sealed = "/nonexistent/2024-01-02.tar.zst"
    >>> try:
    ...   _populate_members_from_sealed_scan(sealed, (sealed, None, None))
    ... except Exception as exc:
    ...   print(type(exc).__name__)
    ...   print(exc)
    ArchiveMembersStoreUnavailableError
    archive members populate scan forbidden for pool_kind=None
  """
  _ensure_populate_scan_allowed()
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
    populate_archive_members,
  )

  keys = build_archive_members_keys(cache_key)
  canonical = cache_key[0] if cache_key else sealed_path
  if tar_path is None:
    tar_path = daily_tar_path_from_compressed(canonical)
  zst_path, gz_path = compressed_sibling_paths(tar_path)

  def _scan_fn(on_member: Any) -> tuple[bool, bool, Any]:
    """
    Feed the day's sealed members to ``on_member``, decompressing only on a miss.

    The sealed member map (T0, keyed by the zst identity, written only after a
    full decode) answers without reading the archive. A miss streams it once
    (T2) and saves the map so the next populate of that file is T0.

    Args:
      on_member (Any): ``on_member(name, size)`` callback, or None.

    Returns:
      tuple[bool, bool, Any]: ``(readable, saw_duplicates, stream_error)``.

    Examples:
      >>> _scan_fn(None)  # doctest: +SKIP
      (True, False, None)
    """
    mapped = sealed_members_lookup(sealed_path, request_rebuild=False)
    if mapped is not None:
      for name, size in mapped.items():
        if on_member is not None:
          on_member(name, size)
      return True, False, None
    before = archive_identity(sealed_path)
    readable, streamed, dups, err = _stream_compressed_archive_members(
      sealed_path,
      on_member,
      archive_threads=False,
      defer_on_member=True,
    )
    if readable and str(sealed_path).endswith(DAILY_ARCHIVE_ZST_SUFFIX):
      write_sealed_member_map(
        sealed_path, dict(streamed), source="rebuild", identity=before
      )
    return readable, dups, err

  members = None
  try:
    members = populate_archive_members(
      keys,
      _scan_fn,
      sealed_path=sealed_path,
      source_decision=_build_populate_source_decision(
        keys.day_token,
        tar_path,
        zst_path,
        gz_path,
        sealed_path,
      ),
    )
  except Exception as exc:
    from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
      ArchiveDayIngestSkipError,
      clear_archive_day_ingest_skip,
    )

    if not isinstance(exc, ArchiveDayIngestSkipError):
      raise
    if tar_path and os.path.isfile(tar_path):
      try:
        tar_ok = verify_tar_archive_readable(tar_path)
      except TimeoutError:
        raise
      if tar_ok:
        log_print(
          f"INFO: populate tar fallback after sealed failure day={keys.day_token} sealed={sealed_path} tar={tar_path} reason={exc.detail}",
          flush=True,
        )
        clear_archive_day_ingest_skip(keys)
        from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
          get_process_archive_members_store,
        )

        store = get_process_archive_members_store()
        if store is not None:
          store.clear_degraded(keys.day_token)
        _INGEST_SKIPPED_CALENDAR_DAYS.pop(keys.day_token, None)
        _LOGGED_ARCHIVE_DAY_INGEST_SKIP.discard(keys.day_token)
        return _populate_members_from_tar_scan(tar_path, cache_key)
    raise
  if members is not None:
    _record_archive_members_populate_source(canonical, "sealed_populated")
    day_token = keys.day_token if keys.day_token != "unknown" else ""
    if day_token:
      log_print(
        f"INFO: populate_source=sealed day={day_token} path={sealed_path}",
        flush=True,
      )
  return members


def _populate_members_from_tar_scan(tar_path: str, cache_key: Any) -> Any:
  """
  Internal helper to populate the members store from tar scan.

  Args:
    tar_path (str): String for tar path.
    cache_key (Any): Cache key passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Raised when ``_populate_members_from_tar_scan`` hits a
    ``Exception`` failure path.

  Examples:
    >>> _populate_members_from_tar_scan("x", None)  # doctest: +SKIP
  """
  _ensure_populate_scan_allowed()
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
    populate_archive_members,
  )

  keys = build_archive_members_keys(cache_key)
  canonical = cache_key[0] if cache_key else tar_path
  zst_path, gz_path = compressed_sibling_paths(tar_path)
  sealed_path = _resolve_sealed_daily_archive_path(canonical)

  def _scan_fn(on_member: Any) -> Any:
    """
    Internal helper to handle scan function.

    Args:
      on_member (Any): On member passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Raises:
      ArchiveMembersStoreUnavailableError: Transient defer during prep or fnctl
      read-lock timeout.
      Exception: Re-raised when open-tar prep raises
      ``ArchiveDayIngestSkipError`` or ``ArchiveMembersStoreUnavailableError``.

    Examples:
      >>> _scan_fn(None)  # doctest: +SKIP
    """
    if not os.path.isfile(tar_path):
      return False, False, None
    saw_duplicates = False
    seen_names = set()
    try:
      try:
        _ensure_open_tar_readable_for_ingest_lookup(
          tar_path,
          caller="populate_tar_scan",
          compressed_canonical=canonical,
        )
      except Exception as prep_exc:
        from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
          ArchiveDayIngestSkipError,
          ArchiveMembersStoreUnavailableError,
        )

        if isinstance(
          prep_exc,
          (ArchiveMembersStoreUnavailableError, ArchiveDayIngestSkipError),
        ):
          raise
        return False, False, prep_exc
      with _populate_tar_file_read_lock_wait(tar_path):
        occurrences, rc, stderr = _run_gnu_tvf_file_members(tar_path)
      if rc != 0:
        return (
          False,
          False,
          RuntimeError(
            f"gnu tar tvf failed path={tar_path} rc={rc} stderr={stderr[:200]}"
          ),
        )
      for name, size in occurrences:
        if name in seen_names:
          saw_duplicates = True
        seen_names.add(name)
        on_member(name, size)
    except Exception as exc:
      from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
        ArchiveMembersStoreUnavailableError,
      )

      if _is_fnctl_read_lock_timeout_error(exc):
        raise ArchiveMembersStoreUnavailableError(
          f"transient fnctl read lock timeout during tar populate path={tar_path}",
        ) from exc
      return False, False, exc
    finally:
      _remove_read_lock_sidecar(tar_path)
    return True, saw_duplicates, None

  try:
    members = populate_archive_members(
      keys,
      _scan_fn,
      sealed_path=None,
      source_decision=_build_populate_source_decision(
        keys.day_token,
        tar_path,
        zst_path,
        gz_path,
        sealed_path,
      ),
      scanning_mutable_tar=True,
    )
  except Exception as exc:
    from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
      ArchiveMembersStoreUnavailableError,
    )

    if not isinstance(exc, ArchiveMembersStoreUnavailableError):
      raise
    if "prefer sealed fallback" not in str(exc):
      raise
    if not (sealed_path and os.path.isfile(sealed_path)):
      raise
    log_print(
      f"INFO: populate sealed fallback after dirty-tar EOF day={keys.day_token} tar={tar_path} sealed={sealed_path}",
      flush=True,
    )
    return _populate_members_from_sealed_scan(
      sealed_path,
      cache_key,
      tar_path=tar_path,
    )
  if members is not None:
    _record_archive_members_populate_source(canonical, "tar_populated")
    day_token = keys.day_token if keys.day_token != "unknown" else ""
    if day_token:
      log_print(
        f"INFO: populate_source=tar day={day_token} path={tar_path}",
        flush=True,
      )
  return members


def execute_archive_members_populate_for_canonical(canonical: Any) -> Any:
  """
  Run store single-flight populate for one daily archive (populate-pool only).

  Args:
    canonical (Any): Canonical passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    ArchiveMembersStoreUnavailableError: Raised when
    ``execute_archive_members_populate_for_canonical`` hits a
    ``ArchiveMembersStoreUnavailableError`` failure path.

  Examples:
    >>> execute_archive_members_populate_for_canonical(None)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
    build_archive_members_keys,
    get_archive_day_ingest_skip,
    lookup_full_members,
    populate_degraded_is_set,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    get_worker_pool_kind,
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  canonical = normalize_daily_compressed_path(canonical)
  kind = get_worker_pool_kind()
  if kind in ("ingest-pool", "archive-pool"):
    raise ArchiveMembersStoreUnavailableError(
      f"execute_archive_members_populate_for_canonical forbidden on {kind} (use request_archive_members_populate_and_wait)",
    )
  token = None
  if kind != "populate-pool":
    token = set_worker_pool_kind("populate-pool")
  try:
    cache_key = _daily_archive_members_cache_key(canonical)
    keys = build_archive_members_keys(cache_key)
    members = lookup_full_members(keys)
    if members is not None:
      _store_daily_archive_members_cache(canonical, members)
      return dict(members)
    tar_path = daily_tar_path_from_compressed(canonical)
    sealed_path = _resolve_sealed_daily_archive_path(canonical)
    zst_path, gz_path = compressed_sibling_paths(tar_path)
    # A4/DE-6: clear a stale skip (and degraded) *before* the degraded
    # short-circuit, which otherwise returned {} forever on a readable day.
    _clear_stale_day_ingest_skip_if_tar_repaired(
      keys,
      tar_path,
      zst_path,
      gz_path,
      sealed_path,
    )
    if populate_degraded_is_set(keys):
      if get_archive_day_ingest_skip(keys) is not None:
        return {}
      from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
        clear_stale_incomplete_archive_members,
      )

      clear_stale_incomplete_archive_members(keys)
    if sealed_path is None and not os.path.isfile(tar_path):
      _store_daily_archive_members_cache(canonical, {})
      return {}
    use_tar, _reason = _populate_should_use_tar_scan(
      tar_path,
      zst_path,
      gz_path,
      sealed_path,
    )
    if use_tar:
      members = _populate_members_from_tar_scan(tar_path, cache_key)
    else:
      if sealed_path is None:
        raise ArchiveMembersStoreUnavailableError(
          f"no sealed archive for populate canonical={canonical}",
        )
      members = _populate_members_from_sealed_scan(
        sealed_path,
        cache_key,
        tar_path=tar_path,
      )
    if members is not None:
      _store_daily_archive_members_cache(canonical, members)
      return dict(members)
    return {}
  finally:
    if token is not None:
      reset_worker_pool_kind(token)


def get_existing_archive_members_for_daily_archive(
  archive_compressed_path: str,
) -> Any:
  """
  File member sizes for a daily ``.tar.zst`` or legacy ``.tar.gz``.

  Prefer a warm members-store map, then single-flight populate. Ingest
  duplicate-check must not N× parallel tar reads. There is no local-scan
  fallback when the store is cold or unavailable.

  Args:
    archive_compressed_path (str): String for archive compressed path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Raised when populate or store lookup fails.

  Examples:
    >>> get_existing_archive_members_for_daily_archive("x")  # doctest: +SKIP
  """
  canonical = normalize_daily_compressed_path(archive_compressed_path)
  if not daily_archive_populate_source_exists(canonical):
    _store_daily_archive_members_cache(canonical, {})
    return {}
  cached = _lookup_daily_archive_members_cache(canonical)
  if cached is not None:
    return cached
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    request_archive_members_populate_and_wait,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    may_run_archive_members_populate_scan,
  )

  if may_run_archive_members_populate_scan():
    return execute_archive_members_populate_for_canonical(canonical)
  return request_archive_members_populate_and_wait(canonical)


def _record_validated_day_hint(
  validated_days_out: Any,
  gz_path: str,
  members: Any,
) -> None:
  """
  Internal helper to handle record validated day hint.

  Args:
    validated_days_out (Any): Validated days out passed to this helper.
    gz_path (str): String for gz path.
    members (Any): Iterable of filesystem paths as strings.

  Returns:
    None

  Examples:
    >>> _record_validated_day_hint(None, "x", None)  # doctest: +SKIP
  """
  if validated_days_out is None or members is None:
    return
  identity = _archive_file_identity(gz_path)
  if identity is None:
    return
  entry = {
    "mtime_ns": identity[0],
    "size": identity[1],
    "ok": True,
    "member_count": len(members),
    "member_byte_sum": sum_member_bytes(members),
  }
  tar_path = daily_tar_path_from_compressed(gz_path)
  try:
    if os.path.isfile(tar_path):
      st = os.stat(tar_path)
      entry["tar_mtime_ns"] = int(st.st_mtime_ns)
      entry["tar_size"] = int(st.st_size)
  except OSError:
    pass
  validated_days_out[normalize_daily_compressed_path(gz_path)] = entry


def classify_removable_raw_paths_for_members(
  stats_paths: Any,
  members: Any,
  *,
  ingest_ready_fn: Any | None = None,
  archive_path: str | None = None,
) -> Any:
  """
  Classify raw paths against a validated member map without deleting.

  Args:
    stats_paths (Any): Iterable of filesystem paths as strings.
    members (Any): Iterable of filesystem paths as strings.
    ingest_ready_fn (Any | None): One of ``Any``, ``None``.
    archive_path (str | None): Archive ``members`` describes (DL-3 prefix
      coverage); None allows equal size only.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> d = tempfile.mkdtemp()
    >>> os.makedirs(os.path.join(d, "c401"))
    >>> paths = []
    >>> for name, size in (("1700000000", 6), ("1700000600", 5), ("17", 1)):
    ...   paths.append(os.path.join(d, "c401", name))
    ...   with open(paths[-1], "w") as f:
    ...     _ = f.write("x" * size)
    >>> members = {"c401/1700000000": 6, "c401/1700000600": 4}
    >>> for path, status, reason in classify_removable_raw_paths_for_members(
    ...   paths, members
    ... ):
    ...   print((os.path.basename(path), status, reason))
    ('1700000000', 'verified', '')
    ('1700000600', 'skipped_size_mismatch', 'size_mismatch')
    ('17', 'skipped_not_in_archive', 'not_in_sealed_archive')
    >>> classify_removable_raw_paths_for_members(
    ...   paths[:1], members, ingest_ready_fn=lambda p: False
    ... )[0][1:]
    ('skipped_not_head_tail_ingested', 'not_head_tail_ingested')
    >>> shutil.rmtree(d)
  """
  results = []
  for stats_path in stats_paths:
    if ingest_ready_fn is not None and not ingest_ready_fn(stats_path):
      results.append(
        (stats_path, "skipped_not_head_tail_ingested", "not_head_tail_ingested")
      )
      continue
    removable = get_verified_files_to_remove(
      [stats_path], members, archive_path=archive_path
    )
    if stats_path in removable:
      results.append((stats_path, "verified", ""))
      continue
    member_name = get_tar_member_name(stats_path)
    if member_name not in members:
      results.append(
        (stats_path, "skipped_not_in_archive", "not_in_sealed_archive")
      )
    else:
      results.append((stats_path, "skipped_size_mismatch", "size_mismatch"))
  return results


def _classify_removable_after_ok(
  stats_paths: Any,
  ok: bool,
  members: Any,
  *,
  ingest_ready_fn: Any | None = None,
  archive_path: str | None = None,
) -> list:
  """Classify raw paths after seal or open-tar validation.

  Empty ``stats_paths`` is a no-op. Failed validation (``ok`` false or
  ``members`` None) marks every path ``skipped_seal_invalid``.

  Args:
    stats_paths (Any): Iterable of raw stats filesystem paths.
    ok (bool): True when the archive member map is usable.
    members (Any): Member name to size map, or None when invalid.
    ingest_ready_fn (Any | None): Optional per-path DB-ready predicate.
    archive_path (str | None): Archive ``members`` describes.

  Returns:
    list: ``(path, status, reason)`` tuples.

  Examples:
    >>> _classify_removable_after_ok([], True, {})
    []
    >>> _classify_removable_after_ok(["/p"], False, None)[0][1]
    'skipped_seal_invalid'
  """
  if not stats_paths:
    return []
  if not ok or members is None:
    return [
      (path, "skipped_seal_invalid", "seal_validation_failed")
      for path in stats_paths
    ]
  return classify_removable_raw_paths_for_members(
    stats_paths,
    members,
    ingest_ready_fn=ingest_ready_fn,
    archive_path=archive_path,
  )


def classify_removable_raw_paths_for_daily_gz(
  gz_path: str,
  stats_paths: Any,
  *,
  ingest_ready_fn: Any | None = None,
  allow_auto_seal: bool = False,
  log_fn: Any = log_print,
  validation_cache: Any | None = None,
  sealed_members: Any | None = None,
) -> Any:
  """
  Classify raw paths for a daily compressed archive without deleting.

  Args:
    gz_path (str): String for gz path.
    stats_paths (Any): Iterable of filesystem paths as strings.
    ingest_ready_fn (Any | None): One of ``Any``, ``None``.
    allow_auto_seal (bool): Boolean flag for allow auto seal.
    log_fn (Any): Callable invoked by this helper.
    validation_cache (Any | None): One of ``Any``, ``None``.
    sealed_members (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> classify_removable_raw_paths_for_daily_gz(0)  # doctest: +SKIP
  """
  if sealed_members is not None:
    ok, members = True, dict(sealed_members)
  else:
    ok, members = validate_sealed_daily_archive_for_raw_removal(
      gz_path,
      log_fn=log_fn,
      validation_cache=validation_cache,
      allow_auto_seal=allow_auto_seal,
    )
  return _classify_removable_after_ok(
    stats_paths,
    ok,
    members,
    ingest_ready_fn=ingest_ready_fn,
    archive_path=gz_path,
  )


def validate_open_tar_for_raw_removal(
  tar_path: str,
  log_fn: Any = log_print,
  *,
  validation_cache: Any | None = None,
) -> Any:
  """
  Validate readable open ``.tar`` and return file member map for pre-seal.

    verify.

  Args:
    tar_path (str): String for tar path.
    log_fn (Any): Callable invoked by this helper.
    validation_cache (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> validate_open_tar_for_raw_removal("x", None, None)  # doctest: +SKIP
  """
  tar_path = os.path.normpath(str(tar_path or ""))
  if not tar_path:
    return False, None
  if not os.path.isfile(tar_path):
    if not ensure_daily_tar_restored_for_append(
      tar_path,
      get_archive_zstd_thread_count(),
      space_gate="finish",
    ):
      if log_fn:
        log_fn(
          f"Skipping open-tar verify: cannot restore tar from sealed: {tar_path}",
          flush=True,
        )
      return False, None
  if not restore_tar_from_sealed_if_unreadable(
    tar_path,
    get_archive_zstd_thread_count(),
    log_fn=log_fn,
  ):
    if log_fn:
      log_fn(
        f"Skipping open-tar verify: uncompressed tar failed check: {tar_path}",
        flush=True,
      )
    return False, None
  members = get_existing_archive_members(tar_path)
  if not members:
    if log_fn:
      log_fn(
        f"Skipping open-tar verify: uncompressed tar has no file members: {tar_path}",
        flush=True,
      )
    return False, None
  return True, dict(members)


def classify_removable_raw_paths_for_open_tar(
  tar_path: str,
  stats_paths: Any,
  *,
  ingest_ready_fn: Any | None = None,
  log_fn: Any = log_print,
  validation_cache: Any | None = None,
  open_tar_members: Any | None = None,
) -> Any:
  """
  Classify raw paths against an open daily ``.tar`` without deleting.

  Args:
    tar_path (str): String for tar path.
    stats_paths (Any): Iterable of filesystem paths as strings.
    ingest_ready_fn (Any | None): One of ``Any``, ``None``.
    log_fn (Any): Callable invoked by this helper.
    validation_cache (Any | None): One of ``Any``, ``None``.
    open_tar_members (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> classify_removable_raw_paths_for_open_tar(0)  # doctest: +SKIP
  """
  if open_tar_members is not None:
    ok, members = True, dict(open_tar_members)
  else:
    ok, members = validate_open_tar_for_raw_removal(
      tar_path,
      log_fn=log_fn,
      validation_cache=validation_cache,
    )
  return _classify_removable_after_ok(
    stats_paths,
    ok,
    members,
    ingest_ready_fn=ingest_ready_fn,
    archive_path=tar_path,
  )


def validate_post_seal_tar_zst_parity(
  tar_path: str,
  log_fn: Any = log_print,
  *,
  validation_cache: Any | None = None,
) -> Any:
  """
  Return True when open ``.tar`` and ``.tar.zst`` member maps match.

  Args:
    tar_path (str): String for tar path.
    log_fn (Any): Callable invoked by this helper.
    validation_cache (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> validate_post_seal_tar_zst_parity("x", None, None)  # doctest: +SKIP
  """
  tar_path = os.path.normpath(str(tar_path or ""))
  zst_path, _gz_path = compressed_sibling_paths(tar_path)
  if not os.path.isfile(zst_path):
    if log_fn:
      log_fn(
        f"janitor: day_close post_seal_verify failed sealed missing: {zst_path}",
        flush=True,
      )
    return False
  ok, _members = validate_sealed_daily_archive_for_raw_removal(
    zst_path,
    log_fn=log_fn,
    validation_cache=validation_cache,
    allow_auto_seal=False,
  )
  if not ok and log_fn:
    log_fn(
      f"janitor: day_close post_seal_verify mismatch tar={tar_path}",
      flush=True,
    )
  return ok


def build_remaining_raw_stats_by_daily_gz(
  archive_data_dir: str,
  host_name_ext: Any,
  tgz_archive_dir: str,
  *,
  maintenance_snapshot: Any | None = None,
  allow_full_snapshot: bool = True,
  log_fn: Any | None = None,
) -> Any:
  """
  Map each daily ``.tar.zst`` to closed raw stats paths still on disk for that.

    day.

  Uses the same discovery and first-timestamp grouping as archival
  (``collect_stats_files_in_range`` + ``build_archive_mapping``). Not filtered
    by
  DB head-ingest readiness: not-yet-ingested closed segments still block
    ``.tar``
  removal (see ``.claude/rules/sync-timedb-db-before-archive-contract.md``).

  Files with no parseable first timestamp are omitted from the mapping and do
    not
  block removal (same as archival bootstrap).

  When ``maintenance_snapshot`` is None and ``allow_full_snapshot`` is False,
  returns ``{}`` instead of building a full-tree maintenance snapshot
    (MainThread
  / handoff hot path must not collect head metadata for the entire archive).

  Args:
    archive_data_dir (str): String for archive data dir.
    host_name_ext (Any): Host name ext passed to this helper.
    tgz_archive_dir (str): String for tgz archive dir.
    maintenance_snapshot (Any | None): One of ``Any``, ``None``.
    allow_full_snapshot (bool): Boolean flag for allow full snapshot.
    log_fn (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> from types import SimpleNamespace
    >>> snap = SimpleNamespace(
    ...   remaining_raw_by_gz={
    ...     "/d/2024-01-02.tar.zst": ["/raw/c401/1704196800"]
    ...   }
    ... )
    >>> build_remaining_raw_stats_by_daily_gz(
    ...   "/raw", "", "/d", maintenance_snapshot=snap
    ... )
    {'/d/2024-01-02.tar.zst': ['/raw/c401/1704196800']}
    >>> build_remaining_raw_stats_by_daily_gz(
    ...   "/raw", "", "/d", allow_full_snapshot=False, log_fn=print
    ... )  # doctest: +NORMALIZE_WHITESPACE
    remaining_raw skip full snapshot (allow_full_snapshot=False; prefer
      day-scoped or published snapshot)
    {}
  """
  if maintenance_snapshot is not None:
    return dict(maintenance_snapshot.remaining_raw_by_gz or {})
  if not allow_full_snapshot:
    if log_fn:
      with janitorial_logging():
        log_fn(
          "remaining_raw skip full snapshot "
          "(allow_full_snapshot=False; prefer day-scoped or published snapshot)",
          flush=True,
        )
    return {}
  from hpcperfstats.dbload.lib.sync_timedb_archive_maint import (
    build_archive_maintenance_snapshot,
  )

  snapshot = build_archive_maintenance_snapshot(
    archive_data_dir,
    host_name_ext,
    tgz_archive_dir,
    build_ready_set=False,
    log_fn=log_fn,
  )
  return snapshot.remaining_raw_by_gz


def _walk_closed_raw_records(
  directory: str,
  startdate: datetime,
  enddate: datetime,
  host_name_ext: str,
) -> list[Any]:
  """
  Walk the whole raw tree once and keep the closed files in a date range.

  Same walk ``collect_stats_files_in_range(..., force_full_scan=True)`` runs
  (fd ``-X`` stat, no mtime window, active segments skipped), returning the
  records so one walk can be split across several days.

  Args:
    directory (str): Archive data directory (raw tree root).
    startdate (datetime): Inclusive range start (day midnight).
    enddate (datetime): Range end (midnight after the last day).
    host_name_ext (str): Host directory suffix filter.

  Returns:
    list[Any]: ``FindStatsRecord`` rows in range, oldest first.

  Examples:
    >>> _walk_closed_raw_records(
    ...   "/nope", datetime(2026, 1, 1), datetime(2026, 1, 2), ""
    ... )
    []
  """
  if not (host_name_ext or "").strip():
    return []
  from hpcperfstats.dbload.lib.sync_timedb_stats_find import (
    discover_stats_records,
  )

  return discover_stats_records(
    directory, startdate, enddate, host_name_ext, mtime_days=None
  )


class _BatchedClosedRawWalk:
  """
  Batch per-day closed-raw requests into one raw-tree walk at a time.

  Every day close that needs a day's closed raw (completeness check, verify,
  tar drop) used to walk the whole raw tree itself under a process lock, so N
  waiting days cost N serial walks (hpcperfstats01 2026-11-02: 1.4M files,
  four slots stuck about 10 hours). Now the first caller walks; callers that
  arrive meanwhile queue, and when the walk ends one of them walks once for
  all of them (the union of their date ranges) and each gets only its own
  day's paths. A request is answered only by a walk that started after it
  was made, so results are never older than the old per-day walk.

  Attributes:
    _cond (threading.Condition): Guards every field below.
    _running (bool): A walk is in progress.
    _pending (dict[int, tuple]): Request id -> (dir, start, end, ext) not yet
      taken by a walk.
    _done (dict[int, Any]): Request id -> paths list, or the exception the
      walk raised; popped by the requester.
    _next_id (int): Next request id.
  """

  def __init__(self) -> None:
    """
    Start with no walk running and no requests.

    Returns:
      None

    Examples:
      >>> _BatchedClosedRawWalk()._running
      False
    """
    self._cond = threading.Condition()
    self._running = False
    self._pending: dict[int, tuple[str, datetime, datetime, str]] = {}
    self._done: dict[int, Any] = {}
    self._next_id = 0

  def collect(
    self,
    directory: str,
    startdate: datetime,
    enddate: datetime,
    host_name_ext: str,
  ) -> list[str]:
    """
    Return closed raw paths in range from a walk that started after this call.

    Args:
      directory (str): Archive data directory.
      startdate (datetime): Day midnight.
      enddate (datetime): Midnight after the day.
      host_name_ext (str): Host directory suffix filter.

    Returns:
      list[str]: Paths, oldest first (same as the per-day collect).

    Raises:
      out: Re-raises the exception (any ``Exception`` subclass, e.g. an fd
        walk ``OSError``) the walk serving this request hit.

    Examples:
      >>> _BatchedClosedRawWalk().collect(
      ...   "/nope", datetime(2026, 1, 1), datetime(2026, 1, 2), ""
      ... )
      []
    """
    with self._cond:
      rid = self._next_id
      self._next_id += 1
      self._pending[rid] = (
        str(directory),
        startdate,
        enddate,
        str(host_name_ext or ""),
      )
      while rid not in self._done and self._running:
        self._cond.wait()
      batch = None
      if rid not in self._done:
        self._running = True
        batch, self._pending = self._pending, {}
    if batch is not None:
      results: dict[int, Any] = {}
      try:
        results = self._walk(batch)
      finally:
        with self._cond:
          for key in batch:
            self._done[key] = results.get(
              key, RuntimeError("closed raw walk aborted")
            )
          self._running = False
          self._cond.notify_all()
    with self._cond:
      out = self._done.pop(rid)
    if isinstance(out, BaseException):
      raise out
    return out

  @staticmethod
  def _walk(batch: dict[int, tuple[str, datetime, datetime, str]]) -> dict:
    """
    Walk once per (directory, suffix) and split the records per request.

    Args:
      batch (dict[int, tuple]): Request id -> (dir, start, end, ext).

    Returns:
      dict: Request id -> paths list, or the exception its walk raised.

    Examples:
      >>> _BatchedClosedRawWalk._walk({})
      {}
    """
    from hpcperfstats.dbload.lib.sync_timedb_stats_find import (
      filter_and_sort_find_records,
    )

    groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    for rid, (directory, _start, _end, ext) in batch.items():
      groups[(directory, ext)].append(rid)
    out: dict[int, Any] = {}
    for (directory, ext), rids in groups.items():
      try:
        records = _walk_closed_raw_records(
          directory,
          min(batch[rid][1] for rid in rids),
          max(batch[rid][2] for rid in rids),
          ext,
        )
        for rid in rids:
          out[rid] = [
            rec.path
            for rec in filter_and_sort_find_records(
              records, ext, batch[rid][1], batch[rid][2]
            )
          ]
      except Exception as exc:
        out.update(dict.fromkeys(rids, exc))
    return out


_DAY_SCOPED_CLOSED_RAW_WALK = _BatchedClosedRawWalk()


def build_day_scoped_closed_raw_by_gz(
  archive_data_dir: str,
  host_name_ext: Any,
  tgz_archive_dir: str,
  tar_path: str,
  *,
  log_fn: Any | None = None,
  maintenance_snapshot: Any | None = None,
  closed_paths_snapshot: Any | None = None,
) -> Any:
  """
  Closed raw for one daily ``.tar`` without full-tree head metadata.

  Uses date-scoped ``collect_stats_files_in_range`` plus filename/mtime
    alignment
  (``stats_path_aligned_to_daily_tar``). Does **not** call
  ``build_archive_maintenance_snapshot`` or read first-timestamp heads.

  When ``maintenance_snapshot`` or ``closed_paths_snapshot`` is provided, filter
  those paths only — forbid a full discover/collect for that day.
  Snapshot-free full collects are process-serialized so concurrent day-close
  workers cannot fan out archive-wide walkers.

  Args:
    archive_data_dir (str): String for archive data dir.
    host_name_ext (Any): Host name ext passed to this helper.
    tgz_archive_dir (str): String for tgz archive dir.
    tar_path (str): String for tar path.
    log_fn (Any | None): One of ``Any``, ``None``.
    maintenance_snapshot (Any | None): One of ``Any``, ``None``.
    closed_paths_snapshot (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> d = tempfile.mkdtemp()
    >>> raw_dir, daily_dir = os.path.join(d, "raw"), os.path.join(d, "daily")
    >>> os.makedirs(os.path.join(raw_dir, "c401"))
    >>> os.makedirs(daily_dir)
    >>> raw = os.path.join(raw_dir, "c401", "1704196800")
    >>> with open(raw, "w") as f:
    ...   _ = f.write("1704196800 c401")
    >>> os.utime(raw, (1704196800, 1704196800))
    >>> tar = os.path.join(daily_dir, "2024-01-02.tar")
    >>> by_gz = build_day_scoped_closed_raw_by_gz(
    ...   raw_dir, "", daily_dir, tar, closed_paths_snapshot=[raw], log_fn=print
    ... )  # doctest: +NORMALIZE_WHITESPACE
    day-scoped closed_raw tar=2024-01-02.tar paths=1
      (no full maintenance snapshot)
    >>> [
    ...   (os.path.basename(k), [os.path.relpath(p, d) for p in v])
    ...   for k, v in by_gz.items()
    ... ]
    [('2024-01-02.tar.zst', ['raw/c401/1704196800'])]
    >>> build_day_scoped_closed_raw_by_gz(raw_dir, "", daily_dir, "/d/notes")
    {}
    >>> shutil.rmtree(d)
  """
  tar_norm = os.path.normpath(str(tar_path or ""))
  day = calendar_date_from_daily_tar_path(tar_norm)
  if not tar_norm or day is None or not archive_data_dir or not tgz_archive_dir:
    return {}
  if maintenance_snapshot is not None:
    closed_paths_snapshot = list(maintenance_snapshot.closed_paths or ())
  if closed_paths_snapshot is not None:
    paths = list(closed_paths_snapshot)
  else:
    # collect_stats_files_in_range expects datetime bounds (not ISO strings).
    # Inclusive calendar day: end must be past midnight so noon segments match
    # ``ts > enddate`` filter (same as single-day ingest windows).
    day_start = datetime(day.year, day.month, day.day)
    day_end = day_start + timedelta(days=1)
    paths = _DAY_SCOPED_CLOSED_RAW_WALK.collect(
      archive_data_dir, day_start, day_end, host_name_ext
    )
  aligned = []
  for path in paths or ():
    if not path or not os.path.isfile(path):
      continue
    if stats_file_is_active_segment(path):
      continue
    if not stats_path_aligned_to_daily_tar(
      path,
      tar_norm,
      tgz_archive_dir=tgz_archive_dir,
    ):
      continue
    aligned.append(path)
  if not aligned:
    return {}
  zst_path, _gz_path = compressed_sibling_paths(tar_norm)
  if log_fn:
    with janitorial_logging():
      log_fn(
        f"day-scoped closed_raw tar={os.path.basename(tar_norm)} paths={len(aligned)} (no full maintenance snapshot)",
        flush=True,
      )
  return {zst_path: aligned}


def build_remaining_raw_for_daily_tar(
  archive_data_dir: str,
  host_name_ext: Any,
  tgz_archive_dir: str,
  tar_path: str,
  *,
  maintenance_snapshot: Any | None = None,
  allow_full_snapshot: bool = True,
  log_fn: Any | None = None,
) -> Any:
  """
  Day-scoped ``remaining_raw_by_gz`` for one daily ``.tar`` path.

  Prefer ``maintenance_snapshot``. When absent and ``allow_full_snapshot`` is
  False (MainThread handoff/exclude), use ``build_day_scoped_closed_raw_by_gz``
  instead of a full-tree ``build_archive_maintenance_snapshot``.

  Args:
    archive_data_dir (str): String for archive data dir.
    host_name_ext (Any): Host name ext passed to this helper.
    tgz_archive_dir (str): String for tgz archive dir.
    tar_path (str): String for tar path.
    maintenance_snapshot (Any | None): One of ``Any``, ``None``.
    allow_full_snapshot (bool): Boolean flag for allow full snapshot.
    log_fn (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    The published snapshot is filtered to this tar's calendar day:

    >>> from types import SimpleNamespace
    >>> d = tempfile.mkdtemp()
    >>> raw_dir, daily_dir = os.path.join(d, "raw"), os.path.join(d, "daily")
    >>> os.makedirs(os.path.join(raw_dir, "c401"))
    >>> raw = os.path.join(raw_dir, "c401", "1704196800")
    >>> with open(raw, "w") as f:
    ...   _ = f.write("1704196800 c401")
    >>> os.utime(raw, (1704196800, 1704196800))
    >>> tar = os.path.join(daily_dir, "2024-01-02.tar")
    >>> other = os.path.join(daily_dir, "2024-01-03.tar.zst")
    >>> snap = SimpleNamespace(
    ...   remaining_raw_by_gz={tar + ".zst": [raw], other: [raw]}
    ... )
    >>> by_gz = build_remaining_raw_for_daily_tar(
    ...   raw_dir, "", daily_dir, tar, maintenance_snapshot=snap
    ... )
    >>> [(os.path.basename(k), len(v)) for k, v in by_gz.items()]
    [('2024-01-02.tar.zst', 1)]
    >>> shutil.rmtree(d)
  """
  tar_norm = os.path.normpath(tar_path)
  if maintenance_snapshot is not None:
    full = build_remaining_raw_stats_by_daily_gz(
      archive_data_dir,
      host_name_ext,
      tgz_archive_dir,
      maintenance_snapshot=maintenance_snapshot,
      allow_full_snapshot=False,
      log_fn=log_fn,
    )
    scoped = {}
    for gz_key, paths in (full or {}).items():
      if not paths:
        continue
      if os.path.normpath(daily_tar_path_from_compressed(gz_key)) == tar_norm:
        scoped[gz_key] = paths
    filtered = filter_remaining_raw_aligned_to_tar(
      scoped,
      tar_norm,
      tgz_archive_dir=tgz_archive_dir,
    )
    if filtered or allow_full_snapshot:
      return filtered
    # Snapshot published but this tar has no remaining entries: day-scoped
    # refresh so unmanifested closed raw is not silently omitted (R2).
    return build_day_scoped_closed_raw_by_gz(
      archive_data_dir,
      host_name_ext,
      tgz_archive_dir,
      tar_norm,
      log_fn=log_fn,
    )
  if not allow_full_snapshot:
    return build_day_scoped_closed_raw_by_gz(
      archive_data_dir,
      host_name_ext,
      tgz_archive_dir,
      tar_norm,
      log_fn=log_fn,
    )
  full = build_remaining_raw_stats_by_daily_gz(
    archive_data_dir,
    host_name_ext,
    tgz_archive_dir,
    maintenance_snapshot=None,
    allow_full_snapshot=True,
    log_fn=log_fn,
  )
  scoped = {}
  for gz_key, paths in (full or {}).items():
    if not paths:
      continue
    if os.path.normpath(daily_tar_path_from_compressed(gz_key)) == tar_norm:
      scoped[gz_key] = paths
  return scoped


def remaining_raw_by_gz_has_paths_on_disk(
  remaining_by_gz: Any,
  gz_path: Any | None = None,
) -> Any:
  """
  True if ``remaining_by_gz`` lists at least one raw stats path that exists on.

    disk.

  When ``gz_path`` is set, only paths mapped to that daily compressed archive
    are
  considered. Ghost mapping entries (listed but already deleted) return False.

  Args:
    remaining_by_gz (Any): Remaining by gz passed to this helper.
    gz_path (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> remaining_raw_by_gz_has_paths_on_disk(None, None)  # doctest: +SKIP
  """
  if not remaining_by_gz:
    return False
  if gz_path is not None:
    key = normalize_daily_compressed_path(gz_path)
    paths = remaining_by_gz.get(key) or ()
    return any(os.path.isfile(path) for path in paths)
  for paths in remaining_by_gz.values():
    if any(os.path.isfile(path) for path in (paths or ())):
      return True
  return False


def remove_verified_uncompressed_daily_tars(
  daily_archive_dir: str,
  *,
  log_fn: Any = log_print,
  remaining_raw_by_gz: Any | None = None,
  force_remove_uncompressed_tar: bool = False,
  validation_cache: Any | None = None,
  validated_days_out: Any | None = None,
  skip_daily_tar_paths: Any | None = None,
  only_daily_tar_paths: Any | None = None,
) -> None:
  """
  Remove ``YYYY-MM-DD.tar`` only after tar/tar.gz verification succeeds.

  Called by day close after raw removal. Skips a day when ``remaining_raw_by_gz`` still lists closed raw stats
    for
  that calendar day (filesystem gate; not the DB head-ingest gate), unless
  ``force_remove_uncompressed_tar`` is true (startup maintenance only).

  When ``archive_keep_uncompressed_tar`` is false, ``atomic_seal_tar_to_zst``
    may
  also unlink the ``.tar`` after sealing when no raw stats remain for that day.

  Args:
    daily_archive_dir (str): String for daily archive dir.
    log_fn (Any): Callable invoked by this helper.
    remaining_raw_by_gz (Any | None): One of ``Any``, ``None``.
    force_remove_uncompressed_tar (bool): Whether to enable force remove
    uncompressed tar.
    validation_cache (Any | None): One of ``Any``, ``None``.
    validated_days_out (Any | None): One of ``Any``, ``None``.
    skip_daily_tar_paths (Any | None): One of ``Any``, ``None``.
    only_daily_tar_paths (Any | None): One of ``Any``, ``None``.

  Returns:
    None

  Examples:
    >>> remove_verified_uncompressed_daily_tars(0)  # doctest: +SKIP
  """
  if not daily_archive_dir or not os.path.isdir(daily_archive_dir):
    return
  _log = lambda msg: log_fn(msg, flush=True) if log_fn else None
  if validation_cache is None:
    validation_cache = {"hits": 0, "misses": 0}
  validation_targets = []
  tar_by_gz = {}
  identity_by_tar = {}
  for tar_path in sorted(iter_daily_tar_paths(daily_archive_dir)):
    if not daily_tar_path_in_maintenance_scope(
      tar_path,
      skip_daily_tar_paths=skip_daily_tar_paths,
      only_daily_tar_paths=only_daily_tar_paths,
    ):
      continue
    zst_path, _gz_path = compressed_sibling_paths(tar_path)
    if not os.path.isfile(tar_path):
      continue
    sealed_path = (
      zst_path
      if os.path.isfile(zst_path)
      else (_gz_path if os.path.isfile(_gz_path) else zst_path)
    )
    if os.path.exists(journal_path(tar_path)):
      # Undo a killed append first, or its rollback under the drop's lock
      # would change the tar that was validated.
      try:
        with file_write_lock(tar_path):
          recover_interrupted_append(tar_path, log_fn=log_fn)
      except (OSError, TimeoutError) as exc:
        _log(f"Could not recover the append journal of {tar_path}: {exc}")
        continue
    validation_targets.append(sealed_path)
    tar_by_gz[sealed_path] = tar_path
    identity_by_tar[tar_path] = archive_identity(tar_path)

  workers = (
    _get_archive_validation_worker_count(len(validation_targets))
    if validation_targets
    else 1
  )
  validation_started = time.time()
  success_count = 0
  failed_count = 0

  # The day-close seal stages seal (under a seal slot); tar drop only checks.
  for gz_path, ok, members in _iter_archive_validation_results_stream(
    validation_targets,
    log_fn=log_fn,
    validation_cache=validation_cache if workers <= 1 else None,
    allow_auto_seal=False,
  ):
    if workers > 1:
      validation_cache["misses"] = int(validation_cache.get("misses", 0)) + 1
    if not ok or members is None:
      failed_count += 1
      continue
    success_count += 1
    _record_validated_day_hint(validated_days_out, gz_path, members)
    tar_path = tar_by_gz[gz_path]
    if (
      not force_remove_uncompressed_tar
      and remaining_raw_by_gz_has_paths_on_disk(remaining_raw_by_gz, gz_path)
    ):
      _log(
        f"Skipping removal of verified uncompressed tar (raw stats still present for day): {tar_path}",
      )
      continue
    try:
      with file_write_lock(tar_path):
        recover_interrupted_append(tar_path, log_fn=log_fn)
        # DL-4: a member appended since the validation is in no zst.
        if archive_identity(tar_path) != identity_by_tar[tar_path]:
          _log(
            "Skipping removal of verified uncompressed tar (changed since "
            f"its validation): {tar_path}"
          )
          continue
        if os.path.isfile(tar_path):
          os.remove(tar_path)
      _log(f"Maintenance removed verified uncompressed tar: {tar_path}")
    except OSError as exc:
      _log(f"Could not remove verified tar {tar_path}: {exc}")
  _log_archive_validation_summary(
    log_fn=log_fn,
    validation_targets_count=len(validation_targets),
    workers=workers,
    success_count=success_count,
    failed_count=failed_count,
    validation_started=validation_started,
    validation_cache=validation_cache,
  )


@dataclass(frozen=True)
class ReconcileResult:
  """
  Outcome of ``reconcile_open_tar_with_sealed_zst``.

  Attributes:
    success (bool): Whether reconcile completed without fatal skip.
    action (str): Classifier action taken or attempted.
    reason (str): Diagnostic reason string.
    sealed (bool): Whether a seal step ran or was already valid.
    tar_removed (bool): Whether the open tar was removed when gated.
    expected_members (dict[str, int] | None): Member key -> size of the
      union a merge produced, for the seal's pass 2, set only on the
      deferred-seal return; None otherwise.
  """

  success: bool
  action: str
  reason: str
  sealed: bool = False
  tar_removed: bool = False
  expected_members: dict[str, int] | None = None


def _gnu_tvf_file_member_map_despite_fail(tar_path: str) -> dict[str, int]:
  """
  Parse file member sizes from ``tar tvf`` stdout even when GNU tar exits non-zero.

  Used for truncated daily tars where ``tar tf``/``tvf`` lists complete members
  then fails with ``Unexpected EOF in archive``.

  Args:
    tar_path (str): Path to daily ``.tar``.

  Returns:
    dict[str, int]: Member name to byte size (largest when duplicated).

  Examples:
    >>> _gnu_tvf_file_member_map_despite_fail("/missing.tar")  # doctest: +SKIP
  """
  if not os.path.isfile(tar_path):
    return {}
  occurrences, _rc, _stderr = _run_gnu_tvf_file_members(tar_path)
  by_name: dict[str, list[int]] = defaultdict(list)
  for name, size in occurrences:
    by_name[name].append(size)
  member_map = {name: max(sizes) for name, sizes in by_name.items()}
  if member_map:
    return member_map
  return _gnu_tf_file_member_map_despite_fail(tar_path)


def _gnu_tf_file_member_map_despite_fail(tar_path: str) -> dict[str, int]:
  """
  Parse file member names from ``tar tf`` stdout when ``tvf`` parsing fails.

  Byte sizes are unknown (``0``); callers use key counts for extract checks.

  Args:
    tar_path (str): Path to daily ``.tar``.

  Returns:
    dict[str, int]: Member key to ``0`` placeholder size.

  Examples:
    >>> _gnu_tf_file_member_map_despite_fail("/missing.tar")  # doctest: +SKIP
  """
  if not os.path.isfile(tar_path):
    return {}
  tar_bin = _tar_list_executable()
  result = subprocess.run(
    [tar_bin, "tf", tar_path],
    capture_output=True,
    text=True,
    check=False,
  )
  members: dict[str, int] = {}
  for raw_line in (result.stdout or "").splitlines():
    name = str(raw_line or "").strip()
    if not name or name.startswith("tar:"):
      continue
    members[get_tar_member_name(name)] = 0
  return members


def _dir_tree_file_byte_sum(root_dir: str) -> tuple[int, int]:
  """
  Return ``(file_count, byte_sum)`` under ``root_dir``.

  Args:
    root_dir (str): Directory tree root.

  Returns:
    tuple[int, int]: File count and total byte size.

  Examples:
    >>> _dir_tree_file_byte_sum("/missing")  # doctest: +SKIP
  """
  count = 0
  total = 0
  for dirpath, _dirs, filenames in os.walk(root_dir):
    for filename in filenames:
      count += 1
      with contextlib.suppress(OSError):
        total += int(os.path.getsize(os.path.join(dirpath, filename)))
  return count, total


def _repair_extract_recreate_required_free_bytes(
  tar_size: int,
  expected_members: dict[str, int],
) -> int:
  """
  Estimate free bytes required for extract + recreate repair.

  Args:
    tar_size (int): Current ``.tar`` byte size on disk.
    expected_members (dict[str, int]): GNU-listed member map.

  Returns:
    int: Required free bytes on the tar filesystem.

  Examples:
    Payload (50) + tar size (100) + 128 MiB headroom; an empty member map
    counts the tar size as the payload:

    >>> _repair_extract_recreate_required_free_bytes(100, {"a": 50})
    134217878
    >>> _repair_extract_recreate_required_free_bytes(100, {})
    134217928
  """
  payload = sum(int(v) for v in (expected_members or {}).values())
  if payload <= 0:
    payload = max(0, int(tar_size))
  return payload + max(0, int(tar_size)) + (128 << 20)


def tar_members_recoverable_via_partial_gnu_listing(tar_path: str) -> bool:
  """
  Return True when GNU ``tar tvf``/``tf`` listed file members before a failed scan.

  Args:
    tar_path (str): Path to daily ``.tar``.

  Returns:
    bool: True for EOF-truncated archives with intact member headers.

  Examples:
    A tar cut inside its second member's data still lists both headers:

    >>> import io
    >>> d = tempfile.mkdtemp()
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> with tarfile.open(tar, "w") as tf:
    ...   for name, size in (("c401/1700000000", 6), ("c401/1700000600", 5000)):
    ...     info = tarfile.TarInfo(name)
    ...     info.size = size
    ...     tf.addfile(info, io.BytesIO(b"x" * size))
    >>> os.truncate(tar, 1024 + 512 + 100)
    >>> tar_members_recoverable_via_partial_gnu_listing(tar)
    True
    >>> tar_members_recoverable_via_partial_gnu_listing(tar + ".missing")
    False
    >>> shutil.rmtree(d)
  """
  if not os.path.isfile(tar_path):
    return False
  return bool(_gnu_tvf_file_member_map_despite_fail(tar_path))


def tar_members_recoverable_via_tarfile(tar_path: str) -> bool:
  """
  Return True when ``tarfile`` can read every file member despite GNU scan fail.

  Args:
    tar_path (str): Path to daily ``.tar``.

  Returns:
    bool: True when all file members extract successfully.

  Examples:
    >>> tar_members_recoverable_via_tarfile("/missing.tar")  # doctest: +SKIP
  """
  if not os.path.isfile(tar_path):
    return False
  try:
    with tarfile.open(tar_path, "r") as tf:
      for member in _iter_tar_members(tf):
        if not member.isfile():
          continue
        fobj = tf.extractfile(member)
        if fobj is None:
          return False
        try:
          while fobj.read(65536):
            pass
        finally:
          fobj.close()
    return True
  except tarfile.TarError, OSError, EOFError:
    return False


def tar_members_recoverable_despite_gnu_tf_fail(tar_path: str) -> bool:
  """
  Return True when a daily tar can be repaired despite GNU ``tar tf`` failure.

  Callers must only invoke this after ``verify_tar_archive_readable`` failed.

  Args:
    tar_path (str): Path to daily ``.tar``.

  Returns:
    bool: True when partial GNU listing or tarfile proves recoverability.

  Examples:
    >>> import io
    >>> d = tempfile.mkdtemp()
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> with tarfile.open(tar, "w") as tf:
    ...   info = tarfile.TarInfo("c401/1700000000")
    ...   info.size = 5000
    ...   tf.addfile(info, io.BytesIO(b"x" * 5000))
    >>> os.truncate(tar, 512 + 100)
    >>> tar_members_recoverable_despite_gnu_tf_fail(tar)
    True
    >>> with open(tar, "wb") as f:
    ...   _ = f.write(bytes(10))
    >>> tar_members_recoverable_despite_gnu_tf_fail(tar)
    False
    >>> shutil.rmtree(d)
  """
  return tar_members_recoverable_via_partial_gnu_listing(
    tar_path
  ) or tar_members_recoverable_via_tarfile(tar_path)


def _log_truncated_tar_recoverability(
  tar_path: str,
  *,
  log_fn: Any = log_print,
) -> None:
  """
  Log why a truncated daily tar was classified unrecoverable.

  Args:
    tar_path (str): Daily ``.tar`` path.
    log_fn (Any): Logger callable; no-op when ``None``.

  Returns:
    None

  Examples:
    >>> _log_truncated_tar_recoverability(
    ...   "/no.tar", log_fn=None
    ... )  # doctest: +SKIP
  """
  if not log_fn:
    return
  gnu_map = _gnu_tvf_file_member_map_despite_fail(tar_path)
  tf_map = _gnu_tf_file_member_map_despite_fail(tar_path)
  tarfile_ok = tar_members_recoverable_via_tarfile(tar_path)
  try:
    tar_size = int(os.path.getsize(tar_path))
  except OSError:
    tar_size = -1
  log_fn(
    f"WARNING: tar_unrecoverable tar={tar_path} size={tar_size} gnu_members={len(gnu_map)} tf_members={len(tf_map)} tarfile_ok={tarfile_ok}",
    flush=True,
  )


def _rewrite_daily_tar_largest_member_wins(
  tar_path: str,
  tmp_path: str,
  *,
  tgz_archive_dir: str,
  yield_phase: str,
  skip_without_duplicates: bool = False,
) -> bool:
  """
  Rewrite ``tar_path`` to ``tmp_path`` keeping largest file member per name.

  The first pass reads headers only. With ``skip_without_duplicates`` a tar
  in which no file name repeats is not copied: day-close dedupe used to copy
  every multi-hundred-GB open tar under its write lock for hours with nothing
  to drop (hpcperfstats02 2026-11-05). The truncated-tar repair still needs
  the copy and leaves the flag off.

  Args:
    tar_path (str): Source daily tar.
    tmp_path (str): Destination temp tar path.
    tgz_archive_dir (str): Daily archive directory for yield checks.
    yield_phase (str): Cooperative yield phase label.
    skip_without_duplicates (bool): Return False without writing
      ``tmp_path`` when no file member name appears twice.

  Returns:
    bool: True when ``tmp_path`` was written; False only when
    ``skip_without_duplicates`` found no duplicate name.

  Raises:
    DayCloseYieldError: When day-close cooperative yield is requested.
    OSError: ``ENOSPC`` when ``archive_space_admit`` refuses the copy
      (space pressure, or the copy would break the hard reserve).

  Examples:
    >>> _rewrite_daily_tar_largest_member_wins("x", "y")  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
    check_day_close_yield_or_continue,
    day_close_yield_requested,
  )

  file_keep: dict[str, tuple[int, int]] = {}
  file_n = 0
  last_yield_poll = time.monotonic()
  with tarfile.open(tar_path, "r") as tin:
    for idx, member in enumerate(_iter_tar_members(tin)):
      last_yield_poll, _ = check_day_close_yield_or_continue(
        tar_path,
        last_poll_monotonic=last_yield_poll,
        tgz_archive_dir=tgz_archive_dir,
        phase=yield_phase,
      )
      if not member.isfile():
        continue
      file_n += 1
      name = get_tar_member_name(member.name)
      prev = file_keep.get(name)
      if prev is None or choose_largest_member(
        MemberCopy(prev[0], 0.0, "", "tar", prev[1], ""),
        MemberCopy(member.size, 0.0, "", "tar", idx, ""),
      ):
        file_keep[name] = (member.size, idx)
  if skip_without_duplicates and file_n == len(file_keep):
    return False
  # The rewrite is a full second copy of the tar (A16; refused under space
  # pressure): callers treat the OSError as a failed rewrite, tar unchanged.
  with archive_space_reserved(
    tar_path, os.path.getsize(tar_path), op="dedupe", grow_path=tmp_path
  ) as admitted:
    if not admitted:
      raise OSError(errno.ENOSPC, "dedupe rewrite space denied", tar_path)
    with tarfile.open(tar_path, "r") as tin:
      with tarfile.open(tmp_path, "w") as tout:
        for idx, member in enumerate(_iter_tar_members(tin)):
          last_yield_poll, _ = check_day_close_yield_or_continue(
            tar_path,
            last_poll_monotonic=last_yield_poll,
            tgz_archive_dir=tgz_archive_dir,
            phase=yield_phase,
          )
          if member.isfile():
            keep = file_keep.get(get_tar_member_name(member.name))
            if keep is None or keep[1] != idx:
              continue
            fobj = tin.extractfile(member)
            if fobj is None:
              continue
            try:
              tout.addfile(member, fobj)
            finally:
              fobj.close()
            continue
          tout.addfile(member)
    requested, reason = day_close_yield_requested(
      tar_path,
      tgz_archive_dir=tgz_archive_dir,
      phase=yield_phase,
    )
    if requested:
      raise DayCloseYieldError(tar_path, phase=yield_phase, reason=reason)
    return True


def _repair_truncated_daily_tar_via_extract_recreate(
  tar_path: str,
  expected_members: dict[str, int],
  *,
  log_fn: Any = log_print,
) -> bool:
  """
  Rewrite a truncated daily tar via GNU extract + ``--posix`` recreate.

  The recreate keeps the stored names (full path without the leading
  ``/``, as the clone append writes them), never ``./`` names.

  Args:
    tar_path (str): Daily ``.tar`` path to repair in place.
    expected_members (dict[str, int]): File members GNU ``tvf`` listed pre-EOF.
    log_fn (Any): Logger callable.

  Returns:
    bool: True when recreate + ``tar tf`` verify succeeded.

  Examples:
    >>> _repair_truncated_daily_tar_via_extract_recreate(
    ...   "/no.tar", {}
    ... )  # doctest: +SKIP
  """
  tar_path = os.path.abspath(str(tar_path or ""))
  if not expected_members:
    return False
  tar_size = os.path.getsize(tar_path)
  required_free = _repair_extract_recreate_required_free_bytes(
    tar_size,
    expected_members,
  )
  with archive_space_reserved(
    tar_path, required_free, op="repair_extract_recreate", log_fn=log_fn
  ) as admitted:
    if not admitted:
      return False
    tar_bin = shutil.which("tar") or "/bin/tar"
    parent = os.path.dirname(tar_path) or "."
    work_root = tempfile.mkdtemp(prefix="hps_tar_repair_", dir=parent)
    extract_dir = os.path.join(work_root, "extract")
    new_tar = os.path.join(work_root, "new.tar")
    os.makedirs(extract_dir, exist_ok=True)
    try:
      extract = subprocess.run(
        [tar_bin, "-xf", tar_path, "-C", extract_dir],
        capture_output=True,
        text=True,
        check=False,
      )
      extracted_count, extracted_bytes = _dir_tree_file_byte_sum(extract_dir)
      expected_count = len(expected_members)
      expected_bytes = sum(int(v) for v in expected_members.values())
      extract_ok = extracted_count >= expected_count
      if expected_bytes > 0:
        extract_ok = extract_ok and extracted_bytes >= int(
          expected_bytes * 0.98
        )
      stderr_text = (extract.stderr or "").strip()
      if not extract_ok and "Unexpected EOF" in stderr_text:
        extract_ok = extracted_count >= expected_count
      if not extract_ok:
        if log_fn:
          log_fn(
            f"WARNING: repair_fail phase=extract tar={tar_path} rc={extract.returncode} extracted={extracted_count} bytes={extracted_bytes} expected_count={expected_count} expected_bytes={expected_bytes} stderr={stderr_text[:200]}",
            flush=True,
          )
        return False
      # Name the top-level entries, not ".": "." stores every member as
      # "./hpcperfstats/...", a second spelling of the clone-append names.
      recreate = subprocess.run(
        [
          tar_bin,
          "--posix",
          "-cf",
          new_tar,
          "-C",
          extract_dir,
          "--",
          *sorted(os.listdir(extract_dir)),
        ],
        capture_output=True,
        text=True,
        check=False,
      )
      if recreate.returncode != 0 or not os.path.isfile(new_tar):
        if log_fn:
          log_fn(
            f"WARNING: repair_fail phase=recreate tar={tar_path} rc={recreate.returncode} stderr={(recreate.stderr or '').strip()[:200]}",
            flush=True,
          )
        return False
      if not verify_tar_archive_readable(new_tar):
        return False
      os.replace(new_tar, tar_path)
      if log_fn:
        log_fn(
          f"Repaired truncated daily tar via extract+recreate: {tar_path}",
          flush=True,
        )
      return True
    except (OSError, subprocess.SubprocessError, TimeoutError) as exc:
      if log_fn:
        log_fn(f"WARNING: repair_fail tar={tar_path} exc={exc}", flush=True)
      return False
    finally:
      with contextlib.suppress(OSError):
        shutil.rmtree(work_root, ignore_errors=True)


@dataclass(frozen=True)
class OpenDailyTarEnsureResult:
  """
  Outcome of ``ensure_open_daily_tar_readable``.

  Attributes:
    readable (bool): GNU verify passes on the open daily tar.
    transient (bool): Caller should defer (restore lease, lock timeout).
    transient_reason (str): Diagnostic when ``transient`` is true.
  """

  readable: bool
  transient: bool = False
  transient_reason: str = ""


def _log_daily_tar_repair_outcome(
  log_fn: Any,
  *,
  caller: str,
  day_token: str,
  outcome: str,
) -> None:
  """
  Log one ``daily_tar_repair`` line per repair attempt.

  Args:
    log_fn (Any): Logger callable.
    caller (str): Label for ``daily_tar_repair`` logs (for example
      ``ingest_membership``).
    day_token (str): Calendar day ``YYYY-MM-DD``.
    outcome (str): ``ok``, ``restore_deferred``, or ``repair_failed``.

  Returns:
    None

  Examples:
    >>> _log_daily_tar_repair_outcome(
    ...   None, caller="t", day_token="d", outcome="ok"
    ... )
  """
  if not log_fn:
    return
  log_fn(
    f"INFO: daily_tar_repair caller={caller} day={day_token} outcome={outcome}",
    flush=True,
  )


def ensure_open_daily_tar_readable(
  tar_path: str,
  *,
  caller: str,
  yield_phase: str = "tar_repair",
  log_fn: Any = log_print,
  zstd_threads: Any | None = None,
  wait_for_restore_owner: bool = True,
  require_recoverable_before_repair: bool = False,
  defer_repair_while_append_inflight: bool = False,
) -> OpenDailyTarEnsureResult:
  """
  Make open ``YYYY-MM-DD.tar`` GNU-readable via restore, in-place repair, or backup.

  Append, reconcile, ingest membership, and populate tar scan use this helper.

  Args:
    tar_path (str): Path to daily ``.tar``.
    caller (str): Label for ``daily_tar_repair`` logs.
    yield_phase (str): Cooperative yield phase for in-place repair.
    log_fn (Any): Logger callable.
    zstd_threads (Any | None): Zstd threads for sealed restore.
    wait_for_restore_owner (bool): Wait on foreign restore lease when true.
    require_recoverable_before_repair (bool): Skip repair when unrecoverable.
    defer_repair_while_append_inflight (bool): Return the transient
      ``append_inflight`` instead of salvaging, repairing or restoring an
      unreadable tar while the day's append is in flight (ingest callers).

  Returns:
    OpenDailyTarEnsureResult: Readable flag and transient defer metadata.

  Raises:
    DayCloseYieldError: From in-place repair on day-close paths.

  Examples:
    >>> ensure_open_daily_tar_readable(
    ...   "/no.tar", caller="test"
    ... )  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp

  tar_norm = os.path.normpath(str(tar_path or ""))
  day_token = str(calendar_date_from_daily_tar_path(tar_norm) or "?")
  threads = (
    zstd_threads if zstd_threads is not None else cfg.get_archive_zstd_threads()
  )
  zst_path, gz_path = compressed_sibling_paths(tar_norm)
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    archive_append_inflight_for_day,
    daily_tar_restore_in_progress_for_day,
  )

  if day_token not in (
    "",
    "?",
    "unknown",
  ) and daily_tar_restore_in_progress_for_day(day_token):
    _log_daily_tar_repair_outcome(
      log_fn,
      caller=caller,
      day_token=day_token,
      outcome="restore_deferred",
    )
    return OpenDailyTarEnsureResult(
      readable=False,
      transient=True,
      transient_reason="restore_in_progress",
    )

  if not os.path.isfile(tar_norm):
    sealed_exists = os.path.isfile(zst_path) or os.path.isfile(gz_path)
    restored = not sealed_exists or ensure_daily_tar_restored_for_append(
      tar_norm,
      threads,
      wait_for_other_owner=wait_for_restore_owner,
      space_gate="finish",
    )
    if restored is sp.SPACE_DENIED:
      return OpenDailyTarEnsureResult(
        readable=False, transient=True, transient_reason=sp.SPACE_DEFER_REASON
      )
    if not restored:
      _log_daily_tar_repair_outcome(
        log_fn,
        caller=caller,
        day_token=day_token,
        outcome="repair_failed",
      )
      return OpenDailyTarEnsureResult(readable=False)
    if not os.path.isfile(tar_norm):
      return OpenDailyTarEnsureResult(readable=False)

  try:
    state = probe_tar_archive_readability(tar_norm)
    if state == READABLE:
      _log_daily_tar_repair_outcome(
        log_fn,
        caller=caller,
        day_token=day_token,
        outcome="ok",
      )
      return OpenDailyTarEnsureResult(readable=True)
    if state == TRANSIENT:
      _log_daily_tar_repair_outcome(
        log_fn,
        caller=caller,
        day_token=day_token,
        outcome="probe_transient",
      )
      return OpenDailyTarEnsureResult(
        readable=False,
        transient=True,
        transient_reason="tar_probe_transient",
      )
  except TimeoutError:
    return OpenDailyTarEnsureResult(
      readable=False,
      transient=True,
      transient_reason="tar_verify_timeout",
    )
  # The append writes this tar now and repairs it itself first.
  if defer_repair_while_append_inflight and archive_append_inflight_for_day(
    day_token
  ):
    return OpenDailyTarEnsureResult(
      readable=False, transient=True, transient_reason="append_inflight"
    )
  # Salvage, in-place repair and sealed restore all write a second copy:
  # under space pressure the corrupt tar waits, untouched, for 2X free.
  if sp.under_pressure(tar_norm):
    sp.log_deny("repair", tar_norm, sp._size(tar_norm), reason="space_pressure")
    return OpenDailyTarEnsureResult(
      readable=False, transient=True, transient_reason=sp.SPACE_DEFER_REASON
    )
  if log_fn and caller.startswith("append"):
    log_fn(
      f"Daily tar unreadable before append; attempting salvage, in-place repair then sealed restore: {tar_norm}",
      flush=True,
    )
  salvaged = _salvage_open_tar_for_ensure(tar_norm, threads, log_fn=log_fn)
  if salvaged is not None:
    _log_daily_tar_repair_outcome(
      log_fn,
      caller=caller,
      day_token=day_token,
      outcome="salvaged"
      if salvaged.readable
      else (salvaged.transient_reason or "salvage_failed"),
    )
    return salvaged
  if require_recoverable_before_repair and (
    not tar_members_recoverable_despite_gnu_tf_fail(tar_norm)
  ):
    _log_truncated_tar_recoverability(tar_norm, log_fn=log_fn)
    _log_daily_tar_repair_outcome(
      log_fn,
      caller=caller,
      day_token=day_token,
      outcome="repair_failed",
    )
    return OpenDailyTarEnsureResult(readable=False)

  repaired = repair_truncated_daily_tar_in_place(
    tar_norm,
    log_fn=log_fn,
    tgz_archive_dir=os.path.dirname(tar_norm),
    yield_phase=yield_phase,
  )
  readable = bool(repaired) and verify_tar_archive_readable(tar_norm)
  if not readable:
    restored = replace_corrupt_tar_from_compressed_backup(
      tar_norm,
      zst_path,
      gz_path,
      threads,
    )
    readable = bool(restored) and verify_tar_archive_readable(tar_norm)
  if readable:
    invalidate_mutable_tar_authority_members(tar_norm)
    _log_daily_tar_repair_outcome(
      log_fn,
      caller=caller,
      day_token=day_token,
      outcome="ok",
    )
    return OpenDailyTarEnsureResult(readable=True)
  _log_daily_tar_repair_outcome(
    log_fn,
    caller=caller,
    day_token=day_token,
    outcome="repair_failed",
  )
  return OpenDailyTarEnsureResult(readable=False)


def day_skip_blocks_tar_write(tar_path: str, log_fn: Any = log_print) -> bool:
  """
  Return True when the day's sticky ``day_skip`` forbids writing ``tar_path``.

  A flagged day's open tar may be truncated; appending would bury new members
  inside the truncated member's extent where no reader sees them. The write is
  allowed again only after the tar probes ``READABLE`` now, in which case the
  stale flag is cleared on the spot (finding #12: flags outlive repairs).

  Args:
    tar_path (str): Open daily ``.tar`` about to be appended.
    log_fn (Any): Logger callable.

  Returns:
    bool: True to refuse the write.

  Examples:
    >>> day_skip_blocks_tar_write(
    ...   "/nonexistent/2026-01-01.tar"
    ... )  # doctest: +SKIP
    False
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
    clear_archive_day_ingest_skip,
    get_archive_day_ingest_skip,
  )

  canonical = normalize_daily_compressed_path(
    compressed_sibling_paths(tar_path)[0]
  )
  keys = build_archive_members_keys(_daily_archive_members_cache_key(canonical))
  skip = get_archive_day_ingest_skip(keys)
  if skip is None:
    return False
  try:
    state = probe_tar_archive_readability(tar_path)
  except TimeoutError:
    state = TRANSIENT
  if state in (READABLE, MISSING):
    clear_archive_day_ingest_skip(keys)
    _INGEST_SKIPPED_CALENDAR_DAYS.pop(keys.day_token, None)
    if log_fn:
      log_fn(
        f"INFO: stale day_skip cleared day={keys.day_token} tar_state={state}",
        flush=True,
      )
    return False
  if log_fn:
    log_fn(
      f"WARNING: append refused day_skip day={keys.day_token} "
      f"tar_state={state} tar={tar_path}",
      flush=True,
    )
  return True


def _salvage_open_tar_for_ensure(
  tar_path: str,
  zstd_threads: Any,
  *,
  log_fn: Any = log_print,
) -> OpenDailyTarEnsureResult | None:
  """
  Run the copy-and-verify salvage for a corrupt open tar (DE-11/DE-23).

  Returns None when the tar is not truncated (other repair paths apply).

  Args:
    tar_path (str): Open daily ``.tar`` that probed ``CORRUPT``.
    zstd_threads (Any): Threads for a sealed restore after a corrupt rename.
    log_fn (Any): Logger callable.

  Returns:
    OpenDailyTarEnsureResult | None: The ensure result, or None to fall back.

  Examples:
    >>> _salvage_open_tar_for_ensure("/nonexistent.tar", 1) is None
    True
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp

  try:
    result = salvage_truncated_tar_prefix(tar_path, log_fn=log_fn)
  except TimeoutError:
    return OpenDailyTarEnsureResult(
      readable=False, transient=True, transient_reason="tar_salvage_lock"
    )
  if result.status in ("not_truncated", "no_prefix_sealed"):
    return None
  if result.status == "salvaged":
    invalidate_after_daily_tar_mutation(
      tar_path, reason="tar_salvage", log_fn=log_fn
    )
    return OpenDailyTarEnsureResult(readable=True)
  if result.status == "space_denied":
    return OpenDailyTarEnsureResult(
      readable=False, transient=True, transient_reason=sp.SPACE_DEFER_REASON
    )
  if result.status == "renamed_corrupt":
    sealed = any(os.path.isfile(p) for p in compressed_sibling_paths(tar_path))
    if not sealed:
      # No archive left for the day: append recreates it (raw is on disk).
      return OpenDailyTarEnsureResult(readable=True)
    restored = ensure_daily_tar_restored_for_append(
      tar_path, zstd_threads, space_gate="finish"
    )
    denied = restored is sp.SPACE_DENIED
    return OpenDailyTarEnsureResult(
      readable=bool(restored),
      transient=denied,
      transient_reason=sp.SPACE_DEFER_REASON if denied else "",
    )
  return OpenDailyTarEnsureResult(readable=False)


def _ensure_open_tar_readable_for_ingest_lookup(
  tar_path: str,
  *,
  caller: str,
  compressed_canonical: str,
) -> None:
  """
  Repair or defer before open-tar GNU membership lookup on ingest paths.

  Args:
    tar_path (str): Mutable daily ``.tar`` path.
    caller (str): ``ingest_membership`` or ``populate_tar_scan``.
    compressed_canonical (str): Normalized daily compressed canonical path.

  Returns:
    None

  Raises:
    ArchiveOwnerDeferredError: The day's append, restore or day_close holder
      must finish first (the tar needs a repair).
    ArchiveMembersStoreUnavailableError: Other transient defer.
    ArchiveSpaceDeferredError: The space gate refused the repair.
    ArchiveDayIngestSkipError: Sticky day skip when unrecoverable.
    skip_exc: Same as ``ArchiveDayIngestSkipError`` after skip state is recorded.

  Examples:
    >>> _ensure_open_tar_readable_for_ingest_lookup(
    ...   "x", caller="t", compressed_canonical="x"
    ... )  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveDayIngestSkipError,
    ArchiveMembersStoreUnavailableError,
    ArchiveOwnerDeferredError,
    ArchiveSpaceDeferredError,
    build_archive_members_keys,
    set_archive_day_ingest_skip,
  )
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
  )

  day_token = str(calendar_date_from_daily_tar_path(tar_path) or "?")
  try:
    result = ensure_open_daily_tar_readable(
      tar_path,
      caller=caller,
      yield_phase="ingest_tar_repair",
      log_fn=log_print,
      zstd_threads=get_ingest_zstd_thread_count(),
      wait_for_restore_owner=True,
      defer_repair_while_append_inflight=True,
    )
  except DayCloseYieldError as exc:
    raise ArchiveOwnerDeferredError(
      f"transient day_close yield during open-tar repair day={day_token}",
      day_token=day_token,
    ) from exc
  reason = result.transient_reason or "transient open-tar repair defer"
  if result.transient and reason in ("append_inflight", "restore_in_progress"):
    raise ArchiveOwnerDeferredError(
      f"transient defer open-tar repair during {reason} day={day_token}",
      day_token=day_token,
    )
  if result.transient:
    if reason == sp.SPACE_DEFER_REASON:
      raise ArchiveSpaceDeferredError(reason)
    raise ArchiveMembersStoreUnavailableError(reason)
  if result.readable:
    return
  cache_key = _daily_archive_members_cache_key(compressed_canonical)
  keys = build_archive_members_keys(cache_key)
  detail = f"open tar unreadable after repair path={tar_path}"
  set_archive_day_ingest_skip(
    keys,
    kind=SKIP_KIND_OPEN_TAR_GNU_TVF_FAILED,
    detail=detail,
  )
  sealed = _resolve_sealed_path_for_day_token(keys.day_token)
  _cache_ingest_skipped_calendar_day(
    keys.day_token,
    SKIP_KIND_OPEN_TAR_GNU_TVF_FAILED,
    detail,
    sealed,
  )
  skip_exc = ArchiveDayIngestSkipError(
    keys.day_token,
    sealed,
    SKIP_KIND_OPEN_TAR_GNU_TVF_FAILED,
    detail,
  )
  _log_archive_day_ingest_skip_once(skip_exc)
  raise skip_exc


SALVAGE_DIRNAME = ".sync_timedb_tar_salvage"
_TVR_LINE_RE = re.compile(r"^block (\d+): (.*)$")


@dataclass(frozen=True)
class TarSalvageResult:
  """
  Outcome of ``salvage_truncated_tar_prefix``.

  Attributes:
    status (str): ``salvaged``, ``not_truncated``, ``no_prefix_sealed``
      (no valid prefix but a sealed copy exists: use the DL-1 restore),
      ``renamed_corrupt``,
      ``space_denied``, ``backup_failed``, ``verify_failed_restored``,
      ``restore_failed`` (ERROR: backup kept for the operator).
    cut (int): Cut offset ``C`` (end of the valid prefix).
    size (int): Original size ``S``.
    backup_path (str): Tail backup path, or empty.
    kept (int): File members kept in the valid prefix.
    dropped (tuple): Member names at or after the cut.
  """

  status: str
  cut: int = 0
  size: int = 0
  backup_path: str = ""
  kept: int = 0
  dropped: tuple = ()


def _sha256_file_range(path: str, start: int, end: int) -> str:
  """
  Return the hex SHA-256 of bytes ``[start, end)`` of ``path``.

  Args:
    path (str): File path.
    start (int): First byte offset.
    end (int): End offset (exclusive).

  Returns:
    str: Hex digest.

  Examples:
    >>> len(_sha256_file_range(__file__, 0, 10))  # doctest: +SKIP
    64
  """
  import hashlib

  digest = hashlib.sha256()
  with open(path, "rb") as fh:
    fh.seek(start)
    left = max(0, end - start)
    while left > 0:
      chunk = fh.read(min(left, 1 << 20))
      if not chunk:
        break
      digest.update(chunk)
      left -= len(chunk)
  return digest.hexdigest()


def _tar_tvr_listing(tar_path: str) -> tuple[list[tuple[int, str, int]], int]:
  """
  List ``(block, name, size)`` per file member with GNU ``tar -tvR`` (T1).

  Args:
    tar_path (str): Uncompressed tar.

  Returns:
    tuple[list[tuple[int, str, int]], int]: Members in archive order and the
    listing exit code (non-zero on ``Unexpected EOF``).

  Examples:
    >>> _tar_tvr_listing("/nonexistent.tar")[0]
    []
  """
  if not os.path.isfile(tar_path):
    return [], 1
  proc = subprocess.run(
    [_tar_list_executable(), "-tvR", "-f", tar_path],
    capture_output=True,
    text=True,
    check=False,
  )
  members: list[tuple[int, str, int]] = []
  for line in proc.stdout.splitlines():
    m = _TVR_LINE_RE.match(line)
    if not m:
      continue
    parsed = _parse_tar_tvf_size_and_name(m.group(2))
    if parsed is not None:
      members.append((int(m.group(1)), parsed[0], int(parsed[1])))
  return members, int(proc.returncode)


def _salvage_paths(tar_path: str, cut: int) -> tuple[str, str]:
  """
  Return ``(backup, manifest)`` paths for one salvage of ``tar_path``.

  Args:
    tar_path (str): Daily tar.
    cut (int): Cut offset.

  Returns:
    tuple[str, str]: Tail backup and JSON manifest paths.

  Examples:
    >>> _salvage_paths("/d/2026-10-14.tar", 512)[0]
    '/d/.sync_timedb_tar_salvage/2026-10-14.512.tail'
  """
  folder = os.path.join(os.path.dirname(tar_path) or ".", SALVAGE_DIRNAME)
  day = os.path.basename(tar_path).split(".", 1)[0]
  return (
    os.path.join(folder, f"{day}.{cut}.tail"),
    os.path.join(folder, f"{day}.{cut}.json"),
  )


def _salvage_restore(tar_path: str, manifest: dict[str, Any]) -> bool:
  """
  Put the backed-up bytes back so the tar is byte-identical to before.

  Args:
    tar_path (str): Daily tar.
    manifest (dict[str, Any]): Salvage manifest (``backup_start``, ``size``,
      ``sha256``, ``backup``).

  Returns:
    bool: True when the restored range re-hashes to the recorded sha256.

  Examples:
    >>> _salvage_restore(
    ...   "/nonexistent.tar", {"backup": "/nope"}
    ... )  # doctest: +SKIP
    False
  """
  start = int(manifest["backup_start"])
  with open(tar_path, "r+b") as out, open(manifest["backup"], "rb") as src:
    out.truncate(start)
    out.seek(start)
    shutil.copyfileobj(src, out, 1 << 20)
    out.flush()
    os.fsync(out.fileno())
  return (
    os.path.getsize(tar_path) == int(manifest["size"])
    and _sha256_file_range(tar_path, start, int(manifest["size"]))
    == manifest["sha256"]
  )


def _salvage_write_manifest(path: str, manifest: dict[str, Any]) -> None:
  """
  Atomically persist a salvage manifest (fsync'd temp + replace).

  Args:
    path (str): Manifest path.
    manifest (dict[str, Any]): Payload.

  Returns:
    None

  Examples:
    >>> _salvage_write_manifest("/nonexistent/x.json", {})  # doctest: +SKIP
  """
  import json

  tmp = path + ".tmp"
  with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, sort_keys=True)
    fh.flush()
    os.fsync(fh.fileno())
  os.replace(tmp, path)


def recover_interrupted_salvage(tar_path: str, log_fn: Any = log_print) -> str:
  """
  Finish or undo a salvage that stopped between backup and commit.

  A manifest left at ``backed_up`` means the process died mid-salvage. If
  the tar already has the verified cut shape (size ``C + 1024``, GNU-readable
  with the recorded member count) the salvage is committed; otherwise the
  tail is restored from the verified backup so no byte is lost.

  Args:
    tar_path (str): Daily tar.
    log_fn (Any): Logger callable.

  Returns:
    str: ``none``, ``committed``, ``restored`` or ``restore_failed``.

  Examples:
    >>> recover_interrupted_salvage("/nonexistent/2026-01-01.tar")
    'none'
  """
  import json

  folder = os.path.join(os.path.dirname(tar_path) or ".", SALVAGE_DIRNAME)
  day = os.path.basename(tar_path).split(".", 1)[0]
  try:
    names = sorted(os.listdir(folder))
  except OSError:
    return "none"
  outcome = "none"
  for name in names:
    if not (name.startswith(day + ".") and name.endswith(".json")):
      continue
    path = os.path.join(folder, name)
    try:
      with open(path, encoding="utf-8") as fh:
        manifest = json.load(fh)
    except OSError, ValueError:
      continue
    if manifest.get("status") != "backed_up":
      continue
    cut = int(manifest["cut"])
    members, rc = _tar_tvr_listing(tar_path)
    if (
      os.path.getsize(tar_path) == cut + 1024
      and rc == 0
      and len(members) == int(manifest["kept"])
    ):
      manifest["status"] = "salvaged"
      outcome = "committed"
    elif os.path.getsize(tar_path) == int(manifest["size"]) and (
      _sha256_file_range(
        tar_path, int(manifest["backup_start"]), int(manifest["size"])
      )
      == manifest["sha256"]
    ):
      manifest["status"] = "aborted_unchanged"
      outcome = "restored"
    elif _salvage_restore(tar_path, manifest):
      manifest["status"] = "restored"
      outcome = "restored"
    else:
      if log_fn:
        log_fn(
          f"ERROR: tar salvage restore failed tar={tar_path} "
          f"backup={manifest['backup']} (kept for the operator)",
          flush=True,
        )
      return "restore_failed"
    _salvage_write_manifest(path, manifest)
    if log_fn:
      log_fn(
        f"WARNING: tar salvage recovery tar={tar_path} {outcome}", flush=True
      )
  return outcome


def salvage_truncated_tar_prefix(
  tar_path: str,
  *,
  log_fn: Any = log_print,
) -> TarSalvageResult:
  """
  Cut a truncated open tar back to its valid prefix with copy-and-verify.

  DE-11/DE-23 (user requirement: no tar byte may be lost if anything goes
  wrong). Under the tar write lock: list members with GNU ``tar -tvR`` (T1);
  every listed member but the last is complete, so the cut ``C`` is the start
  of the last listed member when the listing hit ``Unexpected EOF``. Bytes
  below ``C`` are never opened for write. The tail ``[C, S)`` (or the whole
  file with ``sync_tar_salvage_full_copy``) is copied, fsync'd and
  sha256-verified against the tar before the cut; after the cut GNU
  ``tar tf`` must pass with exactly the kept members and the size must be
  ``C + 1024``, otherwise the backup is written back and re-verified. The
  backup stays until post-seal parity (``remove_salvage_backups_after_parity``).
  No valid prefix (``C == 0``) renames the tar to ``.tar.corrupt.<ts>`` when no
  sealed copy exists; with one, the DL-1-gated restore handles it.
  Space is admitted first (``2 × (S − C)`` plus the salvage reserve); a
  denial changes nothing.

  Args:
    tar_path (str): Open daily ``.tar``.
    log_fn (Any): Logger callable.

  Returns:
    TarSalvageResult: Status and offsets (see the class).

  Raises:
    TimeoutError: The tar write lock could not be taken (caller defers).
    OSError: Internally on a backup sha mismatch; caught and reported as
      ``backup_failed`` with the tar unchanged.

  Examples:
    >>> salvage_truncated_tar_prefix("/nonexistent.tar").status
    'not_truncated'
  """
  if not os.path.isfile(tar_path):
    return TarSalvageResult("not_truncated")
  with file_write_lock(tar_path):
    recover_interrupted_append(tar_path, log_fn=log_fn)
    if recover_interrupted_salvage(tar_path, log_fn=log_fn) == "restore_failed":
      return TarSalvageResult("restore_failed")
    size = os.path.getsize(tar_path)
    members, rc = _tar_tvr_listing(tar_path)
    if rc == 0:
      return TarSalvageResult("not_truncated", size=size)

    def _data_end(member: tuple[int, str, int]) -> int:
      """
      Return the byte offset just past one member's padded data.

      ``tar -tvR`` reports the member's own header block (after any pax
      extended header), so header + padded data ends the member exactly.

      Args:
        member (tuple[int, str, int]): ``(block, name, size)``.

      Returns:
        int: End offset of the member's data blocks.

      Examples:
        >>> _data_end((2, "h/1", 600))  # doctest: +SKIP
        2560
      """
      block, _name, msize = member
      return (block + 1) * 512 + -(-msize // 512) * 512

    cut, kept, dropped = 0, [], ()
    if members and _data_end(members[-1]) <= size:
      # The cut fell after the last member's data (inside the next header
      # chain or the EOF blocks): keep every listed member.
      cut, kept = _data_end(members[-1]), members
    elif members:
      # Drop the last (incomplete) member *including* its pax extended
      # header: cut at the previous member's data end, never at the
      # reported header block (that would leave a dangling pax header).
      kept, dropped = members[:-1], (members[-1][1],)
      cut = _data_end(kept[-1]) if kept else 0
    if cut == 0:
      if any(os.path.isfile(p) for p in compressed_sibling_paths(tar_path)):
        # Nothing to keep and a sealed copy exists: the DL-1-gated restore
        # (empty prefix is trivially covered; keeps a .pre-restore copy)
        # is the better repair than a permanent .tar.corrupt file.
        return TarSalvageResult("no_prefix_sealed", 0, size)
      corrupt = f"{tar_path}.corrupt.{int(time.time())}"
      os.replace(tar_path, corrupt)
      if log_fn:
        log_fn(
          f"WARNING: tar salvage no valid prefix tar={tar_path} size={size} "
          f"renamed={corrupt}",
          flush=True,
        )
      return TarSalvageResult("renamed_corrupt", 0, size, corrupt)
    start = 0 if cfg.get_sync_tar_salvage_full_copy() else cut
    with archive_space_reserved(
      tar_path,
      2 * (size - start) + int(cfg.get_sync_tar_salvage_min_free_bytes()),
      op="tar_salvage",
      log_fn=log_fn,
    ) as admitted:
      if not admitted:
        return TarSalvageResult("space_denied", cut, size)
      backup, manifest_path = _salvage_paths(tar_path, cut)
      os.makedirs(os.path.dirname(backup), exist_ok=True)
      try:
        with open(tar_path, "rb") as src, open(backup, "wb") as dst:
          src.seek(start)
          left = size - start
          while left > 0:
            chunk = src.read(min(left, 1 << 20))
            if not chunk:
              break
            dst.write(chunk)
            left -= len(chunk)
          dst.flush()
          os.fsync(dst.fileno())
        sha = _sha256_file_range(tar_path, start, size)
        if _sha256_file_range(backup, 0, size - start) != sha or (
          os.path.getsize(backup) != size - start
        ):
          raise OSError("salvage backup sha256 mismatch")
      except OSError as exc:
        with contextlib.suppress(OSError):
          os.remove(backup)
        if log_fn:
          log_fn(
            f"ERROR: tar salvage backup failed tar={tar_path} err={exc}; "
            "tar unchanged",
            flush=True,
          )
        return TarSalvageResult("backup_failed", cut, size)
      manifest = {
        "tar_path": os.path.normpath(tar_path),
        "cut": cut,
        "size": size,
        "backup_start": start,
        "backup": backup,
        "sha256": sha,
        "kept": len(kept),
        "dropped": list(dropped),
        "status": "backed_up",
        "written_at": time.time(),
      }
      _salvage_write_manifest(manifest_path, manifest)
      with open(tar_path, "r+b") as fh:
        fh.truncate(cut)
        fh.seek(cut)
        fh.write(b"\0" * 1024)
        fh.flush()
        os.fsync(fh.fileno())
      after, rc_after = _tar_tvr_listing(tar_path)
      if (
        rc_after == 0
        and len(after) == len(kept)
        and os.path.getsize(tar_path) == cut + 1024
      ):
        manifest["status"] = "salvaged"
        _salvage_write_manifest(manifest_path, manifest)
        invalidate_mutable_tar_authority_members(tar_path)
        if log_fn:
          log_fn(
            f"WARNING: tar salvaged to valid prefix tar={tar_path} cut={cut} "
            f"size={size} kept={len(kept)} dropped={len(dropped)} "
            f"backup={backup}",
            flush=True,
          )
        return TarSalvageResult(
          "salvaged", cut, size, backup, len(kept), dropped
        )
      restored = _salvage_restore(tar_path, manifest)
      manifest["status"] = "restored" if restored else "restore_failed"
      _salvage_write_manifest(manifest_path, manifest)
      if log_fn:
        log_fn(
          f"ERROR: tar salvage verify failed tar={tar_path} cut={cut} "
          f"restored={restored} backup={backup}",
          flush=True,
        )
      return TarSalvageResult(
        "verify_failed_restored" if restored else "restore_failed",
        cut,
        size,
        backup,
      )


def remove_salvage_backups_after_parity(
  tar_path: str,
  log_fn: Any = log_print,
  *,
  verified_tar_mtime_ns: int | None = None,
) -> int:
  """
  Delete committed salvage backups once the day's zst passed parity.

  A ``<day>.<cut>.tail`` with no ``.json`` is an orphan and is removed too:
  ``salvage_truncated_tar_prefix`` writes the manifest (fsync + replace)
  before it cuts the tar, and the cleanup below removes a tail before its
  manifest, so a tail without a manifest means the cut never ran and the tar
  (or the parity-proven zst) still holds every byte of it. It is removed only
  under a non-blocking tar write lock, which a running salvage holds from the
  backup copy through the manifest commit; a contended lock keeps it for the
  next call.

  Args:
    tar_path (str): Daily tar.
    log_fn (Any): Logger callable.
    verified_tar_mtime_ns (int | None): Tar ``mtime_ns`` recorded at the
      verify that parity later proved. When set, a manifest written after it
      is kept: that salvage changed the tar after the proof. None means
      parity was just proven on the current tar.

  Returns:
    int: Backups removed, orphan tails included (``restore_failed`` and
    uncommitted ``backed_up`` ones are always kept).

  Examples:
    >>> remove_salvage_backups_after_parity("/nonexistent/2026-01-01.tar")
    0
  """
  import json

  folder = os.path.join(os.path.dirname(tar_path) or ".", SALVAGE_DIRNAME)
  day = os.path.basename(tar_path).split(".", 1)[0]
  removed = 0
  try:
    names = sorted(os.listdir(folder))
  except OSError:
    return 0
  for name in names:
    if not (name.startswith(day + ".") and name.endswith(".json")):
      continue
    path = os.path.join(folder, name)
    try:
      with open(path, encoding="utf-8") as fh:
        manifest = json.load(fh)
    except OSError, ValueError:
      continue
    if manifest.get("status") not in (
      "salvaged",
      "restored",
      "aborted_unchanged",
    ) or (
      verified_tar_mtime_ns is not None
      and float(manifest.get("written_at") or 0) * 1e9 > verified_tar_mtime_ns
    ):
      continue
    with contextlib.suppress(OSError):
      os.remove(manifest.get("backup") or "")
    with contextlib.suppress(OSError):
      os.remove(path)
    removed += 1
    if log_fn:
      log_fn(f"Removed tar salvage backup after parity: {name}", flush=True)
  tails = [n for n in names if n.startswith(day + ".") and n.endswith(".tail")]
  return removed + _remove_orphan_salvage_tails(tar_path, tails, log_fn)


def _remove_orphan_salvage_tails(
  tar_path: str, tails: list[str], log_fn: Any
) -> int:
  """
  Remove the day's salvage tails that have no ``.json`` manifest.

  A tail without a manifest means the cut never ran, so the tar or its
  sealed copy still holds every byte of it (see
  ``remove_salvage_backups_after_parity``). Runs only under a non-blocking
  tar write lock, after journal recovery; a contended lock keeps every
  tail for the next call.

  Args:
    tar_path (str): Daily tar of the tails' day (it may be gone).
    tails (list[str]): Tail file names in the day's salvage folder.
    log_fn (Any): Logger callable.

  Returns:
    int: Orphan tails removed.

  Examples:
    >>> _remove_orphan_salvage_tails("/nonexistent/2026-01-01.tar", [], None)
    0
  """
  if not tails:
    return 0
  folder = os.path.join(os.path.dirname(tar_path) or ".", SALVAGE_DIRNAME)
  removed = 0
  with contextlib.suppress(TimeoutError, OSError):
    with file_write_lock(tar_path, timeout_seconds=0):
      recover_interrupted_append(tar_path, log_fn=log_fn)
      for name in tails:
        tail = os.path.join(folder, name)
        if os.path.exists(tail) and not os.path.exists(tail[:-5] + ".json"):
          os.remove(tail)
          removed += 1
          if log_fn:
            log_fn(f"Removed orphan tar salvage tail: {name}", flush=True)
  return removed


def remove_orphan_salvage_tails_in_daily_dir(
  tgz_archive_dir: str, log_fn: Any = log_print
) -> int:
  """
  Remove orphan salvage tails of every day in the daily archive dir.

  Post-seal parity removes a day's orphan tails, but a day already at
  ``phase=done`` is never verified again; the idle reconstruct pass calls
  this so every day's orphans are covered.

  Args:
    tgz_archive_dir (str): Daily archive directory.
    log_fn (Any): Logger callable.

  Returns:
    int: Orphan tails removed.

  Examples:
    >>> remove_orphan_salvage_tails_in_daily_dir("/nonexistent")
    0
  """
  try:
    names = set(os.listdir(os.path.join(tgz_archive_dir, SALVAGE_DIRNAME)))
  except OSError:
    return 0
  by_day: dict[str, list[str]] = {}
  for name in sorted(names):
    if name.endswith(".tail") and name[:-5] + ".json" not in names:
      by_day.setdefault(name.split(".", 1)[0], []).append(name)
  return sum(
    _remove_orphan_salvage_tails(
      os.path.join(tgz_archive_dir, f"{day}.tar"), tails, log_fn
    )
    for day, tails in by_day.items()
  )


def restore_failed_salvage_is_covered(
  tgz_archive_dir: str,
  archive_data_dir: str,
  manifest_name: str,
  *,
  request_rebuild: bool = True,
) -> bool:
  """
  Tell whether a ``restore_failed`` salvage pair holds nothing unsealed.

  True only when the day's ``.tar`` is gone, its day-removal manifest is
  ``phase=done``, and the valid sealed member map holds every dropped
  member at exactly the size its header in the ``.tail`` declares (the
  tail holds a cut-off prefix of those members). Same-size only, as in
  DL-3 raw coverage: a larger copy would need a prefix proof, so it keeps
  the pair. Reads T0 state only: the sealed map, two small JSON files and
  the tail's tar headers.

  Args:
    tgz_archive_dir (str): Daily archive directory.
    archive_data_dir (str): Raw archive directory (day-removal manifests).
    manifest_name (str): ``<day>.<cut>.json`` in the salvage folder.
    request_rebuild (bool): Queue a sealed-map rebuild when the map is
      invalid (``sealed_members_lookup``).

  Returns:
    bool: True when the sealed copy covers every dropped member.

  Examples:
    >>> restore_failed_salvage_is_covered("/no", "/no", "2026-01-01.1.json")
    False
  """
  import json
  import tarfile

  from hpcperfstats.dbload.lib.sync_timedb_persistence import (
    load_persistence_document,
  )

  folder = os.path.join(tgz_archive_dir, SALVAGE_DIRNAME)
  day = manifest_name.split(".", 1)[0]
  try:
    with open(os.path.join(folder, manifest_name), encoding="utf-8") as fh:
      manifest = json.load(fh)
  except OSError, ValueError:
    return False
  dropped = manifest.get("dropped") if isinstance(manifest, dict) else None
  if (
    not dropped
    or manifest.get("status") != "restore_failed"
    or os.path.exists(os.path.join(tgz_archive_dir, f"{day}.tar"))
  ):
    return False
  day_doc = load_persistence_document(
    os.path.join(
      archive_data_dir, ".sync_timedb_day_raw_removal", f"{day}.json"
    ),
    "day_raw_removal",
  )
  if not isinstance(day_doc, dict) or day_doc.get("phase") != "done":
    return False
  members = sealed_members_lookup(
    os.path.join(tgz_archive_dir, f"{day}.tar.zst"),
    request_rebuild=request_rebuild,
  )
  if not members:
    return False
  header_sizes: dict[str, int] = {}
  with contextlib.suppress(OSError, EOFError, tarfile.TarError):
    tail = os.path.join(folder, manifest_name[:-5] + ".tail")
    with tarfile.open(tail) as tf:
      for member in tf:
        header_sizes[get_tar_member_name(member.name)] = member.size
  return all(
    key in header_sizes and members.get(key) == header_sizes[key]
    for key in map(get_tar_member_name, dropped)
  )


def remove_covered_restore_failed_salvage(
  tgz_archive_dir: str, archive_data_dir: str, log_fn: Any = log_print
) -> int:
  """
  Remove ``restore_failed`` salvage pairs the sealed copy fully covers.

  A ``restore_failed`` pair is kept as the operator's copy, but once the
  day is done, its tar dropped and its zst holds every dropped member at
  the same size (``restore_failed_salvage_is_covered``), the tail is a
  redundant fragment that nothing can write back. The idle reconstruct
  pass calls this; every other ``restore_failed`` pair is kept.

  Args:
    tgz_archive_dir (str): Daily archive directory.
    archive_data_dir (str): Raw archive directory (day-removal manifests).
    log_fn (Any): Logger callable.

  Returns:
    int: Salvage pairs removed.

  Examples:
    >>> remove_covered_restore_failed_salvage("/nonexistent", "/nonexistent")
    0
  """
  folder = os.path.join(tgz_archive_dir, SALVAGE_DIRNAME)
  try:
    names = sorted(os.listdir(folder))
  except OSError:
    return 0
  removed = 0
  for name in names:
    if not name.endswith(".json") or not restore_failed_salvage_is_covered(
      tgz_archive_dir, archive_data_dir, name
    ):
      continue
    for path in (
      os.path.join(folder, name[:-5] + ".tail"),
      os.path.join(folder, name),
    ):
      with contextlib.suppress(OSError):
        os.remove(path)
    removed += 1
    if log_fn:
      log_fn(
        f"Removed restore_failed tar salvage covered by the sealed copy: {name}",
        flush=True,
      )
  return removed


def repair_truncated_daily_tar_in_place(
  tar_path: str,
  *,
  log_fn: Any = log_print,
  tgz_archive_dir: str = "",
  yield_phase: str = "tar_repair",
) -> bool:
  """
  Rewrite a truncated-but-recoverable daily tar in place.

  Args:
    tar_path (str): Daily ``.tar`` path.
    log_fn (Any): Logger callable.
    tgz_archive_dir (str): Daily archive root for yield checks.
    yield_phase (str): Cooperative yield phase label.

  Returns:
    bool: True on success or when repair is not needed; False on failure.

  Raises:
    DayCloseYieldError: When cooperative yield is required mid-rewrite.
    Exception: Unexpected I/O failures during GNU extract repair.

  Examples:
    >>> repair_truncated_daily_tar_in_place("/no.tar")  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
  )

  if not os.path.isfile(tar_path):
    return True
  if verify_tar_archive_readable(tar_path):
    return True
  if not tar_members_recoverable_despite_gnu_tf_fail(tar_path):
    return False
  partial_gnu = tar_members_recoverable_via_partial_gnu_listing(tar_path)
  tmp_path = f"{tar_path}.repair.tmp"
  try:
    if os.path.exists(tmp_path):
      os.remove(tmp_path)
  except OSError:
    pass

  try:
    with file_write_lock(tar_path):
      recover_interrupted_append(tar_path, log_fn=log_fn)
      ok = False
      if partial_gnu:
        expected = _gnu_tvf_file_member_map_despite_fail(tar_path)
        ok = bool(
          expected
        ) and _repair_truncated_daily_tar_via_extract_recreate(
          tar_path,
          expected,
          log_fn=log_fn,
        )
      else:
        try:
          _rewrite_daily_tar_largest_member_wins(
            tar_path,
            tmp_path,
            tgz_archive_dir=tgz_archive_dir,
            yield_phase=yield_phase,
          )
          if not verify_tar_archive_readable(tmp_path):
            with contextlib.suppress(OSError):
              os.remove(tmp_path)
            ok = False
          else:
            os.replace(tmp_path, tar_path)
            ok = True
        except Exception as exc:
          if log_fn:
            log_fn(
              f"WARNING: repair_fail tarfile_rewrite tar={tar_path} exc={exc}",
              flush=True,
            )
          ok = False
        if not ok and tar_members_recoverable_via_partial_gnu_listing(tar_path):
          expected = _gnu_tvf_file_member_map_despite_fail(tar_path)
          ok = bool(
            expected
          ) and _repair_truncated_daily_tar_via_extract_recreate(
            tar_path,
            expected,
            log_fn=log_fn,
          )
      if not ok:
        return False
    invalidate_after_daily_tar_mutation(
      tar_path,
      reason="repair_truncated_tar",
      log_fn=log_fn,
    )
    if log_fn and not partial_gnu:
      log_fn(
        f"Repaired truncated daily tar in place: {tar_path}",
        flush=True,
      )
    return True
  except DayCloseYieldError:
    try:
      if os.path.exists(tmp_path):
        os.remove(tmp_path)
    except OSError:
      pass
    raise
  except Exception:
    try:
      if os.path.exists(tmp_path):
        os.remove(tmp_path)
    except OSError:
      pass
    return False


def _extract_member_copies(
  source_path: str,
  wanted: dict[str, int],
  work_root: str,
  *,
  from_zst: bool = False,
  archive_threads: bool = True,
  on_progress: Callable[[int], None] | None = None,
) -> tuple[str, str, dict[str, str]]:
  """
  Extract the copy of every wanted member key in one pass over the archive.

  One GNU ``tar -x`` reads the archive once (sealed archives through one
  ``zstd -d -c`` stream) and extracts every stored spelling of every key
  in ``wanted`` into ``<work>/tree``, where ``<work>`` is a new
  ``hps_union_extract_*`` directory under ``work_root`` (swept as
  scratch). Per key, the first file whose key and size match is kept, also
  when a later copy of another size follows it under the same name; other
  spellings, other sizes and ``._`` AppleDouble files are removed.
  The caller removes ``<work>``; on an exception it is removed here.

  Args:
    source_path (str): Open ``.tar`` or sealed ``.tar.zst`` / ``.tar.gz``.
    wanted (dict[str, int]): Member key (``get_tar_member_name``) -> byte
      size of the wanted copy.
    work_root (str): Directory that receives the extract directory.
    from_zst (bool): ``source_path`` is sealed (also detected by suffix).
    archive_threads (bool): Archive (True) or ingest (False) zstd threads.
    on_progress (Callable[[int], None] | None): Called once per poll with
      the archive bytes read so far; may raise to stop the pass.

  Returns:
    tuple[str, str, dict[str, str]]: Extract directory, the tree the
    member paths are relative to, and key -> extracted path for every
    key whose copy was found (missing keys are absent).

  Raises:
    Exception: Any error while extracting or scanning is re-raised after
      the extract directory is removed.

  Examples:
    The subprocess progress line is rate limited, so the examples
    capture stdout.

    >>> import io
    >>> d = tempfile.mkdtemp()
    >>> os.makedirs(os.path.join(d, "raw", "c401"))
    >>> for name, body in (("1700000000", b"hello!"), ("1700000600", b"hi")):
    ...   with open(os.path.join(d, "raw", "c401", name), "wb") as fh:
    ...     _ = fh.write(body)
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> _ = subprocess.run(
    ...   ["tar", "-cf", tar, "-C", os.path.join(d, "raw"), "c401"],
    ...   check=True,
    ... )
    >>> want = {"c401/1700000000": 6, "c401/1700000600": 3, "c402/1": 1}
    >>> with contextlib.redirect_stdout(io.StringIO()):
    ...   work, tree, found = _extract_member_copies(tar, want, d)
    >>> {k: os.path.relpath(p, tree) for k, p in found.items()}
    {'c401/1700000000': 'c401/1700000000'}
    >>> shutil.rmtree(d)
  """
  work = tempfile.mkdtemp(prefix="hps_union_extract_", dir=work_root)
  tree = os.path.join(work, "tree")
  found: dict[str, str] = {}
  try:
    os.mkdir(tree)
    list_path = os.path.join(work, "members.list")
    with open(list_path, "w", encoding="utf-8") as fh:
      fh.writelines(f"{key}\n" for key in wanted)
    # An empty name list would make tar extract the whole archive.
    if wanted and _gnu_tar_extract_members(
      source_path,
      list_path,
      tree,
      os.path.join(work, "tar.stderr"),
      from_zst=from_zst,
      archive_threads=archive_threads,
      on_progress=on_progress,
    ):
      for root, _dirs, files in os.walk(tree):
        for name in files:
          path = os.path.join(root, name)
          stored = _TAR_NUMBERED_BACKUP_RE.sub("", path)
          key = get_tar_member_name(os.path.relpath(stored, tree))
          if (
            name.startswith("._")
            or key in found
            or int(wanted.get(key, -1)) != os.path.getsize(path)
          ):
            os.remove(path)
          else:
            found[key] = path
      for key, path in found.items():
        stored = _TAR_NUMBERED_BACKUP_RE.sub("", path)
        if stored != path:
          os.replace(path, stored)
          found[key] = stored
  except Exception:
    shutil.rmtree(work, ignore_errors=True)
    raise
  return work, tree, found


def _gnu_tar_union_env() -> dict[str, str]:
  """
  Return env for union tar CLI (disable macOS AppleDouble sidecars).

  Returns:
    dict[str, str]: Copy of ``os.environ`` with ``COPYFILE_DISABLE=1``.

  Examples:
    >>> "COPYFILE_DISABLE" in _gnu_tar_union_env()
    True
  """
  env = os.environ.copy()
  env["COPYFILE_DISABLE"] = "1"
  return env


# GNU tar stderr lines that do not make a name-list extract fail: a listed
# key the archive does not hold, and the closing status line they cause.
_TAR_EXTRACT_BENIGN_STDERR_RE = re.compile(
  r": Not found in archive$|: Exiting with failure status due to previous errors$"
)


def _gnu_tar_extract_members(
  source_path: str,
  list_path: str,
  extract_dir: str,
  stderr_path: str,
  *,
  from_zst: bool = False,
  archive_threads: bool = True,
  on_progress: Callable[[int], None] | None = None,
) -> bool:
  """
  Extract every member matching a listed key with one GNU ``tar -x`` pass.

  ``--no-anchored`` matches each key of ``list_path`` (``-T``, one per
  line, ``--verbatim-files-from``) at any ``/`` boundary, so every stored
  prefix spelling of ``<node>/<epoch>`` is extracted (``a/xb/c`` does not
  match ``b/c``); ``--no-wildcards`` keeps the keys literal. A name stored
  more than once keeps every copy: ``--backup=numbered`` renames the earlier
  ones ``<name>.~N~`` instead of overwriting them. The archive
  is opened here and fed to ``tar`` (or to ``zstd -d -c`` for a sealed
  archive) on stdin, so the shared file offset is the byte progress that
  ``run_subprocess_with_progress`` measures: a long pass is idle-killed
  only when it stops reading. Stderr goes to ``stderr_path``, not a pipe,
  so many not-found lines cannot block ``tar``.

  Args:
    source_path (str): Open ``.tar`` or sealed ``.tar.zst`` / ``.tar.gz``.
    list_path (str): File with one member key per line.
    extract_dir (str): Destination directory for the member files.
    stderr_path (str): File that receives the ``tar`` stderr.
    from_zst (bool): True when caller knows ``source_path`` is sealed zst
      (also auto-detected from path suffix).
    archive_threads (bool): Archive (True) or ingest (False) zstd threads.
    on_progress (Callable[[int], None] | None): Called once per poll with
      the archive bytes read so far; may raise to stop the pass.

  Returns:
    bool: True when ``tar`` exited 0, or exited 2 reporting only listed
    keys the archive does not hold (the found ones are extracted).

  Examples:
    The subprocess progress line is rate limited, so the example
    captures stdout.

    >>> import io
    >>> d = tempfile.mkdtemp()
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> with tarfile.open(tar, "w") as tf:
    ...   info = tarfile.TarInfo("./node/c401/1700000000")
    ...   info.size = 6
    ...   tf.addfile(info, io.BytesIO(b"hello!"))
    >>> names = os.path.join(d, "names")
    >>> with open(names, "w") as fh:
    ...   _ = fh.write("c401/1700000000\\nc402/1\\n")
    >>> out = os.path.join(d, "out")
    >>> os.mkdir(out)
    >>> err = os.path.join(d, "err")
    >>> with contextlib.redirect_stdout(io.StringIO()):
    ...   ok = _gnu_tar_extract_members(tar, names, out, err)
    ...   gone = _gnu_tar_extract_members(tar + ".gone", names, out, err)
    >>> ok, gone, os.listdir(os.path.join(out, "node", "c401"))
    (True, False, ['1700000000'])
    >>> shutil.rmtree(d)
  """
  tar_bin = str(_tar_list_executable())
  from hpcperfstats.dbload.lib.sync_timedb_progress_io import (
    ProgressIdleError,
    run_subprocess_with_progress,
  )

  decompress_cmd = None
  if from_zst or detect_compressed_format(source_path) in ("zst", "gz"):
    decompress_cmd = _gnu_sealed_decompress_cmd(
      source_path,
      zstd_thread_count_for(archive_threads),
    )
    if decompress_cmd is None:
      return False
  decomp = None
  try:
    with open(source_path, "rb") as src, open(stderr_path, "w+b") as err:
      if decompress_cmd is not None:
        # The archive path is the last argv entry; read it from stdin.
        decomp = subprocess.Popen(
          [*decompress_cmd[:-1], "-"],
          stdin=src,
          stdout=subprocess.PIPE,
          stderr=subprocess.DEVNULL,
        )
      result = run_subprocess_with_progress(
        [
          tar_bin,
          "-x",
          "-f",
          "-",
          "-C",
          extract_dir,
          "--backup=numbered",
          "--no-anchored",
          "--no-wildcards",
          "--verbatim-files-from",
          "-T",
          list_path,
        ],
        progress_path=source_path,
        progress_fn=lambda: os.lseek(src.fileno(), 0, os.SEEK_CUR),
        on_progress=on_progress,
        stage="tar_union_extract",
        metric="bytes",
        stdin=src if decomp is None else decomp.stdout,
        stdout=subprocess.DEVNULL,
        stderr=err,
        text=False,
        env={**_gnu_tar_union_env(), "LC_ALL": "C"},
      )
      err.seek(0)
      lines = err.read().decode("utf-8", "replace").splitlines()
  except ProgressIdleError, FileNotFoundError, OSError:
    return False
  finally:
    if decomp is not None:
      if decomp.stdout is not None:
        with contextlib.suppress(OSError):
          decomp.stdout.close()
      if decomp.poll() is None:
        with contextlib.suppress(OSError):
          decomp.kill()
      decomp.wait()
  rc = int(result.returncode)
  return rc == 0 or (
    rc == 2
    and bool(lines)
    and all(_TAR_EXTRACT_BENIGN_STDERR_RE.search(line) for line in lines)
  )


# Conservative reconcile stall confirm (not wall-clock from merge start).
# Warn then yield only after continuous no-progress at safe checkpoints.
RECONCILE_STALL_WARN_S = 120.0
RECONCILE_STALL_YIELD_S = 1800.0
UNION_APPEND_BATCH_MEMBERS = 500
_TAR_NUMBERED_BACKUP_RE = re.compile(r"\.~\d+~$")
RECONCILE_STAGE_PROGRESS_LOG_INTERVAL_S = 60.0
_reconcile_stage_progress_log_state: dict[str, dict[str, float]] = {}


def _day_token_for_reconcile_progress(tar_path: str) -> str:
  """
  Calendar day token for reconcile progress logs, or ``unknown``.

  Args:
    tar_path (str): Daily tar path.

  Returns:
    str: ``YYYY-MM-DD`` or ``unknown``.

  Examples:
    >>> _day_token_for_reconcile_progress("/d/2020-01-01.tar")
    '2020-01-01'
  """
  day = calendar_date_from_daily_tar_path(tar_path)
  return day.isoformat() if day is not None else "unknown"


def _emit_reconcile_stage_progress(
  day_token: str,
  *,
  members_done: int,
  members_total: int,
  elapsed_s: float,
  advancing: bool,
  stuck_s: float,
  log_fn: Any,
  force: bool = False,
) -> None:
  """
  Rate-limited INFO for reconcile merge progress / non-progress.

  Args:
    day_token (str): Calendar day token.
    members_done (int): Members copied so far.
    members_total (int): Union member count.
    elapsed_s (float): Wall seconds since merge start.
    advancing (bool): True when the progress counter just moved.
    stuck_s (float): Seconds since last ``members_done`` increment.
    log_fn (Any): Logger callable.
    force (bool): Bypass rate limit (warn / stall yield breadcrumbs).

  Returns:
    None

  Examples:
    >>> _emit_reconcile_stage_progress(
    ...   "2020-01-01",
    ...   members_done=0,
    ...   members_total=1,
    ...   elapsed_s=0.0,
    ...   advancing=True,
    ...   stuck_s=0.0,
    ...   log_fn=lambda *a, **k: None,
    ... )
  """
  if log_fn is None:
    return
  msg = f"queue_orchestrator day_close stage_progress day={day_token} stage=reconcile_merge members_done={int(members_done)} members_total={int(members_total)} elapsed_s={float(elapsed_s):.1f} advancing={'true' if advancing else 'false'}"
  if not advancing:
    msg = f"{msg} stuck_s={float(stuck_s):.1f}"
  if force:
    log_fn(msg, flush=True)
    return
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    _rate_limited_day_info_log,
  )

  _rate_limited_day_info_log(
    _reconcile_stage_progress_log_state,
    day_token,
    msg,
    interval_s=RECONCILE_STAGE_PROGRESS_LOG_INTERVAL_S,
    log_fn=log_fn,
    skip_unknown_day=False,
  )


def seal_guard_missing_members(tar_path: str) -> list[str] | None:
  """
  Return the zst member keys the open tar lacks or holds smaller (T0/T1).

  The cheap form of the ``atomic_seal_tar_to_zst`` guard for day_close: the
  zst side is the valid sealed member map (T0), the tar side the open-tar
  authority listing (GNU ``tvf``, T1). An invalid map is unknown: None (no
  rebuild is queued; the seal itself decides the guard from the zst).

  Args:
    tar_path (str): Open ``<day>.tar``.

  Returns:
    list[str] | None: Sorted keys the tar lacks (empty when the guard
    passes), or None when no valid map exists.

  Examples:
    >>> seal_guard_missing_members("/nonexistent/2026-01-01.tar") is None
    True
  """
  zst_path, _gz = compressed_sibling_paths(tar_path)
  members = sealed_members_lookup(zst_path, request_rebuild=False)
  if members is None:
    return None
  tar_keys = members_by_key(get_mutable_tar_authority_member_map(tar_path))
  return members_short_of(tar_keys, members)


def members_short_of(
  have: dict[str, int], expected: dict[str, int]
) -> list[str]:
  """
  Return the expected member keys ``have`` lacks or holds smaller.

  The one coverage rule of the seal guard and the union merge: an archive
  may replace another only when this is empty.

  Args:
    have (dict[str, int]): Member key -> largest size held.
    expected (dict[str, int]): Member key -> size required.

  Returns:
    list[str]: Sorted short keys; empty when every key is covered.

  Examples:
    >>> members_short_of({"h/1": 5, "h/2": 1}, {"h/1": 4, "h/2": 2, "h/3": 1})
    ['h/2', 'h/3']
  """
  return sorted(k for k, size in expected.items() if have.get(k, -1) < size)


def rebuild_daily_tar_member_union_in_place(
  tar_path: str,
  zst_path: str,
  union_members: dict[str, int],
  *,
  log_fn: Any = log_print,
  tgz_archive_dir: str = "",
  yield_phase: str = "tar_merge",
  monotonic_fn: Any | None = None,
  stall_warn_s: float | None = None,
  stall_yield_s: float | None = None,
  on_merge_progress: Any | None = None,
) -> bool:
  """
  Append to the open daily tar every union member it lacks or holds smaller.

  Compares member sizes first, so a tar that already covers the union costs
  no archive read. The missing copies are extracted from the zst in one GNU
  ``tar -x`` pass and appended with ``clone_append`` (journalled, rolled back
  on error), so the merge needs only the missing bytes. A member the tar held
  smaller is then stored twice: the member map keeps the larger copy,
  extraction takes the later one (the larger), and dedupe drops the smaller
  one once space allows.

  The extract runs outside the write lock and polls for a hot-path yield;
  its byte progress idle-kills a pass that stops reading. Members go in
  batches of ``UNION_APPEND_BATCH_MEMBERS``, each under ``file_write_lock``,
  and a merge that yields between batches keeps what it appended. Emits
  rate-limited ``stage_progress`` lines and yields when there was no progress
  for ``stall_yield_s`` at a checkpoint between batches, never because the
  merge takes long while it advances.

  Args:
    tar_path (str): Daily ``.tar`` path to append to.
    zst_path (str): Sealed ``.tar.zst`` sibling holding the missing members.
    union_members (dict[str, int]): Member key -> byte size of the union.
    log_fn (Any): Logger callable.
    tgz_archive_dir (str): Daily archive root for yield checks.
    yield_phase (str): Cooperative yield phase label.
    monotonic_fn (Any | None): Clock for stall windows (tests inject).
    stall_warn_s (float | None): Seconds of no progress before warn log.
    stall_yield_s (float | None): Seconds of no progress before yield.
    on_merge_progress (Any | None): Optional
      ``(done, total, last_progress_mono)`` callback for manifest updates.

  Returns:
    bool: True when the tar covers the union; False when the zst did not
      yield a missing member or the append failed.

  Raises:
    DayCloseYieldError: The space admission refused the missing bytes
      (``env:ENOSPC``), the tar's members could not be read, the tar changed
      since they were, or a hot-path or stall-confirmed yield.
    OSError: The filesystem filled up; the tar was rolled back.
    Exception: Re-raised as is when it wraps a full filesystem.

  Examples:
    >>> rebuild_daily_tar_member_union_in_place("x", "y", {})  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
    check_day_close_yield_or_continue,
    day_close_yield_requested,
  )
  from hpcperfstats.dbload.lib.sync_timedb_tar_clone_append import (
    CLONE_HEADER_BYTES,
    clone_append,
    clone_capable,
  )

  if not union_members:
    return False
  identity = archive_identity(tar_path)
  have = get_mutable_tar_authority_member_map(tar_path)
  if not have and os.path.getsize(tar_path) > EMPTY_TAR_MAX_BYTES:
    raise DayCloseYieldError(
      tar_path, phase=yield_phase, reason="open_tar_members_unavailable"
    )
  wanted = {
    k: int(union_members[k]) for k in members_short_of(have, union_members)
  }
  if not wanted:
    return True
  keys = list(wanted)
  batches = [
    keys[i : i + UNION_APPEND_BATCH_MEMBERS]
    for i in range(0, len(keys), UNION_APPEND_BATCH_MEMBERS)
  ]
  # Without reflink a batch is on disk twice until its extract is removed.
  copy_room = (
    0
    if clone_capable(tar_path)
    else max(sum(wanted[k] for k in batch) for batch in batches)
  )
  with archive_space_reserved(
    tar_path,
    sum(wanted.values()) + copy_room + len(wanted) * CLONE_HEADER_BYTES,
    op="union_extract",
    log_fn=log_fn,
  ) as admitted:
    if not admitted:
      raise DayCloseYieldError(tar_path, phase=yield_phase, reason="env:ENOSPC")
    clock = monotonic_fn if callable(monotonic_fn) else time.monotonic
    warn_s = float(
      RECONCILE_STALL_WARN_S if stall_warn_s is None else stall_warn_s,
    )
    yield_s = float(
      RECONCILE_STALL_YIELD_S if stall_yield_s is None else stall_yield_s,
    )
    day_token = _day_token_for_reconcile_progress(tar_path)
    members_total = len(wanted)
    members_done = 0
    merge_started = float(clock())
    last_progress_mono = merge_started
    warn_emitted = False
    last_yield_poll = float(clock())
    if callable(on_merge_progress):
      with contextlib.suppress(Exception):
        on_merge_progress(members_done, members_total, last_progress_mono)

    def _maybe_stall_yield_at_checkpoint() -> None:
      """
      Raise ``DayCloseYieldError`` when merge progress is stalled too long.

      Returns:
        None

      Raises:
        DayCloseYieldError: On stall-confirmed or hot-path yield.

      Examples:
        >>> # nested checkpoint; invoked from rebuild_daily_tar_member_union_in_place
        >>> None is None
        True
      """
      nonlocal warn_emitted, last_yield_poll
      now = float(clock())
      stuck_s = now - last_progress_mono
      elapsed_s = now - merge_started
      if stuck_s >= yield_s:
        _emit_reconcile_stage_progress(
          day_token,
          members_done=members_done,
          members_total=members_total,
          elapsed_s=elapsed_s,
          advancing=False,
          stuck_s=stuck_s,
          log_fn=log_fn,
          force=True,
        )
        raise DayCloseYieldError(
          tar_path,
          phase=yield_phase,
          reason="stall_confirmed",
        )
      if stuck_s >= warn_s:
        if not warn_emitted:
          _emit_reconcile_stage_progress(
            day_token,
            members_done=members_done,
            members_total=members_total,
            elapsed_s=elapsed_s,
            advancing=False,
            stuck_s=stuck_s,
            log_fn=log_fn,
            force=True,
          )
          warn_emitted = True
        else:
          _emit_reconcile_stage_progress(
            day_token,
            members_done=members_done,
            members_total=members_total,
            elapsed_s=elapsed_s,
            advancing=False,
            stuck_s=stuck_s,
            log_fn=log_fn,
            force=False,
          )
      last_yield_poll, _ = check_day_close_yield_or_continue(
        tar_path,
        last_poll_monotonic=last_yield_poll,
        tgz_archive_dir=tgz_archive_dir,
        phase=yield_phase,
      )

    def _on_extract_progress(nbytes: int) -> None:
      """
      Poll for a hot-path yield while an extract pass reads its archive.

      ``check_day_close_yield_or_continue`` rate-limits itself, so the
      per-poll call checks at most once per ``DAY_CLOSE_YIELD_POLL_SECONDS``.

      Args:
        nbytes (int): Archive bytes read so far in this pass (the
          subprocess byte progress itself idle-kills a pass that stops).

      Returns:
        None

      Raises:
        DayCloseYieldError: On a hot-path yield mid-pass.

      Examples:
        >>> # nested; run_subprocess_with_progress calls it once per poll
        >>> None is None
        True
      """
      nonlocal last_yield_poll
      last_yield_poll, _ = check_day_close_yield_or_continue(
        tar_path,
        last_poll_monotonic=last_yield_poll,
        tgz_archive_dir=tgz_archive_dir,
        phase=yield_phase,
      )

    work = ""
    try:
      work, tree, found = _extract_member_copies(
        zst_path,
        wanted,
        os.path.dirname(tar_path) or ".",
        from_zst=True,
        on_progress=_on_extract_progress,
      )
      if len(found) < len(wanted):
        detail = ""
        with (
          contextlib.suppress(FileNotFoundError),
          open(os.path.join(work, "tar.stderr"), encoding="utf-8") as fh,
        ):
          detail = fh.read()
        if os.strerror(errno.ENOSPC) in detail:
          raise OSError(errno.ENOSPC, detail.strip()[-200:], tar_path)
        return False
      # A finished pass counts as progress and restarts the stall window.
      last_progress_mono = float(clock())
      for batch in batches:
        _maybe_stall_yield_at_checkpoint()
        names = {found[k]: os.path.relpath(found[k], tree) for k in batch}
        with file_write_lock(tar_path):
          recover_interrupted_append(tar_path, log_fn=log_fn)
          requested, reason = day_close_yield_requested(
            tar_path,
            tgz_archive_dir=tgz_archive_dir,
            phase=yield_phase,
          )
          if archive_identity(tar_path) != identity:
            requested, reason = True, "source_changed"
          if requested:
            raise DayCloseYieldError(tar_path, phase=yield_phase, reason=reason)
          clone_append(tar_path, list(names), log_fn=log_fn, member_names=names)
          identity = archive_identity(tar_path)
        invalidate_after_daily_tar_mutation(
          tar_path,
          reason="rebuild_tar_member_union",
          log_fn=log_fn,
        )
        for path in names:
          os.remove(path)
        members_done += len(batch)
        last_progress_mono = float(clock())
        warn_emitted = False
        if callable(on_merge_progress):
          with contextlib.suppress(Exception):
            on_merge_progress(
              members_done,
              members_total,
              last_progress_mono,
            )
        _emit_reconcile_stage_progress(
          day_token,
          members_done=members_done,
          members_total=members_total,
          elapsed_s=last_progress_mono - merge_started,
          advancing=True,
          stuck_s=0.0,
          log_fn=log_fn,
          force=False,
        )
      if log_fn:
        log_fn(
          f"Merged {members_done} sealed members into open daily tar "
          f"({sum(wanted.values())} bytes): {tar_path}",
          flush=True,
        )
      return True
    except Exception as exc:
      if isinstance(exc, DayCloseYieldError) or is_space_error(exc):
        raise
      return False
    finally:
      if work:
        shutil.rmtree(work, ignore_errors=True)


def _maybe_clear_stale_day_ingest_skip_after_reconcile(
  tar_path: str,
  zst_path: str,
  gz_path: str,
) -> None:
  """
  Best-effort clear of sticky ingest skip after tar repair/reconcile.

  Args:
    tar_path (str): Daily tar path.
    zst_path (str): Sealed zst sibling.
    gz_path (str): Legacy gzip sibling.

  Returns:
    None

  Examples:
    >>> _maybe_clear_stale_day_ingest_skip_after_reconcile("x", "y", "z")
  """
  try:
    from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
      build_archive_members_keys,
    )
  except Exception:
    return
  cache_key = _daily_archive_members_cache_key(
    normalize_daily_compressed_path(zst_path)
  )
  keys = build_archive_members_keys(cache_key)
  sealed_path = zst_path if os.path.isfile(zst_path) else ""
  _clear_stale_day_ingest_skip_if_tar_repaired(
    keys,
    tar_path,
    zst_path,
    gz_path,
    sealed_path,
  )


def reconcile_open_tar_with_sealed_zst(
  tar_path: str,
  *,
  zstd_threads: Any,
  compress_level: Any,
  remaining_raw_by_gz: Any | None = None,
  force_remove_uncompressed_tar: bool = False,
  log_fn: Any = log_print,
  tgz_archive_dir: str = "",
  keep_uncompressed_tar: bool = False,
  monotonic_fn: Any | None = None,
  stall_warn_s: float | None = None,
  stall_yield_s: float | None = None,
  on_merge_progress: Any | None = None,
  defer_seal: bool = False,
) -> ReconcileResult:
  """
  Repair, merge, seal, and optionally drop an open daily tar against its zst.

  With ``defer_seal`` (day close) a tar that is a superset of the zst, or a
  divergent tar after its union merge, is left unsealed (``sealed=False``)
  for the gated day-close seal stage, which waits while raw is still being
  appended; reconcile then seals only the DE-9 unreadable-zst and
  missing-zst cases. Every seal here holds a ``try_claim_seal_slot`` slot.

  Args:
    tar_path (str): Open daily ``.tar`` path.
    zstd_threads (Any): ``zstd -T`` thread count for seal/verify.
    compress_level (Any): Zstd compression level for seal.
    remaining_raw_by_gz (Any | None): Closed raw paths blocking tar drop.
    force_remove_uncompressed_tar (bool): Operator-style unconditional tar drop
      after successful seal/noop when safe.
    log_fn (Any): Logger callable.
    tgz_archive_dir (str): Daily archive root.
    keep_uncompressed_tar (bool): Retain tar after seal when True.
    monotonic_fn (Any | None): Optional clock for merge stall windows.
    stall_warn_s (float | None): Override reconcile stall warn seconds.
    stall_yield_s (float | None): Override reconcile stall yield seconds.
    on_merge_progress (Any | None): Optional merge progress callback.
    defer_seal (bool): Leave the superset / merged seal to the caller.

  Returns:
    ReconcileResult: Structured reconcile outcome.

  Raises:
    DayCloseYieldError: When cooperative yield is required, or with
      ``reason=seal_slot_busy`` when every seal slot is held.

  Examples:
    >>> reconcile_open_tar_with_sealed_zst(
    ...   "/no.tar", zstd_threads=1, compress_level=3
    ... )  # doctest: +SKIP
  """
  tar_path = os.path.normpath(str(tar_path or ""))
  if not tar_path or not os.path.isfile(tar_path):
    return ReconcileResult(False, "skip", "tar_missing")
  zst_path, gz_path = compressed_sibling_paths(tar_path)
  zst_exists = os.path.isfile(zst_path)
  try:
    tar_gnu_readable = bool(verify_tar_archive_readable(tar_path))
  except TimeoutError:
    return ReconcileResult(False, "skip", "tar_verify_timeout")
  if not tar_gnu_readable:
    repair_result = ensure_open_daily_tar_readable(
      tar_path,
      caller="reconcile",
      yield_phase="tar_repair",
      log_fn=log_fn,
      zstd_threads=zstd_threads,
      require_recoverable_before_repair=True,
    )
    if repair_result.transient:
      reason = repair_result.transient_reason or "tar_repair_deferred"
      return ReconcileResult(False, "skip", reason)
    tar_gnu_readable = repair_result.readable
    if not tar_gnu_readable:
      return ReconcileResult(False, "skip", "tar_unrecoverable")
  try:
    tar_members = get_mutable_tar_authority_member_map(tar_path)
  except RuntimeError:
    tar_members = _gnu_tvf_file_member_map_despite_fail(tar_path)
  zst_members: dict[str, int] = {}
  zst_readable = False
  if zst_exists:
    zst_readable, zst_members = _sealed_archive_members_via_store_or_scan(
      zst_path,
      archive_threads=False,
    )
  action, reason = classify_daily_tar_zst_reconcile(
    tar_members,
    zst_members,
    zst_exists=zst_exists,
    zst_readable=zst_readable,
    tar_gnu_readable=tar_gnu_readable,
  )
  if action == "skip":
    return ReconcileResult(False, action, reason)
  if action == "repair_tar_only":
    return ReconcileResult(False, action, reason)
  expected: dict[str, int] | None = None
  if action == "merge_and_seal":
    expected = members_by_key(tar_members)
    for key, size in members_by_key(zst_members).items():
      expected[key] = max(size, expected.get(key, -1))
    if not rebuild_daily_tar_member_union_in_place(
      tar_path,
      zst_path,
      expected,
      log_fn=log_fn,
      tgz_archive_dir=tgz_archive_dir,
      yield_phase="tar_merge",
      monotonic_fn=monotonic_fn,
      stall_warn_s=stall_warn_s,
      stall_yield_s=stall_yield_s,
      on_merge_progress=on_merge_progress,
    ):
      return ReconcileResult(False, action, "merge_failed")
    tar_members = get_mutable_tar_authority_member_map(tar_path)
    short = members_short_of(tar_members, expected)
    if short:
      _log_once_per_key(
        _GZ_GATE_LOG_STATE,
        f"merge_verify:{archive_identity(zst_path)}:"
        f"{archive_identity(tar_path)}",
        f"ERROR seal guard merge verify failed tar={tar_path} "
        f"zst={zst_path} reason=member_short:{short[0]} n={len(short)}",
        interval_s=_GZ_GATE_LOG_INTERVAL_S,
        log_fn=log_fn,
      )
      return ReconcileResult(False, action, "merge_verify_failed")
  if defer_seal and reason in ("tar_superset_of_zst", "divergent_maps"):
    return ReconcileResult(
      True, action, reason, sealed=False, expected_members=expected
    )
  if action == "noop":
    if force_remove_uncompressed_tar and zst_exists and zst_readable:
      try:
        zstd_test(zst_path, zstd_threads)
        drop_page_cache_for_paths(tar_path)
        with file_write_lock(tar_path):
          recover_interrupted_append(tar_path, log_fn=log_fn)
          os.remove(tar_path)
        invalidate_after_daily_tar_mutation(
          zst_path,
          reason="reconcile_drop_equivalent_tar",
          log_fn=log_fn,
        )
        _maybe_clear_stale_day_ingest_skip_after_reconcile(
          tar_path,
          zst_path,
          gz_path,
        )
        return ReconcileResult(
          True,
          action,
          reason,
          sealed=True,
          tar_removed=True,
        )
      except Exception:
        return ReconcileResult(False, action, "drop_failed")
    return ReconcileResult(True, action, reason)
  # Every compress holds an archive_seal_parallel_workers slot; a full cap
  # yields the day close (no attempt bump) like the seal stage does.
  if not try_claim_seal_slot(tar_path):
    from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
      DayCloseYieldError,
    )

    raise DayCloseYieldError(
      tar_path, phase="reconcile_merge", reason="seal_slot_busy"
    )
  try:
    seal_snapshot = atomic_seal_tar_to_zst(
      tar_path,
      zst_path,
      zstd_threads,
      compress_level,
      keep_uncompressed_tar=keep_uncompressed_tar,
      log_fn=log_fn,
      remaining_raw_by_gz=remaining_raw_by_gz,
      force_remove_uncompressed_tar=force_remove_uncompressed_tar,
      tgz_archive_dir=tgz_archive_dir,
    )
  finally:
    release_seal_slot(tar_path)
  if seal_snapshot in (
    SEAL_SPACE_DENIED,
    SEAL_TAR_MISSING,
    SEAL_TRANSIENT_ZST,
  ):
    from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
      DayCloseYieldError,
    )

    raise DayCloseYieldError(
      tar_path,
      phase="reconcile_merge",
      reason="env:ENOSPC"
      if seal_snapshot == SEAL_SPACE_DENIED
      else seal_snapshot,
    )
  if isinstance(seal_snapshot, str):
    return ReconcileResult(False, action, seal_snapshot)
  tar_removed = force_remove_uncompressed_tar and not os.path.isfile(tar_path)
  _maybe_clear_stale_day_ingest_skip_after_reconcile(
    tar_path,
    zst_path,
    gz_path,
  )
  return ReconcileResult(
    True,
    action,
    reason,
    sealed=True,
    tar_removed=tar_removed,
  )


def _rewrite_keeps_source_member_names(source_tar: str, new_tar: str) -> bool:
  """
  Return True when ``new_tar`` holds every member name of ``source_tar`` (DL-5).

  Run under the source's ``file_write_lock`` right before ``os.replace``: a
  rewrite built from an older member snapshot must not drop a member that a
  concurrent append added meanwhile (its raw could later be deleted against
  a stale ``verified``). Both listings are GNU ``tar tvf`` on uncompressed
  tars (T1, seek-based).

  Args:
    source_tar (str): Live daily ``.tar`` about to be replaced.
    new_tar (str): Rewritten temp tar.

  Returns:
    bool: True when names(new) is a superset of names(source).

  Examples:
    >>> _rewrite_keeps_source_member_names("/no.tar", "/no2.tar")
    True
  """
  try:
    old = _read_tar_file_member_sizes_unlocked(source_tar)
    new = _read_tar_file_member_sizes_unlocked(new_tar)
  except RuntimeError:
    return False
  missing = set(old) - set(new)
  if missing:
    log_print(
      f"WARN: tar rewrite aborted source_changed tar={source_tar} "
      f"missing_members={len(missing)} gate=dl5_rewrite tier=T1",
      flush=True,
    )
  return not missing


def dedupe_tar_keep_largest_file_per_member(
  tar_path: str,
  log_fn: Any = log_print,
  *,
  tgz_archive_dir: str = "",
  yield_phase: str = "dedupe",
) -> Any:
  """
  Rewrite ``tar_path`` so each file path appears once: keep largest size (tie:.

    last).

  Writes ``tar_path`` + ``.dedupe.tmp``, verifies, then ``os.replace``. Returns
  False on failure (original tar unchanged if replace never ran).
  Raises ``DayCloseYieldError`` when ingest hot signals require cooperative
    yield.

  Args:
    tar_path (str): String for tar path.
    log_fn (Any): Callable invoked by this helper.
    tgz_archive_dir (str): String for tgz archive dir.
    yield_phase (str): String for yield phase.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    DayCloseYieldError: Raised when
    ``dedupe_tar_keep_largest_file_per_member`` hits a ``DayCloseYieldError``
    failure path.
    Exception: Raised when ``dedupe_tar_keep_largest_file_per_member`` hits a
    ``Exception`` failure path.

  Examples:
    A missing tar, or one with no duplicate member, needs no rewrite:

    >>> import io
    >>> d = tempfile.mkdtemp()
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> dedupe_tar_keep_largest_file_per_member(tar, None)
    True
    >>> with tarfile.open(tar, "w") as tf:
    ...   info = tarfile.TarInfo("c401/1700000000")
    ...   info.size = 6
    ...   tf.addfile(info, io.BytesIO(b"hello!"))
    >>> before = os.stat(tar).st_mtime_ns
    >>> dedupe_tar_keep_largest_file_per_member(tar, None)
    True
    >>> os.stat(tar).st_mtime_ns == before, sorted(os.listdir(d))
    (True, ['2024-01-02.tar'])
    >>> shutil.rmtree(d)
  """
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
  )

  if not os.path.isfile(tar_path):
    return True
  tmp_path = f"{tar_path}.dedupe.tmp"
  try:
    if os.path.exists(tmp_path):
      os.remove(tmp_path)
  except OSError:
    pass
  try:
    # tar_sealing: discover and append dispatch skip this tar instead of
    # waiting 60 s per file on the write lock (hpcperfstats02 2026-11-05).
    with file_write_lock(tar_path), tar_sealing(tar_path):
      recover_interrupted_append(tar_path, log_fn=log_fn)
      if not _rewrite_daily_tar_largest_member_wins(
        tar_path,
        tmp_path,
        tgz_archive_dir=tgz_archive_dir,
        yield_phase=yield_phase,
        skip_without_duplicates=True,
      ):
        return True
      if not verify_tar_archive_readable(
        tmp_path
      ) or not _rewrite_keeps_source_member_names(tar_path, tmp_path):
        with contextlib.suppress(OSError):
          os.remove(tmp_path)
        return False
      os.replace(tmp_path, tar_path)
    invalidate_after_daily_tar_mutation(
      tar_path,
      reason="dedupe_tar_keep_largest",
      log_fn=log_fn,
    )
    if log_fn:
      log_fn(
        f"Deduplicated archive (largest wins per path): {tar_path}",
        flush=True,
      )
    return True
  except DayCloseYieldError:
    try:
      if os.path.exists(tmp_path):
        os.remove(tmp_path)
    except OSError:
      pass
    raise
  except Exception:
    try:
      if os.path.exists(tmp_path):
        os.remove(tmp_path)
    except OSError:
      pass
    return False


def resolve_sealed_archive_path_for_ingest(
  archive_path_or_day: Any,
  daily_archive_dir: str = "",
) -> Any:
  """
  Return on-disk sealed path (``.tar.zst`` or legacy ``.tar.gz``) for ingest.

  Never returns uncompressed ``.tar``. Returns ``None`` when only ``.tar``
    exists
  or the day/path is missing (``sync_timedb_archive`` sealed-only backfill).

  Args:
    archive_path_or_day (Any): Archive path or day passed to this helper.
    daily_archive_dir (str): String for daily archive dir.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> resolve_sealed_archive_path_for_ingest(None, "x")  # doctest: +SKIP
  """
  token = str(archive_path_or_day or "").strip()
  if not token:
    return None
  fmt = detect_compressed_format(token)
  if fmt in ("zst", "gz"):
    return _resolve_sealed_daily_archive_path(token)
  if _DAILY_ISO_DATE_RE.fullmatch(token):
    if not daily_archive_dir:
      return None
    ref_tar = daily_tar_path_for_calendar_day(daily_archive_dir, token)
  else:
    ref_tar = daily_tar_path_from_compressed(token)
  canonical = normalize_daily_compressed_path(ref_tar)
  sealed = _resolve_sealed_daily_archive_path(canonical)
  if sealed:
    return sealed
  if os.path.isfile(ref_tar):
    return None
  return None


def _iter_sealed_daily_archive_spooled_members(
  sealed_path: str,
  spool_root: str,
  *,
  max_bytes: int,
  on_member_skipped: Any | None = None,
) -> Iterator[tuple[str, str]]:
  """
  Yield ``(member_name, spool_path)`` via GNU ``tar tvf`` + one ``tar -x``.

  Caller must hold any required read lock around the full iteration. Oversize
  members and ``.vN`` preservation copies (``PRESERVED_COPY_SUFFIX_RE``) are
  skipped (and ``on_member_skipped`` invoked for each when provided); the
  preservation-copy skip is logged once per day. Every other member is
  extracted in one pass over the archive (``_extract_member_copies``, admitted
  by ``archive_space_admit`` for their summed sizes), then moved into the
  spool and yielded in listing order; a member the pass did not produce is
  skipped. The extract directory is removed when the iteration ends or is
  closed.

  Args:
    sealed_path (str): Sealed ``.tar.zst`` / ``.tar.gz`` path.
    spool_root (str): Directory for extracted member files.
    max_bytes (int): Skip members larger than this when ``max_bytes > 0``.
    on_member_skipped (Any | None): Optional callback for each skipped member.

  Yields:
    Iterator[tuple[str, str]]: Member archive name and absolute spool path.

  Raises:
    RuntimeError: When GNU ``tar tvf`` fails for the sealed archive, or
      ``archive_space_admit`` refuses the extract (``env:ENOSPC``).

  Examples:
    >>> list(
    ...   _iter_sealed_daily_archive_spooled_members(
    ...     "/missing.tar.zst", "/tmp", max_bytes=0
    ...   )
    ... )  # doctest: +SKIP
    []
  """
  tvf_rows, rc, stderr_text = _run_gnu_tvf_file_members(
    sealed_path,
    archive_threads=True,
  )
  if rc != 0:
    raise RuntimeError(
      f"gnu tar tvf failed for sealed extract rc={rc} stderr={stderr_text!r}",
    )
  from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
    PRESERVED_COPY_SUFFIX_RE,
  )

  size_by_name: dict[str, int] = {}
  preserved_n = 0
  for name, size_i in tvf_rows:
    if PRESERVED_COPY_SUFFIX_RE.search(get_tar_member_name(name)):
      # A .vN preservation copy holds data the raw's live ingest already
      # wrote; ingesting it again would be a second ingest of the segment.
      preserved_n += 1
      continue
    prev = size_by_name.get(name)
    size_int = int(size_i)
    if prev is None or size_int > prev:
      size_by_name[name] = size_int
  if preserved_n:
    day = os.path.basename(str(sealed_path)).split(".", 1)[0]
    _log_once_per_key(
      _PRESERVED_SKIP_LOG_STATE,
      day,
      f"sync_timedb_archive: skipped preserved copies day={day} "
      f"n={preserved_n} archive={sealed_path}",
      interval_s=_PRESERVED_SKIP_LOG_INTERVAL_S,
      log_fn=log_print,
    )
    if on_member_skipped is not None:
      for _ in range(preserved_n):
        on_member_skipped()
  wanted = {
    name: size
    for name, size in size_by_name.items()
    if not (max_bytes > 0 and size > max_bytes)
  }
  need = sum(wanted.values())
  with archive_space_reserved(
    sealed_path, need, op="ingest_spool_extract"
  ) as admitted:
    if wanted and not admitted:
      day = os.path.basename(str(sealed_path)).split(".", 1)[0]
      raise RuntimeError(
        f"sealed extract refused env:ENOSPC day={day} need_bytes={need} "
        f"archive={sealed_path}: the archive filesystem lacks space to "
        "extract the day's members; rerun the sealed-archive ingest for "
        "this day once space frees",
      )
    work, _tree, found = _extract_member_copies(sealed_path, wanted, spool_root)
    try:
      for member_name, size_int in size_by_name.items():
        extracted = found.get(member_name, "")
        if member_name not in wanted:
          log_print(
            f"sync_timedb_archive: skip oversize member {member_name} "
            f"({size_int} bytes > {max_bytes})",
            flush=True,
          )
        if not extracted:
          if on_member_skipped is not None:
            on_member_skipped()
          continue
        dest = os.path.join(
          spool_root, _member_spool_relative_path(member_name)
        )
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        os.replace(extracted, dest)
        yield member_name, dest
    finally:
      shutil.rmtree(work, ignore_errors=True)


def _archive_ingest_spool_root(sealed_path: str) -> str:
  """
  Create and return the spool for sealed members: beside the sealed archive.

  The spool is always ``.sync_archive_ingest_spool`` in the sealed archive's
  directory, where the dead-scratch sweep finds crash leftovers.

  Args:
    sealed_path (str): Sealed daily ``.tar.zst`` / ``.tar.gz`` path.

  Returns:
    str: Spool directory path (created when missing).

  Examples:
    >>> import os, tempfile
    >>> root = _archive_ingest_spool_root(
    ...   os.path.join(tempfile.mkdtemp(), "2026-01-01.tar.zst")
    ... )
    >>> os.path.basename(root)
    '.sync_archive_ingest_spool'
  """
  root = os.path.join(
    os.path.dirname(os.path.abspath(sealed_path)),
    ".sync_archive_ingest_spool",
  )
  os.makedirs(root, exist_ok=True)
  return root


def _member_spool_relative_path(member_name: Any) -> Any:
  """
  Return a relative path with host/filename shape for ``parse_stats_file_path``.

  Args:
    member_name (Any): Member name passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _member_spool_relative_path(None)  # doctest: +SKIP
  """
  member_name = member_name.lstrip("/").replace("\\", "/")
  parts = member_name.split("/")
  if len(parts) >= 2:
    return member_name
  return os.path.join("_archive", member_name)


def iter_sealed_daily_archive_member_paths(
  sealed_path: str,
  on_member_skipped: Any | None = None,
) -> Iterator[Any]:
  """
  Yield ``(member_name, path_on_disk)`` for path-only ingest (enables streaming.

    parse).

  Each tar member is spooled under ``.sync_archive_ingest_spool`` beside
  the sealed archive. Callers must remove ``path_on_disk`` after ingest.
  ``on_member_skipped`` is invoked once per member not yielded (oversize,
    unreadable).

  Args:
    sealed_path (str): String for sealed path.
    on_member_skipped (Any | None): One of ``Any``, ``None``.

  Yields:
    Iterator[Any]: Value produced by this call (type depends on inputs).

  Raises:
    FileNotFoundError: Raised when ``iter_sealed_daily_archive_member_paths``
    hits a ``FileNotFoundError`` failure path.
    ValueError: Raised when ``iter_sealed_daily_archive_member_paths`` hits a
    ``ValueError`` failure path.

  Examples:
    The checks run on the first ``next()``:

    >>> next(
    ...   iter_sealed_daily_archive_member_paths("/d/2024-01-02.tar")
    ... )  # doctest: +ELLIPSIS +NORMALIZE_WHITESPACE
    Traceback (most recent call last):
    ...
    ValueError: sync_timedb_archive requires sealed archive
      (.tar.zst or .tar.gz): /d/2024-01-02.tar
    >>> next(
    ...   iter_sealed_daily_archive_member_paths(
    ...     "/nonexistent/2024-01-02.tar.zst"
    ...   )
    ... )
    Traceback (most recent call last):
    ...
    FileNotFoundError: /nonexistent/2024-01-02.tar.zst
  """
  fmt = detect_compressed_format(sealed_path)
  if fmt not in ("zst", "gz"):
    raise ValueError(
      f"sync_timedb_archive requires sealed archive (.tar.zst or .tar.gz): {sealed_path}",
    )
  if not os.path.isfile(sealed_path):
    raise FileNotFoundError(sealed_path)
  max_bytes = cfg.get_sync_ingest_max_file_read_bytes()
  spool_root = _archive_ingest_spool_root(sealed_path)
  with file_read_lock_wait(sealed_path):
    yield from _iter_sealed_daily_archive_spooled_members(
      sealed_path,
      spool_root,
      max_bytes=max_bytes,
      on_member_skipped=on_member_skipped,
    )


def iter_archive_ingest_tasks(
  archive_paths: Any,
  daily_archive_dir: str = "",
) -> Iterator[Any]:
  """
  Yield ``(STREAM_ARCHIVE_TASK, sealed_path)`` for resolved sealed archives.

  Args:
    archive_paths (Any): Iterable of filesystem paths as strings.
    daily_archive_dir (str): String for daily archive dir.

  Yields:
    Iterator[Any]: Value produced by this call (type depends on inputs).

  Examples:
    >>> iter_archive_ingest_tasks(None, "x")  # doctest: +SKIP
  """
  seen = set()
  for path in archive_paths or []:
    sealed = resolve_sealed_archive_path_for_ingest(path, daily_archive_dir)
    if not sealed:
      log_print(
        f"sync_timedb_archive: skipped_tar_only (no sealed archive): {path}",
        flush=True,
      )
      continue
    norm = os.path.normpath(sealed)
    if norm in seen:
      continue
    seen.add(norm)
    yield (STREAM_ARCHIVE_TASK, sealed)


def iter_daily_sealed_archive_calendar_days(
  daily_archive_dir: str,
) -> Iterator[Any]:
  """
  Yield ``date`` objects for days with ``.tar.zst`` or legacy ``.tar.gz`` on.

    disk.

  Args:
    daily_archive_dir (str): String for daily archive dir.

  Yields:
    Iterator[Any]: Value produced by this call (type depends on inputs).

  Examples:
    >>> iter_daily_sealed_archive_calendar_days("x")  # doctest: +SKIP
  """
  if not daily_archive_dir or not os.path.isdir(daily_archive_dir):
    return
  day_tokens = set()
  try:
    names = os.listdir(daily_archive_dir)
  except OSError:
    return
  for name in names:
    if _DAILY_ZST_BASENAME_RE.match(name) or _DAILY_GZ_BASENAME_RE.match(name):
      day_tokens.add(name[:10])
  for day_str in sorted(day_tokens):
    try:
      yield datetime.strptime(day_str, "%Y-%m-%d").date()
    except ValueError:
      continue


def collect_sealed_daily_archive_paths_in_range(
  daily_archive_dir: str,
  startdate: Any,
  enddate: Any,
) -> Any:
  """
  Return ``(sealed_paths, skipped_tar_only_count)`` for the date range.

  ``startdate`` may be ``'all'`` to scan every sealed day under
    ``daily_archive_dir``.
  Calendar-day ranges are inclusive on both ends.

  Args:
    daily_archive_dir (str): String for daily archive dir.
    startdate (Any): Time value (``datetime``, ISO string, sentinel, or
    ``None``).
    enddate (Any): Time value (``datetime``, ISO string, sentinel, or
    ``None``).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> d = tempfile.mkdtemp()
    >>> for name in ("2024-01-02.tar.zst", "2024-01-03.tar"):
    ...   open(os.path.join(d, name), "wb").close()
    >>> paths, tar_only = collect_sealed_daily_archive_paths_in_range(
    ...   d, date(2024, 1, 1), date(2024, 1, 3)
    ... )  # doctest: +ELLIPSIS +NORMALIZE_WHITESPACE
    [...] sync_timedb_archive: skipped_tar_only (unsealed day):
      ...2024-01-03.tar
    >>> [os.path.basename(p) for p in paths], tar_only
    (['2024-01-02.tar.zst'], 1)
    >>> paths, tar_only = collect_sealed_daily_archive_paths_in_range(
    ...   d, "all", None
    ... )
    >>> [os.path.basename(p) for p in paths], tar_only
    (['2024-01-02.tar.zst'], 0)
    >>> shutil.rmtree(d)
  """
  from hpcperfstats.dbload.lib.date_utils import daterange

  paths = []
  skipped_tar_only = 0
  if startdate == "all":
    for day in iter_daily_sealed_archive_calendar_days(daily_archive_dir):
      sealed = resolve_sealed_archive_path_for_ingest(
        day.strftime("%Y-%m-%d"),
        daily_archive_dir,
      )
      if sealed:
        paths.append(sealed)
    return paths, skipped_tar_only

  start_dt = startdate
  end_dt = enddate
  if isinstance(start_dt, date) and not isinstance(start_dt, datetime):
    start_dt = datetime.combine(start_dt, datetime.min.time())
  if isinstance(end_dt, date) and not isinstance(end_dt, datetime):
    end_dt = datetime.combine(end_dt, datetime.min.time())

  for day_dt in daterange(start_dt, end_dt, inclusive_end=True):
    day_iso = day_dt.strftime("%Y-%m-%d")
    ref_tar = daily_tar_path_for_calendar_day(daily_archive_dir, day_iso)
    sealed = resolve_sealed_archive_path_for_ingest(day_iso, daily_archive_dir)
    if sealed:
      paths.append(sealed)
    elif os.path.isfile(ref_tar):
      skipped_tar_only += 1
      log_print(
        f"sync_timedb_archive: skipped_tar_only (unsealed day): {ref_tar}",
        flush=True,
      )
  return paths, skipped_tar_only


def parse_archive_date_from_daily_tar_path(tar_path: str) -> Any:
  """
  Return date from ``YYYY-MM-DD.tar`` basename, or None if not matched.

  Args:
    tar_path (str): String for tar path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> parse_archive_date_from_daily_tar_path("x")  # doctest: +SKIP
  """
  return calendar_date_from_daily_tar_path(tar_path)


def is_daily_tar_sealed_dirty(
  tar_path: str,
  zst_path: str,
  gz_path: str,
) -> Any:
  """
  True if ``.tar`` should be re-sealed to ``.tar.zst`` (zst missing/stale or.

    only legacy gz).

  Args:
    tar_path (str): String for tar path.
    zst_path (str): String for zst path.
    gz_path (str): String for gz path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> is_daily_tar_sealed_dirty("x", "x", "x")  # doctest: +SKIP
  """
  if not os.path.isfile(tar_path):
    return False
  if os.path.isfile(zst_path):
    try:
      return os.path.getmtime(tar_path) > os.path.getmtime(zst_path)
    except OSError:
      return True
  if os.path.isfile(gz_path) and not os.path.isfile(zst_path):
    return True
  if not os.path.exists(zst_path):
    return True
  try:
    return os.path.getmtime(tar_path) > os.path.getmtime(zst_path)
  except OSError:
    return True


def should_seal_daily_tar(
  tar_path: str,
  zst_path: str,
  idle_seconds: int,
  today_local_date: Any,
  seal_immediately_if_dirty: bool = False,
  gz_path: Any | None = None,
) -> Any:
  """
  Whether to seal now: dirty tar/zst pair and idle / prior-day rules.

  If ``seal_immediately_if_dirty`` (e.g. end of a sync_timedb ingest pass), any
  dirty pair is sealed regardless of idle. Otherwise today's archive waits until
  ``idle_seconds`` after its last mtime (prior calendar days seal when dirty).

  Args:
    tar_path (str): String for tar path.
    zst_path (str): String for zst path.
    idle_seconds (int): Integer value for idle seconds.
    today_local_date (Any): Today local date passed to this helper.
    seal_immediately_if_dirty (bool): Boolean flag for seal immediately if
    dirty.
    gz_path (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> should_seal_daily_tar("x", "x", 0, None, True, None)  # doctest: +SKIP
  """
  if gz_path is None:
    _zst, gz_path = compressed_sibling_paths(tar_path)
  if not is_daily_tar_sealed_dirty(tar_path, zst_path, gz_path):
    return False
  if seal_immediately_if_dirty:
    return True
  archive_date = parse_archive_date_from_daily_tar_path(tar_path)
  tar_mtime_age = time.time() - os.path.getmtime(tar_path)
  if archive_date is not None and archive_date < today_local_date:
    return True
  return tar_mtime_age >= float(idle_seconds)


def iter_daily_tar_paths(daily_archive_dir: str) -> Iterator[Any]:
  """
  Yield paths to ``YYYY-MM-DD.tar`` under ``daily_archive_dir``.

  Args:
    daily_archive_dir (str): String for daily archive dir.

  Yields:
    Iterator[Any]: Value produced by this call (type depends on inputs).

  Examples:
    >>> iter_daily_tar_paths("x")  # doctest: +SKIP
  """
  try:
    names = os.listdir(daily_archive_dir)
  except OSError:
    return
  for name in names:
    if _DAILY_TAR_BASENAME_RE.match(name):
      yield os.path.join(daily_archive_dir, name)


def parse_archive_date_from_daily_gz_path(gz_path: str) -> Any:
  """
  Return date from ``YYYY-MM-DD.tar.gz`` basename, or None if not matched.

  Args:
    gz_path (str): String for gz path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> parse_archive_date_from_daily_gz_path("x")  # doctest: +SKIP
  """
  base = os.path.basename(gz_path)
  if not _DAILY_GZ_BASENAME_RE.match(base):
    return None
  try:
    return datetime.strptime(base[:10], "%Y-%m-%d").date()
  except ValueError:
    return None


class ArchiveMemberDigest(NamedTuple):
  """
  One regular-file member of a streamed archive, with its content hash.

  Attributes:
    key: Member key (``<node>/<epoch>``, ``get_tar_member_name``).
    name: Member name as stored in the archive.
    size: Byte size from the header (equal to the bytes read).
    mtime: Header modification time (seconds, float).
    sha256: Hex SHA-256 of the member bytes.
  """

  key: str
  name: str
  size: int
  mtime: float
  sha256: str


class ArchiveStreamDigest(NamedTuple):
  """
  Whole-stream hash and ordered member listing of one decompressed archive.

  Attributes:
    stream_sha256: Hex SHA-256 of the complete decompressed tar stream.
    members: Regular-file members in archive order, duplicates included.
  """

  stream_sha256: str
  members: tuple[ArchiveMemberDigest, ...]


class MemberCopy(NamedTuple):
  """
  One candidate copy of a member key for the shared largest-wins rule.

  Attributes:
    size: Byte size.
    mtime: Header modification time (seconds); 0.0 when unknown.
    sha256: Hex SHA-256, or ``""`` when the caller compared sizes only.
    source: Archive the copy lives in: ``zst``, ``gz`` or ``tar``.
    index: Position in its archive (later duplicates break size ties).
    name: Stored member name.
  """

  size: int
  mtime: float
  sha256: str
  source: str
  index: int
  name: str


class _HashingTeeReader:
  """
  File-like reader that hashes every byte read and can copy it to a sink.

  ``tarfile`` stream mode reads through it, so the whole-stream SHA-256 and
  the byte count cover exactly the bytes the tar parser saw; ``drain`` reads
  the rest (end-of-archive padding) so the hash covers the full stream.

  Attributes:
    nbytes: Bytes read so far (the progress counter of the idle watchdog).
    _raw: Wrapped binary pipe.
    _sink: Binary writer that receives a copy of every byte, or None.
    _hash: Running SHA-256 of every byte read.
  """

  def __init__(self, raw: Any, sink: Any | None = None) -> None:
    """
    Wrap ``raw`` (a binary pipe) and optionally tee into ``sink``.

    Args:
      raw (Any): Binary file object with ``read``.
      sink (Any | None): Binary file object with ``write``, or None.

    Returns:
      None

    Examples:
      >>> import io
      >>> _HashingTeeReader(io.BytesIO(b"ab")).read(1)
      b'a'
    """
    self._raw = raw
    self._sink = sink
    self._hash = hashlib.sha256()
    self.nbytes = 0

  def read(self, size: int = -1) -> bytes:
    """
    Read up to ``size`` bytes, hash them and copy them to the sink.

    Args:
      size (int): Maximum bytes; negative reads to EOF.

    Returns:
      bytes: The bytes read (empty at EOF).

    Examples:
      >>> import io
      >>> _HashingTeeReader(io.BytesIO(b"ab")).read()
      b'ab'
    """
    data = (
      self._raw.read(size)
      if size is not None and size >= 0
      else (self._raw.read())
    )
    if data:
      self._hash.update(data)
      self.nbytes += len(data)
      if self._sink is not None:
        self._sink.write(data)
    return data

  def drain(self) -> None:
    """
    Read and hash everything left in the stream.

    Returns:
      None

    Examples:
      >>> import io
      >>> r = _HashingTeeReader(io.BytesIO(b"abc"))
      >>> r.drain()
      >>> r.nbytes
      3
    """
    while self.read(_GZ_STREAM_CHUNK):
      pass

  def hexdigest(self) -> str:
    """
    Return the SHA-256 of every byte read so far.

    Returns:
      str: Hex digest.

    Examples:
      >>> import io
      >>> len(_HashingTeeReader(io.BytesIO(b"")).hexdigest())
      64
    """
    return self._hash.hexdigest()


def file_identity(path: str) -> tuple[int, int, int, int] | None:
  """
  Return ``(st_dev, st_ino, st_size, st_mtime_ns)`` of ``path``, or None.

  The gz unlink gate snapshots this before a proof and rechecks it under the
  write lock, so a file replaced or rewritten in between is never unlinked.

  Args:
    path (str): File path.

  Returns:
    tuple[int, int, int, int] | None: Identity, or None when missing.

  Examples:
    >>> file_identity("/nonexistent/2026-01-01.tar.gz") is None
    True
  """
  try:
    st = os.stat(path)
  except OSError:
    return None
  return (int(st.st_dev), int(st.st_ino), int(st.st_size), st.st_mtime_ns)


def _decompress_argv(path: str) -> list[str]:
  """
  Return the argv that writes the uncompressed tar stream of ``path``.

  The format comes from the file's magic bytes, not its name, so temps
  (``<day>.tar.zst.gz2zst.tmp``, ``.gzmerge.tmp``) read correctly:
  gzip -> ``zstd -dc --format=gzip``, anything else that is not zstd -> an
  uncompressed tar (``cat``), zstd (or unreadable) -> ``zstd -dc``.

  Args:
    path (str): Archive path.

  Returns:
    list[str]: Argv.

  Examples:
    >>> _decompress_argv("/nonexistent/2026-01-01.tar.zst")[1:3]
    ['-dc', '-q']
  """
  try:
    with open(path, "rb") as fh:
      magic = fh.read(4)
  except OSError:
    magic = _ZSTD_MAGIC
  if magic[:2] == _GZIP_MAGIC:
    return [zstd_executable(), "-dc", "-q", "--format=gzip", "--", str(path)]
  if magic != _ZSTD_MAGIC:
    return ["cat", "--", str(path)]
  return [zstd_executable(), "-dc", "-q", "--", str(path)]


@contextlib.contextmanager
def _archive_member_stream(
  path: str,
  *,
  sink: Any | None = None,
  stage: str = "migrate_legacy_gz",
  idle_s: float | None = None,
) -> Iterator[tuple[tarfile.TarFile, _HashingTeeReader]]:
  """
  Open one decompressed archive as a ``tarfile`` stream with fail-closed exit.

  Spawns the reader ``_decompress_argv`` picks from the magic bytes
  (``zstd -dc``, ``--format=gzip`` for gzip, ``cat`` for an uncompressed
  tar) and parses its stdout with ``tarfile`` stream mode
  through a hashing reader. A watchdog thread kills the child when the byte
  count stops advancing for ``idle_s``. On a clean exit of the ``with`` block
  the rest of the stream is drained (so the reader's hash covers it) and a
  nonzero exit or an idle kill raises; any exception inside the block kills
  the child first.

  Args:
    path (str): Archive to read.
    sink (Any | None): Binary writer that receives every decompressed byte.
    stage (str): Progress SOP stage token.
    idle_s (float | None): Idle window; None reads ``sync_ingest_stall_idle_s``.

  Yields:
    tuple[tarfile.TarFile, _HashingTeeReader]: The stream and its reader.

  Raises:
    RuntimeError: The child exited nonzero.
    ProgressIdleError: The stream made no progress for ``idle_s``.
    Exception: Whatever the ``with`` body raised, after the child is killed.

  Examples:
    >>> with _archive_member_stream("/nonexistent.tar.zst") as (
    ...   tf,
    ...   r,
    ... ):  # doctest: +SKIP
    ...   pass
  """
  from hpcperfstats.dbload.lib.sync_timedb_progress_io import (
    ProgressIdleError,
    _kill_process_group,
    log_progress_sop,
  )

  window = float(
    cfg.get_sync_ingest_stall_idle_s() if idle_s is None else idle_s
  )
  with tempfile.TemporaryFile() as err:
    proc = subprocess.Popen(
      _decompress_argv(path),
      stdout=subprocess.PIPE,
      stderr=err,
      start_new_session=True,
    )
    reader = _HashingTeeReader(proc.stdout, sink)
    finished = threading.Event()
    stalled = threading.Event()

    def _watch() -> None:
      """
      Kill the decompressor when ``reader.nbytes`` stops advancing.

      Returns:
        None

      Examples:
        >>> # nested watchdog; started by _archive_member_stream
        >>> None is None
        True
      """
      from hpcperfstats.dbload.lib.daemon_telemetry import note_thread_start

      note_thread_start("gz-gate-stream-watch")
      last, last_mono = reader.nbytes, time.monotonic()
      while not finished.wait(1.0):
        now = time.monotonic()
        advancing = reader.nbytes > last
        if advancing:
          last, last_mono = reader.nbytes, now
        log_progress_sop(
          stage=stage,
          path=str(path),
          advancing=advancing,
          idle_s=now - last_mono,
          last_progress=last_mono,
          metric="bytes",
        )
        if window > 0 and now - last_mono >= window:
          stalled.set()
          _kill_process_group(proc)
          return

    watcher = threading.Thread(
      target=_watch, name="gz-gate-stream-watch", daemon=True
    )
    watcher.start()
    try:
      with tarfile.open(
        fileobj=reader, mode="r|", bufsize=_GZ_STREAM_CHUNK
      ) as tf:
        yield tf, reader
      reader.drain()
      rc = proc.wait()
    except BaseException:
      _kill_process_group(proc)
      raise
    finally:
      finished.set()
      watcher.join(timeout=5.0)
      with contextlib.suppress(OSError):
        proc.stdout.close()
    if stalled.is_set():
      raise ProgressIdleError(
        f"archive stream idle stall stage={stage} path={path}",
        idle_s=window,
        path=str(path),
      )
    if rc != 0:
      err.seek(0)
      tail = err.read()[-500:].decode(errors="replace").strip()
      raise RuntimeError(f"archive stream {path} exited {rc}: {tail}")


def _hash_member(tf: tarfile.TarFile, member: tarfile.TarInfo) -> str:
  """
  Return the SHA-256 of one regular member's bytes, refusing a short read.

  Args:
    tf (tarfile.TarFile): Open stream positioned at ``member``.
    member (tarfile.TarInfo): Regular-file member.

  Returns:
    str: Hex digest.

  Raises:
    RuntimeError: Fewer bytes than the header size were read.

  Examples:
    >>> _hash_member(None, None)  # doctest: +SKIP
  """
  digest = hashlib.sha256()
  got = 0
  fh = tf.extractfile(member)
  while chunk := fh.read(_GZ_STREAM_CHUNK):
    digest.update(chunk)
    got += len(chunk)
  if got != member.size:
    raise RuntimeError(
      f"short member {member.name}: {got} of {member.size} bytes"
    )
  return digest.hexdigest()


def stream_archive_member_digests(
  path: str,
  *,
  sink: Any | None = None,
  checkpoint: Callable[[], None] | None = None,
  stage: str = "migrate_legacy_gz",
  idle_s: float | None = None,
) -> ArchiveStreamDigest:
  """
  Decompress ``path`` once and hash the stream and every regular member.

  One T2 read (``_archive_member_stream``), the same contract as the offline
  ``migrate_daily_archive_gz_to_zst.sh`` member hasher. With ``sink`` every
  decompressed byte is also written there (the convert's compressor stdin).
  Fails closed: a nonzero ``zstd`` exit (CRC, length or frame checksum
  error), a tar parse error, a short member, or no progress for ``idle_s``.

  Args:
    path (str): Archive to read.
    sink (Any | None): Binary writer that receives every decompressed byte.
    checkpoint (Callable[[], None] | None): Called once per member (day_close
      yield poll); may raise to stop the stream.
    stage (str): Progress SOP stage token.
    idle_s (float | None): Idle window; None reads the INI value.

  Returns:
    ArchiveStreamDigest: Stream hash and ordered member listing.

  Raises:
    RuntimeError: ``zstd`` exited nonzero, or a member was short.
    tarfile.TarError: The decompressed bytes are not a valid tar.

  Examples:
    >>> stream_archive_member_digests("/nonexistent.tar.zst")  # doctest: +SKIP
  """
  members: list[ArchiveMemberDigest] = []
  with _archive_member_stream(path, sink=sink, stage=stage, idle_s=idle_s) as (
    tf,
    reader,
  ):
    for member in tf:
      if checkpoint is not None:
        checkpoint()
      if not member.isreg():
        continue
      members.append(
        ArchiveMemberDigest(
          get_tar_member_name(member.name),
          member.name,
          int(member.size),
          float(member.mtime),
          _hash_member(tf, member),
        )
      )
  return ArchiveStreamDigest(reader.hexdigest(), tuple(members))


def stream_member_prefix_digests(
  path: str, wanted: dict[str, set[int]]
) -> dict[tuple[str, int], str]:
  """
  Hash the first N bytes of the largest copy of each wanted member key.

  The DL-3 prefix proof (``raw_member_coverage``): a raw file of N bytes is
  covered by a larger archived copy only when that copy's first N bytes
  hash to the raw's sha256. The largest copy per key is the one the member
  maps report (on a size tie the later copy, as dedupe keeps). An
  uncompressed tar is read with seeks over member data (T1); a ``.tar.zst``
  / ``.tar.gz`` is one decompress stream (T2). Runs on the sealed-member-map
  worker under a seal slot, never on a delete, claim or ingest path.

  Args:
    path (str): Archive to read.
    wanted (dict[str, set[int]]): Member key -> prefix lengths (raw sizes).

  Returns:
    dict[tuple[str, int], str]: ``(key, length) -> sha256`` for every wanted
    length not above the largest copy's size.

  Raises:
    RuntimeError: ``zstd`` exited nonzero, or a member was short.
    tarfile.TarError: The archive is not a valid tar.

  Examples:
    >>> stream_member_prefix_digests("/nonexistent.tar.zst", {})
    ... # doctest: +SKIP
  """
  best: dict[str, tuple[int, dict[int, str]]] = {}

  def _scan(tf: tarfile.TarFile) -> None:
    """
    Record prefix hashes of each wanted key's largest copy in ``tf``.

    Args:
      tf (tarfile.TarFile): Open archive (seekable or stream mode).

    Returns:
      None

    Raises:
      RuntimeError: A wanted member was shorter than its header size.

    Examples:
      >>> # nested scan of stream_member_prefix_digests
      >>> None is None
      True
    """
    for member in tf:
      key = get_tar_member_name(member.name) if member.isreg() else None
      lengths = wanted.get(key) if key else None
      if not lengths or member.size < best.get(key, (-1, {}))[0]:
        continue
      fh = tf.extractfile(member)
      digest, done, hashes = hashlib.sha256(), 0, {}
      for n in sorted(x for x in lengths if x <= member.size):
        while done < n:
          chunk = fh.read(min(_GZ_STREAM_CHUNK, n - done))
          if not chunk:
            raise RuntimeError(f"short member {member.name} at {done}")
          digest.update(chunk)
          done += len(chunk)
        hashes[n] = digest.copy().hexdigest()
      best[key] = (int(member.size), hashes)

  if _decompress_argv(path)[0] == "cat":
    with tarfile.open(path, mode="r:") as tf:
      _scan(tf)
  else:
    with _archive_member_stream(path, stage="dl3_prefix") as (tf, _reader):
      _scan(tf)
  return {(k, n): sha for k, (_s, h) in best.items() for n, sha in h.items()}


def choose_largest_member(prev: MemberCopy, cand: MemberCopy) -> bool:
  """
  Return True when ``cand`` replaces ``prev`` as the kept copy of one key.

  The one member rule for gz merges, seal-guard merges, reconcile and dedupe:
  the larger size wins. On a size tie inside one archive the later copy wins
  (dedupe order). Across archives an equal hash keeps the zst copy (no
  change); otherwise the newer member mtime wins, and an equal mtime keeps
  the zst copy.

  Args:
    prev (MemberCopy): Copy kept so far.
    cand (MemberCopy): Copy being considered.

  Returns:
    bool: True when ``cand`` wins.

  Examples:
    >>> a = MemberCopy(5, 1.0, "x", "zst", 0, "h/1")
    >>> b = MemberCopy(5, 2.0, "y", "gz", 0, "h/1")
    >>> choose_largest_member(a, b)
    True
    >>> choose_largest_member(a, b._replace(mtime=1.0))
    False
  """
  if cand.size != prev.size:
    return cand.size > prev.size
  if cand.source == prev.source:
    return cand.index > prev.index
  if cand.sha256 and cand.sha256 == prev.sha256:
    return cand.source == "zst"
  if cand.mtime != prev.mtime:
    return cand.mtime > prev.mtime
  return cand.source == "zst"


def chosen_member_copies(
  *sources: tuple[str, ArchiveStreamDigest],
) -> tuple[dict[str, MemberCopy], int]:
  """
  Apply ``choose_largest_member`` per key across one or more archives.

  Args:
    *sources (tuple[str, ArchiveStreamDigest]): ``(source, digest)`` pairs;
      ``source`` is ``zst``, ``gz`` or ``tar``.

  Returns:
    tuple[dict[str, MemberCopy], int]: Chosen copy per key, and how many keys
    were settled by the equal-size, equal-mtime, different-hash zst rule.

  Examples:
    >>> d = ArchiveStreamDigest(
    ...   "s", (ArchiveMemberDigest("h/1", "a/h/1", 3, 0.0, "x"),)
    ... )
    >>> sorted(chosen_member_copies(("gz", d))[0])
    ['h/1']
  """
  chosen: dict[str, MemberCopy] = {}
  ties: set[str] = set()
  for source, digest in sources:
    for index, m in enumerate(digest.members):
      cand = MemberCopy(m.size, m.mtime, m.sha256, source, index, m.name)
      prev = chosen.get(m.key)
      if prev is None:
        chosen[m.key] = cand
        continue
      full_tie = (
        prev.source != source
        and prev.size == cand.size
        and prev.mtime == cand.mtime
        and prev.sha256 != cand.sha256
      )
      if choose_largest_member(prev, cand):
        chosen[m.key] = cand
      if full_tie:
        ties.add(m.key)
  return chosen, len(ties)


def _log_once_per_key(
  state: dict[str, list[float]],
  key: str,
  message: str,
  *,
  interval_s: float,
  log_fn: Any,
) -> None:
  """
  Log ``message`` once per ``key`` per ``interval_s`` with ``suppressed_n=``.

  The first call for a key always logs (no monotonic-clock warm-up).

  Args:
    state (dict[str, list[float]]): ``key -> [last_log_mono, suppressed]``.
    key (str): Rate-limit key (for example a gz path plus its identity).
    message (str): Log line.
    interval_s (float): Minimum seconds between lines for one key.
    log_fn (Any): Logger; None drops the line.

  Returns:
    None

  Examples:
    >>> out = []
    >>> s = {}
    >>> for _ in range(3):
    ...   _log_once_per_key(
    ...     s, "k", "m", interval_s=60, log_fn=lambda m, **k: out.append(m)
    ...   )
    >>> out
    ['m']
  """
  now = time.monotonic()
  entry = state.get(key)
  if entry is not None and now - entry[0] < interval_s:
    entry[1] += 1
    return
  suppressed = int(entry[1]) if entry is not None else 0
  state[key] = [now, 0.0]
  if len(state) > _GZ_GATE_LOG_STATE_MAX:
    state.pop(next(iter(state)))
  if log_fn:
    suffix = f" suppressed_n={suppressed}" if suppressed else ""
    log_fn(f"{message}{suffix}", flush=True)


def _legacy_gz_kept(
  gz_path: str,
  reason: str,
  *,
  gz_identity: Any,
  log_fn: Any,
) -> bool:
  """
  Log ``ACTION_REQUIRED kind=legacy_gz_kept ERROR legacy gz kept`` once per
  gz identity and return False.

  Args:
    gz_path (str): The gz that stays on disk.
    reason (str): Why the gate refused.
    gz_identity (Any): Identity snapshot (rate-limit key).
    log_fn (Any): Logger.

  Returns:
    bool: Always False (the gz was not unlinked).

  Examples:
    >>> _legacy_gz_kept("/a.tar.gz", "test", gz_identity=None, log_fn=None)
    False
  """
  _log_once_per_key(
    _GZ_GATE_LOG_STATE,
    f"{gz_path}:{gz_identity}",
    f"{action_required_tag('legacy_gz_kept')}"
    f"ERROR legacy gz kept gz={gz_path} reason={reason}",
    interval_s=_GZ_GATE_LOG_INTERVAL_S,
    log_fn=log_fn,
  )
  return False


def _placed_matches_expected(
  placed: ArchiveStreamDigest,
  *,
  proof: str,
  expected: Any,
) -> str:
  """
  Return ``""`` when the placed zst proves ``expected``, else a reason.

  ``multiset`` (a convert, byte-identical): equal stream hash and an equal
  ordered ``(name, size, sha256)`` listing, duplicates included. ``chosen_set``
  (drop-only, merge): for every expected key the placed zst's own chosen copy
  has the expected size and hash.

  Args:
    placed (ArchiveStreamDigest): Pass-2 digest of the placed zst.
    proof (str): ``GZ_PROOF_MULTISET`` or ``GZ_PROOF_CHOSEN``.
    expected (Any): ``ArchiveStreamDigest`` (multiset) or
      ``dict[str, tuple[int, str]]`` key -> (size, sha256) (chosen set).

  Returns:
    str: Empty when proven, else the refusal reason.

  Examples:
    >>> d = ArchiveStreamDigest("s", ())
    >>> _placed_matches_expected(d, proof=GZ_PROOF_MULTISET, expected=d)
    ''
  """
  if proof == GZ_PROOF_MULTISET:
    if placed.stream_sha256 != expected.stream_sha256:
      return "pass2_stream_sha256_mismatch"
    listing = [(m.name, m.size, m.sha256) for m in placed.members]
    if listing != [(m.name, m.size, m.sha256) for m in expected.members]:
      return "pass2_listing_mismatch"
    return ""
  if proof != GZ_PROOF_CHOSEN:
    return f"unknown_proof:{proof}"
  placed_chosen, _ties = chosen_member_copies(("zst", placed))
  for key, (size, sha) in expected.items():
    have = placed_chosen.get(key)
    if have is None:
      return f"pass2_member_missing:{key}"
    if have.size != int(size) or have.sha256 != sha:
      return f"pass2_member_differs:{key}"
  return ""


def unlink_legacy_gz_verified(
  gz_path: str,
  zst_path: str,
  *,
  proof: str,
  gz_identity: tuple[int, int, int, int] | None,
  expected: Any,
  already_locked: bool = False,
  map_source: str | None = None,
  log_fn: Any = log_print,
  checkpoint: Callable[[], None] | None = None,
  before_unlink: Callable[[ArchiveStreamDigest], str] | None = None,
) -> bool:
  """
  The only code that may remove a daily legacy ``.tar.gz``.

  Every gz may be the last copy of its members, so the caller's pass 1 is
  not enough. The gate itself:

  1. Pass 2: snapshots the placed zst identity, then streams the zst again
     (fresh ``open`` by path; ``zstd -dc`` checks every frame checksum) and
     proves ``expected`` (``_placed_matches_expected``).
  2. Map: writes the sealed member map from the pass-2 listing, never
     earlier, when ``map_source`` is given or the zst has no valid map.
  3. Identity: under ``file_write_lock(gz)`` and then
     ``file_write_lock(zst)`` (the lock a seal takes to replace a zst)
     rechecks the gz identity from before pass 1 and the zst identity from
     pass 2, then unlinks the gz and fsyncs the directory.

  Any mismatch, error, timeout or missing file keeps the gz and logs
  ``ERROR legacy gz kept`` once per gz identity.

  Args:
    gz_path (str): Legacy daily ``YYYY-MM-DD.tar.gz``.
    zst_path (str): Sibling ``YYYY-MM-DD.tar.zst`` already placed.
    proof (str): ``GZ_PROOF_MULTISET`` (convert) or ``GZ_PROOF_CHOSEN``.
    gz_identity (tuple[int, int, int, int] | None): ``file_identity`` of the
      gz taken before the caller's pass 1.
    expected (Any): What pass 2 must prove (see
      ``_placed_matches_expected``).
    already_locked (bool): The caller holds the gz write lock.
    map_source (str | None): Sealed member map ``source`` to write
      (``gz_convert``, ``gz_merge``); None writes only when the map is
      invalid (``source=gz_drop``).
    log_fn (Any): Logger.
    checkpoint (Callable[[], None] | None): Per-member yield poll for the
      pass-2 stream.
    before_unlink (Callable[[ArchiveStreamDigest], str] | None): Runs after
      the map write and before the identity recheck with the pass-2 digest
      (the merge's kept-tar delete); a non-empty return keeps the gz.

  Returns:
    bool: True when the gz was unlinked.

  Examples:
    >>> unlink_legacy_gz_verified(
    ...   "/nonexistent/2026-01-01.tar.gz",
    ...   "/nonexistent/2026-01-01.tar.zst",
    ...   proof=GZ_PROOF_CHOSEN,
    ...   gz_identity=None,
    ...   expected={},
    ...   log_fn=None,
    ... )
    False
  """
  if gz_identity is None or file_identity(gz_path) != gz_identity:
    return _legacy_gz_kept(
      gz_path, "gz_identity_changed", gz_identity=gz_identity, log_fn=log_fn
    )
  zst_identity = file_identity(zst_path)
  zst_map_identity = archive_identity(zst_path)
  if zst_identity is None:
    return _legacy_gz_kept(
      gz_path, "zst_missing", gz_identity=gz_identity, log_fn=log_fn
    )
  try:
    placed = stream_archive_member_digests(zst_path, checkpoint=checkpoint)
  except (OSError, RuntimeError, tarfile.TarError) as exc:
    return _legacy_gz_kept(
      gz_path,
      f"pass2_read_failed:{type(exc).__name__}",
      gz_identity=gz_identity,
      log_fn=log_fn,
    )
  refusal = _placed_matches_expected(placed, proof=proof, expected=expected)
  if refusal:
    return _legacy_gz_kept(
      gz_path, refusal, gz_identity=gz_identity, log_fn=log_fn
    )
  if (
    map_source or sealed_members_lookup(zst_path, request_rebuild=False) is None
  ):
    sizes: dict[str, int] = {}
    for m in placed.members:
      sizes[m.key] = max(m.size, sizes.get(m.key, 0))
    write_sealed_member_map(
      zst_path,
      sizes,
      source=map_source or "gz_drop",
      identity=zst_map_identity,
    )
  if before_unlink is not None:
    refusal = before_unlink(placed)
    if refusal:
      return _legacy_gz_kept(
        gz_path, refusal, gz_identity=gz_identity, log_fn=log_fn
      )
  try:
    with (
      file_write_lock(gz_path, already_held=already_locked),
      file_write_lock(zst_path),
    ):
      if file_identity(gz_path) != gz_identity:
        return _legacy_gz_kept(
          gz_path, "gz_identity_changed", gz_identity=gz_identity, log_fn=log_fn
        )
      if file_identity(zst_path) != zst_identity:
        return _legacy_gz_kept(
          gz_path,
          "zst_identity_changed",
          gz_identity=gz_identity,
          log_fn=log_fn,
        )
      os.unlink(gz_path)
      _fsync_dir(os.path.dirname(os.path.abspath(gz_path)))
  except (OSError, TimeoutError) as exc:
    return _legacy_gz_kept(
      gz_path,
      f"unlink_failed:{type(exc).__name__}",
      gz_identity=gz_identity,
      log_fn=log_fn,
    )
  if log_fn:
    log_fn(
      f"Removed legacy gzip archive after zst equivalence: {gz_path}",
      flush=True,
    )
  return True


def drop_legacy_gz_if_equivalent_to_zst(
  gz_path: str,
  zst_path: str,
  log_fn: Any = log_print,
  *,
  already_locked: bool = False,
  checkpoint: Callable[[], None] | None = None,
) -> bool:
  """
  Remove the legacy ``.tar.gz`` when the ``.tar.zst`` holds every chosen copy.

  Drop-only check (chosen set) for the post-seal drop in
  ``_seal_one_daily_tar``: stream the gz and the zst once each
  (name, size, sha256 per member) and drop only when, for every gz member
  key, the zst's chosen copy has the size and sha256 of the gz's chosen copy
  (largest per key, ``choose_largest_member``); the gate then re-reads the
  zst (pass 2) before the unlink. Smaller in-archive duplicate copies in the
  gz are not required. Any other difference keeps the gz; the day_close
  ``migrate_legacy_gz`` stage then union-merges the two archives.

  Args:
    gz_path (str): Legacy daily gzip archive.
    zst_path (str): Sibling ``.tar.zst``.
    log_fn (Any): Logger.
    already_locked (bool): The caller holds the gz write lock.
    checkpoint (Callable[[], None] | None): Per-member yield poll.

  Returns:
    bool: True when the gz was unlinked.

  Examples:
    >>> drop_legacy_gz_if_equivalent_to_zst(
    ...   "/nonexistent/2026-01-01.tar.gz", "/nonexistent/2026-01-01.tar.zst"
    ... )
    False
  """
  if not os.path.isfile(gz_path) or not os.path.isfile(zst_path):
    return False
  gz_identity = file_identity(gz_path)
  try:
    gz_digest = stream_archive_member_digests(gz_path, checkpoint=checkpoint)
    zst_digest = stream_archive_member_digests(zst_path, checkpoint=checkpoint)
  except (OSError, RuntimeError, tarfile.TarError) as exc:
    return _legacy_gz_kept(
      gz_path,
      f"pass1_read_failed:{type(exc).__name__}",
      gz_identity=gz_identity,
      log_fn=log_fn,
    )
  gz_chosen, _ = chosen_member_copies(("gz", gz_digest))
  zst_chosen, _ = chosen_member_copies(("zst", zst_digest))
  expected = {k: (c.size, c.sha256) for k, c in gz_chosen.items()}
  differ = []
  for key, want in sorted(expected.items()):
    have = zst_chosen.get(key)
    if have is None or (have.size, have.sha256) != want:
      differ.append(key)
  if differ:
    if log_fn:
      log_fn(
        f"Keeping legacy gzip {gz_path}: member mismatch with {zst_path} "
        f"(gzip_members={len(expected)} zst_members={len(zst_chosen)} "
        f"differ_n={len(differ)} sample={differ[0]})",
        flush=True,
      )
    return False
  return unlink_legacy_gz_verified(
    gz_path,
    zst_path,
    proof=GZ_PROOF_CHOSEN,
    gz_identity=gz_identity,
    expected=expected,
    already_locked=already_locked,
    log_fn=log_fn,
    checkpoint=checkpoint,
  )


def _seal_skip_existing_zst_equivalent(
  tar_path: str,
  zst_path: str,
  num_threads: Any,
  log_fn: Any,
) -> Any:
  """
  Return ``(skipped, zst_members)`` for seal idempotence and shrink-guard reuse.

  ``zst_members`` is a member map when the sealed archive was readable; ``None``
    when
  skip applies with tar absent, zst missing/unreadable, or members could not be
    loaded.

  Args:
    tar_path (str): String for tar path.
    zst_path (str): String for zst path.
    num_threads (Any): Num threads passed to this helper.
    log_fn (Any): Callable invoked by this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> import io
    >>> d = tempfile.mkdtemp()
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> with tarfile.open(tar, "w") as tf:
    ...   info = tarfile.TarInfo("c401/1700000000")
    ...   info.size = 6
    ...   tf.addfile(info, io.BytesIO(b"hello!"))
    >>> _seal_skip_existing_zst_equivalent(tar, tar + ".zst", 1, print)
    (False, None)
    >>> _ = subprocess.run(["zstd", "-q", tar, "-o", tar + ".zst"], check=True)
    >>> _seal_skip_existing_zst_equivalent(
    ...   tar, tar + ".zst", 1, print
    ... )  # doctest: +ELLIPSIS +NORMALIZE_WHITESPACE
    Seal skipped: tar and zst already equivalent (members=1):
      ...2024-01-02.tar.zst
    (True, {'c401/1700000000': 6})
    >>> _seal_skip_existing_zst_equivalent(
    ...   os.path.join(d, "gone.tar"), tar + ".zst", 1, print
    ... )
    (True, None)
    >>> shutil.rmtree(d)
  """
  if not os.path.isfile(zst_path):
    return False, None
  if not os.path.isfile(tar_path):
    # Nothing to seal; saying so needs no decompress of the sealed file.
    return True, None
  existing_ok, existing_members = _sealed_archive_members_via_store_or_scan(
    zst_path,
  )
  if not existing_ok:
    return False, None
  zst_members = dict(existing_members)
  tar_members = get_existing_archive_members(tar_path)
  if not archive_member_maps_equivalent(zst_members, tar_members):
    # A changed tar is resealed and the new file gets its own zstd -t, so
    # testing the old one first only cost a full read (hpcperfstats01
    # 2026-11-11: restored-and-appended days, 100-200 GB zst each).
    return False, zst_members
  # Skipping keeps the old file as the sealed copy a tar drop relies on.
  try:
    zstd_test(zst_path, num_threads)
  except OSError, subprocess.CalledProcessError, RuntimeError:
    return False, None
  if log_fn:
    log_fn(
      f"Seal skipped: tar and zst already equivalent (members={len(tar_members)}): {zst_path}",
      flush=True,
    )
  return True, zst_members


def _seal_admission_need(
  tar_path: str,
  zst_path: str,
  zst_members: dict[str, int] | None,
) -> int:
  """
  Estimate the bytes a seal of ``tar_path`` writes, for ``archive_space_admit``.

  A reseal scales the existing ``.tar.zst`` by how much the tar grew since
  that zst was sealed: ``size(zst) * size(tar) / sealed bytes``, where the
  sealed bytes are the member byte sum of the zst's member map (the only
  record of the tar it was sealed from; slightly below that tar's size, so
  the estimate errs high). A first seal, or a zst with no member map, asks
  for ``size(tar)`` times the site's median zst/tar ratio of its own sealed
  maps (``site_zst_tar_ratio``) times ``SEAL_RATIO_MARGIN``, capped at
  ``size(tar) // SEAL_OUTPUT_FRACTION`` but never below ``size(tar)`` times
  the ratio itself; with no measured ratio it keeps
  ``size(tar) // SEAL_OUTPUT_FRACTION``.

  Args:
    tar_path (str): Daily ``.tar`` about to be sealed.
    zst_path (str): Its ``.tar.zst`` sibling (may be absent).
    zst_members (dict[str, int] | None): Member map of the existing zst, or
      None when there is no readable zst.

  Returns:
    int: Estimated compressed bytes, rounded up.

  Examples:
    >>> d = tempfile.mkdtemp()
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> with open(tar, "wb") as f:
    ...   _ = f.write(b"x" * 9000)
    >>> _seal_admission_need(tar, tar + ".zst", None)
    3000
    >>> with open(tar + ".zst", "wb") as f:
    ...   _ = f.write(b"z" * 100)
    >>> _seal_admission_need(tar, tar + ".zst", {"h/1": 3000})
    300
    >>> shutil.rmtree(d)
  """
  tar_bytes = os.path.getsize(tar_path)
  sealed_bytes = sum_member_bytes(zst_members) if zst_members else 0
  zst_bytes = os.path.getsize(zst_path) if os.path.isfile(zst_path) else 0
  if sealed_bytes > 0 and zst_bytes > 0:
    return -(-zst_bytes * tar_bytes // sealed_bytes)
  ceiling = tar_bytes // SEAL_OUTPUT_FRACTION
  ratio = site_zst_tar_ratio(os.path.dirname(os.path.abspath(tar_path)))
  if ratio is None:
    return ceiling
  measured = math.ceil(tar_bytes * ratio)
  return max(measured, min(ceiling, measured * SEAL_RATIO_MARGIN))


def atomic_seal_tar_to_zst(
  tar_path: str,
  zst_path: str,
  num_threads: Any,
  compress_level: Any,
  keep_uncompressed_tar: Any,
  log_fn: Any = log_print,
  remaining_raw_by_gz: Any | None = None,
  force_remove_uncompressed_tar: bool = False,
  skip_result: Any | None = None,
  tgz_archive_dir: str = "",
) -> Any:
  """
  Compress ``tar_path`` to ``zst_path`` using temp file, ``zstd -t``,.

    ``os.replace``.

  Returns a zst member map snapshot when seal skipped or compress succeeded;
    ``SEAL_NEEDS_MERGE`` when the existing zst has a member key the tar lacks
    or holds smaller (the zst is never overwritten then);
    ``SEAL_SPACE_DENIED`` when ``archive_space_admit`` refused it;
    ``SEAL_TAR_MISSING``, ``SEAL_TAR_UNREADABLE``, ``SEAL_ZST_EXCEEDS_TAR``
    (the zst's byte sum is above the tar's) or ``SEAL_TRANSIENT_ZST`` (the
    existing zst could not be judged, or changed, during the seal) for the
    other refusals. Every refusal leaves the tar and the zst as they were.

  Args:
    tar_path (str): String for tar path.
    zst_path (str): String for zst path.
    num_threads (Any): Num threads passed to this helper.
    compress_level (Any): Compress level passed to this helper.
    keep_uncompressed_tar (Any): Keep uncompressed tar passed to this helper.
    log_fn (Any): Callable invoked by this helper.
    remaining_raw_by_gz (Any | None): One of ``Any``, ``None``.
    force_remove_uncompressed_tar (bool): Whether to enable force remove
    uncompressed tar.
    skip_result (Any | None): One of ``Any``, ``None``.
    tgz_archive_dir (str): String for tgz archive dir.

  Returns:
    Any: ``dict`` member map when the zst holds the tar, else a ``SEAL_*``
    refusal marker.

  Raises:
    RuntimeError: No ``zstd`` on PATH, or the tar's members cannot be listed.
    Exception: Re-raised after the temp zst is removed.

  Examples:
    >>> atomic_seal_tar_to_zst(0)  # doctest: +SKIP
  """
  if not os.path.isfile(tar_path):
    return SEAL_TAR_MISSING
  if not shutil.which("zstd"):
    raise RuntimeError("zstd executable not found on PATH")
  if skip_result is None:
    skip_result = _seal_skip_existing_zst_equivalent(
      tar_path,
      zst_path,
      num_threads,
      log_fn,
    )
  skipped, zst_members = skip_result
  if skipped:
    return zst_members
  tmp_zst = f"{zst_path}.tmp"
  try:
    if os.path.exists(tmp_zst):
      os.remove(tmp_zst)
  except OSError:
    pass
  with archive_space_reserved(
    tar_path,
    _seal_admission_need(tar_path, zst_path, zst_members),
    op="seal",
    log_fn=log_fn,
    grow_path=tmp_zst,
  ) as admitted:
    if not admitted:
      return SEAL_SPACE_DENIED
    sealed_member_snapshot = None
    try:
      with file_write_lock(tar_path), tar_sealing(tar_path):
        recover_interrupted_append(tar_path, log_fn=log_fn)
        tar_members = _read_tar_file_member_sizes_unlocked(tar_path)
        existing_members: dict[str, int] | None = {}
        if os.path.isfile(zst_path):
          existing_members = zst_members
          if existing_members is None:
            existing_ok, existing_members = (
              _scan_compressed_archive_members_and_readable(zst_path)
            )
            if not existing_ok:
              existing_members = None
          if existing_members is None:
            # DE-9: a zstd-valid file can hold a truncated tar (zstd -t passes,
            # tar hits EOF), so the listing decides; anything but a judged-bad
            # stream is transient and aborts before the compress.
            zst_state = probe_tar_archive_readability(zst_path)
            if zst_state != CORRUPT:
              if log_fn:
                log_fn(
                  "Seal refused: sealed archive read failed but probe says "
                  f"{zst_state} (transient) {zst_path}",
                  flush=True,
                )
              return SEAL_TRANSIENT_ZST
            corrupt_identity = archive_identity(zst_path)
          if existing_members is not None:
            missing = members_short_of(
              members_by_key(tar_members), members_by_key(existing_members)
            )
            if missing:
              _log_once_per_key(
                _GZ_GATE_LOG_STATE,
                f"seal_guard:{zst_path}:{archive_identity(zst_path)}:"
                f"{archive_identity(tar_path)}",
                "WARNING seal guard: tar lacks existing zst members "
                f"missing_members={len(missing)} sample={missing[0]} "
                f"zst={zst_path} -> reconcile_merge",
                interval_s=_GZ_GATE_LOG_INTERVAL_S,
                log_fn=log_fn,
              )
              return SEAL_NEEDS_MERGE
            if sum_member_bytes(existing_members) > sum_member_bytes(
              tar_members
            ):
              if log_fn:
                log_fn(
                  f"Seal refused: existing zst byte sum exceeds tar (zst={sum_member_bytes(existing_members)} tar={sum_member_bytes(tar_members)}): {zst_path}",
                  flush=True,
                )
              return SEAL_ZST_EXCEEDS_TAR
        if not verify_tar_archive_readable(
          tar_path, assume_write_lock_held=True
        ):
          if log_fn:
            log_fn(
              f"Seal refused: tar unreadable before compress: {tar_path}",
              flush=True,
            )
          return SEAL_TAR_UNREADABLE
        zstd_compress_tar_to_file(
          tar_path,
          tmp_zst,
          num_threads,
          compress_level,
          tgz_archive_dir=tgz_archive_dir,
          yield_phase="seal",
        )
        zstd_test(tmp_zst, num_threads)
        with file_write_lock(zst_path):
          if os.path.isfile(zst_path) and existing_members is None:
            # DE-9 / INV-COPY: never overwrite a sealed file we could not read;
            # keep the one the probe judged corrupt, unless it changed since.
            if archive_identity(zst_path) != corrupt_identity:
              if log_fn:
                log_fn(
                  "Seal refused: sealed archive changed during seal "
                  f"{zst_path}",
                  flush=True,
                )
              os.remove(tmp_zst)
              return SEAL_TRANSIENT_ZST
            corrupt_copy = f"{zst_path}.corrupt.{int(time.time())}"
            os.replace(zst_path, corrupt_copy)
            if log_fn:
              log_fn(
                f"ERROR: sealed archive unreadable; kept as {corrupt_copy} "
                f"and resealing from tar {tar_path}",
                flush=True,
              )
          os.replace(tmp_zst, zst_path)
          write_sealed_member_map(zst_path, dict(tar_members), source="seal")
        sealed_member_snapshot = dict(tar_members)
        sealed_tar_identity = archive_identity(tar_path)
    except BaseException:
      try:
        if os.path.exists(tmp_zst):
          os.remove(tmp_zst)
      except OSError:
        pass
      raise
    if log_fn:
      log_fn(f"Sealed archive {tar_path} -> {zst_path}", flush=True)
    invalidate_daily_archive_members_cache(zst_path)
    zst_key = normalize_daily_compressed_path(zst_path)
    if keep_uncompressed_tar:
      if log_fn:
        log_fn(
          f"Sealed archive retaining uncompressed tar: {tar_path}", flush=True
        )
    elif (
      not force_remove_uncompressed_tar
      and remaining_raw_by_gz_has_paths_on_disk(remaining_raw_by_gz, zst_key)
    ):
      if log_fn:
        log_fn(
          f"Sealed archive retaining uncompressed tar (raw stats still present for day): {tar_path}",
          flush=True,
        )
    else:
      try:
        drop_page_cache_for_paths(tar_path)
        with file_write_lock(tar_path):
          # A journal here means an append died after the seal read the tar;
          # recovering it changes the identity, so the DL-4 check keeps the tar.
          recover_interrupted_append(tar_path, log_fn=log_fn)
          # DL-4: drop only the tar that was sealed; an append between seal and
          # drop changes its identity and its new members are not in the zst.
          if archive_identity(tar_path) != sealed_tar_identity:
            if log_fn:
              log_fn(
                f"Sealed archive keeping uncompressed tar (changed after seal): "
                f"{tar_path}",
                flush=True,
              )
            return sealed_member_snapshot
          os.remove(tar_path)
        if log_fn:
          log_fn(
            f"Sealed archive removed uncompressed tar: {tar_path}", flush=True
          )
      except OSError:
        pass
    return sealed_member_snapshot


def _get_archive_seal_worker_count(total_candidates: Any) -> Any:
  """
  Bounded worker count for parallel daily tar sealing.

  Args:
    total_candidates (Any): Total candidates passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _get_archive_seal_worker_count(None)  # doctest: +SKIP
  """
  return _get_archive_validation_worker_count(
    total_candidates,
    env_key="SYNC_ARCHIVE_SEAL_WORKERS",
    configured_fn=cfg.get_archive_seal_parallel_workers,
  )


@contextlib.contextmanager
def _seal_stage_heartbeat(
  tar_path: str, zst_path: str, *, min_growth: int = 1
) -> Iterator[None]:
  """
  Beat the tar's day_close stage while this thread's I/O advances.

  The seal's long steps (the equivalence scan of the existing zst, the
  tar listings, ``zstd -t``, the blocking compress and the post-seal gz
  drop) run in subprocesses or blocking calls with no stage loop of their
  own. A watcher thread wakes every ``_PROGRESS_LOG_MIN_INTERVAL_S`` and
  calls ``stage_heartbeat`` for the tar's calendar day only when something
  grew since its last look: the temp ``.zst`` size, or the read+write byte
  counters (``/proc`` ``rchar`` + ``wchar``) of this thread or of a child
  process it started. It never kills, yields or times out anything
  (``.claude/rules/sync-timedb-no-timers.md``: a progress checkpoint, not a timer).
  Without ``/proc`` only the temp ``.zst`` size counts.

  Args:
    tar_path (str): Daily ``YYYY-MM-DD.tar`` being sealed on this thread.
    zst_path (str): Its ``.tar.zst``; the compress writes ``<zst_path>.tmp``.
    min_growth (int): Bytes a counter must grow in one interval to count.

  Yields:
    None: While the seal runs; the watcher stops and joins on exit.

  Examples:
    >>> tar = "/nonexistent/2099-01-01.tar"
    >>> with _seal_stage_heartbeat(tar, tar + ".zst"):
    ...   pass
  """
  from hpcperfstats.dbload.lib import sync_timedb_progress_io as progress_io
  from hpcperfstats.dbload.lib.sync_timedb_liveness import stage_heartbeat

  day = os.path.basename(tar_path)[:10]
  task_dir = f"/proc/self/task/{threading.get_native_id()}"
  tmp_zst = f"{zst_path}.tmp"
  stop = threading.Event()

  def _counters() -> dict[str, int]:
    """
    Return the seal's byte counters: temp zst size and per-task I/O.

    Returns:
      dict[str, int]: ``tmp_zst`` size, ``self`` and each child pid's
      ``rchar + wchar``; a counter that cannot be read is left out.

    Examples:
      >>> # nested; sampled by _watch
      >>> isinstance({}, dict)
      True
    """
    seen: dict[str, int] = {}
    with contextlib.suppress(OSError):
      seen["tmp_zst"] = os.path.getsize(tmp_zst)
    try:
      with open(f"{task_dir}/children", encoding="ascii") as fh:
        pids = fh.read().split()
    except OSError:
      pids = []
    for key, io_path in (
      ("self", f"{task_dir}/io"),
      *((pid, f"/proc/{pid}/io") for pid in pids),
    ):
      try:
        with open(io_path, encoding="ascii") as fh:
          io = dict(line.split(":", 1) for line in fh.read().splitlines())
        seen[key] = int(io["rchar"]) + int(io["wchar"])
      except OSError, KeyError, ValueError:
        continue
    return seen

  def _watch() -> None:
    """
    Beat the day each interval in which a seal counter grew.

    Returns:
      None

    Examples:
      >>> # nested; run on the watcher thread by _seal_stage_heartbeat
      >>> None is None
      True
    """
    last = _counters()
    while not stop.wait(progress_io._PROGRESS_LOG_MIN_INTERVAL_S):
      cur = _counters()
      if any(v - last.get(k, 0) >= min_growth for k, v in cur.items()):
        stage_heartbeat(day)
      last = cur

  watcher = threading.Thread(target=_watch, name="archive-seal", daemon=True)
  watcher.start()
  try:
    yield
  finally:
    stop.set()
    watcher.join()


def _seal_one_daily_tar(
  tar_path: str,
  zst_path: str,
  gz_path: str,
  *,
  zstd_threads: Any,
  compress_level: Any,
  keep_uncompressed_tar: Any,
  log_fn: Any,
  remaining_raw_by_gz: Any,
  force_remove_uncompressed_tar: bool,
) -> bool | str:
  """
  Seal one daily tar, then drop its legacy gz through the gate.

  Args:
    tar_path (str): String for tar path.
    zst_path (str): String for zst path.
    gz_path (str): String for gz path.
    zstd_threads (Any): Zstd threads passed to this helper.
    compress_level (Any): Compress level passed to this helper.
    keep_uncompressed_tar (Any): Keep uncompressed tar passed to this helper.
    log_fn (Any): Callable invoked by this helper.
    remaining_raw_by_gz (Any): Remaining raw by gz passed to this helper.
    force_remove_uncompressed_tar (bool): Whether to enable force remove
    uncompressed tar.

  Returns:
    bool | str: True when the zst holds the tar, False when the seal failed
    (the failure and zstd's stderr are logged), else the ``SEAL_*`` refusal of
    ``atomic_seal_tar_to_zst``; a compress that filled the filesystem is
    ``SEAL_SPACE_DENIED`` too.

  Examples:
    It runs on a seal worker thread (it sets that thread's title and log
    role), so the example submits it to one:

    >>> import io
    >>> from concurrent.futures import ThreadPoolExecutor
    >>> d = tempfile.mkdtemp()
    >>> tar = os.path.join(d, "2024-01-02.tar")
    >>> with tarfile.open(tar, "w") as tf:
    ...   info = tarfile.TarInfo("c401/1700000000")
    ...   info.size = 6
    ...   tf.addfile(info, io.BytesIO(b"hello!"))
    >>> logged = []
    >>> with ThreadPoolExecutor(1) as pool:
    ...   sealed = pool.submit(
    ...     _seal_one_daily_tar,
    ...     tar,
    ...     tar + ".zst",
    ...     tar + ".gz",
    ...     zstd_threads=1,
    ...     compress_level=3,
    ...     keep_uncompressed_tar=True,
    ...     log_fn=lambda msg, **kw: logged.append(msg),
    ...     remaining_raw_by_gz={},
    ...     force_remove_uncompressed_tar=False,
    ...   ).result()
    >>> sealed, os.path.isfile(tar + ".zst"), os.path.isfile(tar)
    (True, True, True)
    >>> shutil.rmtree(d)
  """
  from hpcperfstats.dbload.lib.daemon_telemetry import set_thread_role

  set_thread_role("archive-seal")
  try:
    with _seal_stage_heartbeat(tar_path, zst_path):
      sealed_members = atomic_seal_tar_to_zst(
        tar_path,
        zst_path,
        zstd_threads,
        compress_level,
        keep_uncompressed_tar,
        log_fn=log_fn,
        remaining_raw_by_gz=remaining_raw_by_gz,
        force_remove_uncompressed_tar=force_remove_uncompressed_tar,
      )
      # A refused or failed seal proves nothing new about the zst, so the
      # drop's two archive streams wait for a seal that placed or kept one.
      if isinstance(sealed_members, str):
        return sealed_members
      drop_legacy_gz_if_equivalent_to_zst(gz_path, zst_path, log_fn=log_fn)
  except (subprocess.CalledProcessError, RuntimeError, TimeoutError) as exc:
    stderr = str(getattr(exc, "stderr", "") or "").strip()[-500:]
    if log_fn:
      log_fn(
        f"Seal failed for {tar_path}: {exc}"
        + (f" stderr={stderr!r}" if stderr else ""),
        flush=True,
      )
    return SEAL_SPACE_DENIED if is_space_error(exc) else False
  return True


def seal_dirty_daily_archives(
  daily_archive_dir: str,
  *,
  local_tz: Any,
  zstd_threads: Any,
  compress_level: Any,
  keep_uncompressed_tar: Any,
  idle_seconds: int,
  seal_immediately_if_dirty: bool = False,
  log_fn: Any = log_print,
  remaining_raw_by_gz: Any | None = None,
  force_remove_uncompressed_tar: bool = False,
  skip_daily_tar_paths: Any | None = None,
  only_daily_tar_paths: Any | None = None,
  only_when_no_remaining_raw: bool = False,
  needs_merge_out: set[str] | None = None,
  space_denied_out: set[str] | None = None,
  refused_out: dict[str, str] | None = None,
) -> list[str]:
  """
  Seal every dirty ``YYYY-MM-DD.tar`` under ``daily_archive_dir`` per policy.

  When ``only_when_no_remaining_raw`` is true (janitor seal ticks), a dirty day
    is
  skipped while ``remaining_raw_by_gz`` still lists closed raw stats for that
    day,
  so the expensive zstd seal runs only once the day's raw stats are gone.

  Args:
    daily_archive_dir (str): String for daily archive dir.
    local_tz (Any): Local tz passed to this helper.
    zstd_threads (Any): Zstd threads passed to this helper.
    compress_level (Any): Compress level passed to this helper.
    keep_uncompressed_tar (Any): Keep uncompressed tar passed to this helper.
    idle_seconds (int): Integer value for idle seconds.
    seal_immediately_if_dirty (bool): Boolean flag for seal immediately if
    dirty.
    log_fn (Any): Callable invoked by this helper.
    remaining_raw_by_gz (Any | None): One of ``Any``, ``None``.
    force_remove_uncompressed_tar (bool): Whether to enable force remove
    uncompressed tar.
    skip_daily_tar_paths (Any | None): One of ``Any``, ``None``.
    only_daily_tar_paths (Any | None): One of ``Any``, ``None``.
    only_when_no_remaining_raw (bool): Boolean flag for only when no remaining
    raw.
    needs_merge_out (set[str] | None): Receives the daily tars whose seal
      returned ``SEAL_NEEDS_MERGE`` (not counted as failed).
    space_denied_out (set[str] | None): Receives the daily tars whose seal
      returned ``SEAL_SPACE_DENIED`` (not counted as failed).
    refused_out (dict[str, str] | None): Receives daily tar -> marker for
      every other ``SEAL_*`` refusal (not counted as failed).

  Returns:
    list[str]: Daily tar paths whose seal failed (logged with zstd stderr);
    empty when every candidate sealed or was skipped.

  Raises:
    err: Raised when ``seal_dirty_daily_archives`` hits a ``err`` failure
    path.

  Examples:
    >>> seal_dirty_daily_archives(0)  # doctest: +SKIP
  """
  if not daily_archive_dir or not os.path.isdir(daily_archive_dir):
    return []
  today_local = datetime.now(local_tz).date()
  candidates = []
  for tar_path in sorted(iter_daily_tar_paths(daily_archive_dir)):
    if not daily_tar_path_in_maintenance_scope(
      tar_path,
      skip_daily_tar_paths=skip_daily_tar_paths,
      only_daily_tar_paths=only_daily_tar_paths,
    ):
      continue
    zst_path, gz_path = compressed_sibling_paths(tar_path)
    if not should_seal_daily_tar(
      tar_path,
      zst_path,
      idle_seconds,
      today_local,
      seal_immediately_if_dirty=seal_immediately_if_dirty,
      gz_path=gz_path,
    ):
      continue
    if only_when_no_remaining_raw:
      from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import (
        remaining_raw_blocking_day_incomplete,
      )

      if remaining_raw_by_gz is not None:
        blocking = remaining_raw_by_gz
      else:
        blocking = remaining_raw_blocking_day_incomplete(tar_path)
      if remaining_raw_by_gz_has_paths_on_disk(blocking, zst_path):
        if log_fn:
          log_fn(
            f"Post-chunk seal deferred (raw stats still present for day): {tar_path}",
            flush=True,
          )
        continue
    candidates.append((tar_path, zst_path, gz_path))
  if not candidates:
    return []

  seal_kwargs = {
    "zstd_threads": zstd_threads,
    "compress_level": compress_level,
    "keep_uncompressed_tar": keep_uncompressed_tar,
    "log_fn": log_fn,
    "remaining_raw_by_gz": remaining_raw_by_gz,
    "force_remove_uncompressed_tar": force_remove_uncompressed_tar,
  }
  workers = _get_archive_seal_worker_count(len(candidates))
  if workers <= 1 or len(candidates) <= 1:
    results = [
      (c, _seal_one_daily_tar(c[0], c[1], c[2], **seal_kwargs))
      for c in candidates
    ]
  else:
    results = []
    for candidate, result, err in iter_bounded_thread_pool(
      candidates,
      lambda c: _seal_one_daily_tar(c[0], c[1], c[2], **seal_kwargs),
      max_workers=workers,
      thread_role="archive-seal",
    ):
      if err is not None:
        raise err
      results.append((candidate, result))
  for out, marker in (
    (needs_merge_out, SEAL_NEEDS_MERGE),
    (space_denied_out, SEAL_SPACE_DENIED),
  ):
    if out is not None:
      out.update(c[0] for c, result in results if result == marker)
  if refused_out is not None:
    refused_out.update(
      (c[0], result)
      for c, result in results
      if isinstance(result, str)
      and result not in (SEAL_NEEDS_MERGE, SEAL_SPACE_DENIED)
    )
  return [c[0] for c, result in results if not result]


class LegacyGzResult(NamedTuple):
  """
  Outcome of one ``migrate_one_daily_legacy_gz`` run.

  Attributes:
    result: ``converted``, ``dropped``, ``merged`` (gz unlinked through the
      gate), ``kept`` (the gate refused; gz on disk), ``fail`` (an error
      before the gate; gz on disk) or ``skipped`` (not a stage day).
    reason: Refusal or failure reason; empty on success.
    counts: Merge counters (``gz_only_n``, ``zst_only_n``, ``gz_won_n``,
      ``zst_won_n``, ``tie_zst_wins_n``) for the stage exit line.
  """

  result: str
  reason: str = ""
  counts: dict[str, int] | None = None


def _compress_argv(out_path: str, threads: Any, level: Any) -> list[str]:
  """
  Return the ``zstd`` argv that compresses stdin into ``out_path``.

  ``-o`` without ``-f`` refuses an existing file, so a leftover temp is never
  silently reused.

  Args:
    out_path (str): Temp output path.
    threads (Any): ``archive_zstd_threads`` value.
    level (Any): ``archive_zstd_level`` value.

  Returns:
    list[str]: Argv.

  Examples:
    >>> _compress_argv("/a/x.tmp", 4, 9)[1:]
    ['-T4', '-9', '-q', '-o', '/a/x.tmp']
  """
  return [
    zstd_executable(),
    *_thread_args(int(threads)),
    f"-{int(level)}",
    "-q",
    "-o",
    out_path,
  ]


@contextlib.contextmanager
def _compressor(out_path: str, threads: Any, level: Any) -> Iterator[Any]:
  """
  Run ``zstd`` into ``out_path`` and yield its stdin; fail on a nonzero exit.

  Args:
    out_path (str): Temp output path.
    threads (Any): ``archive_zstd_threads`` value.
    level (Any): ``archive_zstd_level`` value.

  Yields:
    Any: The compressor's binary stdin.

  Raises:
    RuntimeError: The compressor exited nonzero.
    Exception: Whatever the ``with`` body raised, after the child is killed.

  Examples:
    >>> with _compressor("/nonexistent/x.tmp", 1, 3) as w:  # doctest: +SKIP
    ...   w.write(b"")
  """
  from hpcperfstats.dbload.lib.sync_timedb_progress_io import (
    _kill_process_group,
  )

  with tempfile.TemporaryFile() as err:
    proc = subprocess.Popen(
      _compress_argv(out_path, threads, level),
      stdin=subprocess.PIPE,
      stderr=err,
      start_new_session=True,
    )
    try:
      yield proc.stdin
      proc.stdin.close()
      rc = proc.wait()
    except BaseException:
      _kill_process_group(proc)
      raise
    if rc != 0:
      err.seek(0)
      tail = err.read()[-500:].decode(errors="replace").strip()
      raise RuntimeError(f"zstd compress to {out_path} exited {rc}: {tail}")


def _fsync_path(path: str) -> None:
  """
  Flush one file's data to disk.

  Args:
    path (str): File to fsync.

  Returns:
    None

  Examples:
    >>> _fsync_path("/nonexistent")  # doctest: +SKIP
  """
  fd = os.open(path, os.O_RDONLY)
  try:
    os.fsync(fd)
  finally:
    os.close(fd)


def _copy_owner_and_mode(src: str, dst: str) -> None:
  """
  Give ``dst`` the owner (best effort) and permission bits of ``src``.

  Args:
    src (str): Reference file.
    dst (str): File to change.

  Returns:
    None

  Examples:
    >>> _copy_owner_and_mode("/nonexistent", "/nonexistent")  # doctest: +SKIP
  """
  st = os.stat(src)
  with contextlib.suppress(OSError):
    os.chown(dst, st.st_uid, st.st_gid)
  os.chmod(dst, stat.S_IMODE(st.st_mode))


def _remove_stage_tmp(zst_path: str, kind: str) -> None:
  """
  Remove the stage's own ``<day>.tar.zst.<kind>.tmp`` if present.

  The stage removes its temp itself before each run and on every exit it
  handles, under the tar lock; the scratch sweep covers a killed process
  (and deletes only in ``apply`` mode).

  Args:
    zst_path (str): ``<day>.tar.zst``.
    kind (str): ``gz2zst`` (convert) or ``gzmerge`` (merge).

  Returns:
    None

  Examples:
    >>> _remove_stage_tmp("/nonexistent/2026-01-01.tar.zst", "gz2zst")
  """
  with contextlib.suppress(FileNotFoundError):
    os.remove(f"{zst_path}.{kind}.tmp")


class _LegacyGzStepError(RuntimeError):
  """A convert or merge step refused its input (the gz stays)."""


def legacy_gz_fail_reason(exc: BaseException) -> str:
  """
  Name why a legacy gz convert or merge step failed (``LegacyGzResult``).

  A step refusal keeps its own text; a full filesystem (``is_space_error``)
  is ``env:ENOSPC``, which the ``migrate_legacy_gz`` stage yields on with no
  attempt bump; anything else is the exception type name.

  Args:
    exc (BaseException): The exception the step raised.

  Returns:
    str: The ``LegacyGzResult`` reason.

  Examples:
    >>> legacy_gz_fail_reason(OSError(28, "No space left on device"))
    'env:ENOSPC'
    >>> legacy_gz_fail_reason(OSError(5, "Input/output error"))
    'OSError'
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp

  if isinstance(exc, _LegacyGzStepError):
    return str(exc)
  return sp.SPACE_DEFER_REASON if is_space_error(exc) else type(exc).__name__


def _convert_legacy_gz_to_zst(
  gz_path: str,
  zst_path: str,
  *,
  zstd_threads: Any,
  compress_level: Any,
  log_fn: Any,
  checkpoint: Callable[[], None] | None,
) -> LegacyGzResult:
  """
  Convert a gz-only day to ``.tar.zst`` by one streaming pass (no temp tar).

  Snapshots the gz identity and streams ``zstd -dc --format=gzip`` through
  the hasher into ``zstd -T<n> -<level>`` writing ``<day>.tar.zst.gz2zst.tmp``,
  fsyncs the tmp and runs pass 1 on it (the same stream sha256 and the same
  ordered member listing, duplicates included), copies owner and mode, links
  it to the zst with a no-clobber ``os.link``, unlinks the tmp and fsyncs the
  dir; then the gate runs (pass 2, map ``source=gz_convert``, identity
  recheck, unlink). The caller holds the tar and gz write locks.

  Args:
    gz_path (str): ``<day>.tar.gz``.
    zst_path (str): ``<day>.tar.zst`` (absent).
    zstd_threads (Any): ``archive_zstd_threads``.
    compress_level (Any): ``archive_zstd_level``.
    log_fn (Any): Logger.
    checkpoint (Callable[[], None] | None): Per-member yield poll.

  Returns:
    LegacyGzResult: ``converted``, ``kept`` or ``fail``.

  Raises:
    DayCloseYieldError: The hot path wants the day (tmp removed first).
    _LegacyGzStepError: Raised inside the guarded block for a refused step
      and turned into a ``fail`` result (never escapes).
    Exception: Any other error from the streams or ``checkpoint``; the tmp
      stays until the next run or the scratch sweep removes it.

  Examples:
    >>> _convert_legacy_gz_to_zst(
    ...   "/nonexistent.tar.gz",
    ...   "/nonexistent.tar.zst",
    ...   zstd_threads=1,
    ...   compress_level=3,
    ...   log_fn=None,
    ...   checkpoint=None,
    ... ).result
    'fail'
  """
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
  )

  tmp = f"{zst_path}.gz2zst.tmp"
  _remove_stage_tmp(zst_path, "gz2zst")
  gz_identity = file_identity(gz_path)
  try:
    with _compressor(tmp, zstd_threads, compress_level) as sink:
      gz_digest = stream_archive_member_digests(
        gz_path, sink=sink, checkpoint=checkpoint
      )
    _fsync_path(tmp)
    pass1 = stream_archive_member_digests(tmp, checkpoint=checkpoint)
    refusal = _placed_matches_expected(
      pass1, proof=GZ_PROOF_MULTISET, expected=gz_digest
    )
    if refusal:
      raise _LegacyGzStepError(f"pass1:{refusal}")
    _copy_owner_and_mode(gz_path, tmp)
    os.link(tmp, zst_path)
  except DayCloseYieldError:
    _remove_stage_tmp(zst_path, "gz2zst")
    raise
  except (OSError, RuntimeError, tarfile.TarError) as exc:
    _remove_stage_tmp(zst_path, "gz2zst")
    reason = legacy_gz_fail_reason(exc)
    if log_fn:
      log_fn(
        f"ERROR legacy gz convert failed gz={gz_path} reason={reason} "
        f"err={exc}",
        flush=True,
      )
    return LegacyGzResult("fail", reason)
  _remove_stage_tmp(zst_path, "gz2zst")
  _fsync_dir(os.path.dirname(os.path.abspath(zst_path)))
  ok = unlink_legacy_gz_verified(
    gz_path,
    zst_path,
    proof=GZ_PROOF_MULTISET,
    gz_identity=gz_identity,
    expected=gz_digest,
    already_locked=True,
    map_source="gz_convert",
    log_fn=log_fn,
    checkpoint=checkpoint,
  )
  return LegacyGzResult("converted" if ok else "kept", "" if ok else "gate")


def _emit_chosen_members(
  chosen: dict[str, MemberCopy],
  sources: list[tuple[str, str]],
  out_path: str,
  *,
  zstd_threads: Any,
  compress_level: Any,
  checkpoint: Callable[[], None] | None,
) -> None:
  """
  Write the chosen copy of every key into a new zst (the merge's emit step).

  Streams each source archive again (zst first, then gz) and copies a member
  through ``tarfile`` stream mode (pax headers) into ``zstd`` only when it is
  the chosen copy (same source and in-archive index); each copied member is
  hashed and must match the hash its first read recorded.

  Args:
    chosen (dict[str, MemberCopy]): Chosen copy per key.
    sources (list[tuple[str, str]]): ``(source, path)`` in emit order.
    out_path (str): ``<day>.tar.zst.gzmerge.tmp``.
    zstd_threads (Any): ``archive_zstd_threads``.
    compress_level (Any): ``archive_zstd_level``.
    checkpoint (Callable[[], None] | None): Per-member yield poll.

  Returns:
    None

  Raises:
    _LegacyGzStepError: A source member changed since its first read.

  Examples:
    >>> _emit_chosen_members({}, [], "/nonexistent.tmp")  # doctest: +SKIP
  """
  with (
    _compressor(out_path, zstd_threads, compress_level) as sink,
    tarfile.open(fileobj=sink, mode="w|", format=tarfile.PAX_FORMAT) as out,
  ):
    for source, path in sources:
      with _archive_member_stream(path) as (tf, _reader):
        index = -1
        for member in tf:
          if checkpoint is not None:
            checkpoint()
          if not member.isreg():
            continue
          index += 1
          pick = chosen.get(get_tar_member_name(member.name))
          if pick is None or pick.source != source or pick.index != index:
            continue
          info = tarfile.TarInfo(member.name)
          for field in (
            "size",
            "mtime",
            "mode",
            "uid",
            "gid",
            "uname",
            "gname",
          ):
            setattr(info, field, getattr(member, field))
          data = _HashingTeeReader(tf.extractfile(member))
          out.addfile(info, data)
          if data.hexdigest() != pick.sha256:
            raise _LegacyGzStepError(f"emit_hash_changed:{member.name}")


def _kept_tar_deleter(
  tar_path: str, tar_identity: Any, log_fn: Any
) -> Callable[[ArchiveStreamDigest], str]:
  """
  Return the gate hook that deletes a kept tar after pass 2 of a merge.

  The hook runs inside the gate after pass 2 and the map write and before
  the gz unlink, with the stage still holding the tar lock. It rechecks the
  tar identity taken before the merge's first read, streams and hashes the
  tar and requires, for every tar
  member key, the placed zst's chosen copy to hold the tar copy's bytes
  (same size and sha256) or a strictly larger copy (largest wins); then it
  unlinks the tar. A refusal keeps the tar and the gz.

  Args:
    tar_path (str): Kept ``<day>.tar``.
    tar_identity (Any): ``file_identity`` of the tar before the merge read.
    log_fn (Any): Logger.

  Returns:
    Callable[[ArchiveStreamDigest], str]: Hook returning ``""`` on success
    or a refusal reason.

  Examples:
    >>> _kept_tar_deleter("/x.tar", None, None)(ArchiveStreamDigest("", ()))
    'kept_tar_identity_changed'
  """

  def _delete(placed: ArchiveStreamDigest) -> str:
    """
    Prove the placed zst covers the kept tar, then unlink the tar.

    Args:
      placed (ArchiveStreamDigest): Pass-2 digest of the placed zst.

    Returns:
      str: ``""`` when the tar was deleted, else a refusal reason.

    Examples:
      >>> # nested gate hook; see _kept_tar_deleter
      >>> None is None
      True
    """
    if tar_identity is None or file_identity(tar_path) != tar_identity:
      return "kept_tar_identity_changed"
    try:
      tar_digest = stream_archive_member_digests(tar_path)
    except (OSError, RuntimeError, tarfile.TarError) as exc:
      return f"kept_tar_read_failed:{type(exc).__name__}"
    have, _ = chosen_member_copies(("zst", placed))
    want, _ = chosen_member_copies(("tar", tar_digest))
    for key, copy in want.items():
      got = have.get(key)
      covered = got is not None and (
        (got.size, got.sha256) == (copy.size, copy.sha256)
        or got.size > copy.size
      )
      if not covered:
        return f"kept_tar_not_covered:{key}"
    if file_identity(tar_path) != tar_identity:
      return "kept_tar_identity_changed"
    os.unlink(tar_path)
    _fsync_dir(os.path.dirname(os.path.abspath(tar_path)))
    invalidate_daily_archive_members_cache(tar_path)
    if log_fn:
      log_fn(f"Removed kept tar after legacy gz merge: {tar_path}", flush=True)
    return ""

  return _delete


def _merge_legacy_gz_into_zst(
  gz_path: str,
  zst_path: str,
  *,
  kept_tar_path: str | None,
  resume_kept_tar: bool,
  zstd_threads: Any,
  compress_level: Any,
  log_fn: Any,
  checkpoint: Callable[[], None] | None,
) -> LegacyGzResult:
  """
  Drop or union-merge a gz + zst day; the gz goes only through the gate.

  Streams the gz and the zst (name, size, mtime, sha256 per member) and
  chooses a copy per key (``choose_largest_member``: size, newer mtime, zst
  copy). When every gz chosen copy equals the zst's own the day is a plain
  drop. When some chosen copy comes from the gz, every chosen copy is written
  into ``<day>.tar.zst.gzmerge.tmp``, which is fsynced and must hold exactly
  the chosen set (pass 1: every gz and every old-zst key, no extra names, one
  copy per key), and it replaces the old zst under ``file_write_lock(zst)``
  after an identity recheck (maps are identity-keyed, so no map step comes
  first). The gate then runs pass 2, writes the map (``source=gz_merge``
  after a merge or a kept-tar resume), deletes a kept tar and unlinks the
  gz. The caller holds the tar and gz write locks.

  Args:
    gz_path (str): ``<day>.tar.gz``.
    zst_path (str): ``<day>.tar.zst``.
    kept_tar_path (str | None): Kept sealed ``<day>.tar`` (keep-tar days).
    resume_kept_tar (bool): Case (c): an interrupted merge left the kept tar;
      delete it even when no new merge is needed.
    zstd_threads (Any): ``archive_zstd_threads``.
    compress_level (Any): ``archive_zstd_level``.
    log_fn (Any): Logger.
    checkpoint (Callable[[], None] | None): Per-member yield poll.

  Returns:
    LegacyGzResult: ``dropped``, ``merged``, ``kept`` or ``fail``.

  Raises:
    DayCloseYieldError: The hot path wants the day (tmp removed first).
    _LegacyGzStepError: Raised inside the guarded block for a refused step
      and turned into a ``fail`` result (never escapes).
    Exception: Any other error from the streams or ``checkpoint``; the tmp
      stays until the next run or the scratch sweep removes it.

  Examples:
    >>> _merge_legacy_gz_into_zst(
    ...   "/nonexistent.tar.gz",
    ...   "/nonexistent.tar.zst",
    ...   kept_tar_path=None,
    ...   resume_kept_tar=False,
    ...   zstd_threads=1,
    ...   compress_level=3,
    ...   log_fn=None,
    ...   checkpoint=None,
    ... ).result
    'fail'
  """
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
  )

  gz_identity = file_identity(gz_path)
  zst_identity = file_identity(zst_path)
  tar_identity = file_identity(kept_tar_path) if kept_tar_path else None
  merged = False
  try:
    gz_digest = stream_archive_member_digests(gz_path, checkpoint=checkpoint)
    zst_digest = stream_archive_member_digests(zst_path, checkpoint=checkpoint)
    chosen, ties = chosen_member_copies(("zst", zst_digest), ("gz", gz_digest))
    gz_own, _ = chosen_member_copies(("gz", gz_digest))
    zst_own, _ = chosen_member_copies(("zst", zst_digest))
    counts = {
      "gz_only_n": len(gz_own.keys() - zst_own.keys()),
      "zst_only_n": len(zst_own.keys() - gz_own.keys()),
      "gz_won_n": sum(
        1 for k in gz_own.keys() & zst_own.keys() if chosen[k].source == "gz"
      ),
      "zst_won_n": sum(
        1 for k in gz_own.keys() & zst_own.keys() if chosen[k].source == "zst"
      ),
      "tie_zst_wins_n": ties,
    }
    identical = all(
      k in zst_own
      and (zst_own[k].size, zst_own[k].sha256) == (c.size, c.sha256)
      for k, c in gz_own.items()
    )
    if ties:
      day = os.path.basename(zst_path)[:10]
      _log_once_per_key(
        _GZ_GATE_LOG_STATE,
        f"tie:{day}",
        f"INFO: migrate_legacy_gz tie_zst_wins day={day} tie_zst_wins_n={ties}",
        interval_s=_GZ_GATE_LOG_INTERVAL_S,
        log_fn=log_fn,
      )
    if any(c.source == "gz" for c in chosen.values()):
      tmp = f"{zst_path}.gzmerge.tmp"
      _remove_stage_tmp(zst_path, "gzmerge")
      _emit_chosen_members(
        chosen,
        [("zst", zst_path), ("gz", gz_path)],
        tmp,
        zstd_threads=zstd_threads,
        compress_level=compress_level,
        checkpoint=checkpoint,
      )
      _fsync_path(tmp)
      pass1 = stream_archive_member_digests(tmp, checkpoint=checkpoint)
      listing = [(m.key, m.size, m.sha256) for m in pass1.members]
      want = sorted((k, c.size, c.sha256) for k, c in chosen.items())
      if sorted(listing) != want:
        raise _LegacyGzStepError("pass1:chosen_set_mismatch")
      _copy_owner_and_mode(zst_path, tmp)
      with file_write_lock(zst_path):
        if file_identity(zst_path) != zst_identity:
          raise _LegacyGzStepError("zst_changed_before_replace")
        os.replace(f"{zst_path}.gzmerge.tmp", zst_path)
        _fsync_dir(os.path.dirname(os.path.abspath(zst_path)))
      merged = True
  except DayCloseYieldError:
    _remove_stage_tmp(zst_path, "gzmerge")
    raise
  except (OSError, RuntimeError, tarfile.TarError) as exc:
    _remove_stage_tmp(zst_path, "gzmerge")
    reason = legacy_gz_fail_reason(exc)
    if log_fn:
      log_fn(
        f"ERROR legacy gz merge failed gz={gz_path} reason={reason} err={exc}",
        flush=True,
      )
    return LegacyGzResult("fail", reason)
  delete_tar = bool(kept_tar_path) and (merged or resume_kept_tar)
  ok = unlink_legacy_gz_verified(
    gz_path,
    zst_path,
    proof=GZ_PROOF_CHOSEN,
    gz_identity=gz_identity,
    expected={k: (c.size, c.sha256) for k, c in chosen.items()},
    already_locked=True,
    map_source="gz_merge" if (merged or resume_kept_tar) else None,
    log_fn=log_fn,
    checkpoint=checkpoint,
    before_unlink=(
      _kept_tar_deleter(kept_tar_path, tar_identity, log_fn)
      if delete_tar
      else None
    ),
  )
  if not ok:
    return LegacyGzResult("kept", "gate", counts)
  return LegacyGzResult("dropped" if identical else "merged", "", counts)


def legacy_gz_stage_case(tar_path: str, keep_tar: bool) -> str | None:
  """
  Return which ``migrate_legacy_gz`` case a day is in, from T0/T1 checks only.

  ``a``: a ``.tar.gz`` and no ``.tar`` (gz-only, or gz + zst). ``b``: gz, tar
  and zst with ``archive_keep_uncompressed_tar = yes`` and the tar a kept
  sealed tar (its GNU ``tvf`` listing equals the zst's valid sealed member
  map). ``c``: gz, tar and zst where the tar is not equivalent but every tar
  member is in the zst map at a size >= the tar's, and the map was written by
  a gz merge (an interrupted merge left the kept tar). Anything else
  (``None``) is not the stage's: an open or dirty tar takes the normal
  append/seal path, whose post-seal drop goes through the gate. No zst or gz
  stream runs here (T2 happens only under the seal slot).

  Args:
    tar_path (str): ``<day>.tar``.
    keep_tar (bool): ``archive_keep_uncompressed_tar``.

  Returns:
    str | None: ``a``, ``b``, ``c`` or None.

  Examples:
    >>> legacy_gz_stage_case("/nonexistent/2026-01-01.tar", False) is None
    True
  """
  zst_path, gz_path = compressed_sibling_paths(tar_path)
  if not os.path.isfile(gz_path):
    return None
  if not os.path.isfile(tar_path):
    return "a"
  if not os.path.isfile(zst_path):
    return None
  members = sealed_members_lookup(zst_path, request_rebuild=False)
  if members is None:
    return None
  try:
    tar_members = members_by_key(get_existing_archive_members(tar_path))
  except OSError, RuntimeError, TimeoutError:
    return None
  if tar_members == members:
    return "b" if keep_tar else None
  covered = all(members.get(k, -1) >= s for k, s in tar_members.items())
  if covered and sealed_member_map_source(zst_path) == "gz_merge":
    return "c"
  return None


def migrate_one_daily_legacy_gz(
  tar_path: str,
  *,
  keep_tar: bool,
  zstd_threads: Any,
  compress_level: Any,
  log_fn: Any = log_print,
  checkpoint: Callable[[], None] | None = None,
) -> LegacyGzResult:
  """
  Migrate one day's legacy ``.tar.gz`` (the ``migrate_legacy_gz`` stage core).

  The caller holds the ``<day>.tar`` write lock (and ran
  ``recover_interrupted_append`` under it), then the ``<day>.tar.gz`` write
  lock, one seal slot and the migrate single flight, and has admitted the
  space.
  Case ``a`` without a zst converts; every other stage case drops or merges.

  Args:
    tar_path (str): ``<day>.tar`` (the day_close identity).
    keep_tar (bool): ``archive_keep_uncompressed_tar``.
    zstd_threads (Any): ``archive_zstd_threads``.
    compress_level (Any): ``archive_zstd_level``.
    log_fn (Any): Logger.
    checkpoint (Callable[[], None] | None): Per-member yield poll.

  Returns:
    LegacyGzResult: The outcome; ``skipped`` when the day is not a stage day.

  Examples:
    >>> migrate_one_daily_legacy_gz(
    ...   "/nonexistent/2026-01-01.tar",
    ...   keep_tar=False,
    ...   zstd_threads=1,
    ...   compress_level=3,
    ...   log_fn=None,
    ... ).result
    'skipped'
  """
  zst_path, gz_path = compressed_sibling_paths(tar_path)
  case = legacy_gz_stage_case(tar_path, keep_tar)
  if case is None:
    return LegacyGzResult("skipped")
  if case == "a" and not os.path.isfile(zst_path):
    return _convert_legacy_gz_to_zst(
      gz_path,
      zst_path,
      zstd_threads=zstd_threads,
      compress_level=compress_level,
      log_fn=log_fn,
      checkpoint=checkpoint,
    )
  return _merge_legacy_gz_into_zst(
    gz_path,
    zst_path,
    kept_tar_path=None if case == "a" else tar_path,
    resume_kept_tar=case == "c",
    zstd_threads=zstd_threads,
    compress_level=compress_level,
    log_fn=log_fn,
    checkpoint=checkpoint,
  )


def filter_files_to_add_to_archive(
  stats_files: Any,
  existing_members: Any,
  debug: bool = False,
  *,
  archive_path: str | None = None,
) -> Any:
  """
  Return the stats file paths no archive copy covers (DL-3 coverage).

  A path is skipped when ``existing_members`` holds its member key at the
  same size, or larger with a proven prefix (``raw_member_coverage``); an
  unproven or mismatched larger copy is appended again.

  Args:
    stats_files (Any): Iterable of filesystem paths as strings.
    existing_members (Any): Member key -> size of the day's archive.
    debug (bool): Log each skipped path.
    archive_path (str | None): Archive ``existing_members`` describes; None
      allows equal size only.

  Returns:
    Any: List of paths to append.

  Examples:
    >>> filter_files_to_add_to_archive(["/nonexistent/h/1"], {"h/1": 3})
    ['/nonexistent/h/1']
  """
  from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
    COVERED,
    PREFIX_MISMATCH,
    raw_coverage_in_members,
  )

  to_add = []
  for path in stats_files:
    coverage = raw_coverage_in_members(path, existing_members, archive_path)
    if coverage != COVERED:
      to_add.append(path)
      # A mismatch is stored under its own ``.vN`` name; any other smaller
      # copy lands under the member's name, and extraction takes the later.
      if coverage != PREFIX_MISMATCH:
        _warn_smaller_copy(path, existing_members, archive_path)
    elif debug:
      log_print(f"file {path} found in archive, skipping")
  return to_add


def _warn_smaller_copy(
  path: str, members: dict[str, int], archive_path: str | None
) -> None:
  """
  Log when an append adds a smaller copy than the archive already holds.

  Args:
    path (str): Raw file about to be appended.
    members (dict[str, int]): Member key -> size of the archive.
    archive_path (str | None): Archive the append goes to.

  Returns:
    None

  Examples:
    >>> _warn_smaller_copy("/nonexistent/h/1", {"h/1": 3}, None)
  """
  key = get_tar_member_name(str(path))
  archived = int(members.get(key, -1))
  try:
    size = os.stat(path).st_size
  except OSError:
    return
  if archived > size:
    _log_once_per_key(
      _SMALLER_COPY_LOG_STATE,
      str(archive_path or os.path.dirname(path)),
      f"WARNING archive append adds a smaller copy archive={archive_path} "
      f"member={key} raw_size={size} archived_size={archived}",
      interval_s=_GZ_GATE_LOG_INTERVAL_S,
      log_fn=log_print,
    )


def get_verified_files_to_remove(
  stats_files: Any,
  existing_members: Any,
  *,
  archive_path: str | None = None,
) -> Any:
  """
  Return the stats file paths an archive copy covers (safe to remove).

  Same DL-3 coverage as ``filter_files_to_add_to_archive``: equal size, or
  a larger copy with a proven prefix.

  Args:
    stats_files (Any): Iterable of filesystem paths as strings.
    existing_members (Any): Member key -> size of the archive.
    archive_path (str | None): Archive ``existing_members`` describes; None
      allows equal size only.

  Returns:
    Any: List of covered paths.

  Examples:
    >>> get_verified_files_to_remove(["/nonexistent/h/1"], {"h/1": 3})
    []
  """
  from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
    raw_path_in_sealed_members,
  )

  return [
    path
    for path in stats_files
    if raw_path_in_sealed_members(path, existing_members, archive_path)
  ]


EMPTY_TAR_MAX_BYTES = 2 * 10240
LIVE_SEGMENT_IDLE_FLOOR_S = 6 * 3600.0


def live_segment_idle_s() -> float:
  """
  Return the seconds without a write after which ``current`` counts as closed.

  ``max(sync_seal_quiet_hours, LIVE_SEGMENT_IDLE_FLOOR_S)``: a silent node's
  ``current`` (hpcperfstats02 2026-12-08: a 20-minute replay named for
  2026-11-16, then silence) is ingested and archived like a closed segment
  instead of staying invisible to day close until the node rotates.

  Returns:
    float: Idle seconds (at least ``LIVE_SEGMENT_IDLE_FLOOR_S``).

  Examples:
    >>> live_segment_idle_s() >= LIVE_SEGMENT_IDLE_FLOOR_S
    True
  """
  quiet_s = cfg.get_sync_seal_quiet_hours() * 3600.0
  return max(quiet_s, LIVE_SEGMENT_IDLE_FLOOR_S)


def segment_is_live(
  current_inode: int | None,
  current_mtime: float,
  path_inode: int,
  now: float | None = None,
) -> bool:
  """
  Return True while a raw segment is the host's ``current`` and still written.

  The one live-segment test for discover (``sync_timedb_stats_find``), ingest,
  append and day close: same inode as ``current`` and a write to it within
  ``live_segment_idle_s()``. An idle ``current`` is closed raw; listend keeps
  writing it if the node returns, and the grown file is re-ingested and
  re-appended under the same member name (DL-3: a larger raw is not covered).

  Args:
    current_inode (int | None): Inode of the host's ``current``, or None when
      the host has none.
    current_mtime (float): Mtime of ``current`` (equal to the segment's mtime
      when the inodes match).
    path_inode (int): Inode of the segment.
    now (float | None): Clock override for tests; None reads ``time.time()``.

  Returns:
    bool: True when the segment is live.

  Examples:
    >>> segment_is_live(7, 1000.0, 7, now=1000.0 + 60)
    True
    >>> segment_is_live(7, 1000.0, 7, now=1000.0 + 7 * 86400)
    False
    >>> segment_is_live(7, 1000.0, 8, now=1000.0)
    False
  """
  if current_inode is None or current_inode != path_inode:
    return False
  clock = time.time() if now is None else now
  return clock - current_mtime < live_segment_idle_s()


def stats_file_is_active_segment(stats_path: str) -> bool:
  """
  Return True if ``stats_path`` is still being appended by listend.

  On ``$`` rotation, listend creates a new ``current`` and hard-links it to an
  epoch-named file; both names refer to the same inode until the next ``$``,
  when ``current`` is unlinked from that inode. Same inode as ``current``
  with a recent write means still active (``segment_is_live``).

  Discovery uses fd ``-X`` GNU stat inode maps (see ``sync_timedb_stats_find``); this
  helper remains for single-path checks and unit tests.

  Args:
    stats_path (str): Raw stats file path.

  Returns:
    bool: True when the path is the host's live segment.

  Examples:
    >>> stats_file_is_active_segment("/nonexistent/h/1")
    False
  """
  try:
    cur = os.stat(os.path.join(os.path.dirname(stats_path), "current"))
    st = os.stat(stats_path)
  except OSError:
    return False
  return stat.S_ISREG(cur.st_mode) and segment_is_live(
    cur.st_ino if cur.st_dev == st.st_dev else None, cur.st_mtime, st.st_ino
  )


def collect_stats_files_in_range(
  directory: Any,
  startdate: Any,
  enddate: Any,
  host_name_ext: Any,
  force_full_scan: bool = False,
  log_fn: Any | None = None,
  *,
  newest_first: bool = False,
  mtime_days: Any | None = None,
) -> Any:
  """
  Discover stats files under ``archive_dir`` via fd ``-X`` GNU stat.

  Skips the live segment: epoch files whose inode matches host ``current`` are
  omitted so sync does not race with listend appends.

  When ``mtime_days`` is a positive int, the walker uses ``--changed-within Nd``
  (incremental rescan). When ``None`` (or ``force_full_scan``), the full archive
  ages are scanned.

  When startdate is ``'all'``, ``'backlog'``, or ``'current'``, every eligible file is
    returned
  (no date filtering). Otherwise files are included if mtime or filename epoch
  falls in (startdate - 1 day, enddate]. Returns paths sorted oldest-first
  unless ``newest_first``. Empty ``host_name_ext`` returns ``[]``.

  Args:
    directory (Any): Directory passed to this helper.
    startdate (Any): Time value (``datetime``, ISO string, sentinel, or
    ``None``).
    enddate (Any): Time value (``datetime``, ISO string, sentinel, or
    ``None``).
    host_name_ext (Any): Host name ext passed to this helper.
    force_full_scan (bool): Whether to enable force full scan.
    log_fn (Any | None): One of ``Any``, ``None``.
    newest_first (bool): Boolean flag for newest first.
    mtime_days (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> collect_stats_files_in_range(0)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_stats_find import (
    discover_stats_records,
  )

  suffix = (host_name_ext or "").strip()
  if not suffix:
    return []
  effective_mtime = None if force_full_scan else mtime_days
  collect_t0 = time.monotonic()
  records = discover_stats_records(
    directory,
    startdate,
    enddate,
    host_name_ext,
    mtime_days=effective_mtime,
    newest_first=newest_first,
    log_fn=log_fn,
  )
  paths = [rec.path for rec in records]
  if log_fn is not None:
    log_fn(
      f"collect_stats_files_in_range: find paths={len(paths)} elapsed_s={time.monotonic() - collect_t0:.3f} mtime_days={'None' if effective_mtime is None else str(int(effective_mtime))}",
      flush=True,
    )
  return paths


def build_archive_mapping(
  files_to_be_archived: Any,
  tgz_archive_dir: str,
  parse_first_ts_fn: Any | None = None,
  first_timestamp_by_path: Any | None = None,
) -> Any:
  """
  Group stats file paths by daily archive path (``YYYY-MM-DD.tar.zst``).

  Uses parse_first_ts_fn to get timestamp from each file. Files with no
  parseable timestamp are skipped. Today's files are included (closed
  segments only reach this list; active segments are filtered earlier).

  Args:
    files_to_be_archived (Any): Files to be archived passed to this helper.
    tgz_archive_dir (str): String for tgz archive dir.
    parse_first_ts_fn (Any | None): One of ``Any``, ``None``.
    first_timestamp_by_path (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> build_archive_mapping(None, "x", None, None)  # doctest: +SKIP
  """
  if parse_first_ts_fn is None:
    parse_first_ts_fn = parse_first_timestamp_line
  ar_file_mapping = {}
  skipped_no_ts = 0
  skipped_samples = []
  for stats_fname in files_to_be_archived:
    precomputed_ts = None
    if first_timestamp_by_path:
      precomputed_ts = first_timestamp_by_path.get(stats_fname)
    if precomputed_ts is not None:
      t = precomputed_ts
      _jid = _host = None
    else:
      t = _read_first_timestamp_from_stats_file(stats_fname, parse_first_ts_fn)
    if t is None:
      skipped_no_ts += 1
      if len(skipped_samples) < 5:
        skipped_samples.append(os.path.basename(str(stats_fname)))
      continue
    file_date = datetime.fromtimestamp(float(t))
    archive_fname = daily_compressed_path_for_date(tgz_archive_dir, file_date)
    if archive_fname not in ar_file_mapping:
      ar_file_mapping[archive_fname] = []
    ar_file_mapping[archive_fname].append(stats_fname)
  if skipped_no_ts:
    log_print(
      f"Unable to find first timestamp in {skipped_no_ts} path(s), skipping archiving sample={','.join(skipped_samples) or '-'}",
      flush=True,
    )
  if skipped_no_ts and not ar_file_mapping:
    log_print(
      f"No files added to archive mapping ({skipped_no_ts} skipped: no timestamp)"
    )
  return ar_file_mapping

"""
Archive free-space pressure for sync_timedb: growth freezes until day close.

The pressure line X and the resume level come from
``archive_space_budget.tiers`` (``archive_space_low_pct`` of the filesystem,
at least ``PRESSURE_INFLOW_DAYS`` days of measured raw inflow, clamped
above the lower tiers).
Pressure starts when the filesystem holding ``daily_archive_dir`` or the one
holding ``archive_dir`` (each against its own size) has less than its X
free and lasts until every one has its resume level free. Under pressure
nothing grows the disk but a seal and a reflink clone append that cannot
grow the filesystem (2026-11-11):

- only clone appends run: a day whose open ``.tar`` already exists (or a
  new tar) and whose raw ``clone_capable`` reflinks writes only headers
  (``sync_timedb_tar_clone_append``); the orchestrator keeps every other
  parked day (a restore from its sealed copy, or a copying append) parked;
- every restore is refused: ``admit_restore`` denies ``growth`` and
  ``finish`` (day-close verify, open-tar repair, salvage) alike and returns
  ``SPACE_DENIED``; the append dispatch refuses a batch that would restore;
- ``archive_space_admit`` (archive helpers) refuses every op but ``seal``:
  union rebuild, salvage, corrupt-tar restore, repair and the dedupe copy;
- seal, raw delete and tar drop are never gated here (they give space back);
- the seal quiet rule (``jr.day_seal_wait_reason``) lets a day at least
  ``sync_space_pressure_seal_min_age_days`` past its end with no work held
  seal without the ``sync_seal_quiet_hours`` wait, and the append dispatch
  serves the oldest days first (always), so old days finish their clone
  appends and seal; pre-seal verify and the raw gate still run first.

Without pressure appends and restores keep the hard reserve
(``sync_archive_min_free_bytes``) plus room for the later reseal, net of the
bytes other admitted work has reserved (``reserve`` / ``reserving``).
``archive_space_admit`` subtracts the same reservations, and its callers
hold their bytes through ``archive_space_reserved`` (``ADMIT_LOCK`` makes
the check and the reservation one step).
At most ``RESTORED_TAR_CAP`` past-day tars restored from their ``.tar.zst``
(or being restored) sit on disk: ``admit_restore`` refuses a further
restore (``restored_tar_cap``) and the append dispatch parks it.
INV-NEG: pressure ends at the resume level, and day close, which frees the
space, is never gated here; a refused restore, repair or rewrite defers
(``SPACE_DENIED`` / ``env:ENOSPC`` / parked claims), never fails. The
restored-tar cap clears when a restored day reseals and drops its tar
(restored days claim day_close first).

Attributes:
  ADMIT_LOCK: Makes an ``archive_space_admit`` check and its reservation
    atomic across threads.
  RESTORED_TAR_CAP: Most restored past-day tars on disk at once (user
    decision 2026-12-23).
  CLONE_APPEND_HEADROOM_BYTES: Part of the hard reserve a clone append may use.
  PARK_FIT_TTL_S: Seconds one ``clone_append_fits`` answer is reused.
  _PARK_FIT_CACHE: Daily tar -> ``(monotonic time, fits)``.
  ALL_DAYS: Sentinel from ``_select_append_day``: no pressure, every day.
  SPACE_DENIED: Falsy restore result when ``admit_restore`` refused it.
  SPACE_DEFER_REASON: ``transient_reason`` of a repair or restore the space
    gate refused; ingest raises ``ArchiveSpaceDeferredError`` for it.
  UNKNOWN_RATIO: Restore size multiple of a sealed file with no size header.
  _DENY_LOG_STATE: Rate-limit state for ``space_pressure deny`` lines.
  _LOCK: Guards ``_STATE`` across append, day-close and census threads.
  _STATE: Pressure flag and the byte reservations of admitted work.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Iterator
from typing import Any

from hpcperfstats.dbload.lib import (
  archive_space_budget as asb,
  conf_parser as cfg,
)
from hpcperfstats.dbload.lib.print_utils import log_print

ALL_DAYS = object()
UNKNOWN_RATIO = 10
RESTORED_TAR_CAP = 2
CLONE_APPEND_HEADROOM_BYTES = 1 << 30
PARK_FIT_TTL_S = 30.0
_PARK_FIT_CACHE: dict[str, tuple[float, bool]] = {}
ADMIT_LOCK = threading.Lock()


class _SpaceDenied:
  """
  Falsy result of a restore the space gate refused (``SPACE_DENIED``).

  ``ensure_daily_tar_restored_for_append`` returns it instead of ``False``
  so callers that only test truthiness keep deferring, and the open-tar
  repair path can tell an ``env:ENOSPC`` defer from a failed restore.
  """

  def __bool__(self) -> bool:
    """
    Return False so ``if not restored`` still treats a denial as no tar.

    Returns:
      bool: Always False.

    Examples:
      >>> bool(SPACE_DENIED)
      False
    """
    return False

  def __repr__(self) -> str:
    """
    Return the sentinel's name for logs and test failures.

    Returns:
      str: ``SPACE_DENIED``.

    Examples:
      >>> SPACE_DENIED
      SPACE_DENIED
    """
    return "SPACE_DENIED"


SPACE_DENIED = _SpaceDenied()
SPACE_DEFER_REASON = "env:ENOSPC"
_LOCK = threading.Lock()
_STATE: dict[str, Any] = {}
_DENY_LOG_STATE: dict[str, dict[str, float]] = {}


def reset_for_tests() -> None:
  """
  Clear the pressure flag, reservations and deny-log rate limits.

  Returns:
    None

  Examples:
    >>> reset_for_tests()
  """
  _DENY_LOG_STATE.clear()
  with _LOCK:
    _STATE.clear()
    _STATE.update(pressure=False, reserved={})


reset_for_tests()


def _free_bytes(path: str) -> int | None:
  """
  Return free bytes on the filesystem holding ``path`` or its directory.

  Only ``path`` and its parent (the daily dir of a tar not restored yet)
  are tried: walking further up would measure the filesystem under a
  missing archive mount.

  Args:
    path (str): File or directory on the archive filesystem.

  Returns:
    int | None: Free bytes, or None when neither exists or statfs fails
    (unknown, not full).

  Examples:
    >>> _free_bytes("/") >= 0
    True
    >>> _free_bytes("/nonexistent-dir/2026-09-07.tar") is None
    True
  """
  return asb.free_bytes(path)


def _size(path: str) -> int:
  """
  Return the size of ``path`` in bytes, or 0 when it is missing.

  Args:
    path (str): File path.

  Returns:
    int: Size in bytes.

  Examples:
    >>> _size("/nonexistent-path")
    0
  """
  try:
    return int(os.path.getsize(path))
  except OSError:
    return 0


def under_pressure(path: str = "") -> bool:
  """
  Update and return the pressure state (enter below X, leave at resume).

  Measures every filesystem of ``asb.pressure_paths(path)`` (the daily
  archive and the raw archive) against its own tiers: pressure starts when
  any is below its pressure line and ends when every one has its resume
  level free. When free space or the size cannot be read (statfs error,
  missing archive dir) the state is left as it was: an unknown is not a
  full disk.

  Args:
    path (str): Path on the daily archive filesystem; empty uses the INI
      ``daily_archive_dir``.

  Returns:
    bool: True while under pressure; always False when every pressure
    line is 0 (test fixtures that set ``archive_space_low_pct`` to 0).

  Examples:
    >>> isinstance(under_pressure("/"), bool)
    True
  """
  levels = []
  unknown = False
  for p in asb.pressure_paths(path):
    t = asb.tiers(p)
    if t is not None and t.pressure_line <= 0:
      continue
    free = _free_bytes(p)
    if t is None or free is None:
      unknown = True
    else:
      levels.append((free, t))
  with _LOCK:
    if any(free < t.pressure_line for free, t in levels):
      _STATE["pressure"] = True
    elif not unknown and all(free >= t.resume for free, t in levels):
      _STATE["pressure"] = False
    return bool(_STATE["pressure"])


def below_hard_reserve(path: str = "") -> bool:
  """
  Return True when an archive filesystem has less free than the hard reserve.

  Args:
    path (str): Path on the daily archive filesystem; empty uses the INI
      ``daily_archive_dir``.

  Returns:
    bool: True when any filesystem of ``asb.pressure_paths(path)`` is known
    to be below ``sync_archive_min_free_bytes``; unknown is not below.

  Examples:
    >>> isinstance(below_hard_reserve("/"), bool)
    True
  """
  reserve = int(cfg.get_sync_archive_min_free_bytes())
  frees = [_free_bytes(p) for p in asb.pressure_paths(path)]
  return any(free is not None and free < reserve for free in frees)


def clone_append_fits(raw_path: str) -> bool:
  """
  Return True when appending ``raw_path`` clones and fits right now.

  The release rule of a space-parked append: its day needs no restore, its
  filesystem reflinks, and one member header fits. Answered per daily tar at
  most every ``PARK_FIT_TTL_S`` (parks are asked about one path at a time).

  Args:
    raw_path (str): Raw stats file of the parked append.

  Returns:
    bool: True when the append may go although pressure lasts.

  Examples:
    >>> clone_append_fits("/nonexistent/c101/not-an-epoch")
    False
  """
  from hpcperfstats.dbload.lib import sync_timedb_tar_clone_append as tca
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    daily_tar_path_for_stats_path,
  )

  tar_path = daily_tar_path_for_stats_path(
    raw_path, cfg.get_daily_archive_dir_path()
  )
  if not tar_path:
    return False
  now = time.monotonic()
  cached = _PARK_FIT_CACHE.get(tar_path)
  if cached is not None and now - cached[0] < PARK_FIT_TTL_S:
    return cached[1]
  fits = (
    restore_bytes_estimate(tar_path) == 0
    and tca.clone_capable(tar_path, raw_path)
    and fits_hard_reserve(
      tar_path, tca.CLONE_HEADER_BYTES, headroom=CLONE_APPEND_HEADROOM_BYTES
    )
  )
  _PARK_FIT_CACHE[tar_path] = (now, fits)
  return fits


def fits_hard_reserve(
  path: str, need: int, *, restore_need: int = 0, headroom: int = 0
) -> bool:
  """
  Return True when ``need`` bytes plus a later reseal keep the hard reserve.

  Args:
    path (str): Path on the archive filesystem.
    need (int): Bytes the operation writes (restore plus raw appended).
    restore_need (int): Restored tar bytes; half is kept for its reseal.
    headroom (int): Bytes of the reserve this operation may use (clone
      appends: ``CLONE_APPEND_HEADROOM_BYTES``), never more than half of it.

  Returns:
    bool: True when ``free - need - restore_need / 2`` stays at or above
    ``sync_archive_min_free_bytes`` less the headroom, or when nothing is
    written; False when free space cannot be read.

  Examples:
    >>> fits_hard_reserve("/", 0)
    True
  """
  if int(need) <= 0:
    return True
  free = _free_bytes(path)
  if free is None:
    return False  # cannot prove the reserve; callers defer
  reserve = int(cfg.get_sync_archive_min_free_bytes())
  reserve -= min(int(headroom), reserve // 2)
  left = free - reserved_bytes() - int(need) - int(restore_need) // 2
  return left >= reserve


def _tar_bytes_on_disk(tar_path: str) -> int:
  """
  Return the bytes a restore or append into ``tar_path`` has on disk.

  Counts the tar and its ``.decomp.tmp`` restore temp, so a restore's
  bytes are counted once before and after its ``os.replace``.

  Args:
    tar_path (str): Daily tar path, or ``""`` for none.

  Returns:
    int: Sum of both sizes (0 when ``tar_path`` is empty or missing).

  Examples:
    >>> _tar_bytes_on_disk("/nonexistent/2026-09-07.tar")
    0
  """
  if not tar_path:
    return 0
  return _size(tar_path) + _size(f"{tar_path}.decomp.tmp")


def reserve(key: str, nbytes: int, *, tar_path: str = "") -> None:
  """
  Hold ``nbytes`` for admitted work that has not written them yet.

  ``fits_hard_reserve`` subtracts every held reservation, so concurrent
  admissions (append batches, day-close restores) see each other. With
  ``tar_path`` the reservation shrinks as that tar (and its restore temp)
  grows, since ``free`` already reflects what was written.

  Args:
    key (str): Owner key (the daily tar path).
    nbytes (int): Bytes the work will write.
    tar_path (str): Tar the work writes into; ``""`` keeps the full
      reservation until ``release``.

  Returns:
    None

  Examples:
    >>> reserve("/d/2026-09-07.tar", 10, tar_path="/d/2026-09-07.tar")
    >>> release("/d/2026-09-07.tar")
  """
  base = _tar_bytes_on_disk(tar_path)
  with _LOCK:
    _STATE["reserved"][str(key)] = (max(0, int(nbytes)), tar_path, base)


def release(key: str) -> None:
  """
  Drop the reservation held under ``key`` (no-op when none).

  Args:
    key (str): Owner key passed to ``reserve``.

  Returns:
    None

  Examples:
    >>> release("/d/2026-09-07.tar")
  """
  with _LOCK:
    _STATE["reserved"].pop(str(key), None)


def reserved_bytes() -> int:
  """
  Return the bytes current reservations still have to write.

  Returns:
    int: Sum over reservations of ``nbytes`` minus what their tar has
    grown since ``reserve`` (never below 0).

  Examples:
    >>> reserved_bytes() >= 0
    True
  """
  with _LOCK:
    held = list(_STATE["reserved"].values())
  return sum(
    max(0, nbytes - max(0, _tar_bytes_on_disk(tar) - base))
    for nbytes, tar, base in held
  )


@contextlib.contextmanager
def reserving(key: str, nbytes: int, *, tar_path: str = "") -> Iterator[None]:
  """
  Hold a reservation for the duration of a ``with`` block.

  Args:
    key (str): Owner key (the daily tar path).
    nbytes (int): Bytes the block will write.
    tar_path (str): Tar the block writes into (see ``reserve``).

  Yields:
    None: While the reservation is held.

  Examples:
    >>> with reserving("/d/2026-09-07.tar", 5):
    ...   reserved_bytes() >= 5
    True
  """
  reserve(key, nbytes, tar_path=tar_path)
  try:
    yield
  finally:
    release(key)


def admit_restore(tar_path: str, mode: str) -> bool:
  """
  Gate a restore of ``tar_path`` from its sealed copy.

  Args:
    tar_path (str): Daily tar the restore would write.
    mode (str): ``growth`` (ingest prewarm) or ``finish`` (day close:
      verify, open-tar repair, salvage): both denied under pressure or
      while ``RESTORED_TAR_CAP`` restored tars are on disk, else the hard
      reserve; ``off``: the append dispatch already gated it.

  Returns:
    bool: True when the restore may run.

  Examples:
    >>> admit_restore("/nonexistent/2026-09-07.tar", "off")
    True
  """
  if mode == "off":
    return True
  need = restore_bytes_estimate(tar_path)
  if need > 0 and under_pressure(tar_path):
    reason = "space_pressure"
  elif need > 0 and restored_tar_cap_reached(tar_path):
    reason = "restored_tar_cap"
  elif not fits_hard_reserve(tar_path, need, restore_need=need):
    reason = "hard_reserve"
  else:
    return True
  log_deny("restore", tar_path, need, reason=f"{reason} mode={mode}")
  return False


def restored_tar_cap_reached(tar_path: str, *, in_flight: int = 0) -> bool:
  """
  Return True when ``RESTORED_TAR_CAP`` restored past-day tars are on disk.

  Counts the tars a restore tagged (``asb.tag_restored_tar``, persisted
  markers) and the days whose restore is underway (any
  ``asb.RESTORE_TMP_SUFFIXES`` temp, or a live intent marker) in the tar's
  daily directory (one ``scandir``), except ``tar_path``'s own day when it
  holds a restore temp (a resumable partial);
  ``in_flight`` adds restores submitted that have no partial yet.

  Args:
    tar_path (str): Daily tar a restore would write.
    in_flight (int): Restore batches in flight; they count at least this
      many in-progress restores.

  Returns:
    bool: True while a further restore must wait.

  Examples:
    >>> restored_tar_cap_reached("/nonexistent/2026-09-07.tar")
    False
  """
  scan = asb.scan_daily_dir(os.path.dirname(os.path.abspath(tar_path)))
  own = int(
    any(os.path.exists(f"{tar_path}{s}") for s in asb.RESTORE_TMP_SUFFIXES)
  )
  restoring = max(scan.get("restoring_n", 0) - own, int(in_flight))
  return scan.get("restored_n", 0) + restoring >= RESTORED_TAR_CAP


def log_deny(op: str, tar_path: str, need: int, *, reason: str) -> None:
  """
  Log a space-gate denial, at most once per 300 s per day and op.

  Args:
    op (str): ``restore`` or ``append``.
    tar_path (str): Daily tar the operation targets.
    need (int): Bytes the operation would write.
    reason (str): ``space_pressure`` or ``hard_reserve`` (plus detail).

  Returns:
    None

  Examples:
    >>> log_deny("append", "/d/2026-09-07.tar", 1, reason="hard_reserve")
    ... # doctest: +ELLIPSIS
    [...] WARNING: space_pressure deny op=append tar=/d/2026-09-07.tar need=1 ...
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    _rate_limited_day_info_log,
  )

  day = os.path.basename(str(tar_path))[:10]
  _rate_limited_day_info_log(
    _DENY_LOG_STATE,
    f"{day}:{op}",
    f"WARNING: space_pressure deny op={op} tar={tar_path} need={int(need)} "
    f"free={_free_bytes(tar_path)} reason={reason}",
    interval_s=300.0,
    log_fn=log_print,
  )


def _zst_frame_content_size(zst_path: str) -> int | None:
  """
  Return the uncompressed size recorded in the first zstd frame header.

  Args:
    zst_path (str): ``.zst`` file.

  Returns:
    int | None: Content size, or None when the header does not carry it.

  Examples:
    >>> _zst_frame_content_size("/nonexistent.zst") is None
    True
  """
  try:
    with open(zst_path, "rb") as fh:
      head = fh.read(18)
  except OSError:
    return None
  if len(head) < 6 or head[:4] != b"\x28\xb5\x2f\xfd":
    return None
  fhd = head[4]
  single_segment = (fhd >> 5) & 1
  fcs_len = (0, 2, 4, 8)[fhd >> 6] or (1 if single_segment else 0)
  pos = 5 + (0 if single_segment else 1) + (0, 1, 2, 4)[fhd & 3]
  field = head[pos : pos + fcs_len]
  if not fcs_len or len(field) != fcs_len:
    return None
  value = int.from_bytes(field, "little")
  return value + 256 if fcs_len == 2 else value


def restore_bytes_estimate(tar_path: str) -> int:
  """
  Estimate the bytes a restore of ``tar_path`` from its sealed copy writes.

  Args:
    tar_path (str): Daily ``YYYY-MM-DD.tar`` path.

  Returns:
    int: 0 when the tar is present and non-empty or nothing is sealed; the
    zstd frame content size when recorded; else ``UNKNOWN_RATIO`` times the
    sealed file size. A resumable restore partial's durable prefix is
    already on disk and is subtracted, never below 1, so the restore still
    counts as one.

  Examples:
    >>> restore_bytes_estimate("/nonexistent/2026-09-07.tar")
    0
  """
  from hpcperfstats.dbload.lib.zstd_cli import resume_offset

  if _size(tar_path) > 0:
    return 0
  for sealed in (f"{tar_path}.zst", f"{tar_path}.gz"):
    if os.path.isfile(sealed):
      known = sealed.endswith(".zst") and _zst_frame_content_size(sealed)
      need = int(known) if known else _size(sealed) * UNKNOWN_RATIO
      done = resume_offset(f"{tar_path}.decomp.tmp", sealed)
      return max(1, need - done) if done else need
  return 0


def census_token(daily_dir: str) -> str:
  """
  Return the census tokens for the pressure state, or ``""`` without tiers.

  The tiers shown are those of the daily archive filesystem.

  Args:
    daily_dir (str): Daily archive directory.

  Returns:
    str: `` space=ok free=<B> pressure_below=<B>`` or
    `` space=pressure free=<B> resume_at=<B>``, then `` listend_floor=<B>
    hard_reserve=<B>`` and `` inflow_day=<B>`` once inflow is measured
    (``asb.format_bytes``; ``unknown`` when the filesystem cannot be read).

  Examples:
    >>> isinstance(census_token("/"), str)
    True
  """
  t = asb.tiers(daily_dir or "/")
  if t is not None and t.pressure_line <= 0:
    return ""
  fmt = asb.format_bytes
  pressure = under_pressure(daily_dir)
  free = fmt(_free_bytes(daily_dir or "/"))
  if pressure:
    head = f" space=pressure free={free} resume_at={fmt(t and t.resume)}"
  else:
    head = f" space=ok free={free} pressure_below={fmt(t and t.pressure_line)}"
  tail = (
    f" listend_floor={fmt(t and t.listend_floor)}"
    f" hard_reserve={fmt(t and t.hard_reserve)}"
  )
  if t is not None and t.inflow_per_day is not None:
    tail += f" inflow_day={fmt(t.inflow_per_day)}"
  return head + tail

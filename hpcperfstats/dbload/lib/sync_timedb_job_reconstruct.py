"""
Brownfield reconstruct helpers for sync_timedb greenfield job queues.

Classify closed raw paths and day-close targets from disk + Timescale +
durable marks and enqueue only when complete predicates are false. An empty
job store is no proof of catch-up, and the ``.sync_timedb_state.json``
checkpoint is never read.

Attributes:
  SEAL_QUIET_WAIT_REASONS: Tokens :func:`seal_quiet_wait_reason` returns for
    a day that may not seal yet.
  DEFAULT_INGEST_HOT_DAYS: Hot-band window when INI is not consulted yet.
  _DISCOVER_UNREADABLE_TARS: Open daily tar path -> ``(st_size,
    st_mtime_ns)`` whose GNU ``tvf`` failed in discover; that identity is
    answered "needs append" without listing it again.
"""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from hpcperfstats.dbload.lib import sync_timedb_job_store as jq
from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
  day_remainder,
  note_day_remainder,
  remainder_day_for_identity,
)
from hpcperfstats.dbload.lib.sync_timedb_stats_find import (
  is_internal_archive_stats_path,
)

SEAL_QUIET_WAIT_REASONS = ("append_pending", "quiet_wait")
DEFAULT_INGEST_HOT_DAYS = 8
_DISCOVER_UNREADABLE_TARS: dict[str, tuple[int, int]] = {}


def _default_listend_enabled() -> bool:
  """
  Read ``listend_db_ingest_enabled`` from conf; False on any config error.

  Returns:
    bool: Live listend DB ingest switch.

  Examples:
    >>> isinstance(_default_listend_enabled(), bool)
    True
  """
  from hpcperfstats.dbload.lib import conf_parser as cfg

  try:
    return bool(cfg.get_listend_db_ingest_enabled())
  except Exception:
    return False


def ingest_is_complete(
  path: str,
  *,
  archive_data_dir: str | None = None,
  listend_enabled: bool | None = None,
  has_file_complete_fn: Callable[[str], bool] | None = None,
  has_zero_host_fn: Callable[[str], bool] | None = None,
  head_tail_ready_fn: Callable[[str], bool] | None = None,
) -> bool:
  """
  True when the ingest complete predicate holds for a closed raw path.

  Complete = file-complete mark or zero-host mark; when listend is off, also
  accept Timescale head+tail readiness. When listend is on, never treat
  live-only head+tail as complete (marks only).

  Args:
    path (str): Closed raw stats path.
    archive_data_dir (str | None): Archive root for mark sidecars; ``None``
      uses each mark helper's default archive dir.
    listend_enabled (bool | None): Override for live listend; ``None`` reads
      INI via :func:`_default_listend_enabled`.
    has_file_complete_fn (Callable[[str], bool] | None): Injectable
      file-complete mark probe.
    has_zero_host_fn (Callable[[str], bool] | None): Injectable zero-host
      mark probe.
    head_tail_ready_fn (Callable[[str], bool] | None): Injectable head+tail
      Timescale probe used only when listend is off.

  Returns:
    bool: True when reconstruct must **not** ``ZADD`` ingest for ``path``.

  Examples:
    >>> ingest_is_complete(
    ...   "/x",
    ...   listend_enabled=True,
    ...   has_file_complete_fn=lambda p: True,
    ...   has_zero_host_fn=lambda p: False,
    ... )
    True
    >>> ingest_is_complete(
    ...   "/x",
    ...   listend_enabled=True,
    ...   has_file_complete_fn=lambda p: False,
    ...   has_zero_host_fn=lambda p: False,
    ...   head_tail_ready_fn=lambda p: True,
    ... )
    False
  """
  text = str(path or "").strip()
  if not text:
    return False

  if has_file_complete_fn is not None:
    file_ok = bool(has_file_complete_fn(text))
  else:
    from hpcperfstats.dbload.lib.sync_timedb_file_complete_ingest_mark import (
      has_file_complete_ingest_mark,
    )

    file_ok = bool(
      has_file_complete_ingest_mark(
        text,
        archive_data_dir=archive_data_dir,
      )
    )

  if has_zero_host_fn is not None:
    zero_ok = bool(has_zero_host_fn(text))
  else:
    from hpcperfstats.dbload.lib.sync_timedb_zero_host_ingest_mark import (
      has_zero_host_ingest_mark,
    )

    zero_ok = bool(
      has_zero_host_ingest_mark(
        text,
        archive_data_dir=archive_data_dir,
      )
    )

  if file_ok or zero_ok:
    return True

  live = (
    bool(listend_enabled)
    if listend_enabled is not None
    else _default_listend_enabled()
  )
  if live:
    return False

  if head_tail_ready_fn is not None:
    return bool(head_tail_ready_fn(text))

  from hpcperfstats.dbload.lib.sync_timedb_ingest_readiness import (
    stats_file_head_ingested_in_db,
  )

  return bool(stats_file_head_ingested_in_db(text))


def append_is_complete(
  path: str,
  tgz_archive_dir: str,
  *,
  needs_append_fn: Callable[[str, str], bool] | None = None,
) -> bool:
  """
  True when open-tar / sealed membership already matches the closed raw.

  Complete = not :func:`raw_stats_path_needs_tar_append` (AR-06 open-tar
  authority when mutable ``.tar`` exists).

  Args:
    path (str): Closed raw stats path.
    tgz_archive_dir (str): Daily archive directory.
    needs_append_fn (Callable[[str, str], bool] | None): Injectable
      ``needs_append`` probe; default uses archive helpers.

  Returns:
    bool: True when reconstruct must **not** ``RPUSH`` append for ``path``.

  Examples:
    >>> append_is_complete(
    ...   "/raw/a",
    ...   "/daily",
    ...   needs_append_fn=lambda p, d: False,
    ... )
    True
    >>> append_is_complete(
    ...   "/raw/a",
    ...   "/daily",
    ...   needs_append_fn=lambda p, d: True,
    ... )
    False
  """
  text = str(path or "").strip()
  archive = str(tgz_archive_dir or "").strip()
  if not text or not archive:
    return False
  if needs_append_fn is not None:
    needs = bool(needs_append_fn(text, archive))
  else:
    from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
      raw_stats_path_needs_tar_append,
    )

    needs = bool(raw_stats_path_needs_tar_append(text, archive))
  return not needs


def discover_raw_needs_tar_append(
  stats_path: str,
  tgz_archive_dir: str,
  *,
  first_ts: Any | None = None,
  enqueue_populate_on_cold: bool = True,
) -> bool:
  """
  Discover/reconstruct skip-complete probe that never waits on sealed populate.

  Open mutable ``.tar`` and warm members store ``HGET`` may still skip enqueue. Cold
  a cold members store (sealed-only day) returns ``True`` so discover
  enqueues append (at-least-once). A tar this process is sealing returns
  ``False`` without reading it (``tar_seal_in_progress``). An open tar GNU
  ``tvf`` cannot list (truncated) returns ``True`` so the append worker
  repairs it; each tar identity is listed once. Workers keep
  :func:`raw_stats_path_needs_tar_append` / ``populate_and_wait``.

  Args:
    stats_path (str): Closed raw stats path.
    tgz_archive_dir (str): Daily archive directory.
    first_ts (Any | None): Optional first timestamp hint for day derive.
    enqueue_populate_on_cold (bool): When True and the members store is cold with a
      populate source, fire-and-forget enqueue populate-pool work.

  Returns:
    bool: True when discover should enqueue an append job for ``stats_path``.

  Examples:
    >>> discover_raw_needs_tar_append("/nope", "/daily")
    False
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _daily_archive_members_cache_key,
    _derive_stats_path_date,
    _lookup_daily_archive_members_cache,
    daily_archive_populate_source_exists,
    daily_compressed_path_for_date,
    daily_tar_path_from_compressed,
    get_mutable_tar_authority_member_map,
    get_tar_member_name,
    normalize_daily_compressed_path,
    stats_file_is_active_segment,
    tar_seal_in_progress,
  )

  text = str(stats_path or "").strip()
  archive = str(tgz_archive_dir or "").strip()
  if not text or not archive:
    return False
  if not os.path.isfile(text):
    return False
  if stats_file_is_active_segment(text):
    return False
  file_date = _derive_stats_path_date(text, first_ts)
  if file_date is None:
    return False
  try:
    expected_size = os.path.getsize(text)
  except OSError:
    return True
  member_name = get_tar_member_name(text)
  compressed_path = daily_compressed_path_for_date(archive, file_date)
  canonical = normalize_daily_compressed_path(compressed_path)
  tar_path = daily_tar_path_from_compressed(canonical)
  if os.path.isfile(tar_path):
    # A seal holds the tar's write lock for hours and starts only once every
    # closed raw file of the day is in the tar or its sealed copy, so the day
    # needs no append; reading it would wait 60 s per file and, timed out,
    # queue one anyway (hpcperfstats01 2026-11-02: 647 waits on 07-31).
    if tar_seal_in_progress(tar_path):
      return False
    # A tar tvf cannot list (truncated) is queued for the append worker's
    # repair, once per tar identity, never raised: the raise killed every
    # whole-archive walk at that day (hpcperfstats01 2026-11-11: 10-14.tar).
    try:
      st = os.stat(tar_path)
      ident = (st.st_size, st.st_mtime_ns)
      if _DISCOVER_UNREADABLE_TARS.get(tar_path) != ident:
        members = get_mutable_tar_authority_member_map(tar_path)
        return members.get(member_name) != expected_size
    except OSError:
      return True
    except RuntimeError as exc:
      _DISCOVER_UNREADABLE_TARS[tar_path] = ident
      log_print(f"WARN: discover open tar unreadable tar={tar_path} err={exc}")
    return True
  if not daily_archive_populate_source_exists(canonical):
    return True
  members = _lookup_daily_archive_members_cache(compressed_path)
  if members is not None:
    return members.get(member_name) != expected_size
  try:
    from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
      build_archive_members_keys,
      enqueue_archive_members_populate,
      member_match_when_warm,
    )
  except Exception:
    return True
  warm: bool | None = None
  try:
    cache_key = _daily_archive_members_cache_key(canonical)
    keys = build_archive_members_keys(cache_key)
    warm = member_match_when_warm(
      keys,
      member_name,
      expected_size,
    )
    if warm is True:
      return False
    if warm is False:
      return True
  except Exception:
    warm = None
  if enqueue_populate_on_cold:
    with contextlib.suppress(Exception):
      enqueue_archive_members_populate(canonical, file_date.isoformat())
  return True


def discover_append_is_complete(
  path: str,
  tgz_archive_dir: str,
  **_kwargs: Any,
) -> bool:
  """
  Discover-scoped ``append_is_complete`` that never blocks on sealed populate.

  Args:
    path (str): Closed raw stats path.
    tgz_archive_dir (str): Daily archive directory.
    **_kwargs (Any): Extra kwargs from classify injectables (ignored).

  Returns:
    bool: True when discover must **not** enqueue append for ``path``.

  Examples:
    >>> discover_append_is_complete("/nope", "/daily")
    True
  """
  return not discover_raw_needs_tar_append(path, tgz_archive_dir)


def discover_ingest_is_complete(
  path: str,
  archive_data_dir: str | None = None,
  **_kwargs: Any,
) -> bool:
  """
  Discover-scoped ``ingest_is_complete`` that reads the marks only.

  The live-off head/tail DB probe runs once per unmarked file; the serial
  discover walk did it against a DB saturated by ingest (hpcperfstats04
  2026-10-29: about 7 files/s). An unmarked file is queued instead and the
  ingest worker runs the same head/tail check: an already-ingested file
  becomes ``db_skip`` and gets its file-complete mark, so later walks skip it.

  Args:
    path (str): Closed raw stats path.
    archive_data_dir (str | None): Archive root for mark sidecars.
    **_kwargs (Any): Extra kwargs from classify injectables (``listend_enabled``
      is ignored: the marks are read either way).

  Returns:
    bool: True when the file-complete or zero-host mark exists.

  Examples:
    >>> discover_ingest_is_complete("/nope", archive_data_dir="/nope")
    False
  """
  # listend_enabled=True stops ingest_is_complete after the marks.
  return ingest_is_complete(
    path,
    archive_data_dir=archive_data_dir,
    listend_enabled=True,
  )


def select_ingest_band(
  day: date,
  *,
  today: date,
  hot_days: int = DEFAULT_INGEST_HOT_DAYS,
) -> str:
  """
  Choose ``hot`` or ``catchup`` for an ingest identity's calendar day.

  Args:
    day (date): Calendar day of the raw file.
    today (date): Local \"today\" for the hot window.
    hot_days (int): Inclusive hot window length (default 8).

  Returns:
    str: ``\"hot\"`` when ``0 <= (today - day).days < hot_days``, else
    ``\"catchup\"``.

  Examples:
    >>> select_ingest_band(
    ...   date(2026, 8, 20), today=date(2026, 8, 24), hot_days=8
    ... )
    'hot'
    >>> select_ingest_band(
    ...   date(2026, 6, 1), today=date(2026, 8, 24), hot_days=8
    ... )
    'catchup'
  """
  age = (today - day).days
  if age < 0:
    return "hot"
  if age < max(1, int(hot_days)):
    return "hot"
  return "catchup"


def day_end_epoch(day: date) -> float:
  """
  Return the unix time of the end of a calendar day in local wall time.

  Args:
    day (date): Calendar day.

  Returns:
    float: Unix seconds of the next day's local midnight.

  Examples:
    >>> day_end_epoch(date(2026, 8, 1)) - day_end_epoch(date(2026, 7, 31))
    86400.0
  """
  end = datetime(day.year, day.month, day.day) + timedelta(days=1)
  return end.timestamp()


def seal_quiet_wait_reason(
  day: date,
  *,
  last_append_ts: float | None,
  pending: int,
  now: float,
  quiet_hours: float,
) -> str:
  """
  Return why the day may not seal yet, or ``""`` when it is quiet.

  A day is quiet once no ingest or append work is held for it and
  ``quiet_hours`` have passed since the later of its end and its last
  member-writing append. Every seal and reseal waits on this one rule.

  Args:
    day (date): Calendar day of the daily tar.
    last_append_ts (float | None): Unix time of the last append that wrote
      members (the stamp, or its tar-mtime fallback); None when unknown.
    pending (int): Ingest and append work held for the day (queued,
      claimed, parked or in a live dead letter).
    now (float): Unix time to judge at.
    quiet_hours (float): ``sync_seal_quiet_hours``.

  Returns:
    str: ``append_pending``, ``quiet_wait`` or ``""`` (quiet).

  Examples:
    >>> end = day_end_epoch(date(2026, 8, 1))
    >>> seal_quiet_wait_reason(
    ...   date(2026, 8, 1),
    ...   last_append_ts=None,
    ...   pending=0,
    ...   now=end + 25 * 3600,
    ...   quiet_hours=24.0,
    ... )
    ''
    >>> seal_quiet_wait_reason(
    ...   date(2026, 8, 1),
    ...   last_append_ts=end + 10 * 3600,
    ...   pending=0,
    ...   now=end + 25 * 3600,
    ...   quiet_hours=24.0,
    ... )
    'quiet_wait'
    >>> seal_quiet_wait_reason(
    ...   date(2026, 8, 1),
    ...   last_append_ts=None,
    ...   pending=1,
    ...   now=end + 99 * 3600,
    ...   quiet_hours=24.0,
    ... )
    'append_pending'
  """
  if pending > 0:
    return "append_pending"
  start = max(day_end_epoch(day), float(last_append_ts or 0.0))
  return "" if now >= start + float(quiet_hours) * 3600.0 else "quiet_wait"


def day_seal_wait_reason(
  day: date,
  *,
  job_store: Any | None = None,
  tar_path: str = "",
  now: float | None = None,
) -> str:
  """
  Judge the seal quiet rule for one day from the live process state.

  Pending work is this day's ingest and append remainder (queued, claimed
  or parked; DE-32) plus its live ingest/append dead letters. The last
  append is the job store stamp; a day with none (appended before the
  stamp existed) uses the open tar's mtime, which every append moves and
  which is never older than the last append, and pins it as the stamp. A
  day with neither starts its clock at its end. Cheapest checks first: a day younger than its end plus
  ``sync_seal_quiet_hours`` returns without a ``stat``. Under space
  pressure a day at least ``sync_space_pressure_seal_min_age_days`` past
  its end with no work pending is quiet without the wait since its last
  append (day close still runs pre-seal verify and the raw gate).

  Args:
    day (date): Calendar day of the daily tar.
    job_store (Any | None): ``SyncTimedbJobStore`` (stamps and the archive
      dir of the dead-letter sidecar); None uses neither.
    tar_path (str): The day's ``.tar`` path for the mtime fallback.
    now (float | None): Unix time; defaults to now.

  Returns:
    str: ``append_pending``, ``quiet_wait`` or ``""`` (quiet).

  Examples:
    >>> day_seal_wait_reason(date(2999, 1, 1))
    'quiet_wait'
  """
  from hpcperfstats.dbload.lib import sync_timedb_space_pressure as sp
  from hpcperfstats.dbload.lib.conf_parser import (
    get_sync_seal_quiet_hours,
    get_sync_space_pressure_seal_min_age_days,
  )

  clock = time.time() if now is None else float(now)
  quiet_h = get_sync_seal_quiet_hours()
  if clock < day_end_epoch(day) + quiet_h * 3600.0:
    return "quiet_wait"
  key = day.isoformat()
  pending = day_remainder(jq.JOB_KIND_APPEND, key) + day_remainder(
    jq.JOB_KIND_INGEST, key
  )
  if not pending:
    archive_dir = str(getattr(job_store, "archive_dir", "") or "")
    pending = jq.live_dead_letter_day_counts(archive_dir).get(key, 0)
  min_age_s = get_sync_space_pressure_seal_min_age_days() * 86400.0
  if (
    not pending
    and clock >= day_end_epoch(day) + min_age_s
    and sp.under_pressure(tar_path)
  ):
    return ""
  stamp_fn = getattr(job_store, "day_last_append", None)
  last = stamp_fn(key) if callable(stamp_fn) else None
  if last is None and tar_path:
    with contextlib.suppress(OSError):
      last = os.stat(tar_path).st_mtime
    # Pin the fallback as the stamp so a later rewrite of the tar that is
    # not an append (union rebuild, dedupe, restore) cannot move it.
    note_fn = getattr(job_store, "note_day_appended", None)
    if last is not None and callable(note_fn):
      note_fn(key, last)
  return seal_quiet_wait_reason(
    day, last_append_ts=last, pending=pending, now=clock, quiet_hours=quiet_h
  )


def day_close_is_complete(
  tar_path: str,
  *,
  calendar_day: date | None = None,
  filesystem_complete: bool | None = None,
  filesystem_complete_fn: Callable[[str], bool] | None = None,
  seal_quiet: bool | None = None,
  job_store: Any | None = None,
  phase_name: str | None = None,
) -> bool:
  """
  True when day_close complete predicates hold (filesystem + seal quiet).

  Manifest / removal ``phase_name`` (including ghost ``phase=done``) is
  **ignored** - it is not reconstruct source of truth.

  Args:
    tar_path (str): Daily ``YYYY-MM-DD.tar`` path (may be absent on disk).
    calendar_day (date | None): Day for the quiet rule; when ``None``,
      parsed from ``tar_path`` basename when possible.
    filesystem_complete (bool | None): Injected FS-complete result.
    filesystem_complete_fn (Callable[[str], bool] | None): Probe used when
      ``filesystem_complete`` is ``None``.
    seal_quiet (bool | None): Injected quiet result; ``None`` judges
      :func:`day_seal_wait_reason`.
    job_store (Any | None): Job store for :func:`day_seal_wait_reason`.
    phase_name (str | None): Ignored day-raw-removal / hint phase.

  Returns:
    bool: True when reconstruct must **not** enqueue ``day_close``.

  Examples:
    >>> day_close_is_complete(
    ...   "/d/2026-08-01.tar",
    ...   calendar_day=date(2026, 8, 1),
    ...   filesystem_complete=True,
    ...   seal_quiet=True,
    ...   phase_name="done",
    ... )
    True
    >>> day_close_is_complete(
    ...   "/d/2026-08-01.tar",
    ...   calendar_day=date(2026, 8, 1),
    ...   filesystem_complete=False,
    ...   seal_quiet=True,
    ...   phase_name="done",
    ... )
    False
  """
  del phase_name  # Ghost phase=done must not authorize complete.
  tar_norm = os.path.normpath(str(tar_path or ""))
  if not tar_norm:
    return False

  if filesystem_complete is None:
    if filesystem_complete_fn is not None:
      filesystem_complete = bool(filesystem_complete_fn(tar_norm))
    else:
      from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
        day_close_filesystem_complete,
      )

      filesystem_complete = bool(day_close_filesystem_complete(tar_norm))
  if not bool(filesystem_complete):
    return False

  if seal_quiet is None:
    day = calendar_day or _day_from_tar_path(tar_norm)
    if day is None:
      return False
    seal_quiet = not day_seal_wait_reason(
      day, job_store=job_store, tar_path=tar_norm
    )
  return bool(seal_quiet)


def _day_from_tar_path(tar_path: str) -> date | None:
  """
  Parse the calendar day from a ``YYYY-MM-DD.tar`` path or day token.

  Args:
    tar_path (str): Daily tar path or bare day token.

  Returns:
    date | None: Day, or None when the basename is not a day.

  Examples:
    >>> _day_from_tar_path("/d/2026-08-01.tar")
    datetime.date(2026, 8, 1)
    >>> _day_from_tar_path("/d/x.tar") is None
    True
  """
  base = os.path.basename(os.path.normpath(str(tar_path or "")))
  stem = base[:-4] if base.endswith(".tar") else base
  try:
    return date.fromisoformat(stem[:10]) if len(stem) >= 10 else None
  except ValueError:
    return None


@dataclass(frozen=True)
class ClosedPathReconstructPlan:
  """
  Would-enqueue plan for one closed raw stats path.

  Attributes:
    path: Normalized closed raw path.
    identity: Ingest ZSET identity (stable normalized path).
    fingerprint: Size/mtime encoding stored on the payload HASH.
    needs_ingest: True when ingest complete predicate is false.
    needs_append: True when append complete predicate is false; True
      without a lookup while ``needs_ingest`` (append follows ingest, and
      every consumer reads it only when ``needs_ingest`` is false).
    calendar_day: Resolved calendar day, if known.
    tar_path: Daily tar path for the day, if known.
  """

  path: str
  identity: str
  needs_ingest: bool
  needs_append: bool
  calendar_day: date | None
  tar_path: str | None
  fingerprint: str = ""


def classify_closed_raw_path(
  path: str,
  *,
  tgz_archive_dir: str,
  size: int,
  mtime_ns: int,
  calendar_day: date | None = None,
  tar_path: str | None = None,
  archive_data_dir: str | None = None,
  listend_enabled: bool | None = None,
  ingest_is_complete_fn: Callable[..., bool] | None = None,
  append_is_complete_fn: Callable[..., bool] | None = None,
) -> ClosedPathReconstructPlan:
  """
  Classify one closed raw path into would-enqueue ingest/append needs.

  Treats internal archive sidecars and live ``current`` hardlinks as
  not-closed (``needs_ingest`` and ``needs_append`` false). Does not read
  ``.sync_timedb_state.json``. Callers inject complete predicates for host
  unit tests; production defaults use marks / open-tar.

  Args:
    path (str): Closed raw stats path.
    tgz_archive_dir (str): Daily archive directory.
    size (int): Byte size fingerprint for ingest identity.
    mtime_ns (int): ``st_mtime_ns`` fingerprint for ingest identity.
    calendar_day (date | None): Optional known calendar day.
    tar_path (str | None): Optional known daily tar path.
    archive_data_dir (str | None): Archive root for mark helpers.
    listend_enabled (bool | None): Live listend override for ingest complete.
    ingest_is_complete_fn (Callable[..., bool] | None): Injectable ingest
      complete predicate.
    append_is_complete_fn (Callable[..., bool] | None): Injectable append
      complete predicate.

  Returns:
    ClosedPathReconstructPlan: Would-enqueue plan (may enqueue nothing).

  Examples:
    >>> p = classify_closed_raw_path(
    ...   "/raw/a",
    ...   tgz_archive_dir="/daily",
    ...   size=1,
    ...   mtime_ns=2,
    ...   calendar_day=date(2026, 8, 1),
    ...   ingest_is_complete_fn=lambda **k: False,
    ...   append_is_complete_fn=lambda **k: False,
    ... )
    >>> p.needs_ingest and p.needs_append
    True
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    stats_file_is_active_segment,
  )

  norm = os.path.normpath(str(path or ""))
  if is_internal_archive_stats_path(norm) or stats_file_is_active_segment(
    norm,
  ):
    return ClosedPathReconstructPlan(
      path=norm,
      identity=jq.ingest_identity(norm, size, mtime_ns),
      needs_ingest=False,
      needs_append=False,
      calendar_day=calendar_day,
      tar_path=tar_path,
      fingerprint=jq.ingest_fingerprint(size, mtime_ns),
    )
  identity = jq.ingest_identity(norm, size, mtime_ns)
  fingerprint = jq.ingest_fingerprint(size, mtime_ns)
  archive = str(tgz_archive_dir or "").strip()

  if ingest_is_complete_fn is not None:
    complete_ingest = bool(
      ingest_is_complete_fn(
        path=norm,
        archive_data_dir=archive_data_dir,
        listend_enabled=listend_enabled,
      )
    )
  else:
    complete_ingest = ingest_is_complete(
      norm,
      archive_data_dir=archive_data_dir,
      listend_enabled=listend_enabled,
    )

  # Append follows ingest: no open-tar lookup (a full tvf of a changing
  # multi-GB tar) for a file that still needs ingest (hpcperfstats04
  # 2026-10-29: 2 of 3 discover py-spy samples).
  complete_append = False
  if not complete_ingest:
    pass
  elif append_is_complete_fn is not None:
    complete_append = bool(
      append_is_complete_fn(
        path=norm,
        tgz_archive_dir=archive,
      )
    )
  else:
    complete_append = append_is_complete(norm, archive)

  resolved_tar = tar_path
  if resolved_tar is None and calendar_day is not None and archive:
    resolved_tar = os.path.normpath(
      os.path.join(archive, f"{calendar_day.isoformat()}.tar")
    )

  return ClosedPathReconstructPlan(
    path=norm,
    identity=identity,
    needs_ingest=not complete_ingest,
    needs_append=not complete_append,
    calendar_day=calendar_day,
    tar_path=resolved_tar,
    fingerprint=fingerprint,
  )


def enqueue_reconstruct_jobs_for_closed_path(
  client: Any,
  plan: ClosedPathReconstructPlan,
  *,
  today: date,
  hot_days: int = DEFAULT_INGEST_HOT_DAYS,
  archive_data_dir: str | None = None,
  over_cap: bool = False,
) -> dict[str, bool]:
  """
  Enqueue ingest/append jobs only for incomplete predicates on ``plan``.

  Skips ``ZADD`` / ``RPUSH`` when the corresponding complete predicate is
  already true (``needs_*`` false). Empty job store before this call still does
  not mean caught up.

  Args:
    client (Any): :class:`SyncTimedbJobStore`; None enqueues nothing.
    plan (ClosedPathReconstructPlan): Classify result for one closed path.
    today (date): Local today for hot/catchup score encode.
    hot_days (int): Hot-band window length.
    archive_data_dir (str | None): Archive root for queue dead-letter skip.
    over_cap (bool): Admit the ingest ``ZADD`` past the discover cap
      (day-close handoff).

  Returns:
    dict[str, bool]: ``{\"ingest\": bool, \"append\": bool}`` for what was
    enqueued; ``ingest`` is False when the store refused the add (cap) and
    the file is neither queued nor in flight.

  Examples:
    >>> store = jq.SyncTimedbJobStore("")
    >>> plan = ClosedPathReconstructPlan(
    ...   path="/a",
    ...   identity="/a|1|2",
    ...   needs_ingest=True,
    ...   needs_append=False,
    ...   calendar_day=date(2026, 8, 20),
    ...   tar_path=None,
    ... )
    >>> enqueue_reconstruct_jobs_for_closed_path(
    ...   store, plan, today=date(2026, 8, 24)
    ... )
    {'ingest': True, 'append': False}
    >>> store.ingest_identities()
    ['/a|1|2']
  """
  enqueued = {"ingest": False, "append": False}
  if client is None or plan is None:
    return enqueued
  root = str(archive_data_dir or "").strip()

  if plan.needs_ingest:
    if root and jq.dead_letter_blocked(
      root,
      kind=jq.JOB_KIND_INGEST,
      identity=plan.identity,
    ):
      pass
    elif plan.calendar_day is None:
      # Refusing to substitute today: an unresolved day cannot be banded.
      pass
    else:
      day = plan.calendar_day
      band = select_ingest_band(day, today=today, hot_days=hot_days)
      score = jq.encode_ingest_score(
        band=band,
        day=day,
        today=today,
        identity=plan.identity,
      )
      from hpcperfstats.dbload.lib.sync_timedb_job_discover import (
        _ingest_queued,
      )

      added = jq.zadd_ingest_job(
        client,
        identity=plan.identity,
        score=score,
        fingerprint=plan.fingerprint or None,
        over_cap=over_cap,
      )
      remainder_day = remainder_day_for_identity(plan.identity)
      if added and remainder_day:
        note_day_remainder(jq.JOB_KIND_INGEST, remainder_day, 1)
      # A refused add (ingest cap) is not queued; the caller must see that.
      enqueued["ingest"] = bool(added) or _ingest_queued(client, plan.identity)

  if plan.needs_append and not plan.needs_ingest:
    if root and jq.dead_letter_blocked(
      root,
      kind=jq.JOB_KIND_APPEND,
      identity=plan.path,
    ):
      pass
    else:
      added = jq.enqueue_list_job(
        client,
        kind=jq.JOB_KIND_APPEND,
        identity=plan.path,
        dedupe=True,
      )
      remainder_day = remainder_day_for_identity(plan.path) if added else None
      if remainder_day:
        note_day_remainder(jq.JOB_KIND_APPEND, remainder_day, 1)
      enqueued["append"] = True

  return enqueued


def enqueue_day_close_if_needed(
  client: Any,
  tar_path: str,
  *,
  calendar_day: date | None = None,
  phase_name: str | None = None,
  filesystem_complete: bool | None = None,
  seal_quiet: bool | None = None,
) -> bool:
  """
  ``RPUSH`` a day_close job when filesystem + seal-quiet predicates are incomplete.

  Ghost ``phase=done`` does not skip enqueue. Complete identities are not
  enqueued.

  Args:
    client (Any): :class:`SyncTimedbJobStore`; None enqueues nothing.
    tar_path (str): Daily tar identity / path.
    calendar_day (date | None): Day for the quiet rule when not injected.
    phase_name (str | None): Ignored removal/manifest phase.
    filesystem_complete (bool | None): Injected FS-complete.
    seal_quiet (bool | None): Injected seal-quiet result.

  Returns:
    bool: True when a day_close identity was enqueued.

  Examples:
    >>> store = jq.SyncTimedbJobStore("")
    >>> enqueue_day_close_if_needed(
    ...   store,
    ...   "/d/2026-08-01.tar",
    ...   calendar_day=date(2026, 8, 1),
    ...   phase_name="done",
    ...   filesystem_complete=False,
    ...   seal_quiet=True,
    ... )
    True
    >>> store.list_slice("day_close", 0, -1)
    ['/d/2026-08-01.tar']
    >>> enqueue_day_close_if_needed(
    ...   store,
    ...   "/d/2026-08-02.tar",
    ...   filesystem_complete=True,
    ...   seal_quiet=True,
    ... )
    False
  """
  if client is None:
    return False
  if day_close_is_complete(
    tar_path,
    calendar_day=calendar_day,
    filesystem_complete=filesystem_complete,
    seal_quiet=seal_quiet,
    job_store=client,
    phase_name=phase_name,
  ):
    return False
  return bool(
    jq.enqueue_list_job(
      client,
      kind=jq.JOB_KIND_DAY_CLOSE,
      identity=os.path.normpath(str(tar_path)),
      dedupe=True,
    )
  )


def enqueue_cheap_day_close_if_needed(
  client: Any,
  tar_path: str,
  *,
  calendar_day: date | None = None,
  phase_name: str | None = None,
  seal_quiet: bool | None = None,
  now: float | None = None,
) -> bool:
  """
  Enqueue day_close without a blocking filesystem remaining-raw find.

  Append/reconstruct coordinators must not call
  ``day_close_filesystem_complete`` (archive-wide find). Inject
  ``filesystem_complete=False`` so job-store LIST dedupe can keep at most one
  queued/inflight identity per tar; day_close **workers** own the full FS
  probe. Skip a day that is not seal-quiet (:func:`day_seal_wait_reason`):
  its claim would only wait, and the daily-dir scan enqueues it once it is.

  Args:
    client (Any): :class:`SyncTimedbJobStore`; None enqueues nothing.
    tar_path (str): Daily tar identity / path.
    calendar_day (date | None): Day for the quiet rule when not parsed from
      ``tar_path`` basename.
    phase_name (str | None): Ignored removal/manifest phase.
    seal_quiet (bool | None): Injected quiet result; when ``None``, judged
      from the calendar day and the job store.
    now (float | None): Unix time for the quiet rule.

  Returns:
    bool: True when a day_close identity was enqueued.

  Examples:
    >>> store = jq.SyncTimedbJobStore("")
    >>> enqueue_cheap_day_close_if_needed(
    ...   store,
    ...   "/d/2026-08-01.tar",
    ...   seal_quiet=True,
    ... )
    True
    >>> enqueue_cheap_day_close_if_needed(
    ...   store,
    ...   "/d/2026-08-02.tar",
    ...   seal_quiet=False,
    ... )
    False
    >>> store.list_slice("day_close", 0, -1)
    ['/d/2026-08-01.tar']
  """
  cal = calendar_day or _day_from_tar_path(tar_path)
  quiet = seal_quiet
  if quiet is None and cal is not None:
    quiet = not day_seal_wait_reason(
      cal, job_store=client, tar_path=str(tar_path or ""), now=now
    )
  if quiet is False:
    return False
  return enqueue_day_close_if_needed(
    client,
    tar_path,
    calendar_day=cal,
    phase_name=phase_name,
    filesystem_complete=False,
    seal_quiet=quiet,
  )

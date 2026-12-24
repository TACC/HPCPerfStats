"""
Space tiers and byte ledger of the archive filesystem (one budget, all writers).

One INI key, ``[PIPELINE] archive_space_low_pct`` (P, default 5; must be
above 0), and the measured raw inflow rate set every tier of a filesystem of
size S:

- pressure line = max(P% of S, ``PRESSURE_INFLOW_DAYS`` days of inflow);
  sync_timedb growth freezes below it (``sync_timedb_space_pressure``);
- resume = ``RESUME_FACTOR`` x the pressure line (pressure ends there);
- listend floor = ``LISTEND_FLOOR_FACTOR`` x the pressure line (listend
  stops consuming below it) and listend resume =
  max(``LISTEND_RESUME_FACTOR`` x the pressure line, the floor +
  ``LISTEND_RESUME_INFLOW_DAYS`` days of inflow), room for the backlog that
  arrives at once when it consumes again;
- broker limit = max(``BROKER_LIMIT_FACTOR`` x the pressure line,
  ``BROKER_MIN_INFLOW_DAYS`` days of inflow) (RabbitMQ ``disk_free_limit``);
- hard reserve = ``sync_archive_min_free_bytes``, kept even by seals.

The tiers are then clamped into the order hard reserve + reclaim headroom <
broker < listend floor < listend resume < pressure line < resume, one step
apart (``TIER_STEP_FRACTION`` of S, at least ``TIER_MIN_STEP_BYTES``), so a
small filesystem keeps every tier distinct; resume is capped halfway between
the line and a full filesystem, so it stays reachable. The reclaim headroom
is the largest estimated seal need of any daily tar on disk
(``largest_seal_need``), recorded by sync_timedb with each ledger, so a full
broker still leaves room for that seal.

Inflow is the bytes of closed raw that reached the archive per day: each
census raw walk (``_count_raw_stats_files_on_disk``, the discover ``fd``
stat stream) records the bytes of closed raw last written within the past
``INFLOW_SAMPLE_WINDOW_S`` in ``.sync_timedb_space_budget.json`` in
``archive_dir`` (one sample per ``INFLOW_SAMPLE_STEP_S``, samples younger
than ``INFLOW_WINDOW_S`` kept), and the rate is their mean. listend runs in
another process and reads the same sidecar. Until a sample exists the tiers
use P% alone.

The ledger is the bytes by category on the archive filesystem: the daily
archive files (one ``scandir`` of ``daily_archive_dir``), the quarantine
tree, the raw age buckets of the last census raw walk, each host's live
``current`` segment, syslog, the migration backup and the broker's data
(``BROKER_DATA_DIR``, a read-only mount: the management API reports queued
message bytes, not the larger log files that hold them). Bytes on another
filesystem count as 0 and a source that cannot be read prints ``unknown``.
``shared`` is the category sum minus the filesystem's used bytes (reflink
extents counted by both an open tar and its raw); ``unexplained`` is the used
bytes beyond the category sum, a lower bound because sharing offsets it.

Restored tars hold unshared bytes, unlike reflink open tars. A restore
writes an intent marker under ``.sync_timedb_restored_tars/`` before it
starts (``tag_restored_tar(intent=True)``) and records the tar's inode once
the tar is in place; ``backfill_restored_tags`` tags existing tars whose
sealed member map lies fully inside them. The ledger reports restored tars
as their own category with the largest one's estimated reseal need
(``restored_reseal_max``), and ``sync_timedb_space_pressure.RESTORED_TAR_CAP``
counts only them plus restores in progress (every restore temp).

Attributes:
  PRESSURE_INFLOW_DAYS: Days of inflow the pressure line covers at least.
  RESUME_FACTOR: Pressure ends at this multiple of the pressure line.
  LISTEND_FLOOR_FACTOR: listend pauses below this multiple of the line.
  LISTEND_RESUME_FACTOR: listend resumes at this multiple of the line.
  LISTEND_RESUME_INFLOW_DAYS: The listend resume level is at least this many
    days of inflow above its floor.
  BROKER_LIMIT_FACTOR: RabbitMQ disk limit as a multiple of the line.
  BROKER_MIN_INFLOW_DAYS: The broker limit is at least this many days of
    inflow.
  SEAL_BROKER_GROWTH_DAYS: Days of inflow the broker may buffer while one
    seal runs (seal admission counts them as used).
  DAY_CLOSE_STALL_EXTRA_SLOTS: Most day_close places opened for stalled days.
  SEAL_SLOTS_PRESSURE_MAX: Most seal slots space pressure opens.
  TIER_STEP_FRACTION: Minimum gap between two tiers, as a fraction of the
    filesystem size.
  TIER_MIN_STEP_BYTES: Minimum gap between two tiers in bytes.
  DAY_S: Seconds per day.
  BUDGET_SIDECAR: Basename of the budget sidecar in ``archive_dir``.
  BUDGET_VERSION: Version of the budget sidecar payload.
  INFLOW_WINDOW_S: Age of the oldest inflow sample kept.
  INFLOW_SAMPLE_WINDOW_S: A sample counts closed raw written this recently.
  INFLOW_SAMPLE_STEP_S: At most one kept sample per this many seconds.
  BUDGET_REREAD_S: Readers re-read the sidecar at most this often.
  LEDGER_INTERVAL_S: The ledger token is computed at most this often.
  BROKER_DATA_DIR: Where the pipeline container mounts the broker's data.
  RAW_AGE_BUCKETS: Raw age buckets ``(name, max age seconds)``.
  NEVER_REMOVED: Ledger categories nothing deletes; removing any of them is
    the operator's decision.
  RESTORE_TMP_SUFFIXES: Name suffixes (after ``<day>.tar``) of restore
    temps: a restore partial, a corrupt-tar rebuild and its partial.
  RESTORED_MARKER_DIRNAME: Directory (beside the daily tars) of the
    restored-tar markers, one ``<day>.json`` per tagged tar.
  RESTORED_MARKER_VERSION: Version of a restored-tar marker.
  INTENT_GRACE_S: An intent marker with no tar and no restore temp is kept
    this long (its restore may not have created a temp yet).
  BACKFILL_PER_PASS: Most untagged tars one backfill call lists.
  _DAILY_NAME_RE: Daily archive file names (day, suffix).
  _BUDGET_CACHE: Per-sidecar cached ``(read_at, rate, reclaim_headroom)``.
  _BACKFILL_CHECKED: Tar identities the backfill already judged.
  _LEDGER_STATE: Last ledger token computation time.
  _RAW_SUMMARY: Raw bucket bytes of the last census raw walk.
  _LOCK: Guards the module caches.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import statistics
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from hpcperfstats.dbload.lib import conf_parser as cfg

PRESSURE_INFLOW_DAYS = 2.0
RESUME_FACTOR = 2.0
LISTEND_FLOOR_FACTOR = 0.6
LISTEND_RESUME_FACTOR = 0.7
LISTEND_RESUME_INFLOW_DAYS = 0.5
BROKER_LIMIT_FACTOR = 0.2
BROKER_MIN_INFLOW_DAYS = 0.25
SEAL_BROKER_GROWTH_DAYS = 0.25
SEAL_SLOTS_PRESSURE_MAX = 6
DAY_CLOSE_STALL_EXTRA_SLOTS = 2
TIER_STEP_FRACTION = 0.002
TIER_MIN_STEP_BYTES = 1 << 30
DAY_S = 86400.0
BUDGET_SIDECAR = ".sync_timedb_space_budget.json"
BUDGET_VERSION = 1
INFLOW_WINDOW_S = 7 * DAY_S
INFLOW_SAMPLE_WINDOW_S = DAY_S
INFLOW_SAMPLE_STEP_S = 3600.0
BUDGET_REREAD_S = 60.0
LEDGER_INTERVAL_S = 600.0
BROKER_DATA_DIR = "/mnt/rabbitmq-data"
RAW_AGE_BUCKETS: tuple[tuple[str, float], ...] = (
  ("raw_lt1d", DAY_S),
  ("raw_1_2d", 2 * DAY_S),
  ("raw_2_7d", 7 * DAY_S),
  ("raw_7_30d", 30 * DAY_S),
  ("raw_gt30d", float("inf")),
)
NEVER_REMOVED = (
  "corrupt",
  "quarantine",
  "migration_backup",
  "syslog_archive",
)
RESTORE_TMP_SUFFIXES = (
  ".decomp.tmp",
  ".rebuild.tmp",
  ".rebuild.tmp.decomp.tmp",
)
RESTORED_MARKER_DIRNAME = ".sync_timedb_restored_tars"
RESTORED_MARKER_VERSION = 1
INTENT_GRACE_S = 3600.0
BACKFILL_PER_PASS = 4
_DAILY_NAME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\.tar(.*)")
_LOCK = threading.Lock()
_BUDGET_CACHE: dict[str, tuple[float, float | None, int]] = {}
_BACKFILL_CHECKED: set[tuple[str, int, int, int]] = set()
_LEDGER_STATE: dict[str, float | None] = {"at": None}
_RAW_SUMMARY: dict[str, int] = {}


@dataclass(frozen=True)
class Tiers:
  """
  Free-space tiers of one archive filesystem, in bytes.

  Attributes:
    size: Filesystem size.
    pressure_line: sync_timedb growth freezes below this much free.
    resume: Pressure ends at this much free.
    listend_floor: listend stops consuming below this much free.
    listend_resume: listend consumes again at this much free.
    broker_limit: RabbitMQ ``disk_free_limit``.
    hard_reserve: ``sync_archive_min_free_bytes``.
    inflow_per_day: Measured raw inflow per day, or None until measured.
  """

  size: int
  pressure_line: int
  resume: int
  listend_floor: int
  listend_resume: int
  broker_limit: int
  hard_reserve: int
  inflow_per_day: int | None


def compute_tiers(
  size: int,
  pct: float,
  inflow_per_day: float | None,
  hard_reserve: int,
  *,
  reclaim_headroom: int = 0,
) -> Tiers:
  """
  Derive every tier from the filesystem size, P and the inflow rate.

  The raw tiers are clamped into hard reserve + reclaim headroom < broker <
  listend floor < listend resume < line < resume, one step apart; resume is
  capped halfway between the line and the filesystem size. A P of 0 (test
  fixtures only: the INI getter rejects it) gives every tier but the hard
  reserve as 0.

  Args:
    size (int): Filesystem size in bytes.
    pct (float): ``archive_space_low_pct``.
    inflow_per_day (float | None): Measured raw bytes per day, or None.
    hard_reserve (int): ``sync_archive_min_free_bytes``.
    reclaim_headroom (int): Bytes the largest seal needs.

  Returns:
    Tiers: The tiers.

  Examples:
    >>> t = compute_tiers(110 * 10**12, 5, 2 * 10**12, 10)
    >>> (t.pressure_line, t.listend_floor, t.broker_limit)
    (5500000000000, 3300000000000, 1100000000000)
    >>> compute_tiers(100, 0, 50, 10).pressure_line
    0
  """
  inflow = max(0.0, float(inflow_per_day or 0.0))
  reserve = max(0, int(hard_reserve))
  measured = None if inflow_per_day is None else round(inflow)
  base = size * float(pct) / 100.0
  if base <= 0:
    return Tiers(int(size), 0, 0, 0, 0, 0, reserve, measured)
  line = max(base, PRESSURE_INFLOW_DAYS * inflow)
  step = max(TIER_MIN_STEP_BYTES, TIER_STEP_FRACTION * size)
  broker = max(
    BROKER_LIMIT_FACTOR * line,
    BROKER_MIN_INFLOW_DAYS * inflow,
    reserve + max(0, int(reclaim_headroom)) + step,
  )
  floor = max(LISTEND_FLOOR_FACTOR * line, broker + step)
  floor_resume = max(
    LISTEND_RESUME_FACTOR * line,
    floor + max(step, LISTEND_RESUME_INFLOW_DAYS * inflow),
  )
  line = max(line, floor_resume + step)
  resume = min(RESUME_FACTOR * line, line + max(step, (size - line) / 2))
  return Tiers(
    size=int(size),
    pressure_line=round(line),
    resume=round(resume),
    listend_floor=round(floor),
    listend_resume=round(floor_resume),
    broker_limit=round(broker),
    hard_reserve=reserve,
    inflow_per_day=measured,
  )


def _measured_target(path: str) -> str | None:
  """
  Return ``path`` or its directory, whichever exists, for a statfs.

  Walking further up would measure the filesystem under a missing archive
  mount.

  Args:
    path (str): File or directory on the archive filesystem.

  Returns:
    str | None: The path to measure, or None when neither exists.

  Examples:
    >>> _measured_target("/")
    '/'
    >>> _measured_target("/nonexistent-dir/2026-09-07.tar") is None
    True
  """
  target = os.path.abspath(str(path or "/"))
  if not os.path.exists(target):
    target = os.path.dirname(target)
  return target if os.path.exists(target) else None


def _disk_usage(path: str) -> Any | None:
  """
  Return ``shutil.disk_usage`` of ``path``'s filesystem, or None.

  Args:
    path (str): File or directory on the archive filesystem.

  Returns:
    Any | None: Usage tuple (``total``, ``used``, ``free``), or None when
    neither the path nor its directory exists or statfs fails.

  Examples:
    >>> _disk_usage("/").total > 0
    True
  """
  target = _measured_target(path)
  if target is None:
    return None
  try:
    return shutil.disk_usage(target)
  except OSError:
    return None


def free_bytes(path: str) -> int | None:
  """
  Return the bytes free to unprivileged writers on ``path``'s filesystem.

  Args:
    path (str): File or directory on the archive filesystem; a missing
      file is measured on its directory.

  Returns:
    int | None: Free bytes, or None when neither exists or statfs fails
    (unknown, not full).

  Examples:
    >>> free_bytes("/") >= 0
    True
    >>> free_bytes("/nonexistent-dir/2026-09-07.tar") is None
    True
  """
  usage = _disk_usage(path)
  return None if usage is None else int(usage.free)


def budget_sidecar_path(archive_dir: str) -> str:
  """
  Return the budget sidecar path in ``archive_dir``.

  Args:
    archive_dir (str): Raw archive directory.

  Returns:
    str: ``<archive_dir>/.sync_timedb_space_budget.json``.

  Examples:
    >>> budget_sidecar_path("/a")
    '/a/.sync_timedb_space_budget.json'
  """
  return os.path.join(str(archive_dir), BUDGET_SIDECAR)


def _load_budget(path: str) -> dict[str, Any]:
  """
  Read the budget sidecar; a missing, broken or other-version file is empty.

  Args:
    path (str): Sidecar path.

  Returns:
    dict[str, Any]: ``samples`` (``[unix_time, bytes]`` rows) and
    ``reclaim_headroom`` (bytes).

  Examples:
    >>> _load_budget("/nonexistent/x.json")
    {'samples': [], 'reclaim_headroom': 0}
  """
  out: dict[str, Any] = {"samples": [], "reclaim_headroom": 0}
  try:
    with open(path, encoding="utf-8") as fh:
      doc = json.load(fh)
  except OSError, ValueError:
    return out
  if not isinstance(doc, dict) or doc.get("version") != BUDGET_VERSION:
    return out
  for row in doc.get("samples") or []:
    with contextlib.suppress(TypeError, ValueError, IndexError):
      out["samples"].append([float(row[0]), float(row[1])])
  with contextlib.suppress(TypeError, ValueError):
    out["reclaim_headroom"] = max(0, int(doc.get("reclaim_headroom") or 0))
  return out


def _update_budget(
  archive_dir: str, change: Callable[[dict[str, Any]], None]
) -> None:
  """
  Apply ``change`` to the budget sidecar and write it back (temp + rename).

  A failed write is ignored: the next census writes again.

  Args:
    archive_dir (str): Raw archive directory.
    change (Callable[[dict[str, Any]], None]): Mutates the loaded payload.

  Returns:
    None

  Examples:
    >>> _update_budget("/nonexistent", lambda doc: None)
  """
  path = budget_sidecar_path(archive_dir)
  doc = _load_budget(path)
  change(doc)
  tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.json.tmp"
  try:
    with open(tmp, "w", encoding="utf-8") as fh:
      json.dump({"version": BUDGET_VERSION, **doc}, fh)
    os.replace(tmp, path)
  except OSError:
    with contextlib.suppress(OSError):
      os.remove(tmp)
    return
  with _LOCK:
    _BUDGET_CACHE.pop(path, None)


def record_inflow_sample(
  archive_dir: str,
  recent_bytes: int,
  *,
  now: float | None = None,
) -> None:
  """
  Record the bytes of closed raw written in the last day as one sample.

  Keeps at most one sample per ``INFLOW_SAMPLE_STEP_S`` (a newer one
  replaces the last) and drops samples older than ``INFLOW_WINDOW_S``.

  Args:
    archive_dir (str): Raw archive directory.
    recent_bytes (int): Bytes of closed raw last written within
      ``INFLOW_SAMPLE_WINDOW_S``.
    now (float | None): Unix time (injectable for tests).

  Returns:
    None

  Examples:
    >>> import tempfile
    >>> d = tempfile.mkdtemp()
    >>> record_inflow_sample(d, 100, now=1000.0)
    >>> inflow_per_day(d, now=1000.0)
    100.0
  """
  now_s = time.time() if now is None else float(now)

  def _add(doc: dict[str, Any]) -> None:
    """
    Append the sample, replacing one taken within the same step.

    Args:
      doc (dict[str, Any]): Loaded sidecar payload (mutated).

    Returns:
      None

    Examples:
      >>> _add({"samples": []})  # doctest: +SKIP
    """
    samples = [s for s in doc["samples"] if now_s - s[0] < INFLOW_WINDOW_S]
    if samples and now_s - samples[-1][0] < INFLOW_SAMPLE_STEP_S:
      samples.pop()
    samples.append([now_s, float(max(0, int(recent_bytes)))])
    doc["samples"] = samples

  _update_budget(archive_dir, _add)


def record_reclaim_headroom(archive_dir: str, nbytes: int) -> None:
  """
  Record the reclaim headroom the tier clamp keeps below the broker limit.

  Args:
    archive_dir (str): Raw archive directory.
    nbytes (int): The largest estimated seal need of any daily tar.

  Returns:
    None

  Examples:
    >>> record_reclaim_headroom("/nonexistent", 1)
  """
  _update_budget(
    archive_dir,
    lambda doc: doc.__setitem__("reclaim_headroom", max(0, int(nbytes))),
  )


def _budget_values(
  archive_dir: str, *, now: float | None = None
) -> tuple[float | None, int]:
  """
  Return the inflow rate and reclaim headroom from the sidecar (cached).

  Args:
    archive_dir (str): Raw archive directory.
    now (float | None): Unix time (injectable for tests).

  Returns:
    tuple[float | None, int]: Mean bytes per day of the samples younger
    than ``INFLOW_WINDOW_S`` (None with none), and the reclaim headroom.

  Examples:
    >>> _budget_values("/nonexistent")
    (None, 0)
  """
  now_s = time.time() if now is None else float(now)
  path = budget_sidecar_path(archive_dir)
  with _LOCK:
    cached = _BUDGET_CACHE.get(path)
  if cached is not None and 0 <= now_s - cached[0] < BUDGET_REREAD_S:
    return cached[1], cached[2]
  doc = _load_budget(path)
  values = [b for t, b in doc["samples"] if now_s - t < INFLOW_WINDOW_S]
  rate = statistics.fmean(values) if values else None
  with _LOCK:
    _BUDGET_CACHE[path] = (now_s, rate, doc["reclaim_headroom"])
  return rate, doc["reclaim_headroom"]


def inflow_per_day(
  archive_dir: str, *, now: float | None = None
) -> float | None:
  """
  Return the measured raw inflow in bytes per day, or None until measured.

  Args:
    archive_dir (str): Raw archive directory.
    now (float | None): Unix time (injectable for tests).

  Returns:
    float | None: Bytes per day.

  Examples:
    >>> inflow_per_day("/nonexistent") is None
    True
  """
  return _budget_values(archive_dir, now=now)[0]


def _archive_dir() -> str:
  """
  Return the configured raw archive directory, or ``""`` when unset.

  Returns:
    str: ``archive_dir``.

  Examples:
    >>> isinstance(_archive_dir(), str)
    True
  """
  try:
    return str(cfg.get_archive_dir_path() or "")
  except Exception:
    return ""


def tiers(path: str) -> Tiers | None:
  """
  Return the tiers of the filesystem holding ``path`` (the listend API).

  Args:
    path (str): File or directory on the archive filesystem.

  Returns:
    Tiers | None: Tiers, or None when the filesystem cannot be measured.

  Examples:
    >>> tiers("/nonexistent-dir/x") is None
    True
  """
  usage = _disk_usage(path)
  if usage is None:
    return None
  archive_dir = _archive_dir()
  rate, headroom = _budget_values(archive_dir) if archive_dir else (None, 0)
  return compute_tiers(
    int(usage.total),
    float(cfg.get_archive_space_low_pct()),
    rate,
    int(cfg.get_sync_archive_min_free_bytes()),
    reclaim_headroom=headroom,
  )


def day_close_thread_max(day_close: int, seal: int) -> int:
  """
  Return the most day_close jobs that can run at once.

  Space pressure raises the day_close cap to the seal slots it opens, and
  stalled days open ``DAY_CLOSE_STALL_EXTRA_SLOTS`` more places.

  Args:
    day_close (int): ``sync_day_close_max_inflight``.
    seal (int): ``archive_seal_parallel_workers``.

  Returns:
    int: Thread pool size, and the day_close share of the PostgreSQL budget.

  Examples:
    >>> day_close_thread_max(8, 2)
    10
  """
  most = max(int(day_close), int(seal), SEAL_SLOTS_PRESSURE_MAX)
  return most + DAY_CLOSE_STALL_EXTRA_SLOTS


def broker_growth_bytes(path: str, free: int) -> int:
  """
  Return the bytes the broker may still write while a seal runs.

  A broker on the archive filesystem buffers what listend does not consume
  and stops only at its disk limit, so a seal admitted on today's free bytes
  can run out. The growth is ``SEAL_BROKER_GROWTH_DAYS`` of inflow, never
  past the broker limit: the largest seal always fits below that limit
  (reclaim headroom), so this never refuses the only running seal.

  Args:
    path (str): File on the archive filesystem.
    free (int): Its free bytes now, net of reservations: a hung seal that
      still holds one must not refuse every other seal.

  Returns:
    int: Bytes; 0 when the broker is on another filesystem, its data cannot
    be seen or inflow is not measured.

  Examples:
    >>> broker_growth_bytes("/nonexistent-dir/x", 10)
    0
  """
  t = tiers(path)
  if t is None or not t.inflow_per_day or t.broker_limit <= 0:
    return 0
  try:
    device = os.stat(_measured_target(path) or path).st_dev
    if _device(BROKER_DATA_DIR) != device:
      return 0
  except OSError:
    return 0
  growth = round(SEAL_BROKER_GROWTH_DAYS * t.inflow_per_day)
  return min(growth, max(0, int(free) - t.broker_limit))


def listend_should_pause(path: str, paused: bool) -> bool:
  """
  Return whether listend should stop consuming, with hysteresis.

  Pauses below the listend floor and resumes at the listend resume level.
  An unmeasurable filesystem (unknown is not full) never pauses.

  Args:
    path (str): Path on the archive filesystem (listend ``archive_dir``).
    paused (bool): Whether listend is paused now.

  Returns:
    bool: True while listend should stay or become paused.

  Examples:
    >>> listend_should_pause("/nonexistent-dir/x", True)
    False
  """
  t = tiers(path)
  free = free_bytes(path)
  if t is None or free is None or t.listend_floor <= 0:
    return False
  return free < (t.listend_resume if paused else t.listend_floor)


def pressure_paths(path: str = "") -> list[str]:
  """
  Return one path per filesystem the pressure state measures.

  The filesystem of ``path`` (default ``daily_archive_dir``) and of
  ``archive_dir``; two paths on one filesystem count once.

  Args:
    path (str): Path on the daily archive filesystem, or ``""``.

  Returns:
    list[str]: Paths, one per distinct filesystem (by ``st_dev`` when it
    can be read, else by path).

  Examples:
    >>> pressure_paths("/")[0]
    '/'
  """
  first = str(path or "")
  if not first:
    try:
      first = str(cfg.get_daily_archive_dir_path() or "/")
    except Exception:
      first = "/"
  out: list[str] = []
  seen: set[Any] = set()
  for p in (first, _archive_dir()):
    if not p:
      continue
    target = _measured_target(p)
    try:
      key: Any = os.stat(target).st_dev if target else p
    except OSError:
      key = p
    if key not in seen:
      seen.add(key)
      out.append(p)
  return out


def summarize_raw_records(
  records: Iterable[Any],
  *,
  now: float | None = None,
) -> tuple[int, dict[str, int], int]:
  """
  Count closed raw files and their bytes by age, from the discover stream.

  Age is from the file's mtime (its last write: close time for a closed
  segment).

  Args:
    records (Iterable[Any]): ``FindStatsRecord``-like rows (``size``,
      ``mtime``).
    now (float | None): Unix time (injectable for tests).

  Returns:
    tuple[int, dict[str, int], int]: File count, bytes per
    ``RAW_AGE_BUCKETS`` name, and bytes written within
    ``INFLOW_SAMPLE_WINDOW_S``.

  Examples:
    >>> from types import SimpleNamespace as R
    >>> n, b, recent = summarize_raw_records(
    ...   [R(size=5, mtime=99.0), R(size=7, mtime=0.0)], now=100.0
    ... )
    >>> (n, b["raw_lt1d"], recent)
    (2, 12, 12)
  """
  now_s = time.time() if now is None else float(now)
  buckets = dict.fromkeys((name for name, _a in RAW_AGE_BUCKETS), 0)
  n = 0
  recent = 0
  for rec in records:
    n += 1
    size = max(0, int(rec.size))
    age = now_s - float(rec.mtime)
    if age < INFLOW_SAMPLE_WINDOW_S:
      recent += size
    name = next(name for name, max_age in RAW_AGE_BUCKETS if age < max_age)
    buckets[name] += size
  return n, buckets, recent


def note_raw_walk(
  archive_dir: str, buckets: dict[str, int], recent: int
) -> None:
  """
  Keep the raw buckets for the ledger and record one inflow sample.

  Args:
    archive_dir (str): Raw archive directory.
    buckets (dict[str, int]): Bytes per raw age bucket.
    recent (int): Bytes written within ``INFLOW_SAMPLE_WINDOW_S``.

  Returns:
    None

  Examples:
    >>> note_raw_walk("/nonexistent", {"raw_lt1d": 1}, 1)
  """
  with _LOCK:
    _RAW_SUMMARY.clear()
    _RAW_SUMMARY.update(buckets)
  record_inflow_sample(archive_dir, recent)


def _restored_marker_path(tar_path: str) -> str:
  """
  Return the restored-tar marker path of the day ``tar_path`` names.

  Args:
    tar_path (str): ``<day>.tar`` or a restore destination named for the
      day (``<day>.tar.rebuild.tmp``).

  Returns:
    str: ``{daily_dir}/.sync_timedb_restored_tars/<day>.json``.

  Examples:
    >>> _restored_marker_path("/d/2026-09-07.tar.rebuild.tmp")
    '/d/.sync_timedb_restored_tars/2026-09-07.json'
  """
  day = os.path.basename(str(tar_path))[:10]
  return os.path.join(
    os.path.dirname(os.path.abspath(tar_path)),
    RESTORED_MARKER_DIRNAME,
    f"{day}.json",
  )


def tag_restored_tar(
  tar_path: str, source_path: str, *, intent: bool = False
) -> bool:
  """
  Write the restored-tar marker of ``tar_path``'s day.

  The restore owner writes an intent marker (``intent=True``, no inode)
  before it starts, so a restore whose final write fails at low disk still
  leaves its tar tagged: a tar written after an intent marker counts as
  restored. Once the tar is in place the owner records its inode, which
  stays valid through in-place appends and a rename onto ``<day>.tar`` (the
  corrupt-tar rebuild) and goes stale once the tar is dropped or replaced.

  Args:
    tar_path (str): Restored tar (or its rebuild temp, same inode).
    source_path (str): Sealed ``.tar.zst`` / ``.tar.gz`` it comes from.
    intent (bool): Write the pre-restore intent marker (no inode).

  Returns:
    bool: True when the marker was written.

  Examples:
    >>> tag_restored_tar("/nonexistent/2026-09-07.tar", "/x.tar.zst")
    False
  """
  try:
    ino = None if intent else int(os.stat(tar_path).st_ino)
    marker = _restored_marker_path(tar_path)
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    tmp = f"{marker}.{os.getpid()}.{threading.get_ident()}.json.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
      json.dump(
        {
          "version": RESTORED_MARKER_VERSION,
          "tar_ino": ino,
          "source": str(source_path),
        },
        fh,
      )
    os.replace(tmp, marker)
  except OSError:
    return False
  return True


def _marker_state(tar_path: str) -> str:
  """
  Classify the day's marker against ``tar_path`` (T0: one read, two stat).

  Args:
    tar_path (str): Daily ``YYYY-MM-DD.tar`` path.

  Returns:
    str: ``restored`` (inode match, or an intent marker no newer than the
    tar's last write), ``intent`` (an intent marker and no tar yet),
    ``stale`` (a marker that no longer describes the tar) or ``none``.

  Examples:
    >>> _marker_state("/nonexistent/2026-09-07.tar")
    'none'
  """
  marker = _restored_marker_path(tar_path)
  try:
    with open(marker, encoding="utf-8") as fh:
      doc = json.load(fh)
    marker_mtime = os.stat(marker).st_mtime_ns
  except OSError:
    return "none"
  except ValueError:
    return "stale"
  if not isinstance(doc, dict) or doc.get("version") != RESTORED_MARKER_VERSION:
    return "stale"
  ino = doc.get("tar_ino")
  try:
    st = os.stat(tar_path)
  except OSError:
    return "intent" if ino is None else "stale"
  if ino is None:  # same filesystem clock: the tar was written after it
    return "restored" if st.st_mtime_ns >= marker_mtime else "stale"
  return "restored" if ino == st.st_ino else "stale"


def tar_is_restored(tar_path: str) -> bool:
  """
  Return True when ``tar_path`` carries a valid restored-tar marker (T0).

  Args:
    tar_path (str): Daily ``YYYY-MM-DD.tar`` path.

  Returns:
    bool: True for a tagged restored tar.

  Examples:
    >>> tar_is_restored("/nonexistent/2026-09-07.tar")
    False
  """
  return _marker_state(tar_path) == "restored"


def _daily_suffixes(daily_dir: str) -> dict[str, set[str]]:
  """
  Return day -> file suffixes after ``<day>.tar`` in the daily directory.

  Args:
    daily_dir (str): Daily archive directory.

  Returns:
    dict[str, set[str]]: For example ``{"2026-09-07": {"", ".zst"}}``.

  Examples:
    >>> _daily_suffixes("/nonexistent")
    {}
  """
  out: dict[str, set[str]] = {}
  try:
    names = os.listdir(daily_dir)
  except OSError:
    return out
  for name in names:
    match = _DAILY_NAME_RE.fullmatch(name)
    if match:
      out.setdefault(match.group(1), set()).add(match.group(2))
  return out


def restored_tars(
  daily_dir: str, *, present: dict[str, set[str]] | None = None
) -> tuple[list[str], set[str]]:
  """
  Return the tagged restored tars and the days whose restore is underway.

  A stale marker is removed (a sidecar, never data), and so is an intent
  marker with no tar and no restore temp once ``INTENT_GRACE_S`` old.

  Args:
    daily_dir (str): Daily archive directory.
    present (dict[str, set[str]] | None): Day -> file suffixes in the
      directory (from ``scan_daily_dir``); None lists them here.

  Returns:
    tuple[list[str], set[str]]: Restored ``<day>.tar`` paths (oldest day
    first) and the days with a live intent marker.

  Examples:
    >>> restored_tars("/nonexistent")
    ([], set())
  """
  root = os.path.join(str(daily_dir), RESTORED_MARKER_DIRNAME)
  try:
    names = sorted(n for n in os.listdir(root) if n.endswith(".json"))
  except OSError:
    return [], set()
  if present is None:
    present = _daily_suffixes(daily_dir)
  restored: list[str] = []
  restoring: set[str] = set()
  for name in names:
    day = name[:-5]
    tar = os.path.join(str(daily_dir), f"{day}.tar")
    state = _marker_state(tar)
    if state == "restored":
      restored.append(tar)
      continue
    marker = os.path.join(root, name)
    if state == "intent":
      temps = present.get(day, set()) & set(RESTORE_TMP_SUFFIXES)
      try:
        young = time.time() - os.stat(marker).st_mtime < INTENT_GRACE_S
      except OSError:
        continue
      if temps or young:
        restoring.add(day)
        continue
    with contextlib.suppress(OSError):
      os.remove(marker)
  return restored, restoring


def backfill_restored_tags(
  daily_dir: str,
  *,
  limit: int = BACKFILL_PER_PASS,
  member_map: Callable[[str], dict[str, int]] | None = None,
) -> int:
  """
  Tag existing tars that sit beside their ``.tar.zst`` and hold its members.

  A tar with no valid marker whose zst's valid sealed member map (T0) lies
  fully inside the tar's own listing (T1 GNU ``tvf``, same key and at least
  the sealed size) holds the day twice: restored from that zst, or sealed
  and not dropped yet. At most ``limit`` tars are listed per call and each
  tar identity is judged once per process, so the idle reconstruct passes
  after boot work through the existing tars once.

  Args:
    daily_dir (str): Daily archive directory.
    limit (int): Most tars listed in this call.
    member_map (Callable[[str], dict[str, int]] | None): Tar listing
      (default ``get_mutable_tar_authority_member_map``).

  Returns:
    int: Tars tagged in this call.

  Examples:
    >>> backfill_restored_tags("/nonexistent")
    0
  """
  from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
    members_by_key,
    sealed_members_lookup,
  )

  if member_map is None:
    from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
      get_mutable_tar_authority_member_map as member_map,
    )
  tagged = 0
  listed = 0
  for day, suffixes in sorted(_daily_suffixes(daily_dir).items()):
    if listed >= limit:
      break
    if not {"", ".zst"} <= suffixes:
      continue
    tar = os.path.join(str(daily_dir), f"{day}.tar")
    if _marker_state(tar) == "restored":
      continue
    try:
      st = os.stat(tar)
    except OSError:
      continue
    key = (tar, st.st_ino, st.st_size, st.st_mtime_ns)
    with _LOCK:
      if key in _BACKFILL_CHECKED:
        continue
      _BACKFILL_CHECKED.add(key)
    sealed = sealed_members_lookup(f"{tar}.zst", request_rebuild=False)
    if not sealed:
      continue
    listed += 1
    try:
      have = members_by_key(member_map(tar) or {})
    except Exception:
      continue
    if all(have.get(k, -1) >= v for k, v in sealed.items()):
      tagged += int(tag_restored_tar(tar, f"{tar}.zst"))
  return tagged


def largest_seal_need(tar_paths: Iterable[str]) -> int:
  """
  Return the largest estimated seal need among daily tars.

  Uses the seal admission estimate (``_seal_admission_need``: the existing
  zst scaled by the tar's growth, else the site ratio) so a reclaim
  headroom check reserves what the seal will ask for.

  Args:
    tar_paths (Iterable[str]): Daily ``.tar`` paths; a missing one counts 0.

  Returns:
    int: Bytes (0 with no tar).

  Examples:
    >>> largest_seal_need(["/nonexistent/2026-09-07.tar"])
    0
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _seal_admission_need,
  )
  from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
    sealed_members_lookup,
  )

  best = 0
  for tar in tar_paths:
    zst = f"{tar}.zst"
    try:
      members = sealed_members_lookup(zst, request_rebuild=False)
      best = max(best, int(_seal_admission_need(tar, zst, members)))
    except OSError:
      continue
  return best


def scan_daily_dir(daily_dir: str) -> dict[str, int]:
  """
  Return daily archive bytes by category from one ``scandir``.

  Categories: ``restored`` (tagged restored tars: unshared bytes),
  ``open_tar`` (any other tar with no sealed copy), ``dual`` (any other tar
  beside its sealed copy: sealed, not dropped yet), ``zst``, ``gz``,
  ``temps`` (``*.tmp``, ``.atomic.*``, and ``*.pre-restore.*`` tars kept
  until post-seal parity), ``corrupt`` (``*.corrupt.*``);
  ``restored_n`` counts tagged restored tars and ``restoring_n`` the days
  whose restore is underway (any ``RESTORE_TMP_SUFFIXES`` temp, or a live
  intent marker).

  Args:
    daily_dir (str): Daily archive directory.

  Returns:
    dict[str, int]: Bytes per category plus the two counts; empty when the
    directory cannot be listed.

  Examples:
    >>> scan_daily_dir("/nonexistent")
    {}
  """
  files: dict[str, dict[str, os.stat_result]] = {}
  out = dict.fromkeys(
    (
      "open_tar",
      "restored",
      "dual",
      "zst",
      "gz",
      "temps",
      "corrupt",
      "restored_n",
      "restoring_n",
    ),
    0,
  )
  try:
    with os.scandir(daily_dir) as entries:
      for entry in entries:
        if not entry.is_file(follow_symlinks=False):
          continue
        try:
          st = entry.stat(follow_symlinks=False)
        except OSError:
          continue
        name = entry.name
        if ".corrupt." in name:
          out["corrupt"] += st.st_size
          continue
        if (
          name.endswith(".tmp")
          or name.startswith(".atomic.")
          or ".pre-restore." in name
        ):
          out["temps"] += st.st_size
        match = _DAILY_NAME_RE.fullmatch(name)
        if match:
          files.setdefault(match.group(1), {})[match.group(2)] = st
  except OSError:
    return {}
  restored, intents = restored_tars(
    daily_dir, present={d: set(p) for d, p in files.items()}
  )
  restored_days = {os.path.basename(t)[:10] for t in restored}
  for day, present in files.items():
    zst = present.get(".zst")
    tar = present.get("")
    if zst is not None:
      out["zst"] += zst.st_size
    if ".gz" in present:
      out["gz"] += present[".gz"].st_size
    if day in intents or set(present) & set(RESTORE_TMP_SUFFIXES):
      out["restoring_n"] += 1
    if tar is None:
      continue
    if day in restored_days:
      out["restored"] += tar.st_size
      out["restored_n"] += 1
    elif zst is None:
      out["open_tar"] += tar.st_size
    else:
      out["dual"] += tar.st_size
  out["restoring_n"] += len(intents - set(files))
  return out


def _device(path: str) -> int | None:
  """
  Return the ``st_dev`` of ``path``, or None when it is absent.

  Args:
    path (str): File or directory.

  Returns:
    int | None: Device number.

  Raises:
    OSError: When ``path`` exists but cannot be read.

  Examples:
    >>> _device("/nonexistent") is None
    True
  """
  try:
    return int(os.stat(path).st_dev)
  except FileNotFoundError:
    return None


def _tree_bytes(root: str, dev: int | None) -> int | None:
  """
  Return the summed file bytes under ``root`` on the archive filesystem.

  Args:
    root (str): Directory.
    dev (int | None): ``st_dev`` of the archive filesystem, or None when
      unknown (nothing is then excluded).

  Returns:
    int | None: Bytes; 0 when ``root`` is absent or on another filesystem;
    None when part of the tree cannot be read (a file or directory removed
    during the walk is not an error).

  Examples:
    >>> _tree_bytes("/nonexistent", None)
    0
  """
  errors: list[OSError] = []
  total = 0
  try:
    root_dev = _device(root)
    if root_dev is None or (dev is not None and root_dev != dev):
      return 0
    for base, _dirs, names in os.walk(root, onerror=errors.append):
      for name in names:
        with contextlib.suppress(FileNotFoundError):
          total += os.lstat(os.path.join(base, name)).st_size
  except OSError as exc:
    errors.append(exc)
  if any(not isinstance(exc, FileNotFoundError) for exc in errors):
    return None
  return total


def _live_raw_bytes(archive_dir: str, dev: int | None) -> int | None:
  """
  Return the bytes of the hosts' live ``current`` segments.

  An idle ``current`` is closed raw, which the raw age buckets count.

  Args:
    archive_dir (str): Raw archive directory.
    dev (int | None): ``st_dev`` of the archive filesystem, or None.

  Returns:
    int | None: Bytes; 0 on another filesystem; None when the directory or
    a segment cannot be read.

  Examples:
    >>> _live_raw_bytes("/nonexistent", None) is None
    True
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    segment_is_live,
  )

  total = 0
  try:
    if dev is not None and os.stat(archive_dir).st_dev != dev:
      return 0
    with os.scandir(archive_dir) as hosts:
      for host in hosts:
        if host.name.startswith("."):
          continue
        with contextlib.suppress(FileNotFoundError, NotADirectoryError):
          st = os.stat(os.path.join(host.path, "current"))
          if segment_is_live(st.st_ino, st.st_mtime, st.st_ino):
            total += st.st_size
  except OSError:
    return None
  return total


def _other_tree_categories(
  archive_dir: str, dev: int | None
) -> dict[str, int | None]:
  """
  Return the ledger categories outside the daily directory and closed raw.

  Args:
    archive_dir (str): Raw archive directory.
    dev (int | None): ``st_dev`` of the archive filesystem, or None.

  Returns:
    dict[str, int | None]: Bytes per category, None for an unreadable one.
    The broker is None, not 0, when its data is not mounted.

  Examples:
    >>> _other_tree_categories("/nonexistent", None)["quarantine"]
    0
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    SYNC_TIMEDB_UNPARSABLE_RAW_DIRNAME,
  )
  from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
    MIGRATION_BACKUP_DIRNAME,
  )

  def in_archive(name: str) -> int | None:
    """
    Return the bytes of one directory in ``archive_dir``.

    Args:
      name (str): Directory basename.

    Returns:
      int | None: As ``_tree_bytes``.

    Examples:
      >>> in_archive("x")  # doctest: +SKIP
      0
    """
    return _tree_bytes(os.path.join(str(archive_dir), name), dev)

  return {
    "quarantine": in_archive(SYNC_TIMEDB_UNPARSABLE_RAW_DIRNAME),
    "migration_backup": in_archive(MIGRATION_BACKUP_DIRNAME),
    "raw_current": _live_raw_bytes(archive_dir, dev),
    "syslog": _tree_bytes(cfg.get_syslog_logs_current_path(), dev),
    "syslog_archive": _tree_bytes(cfg.get_syslog_logs_archive_path(), dev),
    "broker": _tree_bytes(BROKER_DATA_DIR, dev)
    if os.path.isdir(BROKER_DATA_DIR)
    else None,
  }


def format_bytes(n: int | None) -> str:
  """
  Format bytes as ``T`` (TiB) from 1 TiB up, else ``G`` (GiB), one decimal.

  Args:
    n (int | None): Bytes, or None.

  Returns:
    str: For example ``5.0T``, ``10.0G``; ``unknown`` for None.

  Examples:
    >>> (format_bytes(1 << 40), format_bytes(10 << 30), format_bytes(None))
    ('1.0T', '10.0G', 'unknown')
  """
  if n is None:
    return "unknown"
  if n >= 1 << 40:
    return f"{n / (1 << 40):.1f}T"
  return f"{n / (1 << 30):.1f}G"


def ledger_token(
  daily_dir: str,
  archive_dir: str,
  *,
  now: float | None = None,
  force: bool = False,
) -> str:
  """
  Return the census `` ledger=`` token, at most once per interval.

  Also records the largest seal need of any daily tar as the reclaim
  headroom in the budget sidecar, which the tier clamp reads.

  Args:
    daily_dir (str): Daily archive directory.
    archive_dir (str): Raw archive directory (quarantine tree, sidecar).
    now (float | None): Monotonic time (injectable for tests).
    force (bool): Compute even when the interval has not passed.

  Returns:
    str: `` ledger=open_tar:<B>,restored:<B>,...,shared:<B>,
    unexplained:<B> never_removed=<B> restored_n=<N> restoring_n=<N> restored_reseal_max=<B>`` and the
    forecast tokens (``archive_space_forecast.forecast_token``), or ``""``
    before the interval passed or when the daily directory cannot be
    listed.

  Examples:
    >>> ledger_token("/nonexistent", "/nonexistent", force=True)
    ''
  """
  from hpcperfstats.dbload.lib.archive_space_forecast import forecast_token

  now_s = time.monotonic() if now is None else float(now)
  with _LOCK:
    last = _LEDGER_STATE["at"]
    if not force and last is not None and now_s - last < LEDGER_INTERVAL_S:
      return ""
    _LEDGER_STATE["at"] = now_s
    raw = dict(_RAW_SUMMARY)
  daily = scan_daily_dir(daily_dir)
  if not daily:
    return ""
  counts = {k: daily.pop(k) for k in ("restored_n", "restoring_n")}
  dev = None
  with contextlib.suppress(OSError):
    dev = _device(daily_dir)
  cats: dict[str, int | None] = {
    **daily,
    **_other_tree_categories(archive_dir, dev),
    **raw,
  }
  reseal_max = largest_seal_need(restored_tars(daily_dir)[0])
  if os.path.isdir(str(archive_dir)):
    tars = [
      os.path.join(str(daily_dir), f"{day}.tar")
      for day, suffixes in _daily_suffixes(daily_dir).items()
      if "" in suffixes
    ]
    record_reclaim_headroom(archive_dir, largest_seal_need(tars))
  usage = _disk_usage(daily_dir)
  if usage is not None:
    excess = sum(v or 0 for v in cats.values()) - int(usage.used)
    cats["shared"] = max(0, excess)
    cats["unexplained"] = max(0, -excess)
  never_removed = sum(cats[name] or 0 for name in NEVER_REMOVED)
  body = ",".join(f"{k}:{format_bytes(v)}" for k, v in cats.items())
  return (
    f" ledger={body} never_removed={format_bytes(never_removed)}"
    f" restored_n={counts['restored_n']}"
    f" restoring_n={counts['restoring_n']}"
    f" restored_reseal_max={format_bytes(reseal_max)}"
    f"{forecast_token(daily_dir, archive_dir)}"
  )


def reset_for_tests() -> None:
  """
  Clear the budget, backfill, ledger and raw-walk caches.

  Returns:
    None

  Examples:
    >>> reset_for_tests()
  """
  with _LOCK:
    _BUDGET_CACHE.clear()
    _BACKFILL_CHECKED.clear()
    _RAW_SUMMARY.clear()
    _LEDGER_STATE["at"] = None

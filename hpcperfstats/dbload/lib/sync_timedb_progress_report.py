"""
In-process day + window ledgers for sync_timedb 10-minute progress reports.

``reconstruct-coordinator`` emits omit-zeros ``progress day=`` lines and a
``status`` footer every :data:`PROGRESS_REPORT_INTERVAL_S` seconds. Subsystems
increment counters via :func:`record` / :func:`record_day` (prefer calendar day
when known).

Attributes:
  PROGRESS_REPORT_INTERVAL_S: Emit interval in seconds (600).
  ARCHIVE_BACKLOG_KEYS: Daily archive backlog tokens on the ``status`` line.
  _DAILY_ARCHIVE_NAME_RE: ``YYYY-MM-DD.tar[.zst|.gz]`` basename matcher.
  DayActivityLedger: Per-day counters for one reporting window.
  ProgressReportState: Thread-safe day + window ledgers with emit helpers.
  WindowHealthCounters: Cross-cut / undated counters for one window.
  _BUSY_KIND_ORDER: Stable kind order for ``busy=`` tokens.
  _DAY_COUNTER_KEYS: Ordered day-line counter token names.
  TOTAL_KEYS: Counter key -> census token of its process-lifetime total,
    in census order.
  day_token_from_day_close_identity: Calendar day from tar path or YYYY-MM-DD.
  _STATE: Process-wide :class:`ProgressReportState` singleton.
  _STATE_LOCK: Guards lazy creation of ``_STATE``.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, date, datetime
from typing import (
  Any,
)

PROGRESS_REPORT_INTERVAL_S = 600.0

# Status-line daily archive backlog tokens, in print order.
ARCHIVE_BACKLOG_KEYS = (
  "days_open",
  "days_seal_quiet",
  "open_tar",
  "dual_tar_zst",
  "tar_gz",
)
_DAILY_ARCHIVE_NAME_RE = re.compile(
  r"(\d{4}-\d{2}-\d{2})\.tar(\.zst|\.gz)?",
)

# Day-line tokens (prefer day). Values are counter attribute names.
_DAY_COUNTER_KEYS = (
  "discover",
  "unresolved_day",
  "skip_complete",
  "ingest",
  "ingested",
  "db_skip",
  "timeout",
  "fail",
  "archive",
  "gate_skip",
  "ingest_handoff",
  "soft_requeue",
  "append_drop",
  "gz_migrated",
  "gz_merged",
  "reconcile",
  "sealed",
  "dedupe",
  "raw_delete",
  "tar_delete",
  "dc_run",
  "complete",
  "incomplete_raw",
  "verify_failed",
  "deferred_quiet",
  "yielded",
  "dead_letter",
  "attempt_bump",
  "requeue_noprogress",
  "reconstruct_enq",
  "incomplete_seen",
  "populate_wait",
  "populate_degraded",
)

TOTAL_KEYS = {
  "complete": "total_day_complete",
  "tar_delete": "total_tar_delete",
  "dead_letter": "total_dead_letter",
  "gate_skip": "total_gate_skip",
  "ingest_handoff": "total_ingest_handoff",
}

_BUSY_KIND_ORDER = ("ingest", "append", "discover", "day_close")


class DayActivityLedger:
  """
  Mutable per-day activity counters for one progress window.

  Attributes:
    counters: Mapping of token name to non-negative int.
  """

  __slots__ = ("counters",)

  def __init__(self) -> None:
    """
    Initialize zeroed day counters.

    Returns:
      None

    Examples:
      >>> DayActivityLedger().counters["ingest"]
      0
    """
    self.counters: dict[str, int] = dict.fromkeys(_DAY_COUNTER_KEYS, 0)

  def add(self, key: str, n: int = 1) -> None:
    """
    Increment a day counter when ``key`` is known.

    Args:
      key (str): Token name from :data:`_DAY_COUNTER_KEYS`.
      n (int): Delta (ignored when non-positive).

    Returns:
      None

    Examples:
      >>> d = DayActivityLedger()
      >>> d.add("gate_skip", 2)
      >>> d.add("not_a_token", 5)
      >>> d.counters["gate_skip"], "not_a_token" in d.counters
      (2, False)
    """
    if n <= 0 or key not in self.counters:
      return
    self.counters[key] += int(n)

  def has_activity(self) -> bool:
    """
    Return True when any counter is non-zero.

    Returns:
      bool: Whether this day should emit a progress line.

    Examples:
      >>> DayActivityLedger().has_activity()
      False
    """
    return any(v for v in self.counters.values())


class WindowHealthCounters:
  """
  Cross-cut and undated counters for one progress window.

  Attributes:
    undated: Counters for events without a resolvable calendar day.
    dead_letter_by_kind: Undated dead-letter counts keyed by job kind.
    queue_depth_start: Queued depths snapped at window open (kind -> depth).
  """

  __slots__ = ("dead_letter_by_kind", "queue_depth_start", "undated")

  def __init__(self) -> None:
    """
    Initialize empty window health counters.

    Returns:
      None

    Examples:
      >>> WindowHealthCounters().undated["skip_complete"]
      0
    """
    self.undated: dict[str, int] = defaultdict(int)
    self.dead_letter_by_kind: dict[str, int] = defaultdict(int)
    self.queue_depth_start: dict[str, int] = {}

  def add_undated(self, key: str, n: int = 1) -> None:
    """
    Increment an undated fallback counter.

    Args:
      key (str): Token name.
      n (int): Delta.

    Returns:
      None

    Examples:
      >>> w = WindowHealthCounters()
      >>> w.add_undated("attempt_bump")
      >>> w.add_undated("attempt_bump", 0)
      >>> w.undated["attempt_bump"]
      1
    """
    if n <= 0:
      return
    self.undated[str(key)] += int(n)


def format_busy_token(busy_kinds: Iterable[str]) -> str:
  """
  Render ``busy=`` listing local in-flight kinds (includes discover).

  Args:
    busy_kinds (Iterable[str]): Kind names that are locally busy.

  Returns:
    str: ``busy=a,b`` or empty string when none.

  Examples:
    >>> format_busy_token(["append", "ingest", "discover"])
    'busy=ingest,append,discover'
    >>> format_busy_token([])
    ''
  """
  present: set[str] = {str(k).strip() for k in busy_kinds if str(k).strip()}
  ordered = [k for k in _BUSY_KIND_ORDER if k in present]
  for k in sorted(present):
    if k not in ordered:
      ordered.append(k)
  if not ordered:
    return ""
  return f"busy={','.join(ordered)}"


def day_token_from_day_close_identity(identity: str) -> str | None:
  """
  Parse a calendar day from a day_close LIST identity.

  Identities are a bare ``YYYY-MM-DD`` token or a daily tar path whose
  basename is ``YYYY-MM-DD.tar``. A prefix slice of a full path (for
  example ``/hpcperfst``) is not an ISO day.

  Args:
    identity (str): job-store day_close LIST member.

  Returns:
    str | None: ``YYYY-MM-DD`` when parseable, otherwise None.

  Examples:
    >>> day_token_from_day_close_identity(
    ...   "/hpcperfstats/daily_archive/2026-06-07.tar",
    ... )
    '2026-06-07'
    >>> day_token_from_day_close_identity("2026-06-07")
    '2026-06-07'
    >>> day_token_from_day_close_identity("/hpcperfst") is None
    True
  """
  text = str(identity or "").strip()
  if not text:
    return None
  base = os.path.basename(text)
  if base.endswith(".tar"):
    base = base[:-4]
  if len(base) < 10:
    return None
  try:
    return date.fromisoformat(base[:10]).isoformat()
  except ValueError:
    return None


def resolve_oldest_queued_day(
  client: Any,
  *,
  now: datetime | None = None,
) -> tuple[str | None, int | None]:
  """
  Resolve the oldest queued catchup ingest or day_close day and its age.

  Prefers the catchup ZSET head (oldest calendar day first). Falls back to the
  day_close LIST head when it is a ``YYYY-MM-DD`` token or a daily tar path
  whose basename is ``YYYY-MM-DD.tar``.

  Args:
    client (Any): job store.
    now (Optional[datetime]): Clock for age; defaults to UTC now.

  Returns:
    Tuple[Optional[str], Optional[int]]: ``(oldest_day, oldest_age_s)``.

  Examples:
    >>> resolve_oldest_queued_day(None)
    (None, None)
  """
  if client is None:
    return None, None
  from hpcperfstats.dbload.lib import sync_timedb_job_store as jq

  candidates: list[date] = []
  try:
    lo, hi = jq.ingest_score_range("catchup")
    for ident in client.ingest_identities():
      score = client.ingest_score(ident)
      if score is None or score < lo or score > hi:
        continue
      cal = jq.decode_catchup_calendar_day(score)
      if cal is not None:
        candidates.append(cal)
      break
  except Exception:
    pass
  try:
    head_items = client.list_slice(jq.JOB_KIND_DAY_CLOSE, 0, 0)
    head = head_items[0] if head_items else ""
    tok = day_token_from_day_close_identity(str(head or ""))
    if tok is not None:
      candidates.append(date.fromisoformat(tok))
  except Exception:
    pass
  if not candidates:
    return None, None
  oldest = min(candidates)
  clock = now or datetime.now(UTC)
  if clock.tzinfo is None:
    clock = clock.replace(tzinfo=UTC)
  day_start = datetime(
    oldest.year,
    oldest.month,
    oldest.day,
    tzinfo=UTC,
  )
  age_s = max(0, int((clock - day_start).total_seconds()))
  return oldest.isoformat(), age_s


def scan_archive_backlog(
  daily_archive_dir: str,
  *,
  seal_quiet_fn: Callable[[date, str], bool],
) -> dict[str, int] | None:
  """
  Count daily archive days that day_close has not finished, by name only.

  One ``os.scandir`` of ``daily_archive_dir``; no member reads. A day is
  open while it still has a ``.tar`` or a legacy ``.tar.gz`` (a finished
  day keeps only ``.tar.zst``). ``days_seal_quiet`` counts the open days
  ``seal_quiet_fn`` calls quiet, the only days day_close may seal.

  Args:
    daily_archive_dir (str): Daily archive directory.
    seal_quiet_fn (Callable[[date, str], bool]): ``(day, tar_path)`` -> the
      day passes the seal quiet rule.

  Returns:
    dict[str, int] | None: One count per :data:`ARCHIVE_BACKLOG_KEYS` entry
    (open days, open days that are seal-quiet, ``.tar`` without
    ``.tar.zst``, ``.tar`` with ``.tar.zst``, ``.tar.gz``), or ``None`` when
    the directory cannot be listed.

  Examples:
    >>> import tempfile
    >>> d = tempfile.mkdtemp()
    >>> for n in ("2026-01-01.tar", "2026-01-01.tar.zst", "2026-01-02.tar"):
    ...   open(os.path.join(d, n), "w").close()
    >>> scan_archive_backlog(d, seal_quiet_fn=lambda day, tar: day.day == 1)[
    ...   "days_seal_quiet"
    ... ]
    1
    >>> scan_archive_backlog(
    ...   os.path.join(d, "missing"), seal_quiet_fn=lambda day, tar: True
    ... )
  """
  suffixes: dict[str, set[str]] = defaultdict(set)
  try:
    with os.scandir(daily_archive_dir) as entries:
      for entry in entries:
        match = _DAILY_ARCHIVE_NAME_RE.fullmatch(entry.name)
        if match and entry.is_file(follow_symlinks=False):
          suffixes[match.group(1)].add(match.group(2) or "")
  except OSError:
    return None
  counts = dict.fromkeys(ARCHIVE_BACKLOG_KEYS, 0)
  for day, present in suffixes.items():
    has_tar = "" in present
    counts["open_tar"] += has_tar and ".zst" not in present
    counts["dual_tar_zst"] += has_tar and ".zst" in present
    counts["tar_gz"] += ".gz" in present
    if not (has_tar or ".gz" in present):
      continue
    counts["days_open"] += 1
    try:
      cal = date.fromisoformat(day)
    except ValueError:
      continue
    tar_path = os.path.join(daily_archive_dir, f"{day}.tar")
    counts["days_seal_quiet"] += bool(seal_quiet_fn(cal, tar_path))
  return counts


def configured_archive_backlog(
  job_store: Any | None = None,
) -> dict[str, int] | None:
  """
  Scan the configured daily archive directory for status backlog tokens.

  Args:
    job_store (Any | None): Job store whose append stamps and archive dir
      the seal quiet rule reads (``jr.day_seal_wait_reason``).

  Returns:
    dict[str, int] | None: :func:`scan_archive_backlog` counts, or ``None``
    when the directory is unset, unreadable or the config fails to load.

  Examples:
    >>> isinstance(configured_archive_backlog(), (dict, type(None)))
    True
  """
  from hpcperfstats.dbload.lib import conf_parser as cfg
  from hpcperfstats.dbload.lib.sync_timedb_job_reconstruct import (
    day_seal_wait_reason,
  )

  try:
    daily_dir = cfg.get_daily_archive_dir_path()
    cfg.get_sync_seal_quiet_hours()
  except Exception:
    return None
  if not daily_dir:
    return None
  return scan_archive_backlog(
    daily_dir,
    seal_quiet_fn=lambda day, tar: (
      not day_seal_wait_reason(day, job_store=job_store, tar_path=tar)
    ),
  )


def format_day_progress_line(day: str, ledger: DayActivityLedger) -> str:
  """
  Format one omit-zeros ``queue_orchestrator progress day=`` line.

  Args:
    day (str): ISO calendar day.
    ledger (DayActivityLedger): Day counters.

  Returns:
    str: Log line body, or empty when no activity.

  Examples:
    >>> d = DayActivityLedger()
    >>> format_day_progress_line("2025-05-05", d)
    ''
    >>> d.add("gate_skip", 3)
    >>> format_day_progress_line("2025-05-05", d)
    'queue_orchestrator progress day=2025-05-05 gate_skip=3'
  """
  if not ledger.has_activity():
    return ""
  parts = [f"queue_orchestrator progress day={day}"]
  for key in _DAY_COUNTER_KEYS:
    val = int(ledger.counters.get(key, 0) or 0)
    if val:
      parts.append(f"{key}={val}")
  return " ".join(parts)


def format_orphan_inflight(
  census_inflight: Mapping[str, int],
  busy_kinds: Iterable[str],
) -> str:
  """
  Render store inflight kinds that are not locally busy.

  Args:
    census_inflight (Mapping[str, int]): Kind -> inflight count.
    busy_kinds (Iterable[str]): Local busy kinds.

  Returns:
    str: ``orphan_inflight=kind:n,...`` or empty.

  Examples:
    >>> format_orphan_inflight({"discover": 2, "ingest": 0}, ["ingest"])
    'orphan_inflight=discover:2'
  """
  busy = {str(k).strip() for k in busy_kinds if str(k).strip()}
  parts = []
  for kind, n in sorted(census_inflight.items()):
    count = int(n or 0)
    if count <= 0:
      continue
    if kind in busy:
      continue
    parts.append(f"{kind}:{count}")
  if not parts:
    return ""
  return f"orphan_inflight={','.join(parts)}"


def format_positive_meter(name: str, value: float) -> str:
  """
  Format one omit-zero supervisor meter token.

  Counts (``admit_probes``, ``rss_mib``) print as integers. Durations print
  with three decimal places so a sub-second census is not rounded away.

  Args:
    name (str): Token name without ``=``.
    value (float): Sample. Non-positive values emit nothing.

  Returns:
    str: ``name=value`` or an empty string.

  Examples:
    >>> format_positive_meter("census_s", 0.0)
    ''
    >>> format_positive_meter("rss_mib", 12)
    'rss_mib=12'
  """
  if float(value) <= 0.0:
    return ""
  if name in ("admit_probes", "rss_mib"):
    return f"{name}={int(value)}"
  return f"{name}={float(value):.3f}"


def format_status_line(
  *,
  band_ratios: Mapping[str, Mapping[str, int]],
  queue_deltas: Mapping[str, int],
  busy_kinds: Iterable[str],
  orphan_inflight: Mapping[str, int],
  oldest_day: str | None = None,
  oldest_age_s: int | None = None,
  undated: Mapping[str, int] | None = None,
  dead_letter_by_kind: Mapping[str, int] | None = None,
  extra_meters: Mapping[str, float] | None = None,
  archive_backlog: Mapping[str, int] | None = None,
) -> str:
  """
  Format omit-zeros ``queue_orchestrator status`` footer (always one line).

  The footer carries only what the 60 s census line does not: the ingest
  hot/catch-up bands, queue deltas, the oldest queued day, orphan inflight,
  undated dead letters, supervisor meters and the archive backlog. The
  per-kind ``append=`` / ``discover=`` / ``day_close=`` ratios, ``busy=``
  and ``fill_block=`` are on the census line only.

  Args:
    band_ratios (Mapping[str, Mapping[str, int]]): Name ->
      ``{"inflight": n, "queued": n}``.
    queue_deltas (Mapping[str, int]): Queued-depth delta vs window start.
    busy_kinds (Iterable[str]): Local busy kinds (excluded from
      ``orphan_inflight=``; not printed).
    orphan_inflight (Mapping[str, int]): Kind -> store inflight.
    oldest_day (Optional[str]): Oldest queued day token.
    oldest_age_s (Optional[int]): Age of oldest head in seconds.
    undated (Optional[Mapping[str, int]]): Undated fallback counters.
    dead_letter_by_kind (Optional[Mapping[str, int]]): Undated dead letters.
    extra_meters (Optional[Mapping[str, float]]): Omit-zero supervisor meters
      such as store-lock totals, ``rss_mib``, and ``admit_probes``.
    archive_backlog (Optional[Mapping[str, int]]): Daily archive backlog
      counts from :func:`scan_archive_backlog`; every key prints, zeros
      included, so a drained archive reads ``0``.

  Returns:
    str: Status line. Always includes ``ingest_hot=`` /
    ``ingest_catchup=`` even at ``0/0``.

  Examples:
    >>> format_status_line(
    ...   band_ratios={"ingest_hot": {"inflight": 1, "queued": 2}},
    ...   queue_deltas={},
    ...   busy_kinds=["append"],
    ...   orphan_inflight={"discover": 1},
    ... )
    'queue_orchestrator status ingest_hot=1/2 ingest_catchup=0/0 orphan_inflight=discover:1'
  """
  parts = ["queue_orchestrator status"]
  for name in ("ingest_hot", "ingest_catchup"):
    entry = band_ratios.get(name) or {}
    i = int(entry.get("inflight", 0) or 0)
    q = int(entry.get("queued", 0) or 0)
    parts.append(f"{name}={i}/{q}")
  for name, delta in sorted(queue_deltas.items()):
    d = int(delta or 0)
    if d == 0:
      continue
    parts.append(f"{name}_q_delta={d}")
  if oldest_day:
    parts.append(f"oldest_day={oldest_day}")
  if oldest_age_s is not None and int(oldest_age_s) > 0:
    parts.append(f"oldest_age_s={int(oldest_age_s)}")
  orphan = format_orphan_inflight(orphan_inflight, busy_kinds)
  if orphan:
    parts.append(orphan)
  for kind, n in sorted((dead_letter_by_kind or {}).items()):
    if int(n or 0):
      parts.append(f"dead_letter_{kind}={int(n)}")
  for name, value in sorted((extra_meters or {}).items()):
    token = format_positive_meter(str(name), float(value or 0.0))
    if token:
      parts.append(token)
  if archive_backlog is not None:
    parts.extend(
      f"{key}={int(archive_backlog.get(key, 0) or 0)}"
      for key in ARCHIVE_BACKLOG_KEYS
    )
  for key, n in sorted((undated or {}).items()):
    if int(n or 0):
      parts.append(f"{key}={int(n)}")
  return " ".join(parts)


class ProgressReportState:
  """
  Thread-safe day + window ledgers shared by orchestrator subsystems.

  Attributes:
    _lock: Guards mutation and emit.
    _days: Calendar day -> :class:`DayActivityLedger`.
    window: :class:`WindowHealthCounters` for the open window.
    _window_started_mono: Monotonic time when the current window opened.
    _fill_block: Latest ingest fill-block reason (census ``fill_block=``).
    _totals: Process-lifetime counts of ``TOTAL_KEYS`` (never reset).
  """

  def __init__(self) -> None:
    """
    Create an empty progress state.

    Returns:
      None

    Examples:
      >>> ProgressReportState()._days
      {}
    """
    self._lock = threading.Lock()
    self._days: dict[str, DayActivityLedger] = {}
    self.window = WindowHealthCounters()
    self._window_started_mono = time.monotonic()
    self._fill_block: str | None = None
    self._totals: dict[str, int] = dict.fromkeys(TOTAL_KEYS, 0)

  def set_fill_block(self, block: str | None) -> None:
    """
    Store the latest ingest fill-block reason for status footers.

    Args:
      block (Optional[str]): Reason token or ``None`` to clear.

    Returns:
      None

    Examples:
      >>> ProgressReportState().set_fill_block("claim_none")
    """
    with self._lock:
      self._fill_block = str(block).strip() if block else None

  def fill_block(self) -> str | None:
    """
    Return the sticky ingest fill-block token, if one is set.

    Returns:
      str | None: Reason token, or ``None`` when clear.

    Examples:
      >>> state = ProgressReportState()
      >>> state.set_fill_block("claim_none")
      >>> state.fill_block()
      'claim_none'
    """
    with self._lock:
      return self._fill_block

  def reset_window(
    self,
    *,
    queue_depth_start: Mapping[str, int] | None = None,
  ) -> None:
    """
    Clear day/window counters and open a new reporting window.

    Args:
      queue_depth_start (Optional[Mapping[str, int]]): Optional queued depths
        to snap for delta computation.

    Returns:
      None

    Examples:
      >>> ProgressReportState().reset_window(queue_depth_start={"append": 3})
    """
    with self._lock:
      self._days = {}
      self.window = WindowHealthCounters()
      if queue_depth_start:
        self.window.queue_depth_start = {
          str(k): int(v or 0) for k, v in queue_depth_start.items()
        }
      self._window_started_mono = time.monotonic()

  def record_day(self, day: str | None, key: str, n: int = 1) -> None:
    """
    Record activity on a calendar day, or undated when day is missing.

    Args:
      day (Optional[str]): ISO day or None/empty for undated fallback.
      key (str): Counter token.
      n (int): Delta.

    Returns:
      None

    Examples:
      >>> s = ProgressReportState()
      >>> s.record_day("2025-01-01", "ingest", 1)
      >>> s.record_day(None, "skip_complete", 2)
      >>> s.window.undated["skip_complete"]
      2
      >>> s.emit_lines(
      ...   band_ratios={},
      ...   busy_kinds=[],
      ...   census_inflight={},
      ...   queue_depth_now={},
      ... )[0]
      'queue_orchestrator progress day=2025-01-01 ingest=1'
    """
    if n <= 0:
      return
    text = str(day or "").strip()
    with self._lock:
      if key in self._totals:
        self._totals[key] += int(n)
      if text:
        ledger = self._days.get(text)
        if ledger is None:
          ledger = DayActivityLedger()
          self._days[text] = ledger
        ledger.add(key, n)
      else:
        self.window.add_undated(key, n)

  def record_dead_letter(
    self,
    day: str | None,
    kind: str,
    n: int = 1,
  ) -> None:
    """
    Record a dead-letter event (day-attributed when possible).

    Args:
      day (Optional[str]): ISO day or None.
      kind (str): Job kind.
      n (int): Delta.

    Returns:
      None

    Examples:
      >>> s = ProgressReportState()
      >>> s.record_dead_letter(None, "ingest", 1)
      >>> s.record_dead_letter("2025-01-01", "append", 2)
      >>> dict(s.window.dead_letter_by_kind)
      {'ingest': 1}
      >>> s.emit_lines(
      ...   band_ratios={},
      ...   busy_kinds=[],
      ...   census_inflight={},
      ...   queue_depth_now={},
      ... )[0]
      'queue_orchestrator progress day=2025-01-01 dead_letter=2'
    """
    if n <= 0:
      return
    text = str(day or "").strip()
    with self._lock:
      self._totals["dead_letter"] += int(n)
      if text:
        ledger = self._days.get(text)
        if ledger is None:
          ledger = DayActivityLedger()
          self._days[text] = ledger
        ledger.add("dead_letter", n)
      else:
        self.window.dead_letter_by_kind[str(kind)] += int(n)

  def totals_token(self) -> str:
    """
    Return the census ``total_<key>=`` tokens since this process started.

    Every ``record_day`` of a ``TOTAL_KEYS`` key and every
    ``record_dead_letter`` counts, dated or undated; window resets do not
    clear them.

    Returns:
      str: ``total_day_complete= total_tar_delete= total_dead_letter=
      total_gate_skip= total_ingest_handoff=``, space separated.

    Examples:
      >>> s = ProgressReportState()
      >>> s.record_day(None, "complete", 2)
      >>> s.totals_token().split()[0]
      'total_day_complete=2'
    """
    with self._lock:
      totals = dict(self._totals)
    return " ".join(f"{tok}={totals[k]}" for k, tok in TOTAL_KEYS.items())

  def emit_lines(
    self,
    *,
    band_ratios: Mapping[str, Mapping[str, int]],
    busy_kinds: Iterable[str],
    census_inflight: Mapping[str, int],
    queue_depth_now: Mapping[str, int],
    oldest_day: str | None = None,
    oldest_age_s: int | None = None,
    extra_meters: Mapping[str, float] | None = None,
    archive_backlog: Mapping[str, int] | None = None,
  ) -> list[str]:
    """
    Build progress + status lines for the current window (does not reset).

    Args:
      band_ratios (Mapping[str, Mapping[str, int]]): Status band ratios.
      busy_kinds (Iterable[str]): Local busy kinds.
      census_inflight (Mapping[str, int]): Kind -> store inflight.
      queue_depth_now (Mapping[str, int]): Kind -> queued depth now.
      oldest_day (Optional[str]): Oldest queued day.
      oldest_age_s (Optional[int]): Oldest head age seconds.
      extra_meters (Optional[Mapping[str, float]]): Omit-zero status meters.
      archive_backlog (Optional[Mapping[str, int]]): Daily archive backlog
        counts for the status line.

    Returns:
      List[str]: Day lines (if any) then one status line.

    Examples:
      >>> ProgressReportState().emit_lines(
      ...   band_ratios={},
      ...   busy_kinds=[],
      ...   census_inflight={},
      ...   queue_depth_now={},
      ... )
      ['queue_orchestrator status ingest_hot=0/0 ingest_catchup=0/0']
    """
    with self._lock:
      day_items = sorted(self._days.items())
      undated = dict(self.window.undated)
      dead = dict(self.window.dead_letter_by_kind)
      start = dict(self.window.queue_depth_start)
    lines: list[str] = []
    for day, ledger in day_items:
      line = format_day_progress_line(day, ledger)
      if line:
        lines.append(line)
    deltas: dict[str, int] = {}
    for kind, now_depth in queue_depth_now.items():
      if kind not in start:
        continue
      deltas[kind] = int(now_depth or 0) - int(start.get(kind, 0) or 0)
    # Prefer ingest_hot / ingest_catchup delta names when present in band map.
    renamed: dict[str, int] = {}
    for kind, delta in deltas.items():
      if kind == "ingest":
        continue
      renamed[kind] = delta
    lines.append(
      format_status_line(
        band_ratios=band_ratios,
        queue_deltas=renamed,
        busy_kinds=busy_kinds,
        orphan_inflight=census_inflight,
        oldest_day=oldest_day,
        oldest_age_s=oldest_age_s,
        undated=undated,
        dead_letter_by_kind=dead,
        extra_meters=extra_meters,
        archive_backlog=archive_backlog,
      ),
    )
    return lines

  def report_due(
    self,
    *,
    now_mono: float | None = None,
    interval_s: float = PROGRESS_REPORT_INTERVAL_S,
  ) -> bool:
    """
    Return whether the progress window is ready to emit.

    Args:
      now_mono (Optional[float]): Monotonic now (tests inject).
      interval_s (float): Emit interval.

    Returns:
      bool: True when elapsed time has reached ``interval_s``.

    Examples:
      >>> state = ProgressReportState()
      >>> state.report_due(
      ...   now_mono=state._window_started_mono,
      ...   interval_s=600.0,
      ... )
      False
    """
    now = float(now_mono if now_mono is not None else time.monotonic())
    with self._lock:
      return (now - self._window_started_mono) >= float(interval_s)

  def maybe_emit_and_reset(
    self,
    *,
    now_mono: float | None = None,
    interval_s: float = PROGRESS_REPORT_INTERVAL_S,
    band_ratios: Mapping[str, Mapping[str, int]],
    busy_kinds: Iterable[str],
    census_inflight: Mapping[str, int],
    queue_depth_now: Mapping[str, int],
    oldest_day: str | None = None,
    oldest_age_s: int | None = None,
    extra_meters: Mapping[str, float] | None = None,
    log_fn: Callable[..., None] | None = None,
    archive_backlog_fn: Callable[[], Mapping[str, int] | None] | None = None,
  ) -> bool:
    """
    When the interval has elapsed, emit lines, reset the window, return True.

    The status line carries the daily archive backlog tokens, scanned once
    per emitted report (never on a tick that does not emit).

    Args:
      now_mono (Optional[float]): Monotonic now (tests inject).
      interval_s (float): Emit interval.
      band_ratios (Mapping[str, Mapping[str, int]]): Status band ratios.
      busy_kinds (Iterable[str]): Local busy kinds.
      census_inflight (Mapping[str, int]): Kind -> store inflight.
      queue_depth_now (Mapping[str, int]): Kind -> queued depth now.
      oldest_day (Optional[str]): Oldest queued day.
      oldest_age_s (Optional[int]): Oldest head age seconds.
      extra_meters (Optional[Mapping[str, float]]): Omit-zero status meters.
      log_fn (Optional[Callable[..., None]]): Logger (``log_print``-compatible).
      archive_backlog_fn (Optional[Callable[[], Mapping[str, int] | None]]):
        Backlog source; defaults to :func:`configured_archive_backlog`.
        ``None`` from it leaves the tokens off the line.

    Returns:
      bool: True when a report was emitted.

    Examples:
      >>> ProgressReportState().maybe_emit_and_reset(
      ...   now_mono=0.0,
      ...   interval_s=600.0,
      ...   band_ratios={},
      ...   busy_kinds=[],
      ...   census_inflight={},
      ...   queue_depth_now={},
      ... )
      False
    """
    now = float(now_mono if now_mono is not None else time.monotonic())
    with self._lock:
      elapsed = now - self._window_started_mono
      if elapsed < float(interval_s):
        return False
    lines = self.emit_lines(
      band_ratios=band_ratios,
      busy_kinds=busy_kinds,
      census_inflight=census_inflight,
      queue_depth_now=queue_depth_now,
      oldest_day=oldest_day,
      oldest_age_s=oldest_age_s,
      extra_meters=extra_meters,
      archive_backlog=(archive_backlog_fn or configured_archive_backlog)(),
    )
    quiet = log_fn
    if quiet is not None:
      for line in lines:
        quiet(line, flush=True)
    self.reset_window(queue_depth_start=queue_depth_now)
    return True


_STATE_LOCK = threading.Lock()
_STATE: ProgressReportState | None = None


def get_progress_state() -> ProgressReportState:
  """
  Return the process-wide progress report singleton.

  Returns:
    ProgressReportState: Shared ledger state.

  Examples:
    >>> isinstance(get_progress_state(), ProgressReportState)
    True
  """
  global _STATE
  with _STATE_LOCK:
    if _STATE is None:
      _STATE = ProgressReportState()
    return _STATE


def reset_progress_state_for_tests() -> ProgressReportState:
  """
  Replace the singleton (tests only).

  Returns:
    ProgressReportState: Fresh state.

  Examples:
    >>> isinstance(reset_progress_state_for_tests(), ProgressReportState)
    True
  """
  global _STATE
  with _STATE_LOCK:
    _STATE = ProgressReportState()
    return _STATE


def record(day: str | None, key: str, n: int = 1) -> None:
  """
  Record on the process-wide progress state (prefer day).

  Args:
    day (Optional[str]): ISO day or None.
    key (str): Counter token.
    n (int): Delta.

  Returns:
    None

  Examples:
    >>> state = reset_progress_state_for_tests()
    >>> record("2025-01-01", "ingest", 2)
    >>> state.emit_lines(
    ...   band_ratios={},
    ...   busy_kinds=[],
    ...   census_inflight={},
    ...   queue_depth_now={},
    ... )[0]
    'queue_orchestrator progress day=2025-01-01 ingest=2'
  """
  get_progress_state().record_day(day, key, n)

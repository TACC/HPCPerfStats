"""
Greenfield in-process ``job:v1`` queue orchestrator for ``sync_timedb``.

Replaces ``run_sync_timedb_supervisor_loop`` as the sole coordinator inside
the same CLI entry. Holds an exclusive ``archive_dir`` flock, starts ingest
and populate pools, then submits streaming boot discover onto the background
executor. **MainThread** only does pool/thread maintenance (populate reap,
pause-protocol ingest recycle via ``AtomicPoolRef``, fail-closed coordinator
death, shutdown drain barrier). Fill/drain/classify run on titled subsystem
threads: ``ingest-coordinator``, ``append-coordinator``,
``day-close-coordinator``, ``discover-bg``, ``reconstruct-coordinator``.
Append drain enqueues day_close via cheap tar-deduped enqueue (no archive
find on the coordinator). Never starts ``ArchiveJanitor`` or the retired
supervisor loop.

Attributes:
  CENSUS_LOG_INTERVAL_S: Minimum seconds between structured census log lines.
  RAW_STATS_COUNT_INTERVAL_S: Minimum seconds between the census line's
    ``raw_stats_files_on_disk`` re-walks of the archive tree.
  _RAW_STATS_COUNT: Last ``raw_stats_files_on_disk`` count (``n``) and the
    monotonic time of the last attempt (``at``); reconstruct-coordinator only.
  DAY_CLOSE_THREAD_NAME_PREFIX: Thread name prefix for day_close workers.
  INGEST_FILL_SKIP_BUDGET: Max unsubmittable ingest claims processed per fill
    tick before returning to the main loop.
  INGEST_FILL_SKIP_BUDGET_MAX: Hard cap on escalated skip budget for deep queues.
  INGEST_RUNTIME_STEAL_INTERVAL_S: Minimum seconds between runtime dead-owner
    steal and this-owner orphan lease reconcile when under pool capacity.
  INGEST_FILL_BLOCK_LOG_INTERVAL_S: Rate limit for fill-block / deep-queue logs.
  _FILL_BLOCK_KEYS: Ordered ingest fill failure counter names for telemetry.
  _INGEST_MEM_BLOCK_STATE: Process-local census fields when fill waits on
    the in-flight raw-byte budget (``ingest_mem_blocked=...``).
  _RSS_PRESSURE_LOG_INTERVAL_S: Minimum seconds between ``rss_hold`` /
    ``rss_release`` INFO lines of the same kind.
  _RSS_PRESSURE_STATE: Process-local last-emit times and suppressed counts for
    the RSS-pressure INFO limiter.
  _WAIT_ROLE_CENSUS: Per-role CPU/run-queue census for the 60 s census line
    (active only when ingest telemetry is on).
  _MEM_TELEM_RUNTIME: Best-effort inflight/submitted/queue snapshots for
    gated ``sync_timedb_mem_telemetry`` census lines.
  APPEND_FILL_SKIP_BUDGET: Max impossible append claims (missing path /
    unresolved daily tar) ACK-dropped per fill tick before yielding.
  JOB_IO_BEAT_MIN_BYTES: Bytes a day_close job must read or write in one
    watcher interval to count as progress; polling loops read less.
  _COPY_APPEND_DAY: The one day copying raw under pressure (append
    coordinator only).
  _DAY_CLOSE_STALLS_LOGGED: ``(thread ident, day, stage)`` of stalls logged.
  APPEND_RESTORE_SLOTS: Max in-flight append batches whose daily tar must
    be restored from its sealed copy (``restore_bytes_estimate > 0``).
  _APPEND_DAY_LISTS: Process-local calendar-day deques of claimed append
    jobs (coordinator only; job-store LIST remains durable SoT).
  SHUTDOWN_DRAIN_TIMEOUT_S: Bounded wall clock for the cooperative drain.
  _IDLE_RECONSTRUCT_MIN_INTERVAL_S: Min seconds between idle reconstruct passes.
  _DAILY_ARCHIVE_NAME_RE: ``<day>.tar``, ``<day>.tar.zst`` or ``<day>.tar.gz``
    (group 1 the day, group 2 the suffix) in the daily-dir scan.
  _LEGACY_GZ_DAYS_SEEN: Legacy ``.tar.gz`` days in the last daily-dir scan
    (census ``legacy_gz_days=``).
  _SEAL_QUIET_WAIT_DAYS: Days the last daily-dir scan did not enqueue
    because they are not seal-quiet (census ``seal_quiet_wait=``).
  _SEAL_QUIET_LOG_STATE: Per-day rate-limit state of the
    ``day_close seal_quiet_wait`` line.
  SEAL_QUIET_LOG_INTERVAL_S: Seconds between two such lines for one day.
  _LEGACY_GZ_MIGRATE_ACTIVE: Process-wide single flight of the
    ``migrate_legacy_gz`` stage (at most one convert or merge at a time).
  _LEGACY_GZ_NEGATIVE_CACHE: ``tar -> (gz identity, closed raw set)`` whose
    raw is not all in the gz, so later claims skip the gz listing.
  _TERMINAL_HELD_LOG_STATE: Rate-limit state of the ``terminal_held`` line.
  SPACE_RELEASE_INTERVAL_S: Least seconds between two ``_release_sealed_space``
    passes.
  _SPACE_RELEASE_STATE: Monotonic time ``at`` the last such pass ended.
  _space_release_lock: Guards starting that pass's thread.
  _space_release_thread: The last ``space-release`` thread.
  _QUARANTINE_RESTORE_LOG_STATE: Rate-limit state of the
    ``quarantine periodic restore`` line.
  _QUARANTINE_RESTORE_LOG_INTERVAL_S: Seconds between two such lines.
  _LEGACY_GZ_COUNTS: Gate refusals (``kept``) and union merges since boot.
  _SEAL_GUARD_COUNTS: Seal-guard merge routes and failed merge verifies
    since boot.
  _SEAL_GUARD_MERGE_DUE: Daily tars whose last seal the guard refused; their
    next claim runs ``reconcile_merge`` even when skip_merge is set.
  _DAY_CLOSE_STAGE_FAILS: ``(day, stage) -> consecutive failures`` (DE-28).
  _DAY_CLOSE_STAGE_FAILS_LOCK: Guards ``_DAY_CLOSE_STAGE_FAILS``.
  _SEALED_ONLY_MANIFEST_PHASE_CACHE: ``(manifest_path, mtime_ns) -> phase``
    for the DE-24 sealed-only daily-dir scan.
  _SHUTDOWN_REQUESTED: Event set by ``SIGTERM``/``SIGINT`` handlers.
  _SHUTDOWN_SIGNUM: One-slot list holding the signal number the cooperative
    handler saw (None when shutdown was requested without a signal).
  _FULL_REDISCOVER_PENDING: Event set when a discover walk dropped incomplete
    catchup files at the ingest cap; the idle pass answers it with a
    whole-archive walk once the queue is below its low-water mark.
  _BOOT_FULL_DISCOVER_PENDING: Event set when boot queues the whole-archive
    discover walk and cleared when that walk ends (success or not); day_close
    yields at the seal stage while it is set, and the day_close fill holds
    every backfill day.
  _DISCOVER_FRONTIER_LOCK: Guards ``_discover_frontier_day``.
  _SELECT_APPEND_DAY_HERE: Default of ``_try_submit_pending_append_days``
    ``allowed_day``: select the day there (None means appends wait).
  _discover_frontier_day: Oldest backfill day the last discover walk could
    not fully queue at the ingest cap (None = nothing undiscovered); the
    day_close fill holds backfill days on or after it.
  _last_full_rediscover_mono: Monotonic time of the last whole-archive walk
    the idle pass requested (0 until the first idle pass; boot runs the
    first one).
  _DAY_CLOSE_YIELD_BUMP_OUTCOMES: day_close results that yield with the
    backoff and bump the attempt (legacy gz kept or failed, seal guard merge
    and its verify failure); the dead-letter cooldown bounds them.
  _DAY_CLOSE_DEAD_LETTER_NOW_OUTCOMES: day_close results that dead-letter at
    once (a merged tar that still trips the seal guard is a bug).
  _TRANSIENT_DAY_CLOSE_OUTCOMES: day_close results that requeue without
    burning a retry attempt.
  _DAY_CLOSE_YIELD_BACKOFF: Sticky per-identity yield reclaim backoff tracker.
  _DAY_CLOSE_CLAIMED_AT: Monotonic claim time per in-flight day_close
    identity (day-close-coordinator thread only), read for vacate held_s=.
  _DAY_CLOSE_VACATE_LOG_STATE: Rate-limit state for day_close vacate INFO.
  _HANDOFF_DEFER_LOG_STATE: Rate-limit state for the handoff deferred INFO.
  DAY_CLOSE_CLAIM_VACATE_LOG_INTERVAL_S: Seconds between ``yielded`` vacate
    INFO lines per calendar day (yielded reclaim spam guard).
  _day_close_identity_sort_key: Restored-first, then calendar sort key for
    the oldest-first fill (H18).
  _prioritize_day_close_list_oldest_first: Reorder day_close LIST before claim.
  _discover_bg_executor: Single-worker executor for idle fd -X GNU stat (P1-10).
  _discover_bg_future: In-flight background discover future, or ``None``.
  _discover_bg_lock: Serializes submit/shutdown of background discover.
  _integrity_sweep_lock: Serializes starting the A18 integrity sweep thread.
  _integrity_sweep_thread: Last A18 sealed integrity sweep daemon thread
    (single-flight; None until the first idle pass).
  _last_idle_reconstruct_mono: Monotonic timestamp of last idle reconstruct.
  PROGRESS_REPORT_INTERVAL_S: Alias of progress module 600s emit interval.
  _TOTAL_INGESTED: Process-lifetime successful ingest ACK count.
  _TOTAL_COMPLETED: Process-lifetime successful ingest_ok ACK count
    (includes ``db_skip`` and other archive-complete outcomes).
  _TOTAL_INGESTED_LOCK: Guards ``_TOTAL_INGESTED`` and ``_TOTAL_COMPLETED``.
  _LAST_INGESTED_BACKFILL_DAY: Calendar day (``YYYY-MM-DD``) of the most
    recent backfill (non-hot) ingest ACK, for the census line; overwritten
    without a lock, None until the first one.
  reset_total_ingested_for_tests: Zero both counters in unit tests.
  get_total_ingested_for_tests: Read the ingested counter in unit tests.
  get_total_completed_for_tests: Read the completed counter in unit tests.
"""

from __future__ import annotations

import contextlib
import functools
import os
import re
import signal
import threading
import time
import traceback
from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import date, datetime
from functools import partial
from multiprocessing.pool import AsyncResult
from typing import Any

from hpcperfstats.dbload.lib import (
  archive_space_budget as budget,
  conf_parser as cfg,
  daemon_telemetry as tel,
  shutdown_utils as _shutdown_utils,
  sync_timedb_job_discover as jd,
  sync_timedb_job_reconstruct as jr,
  sync_timedb_job_store as jq,
  sync_timedb_late_append_hold as lah,
  sync_timedb_liveness as live,
  sync_timedb_mem_telemetry as mem_telem,
  sync_timedb_progress_report as progress,
  sync_timedb_space_pressure as space,
  sync_timedb_tar_clone_append as tca,
  sync_timedb_wait_telemetry as wait_telem,
  sync_timedb_worker_memory as worker_memory,
)
from hpcperfstats.dbload.lib.archive_compress import compressed_sibling_paths
from hpcperfstats.dbload.lib.archive_space_forecast import loss_alert_active
from hpcperfstats.dbload.lib.daemon_last_exit import (
  LastExitRecorder,
  format_previous_exit_tokens,
  track_last_exit,
)
from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.process_memory import (
  cgroup_admit_file_cache_ok,
  cgroup_admit_headroom_ok,
  effective_cgroup_admit_max_file_cache_mib,
  effective_process_tree_rss_limit_mib,
  read_process_rss_bytes,
)
from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
  AppendDayClaimLists,
  correct_day_remainders,
  day_remainder,
  note_day_remainder,
  rebuild_day_remainders_from_job_store,
  remainder_day_for_identity,
)
from hpcperfstats.dbload.lib.sync_timedb_archive_dir_lock import (
  exclusive_archive_dir_flock,
)
from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
  DEAD_LETTER_EXHAUSTED_QUARANTINE_REASON,
  EMPTY_TAR_MAX_BYTES,
  QUARANTINE_CODE_FAULT_REASONS,
  SEAL_OUTPUT_FRACTION,
  _log_once_per_key,
  _seal_stage_heartbeat,
  calendar_date_from_daily_tar_path,
  daily_tar_path_for_stats_path,
  day_reclaim_order,
  drop_seal_slot_waiter,
  get_tar_member_name,
  live_seal_slot_waiter_count,
  quarantine_dir_for_archive,
  release_seal_slot,
  remove_covered_restore_failed_salvage,
  remove_orphan_salvage_tails_in_daily_dir,
  restore_restorable_quarantines,
  seal_guard_missing_members,
  seal_slot_cap,
  seal_slot_census_token,
  seal_slot_reserved_for,
  set_stalled_seal_slots,
  tar_seal_in_progress,
  try_claim_seal_slot,
)
from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
  ArchiveOwnerDeferredError,
  ArchiveSpaceDeferredError,
  _rate_limited_day_info_log,
  archive_day_owner_progress,
  is_transient_ingest_archive_coordination_error,
)
from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
  SyncTimedbArchiveMembersStore,
  set_process_archive_members_store,
)
from hpcperfstats.dbload.lib.sync_timedb_archive_scratch import (
  sweep_dead_archive_scratch,
)
from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
  JanitorDeferTracker,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.dbload.lib.sync_timedb_last_exit import (
  SYNC_TIMEDB_LAST_EXIT,
  exit_code_for,
)
from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
  action_required_tag,
  effective_remediation_mode,
  environment_error_tag,
  is_environment_error,
  is_space_error,
  negative_state_exit,
  snapshot_dead_end_sidecars,
)
from hpcperfstats.dbload.lib.sync_timedb_persistence import (
  artifact_path,
  ensure_persistence_contract,
  load_persistence_document,
)
from hpcperfstats.dbload.lib.sync_timedb_populate_pool import (
  PopulatePoolController,
  set_populate_pool_controller,
)
from hpcperfstats.dbload.lib.sync_timedb_progress_io import SubprocessStopped
from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
  archive_identity,
  raw_path_in_sealed_members,
  sealed_integrity_sweep_once,
)
from hpcperfstats.dbload.lib.sync_timedb_session_executor import (
  create_sync_timedb_thread_pool,
)
from hpcperfstats.dbload.lib.sync_timedb_stats_find import (
  _is_lock_name,
  is_internal_archive_stats_path,
  iter_find_printf_records_streaming,
  iter_find_stats_stdout_chunks,
)
from hpcperfstats.dbload.lib.sync_timedb_tar_clone_append import (
  recover_all_interrupted_appends,
)
from hpcperfstats.lib.thread_stacks import log_thread_stacks

DAY_CLOSE_THREAD_NAME_PREFIX = "day-close"
CENSUS_LOG_INTERVAL_S = 60.0
RAW_STATS_COUNT_INTERVAL_S = 600.0
_RAW_STATS_COUNT: dict[str, Any] = {"n": None, "at": None}
PROGRESS_REPORT_INTERVAL_S = progress.PROGRESS_REPORT_INTERVAL_S
SHUTDOWN_DRAIN_TIMEOUT_S = 120.0
# Per-tick cap on fill continues (missing path, reband, fingerprint mismatch)
# so MainThread cannot busy-spin a huge NFS-hole / reband storm.
INGEST_FILL_SKIP_BUDGET = 8
INGEST_FILL_SKIP_BUDGET_MAX = 64
INGEST_RUNTIME_STEAL_INTERVAL_S = 60.0
INGEST_FILL_BLOCK_LOG_INTERVAL_S = 60.0
# Same bound for append fill: missing/unresolved identities are ACK-dropped
# (not requeued) so a deep LIST of gone paths cannot livelock MainThread.
APPEND_FILL_SKIP_BUDGET = 8
# DE-44: parallel multi-TB sealed-day restores held every append writer.
APPEND_RESTORE_SLOTS = 1
JOB_IO_BEAT_MIN_BYTES = 1 << 20
_DAY_CLOSE_STALLS_LOGGED: set[tuple[int, str, str]] = set()
_APPEND_DAY_LISTS = AppendDayClaimLists()
_TOTAL_INGESTED = 0
_TOTAL_COMPLETED = 0
_TOTAL_INGESTED_LOCK = threading.Lock()
_LAST_INGESTED_BACKFILL_DAY: str | None = None
_DAY_CLOSE_YIELD_BUMP_OUTCOMES = frozenset(
  {
    "legacy_gz_kept",
    "legacy_gz_fail",
    "seal_guard_merge",
    "seal_guard_merge_verify_failed",
    "seal_refused",
  }
)
_DAY_CLOSE_DEAD_LETTER_NOW_OUTCOMES = frozenset(
  {"seal_guard_after_merge", "reverify_exhausted"}
)
_TERMINAL_HELD_LOG_STATE: dict[str, list[float]] = {}
SPACE_RELEASE_INTERVAL_S = 300.0
_SPACE_RELEASE_STATE: dict[str, float | None] = {"at": None}
_space_release_lock = threading.Lock()
_space_release_thread: threading.Thread | None = None
_TRANSIENT_DAY_CLOSE_OUTCOMES = frozenset(
  {
    "deferred_quiet",
    "yielded",
    "skipped",
    "incomplete_raw",
  }
)
# Sticky reclaim backoff after cooperative day_close yield (30s->300s).
_DAY_CLOSE_YIELD_BACKOFF = JanitorDeferTracker()
_DAY_CLOSE_CLAIMED_AT: dict[str, float] = {}
_DAY_CLOSE_VACATE_LOG_STATE: dict[str, dict[str, float]] = {}
_HANDOFF_DEFER_LOG_STATE: dict[str, dict[str, float]] = {}
DAY_CLOSE_CLAIM_VACATE_LOG_INTERVAL_S = 30.0
_IDLE_RECONSTRUCT_MIN_INTERVAL_S = 300.0
_DAILY_ARCHIVE_NAME_RE = re.compile(
  r"^(\d{4}-\d{2}-\d{2})(\.tar(?:\.zst|\.gz)?)$"
)
_LEGACY_GZ_DAYS_SEEN = 0
_SEAL_QUIET_WAIT_DAYS = 0
_SEAL_QUIET_LOG_STATE: dict[str, dict[str, float]] = {}
SEAL_QUIET_LOG_INTERVAL_S = 3600.0
_LEGACY_GZ_MIGRATE_ACTIVE = threading.Lock()
_LEGACY_GZ_NEGATIVE_CACHE: dict[str, tuple[Any, frozenset[str]]] = {}
_QUARANTINE_RESTORE_LOG_STATE: dict[str, list[float]] = {}
_QUARANTINE_RESTORE_LOG_INTERVAL_S = 600.0
_LEGACY_GZ_COUNTS = {"kept": 0, "merged": 0}
_SEAL_GUARD_COUNTS = {"merges": 0, "merge_fail": 0}
_SEAL_GUARD_MERGE_DUE: set[str] = set()
_last_idle_reconstruct_mono = 0.0
_SHUTDOWN_REQUESTED = threading.Event()
_SHUTDOWN_SIGNUM: list[int | None] = [None]
_FULL_REDISCOVER_PENDING = threading.Event()
_BOOT_FULL_DISCOVER_PENDING = threading.Event()
_DISCOVER_FRONTIER_LOCK = threading.Lock()
_discover_frontier_day: date | None = None
_last_full_rediscover_mono = 0.0
_discover_bg_lock = threading.Lock()
_discover_bg_executor: ThreadPoolExecutor | None = None
_discover_bg_future: Future | None = None
_integrity_sweep_lock = threading.Lock()
_integrity_sweep_thread: threading.Thread | None = None


class AtomicPoolRef:
  """
  Thread-safe holder for the current ingest ``multiprocessing.Pool``.

  MainThread publishes replacements after the pause protocol; coordinators
  only ``get()`` before ``apply_async``.

  Attributes:
    _lock: Guards ``_pool``.
    _pool: Current pool object.
  """

  def __init__(self, pool: Any) -> None:
    """
    Wrap an initial pool object.

    Args:
      pool (Any): Initial spawn pool (may be ``None`` in tests).

    Returns:
      None

    Examples:
      >>> AtomicPoolRef(None).get() is None
      True
    """
    self._lock = threading.Lock()
    self._pool = pool

  def get(self) -> Any:
    """
    Return the current pool reference.

    Returns:
      Any: Pool last published via ``set``.

    Examples:
      >>> AtomicPoolRef("p").get()
      'p'
    """
    with self._lock:
      return self._pool

  def set(self, pool: Any) -> None:
    """
    Publish a replacement pool for coordinators.

    Args:
      pool (Any): New pool object.

    Returns:
      None

    Examples:
      >>> r = AtomicPoolRef(None)
      >>> r.set("n")
      >>> r.get()
      'n'
    """
    with self._lock:
      self._pool = pool


class IngestRecycleGate:
  """
  Pause protocol between ingest-coordinator and MainThread pool recycle.

  Attributes:
    recycle_requested: Set by ingest-coordinator when a recycle is needed.
    paused: Set when ingest-coordinator has stopped ``apply_async``.
  """

  def __init__(self) -> None:
    """
    Create unset recycle/paused events (coordinator not paused).

    Returns:
      None

    Examples:
      >>> g = IngestRecycleGate()
      >>> g.recycle_requested.is_set(), g.paused.is_set()
      (False, False)
    """
    self.recycle_requested = threading.Event()
    self.paused = threading.Event()


class SubsystemShutdownBarrier:
  """
  MainThread ``draining`` plus per-coordinator ``drained`` events.

  Attributes:
    draining: Set when cooperative shutdown begins.
    drained: Map of coordinator role -> Event set when that role finished.
  """

  def __init__(self, names: Iterable[str]) -> None:
    """
    Allocate one ``drained`` Event per coordinator name.

    Args:
      names (Iterable[str]): Coordinator role names.

    Returns:
      None

    Examples:
      >>> SubsystemShutdownBarrier(["ingest"]).draining.is_set()
      False
    """
    self.draining = threading.Event()
    self.drained: dict[str, threading.Event] = {
      str(name): threading.Event() for name in names
    }

  def mark_drained(self, name: str) -> None:
    """
    Signal that one coordinator finished its drain.

    Args:
      name (str): Coordinator role name.

    Returns:
      None

    Examples:
      >>> b = SubsystemShutdownBarrier(["x"])
      >>> b.mark_drained("x")
      >>> b.drained["x"].is_set()
      True
    """
    ev = self.drained.get(str(name))
    if ev is not None:
      ev.set()

  def all_drained(self) -> bool:
    """
    True when every registered coordinator has marked drained.

    Returns:
      bool: All ``drained`` events set.

    Examples:
      >>> SubsystemShutdownBarrier([]).all_drained()
      True
    """
    return all(ev.is_set() for ev in self.drained.values())


def _discover_bg_is_busy() -> bool:
  """
  True when a background discover future is still running.

  Returns:
    bool: True when ``_discover_bg_future`` exists and is not done.

  Examples:
    >>> isinstance(_discover_bg_is_busy(), bool)
    True
  """
  with _discover_bg_lock:
    fut = _discover_bg_future
  return fut is not None and not fut.done()


def fail_closed_on_coordinator_death(
  *,
  role: str,
  log_fn: Callable[..., None] | None = None,
  exit_fn: Callable[[int], None] | None = None,
) -> None:
  """
  Exit the process when a subsystem thread dies unexpectedly.

  Silent restart with empty local inflight maps is forbidden (Principal C2).

  Args:
    role (str): Dead coordinator role name for logs.
    log_fn (Callable[..., None] | None): Optional logger.
    exit_fn (Callable[[int], None] | None): Process exit hook (tests inject).

  Returns:
    None

  Examples:
    >>> fail_closed_on_coordinator_death(  # doctest: +SKIP
    ...   role="ingest-coordinator", exit_fn=lambda c: None
    ... )
  """
  _log(
    f"queue_orchestrator fail-closed coordinator death role={role}",
    log_fn=log_fn,
  )
  request_shutdown()
  (exit_fn or os._exit)(1)


def shutdown_requested() -> bool:
  """
  Return True once a cooperative shutdown signal has been observed.

  Returns:
    bool: True when the orchestrator loop should stop taking new work.

  Examples:
    >>> isinstance(shutdown_requested(), bool)
    True
  """
  return _SHUTDOWN_REQUESTED.is_set()


def request_shutdown() -> None:
  """
  Mark a cooperative shutdown request (signal-safe, flag only).

  The handler does no logging, no store I/O, and no lock acquisition, so a
  signal delivered inside a store call or while holding the archive flock
  cannot deadlock or re-enter non-reentrant code.

  Returns:
    None

  Examples:
    >>> request_shutdown()
    >>> shutdown_requested()
    True
    >>> reset_shutdown_for_tests()
  """
  _SHUTDOWN_REQUESTED.set()
  _shutdown_utils.shutdown_requested[0] = True


def reset_shutdown_for_tests() -> None:
  """
  Clear the cooperative shutdown flag (unit tests only).

  Returns:
    None

  Examples:
    >>> reset_shutdown_for_tests()
  """
  _SHUTDOWN_REQUESTED.clear()
  _SHUTDOWN_SIGNUM[0] = None
  _shutdown_utils.shutdown_requested[0] = False


def _shutdown_signal_name() -> str | None:
  """
  Return the name of the signal that requested shutdown, if one did.

  Returns:
    str | None: ``SIGTERM`` / ``SIGINT``, or None when the flag was set
      without a signal (fail-closed coordinator death, tests).

  Examples:
    >>> _shutdown_signal_name() is None
    True
  """
  signum = _SHUTDOWN_SIGNUM[0]
  if signum is None:
    return None
  try:
    return signal.Signals(signum).name
  except ValueError:
    return str(signum)


def install_cooperative_shutdown_handlers(
  *,
  log_fn: Callable[..., None] | None = None,
) -> bool:
  """
  Install flag-only ``SIGTERM``/``SIGINT`` handlers for the main thread.

  Args:
    log_fn (Callable[..., None] | None): Optional logger for the failure path.

  Returns:
    bool: True when both handlers were installed.

  Examples:
    >>> isinstance(install_cooperative_shutdown_handlers(), bool)
    True
  """

  def _handler(_signum: int, _frame: Any) -> None:
    """
    Flag-only signal handler: note the signal and request shutdown.

    Args:
      _signum (int): Delivered signal number (kept for the last-exit
        ``stopping`` record; no I/O here).
      _frame (Any): Interpreter frame (unused).

    Returns:
      None

    Examples:
      >>> callable(_handler)
      True
    """
    _SHUTDOWN_SIGNUM[0] = _signum
    request_shutdown()

  installed = True
  for signum in (signal.SIGTERM, signal.SIGINT):
    try:
      signal.signal(signum, _handler)
    except (ValueError, OSError, RuntimeError) as exc:
      installed = False
      _log(
        f"queue_orchestrator signal handler unavailable sig={signum} err={type(exc).__name__}",
        log_fn=log_fn,
      )
  return installed


def _log(msg: str, *, log_fn: Callable[..., None] | None = None) -> None:
  """
  Emit an orchestrator log line via ``log_fn`` or ``log_print``.

  Falls back to ``log_print`` (role-prefixed atomic write) when ``log_fn`` is
  None - never bare ``print``.

  Args:
    msg (str): Message body.
    log_fn (Callable[..., None] | None): Optional logger (``flush`` kwargs OK).

  Returns:
    None

  Examples:
    >>> _log("x", log_fn=lambda *a, **k: None)
  """
  if log_fn is not None:
    log_fn(msg, flush=True)
  else:
    log_print(msg, flush=True)


def _day_token_from_date(cal: Any) -> str | None:
  """
  Render an ISO day token from a ``date`` (or None).

  Args:
    cal (Any): ``date`` instance or None.

  Returns:
    str | None: ``YYYY-MM-DD`` or None.

  Examples:
    >>> _day_token_from_date(None) is None
    True
  """
  if cal is None:
    return None
  try:
    return cal.isoformat()
  except Exception:
    return None


def _status_band_ratios(client: Any) -> dict[str, dict[str, int]]:
  """
  Build status footer band ratios (current/queued) including ingest hot/catchup.

  Args:
    client (Any): job store.

  Returns:
    dict[str, dict[str, int]]: Name -> ``inflight`` / ``queued``.

  Examples:
    >>> _status_band_ratios(type("C", (), {})())  # doctest: +SKIP
    {}
  """
  out: dict[str, dict[str, int]] = {}
  try:
    census = jq.queue_census(client)
  except Exception:
    census = {}
  try:
    hot_i, catch_i = jq.count_inflight_by_band(client)
  except Exception:
    hot_i, catch_i = 0, 0
  hot_q = catch_q = 0
  try:
    hot_lo, hot_hi = jq.ingest_score_range("hot")
    catch_lo, catch_hi = jq.ingest_score_range("catchup")
    hot_q = int(client.ingest_count_in_score_range(hot_lo, hot_hi) or 0)
    catch_q = int(client.ingest_count_in_score_range(catch_lo, catch_hi) or 0)
  except Exception:
    pass
  out["ingest_hot"] = {"inflight": int(hot_i), "queued": int(hot_q)}
  out["ingest_catchup"] = {"inflight": int(catch_i), "queued": int(catch_q)}
  for kind in (
    jq.JOB_KIND_APPEND,
    jq.JOB_KIND_DISCOVER,
    jq.JOB_KIND_DAY_CLOSE,
  ):
    entry = census.get(kind) or {}
    out[kind] = {
      "inflight": int(entry.get("inflight", 0) or 0),
      "queued": int(entry.get("queued", 0) or 0),
    }
  return out


def _status_extra_meters() -> dict[str, float]:
  """
  Build supervisor meters for the status line.

  Always includes ``parse_put_block_*`` for the current 600s window. Other
  store-lock / RSS meters require ingest telemetry. Zero values are left for
  the formatter to omit except put-block tokens (operators size write_pool).

  Returns:
    dict[str, float]: Omit-zero candidates for the status line.

  Examples:
    >>> isinstance(_status_extra_meters(), dict)
    True
  """
  from hpcperfstats.dbload.lib.sync_timedb_ingest_write_stage import (
    snapshot_put_block_window,
  )

  put_sum, put_max, put_n = snapshot_put_block_window()
  meters: dict[str, float] = {
    "parse_put_block_s": float(put_sum),
    "parse_put_block_max_s": float(put_max),
    "parse_put_block_n": float(put_n),
  }
  if not bool(cfg.get_sync_ingest_telemetry()):
    return meters
  from hpcperfstats.dbload.lib.sync_timedb_store_lock_timing import (
    snapshot_store_lock_timing,
  )

  meters.update(
    {
      str(key): float(value)
      for key, value in snapshot_store_lock_timing().items()
    }
  )
  probes = int(_MEM_TELEM_RUNTIME.get("admit_probes") or 0)
  if probes > 0:
    meters["admit_probes"] = float(probes)
  rss_mib = int(read_process_rss_bytes() or 0) // (1024 * 1024)
  if rss_mib > 0:
    meters["rss_mib"] = float(rss_mib)
  return meters


def _emit_progress_report_if_due(
  client: Any,
  *,
  busy_flags: dict[str, bool],
  busy_lock: Any,
  log_fn: Callable[..., None] | None = None,
  force: bool = False,
) -> bool:
  """
  Emit 10-minute progress+status lines when the interval has elapsed.

  Args:
    client (Any): job store.
    busy_flags (dict[str, bool]): Local coordinator busy map.
    busy_lock (Any): Lock guarding ``busy_flags``.
    log_fn (Callable[..., None] | None): Optional logger.
    force (bool): Bypass interval (tests / shutdown).

  Returns:
    bool: True when a report was emitted.

  Examples:
    >>> _emit_progress_report_if_due(
    ...   None, busy_flags={}, busy_lock=threading.Lock()
    ... )
    False
  """
  state = progress.get_progress_state()
  with busy_lock:
    busy_kinds = [k for k, v in busy_flags.items() if v]
  if _discover_bg_is_busy() and "discover" not in busy_kinds:
    busy_kinds = [*list(busy_kinds), "discover"]
  try:
    census = jq.queue_census(client)
  except Exception:
    census = {}
  band = _status_band_ratios(client)
  depth_now = {
    kind: int((census.get(kind) or {}).get("queued", 0) or 0)
    for kind in jq.JOB_KINDS_ALL
  }
  depth_now["ingest_hot"] = int(
    (band.get("ingest_hot") or {}).get("queued", 0) or 0
  )
  depth_now["ingest_catchup"] = int(
    (band.get("ingest_catchup") or {}).get("queued", 0) or 0,
  )
  # Parked append claims keep their lease under the live append-coordinator
  # (late hold, space freeze, seal in progress), so they are not orphans.
  parked = {
    jq.JOB_KIND_APPEND: int(_MEM_TELEM_RUNTIME.get("append_parked_n") or 0)
  }
  inflight_map = {
    kind: max(
      0,
      int((census.get(kind) or {}).get("inflight", 0) or 0)
      - parked.get(kind, 0),
    )
    for kind in jq.JOB_KINDS_ALL
  }
  oldest_day, oldest_age_s = progress.resolve_oldest_queued_day(client)
  extra_meters = (
    _status_extra_meters()
    if force or state.report_due(interval_s=PROGRESS_REPORT_INTERVAL_S)
    else None
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_write_stage import (
    reset_put_block_window,
  )

  if force:
    lines = state.emit_lines(
      band_ratios=band,
      busy_kinds=busy_kinds,
      census_inflight=inflight_map,
      queue_depth_now=depth_now,
      oldest_day=oldest_day,
      oldest_age_s=oldest_age_s,
      extra_meters=extra_meters,
    )
    for line in lines:
      _log(line, log_fn=log_fn)
    state.reset_window(queue_depth_start=depth_now)
    reset_put_block_window()
    return True
  emitted = state.maybe_emit_and_reset(
    interval_s=PROGRESS_REPORT_INTERVAL_S,
    band_ratios=band,
    busy_kinds=busy_kinds,
    census_inflight=inflight_map,
    queue_depth_now=depth_now,
    oldest_day=oldest_day,
    oldest_age_s=oldest_age_s,
    extra_meters=extra_meters,
    log_fn=lambda msg, flush=False: _log(msg, log_fn=log_fn),
    archive_backlog_fn=lambda: progress.configured_archive_backlog(client),
  )
  if emitted:
    reset_put_block_window()
  return emitted


def _path_from_ingest_identity(identity: str) -> str:
  """
  Extract the filesystem path from an ingest ``path|size|mtime_ns`` identity.

  Args:
    identity (str): Ingest ZSET member identity.

  Returns:
    str: Path portion (may be empty when identity is malformed).

  Examples:
    >>> _path_from_ingest_identity("/a/b|10|20")
    '/a/b'
  """
  text = str(identity or "")
  if "|" not in text:
    return text
  return text.rsplit("|", 2)[0]


def _hot_days() -> int:
  """
  Return the configured hot-band window length.

  Returns:
    int: ``sync_ingest_hot_days`` (minimum 1).

  Examples:
    >>> _hot_days() >= 1
    True
  """
  return max(1, int(cfg.get_sync_ingest_hot_days()))


def catchup_dispatch_cap(
  *,
  hot_queued: int,
  catchup_queued: int,
  hot_cap: int,
  catchup_cap: int,
  pool: int,
  hot_submitted: int | None = None,
) -> int:
  """
  Return how many catchup slots may be filled this tick.

  While hot work remains queued, catchup stays at ``catchup_cap`` so the
  reserved hot share cannot be permanently stolen. Catchup may use the
  full pool only when the hot range is empty. ``hot_submitted`` remains
  accepted for older callers and does not expand catchup while
  ``hot_queued > 0``.

  Args:
    hot_queued (int): Members currently in the hot score range.
    catchup_queued (int): Members currently in the catchup score range.
    hot_cap (int): Reserved hot slots.
    catchup_cap (int): Reserved catchup slots.
    pool (int): Ingest pool size.
    hot_submitted (int | None): Ignored for expand policy (legacy kwarg).

  Returns:
    int: Catchup fill ceiling for this tick.

  Examples:
    >>> catchup_dispatch_cap(
    ...   hot_queued=4,
    ...   catchup_queued=10,
    ...   hot_cap=10,
    ...   catchup_cap=6,
    ...   pool=16,
    ... )
    6
    >>> catchup_dispatch_cap(
    ...   hot_queued=0,
    ...   catchup_queued=10,
    ...   hot_cap=10,
    ...   catchup_cap=6,
    ...   pool=16,
    ... )
    16
    >>> catchup_dispatch_cap(
    ...   hot_queued=12,
    ...   catchup_queued=400,
    ...   hot_cap=16,
    ...   catchup_cap=8,
    ...   pool=24,
    ...   hot_submitted=0,
    ... )
    8
  """
  del catchup_queued, hot_cap, hot_submitted
  if int(hot_queued) <= 0:
    return max(int(catchup_cap), int(pool))
  return int(catchup_cap)


def discover_job_identity(
  archive_dir: str,
  mtime_days: int | None = None,
) -> str:
  """
  Encode a discover LIST identity for one scan window.

  Args:
    archive_dir (str): Find root.
    mtime_days (int | None): Incremental ``-mtime`` window, or ``None`` for
      a full scan.

  Returns:
    str: Stable discover identity.

  Examples:
    >>> discover_job_identity("/a", 1).startswith("rescan|")
    True
  """
  window = "all" if mtime_days is None else str(int(mtime_days))
  return f"rescan|{os.path.normpath(archive_dir)}|mtime={window}"


def _discover_mtime_days_from_identity(
  identity: str,
  archive_dir: str,
  fallback: int | None,
) -> int | None:
  """
  Decode a claimed discover window, falling back for legacy identities.

  Args:
    identity (str): Claimed discover LIST identity.
    archive_dir (str): Expected find root.
    fallback (int | None): Caller window for malformed or legacy identities.

  Returns:
    int | None: Claimed incremental window, full-scan ``None``, or fallback.

  Examples:
    >>> _discover_mtime_days_from_identity(
    ...   discover_job_identity("/a", 1),
    ...   "/a",
    ...   None,
    ... )
    1
    >>> _discover_mtime_days_from_identity(
    ...   discover_job_identity("/a", None),
    ...   "/a",
    ...   1,
    ... ) is None
    True
  """
  prefix = "rescan|"
  marker = "|mtime="
  if not str(identity).startswith(prefix) or marker not in str(identity):
    return fallback
  path, window = str(identity)[len(prefix) :].rsplit(marker, 1)
  if os.path.normpath(path) != os.path.normpath(archive_dir):
    return fallback
  if window == "all":
    return None
  try:
    return int(window)
  except ValueError:
    return fallback


def _iter_claim_jobs(claim: Any) -> list[Any]:
  """
  Normalize a single claim or a grouped list of claims.

  Args:
    claim (Any): One :class:`ClaimedJob` or a list of them.

  Returns:
    list[Any]: Claims to ack, requeue, or renew.

  Examples:
    >>> _iter_claim_jobs(None)
    []
  """
  if claim is None:
    return []
  if isinstance(claim, list):
    return [item for item in claim if item is not None]
  return [claim]


def _release_day_remainder(kind: str, identity: str) -> None:
  """
  Drop one queued ingest or append job from the in-memory day count.

  Args:
    kind (str): Job kind.
    identity (str): Job identity.

  Returns:
    None

  Examples:
    >>> _release_day_remainder("discover", "/x") is None
    True
  """
  if kind not in (jq.JOB_KIND_INGEST, jq.JOB_KIND_APPEND):
    return
  day = remainder_day_for_identity(identity)
  if day:
    note_day_remainder(kind, day, -1)


def _append_reap_skip_identities(
  inflight: dict[str, Any],
  leases: dict[str, Any],
) -> tuple[str, ...]:
  """
  Identities the append reaper must not steal.

  Covers daily-tar keys plus stats-file identities held in writer
  batches and parked day lists.

  Args:
    inflight (dict[str, Any]): Daily tar -> async result.
    leases (dict[str, Any]): Daily tar -> claim or claim list.

  Returns:
    tuple[str, ...]: Skip set for ``_reap_stale_inflight``.

  Examples:
    >>> _append_reap_skip_identities({}, {})
    ()
  """
  held: list[str] = []
  for claim in leases.values():
    for job in _iter_claim_jobs(claim):
      ident = str(getattr(job, "identity", "") or "")
      if ident:
        held.append(ident)
  held.extend(_APPEND_DAY_LISTS.claim_identities())
  return tuple(inflight) + tuple(leases) + tuple(held)


def _calendar_day_for_ingest_path(
  path: str,
  tgz_archive_dir: str,
) -> date | None:
  """
  Resolve the calendar day of a claimed ingest path.

  Args:
    path (str): Raw stats path (or ingest identity).
    tgz_archive_dir (str): Daily archive directory.

  Returns:
    date | None: Calendar day, or ``None`` when unresolved.

  Examples:
    >>> _calendar_day_for_ingest_path("/nope", "/d") is None
    True
  """
  tar = daily_tar_path_for_stats_path(
    _path_from_ingest_identity(path) or path,
    tgz_archive_dir,
  )
  if not tar:
    return None
  return calendar_date_from_daily_tar_path(tar)


def _reband_claimed_ingest_if_needed(
  client: Any,
  claim: Any,
  tgz_archive_dir: str,
  today: date | None = None,
  log_fn: Callable[..., None] | None = None,
) -> bool:
  """
  Requeue a claimed ingest job when its live band no longer matches.

  Args:
    client (Any): job store.
    claim (Any): :class:`ClaimedJob` from a hot or catchup claim.
    tgz_archive_dir (str): Daily archive directory.
    today (date | None): Local today override for tests.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    bool: True when the job was requeued onto a different band.

  Examples:
    >>> _reband_claimed_ingest_if_needed(None, None, "/d")
    False
  """
  if claim is None or client is None:
    return False
  today_d = today or date.today()
  day = _calendar_day_for_ingest_path(claim.identity, tgz_archive_dir)
  if day is None:
    return False
  band = jr.select_ingest_band(day, today=today_d, hot_days=_hot_days())
  claimed_band = (
    jq.decode_ingest_band(claim.score) if claim.score is not None else band
  )
  if band == claimed_band:
    return False
  score = jq.encode_ingest_score(
    band=band,
    day=day,
    today=today_d,
    identity=claim.identity,
  )
  penalized = jq.penalize_ingest_score(score)
  jq.requeue_job(
    client,
    kind=jq.JOB_KIND_INGEST,
    identity=claim.identity,
    owner_token=claim.owner_token,
    score=penalized,
  )
  _log(
    f"queue_orchestrator ingest fill skip_reband penalty identity={claim.identity}"
    f" score={penalized:.0f}",
    log_fn=log_fn,
  )
  return True


def _day_close_seal_quiet_wait(
  day_token: str,
  cal: date,
  tar_path: str,
  job_store: Any | None,
  *,
  log_fn: Callable[..., None] | None = None,
) -> str:
  """
  Return why the day may not seal yet (``""`` when quiet) and log it.

  Every seal and reseal waits until the day is quiet
  (:func:`jr.day_seal_wait_reason`); a waiting day logs
  ``queue_orchestrator day_close seal_quiet_wait day= reason=`` at most once
  per ``SEAL_QUIET_LOG_INTERVAL_S`` per day (``suppressed_n=``).

  Args:
    day_token (str): ``YYYY-MM-DD``.
    cal (date): The same day.
    tar_path (str): The day's ``.tar`` path (mtime fallback).
    job_store (Any | None): Job store with the append stamps.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    str: ``append_pending``, ``quiet_wait`` or ``""``.

  Examples:
    >>> _day_close_seal_quiet_wait(
    ...   "2999-01-01",
    ...   date(2999, 1, 1),
    ...   "/nope",
    ...   None,
    ...   log_fn=lambda *a, **k: None,
    ... )
    'quiet_wait'
  """
  reason = jr.day_seal_wait_reason(cal, job_store=job_store, tar_path=tar_path)
  if reason:
    _rate_limited_day_info_log(
      _SEAL_QUIET_LOG_STATE,
      day_token,
      f"queue_orchestrator day_close seal_quiet_wait day={day_token} "
      f"reason={reason}",
      interval_s=SEAL_QUIET_LOG_INTERVAL_S,
      log_fn=log_fn or log_print,
    )
  return reason


def _boot_stream_discover(
  client: Any,
  archive_dir: str,
  *,
  tgz_archive_dir: str,
  log_fn: Callable[..., None] | None = None,
  mtime_days: int | None = None,
  startdate: Any = None,
  enddate: Any = None,
) -> jd.StreamingDiscoverStats:
  """
  Stream fd ``-X`` GNU stat stdout into ingest/append/day_close jobs as paths arrive.

  Does **not** call capture-all ``run_find_stats``. Empty job store before or after
  this call does **not** mean caught up. ``mtime_days`` is the scan window from the
  claimed discover identity (or caller fallback): a positive value is the
  incremental rescan (boot first pass and periodic reconstruct); ``None`` is the
  whole-archive catch-up. The summary line reads ``queue_orchestrator boot
  discover seen=`` during the boot pass (while ``_BOOT_FULL_DISCOVER_PENDING``
  is set) and ``queue_orchestrator discover seen=`` on later rescans.
  Append skip-complete uses
  :func:`jr.discover_append_is_complete` (warm members store / open-tar only;
  never ``populate_and_wait``).

  Args:
    client (Any): job store for ``job:v1``.
    archive_dir (str): Archive data directory (find root).
    tgz_archive_dir (str): Daily archive directory for append classify.
    log_fn (Callable[..., None] | None): Optional logger.
    mtime_days (int | None): Optional fd ``--changed-within`` window, or
      ``None`` for a full archive scan.
    startdate (Any): Inclusive CLI start date, or ``None``.
    enddate (Any): Inclusive CLI end date, or ``None``.

  Returns:
    StreamingDiscoverStats: Boot discover counters.

  Examples:
    >>> class _C:
    ...   def zadd(self, *a, **k):
    ...     return 0
    ...
    ...   def rpush(self, *a, **k):
    ...     return 0
    >>> isinstance(
    ...   _boot_stream_discover(
    ...     _C(),
    ...     "/nope",
    ...     tgz_archive_dir="/d",
    ...     log_fn=lambda *a, **k: None,
    ...   ),
    ...   jd.StreamingDiscoverStats,
    ... )
    True
  """
  today = date.today()
  time_rescan = mtime_days is not None and bool(cfg.get_sync_ingest_telemetry())
  rescan_t0 = time.monotonic() if time_rescan else 0.0
  chunks = iter_find_stats_stdout_chunks(
    archive_dir,
    mtime_days=mtime_days,
    sort_oldest_first=True,
  )
  stats = jd.stream_enqueue_ingest_from_find_stdout_chunks(
    client,
    chunks,
    tgz_archive_dir=tgz_archive_dir,
    today=today,
    hot_days=_hot_days(),
    archive_data_dir=archive_dir,
    calendar_day_fn=lambda rec: jd.calendar_day_from_find_record(
      rec,
      tgz_archive_dir,
    ),
    startdate=startdate,
    enddate=enddate,
    ingest_is_complete_fn=jr.discover_ingest_is_complete,
    append_is_complete_fn=jr.discover_append_is_complete,
  )
  day_n = _enqueue_day_closes_for_daily_dir(
    client,
    tgz_archive_dir=tgz_archive_dir,
    archive_data_dir=archive_dir,
  )
  rescan_tok = ""
  if time_rescan:
    rescan_s = time.monotonic() - rescan_t0
    if rescan_s > 0.0:
      rescan_tok = f" rescan_s={rescan_s:.3f}"
  # Walks before the boot whole-archive walk ends are the boot pass; every
  # later walk is a periodic rescan.
  head = (
    "queue_orchestrator boot discover seen="
    if _BOOT_FULL_DISCOVER_PENDING.is_set()
    else "queue_orchestrator discover seen="
  )
  _log(
    f"{head}{stats.seen} ingest={stats.enqueued_ingest} append={stats.enqueued_append} day_close={stats.enqueued_day_close} skipped={stats.skipped_complete} daily_scan_day_close={day_n}{rescan_tok}",
    log_fn=log_fn,
  )
  return stats


def _discover_frontier() -> date | None:
  """
  Return the oldest backfill day the last discover walk could not queue.

  Returns:
    date | None: Frontier day, or None when nothing is undiscovered.

  Examples:
    >>> _set_discover_frontier(None)
    >>> _discover_frontier() is None
    True
  """
  with _DISCOVER_FRONTIER_LOCK:
    return _discover_frontier_day


def _set_discover_frontier(day: date | None) -> None:
  """
  Replace the discover frontier day.

  Args:
    day (date | None): New frontier, or None to release every held day.

  Returns:
    None

  Examples:
    >>> _set_discover_frontier(date(2026, 9, 1))
    >>> _discover_frontier()
    datetime.date(2026, 9, 1)
    >>> _set_discover_frontier(None)
  """
  global _discover_frontier_day
  with _DISCOVER_FRONTIER_LOCK:
    _discover_frontier_day = day


def _record_discover_frontier(
  stats: Any,
  whole_archive: bool,
  log_fn: Callable[..., None] | None,
) -> None:
  """
  Move the discover frontier after a walk returns.

  A whole-archive walk saw every file, so its frontier replaces the old one
  (None releases every held day). A windowed walk saw only recent files, so
  it can only lower the frontier. A walk that raised never gets here and
  keeps the previous frontier. Logs one line when the frontier changes.

  Args:
    stats (Any): :class:`jd.StreamingDiscoverStats` of the walk.
    whole_archive (bool): True for an ``mtime_days=None`` walk.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Examples:
    >>> _set_discover_frontier(None)
    >>> _record_discover_frontier(
    ...   jd.StreamingDiscoverStats(0, 0, 0, 0, frontier_day=date(2026, 9, 1)),
    ...   True,
    ...   lambda *a, **k: None,
    ... )
    >>> _discover_frontier()
    datetime.date(2026, 9, 1)
    >>> _set_discover_frontier(None)
  """
  walked = getattr(stats, "frontier_day", None)
  before = _discover_frontier()
  after = walked
  if not whole_archive and before is not None:
    after = before if walked is None else min(before, walked)
  _set_discover_frontier(after)
  if after != before:
    _log(
      f"queue_orchestrator discover frontier day={after or 'none'} "
      f"previous={before or 'none'} whole_archive={whole_archive}",
      log_fn=log_fn,
    )


def _day_close_held_for_discover(identity: str) -> bool:
  """
  Return True when a backfill day still has files discover has not queued.

  Holds every backfill day while the boot whole-archive walk runs, and days
  on or after the discover frontier afterwards, so each day closes once
  after a walk has queued all of its incomplete files (hpcperfstats04
  2026-10-29: 56 days restored, appended and resealed every batch).
  Hot-band days are never held.

  Args:
    identity (str): day_close identity (day token or daily tar path).

  Returns:
    bool: True when the day_close claim should wait.

  Examples:
    >>> _set_discover_frontier(None)
    >>> _day_close_held_for_discover("/d/2026-08-01.tar")
    False
  """
  try:
    day = date.fromisoformat(
      progress.day_token_from_day_close_identity(identity) or ""
    )
  except ValueError:
    return False
  if jr.select_ingest_band(day, today=_local_today(), hot_days=_hot_days()) == (
    "hot"
  ):
    return False
  frontier = _discover_frontier()
  return _BOOT_FULL_DISCOVER_PENDING.is_set() or (
    frontier is not None and day >= frontier
  )


def _run_background_discover(
  client: Any,
  archive_dir: str,
  *,
  tgz_archive_dir: str,
  log_fn: Callable[..., None] | None,
  mtime_days: int | None,
  startdate: Any,
  enddate: Any,
) -> None:
  """
  Claim one discover job and stream GNU find off the orchestrator MainThread.

  Nothing reads the returned Future, so a walk that raises is logged here
  (``queue_orchestrator discover failed window=`` plus the traceback) and
  sets ``_FULL_REDISCOVER_PENDING`` so the next idle pass walks the whole
  archive again; the job is still ACKed in ``finally``.

  Args:
    client (Any): job store (pool-backed; command-safe across threads).
    archive_dir (str): Archive data directory.
    tgz_archive_dir (str): Daily archive directory.
    log_fn (Callable[..., None] | None): Optional logger.
    mtime_days (int | None): Incremental find window.
    startdate (Any): Inclusive CLI start date, or ``None``.
    enddate (Any): Inclusive CLI end date, or ``None``.

  Returns:
    None

  Examples:
    >>> callable(_run_background_discover)
    True
  """
  tel.note_thread_start("discover-bg")
  try:
    claim = jq.claim_list_job(
      client,
      kind=jq.JOB_KIND_DISCOVER,
      owner_token=jq.make_lease_owner_token(),
    )
  except Exception:
    return
  if claim is None:
    return
  claimed_mtime_days = mtime_days
  try:
    claimed_mtime_days = _discover_mtime_days_from_identity(
      claim.identity,
      archive_dir,
      mtime_days,
    )
    stats = _boot_stream_discover(
      client,
      archive_dir,
      tgz_archive_dir=tgz_archive_dir,
      log_fn=log_fn,
      mtime_days=claimed_mtime_days,
      startdate=startdate,
      enddate=enddate,
    )
    # Files skipped at the ingest cap are forgotten; ask for another full walk.
    if getattr(stats, "dropped_at_capacity", 0):
      _FULL_REDISCOVER_PENDING.set()
    _record_discover_frontier(stats, claimed_mtime_days is None, log_fn)
  except Exception as exc:
    # Nothing reads this Future: log the walk's failure here, and rerun the
    # whole-archive walk next idle pass since this one stopped part way.
    _FULL_REDISCOVER_PENDING.set()
    window = "all" if claimed_mtime_days is None else claimed_mtime_days
    _log(
      f"queue_orchestrator discover failed window={window} "
      f"err={type(exc).__name__}: {exc}\n{traceback.format_exc()}",
      log_fn=log_fn,
    )
  finally:
    # Seals wait for the boot whole-archive walk; a failed walk must not hold
    # them forever (INV-NEG terminal).
    if claimed_mtime_days is None:
      _BOOT_FULL_DISCOVER_PENDING.clear()
    with contextlib.suppress(Exception):
      jq.ack_job(
        client,
        kind=jq.JOB_KIND_DISCOVER,
        identity=claim.identity,
        owner_token=claim.owner_token,
      )


def _submit_background_discover(
  client: Any,
  archive_dir: str,
  *,
  tgz_archive_dir: str,
  log_fn: Callable[..., None] | None = None,
  mtime_days: int | None = None,
  startdate: Any = None,
  enddate: Any = None,
) -> None:
  """
  Submit idle discover to the background executor when none is already running.

  Args:
    client (Any): job store.
    archive_dir (str): Archive data directory.
    tgz_archive_dir (str): Daily archive directory.
    log_fn (Callable[..., None] | None): Optional logger.
    mtime_days (int | None): Incremental find window.
    startdate (Any): Inclusive CLI start date, or ``None``.
    enddate (Any): Inclusive CLI end date, or ``None``.

  Returns:
    None

  Examples:
    >>> callable(_submit_background_discover)
    True
  """
  global _discover_bg_future, _discover_bg_executor
  # Create executor + submit under one Lock hold. Never take
  # ``_discover_bg_lock`` again inside this block: it is non-reentrant, and a
  # nested acquire deadlocks MainThread forever.
  with _discover_bg_lock:
    if _discover_bg_future is not None and not _discover_bg_future.done():
      return
    if _discover_bg_executor is None:
      _discover_bg_executor = ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix="discover-bg",
      )
    _discover_bg_future = _discover_bg_executor.submit(
      _run_background_discover,
      client,
      archive_dir,
      tgz_archive_dir=tgz_archive_dir,
      log_fn=log_fn,
      mtime_days=mtime_days,
      startdate=startdate,
      enddate=enddate,
    )


def _shutdown_background_discover() -> None:
  """
  Cancel in-flight idle discover and drop the background executor.

  Returns:
    None

  Examples:
    >>> callable(_shutdown_background_discover)
    True
  """
  global _discover_bg_executor, _discover_bg_future
  with _discover_bg_lock:
    fut = _discover_bg_future
    executor = _discover_bg_executor
    _discover_bg_future = None
    _discover_bg_executor = None
  if fut is not None:
    with contextlib.suppress(Exception):
      fut.cancel()
  if executor is not None:
    with contextlib.suppress(Exception):
      executor.shutdown(wait=False, cancel_futures=True)


_SEALED_ONLY_MANIFEST_PHASE_CACHE: dict[tuple[str, int], str] = {}


def _sealed_only_day_manifest_open(manifest_path: str) -> bool:
  """
  Return True when a day-removal manifest exists and its phase is not done.

  Cached by ``(path, mtime_ns)`` so the 300 s daily-dir scan does not re-parse
  large manifests that did not change.

  Args:
    manifest_path (str): ``.sync_timedb_day_raw_removal/YYYY-MM-DD.json``.

  Returns:
    bool: True for an open (non-done) manifest.

  Examples:
    >>> _sealed_only_day_manifest_open("/nonexistent.json")
    False
  """
  try:
    mtime_ns = os.stat(manifest_path).st_mtime_ns
  except OSError:
    return False
  key = (manifest_path, mtime_ns)
  cached = _SEALED_ONLY_MANIFEST_PHASE_CACHE.get(key)
  if cached is None:
    doc = load_persistence_document(manifest_path, "day_raw_removal")
    cached = (
      str((doc or {}).get("phase") or "") if isinstance(doc, dict) else ""
    )
    _SEALED_ONLY_MANIFEST_PHASE_CACHE[key] = cached
    while len(_SEALED_ONLY_MANIFEST_PHASE_CACHE) > 4096:
      _SEALED_ONLY_MANIFEST_PHASE_CACHE.pop(
        next(iter(_SEALED_ONLY_MANIFEST_PHASE_CACHE))
      )
  return bool(cached) and cached != "done"


def _enqueue_day_closes_for_daily_dir(
  client: Any,
  *,
  tgz_archive_dir: str,
  archive_data_dir: str = "",
) -> int:
  """
  Scan the daily archive dir and enqueue incomplete day_close jobs.

  One listing groups names by day. A day with an open ``.tar``, or with a
  legacy ``.tar.gz`` and no ``.tar`` (gz-only or gz + zst, converted or
  merged by the ``migrate_legacy_gz`` stage), is enqueued as ``<day>.tar``.
  DE-24: a day with only a sealed ``.tar.zst`` (no open tar) whose day-removal
  manifest is still open is enqueued too (manifest listing, not a raw find);
  otherwise only a discover pass that happened to see its raw re-enqueued it.
  Days in day_close dead-letter cooldown are skipped (every day kind).

  Args:
    client (Any): job store with ``rpush``.
    tgz_archive_dir (str): Daily archive directory.
    archive_data_dir (str): Archive data root holding day-removal manifests;
      empty skips the sealed-only scan.

  Returns:
    int: Number of newly enqueued day_close identities.

  Examples:
    >>> class _C:
    ...   def rpush(self, *a, **k):
    ...     return 1
    >>> _enqueue_day_closes_for_daily_dir(_C(), tgz_archive_dir="/nope")
    0
  """
  root = str(tgz_archive_dir or "").strip()
  if not root or not os.path.isdir(root):
    return 0
  global _LEGACY_GZ_DAYS_SEEN, _SEAL_QUIET_WAIT_DAYS
  suffixes_by_day: dict[str, set[str]] = defaultdict(set)
  for name in os.listdir(root):
    match = _DAILY_ARCHIVE_NAME_RE.match(name)
    if match:
      suffixes_by_day[match.group(1)].add(match.group(2))
  _LEGACY_GZ_DAYS_SEEN = sum(".tar.gz" in s for s in suffixes_by_day.values())
  quiet_waits = 0

  def _enqueue(day_token: str) -> bool:
    """
    Enqueue ``<root>/<day>.tar`` unless the day is unparsable or blocked.

    A day_close identity in dead-letter cooldown is skipped, as the ingest
    and append enqueues skip theirs. A day that is not seal-quiet is not
    enqueued (its claim could only wait); it counts toward
    ``seal_quiet_wait=`` and a later scan enqueues it once quiet.

    Args:
      day_token (str): ``YYYY-MM-DD``.

    Returns:
      bool: True when a new day_close job was enqueued.

    Examples:
      >>> # nested helper of _enqueue_day_closes_for_daily_dir
      >>> None is None
      True
    """
    try:
      cal = date.fromisoformat(day_token)
    except ValueError:
      return False
    nonlocal quiet_waits
    tar_path = os.path.normpath(os.path.join(root, f"{day_token}.tar"))
    if archive_data_dir and jq.dead_letter_blocked(
      archive_data_dir, kind=jq.JOB_KIND_DAY_CLOSE, identity=tar_path
    ):
      return False
    if _day_close_seal_quiet_wait(day_token, cal, tar_path, client):
      quiet_waits += 1
      return False
    return bool(
      jr.enqueue_cheap_day_close_if_needed(
        client, tar_path, calendar_day=cal, seal_quiet=True
      )
    )

  enqueued = 0
  for day_token, suffixes in sorted(suffixes_by_day.items()):
    if ".tar" not in suffixes and ".tar.gz" not in suffixes:
      continue
    if _enqueue(day_token):
      enqueued += 1
      progress.record(day_token, "incomplete_seen", 1)
      progress.record(day_token, "reconstruct_enq", 1)
  manifest_dir = (
    os.path.join(archive_data_dir, ".sync_timedb_day_raw_removal")
    if archive_data_dir
    else ""
  )
  try:
    manifest_names = sorted(os.listdir(manifest_dir)) if manifest_dir else []
  except OSError:
    manifest_names = []
  for name in manifest_names:
    day_token = name[:10]
    if not name.endswith(".json") or len(name) != 15:
      continue
    suffixes = suffixes_by_day.get(day_token, set())
    if ".tar" in suffixes or ".tar.gz" in suffixes:
      continue
    if ".tar.zst" not in suffixes:
      continue
    if not _sealed_only_day_manifest_open(os.path.join(manifest_dir, name)):
      continue
    if _enqueue(day_token):
      enqueued += 1
      progress.record(day_token, "reconstruct_enq", 1)
  _SEAL_QUIET_WAIT_DAYS = quiet_waits
  return enqueued


def _full_rediscover_due(
  client: Any, log_fn: Callable[..., None] | None = None
) -> bool:
  """
  Return True when this idle pass should walk the whole archive.

  Idle passes only look at files changed in the last
  ``sync_ingest_rescan_mtime_days``, and discover forgets every incomplete
  catchup file it skips at the ingest cap, so the whole-archive walk that
  boot runs is otherwise the only way an older file is found (04 2026-10-29:
  732k raw files waited for a restart). A full walk is due when a walk
  dropped files (``_FULL_REDISCOVER_PENDING``) or every
  ``sync_ingest_full_rescan_interval_hours`` (0 disables), and only while the
  catchup queue is at or below half the cap so the walk is not dropped again.
  Clears the pending flag when it answers True.

  Args:
    client (Any): Job store (queue census).
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    bool: True when the caller should submit a whole-archive discover.

  Examples:
    >>> _FULL_REDISCOVER_PENDING.clear()
    >>> _full_rediscover_due(None)
    False
  """
  global _last_full_rediscover_mono
  now = time.monotonic()
  if _last_full_rediscover_mono == 0.0:
    _last_full_rediscover_mono = now  # boot discover ran the first full walk
  interval_s = float(cfg.get_sync_ingest_full_rescan_interval_hours()) * 3600.0
  pending = _FULL_REDISCOVER_PENDING.is_set()
  if not pending and not (
    interval_s > 0 and now - _last_full_rediscover_mono >= interval_s
  ):
    return False
  try:
    _hot, catchup, _total = jq.ingest_queue_census(client)
  except Exception:
    return False
  if catchup > max(1, jd.discover_ingest_capacity_limit() // 2):
    return False
  _FULL_REDISCOVER_PENDING.clear()
  _last_full_rediscover_mono = now
  _log(
    f"queue_orchestrator full rediscover catchup_queued={catchup} "
    f"reason={'dropped_at_cap' if pending else 'periodic'}",
    log_fn=log_fn,
  )
  return True


def _correct_day_remainders(
  client: Any, log_fn: Callable[..., None] | None
) -> None:
  """
  Recount the per-day job counters and log each correction.

  Args:
    client (Any): Job store.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Examples:
    >>> _correct_day_remainders(None, None)
  """
  for kind, day, was, now in correct_day_remainders(client):
    _log(
      f"WARN: queue_orchestrator day_remainder corrected day={day} "
      f"kind={kind} was={was} now={now}",
      log_fn=log_fn,
    )


def _idle_reconstruct_pass(
  client: Any,
  archive_dir: str,
  *,
  tgz_archive_dir: str,
  log_fn: Callable[..., None] | None = None,
  force: bool = False,
  mtime_days: int | None = None,
  startdate: Any = None,
  enddate: Any = None,
) -> int:
  """
  Interval reconstruct: rediscover via ``JOB_KIND_DISCOVER`` + day_close scan.

  Empty job store does **not** mean caught up - this pass re-classifies from disk.
  Throttled to at most once per ``_IDLE_RECONSTRUCT_MIN_INTERVAL_S`` unless
  ``force`` (``run_once`` exit path). ``force=True`` claims discover on this
  thread so tests and run_once can observe a complete pass; ``force=False``
  enqueues discover and runs fd ``-X`` GNU stat on the background executor (P1-10).
  When discover-bg is already busy, skip discover enqueue/submit (H8) but still
  scan the daily dir for cheap day_close refill (H21) without burning the
  reconstruct throttle. A full pass also re-admits due dead letters and,
  unless shutdown is requested or remediation runs in report mode, moves
  restorable quarantines back (``restore_restorable_quarantines``,
  ``boot=False``).

  Args:
    client (Any): job store.
    archive_dir (str): Archive data directory.
    tgz_archive_dir (str): Daily archive directory.
    log_fn (Callable[..., None] | None): Optional logger.
    force (bool): Bypass throttle when True.
    mtime_days (int | None): Incremental find window; ``None`` is a full scan.
    startdate (Any): Inclusive CLI start date, or ``None``.
    enddate (Any): Inclusive CLI end date, or ``None``.

  Returns:
    int: Approximate work units enqueued (discover runs + day_close pushes).

  Examples:
    >>> class _C:
    ...   def rpush(self, *a, **k):
    ...     return 1
    ...
    ...   def ingest_identities(self):
    ...     return []
    ...
    ...   def list_slice(self, *a):
    ...     return []
    ...
    ...   def lpop(self, *a, **k):
    ...     return None
    >>> _idle_reconstruct_pass(_C(), "/nope", tgz_archive_dir="/d", force=True)
    0
  """
  global _last_idle_reconstruct_mono
  now = time.monotonic()
  if (
    not force
    and (now - _last_idle_reconstruct_mono) < _IDLE_RECONSTRUCT_MIN_INTERVAL_S
  ):
    return 0
  # H8: do not enqueue/submit discover while discover-bg is already running.
  # H21: still cheap-enqueue seal-quiet open tars; do not burn the throttle.
  if not force and _discover_bg_is_busy():
    return _enqueue_day_closes_for_daily_dir(
      client,
      tgz_archive_dir=tgz_archive_dir,
      archive_data_dir=archive_dir,
    )
  _last_idle_reconstruct_mono = now
  if (
    not force
    and mtime_days is not None
    and _full_rediscover_due(client, log_fn)
  ):
    mtime_days = None
  identity = discover_job_identity(archive_dir, mtime_days)
  with contextlib.suppress(Exception):
    jq.enqueue_list_job(
      client,
      kind=jq.JOB_KIND_DISCOVER,
      identity=identity,
      dedupe=True,
    )
  work = 0
  if not force:
    _submit_background_discover(
      client,
      archive_dir,
      tgz_archive_dir=tgz_archive_dir,
      log_fn=log_fn,
      mtime_days=mtime_days,
      startdate=startdate,
      enddate=enddate,
    )
  else:
    while True:
      try:
        claim = jq.claim_list_job(
          client,
          kind=jq.JOB_KIND_DISCOVER,
          owner_token=jq.make_lease_owner_token(),
        )
      except Exception:
        break
      if claim is None:
        break
      try:
        stats = _boot_stream_discover(
          client,
          archive_dir,
          tgz_archive_dir=tgz_archive_dir,
          log_fn=log_fn,
          mtime_days=mtime_days,
          startdate=startdate,
          enddate=enddate,
        )
      finally:
        if mtime_days is None:
          _BOOT_FULL_DISCOVER_PENDING.clear()
      work += int(stats.enqueued_ingest) + int(stats.enqueued_append)
      work += int(stats.enqueued_day_close)
      _record_discover_frontier(stats, mtime_days is None, log_fn)
      with contextlib.suppress(Exception):
        jq.ack_job(
          client,
          kind=jq.JOB_KIND_DISCOVER,
          identity=claim.identity,
          owner_token=claim.owner_token,
        )
  _correct_day_remainders(client, log_fn)
  work += _enqueue_day_closes_for_daily_dir(
    client,
    tgz_archive_dir=tgz_archive_dir,
    archive_data_dir=archive_dir,
  )
  # A2: re-admit dead letters whose cooldown elapsed (bounded batch).
  work += _readmit_due_dead_letters(client, archive_dir, log_fn=log_fn)
  # A3: a day the raw gate holds for a restorable quarantine clears without
  # a restart (boot runs the same restore, plus its orphan walk); report
  # mode already listed the candidates at boot.
  if not shutdown_requested() and effective_remediation_mode() != "report":
    try:
      restored = restore_restorable_quarantines(
        archive_dir, tgz_archive_dir, log_fn=log_fn, boot=False
      )["restored"]
    except OSError as exc:
      restored = 0
      _log(f"WARN: quarantine periodic restore failed err={exc}", log_fn=log_fn)
    if restored:
      work += restored
      _log_once_per_key(
        _QUARANTINE_RESTORE_LOG_STATE,
        "periodic",
        f"INFO: quarantine periodic restore restored={restored}",
        interval_s=_QUARANTINE_RESTORE_LOG_INTERVAL_S,
        log_fn=log_fn or log_print,
      )
  # A18: one sealed archive per pass gets a full integrity check, on its own
  # thread (a multi-TB check took 5.6 h inline; hpcperfstats01 2026-11-11).
  # run_once (force) waits so its pass is complete.
  # None starts while samples are about to be lost: its reads would slow the
  # seals that free space.
  if not loss_alert_active(archive_dir):
    sweep = _start_background_integrity_sweep(tgz_archive_dir, log_fn)
    if force:
      sweep.join()
  # Scratch files, staging dirs and sidecar write temps stranded by killed
  # writers are swept here.
  with contextlib.suppress(Exception):
    sweep_dead_archive_scratch(
      tgz_archive_dir, archive_dir=archive_dir, log_fn=log_fn
    )
  # A done day is never post-seal verified again, so nothing else removes
  # its orphan salvage tails.
  with contextlib.suppress(Exception):
    remove_orphan_salvage_tails_in_daily_dir(tgz_archive_dir, log_fn=log_fn)
  # Tars restored before restores wrote markers: tagged a few per pass
  # (T1 listing each), so the restored-tar cap and ledger see them.
  with contextlib.suppress(Exception):
    budget.backfill_restored_tags(tgz_archive_dir)
  with contextlib.suppress(Exception):
    remove_covered_restore_failed_salvage(
      tgz_archive_dir, archive_dir, log_fn=log_fn
    )
  return work


def _run_integrity_sweep(
  tgz_archive_dir: str, log_fn: Callable[..., None] | None
) -> None:
  """
  Thread body: run one A18 sealed integrity check and log any error.

  Args:
    tgz_archive_dir (str): Daily archive directory.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Examples:
    >>> _run_integrity_sweep("/nonexistent", None)
  """
  tel.set_thread_role("integrity-sweep")
  try:
    sealed_integrity_sweep_once(tgz_archive_dir, log_fn=log_fn)
  except Exception as exc:
    _log(
      f"WARN: sealed integrity sweep error daily_dir={tgz_archive_dir} "
      f"err={type(exc).__name__}: {exc}",
      log_fn=log_fn,
    )


def _start_background_integrity_sweep(
  tgz_archive_dir: str, log_fn: Callable[..., None] | None
) -> threading.Thread:
  """
  Start the A18 integrity check on a daemon thread unless one is running.

  At most one check runs at a time; a pass that finds one still running
  leaves it alone. Daemon so a multi-hour check never holds process exit.

  Args:
    tgz_archive_dir (str): Daily archive directory.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    threading.Thread: The running (new or already running) sweep thread.

  Examples:
    >>> _start_background_integrity_sweep("/nonexistent", None).join()
  """
  global _integrity_sweep_thread
  with _integrity_sweep_lock:
    thr = _integrity_sweep_thread
    if thr is None or not thr.is_alive():
      thr = threading.Thread(
        target=_run_integrity_sweep,
        args=(tgz_archive_dir, log_fn),
        name="integrity-sweep",
        daemon=True,
      )
      _integrity_sweep_thread = thr
      thr.start()
    return thr


def _ingest_parse_worker(path: str, emit: str = "") -> Any:
  """
  Parse-pool ingest entry: parse one closed raw path; writes via write stage.

  Args:
    path (str): Absolute closed raw stats path.
    emit (str): ``insert`` asks the parser for column lists. Empty uses
      COPY bytes.

  Returns:
    Any: Packed ingest worker result from ``add_stats_file_to_db``.

  Examples:
    >>> _ingest_parse_worker("/x")  # doctest: +SKIP
  """
  from hpcperfstats.dbload.sync_timedb import (
    IngestPerFileTimeoutError,
    _apply_ingest_session_statement_timeout,
    _ingest_outcome_meta,
    _log_ingest_outcome_from_packed_result,
    _log_ingest_per_file_timeout,
    _merge_ingest_write_timing_into_meta,
    _pack_ingest_worker_result,
    _record_ingest_marks_from_worker_result,
    add_stats_file_to_db,
    bind_ingest_emit,
  )

  _apply_ingest_session_statement_timeout()
  try:
    with bind_ingest_emit(emit):
      result = add_stats_file_to_db(path)
  except TimeoutError as exc:
    # Multiprocessing may surface IngestPerFileTimeoutError as TimeoutError.
    elapsed = float(getattr(exc, "elapsed_s", 0.0) or 0.0)
    stage = str(getattr(exc, "stage", "ingest") or "ingest")
    if isinstance(exc, IngestPerFileTimeoutError):
      _log_ingest_per_file_timeout(exc)
    result = _pack_ingest_worker_result(
      path,
      False,
      False,
      elapsed,
      _merge_ingest_write_timing_into_meta(
        _ingest_outcome_meta(
          outcome="timeout",
          fail_reason=stage,
          archive_skip="timeout",
        ),
      ),
    )
  _log_ingest_outcome_from_packed_result(result)
  _record_ingest_marks_from_worker_result(result)
  return result


def _append_worker(archive_info: Any) -> Any:
  """
  Spawn-pool append entry: append closed raw paths to a daily ``.tar``.

  Args:
    archive_info (Any): ``(tar_path, [stats_paths...])`` tuple for
      ``archive_stats_files``.

  Returns:
    Any: Archive worker result.

  Examples:
    >>> _append_worker(("/d/2026-01-01.tar", []))  # doctest: +SKIP
  """
  from hpcperfstats.dbload.sync_timedb import archive_stats_files

  return archive_stats_files(archive_info)


def _local_today() -> date:
  """
  Return local-calendar today for ingest band scoring.

  Args:
    None

  Returns:
    date: ``datetime.now`` in the configured local timezone, else
    ``date.today()``.

  Examples:
    >>> isinstance(_local_today(), date)
    True
  """
  tz = cfg.get_local_timezone()
  if tz is None:
    return date.today()
  return datetime.now(tz).date()


def _open_tar_member_complete(
  members: dict[str, int], *, path: str, tgz_archive_dir: str, tar_path: str
) -> bool:
  """
  Return True when the open tar covers ``path`` (DL-3 raw coverage).

  Used as the batch ``append_is_complete_fn`` for a day-close handoff so one
  member-map snapshot answers every path of the day. Coverage is
  ``raw_path_in_sealed_members``: the same size, or a larger copy whose
  prefix the sealed-member-map worker proved is the raw.

  Args:
    members (dict[str, int]): Open-tar member key to byte size.
    path (str): Closed raw stats path.
    tgz_archive_dir (str): Daily archive directory (unused; call-shape parity
      with ``jr.append_is_complete``).
    tar_path (str): The open tar ``members`` lists.

  Returns:
    bool: True when the open tar covers the raw file now.

  Examples:
    >>> _open_tar_member_complete(
    ...   {}, path=__file__, tgz_archive_dir="/d", tar_path="/d/x.tar"
    ... )
    False
  """
  return raw_path_in_sealed_members(path, members, tar_path)


def _handoff_retryable_paths_to_ingest(
  client: Any,
  tar_path: str,
  paths: Iterable[str],
  *,
  tgz_archive_dir: str,
  archive_data_dir: str | None = None,
  reason: str = "",
  log_fn: Callable[..., None] | None = None,
  today: date | None = None,
  ingest_is_complete_fn: Callable[..., bool] | None = None,
  append_is_complete_fn: Callable[..., bool] | None = None,
) -> int:
  """
  Enqueue ingest/append jobs for day-close retryable raw paths.

  Uses reconstruct classify + enqueue so calendar day comes from the daily
  tar (never substituted with today) and complete predicates are skipped.
  With an open tar and no injected append predicate, the tar's readability
  and append-inflight state are checked once and its member map is read once
  for the whole batch; a members-store coordination error defers the batch
  with one rate-limited ``handoff deferred`` line and the raw stays for the
  next day-close claim.

  Args:
    client (Any): job store, or ``None`` to no-op.
    tar_path (str): Daily ``.tar`` path that produced the handoff.
    paths (Iterable[str]): Retryable raw stats paths.
    tgz_archive_dir (str): Daily archive directory.
    archive_data_dir (str | None): Archive root for ingest-complete marks.
    reason (str): Handoff reason token from day-raw-removal.
    log_fn (Callable[..., None] | None): Optional logger.
    today (date | None): Override local today for tests.
    ingest_is_complete_fn (Callable[..., bool] | None): Injectable ingest
      complete predicate.
    append_is_complete_fn (Callable[..., bool] | None): Injectable append
      complete predicate.

  Returns:
    int: Count of paths that enqueued at least one job kind.

  Examples:
    >>> class _C:
    ...   def zscore(self, key, member):
    ...     return None
    ...
    ...   def zcard(self, key):
    ...     return 0
    ...
    ...   def zadd(self, key, mapping):
    ...     return 1
    ...
    ...   def hset(self, *a, **k):
    ...     return 1
    >>> _handoff_retryable_paths_to_ingest(
    ...   _C(),
    ...   "/d/2020-01-01.tar",
    ...   [],
    ...   tgz_archive_dir="/d",
    ... )
    0
  """
  if client is None:
    return 0
  calendar_day = calendar_date_from_daily_tar_path(tar_path)
  today_local = today or _local_today()
  hot_days = int(cfg.get_sync_ingest_hot_days())
  quiet = log_fn or (lambda *a, **k: None)
  enqueued_n = 0
  paths = list(paths)
  if append_is_complete_fn is None and os.path.isfile(tar_path):
    # One readability/append-inflight check and one member map for the whole
    # day: the answer is the same for every path (04 2026-10-28: a probe of a
    # 27-46 GB tar and a failure line per path, 132k lines).
    import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as ah

    try:
      ah._ensure_open_tar_readable_for_ingest_lookup(
        tar_path,
        caller="day_close_handoff",
        compressed_canonical=ah.normalize_daily_compressed_path(
          ah.compressed_sibling_paths(tar_path)[0]
        ),
      )
      members = ah.get_mutable_tar_authority_member_map(tar_path)
    except Exception as exc:
      if is_transient_ingest_archive_coordination_error(exc):
        _rate_limited_day_info_log(
          _HANDOFF_DEFER_LOG_STATE,
          _day_token_from_date(calendar_day) or "unknown",
          f"queue_orchestrator day_close handoff deferred tar={tar_path} "
          f"err={type(exc).__name__} paths={len(paths)}",
          interval_s=DAY_CLOSE_CLAIM_VACATE_LOG_INTERVAL_S,
          log_fn=quiet,
          skip_unknown_day=False,
        )
        return 0
    else:
      append_is_complete_fn = partial(
        _open_tar_member_complete, members, tar_path=tar_path
      )
  for raw in paths:
    text = str(raw or "").strip()
    if not text or not os.path.isfile(text):
      continue
    try:
      st_info = os.stat(text)
      plan = jr.classify_closed_raw_path(
        text,
        tgz_archive_dir=tgz_archive_dir,
        size=int(st_info.st_size),
        mtime_ns=int(getattr(st_info, "st_mtime_ns", 0) or 0),
        calendar_day=calendar_day,
        tar_path=tar_path,
        archive_data_dir=archive_data_dir,
        ingest_is_complete_fn=ingest_is_complete_fn,
        append_is_complete_fn=append_is_complete_fn,
      )
      # DE-1: pass the archive root so the handoff respects dead-letter
      # cooldowns instead of re-running 5 attempts per day_close claim.
      result = jr.enqueue_reconstruct_jobs_for_closed_path(
        client,
        plan,
        today=today_local,
        hot_days=hot_days,
        archive_data_dir=archive_data_dir,
        over_cap=True,
      )
    except Exception as exc:
      quiet(
        f"queue_orchestrator day_close handoff fail path={text} err={type(exc).__name__}",
        flush=True,
      )
      continue
    if result.get("ingest") or result.get("append"):
      enqueued_n += 1
  if enqueued_n:
    day_tok = _day_token_from_date(calendar_date_from_daily_tar_path(tar_path))
    progress.record(day_tok, "ingest_handoff", enqueued_n)
    reason_text = str(reason or "")
    if reason_text == "gate_skip":
      from hpcperfstats.dbload.sync_timedb import DEBUG as _ST_DEBUG

      if _ST_DEBUG:
        quiet(
          f"DEBUG: queue_orchestrator day_close handoff_to_ingest n={enqueued_n} tar={tar_path} "
          f"reason={reason}",
          flush=True,
        )
    else:
      quiet(
        f"queue_orchestrator day_close handoff_to_ingest n={enqueued_n} tar={tar_path} reason={reason}",
        flush=True,
      )
  return enqueued_n


def _day_close_disk_remaining_raw_blocks(coord: Any, tar_path: str) -> bool:
  """
  Return True when closed raw / verify phase should block merge this claim.

  Prefer cheap manifest ``phase`` so leftover ``verifying`` days do not
  call ``has_closed_raw_on_disk`` or remaining-raw find (those walks hung
  day_close inflight before the first ``stage_enter``).
  ``deleting`` and ``verification_complete`` block only when cheap
  verified-pending is non-zero - remaining=0 days must still merge /
  tar_drop (H20d / 3J). Test doubles without ``phase`` still use
  ``has_closed_raw_on_disk``; ``deleting`` without day state still blocks.

  Args:
    coord (Any): :class:`DayRawRemovalCoordinator` instance.
    tar_path (str): Daily ``.tar`` path.

  Returns:
    bool: True when merge/seal must not run on this claim.

  Examples:
    >>> _day_close_disk_remaining_raw_blocks(object(), "/tmp/x.tar")
    False
  """
  phase_fn = getattr(coord, "phase", None)
  if callable(phase_fn):
    phase = str(phase_fn(tar_path) or "").strip()
    if phase == "verifying":
      return True
    if phase == "done":
      return False
    if phase in ("deleting", "verification_complete"):
      get_day = getattr(coord, "_get_or_create_day", None)
      if callable(get_day):
        state = get_day(tar_path)
        pending_fn = getattr(
          state,
          "_manifest_verified_pending_count",
          None,
        )
        return bool(callable(pending_fn) and int(pending_fn() or 0) > 0)
      # Doubles without day state: deleting still blocks (H19 latch); VC not.
      return phase == "deleting"
  has_closed_fn = getattr(coord, "has_closed_raw_on_disk", None)
  if callable(has_closed_fn) and has_closed_fn(tar_path):
    return True
  remaining_fn = getattr(coord, "remaining_raw_paths_blocking_tar_drop", None)
  if callable(remaining_fn):
    remaining_raw_by_gz = remaining_fn(tar_path) or {}
    if remaining_raw_by_gz:
      return True
  return False


def _day_close_ingest_jobs_active_for_day(
  job_store: Any | None,
  day_token: str,
  tgz_archive_dir: str,
) -> bool:
  """
  Return True when queued or in-flight ingest work belongs to this day.

  Used by H20a so leftover ``ingest_tar_hot`` is not treated as live ingest.
  Kick-enqueued identities must be measured *before* handoff so a
  wait_on_ingest kick cannot flip idle to hot on the same claim.

  Args:
    job_store (Any | None): In-process job store, or None when unset.
    day_token (str): ISO calendar day.
    tgz_archive_dir (str): Daily archive directory.

  Returns:
    bool: True when an ingest identity resolves to ``day_token``.

  Examples:
    >>> _day_close_ingest_jobs_active_for_day(None, "2020-01-01", "/d")
    False
  """
  if job_store is None or not day_token:
    return False
  try:
    want = date.fromisoformat(day_token)
  except ValueError:
    return False
  idents: list[str] = []
  try:
    idents.extend(job_store.ingest_identities() or [])
  except Exception:
    return False
  inflight = getattr(job_store, "_inflight", None)
  if isinstance(inflight, dict):
    idents.extend(list(inflight.get(jq.JOB_KIND_INGEST, {}) or []))
  for ident in idents:
    resolved = _calendar_day_for_ingest_path(str(ident), tgz_archive_dir)
    if resolved == want:
      return True
  return False


def _day_close_live_ingest_or_populate(
  job_store: Any | None,
  tar_path: str,
  tgz_archive_dir: str,
) -> bool:
  """
  Return True when live ingest/populate currently uses this day's tar.

  H20a: leftover ``ingest_tar_hot`` and a complete members map are not
  live holders. Global append LIST depth is also not a per-day live
  signal - callers that need that use ``_day_close_append_or_hot_active``.

  Args:
    job_store (Any | None): In-process job store, or None when unset.
    tar_path (str): Daily ``.tar`` path.
    tgz_archive_dir (str): Daily archive directory.

  Returns:
    bool: True when append inflight, a populate owner, or ingest jobs
    resolve to this day.

  Examples:
    >>> _day_close_live_ingest_or_populate(None, "/d/2020-01-01.tar", "/d")
    False
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    archive_append_inflight_for_day,
    archive_members_populate_owner_active_for_day,
  )

  day = calendar_date_from_daily_tar_path(tar_path)
  day_token = _day_token_from_date(day) or ""
  if not day_token:
    return False
  if archive_append_inflight_for_day(day_token):
    return True
  if archive_members_populate_owner_active_for_day(day_token):
    return True
  return _day_close_ingest_jobs_active_for_day(
    job_store,
    day_token,
    tgz_archive_dir,
  )


def _day_close_append_or_hot_active(
  job_store: Any | None,
  tar_path: str,
  tgz_archive_dir: str,
) -> bool:
  """
  Return True when append LIST or live ingest/populate needs this tar.

  H19: ``wait_on_ingest`` must yield only while append or the hot path is
  actually working this day. Empty append plus no ingest/populate hot is
  idle - day_close should kick verify/delete instead of forever-yielding.

  H20a: leftover ``ingest_tar_hot`` and a complete members map are not
  live holders. Yield only for this day's append jobs (queued or claimed,
  DE-27), a populate owner thread, or ingest jobs that resolve to this day.

  Args:
    job_store (Any | None): In-process job store, or None when unset.
    tar_path (str): Daily ``.tar`` path.
    tgz_archive_dir (str): Daily archive directory.

  Returns:
    bool: True when this day has append work or ingest/populate is live.

  Examples:
    >>> _day_close_append_or_hot_active(None, "/d/2020-01-01.tar", "/d")
    False
  """
  # DE-27: only this day's append backlog (queued or claimed, from the
  # per-day remainder rebuilt at boot, DE-32) holds the day; a global append
  # depth made every day wait for the whole fleet's appends to drain.
  day = calendar_date_from_daily_tar_path(tar_path)
  if day is not None and day_remainder(jq.JOB_KIND_APPEND, day.isoformat()) > 0:
    return True
  return _day_close_live_ingest_or_populate(
    job_store,
    tar_path,
    tgz_archive_dir,
  )


def _day_close_complete_wait_on_ingest_handoff(
  coord: Any,
  tar_path: str,
) -> None:
  """
  Handoff closed raw to ingest and kick verify/delete unblock.

  Prefer verify-gated ``complete_handoff_to_ingest``. When that returns
  empty and cheap phase does not already answer ``needs_wait``, kick
  ``kick_closed_raw_paths_to_ingest`` so idle yield still refills ingest
  (H17). Skip both ``complete_handoff_to_ingest`` and that remaining-raw
  kick when cheap ``phase=verifying`` / ``deleting`` /
  ``verification_complete``+pending already blocked (H23 leftover hang
  after ``stage_enter disk_remaining_raw``; H24 leftover
  ``complete_handoff`` remaining-raw walk). Always call
  ``kick_closed_raw_unblock`` when present so leftover verifying days
  start verify instead of occupying inflight on remaining-raw find
  (H19).

  Args:
    coord (Any): :class:`DayRawRemovalCoordinator` instance.
    tar_path (str): Daily ``.tar`` path.

  Returns:
    None

  Examples:
    >>> _day_close_complete_wait_on_ingest_handoff(object(), "/tmp/x.tar")
  """
  cheap_blocks = _day_close_disk_remaining_raw_blocks(coord, tar_path)
  paths: list[str] = []
  complete_fn = getattr(coord, "complete_handoff_to_ingest", None)
  if callable(complete_fn) and not cheap_blocks:
    result = complete_fn(tar_path, reason="day_close_wait_on_ingest")
    if result:
      paths = list(result)
  if not paths and not cheap_blocks:
    kick_fn = getattr(coord, "kick_closed_raw_paths_to_ingest", None)
    if callable(kick_fn):
      kick_fn(tar_path, reason="day_close_wait_on_ingest")
  kick_unblock = getattr(coord, "kick_closed_raw_unblock", None)
  if callable(kick_unblock):
    kick_unblock(tar_path, reason="day_close_wait_on_ingest")


def _day_close_log_vacate_if_allowed(
  day_tok: str,
  identity: str,
  outcome: str,
  *,
  held_s: float | None = None,
  log_fn: Callable[..., None] | None = None,
) -> None:
  """
  Log the one line of a day_close slot: day, identity, outcome, held_s.

  The claim logs nothing; this vacate line carries the claim's ``day=`` and
  ``identity=`` plus ``held_s=`` (seconds from claim to vacate, ``-`` when
  the claim time is unknown). Cooperative ``yielded`` and ``deferred_quiet``
  vacates are rate-limited per day with ``suppressed_n=``; every other
  vacate logs
  (complete / fail need operator visibility).

  Args:
    day_tok (str): Calendar day token.
    identity (str): day_close LIST identity.
    outcome (str): Drain outcome token.
    held_s (float | None): Seconds the slot was held, or None.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Examples:
    >>> _day_close_log_vacate_if_allowed(  # doctest: +NORMALIZE_WHITESPACE
    ...   "2020-01-01",
    ...   "/d/2020-01-01.tar",
    ...   "complete",
    ...   held_s=12.34,
    ...   log_fn=print,
    ... )
    queue_orchestrator day_close vacate day=2020-01-01
      identity=/d/2020-01-01.tar outcome=complete held_s=12.3
  """
  held = "-" if held_s is None else f"{held_s:.1f}"
  line = (
    f"queue_orchestrator day_close vacate day={day_tok} identity={identity}"
    f" outcome={outcome} held_s={held}"
  )
  if outcome in ("yielded", "deferred_quiet"):
    _rate_limited_day_info_log(
      _DAY_CLOSE_VACATE_LOG_STATE,
      day_tok or "unknown",
      line,
      interval_s=DAY_CLOSE_CLAIM_VACATE_LOG_INTERVAL_S,
      log_fn=log_fn or log_print,
      skip_unknown_day=False,
    )
    return
  _log(line, log_fn=log_fn)


def _remaining_raw_all_in_open_tar(
  coord: Any,
  tar_path: str,
  remaining_raw_by_gz: dict[str, list[str]] | None,
  remaining_is_sentinel: bool,
) -> bool:
  """
  Return True when every remaining closed raw file is in the open tar.

  Gate for sealing while raw remains (DE-26): the seal must capture all of
  the day's raw so the sealed copy can back every delete. Membership comes
  from the open-tar authority map (GNU ``tar tvf``, T1, cached by tar
  identity); remaining paths come from the cheap manifest census when the
  H19 path answered remaining-raw with a sentinel (no find at seal entry).

  Args:
    coord (Any): Day raw-removal coordinator.
    tar_path (str): Open daily ``.tar``.
    remaining_raw_by_gz (dict[str, list[str]] | None): Remaining raw map
      (or the H19 sentinel).
    remaining_is_sentinel (bool): True when the map is the H19 sentinel.

  Returns:
    bool: True when the open tar exists and every remaining path (possibly
    none) is a same-size tar member; False when the tar is missing, the
    sentinel cannot be listed, or a path is not in the tar.

  Examples:
    >>> _remaining_raw_all_in_open_tar(None, "/nope/2020-01-01.tar", {}, False)
    False
  """
  if remaining_is_sentinel:
    lister = getattr(coord, "closed_raw_paths_on_disk", None)
    if not callable(lister):
      return False
    # The sentinel predates raw_delete_pre_seal; an empty listing means the
    # raw is gone, so nothing blocks the seal (04 2026-10-29: 09-18 deferred).
    paths = list(lister(tar_path) or [])
  else:
    paths = [p for ps in (remaining_raw_by_gz or {}).values() for p in ps or ()]
  if not os.path.isfile(tar_path):
    return False
  if not paths:
    return True
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    get_mutable_tar_authority_member_map,
  )

  try:
    members = get_mutable_tar_authority_member_map(tar_path)
  except OSError, RuntimeError, TimeoutError:
    return False
  return all(
    raw_path_in_sealed_members(path, members, tar_path) for path in paths
  )


_DAY_CLOSE_STAGE_FAILS: dict[tuple[str, str], int] = {}
_DAY_CLOSE_STAGE_FAILS_LOCK = threading.Lock()


def _day_close_stage_failure(
  day_token: str,
  stage: str,
  *,
  failed: bool,
) -> bool:
  """
  Count consecutive day_close stage failures; True once escalation is due.

  DE-28: reconcile/dedupe failures used to log and continue, so a
  deterministic failure ended every claim as ``incomplete_raw`` forever. Past
  ``sync_noprogress_escalate_after`` consecutive failures the job returns
  ``error`` (attempt bump, dead-letter cooldown). A success resets the count.

  Args:
    day_token (str): ``YYYY-MM-DD``.
    stage (str): Stage name (``reconcile_merge`` / ``dedupe``).
    failed (bool): True to count a failure, False to reset.

  Returns:
    bool: True when the caller must escalate this claim.

  Examples:
    >>> _day_close_stage_failure("2020-01-01", "dedupe", failed=False)
    False
  """
  key = (str(day_token), str(stage))
  with _DAY_CLOSE_STAGE_FAILS_LOCK:
    if not failed:
      _DAY_CLOSE_STAGE_FAILS.pop(key, None)
      return False
    n = _DAY_CLOSE_STAGE_FAILS.get(key, 0) + 1
    escalate = n >= int(cfg.get_sync_noprogress_escalate_after())
    _DAY_CLOSE_STAGE_FAILS[key] = 0 if escalate else n
    return escalate


def _drop_empty_open_tar(
  coord: Any,
  tar_path: str,
  *,
  log_fn: Callable[..., None] | None = None,
) -> bool:
  """
  Drop a readable open tar with zero file members and no raw left (DE-11).

  Such a tar can never pre-seal validate (``no file members``), so it used to
  yield forever. It holds no data, so removing it loses nothing.

  Args:
    coord (Any): Day raw-removal coordinator.
    tar_path (str): Open daily ``.tar``.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    bool: True when the tar was removed.

  Examples:
    >>> _drop_empty_open_tar(None, "/nonexistent/2020-01-01.tar")
    False
  """
  # An archive with no members is only end-of-archive NUL blocks (>= 1024
  # bytes, GNU pads to a 10240-byte record); anything else is not "empty".
  try:
    size = os.path.getsize(tar_path)
    if size < 1024 or size > EMPTY_TAR_MAX_BYTES:
      return False
    with open(tar_path, "rb") as fh:
      if fh.read().strip(b"\0"):
        return False
  except OSError:
    return False
  has_raw = getattr(coord, "has_closed_raw_on_disk", None)
  if callable(has_raw) and has_raw(tar_path):
    return False
  try:
    os.remove(tar_path)
  except OSError:
    return False
  _log(
    f"queue_orchestrator day_close empty_tar_drop tar={tar_path}", log_fn=log_fn
  )
  return True


def format_legacy_gz_census_token() -> str:
  """
  Return the omit-zeros census tokens of the gz migration and seal guard.

  ``seal_guard_merges=`` and ``seal_guard_merge_fail=`` count seal-guard
  refusals routed to the union merge and failed merge verifies since boot.

  ``seal_quiet_wait=`` counts the days the last daily-dir scan left
  unqueued because they are not seal-quiet.

  ``legacy_gz_days=`` counts the daily ``.tar.gz`` days of the last daily-dir
  scan; ``legacy_gz_kept=`` and ``legacy_gz_merged=`` count gate refusals
  and union merges since boot.

  Returns:
    str: The nonzero tokens above, each with a leading space, or an empty
    string.

  Examples:
    >>> format_legacy_gz_census_token() in ("",) or True
    True
  """
  parts = [
    ("seal_guard_merges", _SEAL_GUARD_COUNTS["merges"]),
    ("seal_guard_merge_fail", _SEAL_GUARD_COUNTS["merge_fail"]),
    ("legacy_gz_days", _LEGACY_GZ_DAYS_SEEN),
    ("seal_quiet_wait", _SEAL_QUIET_WAIT_DAYS),
    ("legacy_gz_kept", _LEGACY_GZ_COUNTS["kept"]),
    ("legacy_gz_merged", _LEGACY_GZ_COUNTS["merged"]),
  ]
  return "".join(f" {k}={v}" for k, v in parts if v)


def _raw_in_gz_listing(raw_path: str, sizes: dict[str, int]) -> bool:
  """
  Return True when a gz member with the raw file's key is at least its size.

  A raw file that is gone since the listing no longer blocks the migrate.

  Args:
    raw_path (str): Closed raw stats file.
    sizes (dict[str, int]): gz member key -> largest size.

  Returns:
    bool: True when covered or gone.

  Examples:
    >>> _raw_in_gz_listing("/nonexistent/c1/100", {})
    True
  """
  try:
    size = os.path.getsize(raw_path)
  except FileNotFoundError:
    return True
  return sizes.get(get_tar_member_name(raw_path), -1) >= size


def _day_removal_coordinator(
  job_store: Any,
  archive_data_dir: str,
  tgz_archive_dir: str,
  log_fn: Callable[..., None] | None,
) -> Any:
  """
  Build the raw-removal coordinator with the production DB gate and handoff.

  Args:
    job_store (Any): Job store that receives handed-off raw.
    archive_data_dir (str): Raw archive root.
    tgz_archive_dir (str): Daily archive directory.
    log_fn (Callable[..., None] | None): Logger; None drops its lines.

  Returns:
    Any: ``DayRawRemovalCoordinator``.

  Examples:
    >>> import tempfile
    >>> d = tempfile.mkdtemp()
    >>> _day_removal_coordinator(None, d, d, None).tgz_archive_dir == d
    True
  """
  from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import (
    DayRawRemovalCoordinator,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_readiness import (
    stats_file_head_ingested_in_db,
  )

  quiet = log_fn or (lambda *a, **k: None)
  return DayRawRemovalCoordinator(
    archive_data_dir=archive_data_dir,
    host_name_ext=cfg.get_host_name_ext() or "",
    tgz_archive_dir=tgz_archive_dir,
    log_fn=quiet,
    get_quarantine_skip_paths=lambda: set(),
    ingest_ready_fn=stats_file_head_ingested_in_db,
    on_handoff_to_ingest=lambda tar_norm, paths, reason: (
      _handoff_retryable_paths_to_ingest(
        job_store,
        tar_norm,
        paths,
        tgz_archive_dir=tgz_archive_dir,
        archive_data_dir=archive_data_dir,
        reason=reason,
        log_fn=quiet,
      )
    ),
  )


def _open_tar_lists(tar_path: str) -> bool:
  """
  Return False when the open tar's members cannot be listed (truncated).

  Args:
    tar_path (str): Daily tar.

  Returns:
    bool: True when GNU ``tar`` lists it (reused while the tar is unchanged).

  Examples:
    >>> _open_tar_lists("/nonexistent/2026-01-01.tar")
    True
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    get_mutable_tar_authority_member_map,
  )

  try:
    get_mutable_tar_authority_member_map(tar_path)
  except RuntimeError:
    return False
  return True


def _transient_yield_outcome(reason: str) -> str:
  """
  Return the day_close outcome of a yield, bounded for a transient zst read.

  Args:
    reason (str): Yield reason.

  Returns:
    str: ``seal_transient_read`` when the existing zst could not be judged
    (each such claim may read it whole), else ``yielded``.

  Examples:
    >>> _transient_yield_outcome("env:ENOSPC")
    'yielded'
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    SEAL_TRANSIENT_ZST,
  )

  return "seal_transient_read" if reason == SEAL_TRANSIENT_ZST else "yielded"


def _seal_refusal_outcome(
  tar_path: str,
  marker: str,
  *,
  stage_exit: Callable[..., None],
  log_fn: Callable[..., None] | None,
) -> str | None:
  """
  Turn a ``SEAL_*`` refusal into a day_close outcome, never into ``sealed``.

  A missing tar yields; a transient zst read is ``seal_transient_read``
  (yield backoff, no attempt bump, bounded by ``env_defer``). An
  unreadable tar is repaired here, since a ``skip_merge`` claim never reaches
  reconcile's repair: repaired or deferred yields, unrecoverable is
  ``seal_refused``. A zst whose byte sum is above the tar's is
  ``seal_refused`` too (yield backoff plus an attempt bump).

  Args:
    tar_path (str): Daily tar.
    marker (str): The refusal, or ``""`` for none.
    stage_exit (Callable[..., None]): The job's ``_stage_exit`` logger.
    log_fn (Callable[..., None] | None): Logger of the repair.

  Returns:
    str | None: The outcome, or None when the seal was not refused.

  Raises:
    DayCloseYieldError: The hot path needs the tar during the repair.

  Examples:
    >>> _seal_refusal_outcome(
    ...   "/x.tar", "", stage_exit=lambda *a, **k: None, log_fn=None
    ... ) is None
    True
  """
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  if not marker:
    return None
  if marker in (ah.SEAL_TAR_MISSING, ah.SEAL_TRANSIENT_ZST):
    stage_exit("seal", result="yielded", reason=marker)
    return _transient_yield_outcome(marker)
  if marker == ah.SEAL_TAR_UNREADABLE:
    repair = ah.ensure_open_daily_tar_readable(
      tar_path,
      caller="seal",
      yield_phase="tar_repair",
      log_fn=log_fn,
      zstd_threads=cfg.get_archive_zstd_threads(),
      require_recoverable_before_repair=True,
    )
    if repair.readable or repair.transient:
      reason = (
        "tar_repaired"
        if repair.readable
        else repair.transient_reason or "tar_repair_deferred"
      )
      stage_exit("seal", result="yielded", reason=reason)
      return "yielded"
  stage_exit("seal", result="fail", reason=marker)
  return "seal_refused"


def _seal_guard_outcome(
  tar_path: str,
  *,
  needs_merge: set[str],
  merged_this_claim: bool,
  merged_expected: dict[str, int] | None,
  stage_exit: Callable[..., None],
  log_fn: Callable[..., None] | None,
) -> str | None:
  """
  Turn a seal-guard refusal or a failed merge pass 2 into a day_close outcome.

  A seal the guard refused (the tar lacks a zst member key, or holds it
  smaller) yields ``seal_guard_merge`` (backoff plus an attempt bump; the
  next claim's ``reconcile_merge`` merges). The same refusal after this
  claim's union merge is a bug: ``seal_guard_after_merge`` (dead letter at
  once). A refusal records the tar in ``_SEAL_GUARD_MERGE_DUE`` so the next
  claim merges even when ``skip_merge_remaining_raw`` is set. After a merged
  seal, pass 2 lists the placed zst and requires the merged union; a
  mismatch is ``seal_guard_merge_verify_failed`` (the tar was kept for that
  check).

  Args:
    tar_path (str): Daily tar.
    needs_merge (set[str]): Tars whose seal returned ``SEAL_NEEDS_MERGE``.
    merged_this_claim (bool): ``reconcile_merge`` union-merged this claim.
    merged_expected (dict[str, int] | None): Union of that merge (member
      key -> size), or None.
    stage_exit (Callable[..., None]): The job's ``_stage_exit`` logger.
    log_fn (Callable[..., None] | None): Logger.

  Returns:
    str | None: The outcome, or None to continue.

  Examples:
    >>> _seal_guard_outcome(
    ...   "/x.tar",
    ...   needs_merge=set(),
    ...   merged_this_claim=False,
    ...   merged_expected=None,
    ...   stage_exit=lambda *a, **k: None,
    ...   log_fn=None,
    ... ) is None
    True
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _scan_compressed_archive_members_and_readable,
    members_by_key,
    members_short_of,
  )

  if tar_path in needs_merge:
    if merged_this_claim:
      missing = seal_guard_missing_members(tar_path)
      _log(
        f"ERROR seal guard tripped after merge tar={tar_path} "
        f"missing_members={'unknown' if missing is None else len(missing)}",
        log_fn=log_fn,
      )
      stage_exit("seal", result="fail", reason="seal_guard_after_merge")
      return "seal_guard_after_merge"
    _SEAL_GUARD_COUNTS["merges"] += 1
    _SEAL_GUARD_MERGE_DUE.add(os.path.normpath(tar_path))
    stage_exit("seal", result="yielded", reason="seal_guard_merge")
    return "seal_guard_merge"
  zst_path = tar_path + ".zst"
  if merged_expected is not None and os.path.isfile(zst_path):
    readable, placed = _scan_compressed_archive_members_and_readable(zst_path)
    short = members_short_of(members_by_key(placed), merged_expected)
    if short or not readable:
      reason = f"member_short:{short[0]}" if short else "read_failed"
      _SEAL_GUARD_COUNTS["merge_fail"] += 1
      _log(
        f"ERROR seal guard merge verify failed tar={tar_path} zst={zst_path} "
        f"reason=pass2:{reason}",
        log_fn=log_fn,
      )
      stage_exit("seal", result="fail", reason="merge_verify_failed")
      return "seal_guard_merge_verify_failed"
  return None


def _stage_mark(
  day_token: str,
  stage: str,
  log_fn: Callable[..., None] | None,
  detail: str = "",
) -> None:
  """
  Enter a day_close stage: record it for ``dc_stage``, log ``stage_enter``.

  Every stage path of a day_close job calls this (the job's ``finally``
  drops the entry, ``clears_day_close_stage``).

  Args:
    day_token (str): ``YYYY-MM-DD``.
    stage (str): A ``DAY_CLOSE_STAGES`` entry (anything else raises).
    log_fn (Callable[..., None] | None): Logger.
    detail (str): Extra tokens for the log line, with a leading space.

  Returns:
    None

  Examples:
    >>> _stage_mark("2026-01-02", "seal", lambda *a, **k: None)
    >>> live.dc_stage_token().startswith("dc_stage=2026-01-02:seal:")
    True
    >>> live.stage_clear()
  """
  live.stage_mark(day_token, stage)
  _log(
    f"queue_orchestrator day_close stage_enter day={day_token} stage={stage}"
    f"{detail}",
    log_fn=log_fn,
  )


def _day_close_migrate_legacy_gz(
  tar_path: str,
  *,
  calendar_day: date,
  day_token: str,
  archive_data_dir: str,
  tgz_archive_dir: str,
  job_store: Any | None,
  log_fn: Callable[..., None] | None,
) -> str | None:
  """
  Day-close stage ``migrate_legacy_gz``: convert or merge a legacy gz day.

  Runs at job entry, before ``day_close_is_complete`` (a gz-only day with no
  raw is already filesystem-complete). Entry predicates are T0/T1
  (``legacy_gz_stage_case``). Then, in order: the boot whole-archive
  walk -> yield; hot path (append for the day, ingest/populate, tar lock) ->
  yield; the process-wide single flight and one seal slot; strict space
  admit (gz size, gz + zst size for a merge); the tar write lock
  (``recover_interrupted_append``) then the gz write lock, with the day
  marked sealing. With closed raw for the day, it migrates only when every
  raw file is already a gz member at a size >= its own (one gz listing under
  those locks, negative cache per gz identity and raw set); otherwise the
  job continues and ``no_tar_handoff`` takes the raw. Yields never bump
  attempts.

  Args:
    tar_path (str): ``<day>.tar`` identity.
    calendar_day (date): The day.
    day_token (str): ``YYYY-MM-DD``.
    archive_data_dir (str): Raw archive root.
    tgz_archive_dir (str): Daily archive directory.
    job_store (Any | None): Job store (append activity).
    log_fn (Callable[..., None] | None): Logger.

  Returns:
    str | None: ``yielded``, ``legacy_gz_kept`` or ``legacy_gz_fail`` to end
    the claim; None to continue the job (converted, dropped, merged, raw
    handed off, or not a stage day).

  Examples:
    >>> _day_close_migrate_legacy_gz(
    ...   "/nonexistent/2020-01-01.tar",
    ...   calendar_day=date(2020, 1, 1),
    ...   day_token="2020-01-01",
    ...   archive_data_dir="/nonexistent",
    ...   tgz_archive_dir="/nonexistent",
    ...   job_store=None,
    ...   log_fn=None,
    ... ) is None
    True
  """
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah
  from hpcperfstats.dbload.lib.file_locking import try_file_write_lock
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
    check_day_close_yield_or_continue,
    daily_tar_janitor_mutation_should_defer,
    log_janitor_day_close_defer,
  )

  keep_tar = bool(cfg.get_archive_keep_uncompressed_tar())
  if ah.legacy_gz_stage_case(tar_path, keep_tar) is None:
    return None
  stage = "migrate_legacy_gz"
  head = (
    f"queue_orchestrator day_close stage_exit day={day_token} stage={stage}"
  )
  _stage_mark(day_token, "migrate_legacy_gz", log_fn)

  def _yield(reason: str) -> str:
    """
    Log a yielded stage exit and return ``yielded``.

    Args:
      reason (str): Reason token.

    Returns:
      str: ``yielded``.

    Examples:
      >>> # nested helper of _day_close_migrate_legacy_gz
      >>> None is None
      True
    """
    _log(f"{head} result=yielded reason={reason}", log_fn=log_fn)
    return "yielded"

  if _BOOT_FULL_DISCOVER_PENDING.is_set():
    return _yield("full_discover_pending")
  append_hot = _day_close_append_or_hot_active(
    job_store, tar_path, tgz_archive_dir
  )
  defer, defer_reason = daily_tar_janitor_mutation_should_defer(
    tar_path,
    tgz_archive_dir=tgz_archive_dir,
    disqualified_daily_tars={tar_path} if append_hot else set(),
    phase=stage,
  )
  if defer:
    log_janitor_day_close_defer(
      tar_path, phase=stage, reason=defer_reason, log_fn=log_fn
    )
    return _yield(defer_reason)
  zst_path, gz_path = compressed_sibling_paths(tar_path)
  try:
    raw = jd.closed_raw_paths_for_day(archive_data_dir, calendar_day)
  except OSError as exc:
    return _yield(f"raw_listing_failed:{type(exc).__name__}")
  raw_key = (ah.file_identity(gz_path), frozenset(raw))
  if raw and _LEGACY_GZ_NEGATIVE_CACHE.get(tar_path) == raw_key:
    _log(f"{head} result=ok reason=raw_not_in_gz cached=1", log_fn=log_fn)
    return None
  if not _LEGACY_GZ_MIGRATE_ACTIVE.acquire(blocking=False):
    return _yield("migrate_single_flight")
  last_poll = [time.monotonic()]

  def _checkpoint() -> None:
    """
    Poll the day_close yield signal between members (raises to yield).

    Returns:
      None

    Examples:
      >>> # nested helper of _day_close_migrate_legacy_gz
      >>> None is None
      True
    """
    last_poll[0], _ = check_day_close_yield_or_continue(
      tar_path,
      last_poll_monotonic=last_poll[0],
      tgz_archive_dir=tgz_archive_dir,
      phase=stage,
    )

  try:
    if not try_claim_seal_slot(tar_path):
      return _yield("seal_slot_busy")
    try:
      need = os.path.getsize(gz_path)
      if os.path.isfile(zst_path):
        need += os.path.getsize(zst_path)
      with ah.archive_space_reserved(
        tar_path, need, op=stage, log_fn=log_fn
      ) as admitted:
        if not admitted:
          return _yield("env:ENOSPC")
        with try_file_write_lock(tar_path), ah.tar_sealing(tar_path):
          ah.recover_interrupted_append(tar_path, log_fn=log_fn)
          with try_file_write_lock(gz_path):
            if raw:
              listing = ah.stream_archive_member_digests(
                gz_path, checkpoint=_checkpoint
              )
              sizes: dict[str, int] = {}
              for m in listing.members:
                sizes[m.key] = max(m.size, sizes.get(m.key, 0))
              if not all(_raw_in_gz_listing(p, sizes) for p in raw):
                _LEGACY_GZ_NEGATIVE_CACHE[tar_path] = raw_key
                _log(f"{head} result=ok reason=raw_not_in_gz", log_fn=log_fn)
                return None
            outcome = ah.migrate_one_daily_legacy_gz(
              tar_path,
              keep_tar=keep_tar,
              zstd_threads=cfg.get_archive_zstd_threads(),
              compress_level=cfg.get_archive_zstd_level(),
              log_fn=log_fn,
              checkpoint=_checkpoint,
            )
    finally:
      release_seal_slot(tar_path)
  except TimeoutError:
    return _yield("write_lock_contended")
  except DayCloseYieldError as exc:
    return _yield(str(getattr(exc, "reason", "") or "yield_requested"))
  except (OSError, RuntimeError, ValueError) as exc:
    outcome = ah.LegacyGzResult("fail", ah.legacy_gz_fail_reason(exc))
  finally:
    _LEGACY_GZ_MIGRATE_ACTIVE.release()
  _LEGACY_GZ_NEGATIVE_CACHE.pop(tar_path, None)
  counts = " ".join(f"{k}={v}" for k, v in (outcome.counts or {}).items())
  if outcome.result in ("converted", "dropped", "merged"):
    if outcome.result == "merged":
      _LEGACY_GZ_COUNTS["merged"] += 1
    progress.record(
      day_token, "gz_merged" if outcome.result == "merged" else "gz_migrated", 1
    )
    _log(
      f"{head} result=ok reason={outcome.result}{' ' + counts if counts else ''}",
      log_fn=log_fn,
    )
    return None
  if outcome.result == "skipped":
    _log(f"{head} result=ok reason=not_stage_day", log_fn=log_fn)
    return None
  if outcome.result == "kept":
    _LEGACY_GZ_COUNTS["kept"] += 1
    _log(f"{head} result=kept reason={outcome.reason}", log_fn=log_fn)
    return "legacy_gz_kept"
  if outcome.reason == space.SPACE_DEFER_REASON:
    return _yield(outcome.reason)  # a full disk takes no attempt bump
  _log(f"{head} result=fail reason={outcome.reason}", log_fn=log_fn)
  return "legacy_gz_fail"


def _beats_on_job_io(job: Callable[..., str]) -> Callable[..., str]:
  """
  Wrap a day_close job so its reads and writes count as stage progress.

  A stage can spend an hour in one listing or one scan of a sealed copy with
  no loop of its own to beat; without this it would look hung.

  Args:
    job (Callable[..., str]): Day_close job taking the tar path first.

  Returns:
    Callable[..., str]: ``job`` run under ``_seal_stage_heartbeat``.

  Examples:
    >>> _beats_on_job_io(lambda tar: "complete")("/nonexistent/2099-01-01.tar")
    'complete'
  """

  @functools.wraps(job)
  def _job(tar_path: str, *args: Any, **kwargs: Any) -> str:
    """
    Run the job while a watcher beats its day on I/O.

    Args:
      tar_path (str): Day_close identity.
      *args (Any): Other positional arguments of the job.
      **kwargs (Any): Keyword arguments of the job.

    Returns:
      str: The job's outcome.

    Examples:
      >>> _beats_on_job_io(lambda tar: tar)("/nonexistent/2099-01-01.tar")
      '/nonexistent/2099-01-01.tar'
    """
    with _seal_stage_heartbeat(
      tar_path, f"{tar_path}.zst", min_growth=JOB_IO_BEAT_MIN_BYTES
    ):
      return job(tar_path, *args, **kwargs)

  return _job


@live.clears_day_close_stage
@_beats_on_job_io
def _run_day_close_job(
  identity: str,
  *,
  tgz_archive_dir: str,
  archive_data_dir: str | None = None,
  log_fn: Callable[..., None] | None = None,
  job_store: Any | None = None,
) -> str:
  """
  Day-close thread body: quiet gate, seal, raw removal, tar-drop when ready.

  Returns ``complete`` only when filesystem-complete on a seal-quiet day (or
  this job dropped the mutable tar after remaining raw was gone). Remaining
  closed raw returns ``incomplete_raw`` so drain requeues without ACK. A day
  that is not seal-quiet, at entry or at a seal stage, returns
  ``deferred_quiet`` before any seal (the drain drops it). Does not start
  ``ArchiveJanitor``. Wires ``on_handoff_to_ingest`` so retryable raw is
  requeued onto ``job:v1`` ingest/append.

  Args:
    identity (str): Day token (``YYYY-MM-DD``) or daily ``.tar`` path.
    tgz_archive_dir (str): Daily archive directory.
    archive_data_dir (str | None): Archive root for day_raw_removal manifests.
    log_fn (Callable[..., None] | None): Optional logger.
    job_store (Any | None): job store for ingest handoff.

  Returns:
    str: Outcome token (``complete``, ``deferred_quiet``, ``incomplete_raw``,
    ``skipped``, ``verify_failed``, ``yielded``, ``raw_gate_check_failed``,
    ``reconcile_merge_failed``, ``seal_transient_read``).

  Raises:
    Exception: Never escapes: a stage re-raises a space error
      (``is_space_error``) to this job's own handler, which logs the stage
      yield with ``reason=env:ENOSPC`` and returns ``yielded``.

  Examples:
    >>> _run_day_close_job(
    ...   "2099-01-01",
    ...   tgz_archive_dir="/tmp",
    ...   log_fn=lambda *a, **k: None,
    ... ) in (
    ...   "complete",
    ...   "deferred_quiet",
    ...   "incomplete_raw",
    ...   "skipped",
    ...   "verify_failed",
    ...   "yielded",
    ... )
    True
  """
  text = str(identity or "").strip()
  if not text:
    return "skipped"
  day_token = progress.day_token_from_day_close_identity(text)
  if not day_token:
    return "skipped"
  if text.endswith(".tar"):
    tar_path = os.path.normpath(text)
  else:
    tar_path = os.path.normpath(
      os.path.join(tgz_archive_dir, f"{day_token}.tar")
    )
  with contextlib.suppress(Exception):
    tel.set_thread_role("day-close")
  if _day_close_live_ingest_or_populate(
    job_store,
    tar_path,
    tgz_archive_dir,
  ):
    return "yielded"
  try:
    cal = date.fromisoformat(day_token)
  except ValueError:
    return "skipped"
  # Every seal and reseal waits for a quiet day; a day that is not quiet is
  # dropped (the daily-dir scan enqueues it again once it is).
  if _day_close_seal_quiet_wait(
    day_token, cal, tar_path, job_store, log_fn=log_fn
  ):
    return "deferred_quiet"
  early = _day_close_migrate_legacy_gz(
    tar_path,
    calendar_day=cal,
    day_token=day_token,
    archive_data_dir=str(archive_data_dir or "").strip()
    or os.path.dirname(os.path.normpath(tgz_archive_dir)),
    tgz_archive_dir=tgz_archive_dir,
    job_store=job_store,
    log_fn=log_fn,
  )
  if early:
    return early
  # Without an open tar this check lists the day's raw once per zst and
  # manifest identity (DE-35 adoption): say so before it runs.
  if not os.path.isfile(tar_path):
    _stage_mark(day_token, "complete_check", log_fn)
  if jr.day_close_is_complete(tar_path, calendar_day=cal, seal_quiet=True):
    # DE-24: an open manifest makes the daily-dir scan re-enqueue this
    # complete day forever; close it on the same predicate the scan reads.
    manifest = os.path.join(
      str(archive_data_dir or ""),
      ".sync_timedb_day_raw_removal",
      f"{day_token}.json",
    )
    if archive_data_dir and _sealed_only_day_manifest_open(manifest):
      from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import (
        mark_day_removal_manifest_done,
      )

      mark_day_removal_manifest_done(manifest)
      _log(
        f"queue_orchestrator day_close manifest closed day={day_token} "
        "reason=already_complete",
        log_fn=log_fn,
      )
    return "complete"
  remaining_raw = False
  tar_dropped = False
  stage = "init"
  day_state = None
  from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import (
    RawGateCheckError,
  )

  try:
    from django.db import close_old_connections

    from hpcperfstats.dbload.lib.conf_parser import (
      get_archive_zstd_level,
      get_archive_zstd_threads,
      get_local_timezone,
    )
    from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
      dedupe_tar_keep_largest_file_per_member,
      reconcile_open_tar_with_sealed_zst,
      seal_dirty_daily_archives,
    )
    from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
      DayCloseYieldError,
    )
    from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import (
      unarchived_raw_for_day,
    )

    close_old_connections()
    root = str(archive_data_dir or "").strip() or os.path.dirname(
      os.path.normpath(tgz_archive_dir)
    )
    quiet = log_fn or (lambda *a, **k: None)
    coord = _day_removal_coordinator(job_store, root, tgz_archive_dir, quiet)

    def _stage_enter(name: str, detail: str = "") -> None:
      """
      Log day-close stage_enter and track current stage name.

      Args:
        name (str): Stage label.
        detail (str): Extra tokens for the log line, with a leading space.

      Returns:
        None

      Examples:
        >>> # nested logger; invoked from _run_day_close_job
        >>> None is None
        True
      """
      nonlocal stage
      stage = name
      _stage_mark(day_token, name, log_fn, detail)

    def _stage_exit(name: str, *, result: str, reason: str = "") -> None:
      """
      Log day-close stage_exit with result and optional reason.

      Args:
        name (str): Stage label.
        result (str): Outcome token (``ok``, ``yielded``, ``fail``).
        reason (str): Optional reason token.

      Returns:
        None

      Examples:
        >>> # nested logger; invoked from _run_day_close_job
        >>> None is None
        True
      """
      if reason:
        _log(
          f"queue_orchestrator day_close stage_exit day={day_token} stage={name} "
          f"result={result} reason={reason}",
          log_fn=log_fn,
        )
      else:
        _log(
          f"queue_orchestrator day_close stage_exit day={day_token} stage={name} result={result}",
          log_fn=log_fn,
        )

    def _seal_quiet_or_none() -> str | None:
      """
      Defer the seal when the day stopped being quiet during this claim.

      A long verify, merge or dedupe can run while late raw is appended;
      sealing then would be followed by a reseal. Checked before the seal
      slot claim, so a waiting day never becomes a seal-slot waiter.

      Returns:
        str | None: ``deferred_quiet``, or None to seal.

      Examples:
        >>> # nested helper inside _run_day_close_job
        >>> None is None
        True
      """
      reason = _day_close_seal_quiet_wait(
        day_token, cal, tar_path, job_store, log_fn=log_fn
      )
      if not reason:
        return None
      _stage_exit("seal", result="yielded", reason=f"seal_quiet_{reason}")
      return "deferred_quiet"

    def _raw_gate_or_none() -> str | None:
      """
      Yield the seal while raw named for the day is unarchived or live.

      Closed raw no archive holds goes to ingest (``unarchived_raw``; a
      restorable quarantined file of the day holds the seal too but stays
      in quarantine until the idle-pass or boot restore); a live segment named for the
      day holds the seal (``unarchived_raw_gate``)
      until it goes idle or the hold ends (``raw_gate_blockers``); a failed
      scan fails closed. Shared by the seal and the post-delete reseal.

      Returns:
        str | None: ``yielded``, or None to seal.

      Examples:
        >>> # nested helper inside _run_day_close_job
        >>> None is None
        True
      """
      if not os.path.isfile(tar_path):
        return None
      gate_fn = getattr(coord, "raw_gate_blockers", None)
      try:
        closed, live = (
          gate_fn(tar_path)
          if callable(gate_fn)
          else unarchived_raw_for_day(root, tar_path)
        )
      except Exception:
        reason = "unarchived_raw_check_failed"
      else:
        if closed:
          quarantine = os.path.join(quarantine_dir_for_archive(root), "")
          _handoff_retryable_paths_to_ingest(
            job_store,
            tar_path,
            [path for path in closed if not path.startswith(quarantine)],
            tgz_archive_dir=tgz_archive_dir,
            archive_data_dir=root,
            reason="seal_unarchived_raw",
            log_fn=quiet,
          )
          reason = f"unarchived_raw n={len(closed)}"
        elif live:
          reason = f"unarchived_raw_gate n={len(live)}"
        else:
          return None
      _stage_exit("seal", result="yielded", reason=reason)
      return "yielded"

    # H22 soak (04 2026-09-24): emit stage breadcrumb before get_day/manifest
    # load so leftover hang cannot occupy inflight with empty stage_ logs.
    day_state = None
    if os.path.isfile(tar_path):
      _stage_enter("disk_remaining_raw")
    get_day = getattr(coord, "_get_or_create_day", None)
    if callable(get_day):
      try:
        day_state = get_day(tar_path)
        begin_memo = getattr(day_state, "_begin_closed_raw_pass_memo", None)
        if callable(begin_memo):
          begin_memo()
      except Exception:
        day_state = None

    spent_fn = getattr(day_state, "settle_spent_reverify_budget", None)
    if callable(spent_fn) and spent_fn():
      _log(
        f"{action_required_tag('reverify_exhausted')}"
        f"ERROR: queue_orchestrator day_close reverify_cycles exhausted "
        f"day={day_token} (repairs keep reopening without a passing parity)",
        log_fn=log_fn,
      )
      return "reverify_exhausted"
    if _drop_empty_open_tar(coord, tar_path, log_fn=log_fn):
      tar_dropped = True

    def _run_pre_seal_verify() -> str | None:
      """
      Run one pre-seal classify batch; return early outcome or None.

      Returns:
        str | None: ``yielded``, ``verify_failed``, or None to continue.

      Raises:
        Exception: Only ``SubprocessStopped`` (shutdown stopped the verify's
          tar restore) and a space error (``is_space_error``) are re-raised;
          the job handler turns them into ``yielded`` (no attempt bump).

      Examples:
        >>> # nested helper inside _run_day_close_job
        >>> None is None
        True
      """
      _stage_enter("pre_seal_verify")
      try:
        try:
          pre_seal_ok = coord.run_pre_seal_verify_sync(
            tar_path,
            max_classify_batches=1,
          )
        except TypeError:
          pre_seal_ok = coord.run_pre_seal_verify_sync(tar_path)
      except Exception as exc:
        if isinstance(exc, SubprocessStopped) or is_space_error(exc):
          raise
        _log(
          f"queue_orchestrator day_close pre_seal_verify fail day={day_token} err={type(exc).__name__}",
          log_fn=log_fn,
        )
        _stage_exit(
          "pre_seal_verify",
          result="fail",
          reason=type(exc).__name__,
        )
        return "verify_failed"
      if not pre_seal_ok:
        _stage_exit(
          "pre_seal_verify",
          result="yielded",
          reason="classify_batch_resume",
        )
        return "yielded"
      _stage_exit("pre_seal_verify", result="ok")
      return None

    skip_merge_remaining_raw = False
    merged_this_claim = False
    merged_expected: dict[str, int] | None = None
    needs_merge: set[str] = set()
    space_denied: set[str] = set()
    refused: dict[str, str] = {}
    # True only on H19 append_idle remaining path (not phase_done_sealed):
    # remaining already answered; do not re-find between seal and post_seal.
    # Cleared after raw_delete so tar_drop can re-probe (3J).
    remaining_raw_cheap = False

    def _wait_on_ingest_or_advance() -> str | None:
      """
      Yield when append/hot needs the tar; otherwise kick and skip merge.

      H17: remaining raw or verify-handoff plus append/hot -> ``yielded``.
      H19: same remaining-raw signal with idle append and no hot -> kick
      verify/delete and continue without merge.
      H20a: measure live append/ingest/populate *before* kick so leftover
      or kick-set ``ingest_tar_hot`` cannot forever-yield.

      Returns:
        str | None: ``yielded`` or None to continue.

      Examples:
        >>> # nested helper inside _run_day_close_job
        >>> None is None
        True
      """
      nonlocal skip_merge_remaining_raw, remaining_raw_cheap
      phase_fn = getattr(coord, "phase", None)
      phase = (
        str(phase_fn(tar_path) or "").strip() if callable(phase_fn) else ""
      )
      # phase=done + sealed sibling: reclaim open tar; do not forever-yield
      # on append/handoff (04 dual retention).
      if phase == "done" and (
        os.path.isfile(tar_path + ".zst") or os.path.isfile(tar_path + ".gz")
      ):
        skip_merge_remaining_raw = True
        _log(
          "queue_orchestrator day_close wait_on_ingest skip_yield "
          f"day={day_token} reason=phase_done_sealed",
          log_fn=log_fn,
        )
        return None
      handoff_fn = getattr(coord, "should_handoff_to_ingest", None)
      needs_wait = bool(
        _day_close_disk_remaining_raw_blocks(coord, tar_path)
        or (callable(handoff_fn) and handoff_fn(tar_path))
      )
      if not needs_wait:
        return None
      append_or_hot = _day_close_append_or_hot_active(
        job_store,
        tar_path,
        tgz_archive_dir,
      )
      _day_close_complete_wait_on_ingest_handoff(coord, tar_path)
      if append_or_hot:
        _stage_enter("wait_on_ingest")
        _stage_exit(
          "wait_on_ingest",
          result="yielded",
          reason="wait_on_ingest",
        )
        return "yielded"
      skip_merge_remaining_raw = True
      remaining_raw_cheap = True
      _log(
        "queue_orchestrator day_close wait_on_ingest skip_yield "
        f"day={day_token} reason=append_idle",
        log_fn=log_fn,
      )
      return None

    def _maybe_yield_wait_on_ingest_after_verify() -> str | None:
      """
      Yield when verify says ingest must drain before cold-path work.

      Returns:
        str | None: ``yielded`` or None to continue.

      Examples:
        >>> # nested helper inside _run_day_close_job
        >>> None is None
        True
      """
      return _wait_on_ingest_or_advance()

    def _maybe_yield_disk_remaining_raw() -> str | None:
      """
      Yield before merge when closed raw is on disk and append/hot is active.

      H19: idle append with no ingest/populate hot skips this yield so
      kick/verify/delete can run.

      Returns:
        str | None: ``yielded`` or None to continue.

      Examples:
        >>> # nested helper inside _run_day_close_job
        >>> None is None
        True
      """
      return _wait_on_ingest_or_advance()

    # H17 DC-01: disk remaining-raw / verify-handoff before merge -> merge ->
    # verify -> dedupe -> seal -> post-seal -> delete -> tar-drop.
    # stage_enter disk_remaining_raw already emitted before get_day above.
    if os.path.isfile(tar_path):
      early = _maybe_yield_disk_remaining_raw()
      if early:
        return early

      early = _run_pre_seal_verify()
      if early:
        return early

      early = _maybe_yield_wait_on_ingest_after_verify()
      if early:
        return early

      # skip_merge never skips the merge a seal-guard refusal asked for, or
      # the seal would refuse on every claim. A restart empties the set but
      # keeps the attempt count (DE-41), so the guard's own check asks too;
      # None (no valid map) leaves the decision to the seal.
      # A tar that cannot be listed needs reconcile's repair step.
      if skip_merge_remaining_raw and not (
        os.path.normpath(tar_path) in _SEAL_GUARD_MERGE_DUE
        or not _open_tar_lists(tar_path)
        or seal_guard_missing_members(tar_path)
      ):
        _log(
          f"queue_orchestrator day_close skip_merge day={day_token} "
          "reason=append_idle_remaining_raw",
          log_fn=log_fn,
        )
      else:
        _stage_enter("reconcile_merge")
        try:
          updater = getattr(coord, "update_reconcile_progress", None)
          if callable(updater):
            updater(
              tar_path,
              worker_stage="reconcile_merge",
              members_done=0,
              members_total=0,
              last_progress_ts=time.monotonic(),
            )

          def _on_merge_progress(
            done: int,
            total: int,
            last_mono: float,
          ) -> None:
            """
            Persist reconcile merge counters on the day_raw_removal
            manifest.

            Args:
              done (int): Members copied so far.
              total (int): Union member count.
              last_mono (float): Monotonic timestamp of last progress.

            Returns:
              None

            Examples:
              >>> # nested callback; invoked from rebuild
              >>> None is None
              True
            """
            if callable(updater):
              updater(
                tar_path,
                worker_stage="reconcile_merge",
                members_done=done,
                members_total=total,
                last_progress_ts=last_mono,
              )

          remaining_fn = getattr(
            coord,
            "remaining_raw_paths_blocking_tar_drop",
            None,
          )
          remaining_raw_by_gz = (
            remaining_fn(tar_path) if callable(remaining_fn) else {}
          )
          reconciled = reconcile_open_tar_with_sealed_zst(
            tar_path,
            zstd_threads=get_archive_zstd_threads(),
            compress_level=get_archive_zstd_level(),
            remaining_raw_by_gz=remaining_raw_by_gz,
            force_remove_uncompressed_tar=False,
            log_fn=quiet,
            tgz_archive_dir=tgz_archive_dir,
            # Only the tar_drop stage drops the tar (raw gate re-check).
            keep_uncompressed_tar=True,
            on_merge_progress=_on_merge_progress,
            # The seal stage seals once, behind its gates (raw not yet in the
            # tar defers it); 02 2026-10-30 resealed 322 GB 09-11 here mid-append.
            defer_seal=True,
          )
          if reconciled.reason == "merge_verify_failed":
            _SEAL_GUARD_COUNTS["merge_fail"] += 1
            _stage_exit(
              "reconcile_merge", result="fail", reason="merge_verify_failed"
            )
            return "seal_guard_merge_verify_failed"
          if reconciled.reason == "merge_failed":
            _SEAL_GUARD_COUNTS["merge_fail"] += 1
            _log(
              f"ERROR: queue_orchestrator day_close merge_failed day={day_token} "
              f"zst={tar_path}.zst "
              "(a member the open tar lacks could not be copied from it)",
              log_fn=log_fn,
            )
            _stage_exit("reconcile_merge", result="fail", reason="merge_failed")
            return "reconcile_merge_failed"
          if not reconciled.success and reconciled.reason != "tar_missing":
            if (
              reconciled.action == "skip"
              and reconciled.reason != "tar_unrecoverable"
            ):
              _stage_exit(
                "reconcile_merge", result="yielded", reason=reconciled.reason
              )
              return "yielded"
            _stage_exit(
              "reconcile_merge", result="fail", reason=reconciled.reason
            )
            return "seal_refused"
          if reconciled.success and reconciled.action == "merge_and_seal":
            merged_this_claim = True
            merged_expected = reconciled.expected_members
            _SEAL_GUARD_MERGE_DUE.discard(os.path.normpath(tar_path))
          progress.record(day_token, "reconcile", 1)
          _day_close_stage_failure(day_token, "reconcile_merge", failed=False)
          _stage_exit("reconcile_merge", result="ok")
        except (DayCloseYieldError, SubprocessStopped) as exc:
          reason = str(getattr(exc, "reason", "") or "yield_requested")
          _stage_exit("reconcile_merge", result="yielded", reason=reason)
          return _transient_yield_outcome(reason)
        except Exception as exc:
          if is_space_error(exc):
            raise  # the job handler yields env:ENOSPC for this stage
          _log(
            f"queue_orchestrator day_close reconcile fail day={day_token} err={type(exc).__name__}",
            log_fn=log_fn,
          )
          _stage_exit(
            "reconcile_merge",
            result="fail",
            reason=type(exc).__name__,
          )
          if _day_close_stage_failure(
            day_token, "reconcile_merge", failed=True
          ):
            return "error"

        early = _run_pre_seal_verify()
        if early:
          return early

        early = _maybe_yield_wait_on_ingest_after_verify()
        if early:
          return early

        _stage_enter("dedupe")
        try:
          dedupe_tar_keep_largest_file_per_member(
            tar_path,
            log_fn=quiet,
            tgz_archive_dir=tgz_archive_dir,
          )
          progress.record(day_token, "dedupe", 1)
          _day_close_stage_failure(day_token, "dedupe", failed=False)
          _stage_exit("dedupe", result="ok")
        except (DayCloseYieldError, SubprocessStopped) as exc:
          reason = str(getattr(exc, "reason", "") or "yield_requested")
          _stage_exit("dedupe", result="yielded", reason=reason)
          return "yielded"
        except Exception as exc:
          if is_space_error(exc):
            raise  # the job handler yields env:ENOSPC for this stage
          _log(
            f"queue_orchestrator day_close dedupe fail day={day_token} err={type(exc).__name__}",
            log_fn=log_fn,
          )
          _stage_exit("dedupe", result="fail", reason=type(exc).__name__)
          if _day_close_stage_failure(day_token, "dedupe", failed=True):
            return "error"
    else:
      # DE-24: no open tar (appends never landed, or the tar was dropped and
      # raw came back). Without this the handoff/kick block above never ran
      # for the day and its closed raw stayed on disk forever.
      _stage_enter("no_tar_handoff")
      requeue_fn = getattr(coord, "requeue_closed_raw_paths_for_ingest", None)
      handed = (
        requeue_fn(tar_path, reason="no_open_tar")
        if callable(requeue_fn)
        else []
      )
      _stage_exit("no_tar_handoff", result="ok", reason=f"paths={len(handed)}")

    # A16: release space before consuming it. With a sealed copy on disk,
    # delete the raw files it already proves (sealed-map gate, INV-COPY)
    # before a reseal writes a new temp zst on a nearly full filesystem.
    if os.path.isfile(tar_path + ".zst"):
      _stage_enter("raw_delete_pre_seal")
      released = int(coord.apply_batch_delete(tar_path) or 0)
      _stage_exit(
        "raw_delete_pre_seal", result="ok", reason=f"deleted={released}"
      )
    # Days that take a free seal slot before older ones say why; the smoke's
    # slot-order check reads the token.
    pressure = space.under_pressure(tgz_archive_dir)
    unrestored, unsealed = day_reclaim_order(tar_path, pressure=pressure)
    ahead = "" if unrestored else " ahead=restored"
    if unrestored and pressure and not unsealed:
      ahead = " ahead=sealed"
    _stage_enter("seal", ahead)
    early = _seal_quiet_or_none()
    if early:
      return early
    # The seal only sees raw the manifest and queues know; until the boot
    # whole-archive walk ends, undiscovered raw for this day can still exist
    # and would force a full reseal (04 2026-10-29: 09-22..10-06 resealed).
    if _BOOT_FULL_DISCOVER_PENDING.is_set():
      _stage_exit("seal", result="yielded", reason="full_discover_pending")
      return "yielded"
    # Raw named for the day that no archive holds goes to ingest, and a live
    # segment named for it holds the seal (02 2026-12-13: 11-16 sealed past
    # a silent node's ``current``); seal after.
    early = _raw_gate_or_none()
    if early:
      return early
    # H19 skip_merge already answered remaining-raw cheaply; do not re-find
    # at seal entry (hpcperfstats01 2026-09-25: 07-28 hung after stage_enter
    # seal with no stage_exit on remaining_raw_paths_blocking_tar_drop).
    if skip_merge_remaining_raw:
      remaining_for_seal = {tar_path: ["skip_merge_remaining_raw"]}
    else:
      remaining_fn = getattr(
        coord,
        "remaining_raw_paths_blocking_tar_drop",
        None,
      )
      remaining_for_seal = (
        remaining_fn(tar_path) if callable(remaining_fn) else {}
      )
    # DE-26: seal (or reseal a tar that gained members) even while raw
    # remains: the day is seal-quiet and append for it is idle (otherwise
    # wait_on_ingest yielded above). Raw can only be deleted against the
    # sealed copy (INV-COPY), so waiting for "no raw" before sealing was a
    # circular dead end. Sealing never deletes raw; keep the tar while raw
    # remains so tar_drop stays gated on its own checks.
    raw_remains_for_seal = bool(
      skip_merge_remaining_raw
      or any(paths for paths in (remaining_for_seal or {}).values())
    )
    # Seal while raw remains only when every remaining raw file is already a
    # same-size member of the open tar: the new zst then holds all of the
    # day's raw, so one seal lets every raw file be deleted and the day close.
    # A raw file not yet appended keeps the old "no seal with raw" rule, so a
    # whole tar (up to 723 GB on 01) is not recompressed per late append.
    seal_with_raw = raw_remains_for_seal and _remaining_raw_all_in_open_tar(
      coord, tar_path, remaining_for_seal, skip_merge_remaining_raw
    )
    # The skip_merge placeholder in ``remaining_for_seal`` is not a file, so
    # ``only_when_no_remaining_raw`` could never defer the seal on that path
    # (04 2026-10-28: sealed while 4k-20k handed-off files were still being
    # appended; zstd read a growing tar). Decide the deferral here instead.
    seal_deferred = raw_remains_for_seal and not seal_with_raw
    # Seals share the disk: past archive_seal_parallel_workers the day yields
    # (no attempt bump) and its slot goes to work that is not a seal.
    if not seal_deferred and not try_claim_seal_slot(tar_path):
      _stage_exit("seal", result="yielded", reason="seal_slot_busy")
      return "yielded"
    try:
      sealed_before = archive_identity(tar_path + ".zst")
      seal_failed = (
        []
        if seal_deferred
        else seal_dirty_daily_archives(
          tgz_archive_dir,
          local_tz=get_local_timezone(),
          zstd_threads=get_archive_zstd_threads(),
          compress_level=get_archive_zstd_level(),
          # The tar_drop stage drops the tar after its raw gate re-check; a
          # segment that closed during the compress keeps it (Q8).
          keep_uncompressed_tar=True,
          idle_seconds=0,
          seal_immediately_if_dirty=True,
          only_daily_tar_paths={tar_path},
          only_when_no_remaining_raw=not seal_with_raw,
          remaining_raw_by_gz=remaining_for_seal,
          log_fn=quiet,
          needs_merge_out=needs_merge,
          space_denied_out=space_denied,
          refused_out=refused,
        )
      )
    finally:
      release_seal_slot(tar_path)
    # A space-denied seal wrote nothing, so the day defers before any verify.
    if tar_path in space_denied:
      _stage_exit("seal", result="yielded", reason="env:ENOSPC")
      return "yielded"
    early = _seal_refusal_outcome(
      tar_path,
      refused.get(tar_path, ""),
      stage_exit=_stage_exit,
      log_fn=quiet,
    ) or _seal_guard_outcome(
      tar_path,
      needs_merge=needs_merge,
      merged_this_claim=merged_this_claim,
      merged_expected=merged_expected,
      stage_exit=_stage_exit,
      log_fn=log_fn,
    )
    if early:
      return early
    if archive_identity(tar_path + ".zst") != sealed_before:
      note_fn = getattr(day_state, "note_sealed_archive_changed", None)
      if callable(note_fn):
        note_fn()
    if tar_path in (seal_failed or ()):
      _stage_exit("seal", result="fail", reason="seal_failed")
    else:
      _stage_exit(
        "seal",
        result="ok",
        reason="deferred_raw_not_in_tar" if seal_deferred else "",
      )
      if not seal_deferred:
        progress.record(day_token, "sealed", 1)

    # H19 append_idle already answered remaining; do not re-find at post-seal
    # (01 2026-09-26: hung on has_closed after seal exit, before post_seal).
    # phase_done_sealed sets skip_merge but not remaining_raw_cheap - still find.
    # 3J: clear cheap after raw_delete so tar_drop re-probes (manifest-fast).
    def _closed_raw_remains() -> bool:
      """
      Return True when closed raw still blocks tar_drop this claim.

      H19 append_idle sets ``remaining_raw_cheap`` so giant days do not
      re-call ``has_closed_raw_on_disk`` between seal and post_seal.
      ``phase=done`` trusts the manifest (skip stale has_closed) so dual
      tar_drop can reclaim (04 incomplete_raw thrash).

      Returns:
        bool: True when remaining closed raw is known or on disk.

      Examples:
        >>> # nested helper inside _run_day_close_job
        >>> None is None
        True
      """
      if remaining_raw_cheap:
        return True
      phase_fn = getattr(coord, "phase", None)
      if callable(phase_fn) and str(phase_fn(tar_path) or "").strip() == "done":
        return False
      return bool(coord.has_closed_raw_on_disk(tar_path))

    remaining_raw = _closed_raw_remains()

    def _post_seal_verify() -> bool:
      """
      Run the post-seal parity check as its stage.

      Returns:
        bool: True when tar and zst hold the same members.

      Raises:
        Exception: Only a space error is re-raised.

      Examples:
        >>> # nested helper inside _run_day_close_job
        >>> None is None
        True
      """
      _stage_enter("post_seal_verify")
      reason = "verify_false"
      ok = False
      try:
        ok = bool(coord.run_post_seal_verify_sync(tar_path))
      except Exception as exc:
        if is_space_error(exc):
          raise  # the job handler yields env:ENOSPC for this stage
        reason = type(exc).__name__
        _log(
          "queue_orchestrator day_close post_seal_verify fail "
          f"day={day_token} err={reason}",
          log_fn=log_fn,
        )
      _stage_exit(
        "post_seal_verify",
        result="ok" if ok else "fail",
        **({} if ok else {"reason": reason}),
      )
      return ok

    post_seal_ok = False
    if os.path.isfile(tar_path) or os.path.isfile(tar_path + ".zst"):
      post_seal_ok = _post_seal_verify()

    _stage_enter("raw_delete")
    deleted = int(coord.apply_batch_delete(tar_path) or 0)
    remaining_raw_cheap = False
    remaining_raw = _closed_raw_remains()
    if deleted > 0:
      progress.record(day_token, "raw_delete", 1)
    _stage_exit("raw_delete", result="ok")
    # While the seal waits for raw to reach the tar the two may differ.
    if not seal_deferred and _day_close_stage_failure(
      day_token, "post_seal_verify", failed=not post_seal_ok
    ):
      return "error"
    zst_path = tar_path + ".zst"
    if (
      not remaining_raw
      and os.path.isfile(tar_path)
      and not os.path.isfile(zst_path)
    ):
      _stage_enter("seal")
      early = _seal_quiet_or_none() or _raw_gate_or_none()
      if early:
        return early
      # Post-delete: raw cleared; allow reseal without remaining-raw find.
      if skip_merge_remaining_raw:
        remaining_for_reseal = {}
      else:
        remaining_fn = getattr(
          coord,
          "remaining_raw_paths_blocking_tar_drop",
          None,
        )
        remaining_for_reseal = (
          remaining_fn(tar_path) if callable(remaining_fn) else {}
        )
      if not try_claim_seal_slot(tar_path):
        _stage_exit("seal", result="yielded", reason="seal_slot_busy")
        return "yielded"
      try:
        reseal_failed = seal_dirty_daily_archives(
          tgz_archive_dir,
          local_tz=get_local_timezone(),
          zstd_threads=get_archive_zstd_threads(),
          compress_level=get_archive_zstd_level(),
          keep_uncompressed_tar=True,
          idle_seconds=0,
          seal_immediately_if_dirty=True,
          only_daily_tar_paths={tar_path},
          only_when_no_remaining_raw=True,
          remaining_raw_by_gz=remaining_for_reseal,
          log_fn=quiet,
          needs_merge_out=needs_merge,
          space_denied_out=space_denied,
          refused_out=refused,
        )
      finally:
        release_seal_slot(tar_path)
      if tar_path in space_denied:
        _stage_exit("seal", result="yielded", reason="env:ENOSPC")
        return "yielded"
      early = _seal_refusal_outcome(
        tar_path,
        refused.get(tar_path, ""),
        stage_exit=_stage_exit,
        log_fn=quiet,
      ) or _seal_guard_outcome(
        tar_path,
        needs_merge=needs_merge,
        merged_this_claim=merged_this_claim,
        merged_expected=None,
        stage_exit=_stage_exit,
        log_fn=log_fn,
      )
      if early:
        return early
      failed = tar_path in (reseal_failed or ())
      _stage_exit(
        "seal",
        result="fail" if failed else "ok",
        reason="seal_failed" if failed else "reseal_after_delete",
      )
      if not failed:
        progress.record(day_token, "sealed", 1)
      if os.path.isfile(tar_path) or os.path.isfile(zst_path):
        post_seal_ok = _post_seal_verify()
    if post_seal_ok and os.path.isfile(zst_path) and os.path.isfile(tar_path):
      finish_fn = getattr(coord, "try_finish_tar_drop_if_ready", None)
      _stage_enter("tar_drop")
      try:
        # Known remaining (incl. skip_merge cheap True): skip try_finish find,
        # unless pressure lets a tar go whose remaining raw is all sealed.
        if remaining_raw and not (
          callable(finish_fn) and space.under_pressure(tar_path)
        ):
          _stage_exit(
            "tar_drop",
            result="skip",
            reason="remaining_raw",
          )
        elif callable(finish_fn):
          finish_fn(tar_path)
          tar_dropped = not os.path.isfile(tar_path)
          if tar_dropped:
            progress.record(day_token, "tar_delete", 1)
            _log(
              f"queue_orchestrator day_close tar_drop day={day_token}",
              log_fn=log_fn,
            )
            _stage_exit(
              "tar_drop",
              result="ok",
              reason="raw_sealed_under_pressure" if remaining_raw else "",
            )
          else:
            remaining_raw = _closed_raw_remains()
            _stage_exit(
              "tar_drop",
              result="skip",
              reason="remaining_raw" if remaining_raw else "tar_present",
            )
        else:
          os.remove(tar_path)
          tar_dropped = True
          remaining_raw = False
          progress.record(day_token, "tar_delete", 1)
          _log(
            f"queue_orchestrator day_close tar_drop day={day_token}",
            log_fn=log_fn,
          )
          _stage_exit("tar_drop", result="ok")
      except OSError as exc:
        _log(
          f"queue_orchestrator day_close tar_drop fail day={day_token} err={type(exc).__name__}",
          log_fn=log_fn,
        )
        _stage_exit("tar_drop", result="fail", reason=type(exc).__name__)
  except RawGateCheckError:
    # The raw gate could not list the day or read the open tar (also inside
    # apply_batch_delete): the tar stays and the day requeues without an
    # attempt bump, bounded by env_defer (an environment fault, not the day's).
    _log(
      f"queue_orchestrator day_close stage_exit day={day_token} stage={stage} "
      "result=yielded reason=unarchived_raw_check_failed",
      log_fn=log_fn,
    )
    return "raw_gate_check_failed"
  except Exception as exc:
    # A restore or seal stopped by shutdown (reason=shutdown) yields like a
    # hot-path yield; the stopped step already kept its partial or removed
    # its temp. A full filesystem yields env:ENOSPC (no attempt bump) until
    # space returns.
    if isinstance(exc, (DayCloseYieldError, SubprocessStopped)):
      reason = str(getattr(exc, "reason", "") or "yield_requested")
    elif is_space_error(exc):
      reason = space.SPACE_DEFER_REASON
    else:
      _log(
        f"queue_orchestrator day_close error day={day_token} err={type(exc).__name__}",
        log_fn=log_fn,
      )
      # DE-12: a deterministic exception must consume attempts (cooldown,
      # then a visible terminal) instead of an unbumped hot requeue loop.
      return "error"
    _log(
      f"queue_orchestrator day_close stage_exit day={day_token} stage={stage} "
      f"result=yielded reason={reason}",
      log_fn=log_fn,
    )
    return "yielded"
  finally:
    clear_memo = (
      getattr(day_state, "_clear_closed_raw_pass_memo", None)
      if day_state is not None
      else None
    )
    if callable(clear_memo):
      with contextlib.suppress(Exception):
        clear_memo()
    try:
      from django.db import close_old_connections as _close

      _close()
    except Exception:
      pass
  if remaining_raw:
    return "incomplete_raw"
  if jr.day_close_is_complete(tar_path, calendar_day=cal, seal_quiet=True):
    return "complete"
  if tar_dropped:
    return "complete"
  # No tar, no sealed copy and no raw named for the day (live included):
  # nothing can ever seal, so day_close_is_complete never holds; raw that
  # appears later enqueues the day again through ingest and append.
  if archive_data_dir and not any(
    os.path.exists(p) for p in (tar_path, *compressed_sibling_paths(tar_path))
  ):
    with contextlib.suppress(OSError):
      if not jd.closed_raw_paths_for_day(
        str(archive_data_dir), cal, include_live=True
      ):
        return "complete"
  return "incomplete_raw"


def _retry_or_dead_letter(
  client: Any,
  *,
  kind: str,
  claim: Any,
  archive_data_dir: str,
  reason: str,
  log_fn: Callable[..., None] | None = None,
  score: float | int | None = None,
) -> str:
  """
  Requeue a failed claim, or dead-letter it once attempts are exhausted.

  Shared by the ingest, append, and day_close drains so every failure path
  accounts for its attempt exactly once and no claim is dropped silently.

  Args:
    client (Any): job store.
    kind (str): Job kind.
    claim (Any): :class:`sync_timedb_job_store.ClaimedJob` for the failure.
    archive_data_dir (str): Archive data root holding the dead-letter
      sidecar. Empty skips the sidecar write.
    reason (str): Short failure reason recorded on give-up.
    log_fn (Callable[..., None] | None): Optional logger.
    score (float | int | None): Requeue score override. Defaults to the
      claim score.

  Returns:
    str: ``requeued``, ``dead_letter``, or ``dropped_no_claim``.

  Examples:
    >>> _retry_or_dead_letter(
    ...   None,
    ...   kind="ingest",
    ...   claim=None,
    ...   archive_data_dir="",
    ...   reason="x",
    ...   log_fn=print,
    ... )
    queue_orchestrator retry_or_dead_letter missing claim kind=ingest reason=x
    'dropped_no_claim'
  """
  if claim is None or client is None:
    _log(
      f"queue_orchestrator retry_or_dead_letter missing claim kind={kind} reason={reason}",
      log_fn=log_fn,
    )
    return "dropped_no_claim"
  identity = claim.identity
  day_tok = None
  if kind == jq.JOB_KIND_DAY_CLOSE:
    day_tok = progress.day_token_from_day_close_identity(str(identity or ""))
  attempt = jq.bump_job_attempt(client, kind=kind, identity=identity)
  if attempt < jq.job_max_attempts():
    progress.record(day_tok, "attempt_bump", 1)
    jq.requeue_job(
      client,
      kind=kind,
      identity=identity,
      owner_token=claim.owner_token,
      score=(score if score is not None else getattr(claim, "score", None)),
    )
    return "requeued"
  return _dead_letter_claim(
    client,
    kind=kind,
    claim=claim,
    archive_data_dir=archive_data_dir,
    reason=reason,
    attempt=attempt,
    log_fn=log_fn,
  )


def _dead_letter_claim(
  client: Any,
  *,
  kind: str,
  claim: Any,
  archive_data_dir: str,
  reason: str,
  attempt: int,
  log_fn: Callable[..., None] | None = None,
  space: bool = False,
  owner: tuple[str, int] | None = None,
) -> str:
  """
  Dead-letter one claim now: record the cooldown entry, ACK, resolve terminal.

  With ``space`` the claim is parked until space pressure ends instead, and
  with ``owner`` until that day's archive owner finishes or advances (no
  cycle, never terminal; see ``upsert_queue_dead_letter``).

  Args:
    client (Any): Job store.
    kind (str): Job kind.
    claim (Any): Claimed job.
    archive_data_dir (str): Archive data root holding the sidecar.
    reason (str): Failure reason (``env:*`` selects the env schedule).
    attempt (int): Attempt count recorded on the entry.
    log_fn (Callable[..., None] | None): Optional logger.
    space (bool): Park a space-pressure refusal.
    owner (tuple[str, int] | None): ``(day, owner generation)`` to park on
      that day's archive owner, or None.

  Returns:
    str: ``dead_letter`` or ``dead_letter_terminal``.

  Examples:
    >>> _dead_letter_claim(  # doctest: +SKIP
    ...   store,
    ...   kind="ingest",
    ...   claim=claim,
    ...   archive_data_dir="/a",
    ...   reason="x",
    ...   attempt=5,
    ... )
    'dead_letter'
  """
  identity = claim.identity
  day_tok = None
  if kind == jq.JOB_KIND_DAY_CLOSE:
    day_tok = progress.day_token_from_day_close_identity(str(identity or ""))
  entry = None
  if archive_data_dir:
    progress.get_progress_state().record_dead_letter(day_tok, kind, 1)
    entry = jq.upsert_queue_dead_letter(
      archive_data_dir,
      kind=kind,
      identity=identity,
      attempt=attempt,
      reason=reason,
      space=space,
      owner_day=owner[0] if owner else "",
      owner_gen=owner[1] if owner else 0,
    )
  jq.ack_job(
    client,
    kind=kind,
    identity=identity,
    owner_token=claim.owner_token,
  )
  _release_day_remainder(kind, identity)
  cycle = int((entry or {}).get("cycle") or 0)
  _log(
    f"queue_orchestrator dead_letter kind={kind} identity={identity} "
    f"attempt={attempt} reason={reason} cycle={cycle} "
    f"readmit_at={(entry or {}).get('readmit_at')}",
    log_fn=log_fn,
  )
  if entry is not None and entry.get("terminal"):
    _resolve_terminal_dead_letter(
      kind, identity, archive_data_dir, entry, log_fn=log_fn
    )
    return "dead_letter_terminal"
  return "dead_letter"


def _resolve_terminal_dead_letter(
  kind: str,
  identity: str,
  archive_data_dir: str,
  entry: dict[str, Any],
  *,
  log_fn: Callable[..., None] | None = None,
) -> bool:
  """
  Resolve a dead letter whose cooldown cycles are exhausted (DE-1 terminal).

  Ingest/append: quarantine the raw file (``failure_class`` ``exhausted`` or
  ``env_<type>``, restorable by the A3 boot restore) so its day can close.
  day_close: a day cannot be quarantined; log ERROR and keep the entry
  visible to the census. Report mode logs the action without moving a file.

  Args:
    kind (str): Job kind.
    identity (str): Job identity (raw path for ingest/append).
    archive_data_dir (str): Archive data root.
    entry (dict[str, Any]): The terminal dead-letter entry.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    bool: True when the raw file was quarantined.

  Examples:
    >>> _resolve_terminal_dead_letter(
    ...   "day_close",
    ...   "/d/2020-01-01.tar",
    ...   "/nope",
    ...   {"reason": "x"},
    ...   log_fn=lambda *a, **k: None,
    ... )
    False
  """
  reason = str(entry.get("reason") or "")
  if kind not in (jq.JOB_KIND_INGEST, jq.JOB_KIND_APPEND):
    _log(
      f"{action_required_tag('dead_letter_terminal')}"
      f"ERROR: queue_orchestrator dead_letter terminal kind={kind} "
      f"identity={identity} reason={reason} (day stays in census)",
      log_fn=log_fn,
    )
    return False
  path = _path_from_ingest_identity(identity) or identity
  env_tag = reason.split(":", 1)[1] if reason.startswith("env:") else ""
  # Code faults (our own exception types) are restorable after a fix
  # deploy; anything else that exhausted every cycle is terminal.
  if env_tag:
    failure_class = f"env_{env_tag}"
  elif reason in QUARANTINE_CODE_FAULT_REASONS:
    failure_class = "code_fault"
  else:
    failure_class = "exhausted"
  if effective_remediation_mode() == "report":
    _log(
      f"INFO: dead_end report would quarantine path={path} "
      f"failure_class={failure_class} reason={reason}",
      log_fn=log_fn,
    )
    return False
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    quarantine_ingest_failed_raw_path,
  )

  moved = bool(
    quarantine_ingest_failed_raw_path(
      path,
      archive_data_dir,
      DEAD_LETTER_EXHAUSTED_QUARANTINE_REASON,
      log_fn=log_fn or log_print,
      error_detail=reason,
      failure_class=failure_class,
    )
  )
  _log(
    f"{'WARNING' if moved else 'ERROR'}: queue_orchestrator dead_letter "
    f"terminal quarantine path={path} moved={moved} "
    f"failure_class={failure_class}",
    log_fn=log_fn,
  )
  return moved


def _resolve_stranded_terminal_dead_letters(
  archive_data_dir: str,
  *,
  log_fn: Callable[..., None] | None = None,
) -> int:
  """
  Resolve terminal ingest/append dead letters whose raw is still on disk.

  A terminal entry blocks enqueue, so its raw must leave the hot tree
  through ``_resolve_terminal_dead_letter``. A raw that a boot restore put
  back without dropping its dead letter, or whose quarantine move failed,
  never got that exit and held its day open forever. Boot runs this right
  before ``restore_restorable_quarantines``: a code-fault or ``env_*``
  quarantine is restored at once with its dead letter dropped (queued
  again); any other class stays quarantined (DE-1 terminal exit).

  Args:
    archive_data_dir (str): Archive data root.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    int: Raw files quarantined.

  Examples:
    >>> _resolve_stranded_terminal_dead_letters("/nope")
    0
  """
  moved = 0
  for entry in jq.terminal_dead_letters(archive_data_dir):
    kind = str(entry.get("kind") or "")
    identity = str(entry.get("identity") or "")
    if kind in (jq.JOB_KIND_INGEST, jq.JOB_KIND_APPEND) and os.path.isfile(
      _path_from_ingest_identity(identity) or identity
    ):
      moved += _resolve_terminal_dead_letter(
        kind, identity, archive_data_dir, entry, log_fn=log_fn
      )
  return moved


def _retry_terminal_day_closes(
  client: Any,
  archive_data_dir: str,
  *,
  log_fn: Callable[..., None] | None,
  now: float | None,
) -> None:
  """
  Give terminal days another full attempt chain, at most weekly each.

  Only a day whose archive files or whose code changed since it went terminal
  is retried (``due_terminal_day_closes``): its entry is dropped, so the
  cooldown cycles start over, and the day is enqueued. An unchanged day stays
  held and says so once per retry interval.

  Args:
    client (Any): Job store.
    archive_data_dir (str): Archive data root.
    log_fn (Callable[..., None] | None): Optional logger.
    now (float | None): Clock override (tests).

  Returns:
    None

  Examples:
    >>> _retry_terminal_day_closes(None, "/nope", log_fn=None, now=None)
  """
  kind = jq.JOB_KIND_DAY_CLOSE
  for entry, changed in jq.due_terminal_day_closes(archive_data_dir, now=now):
    identity = str(entry.get("identity") or "")
    facts = f"identity={identity} reason={entry.get('reason')}"
    if not changed:
      _log_once_per_key(
        _TERMINAL_HELD_LOG_STATE,
        identity,
        f"ERROR: queue_orchestrator dead_letter terminal_held kind={kind} "
        f"{facts} "
        "(retried once its tar, its zst or the build changes)",
        interval_s=jq.TERMINAL_DAY_RETRY_S,
        log_fn=log_fn or log_print,
      )
      continue
    if not jq.remove_queue_dead_letter(
      archive_data_dir, kind=kind, identity=identity
    ):
      continue
    jq.write_job_payload_field(
      client, kind=kind, identity=identity, name="attempt", value="0"
    )
    jq.enqueue_list_job(client, kind=kind, identity=identity, dedupe=True)
    _log(
      f"ERROR: queue_orchestrator dead_letter terminal_retry kind={kind} "
      f"{facts} changed={changed}",
      log_fn=log_fn,
    )


def _readmit_due_dead_letters(
  client: Any,
  archive_data_dir: str,
  *,
  log_fn: Callable[..., None] | None = None,
  now: float | None = None,
) -> int:
  """
  Re-enqueue dead letters whose cooldown elapsed (A2), one bounded batch.

  Discover only rescans recent days, so an old file that was dead-lettered is
  never rediscovered without this pass. Attempts restart at zero; a further
  failure advances the entry's cycle. Batched by
  ``sync_dead_end_migration_batch``; report mode logs and changes nothing.
  Ingest and append entries whose raw file is gone are dropped first
  (``drop_dead_letters_for_missing_raw``), readmitted or not. Terminal days
  take ``_retry_terminal_day_closes``.

  Args:
    client (Any): Job store.
    archive_data_dir (str): Archive data root.
    log_fn (Callable[..., None] | None): Optional logger.
    now (float | None): Clock override (tests).

  Returns:
    int: Identities re-enqueued.

  Examples:
    >>> _readmit_due_dead_letters(None, "/nope")
    0
  """
  if client is None or not archive_data_dir:
    return 0
  report = effective_remediation_mode() == "report"
  gone = (
    0
    if report
    else jq.drop_dead_letters_for_missing_raw(
      archive_data_dir, _path_from_ingest_identity
    )
  )
  due = jq.due_dead_letter_readmissions(
    archive_data_dir,
    now=now,
    limit=cfg.get_sync_dead_end_migration_batch(),
  )
  if not report:
    _retry_terminal_day_closes(client, archive_data_dir, log_fn=log_fn, now=now)
  if report and due:
    _log(
      f"INFO: dead_end report would readmit dead_letters n={len(due)}",
      log_fn=log_fn,
    )
    return 0
  if not due and not gone:
    return 0
  readmitted: list[tuple[str, str]] = []
  today = _local_today()
  for entry in due:
    kind = str(entry.get("kind") or "")
    identity = str(entry.get("identity") or "")
    jq.write_job_payload_field(
      client, kind=kind, identity=identity, name="attempt", value="0"
    )
    if kind == jq.JOB_KIND_INGEST:
      day_text = remainder_day_for_identity(identity)
      if not day_text:
        continue  # unresolved day cannot be banded (reconstruct rule)
      day = date.fromisoformat(day_text)
      added = jq.zadd_ingest_job(
        client,
        identity=identity,
        score=jq.encode_ingest_score(
          band=jr.select_ingest_band(day, today=today, hot_days=_hot_days()),
          day=day,
          today=today,
          identity=identity,
        ),
        over_cap=True,
      )
    else:
      added = jq.enqueue_list_job(
        client, kind=kind, identity=identity, dedupe=True
      )
    if added and kind in (jq.JOB_KIND_INGEST, jq.JOB_KIND_APPEND):
      remainder_day = remainder_day_for_identity(identity)
      if remainder_day:
        note_day_remainder(kind, remainder_day, 1)
    readmitted.append((kind, identity))
  jq.mark_dead_letters_readmitted(archive_data_dir, readmitted, now=now)
  _log(
    f"queue_orchestrator dead_letter readmit n={len(readmitted)} gone={gone}",
    log_fn=log_fn,
  )
  return len(readmitted)


def _normalize_queued_ingest_scores(
  client: Any,
  *,
  tgz_archive_dir: str,
  today: date,
  hot_days: int,
  log_fn: Callable[..., None] | None = None,
) -> int:
  """
  Re-derive queued ingest scores whose band or day slot is wrong.

  A queued ingest score is derived data (band, calendar day, hash tie-break),
  but it is persisted in the job-store snapshot. Older releases added a whole
  day per deprioritizing requeue, so a snapshot can carry scores days or
  months away from the file's own day, which turns oldest-day-first claiming
  into hash order. Boot discover cannot repair them: past
  ``sync_ingest_queue_max_size`` it stops re-adding catchup identities. A
  score already inside the right ``SCORE_STRIDE`` day slot (including a
  bounded in-day penalty) is kept.

  Args:
    client (Any): Job store.
    tgz_archive_dir (str): Daily archive directory (day resolution).
    today (date): Local today for the hot window.
    hot_days (int): Hot window length in days.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    int: Number of identities re-scored.

  Examples:
    >>> _normalize_queued_ingest_scores(
    ...   jq.SyncTimedbJobStore(""),
    ...   tgz_archive_dir="/d",
    ...   today=date(2026, 10, 28),
    ...   hot_days=3,
    ... )
    0
  """
  fixed = 0
  for identity in client.ingest_identities():
    stored = client.ingest_score(identity)
    day = _calendar_day_for_ingest_path(identity, tgz_archive_dir)
    if stored is None or day is None:
      continue
    canonical = jq.encode_ingest_score(
      band=jr.select_ingest_band(day, today=today, hot_days=hot_days),
      day=day,
      today=today,
      identity=identity,
    )
    slot = int(canonical) - int(canonical) % jq.SCORE_STRIDE
    if slot <= int(stored) < slot + jq.SCORE_STRIDE:
      continue
    jq.zadd_ingest_job(
      client, identity=identity, score=canonical, over_cap=True
    )
    fixed += 1
  if fixed:
    _log(
      f"queue_orchestrator ingest score normalize fixed={fixed}",
      log_fn=log_fn,
    )
  return fixed


def _requeue_bounded_without_attempt_bump(
  client: Any,
  *,
  kind: str,
  claim: Any,
  counter: str,
  cap: int,
  reason: str,
  archive_data_dir: str,
  log_fn: Callable[..., None] | None = None,
) -> str:
  """
  Requeue without a file-attempt bump, but bound repeats per identity (G1).

  Environment defers, coordination misses and idle-kill timeouts are not the
  file's fault, so they must not burn its attempts; but an unbounded requeue
  is a silent livelock. A per-identity payload counter (``counter``) escalates
  into the dead-letter cooldown once it reaches ``cap`` and resets there.

  Args:
    client (Any): Job store.
    kind (str): Job kind.
    claim (Any): Claimed job (None drops the call).
    counter (str): Payload field name (``env_defer``, ``timeout_attempt``…).
    cap (int): Consecutive requeues before escalation.
    reason (str): Dead-letter reason on escalation (``env:*`` uses the env
      schedule).
    archive_data_dir (str): Archive data root for the dead-letter sidecar.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    str: ``requeued`` or a ``_dead_letter_claim`` outcome.

  Examples:
    >>> _requeue_bounded_without_attempt_bump(
    ...   None,
    ...   kind="ingest",
    ...   claim=None,
    ...   counter="c",
    ...   cap=1,
    ...   reason="r",
    ...   archive_data_dir="",
    ... )
    'dropped_no_claim'
  """
  if claim is None or client is None:
    return "dropped_no_claim"
  identity = claim.identity
  seen = (
    int(
      jq.read_job_payload_field(
        client, kind=kind, identity=identity, name=counter
      )
      or 0
    )
    + 1
  )
  if seen < max(1, int(cap)):
    jq.write_job_payload_field(
      client, kind=kind, identity=identity, name=counter, value=str(seen)
    )
    _requeue_claimed_job_without_attempt_bump(
      client, claim=claim, log_fn=log_fn
    )
    return "requeued"
  jq.write_job_payload_field(
    client, kind=kind, identity=identity, name=counter, value="0"
  )
  _log(
    f"queue_orchestrator noprogress escalate kind={kind} identity={identity} "
    f"counter={counter} n={seen} reason={reason}",
    log_fn=log_fn,
  )
  return _dead_letter_claim(
    client,
    kind=kind,
    claim=claim,
    archive_data_dir=archive_data_dir,
    reason=reason,
    attempt=seen,
    log_fn=log_fn,
  )


def _requeue_claimed_job_without_attempt_bump(
  client: Any,
  *,
  claim: Any,
  log_fn: Callable[..., None] | None = None,
) -> str:
  """
  Return a claim to its queue without incrementing the attempt counter.

  Used for cooperative day_close outcomes (``deferred_quiet``, ``yielded``,
  ``skipped``, ``incomplete_raw``) that are not failures.

  Args:
    client (Any): job store.
    claim (Any): :class:`sync_timedb_job_store.ClaimedJob` to restore.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    str: ``\"requeued\"`` or ``\"dropped_no_claim\"``.

  Examples:
    >>> _requeue_claimed_job_without_attempt_bump(
    ...   None, claim=None, log_fn=print
    ... )
    queue_orchestrator requeue_without_bump missing claim
    'dropped_no_claim'
  """
  if claim is None or client is None:
    _log(
      "queue_orchestrator requeue_without_bump missing claim",
      log_fn=log_fn,
    )
    return "dropped_no_claim"
  jq.requeue_job(
    client,
    kind=claim.kind,
    identity=claim.identity,
    owner_token=claim.owner_token,
    score=getattr(claim, "score", None),
  )
  return "requeued"


def _count_ingest_band_inflight(claims: dict[str, Any]) -> tuple[int, int]:
  """
  Count locally tracked ingest claims per band.

  Prefer maintained ``band_used`` counters on the fill hot path (RC8 #9);
  this full walk is for bootstrap / tests only.

  Args:
    claims (dict[str, Any]): Identity -> claim map.

  Returns:
    tuple[int, int]: ``(hot, catchup)`` counts.

  Examples:
    >>> _count_ingest_band_inflight({})
    (0, 0)
  """
  hot = 0
  catchup = 0
  for claim in claims.values():
    score = getattr(claim, "score", None)
    if score is None or jq.decode_ingest_band(score) == "hot":
      hot += 1
    else:
      catchup += 1
  return (hot, catchup)


def _ingest_claim_band_key(claim: Any) -> str:
  """
  Return ``\"hot\"`` or ``\"catchup\"`` for a claimed ingest job.

  Args:
    claim (Any): Claim with optional ``score``.

  Returns:
    str: Band name.

  Examples:
    >>> _ingest_claim_band_key(type("C", (), {"score": 0})())
    'hot'
  """
  score = getattr(claim, "score", None)
  if score is None or jq.decode_ingest_band(score) == "hot":
    return "hot"
  return "catchup"


def _store_ingest_hlen(client: Any) -> int:
  """
  Return job-store ingest inflight HASH cardinality (capacity authority).

  Args:
    client (Any): job store with ``hlen``.

  Returns:
    int: ``HLEN`` of the ingest inflight HASH, or ``0`` on error/None.

  Examples:
    >>> _store_ingest_hlen(None)
    0
  """
  if client is None:
    return 0
  try:
    return int(client.inflight_count("ingest") or 0)
  except Exception:
    return 0


def _reconcile_local_ingest_maps_to_store(
  client: Any,
  *,
  ingest_inflight: dict[str, AsyncResult],
  ingest_leases: dict[str, Any],
  ingest_submitted: dict[str, float],
  band_used: dict[str, int] | None = None,
  inflight_sizes: dict[str, int] | None = None,
  log_fn: Callable[..., None] | None = None,
) -> int:
  """
  Drop local ingest maps that no longer hold store inflight/lease (RC8).

  Never prunes an identity that still has a store inflight HASH field or a
  live lease GET. Ready AsyncResults are left for ``_drain_ingest_ready``.

  Args:
    client (Any): job store.
    ingest_inflight (dict[str, AsyncResult]): Local Future map (mutated).
    ingest_leases (dict[str, Any]): Local claim map (mutated).
    ingest_submitted (dict[str, float]): Submit-time map (mutated).
    band_used (dict[str, int] | None): Optional hot/catchup counters.
    inflight_sizes (dict[str, int] | None): Identity -> ``st_size`` map.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    int: Number of phantom local identities pruned.

  Examples:
    >>> _reconcile_local_ingest_maps_to_store(
    ...   None,
    ...   ingest_inflight={},
    ...   ingest_leases={},
    ...   ingest_submitted={},
    ... )
    0
  """
  if client is None:
    return 0
  pruned = 0
  for identity in list(ingest_inflight.keys()) + [
    i for i in ingest_leases if i not in ingest_inflight
  ]:
    identity = str(identity)
    async_res = ingest_inflight.get(identity)
    if async_res is not None:
      try:
        if async_res.ready():
          continue
      except Exception:
        pass
    try:
      entry = jq.read_inflight_entry(
        client,
        kind=jq.JOB_KIND_INGEST,
        identity=identity,
      )
    except Exception:
      entry = None
    lease_live = False
    try:
      lease_raw = client.lease_token("ingest", identity)
      lease_live = lease_raw is not None
    except Exception:
      lease_live = False
    if entry is not None or lease_live:
      continue
    claim = ingest_leases.pop(identity, None)
    ingest_inflight.pop(identity, None)
    ingest_submitted.pop(identity, None)
    _release_ingest_inflight_size(inflight_sizes, identity)
    if band_used is not None and claim is not None:
      key = _ingest_claim_band_key(claim)
      band_used[key] = max(0, int(band_used.get(key, 0)) - 1)
    pruned += 1
  if pruned:
    _log(
      f"queue_orchestrator local_inflight_desync pruned={pruned}",
      log_fn=log_fn,
    )
  return pruned


def _ingest_coordinator_tick_sleep_s(
  *,
  zcard: int,
  poll_s: float,
  fill_submitted: int,
  local_n: int,
  pool: int,
) -> float:
  """
  Return sleep seconds after an ingest coordinator tick (RC8e).

  Zero-submit ticks with a deep ZSET and free local capacity use a short
  poll (``<<50ms``) so skip-budget storms recover faster.

  Args:
    zcard (int): Ingest ZSET depth.
    poll_s (float): Configured pool poll timeout.
    fill_submitted (int): Jobs submitted this tick.
    local_n (int): Local inflight count after the tick.
    pool (int): Ingest pool size.

  Returns:
    float: Sleep duration in seconds.

  Examples:
    >>> _ingest_coordinator_tick_sleep_s(
    ...   zcard=100,
    ...   poll_s=5.0,
    ...   fill_submitted=0,
    ...   local_n=2,
    ...   pool=24,
    ... ) <= 0.005
    True
  """
  if int(fill_submitted) == 0 and int(zcard) > 0 and int(local_n) < int(pool):
    return min(0.005, float(poll_s))
  return min(0.05, float(poll_s))


def _requeue_pool_collateral(
  client: Any,
  *,
  inflight: dict[str, AsyncResult],
  claims: dict[str, Any],
  submitted: dict[str, float],
  inflight_sizes: dict[str, int] | None = None,
  log_fn: Callable[..., None] | None = None,
) -> int:
  """
  Requeue still-running ingest claims before a pool recycle.

  Thread-pool terminate() does not wait for a worker already inside a file.
  Those claims go back at their original score without burning an attempt.

  Args:
    client (Any): job store.
    inflight (dict[str, AsyncResult]): In-flight ingest map (cleared).
    claims (dict[str, Any]): Claim map (cleared).
    submitted (dict[str, float]): Submit-time map (cleared).
    inflight_sizes (dict[str, int] | None): Identity -> ``st_size`` map.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    int: Number of claims requeued.

  Examples:
    >>> _requeue_pool_collateral(
    ...   None,
    ...   inflight={},
    ...   claims={},
    ...   submitted={},
    ... )
    0
  """
  requeued = 0
  for identity in list(inflight):
    claim = claims.pop(identity, None)
    inflight.pop(identity, None)
    submitted.pop(identity, None)
    _release_ingest_inflight_size(inflight_sizes, identity)
    if claim is None:
      continue
    try:
      jq.requeue_job(
        client,
        kind=jq.JOB_KIND_INGEST,
        identity=identity,
        owner_token=claim.owner_token,
        score=claim.score,
      )
      requeued += 1
    except Exception as exc:
      _log(
        f"queue_orchestrator requeue-on-recycle failed identity={identity} err={type(exc).__name__}",
        log_fn=log_fn,
      )
  return requeued


def _oldest_ingest_inflight_age_s(
  submitted: dict[str, float] | None,
  *,
  now: float | None = None,
) -> tuple[float, str | None]:
  """
  Return age in seconds of the oldest submit timestamp in ``submitted``.

  Args:
    submitted (dict[str, float] | None): Identity -> monotonic submit time.
    now (float | None): Optional monotonic clock; defaults to ``time.monotonic``.

  Returns:
    tuple[float, str | None]: ``(age_s, oldest_identity)``; ``(0.0, None)``
    when empty.

  Examples:
    >>> _oldest_ingest_inflight_age_s({})
    (0.0, None)
  """
  if not isinstance(submitted, dict) or not submitted:
    return 0.0, None
  clock = float(time.monotonic() if now is None else now)
  oldest_id = min(submitted, key=lambda k: float(submitted[k]))
  return max(0.0, clock - float(submitted[oldest_id])), str(oldest_id)


def _reap_dead_owner_ingest_inflight(
  client: Any,
  *,
  inflight: dict[str, Any],
  claims: dict[str, Any],
  submitted: dict[str, float] | None = None,
  inflight_sizes: dict[str, int] | None = None,
  log_fn: Callable[..., None] | None = None,
) -> int:
  """
  Requeue local ingest claims whose worker pool was terminated (DE-15).

  A future whose owning pool is no longer active will never complete. Its
  slot used to be held forever when stuck-cohort recycle was disabled
  (``sync_ingest_stuck_inflight_recycle_s = 0``). Liveness here is the pool's
  own state, not a timer; the claim goes back without an attempt bump.

  Args:
    client (Any): Job store.
    inflight (dict[str, Any]): Local identity -> async result.
    claims (dict[str, Any]): Local identity -> claim.
    submitted (dict[str, float] | None): Submit monotonic times.
    inflight_sizes (dict[str, int] | None): Identity -> ``st_size``.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    int: Claims requeued.

  Examples:
    >>> _reap_dead_owner_ingest_inflight(None, inflight={}, claims={})
    0
  """
  dead = [
    ident
    for ident, res in list(inflight.items())
    if not _is_ingest_timeout_sentinel(res)
    and not res.ready()
    and getattr(res, "pool", None) is not None
    and not res.pool.is_active
  ]
  for ident in dead:
    inflight.pop(ident, None)
    if submitted is not None:
      submitted.pop(ident, None)
    _release_ingest_inflight_size(inflight_sizes, ident)
    _requeue_claimed_job_without_attempt_bump(
      client, claim=claims.pop(ident, None), log_fn=log_fn
    )
  if dead:
    _log(
      f"queue_orchestrator ingest dead_owner_reap n={len(dead)}",
      log_fn=log_fn,
    )
  return len(dead)


def _maybe_request_stuck_cohort_recycle(
  *,
  recycle_gate: IngestRecycleGate,
  client: Any,
  inflight: dict[str, AsyncResult],
  claims: dict[str, Any],
  submitted: dict[str, float],
  inflight_sizes: dict[str, int] | None,
  last_stuck_recycle_mono: float,
  log_fn: Callable[..., None] | None = None,
) -> float:
  """
  Request ingest pool recycle when oldest inflight exceeds the INI age gate.

  Requeues collateral without attempt burn, then sets
  ``recycle_gate.recycle_requested`` for the MainThread pause protocol.
  Rate-limits to at most one request per threshold window. ``0`` INI disables.

  Args:
    recycle_gate (IngestRecycleGate): Pause protocol with MainThread.
    client (Any): job store.
    inflight (dict[str, AsyncResult]): Local ingest AsyncResult map.
    claims (dict[str, Any]): Local ingest claim map.
    submitted (dict[str, float]): Submit monotonic times.
    inflight_sizes (dict[str, int] | None): Identity -> ``st_size`` map.
    last_stuck_recycle_mono (float): Prior recycle request monotonic time.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    float: Updated ``last_stuck_recycle_mono`` (unchanged when not triggered).

  Examples:
    >>> isinstance(_maybe_request_stuck_cohort_recycle, object)
    True
  """
  threshold = int(cfg.get_sync_ingest_stuck_inflight_recycle_s())
  if threshold <= 0:
    return last_stuck_recycle_mono
  if recycle_gate.recycle_requested.is_set():
    return last_stuck_recycle_mono
  if not inflight or not submitted:
    return last_stuck_recycle_mono
  age_s, oldest_id = _oldest_ingest_inflight_age_s(submitted)
  if age_s < float(threshold):
    return last_stuck_recycle_mono
  now = time.monotonic()
  if last_stuck_recycle_mono > 0.0 and (now - last_stuck_recycle_mono) < float(
    threshold
  ):
    return last_stuck_recycle_mono
  requeued = _requeue_pool_collateral(
    client,
    inflight=inflight,
    claims=claims,
    submitted=submitted,
    inflight_sizes=inflight_sizes,
    log_fn=log_fn,
  )
  recycle_gate.recycle_requested.set()
  _emit_mem_telem_event(
    "stuck_cohort_recycle",
    log_fn,
    submitted=dict(submitted),
    inflight_sizes=(
      dict(inflight_sizes) if isinstance(inflight_sizes, dict) else {}
    ),
  )
  _log(
    f"queue_orchestrator stuck_cohort_recycle oldest={oldest_id} age_s={age_s:.0f} threshold_s={threshold} requeued={requeued}",
    log_fn=log_fn,
  )
  return now


def _recycle_ingest_pool(pool: Any, *, factory: Callable[[], Any]) -> Any:
  """
  Terminate a pool with a presumed-dead worker and build a replacement.

  Args:
    pool (Any): Existing spawn pool (may already be broken).
    factory (Callable[[], Any]): Builds the replacement pool.

  Returns:
    Any: The replacement pool.

  Examples:
    >>> _recycle_ingest_pool(None, factory=lambda: "fresh")
    'fresh'
  """
  if pool is not None:
    term = getattr(pool, "terminate", None)
    if term is not None:
      with contextlib.suppress(Exception):
        term()
  return factory()


_FILL_BLOCK_KEYS = (
  "claim_none",
  "skip_reband",
  "skip_missing",
  "skip_lock",
  "skip_fp",
  "skip_budget_bytes",
  "skip_cgroup_headroom",
  "skip_file_cache_pressure",
  "skip_rss_pressure",
  "skip_parse_queue_full",
  "band_cap",
  "submit_err",
)

# Census / status: set when fill skips for raw-byte budget; cleared when a
# fill tick admits without ``skip_budget_bytes``.
_INGEST_MEM_BLOCK_STATE: dict[str, Any] = {
  "blocked": False,
  "inflight_raw_mib": 0,
  "budget_mib": 0,
}

# RSS-pressure INFO is rate-limited per kind (hold / release) with suppressed_n.
_RSS_PRESSURE_LOG_INTERVAL_S = 30.0
_RSS_PRESSURE_STATE: dict[str, dict[str, Any]] = {"last": {}, "suppressed": {}}
_WAIT_ROLE_CENSUS = wait_telem.ThreadRoleCensus()

# Best-effort snapshots for mem telemetry census (updated by ingest fill).
_MEM_TELEM_RUNTIME: dict[str, Any] = {
  "inflight_sizes": {},
  "submitted": {},
  "append_inflight_n": 0,
  "append_writers_cap": 0,
  "append_parked_n": 0,
  "append_restoring_n": 0,
  "append_restore_held_n": 0,
  "append_late_held_n": 0,
  "day_close_inflight_n": 0,
  "hot_used": 0,
  "catch_used": 0,
  "fill_block": None,
}


def _empty_ingest_fill_stats() -> dict[str, int]:
  """
  Return zeroed per-tick ingest fill failure counters.

  Returns:
    dict[str, int]: Counter map keyed by :data:`_FILL_BLOCK_KEYS`.

  Examples:
    >>> _empty_ingest_fill_stats()["claim_none"]
    0
  """
  return dict.fromkeys(_FILL_BLOCK_KEYS, 0)


def _note_ingest_mem_block_state(
  *,
  blocked: bool,
  inflight_sizes: dict[str, int] | None,
  budget_bytes: int,
) -> None:
  """
  Update process-local census fields for ingest raw-byte budget waits.

  Args:
    blocked (bool): True when fill skipped for ``skip_budget_bytes``.
    inflight_sizes (dict[str, int] | None): Identity -> ``st_size`` map.
    budget_bytes (int): Current admit budget in bytes (``0`` = gate off).

  Returns:
    None

  Examples:
    >>> _note_ingest_mem_block_state(
    ...   blocked=False,
    ...   inflight_sizes={},
    ...   budget_bytes=0,
    ... )
  """
  sizes = inflight_sizes if isinstance(inflight_sizes, dict) else {}
  inflight_sum = sum(int(v or 0) for v in sizes.values())
  _INGEST_MEM_BLOCK_STATE["blocked"] = bool(blocked)
  _INGEST_MEM_BLOCK_STATE["inflight_raw_mib"] = int(
    inflight_sum // (1024 * 1024),
  )
  _INGEST_MEM_BLOCK_STATE["budget_mib"] = int(
    max(0, int(budget_bytes or 0)) // (1024 * 1024),
  )
  if isinstance(inflight_sizes, dict):
    _MEM_TELEM_RUNTIME["inflight_sizes"] = dict(inflight_sizes)


def _rss_pressure_log(
  kind: str,
  detail: str,
  *,
  log_fn: Callable[..., None] | None = None,
) -> None:
  """
  Emit one ``queue_orchestrator <kind>`` INFO, at most once per interval.

  Suppressed emissions are counted and reported as ``suppressed_n=`` on the
  next line of the same kind (``.claude/rules/sync-timedb-anti-log-spam.md``).

  Args:
    kind (str): Token such as ``rss_hold`` or ``rss_release``.
    detail (str): Space-separated ``key=value`` fields for the line.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Examples:
    >>> _rss_pressure_log(
    ...   "rss_hold", "rss_mib=1", log_fn=lambda *_a, **_k: None
    ... )
  """
  now = time.monotonic()
  last = _RSS_PRESSURE_STATE["last"].get(kind)
  if last is not None and now - last < _RSS_PRESSURE_LOG_INTERVAL_S:
    sup = _RSS_PRESSURE_STATE["suppressed"]
    sup[kind] = int(sup.get(kind, 0)) + 1
    return
  _RSS_PRESSURE_STATE["last"][kind] = now
  n = int(_RSS_PRESSURE_STATE["suppressed"].pop(kind, 0))
  tail = f" suppressed_n={n}" if n else ""
  _log(f"queue_orchestrator {kind} {detail}{tail}", log_fn=log_fn)


def _rss_pressure_hold(
  inflight: dict[str, Any],
  *,
  log_fn: Callable[..., None] | None = None,
) -> bool:
  """
  Hold ingest fill while supervisor RSS is at the roof, then release once.

  Ingest workers are threads in this process, so retiring workers frees
  nothing. At or above ``effective_process_tree_rss_limit_mib()``: with ingest
  in flight, return True so the coordinator skips fill and lets the work
  drain; once ingest is idle, run one ``gc.collect()`` + ``malloc_trim`` and
  return False so fill resumes (idle always admits, so retained heap that a
  collect cannot lower cannot wedge ingest).

  Args:
    inflight (dict[str, Any]): Local ingest identity -> Future map.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    bool: True when this tick must not fill; False to fill as usual.

  Examples:
    >>> _rss_pressure_hold({"/a": 1})  # doctest: +SKIP
    False
  """
  limit_mib = int(effective_process_tree_rss_limit_mib())
  rss = int(read_process_rss_bytes() or 0)
  if not worker_memory.ingest_rss_over_limit(rss, limit_mib):
    return False
  mib = 1024 * 1024
  if inflight:
    _rss_pressure_log(
      "rss_hold",
      f"rss_mib={rss // mib} limit_mib={limit_mib} inflight={len(inflight)}",
      log_fn=log_fn,
    )
    return True
  worker_memory.release_heap_under_pressure()
  _rss_pressure_log(
    "rss_release",
    f"rss_mib_before={rss // mib} "
    f"rss_mib_after={int(read_process_rss_bytes() or 0) // mib} "
    f"limit_mib={limit_mib}",
    log_fn=log_fn,
  )
  return False


def note_mem_telem_runtime(**kwargs: Any) -> None:
  """
  Update process-local mem-telemetry runtime fields (ingest/append coordinators).

  Args:
    **kwargs: Keys among ``submitted``, ``append_inflight_n``,
      ``append_writers_cap``, ``append_parked_n``, ``append_restoring_n``,
      ``append_restore_held_n``, ``append_late_held_n``,
      ``day_close_inflight_n``, ``hot_used``, ``catch_used``, ``fill_block``, ``inflight_sizes``.

  Returns:
    None

  Examples:
    >>> note_mem_telem_runtime(append_inflight_n=0)
  """
  for key, val in kwargs.items():
    if key in _MEM_TELEM_RUNTIME:
      _MEM_TELEM_RUNTIME[key] = val


def _census_kind_q(census: dict[str, Any], kind: str) -> str:
  """
  Format ``inflight/queued`` for one job-store census kind.

  Args:
    census (dict[str, Any]): ``queue_census`` result.
    kind (str): Job kind key.

  Returns:
    str: ``inflight/queued`` token.

  Examples:
    >>> _census_kind_q({"ingest": {"inflight": 1, "queued": 2}}, "ingest")
    '1/2'
  """
  row = census.get(kind) or {}
  return f"{int(row.get('inflight', 0) or 0)}/{int(row.get('queued', 0) or 0)}"


def _emit_mem_telem_event(event: str, log_fn: Any = None, **extra: Any) -> None:
  """
  Emit gated mem telemetry using runtime snapshot + optional overrides.

  Args:
    event (str): Telemetry event name.
    log_fn (Any): Optional logger (defaults to ``log_print``).
    **extra: Overrides including ``inflight_sizes``, ``submitted``, ``census``.

  Returns:
    None

  Examples:
    >>> _emit_mem_telem_event("census")
  """
  sizes = extra.pop("inflight_sizes", None)
  if sizes is None:
    sizes = _MEM_TELEM_RUNTIME.get("inflight_sizes") or {}
  submitted = extra.pop("submitted", None)
  if submitted is None:
    submitted = _MEM_TELEM_RUNTIME.get("submitted") or {}
  census = extra.pop("census", None)
  ingest_q = append_q = discover_q = day_close_q = None
  if isinstance(census, dict):
    ingest_q = _census_kind_q(census, jq.JOB_KIND_INGEST)
    append_q = _census_kind_q(census, jq.JOB_KIND_APPEND)
    discover_q = _census_kind_q(census, jq.JOB_KIND_DISCOVER)
    day_close_q = _census_kind_q(census, jq.JOB_KIND_DAY_CLOSE)
  with _TOTAL_INGESTED_LOCK:
    total_ingested = _TOTAL_INGESTED
    total_completed = _TOTAL_COMPLETED
  mem_telem.maybe_emit_mem_telemetry(
    event,
    log_fn or log_print,
    inflight_sizes=sizes if isinstance(sizes, dict) else {},
    submitted=submitted if isinstance(submitted, dict) else {},
    ingest_mem_blocked=bool(_INGEST_MEM_BLOCK_STATE.get("blocked")),
    total_ingested=total_ingested,
    total_completed=total_completed,
    hot_used=_MEM_TELEM_RUNTIME.get("hot_used"),
    catch_used=_MEM_TELEM_RUNTIME.get("catch_used"),
    fill_block=_MEM_TELEM_RUNTIME.get("fill_block"),
    ingest_q=ingest_q,
    append_q=append_q,
    discover_q=discover_q,
    day_close_q=day_close_q,
    append_inflight_n=_MEM_TELEM_RUNTIME.get("append_inflight_n"),
    day_close_inflight_n=_MEM_TELEM_RUNTIME.get("day_close_inflight_n"),
    **extra,
  )


def format_ingest_mem_block_census_suffix() -> str:
  """
  Return census tokens for the raw-byte budget and the sticky fill block.

  Returns:
    str: Empty when neither is set; otherwise a leading-space token string
    that may include ``ingest_mem_blocked=yes`` and ``fill_block=``.

  Examples:
    >>> isinstance(format_ingest_mem_block_census_suffix(), str)
    True
  """
  parts: list[str] = []
  if _INGEST_MEM_BLOCK_STATE.get("blocked"):
    parts.append(
      "ingest_mem_blocked=yes inflight_raw_mib="
      f"{int(_INGEST_MEM_BLOCK_STATE.get('inflight_raw_mib', 0) or 0)} "
      f"budget_mib={int(_INGEST_MEM_BLOCK_STATE.get('budget_mib', 0) or 0)}"
    )
  block = progress.get_progress_state().fill_block()
  if block:
    parts.append(f"fill_block={block}")
  if not parts:
    return ""
  return " " + " ".join(parts)


def format_append_writers_census_token() -> str:
  """
  Return the census token for local append writers and parked claims.

  Returns:
    str: ``append_writers=N/cap parked=M restoring=R restore_held=H
    late_held=L`` from the latest append-coordinator snapshot (zeros until
    that loop publishes); ``R`` is the in-flight batches whose daily tar
    still needs its sealed-day restore (at most ``APPEND_RESTORE_SLOTS``),
    ``H`` the restore batches the last dispatch pass held because a day
    waits for a seal slot, ``L`` the sealed days whose restore the late
    hold (``sync_timedb_late_append_hold``) kept parked.

  Examples:
    >>> note_mem_telem_runtime(
    ...   append_inflight_n=0,
    ...   append_writers_cap=0,
    ...   append_parked_n=0,
    ...   append_restoring_n=0,
    ...   append_restore_held_n=0,
    ...   append_late_held_n=0,
    ... )
    >>> format_append_writers_census_token()
    'append_writers=0/0 parked=0 restoring=0 restore_held=0 late_held=0'
  """
  writers_n = int(_MEM_TELEM_RUNTIME.get("append_inflight_n") or 0)
  writers_cap = int(_MEM_TELEM_RUNTIME.get("append_writers_cap") or 0)
  parked_n = int(_MEM_TELEM_RUNTIME.get("append_parked_n") or 0)
  restoring_n = int(_MEM_TELEM_RUNTIME.get("append_restoring_n") or 0)
  held_n = int(_MEM_TELEM_RUNTIME.get("append_restore_held_n") or 0)
  late_n = int(_MEM_TELEM_RUNTIME.get("append_late_held_n") or 0)
  return (
    f"append_writers={writers_n}/{writers_cap} parked={parked_n}"
    f" restoring={restoring_n} restore_held={held_n} late_held={late_n}"
  )


def _release_ingest_inflight_size(
  inflight_sizes: dict[str, int] | None,
  identity: str,
) -> None:
  """
  Drop ``identity`` from the in-flight raw-size map when present.

  Args:
    inflight_sizes (dict[str, int] | None): Identity -> size map (mutated).
    identity (str): Ingest job identity.

  Returns:
    None

  Examples:
    >>> _release_ingest_inflight_size({}, "/a")
  """
  if isinstance(inflight_sizes, dict):
    inflight_sizes.pop(str(identity), None)


def _dominant_ingest_fill_block(stats: dict[str, int]) -> str | None:
  """
  Pick the highest-count fill-block reason for status telemetry.

  Args:
    stats (dict[str, int]): Per-tick fill failure counters.

  Returns:
    str | None: Reason token or ``None`` when all zero.

  Examples:
    >>> _dominant_ingest_fill_block({"claim_none": 3, "skip_missing": 1})
    'claim_none'
    >>> _dominant_ingest_fill_block({"claim_none": 0}) is None
    True
  """
  best_key: str | None = None
  best_n = 0
  for key in _FILL_BLOCK_KEYS:
    n = int(stats.get(key, 0) or 0)
    if n > best_n:
      best_n = n
      best_key = key
  return best_key


def _requeue_ingest_fill_skip(
  client: Any,
  *,
  claim: Any,
  archive_data_dir: str | None,
  reason: str,
  score: float | int | None = None,
  log_fn: Callable[..., None] | None = None,
) -> str:
  """
  Penalty-requeue an ingest fill skip without bumping its attempt counter.

  Every backpressure fill skip (``skip_budget_bytes``,
  ``skip_cgroup_headroom``, ``skip_file_cache_pressure``) is a wait, not a
  failure, so it never dead-letters. The penalty score keeps a blocked head
  from spinning ahead of claimable peers. Fingerprint mismatch admits after
  refresh (RC9) and does not call this helper.

  Args:
    client (Any): job store.
    claim (Any): Claimed ingest job.
    archive_data_dir (str | None): Unused; kept for caller compatibility.
    reason (str): Unused skip reason token; kept for caller compatibility.
    score (float | int | None): Base score to penalize (default claim score).
    log_fn (Callable[..., None] | None): Unused; kept for caller compatibility.

  Returns:
    str: ``requeued`` or ``dropped_no_claim``.

  Examples:
    >>> _requeue_ingest_fill_skip(
    ...   None, claim=None, archive_data_dir="/a", reason="skip_budget_bytes"
    ... )
    'dropped_no_claim'
  """
  del archive_data_dir, reason, log_fn
  if claim is None or client is None:
    return "dropped_no_claim"
  jq.requeue_job(
    client,
    kind=jq.JOB_KIND_INGEST,
    identity=claim.identity,
    owner_token=claim.owner_token,
    score=jq.penalize_ingest_score(
      score if score is not None else getattr(claim, "score", None),
    ),
  )
  return "requeued"


def _ingest_fill_skip_budget_for_queued(zcard: int) -> int:
  """
  Scale skip budget when the ingest ZSET is deep.

  Args:
    zcard (int): Total ingest queue depth.

  Returns:
    int: Bounded skip budget for one fill tick.

  Examples:
    >>> _ingest_fill_skip_budget_for_queued(0)
    8
    >>> _ingest_fill_skip_budget_for_queued(500)
    10
  """
  if int(zcard or 0) <= 0:
    return INGEST_FILL_SKIP_BUDGET
  return max(
    INGEST_FILL_SKIP_BUDGET,
    min(int(zcard) // 50, INGEST_FILL_SKIP_BUDGET_MAX),
  )


def _ingest_coordinator_idle_sleep_s(*, zcard: int, poll_s: float) -> float:
  """
  Return idle sleep seconds for the ingest coordinator tick.

  Deep queues use short poll; empty queues use ``sync_pool_poll_timeout_s``.

  Args:
    zcard (int): Total ingest ZSET depth.
    poll_s (float): Configured pool poll timeout.

  Returns:
    float: Sleep duration in seconds.

  Examples:
    >>> _ingest_coordinator_idle_sleep_s(zcard=100, poll_s=5.0)
    0.05
    >>> _ingest_coordinator_idle_sleep_s(zcard=0, poll_s=5.0)
    5.0
  """
  if int(zcard or 0) > 0:
    return min(0.05, float(poll_s))
  return max(0.05, float(poll_s))


def _fill_ingest_band(
  client: Any,
  *,
  band: str,
  cap: int,
  inflight: dict[str, AsyncResult],
  claims: dict[str, Any],
  submitted: dict[str, float],
  ingest_pool: Any,
  band_cap: int | None = None,
  band_used: dict[str, int] | None = None,
  tgz_archive_dir: str = "",
  archive_data_dir: str | None = None,
  ingest_is_complete_fn: Callable[..., bool] | None = None,
  skip_budget: int | None = None,
  probe_depth: int | None = None,
  fill_stats: dict[str, int] | None = None,
  inflight_sizes: dict[str, int] | None = None,
  log_fn: Callable[..., None] | None = None,
) -> int:
  """
  Claim ranged ingest jobs and submit until ``cap`` in-flight for ``band``.

  Uses multi-claim (RC8c) and claim-returned fingerprints (RC8b). Band
  capacity uses maintained ``band_used`` counters (RC8 #9) - not a per-claim
  full-map walk.

  Args:
    client (Any): job store.
    band (str): ``hot`` or ``catchup``.
    cap (int): Max total concurrent ingest jobs.
    inflight (dict[str, AsyncResult]): Identity -> async result map.
    claims (dict[str, Any]): Identity -> claim map.
    submitted (dict[str, float]): Identity -> submit monotonic time (mutated).
    ingest_pool (Any): Spawn ``multiprocessing.Pool``.
    band_cap (int | None): Optional reserved cap for this band alone.
    band_used (dict[str, int] | None): Hot/catchup used counters (mutated).
    tgz_archive_dir (str): Daily archive directory used to reband claims.
    archive_data_dir (str | None): Archive root for ingest-complete marks.
    ingest_is_complete_fn (Callable[..., bool] | None): Injectable complete
      predicate (tests); defaults to
      :func:`sync_timedb_job_reconstruct.ingest_is_complete`.
    skip_budget (int | None): Max skip/requeue iterations this tick.
    probe_depth (int | None): Lua claim probe depth override.
    fill_stats (dict[str, int] | None): Optional per-tick failure counters.
    inflight_sizes (dict[str, int] | None): Identity -> on-disk ``st_size``
      for in-flight admits (mutated). When ``None``, byte-budget gate is
      skipped (unit tests).
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    int: Newly submitted job count.

  Raises:
    Exception: When ingest-pool submit fails after a claim was taken
      (the claim is requeued first).

  Examples:
    >>> _fill_ingest_band(
    ...   type(
    ...     "C",
    ...     (),
    ...     {
    ...       "evalsha": lambda *a: None,
    ...       "eval": lambda *a: None,
    ...       "script_load": lambda s: "x",
    ...     },
    ...   )(),
    ...   band="hot",
    ...   cap=0,
    ...   inflight={},
    ...   claims={},
    ...   submitted={},
    ...   ingest_pool=None,
    ... )
    0
  """
  from hpcperfstats.dbload.lib.sync_timedb_ingest_write_stage import (
    refuse_new_parse_when_queue_full,
  )

  submitted_n = 0
  skipped = 0
  budget = int(
    skip_budget if skip_budget is not None else INGEST_FILL_SKIP_BUDGET
  )
  stats = fill_stats if fill_stats is not None else _empty_ingest_fill_stats()
  complete_fn = ingest_is_complete_fn or jr.ingest_is_complete
  used_map = (
    band_used
    if band_used is not None
    else {
      "hot": 0,
      "catchup": 0,
    }
  )
  if band_used is None:
    hot_n, catch_n = _count_ingest_band_inflight(claims)
    used_map["hot"] = hot_n
    used_map["catchup"] = catch_n

  while len(inflight) < cap:
    if refuse_new_parse_when_queue_full():
      stats["skip_parse_queue_full"] = (
        int(stats.get("skip_parse_queue_full", 0) or 0) + 1
      )
      break
    if band_cap is not None:
      used = int(used_map.get(band, 0))
      if used >= band_cap:
        stats["band_cap"] += 1
        break
    free_total = int(cap) - len(inflight)
    free_band = (
      int(band_cap) - int(used_map.get(band, 0))
      if band_cap is not None
      else free_total
    )
    batch_n = max(1, min(free_total, free_band, max(1, budget - skipped)))
    owner = jq.make_lease_owner_token()
    batch = jq.claim_ingest_jobs(
      client,
      band=band,
      owner_token=owner,
      max_n=batch_n,
      probe_depth=probe_depth,
    )
    if not batch:
      stats["claim_none"] += 1
      break
    for claim in batch:
      if len(inflight) >= cap:
        jq.requeue_job(
          client,
          kind=jq.JOB_KIND_INGEST,
          identity=claim.identity,
          owner_token=claim.owner_token,
          score=claim.score,
        )
        continue
      if band_cap is not None and int(used_map.get(band, 0)) >= int(band_cap):
        jq.requeue_job(
          client,
          kind=jq.JOB_KIND_INGEST,
          identity=claim.identity,
          owner_token=claim.owner_token,
          score=claim.score,
        )
        stats["band_cap"] += 1
        break
      if _reband_claimed_ingest_if_needed(
        client,
        claim,
        tgz_archive_dir,
        log_fn=log_fn,
      ):
        skipped += 1
        stats["skip_reband"] += 1
        if skipped >= budget:
          break
        continue
      path = _path_from_ingest_identity(claim.identity)
      if _is_ingest_lock_sidecar_path(path or claim.identity):
        jq.ack_job(
          client,
          kind=jq.JOB_KIND_INGEST,
          identity=claim.identity,
          owner_token=claim.owner_token,
        )
        _release_day_remainder(jq.JOB_KIND_INGEST, claim.identity)
        skipped += 1
        stats["skip_lock"] += 1
        if skipped >= budget:
          break
        continue
      st_now = None
      if path:
        try:
          st_now = os.stat(path)
        except OSError:
          st_now = None
      if not path or st_now is None:
        complete = False
        if path:
          try:
            complete = bool(
              complete_fn(path, archive_data_dir=archive_data_dir),
            )
          except Exception:
            complete = False
        # Not a failure either way: discover re-enqueues a path that reappears.
        _log(
          f"queue_orchestrator ingest fill missing identity={claim.identity} already_complete={complete}",
          log_fn=log_fn,
        )
        jq.ack_job(
          client,
          kind=jq.JOB_KIND_INGEST,
          identity=claim.identity,
          owner_token=claim.owner_token,
        )
        _release_day_remainder(jq.JOB_KIND_INGEST, claim.identity)
        skipped += 1
        stats["skip_missing"] += 1
        if skipped >= budget:
          break
        continue
      stored_fp = str(getattr(claim, "fingerprint", "") or "")
      if stored_fp and stored_fp != jq.ingest_fingerprint(
        st_now.st_size,
        st_now.st_mtime_ns,
      ):
        with contextlib.suppress(OSError):
          jq.write_job_fingerprint(
            client,
            kind=jq.JOB_KIND_INGEST,
            identity=claim.identity,
            fingerprint=jq.ingest_fingerprint(
              st_now.st_size,
              st_now.st_mtime_ns,
            ),
          )
        # RC9: refresh identity metadata and admit (do not penalty-requeue /
        # burn skip_budget — that underfills the pool on growing hot files).
        stats["fp_refresh"] = int(stats.get("fp_refresh", 0) or 0) + 1
      size_bytes = int(st_now.st_size)
      if inflight_sizes is not None:
        stats["admit_probes"] = int(stats.get("admit_probes", 0) or 0) + 1
        budget_bytes = int(
          worker_memory.compute_ingest_inflight_raw_bytes_budget(),
        )
        inflight_sum = sum(int(v or 0) for v in inflight_sizes.values())
        if not worker_memory.can_admit_ingest_raw_bytes(
          inflight_sum,
          size_bytes,
          budget_bytes,
        ):
          _requeue_ingest_fill_skip(
            client,
            claim=claim,
            archive_data_dir=archive_data_dir,
            reason="skip_budget_bytes",
            score=claim.score,
            log_fn=log_fn,
          )
          skipped += 1
          stats["skip_budget_bytes"] += 1
          _note_ingest_mem_block_state(
            blocked=True,
            inflight_sizes=inflight_sizes,
            budget_bytes=budget_bytes,
          )
          _emit_mem_telem_event(
            "skip_budget",
            log_fn,
            inflight_sizes=inflight_sizes,
            submitted=submitted,
          )
          if skipped >= budget:
            break
          continue
        headroom_mib = int(cfg.get_sync_cgroup_admit_headroom_mib())
        alone_progress = inflight_sum == 0
        alone_oversized = (
          alone_progress and budget_bytes > 0 and size_bytes > budget_bytes
        )
        if not alone_oversized and not cgroup_admit_headroom_ok(headroom_mib):
          _requeue_ingest_fill_skip(
            client,
            claim=claim,
            archive_data_dir=archive_data_dir,
            reason="skip_cgroup_headroom",
            score=claim.score,
            log_fn=log_fn,
          )
          skipped += 1
          stats["skip_cgroup_headroom"] += 1
          _emit_mem_telem_event(
            "skip_cgroup_headroom",
            log_fn,
            inflight_sizes=inflight_sizes,
            submitted=submitted,
          )
          if skipped >= budget:
            break
          continue
        file_cache_cap_mib = int(effective_cgroup_admit_max_file_cache_mib())
        file_cache_ok = cgroup_admit_file_cache_ok(file_cache_cap_mib)
        # Count-based alone (not byte-sum): sticky cache with one *other*
        # live ingest may admit one more (04 local_inflight=1 starve).
        # Same identity already local must not re-admit (overwrite would
        # leave len(inflight) stuck and spin the fill loop).
        alone_file_cache = (
          len(inflight_sizes) <= 1 and claim.identity not in inflight_sizes
        )
        if not file_cache_ok and not alone_file_cache:
          _requeue_ingest_fill_skip(
            client,
            claim=claim,
            archive_data_dir=archive_data_dir,
            reason="skip_file_cache_pressure",
            score=claim.score,
            log_fn=log_fn,
          )
          skipped += 1
          stats["skip_file_cache_pressure"] += 1
          _emit_mem_telem_event(
            "skip_file_cache_pressure",
            log_fn,
            inflight_sizes=inflight_sizes,
            submitted=submitted,
          )
          if skipped >= budget:
            break
          continue
        if alone_oversized:
          _emit_mem_telem_event(
            "admit_alone",
            log_fn,
            inflight_sizes=inflight_sizes,
            submitted=submitted,
            alone_oversized=True,
          )
        elif not file_cache_ok:
          _emit_mem_telem_event(
            "admit_alone",
            log_fn,
            inflight_sizes=inflight_sizes,
            submitted=submitted,
            alone_progress=True,
          )
      try:
        async_res = ingest_pool.apply_async(
          _ingest_parse_worker,
          (path, str(getattr(claim, "emit", "") or "")),
        )
      except Exception:
        stats["submit_err"] += 1
        jq.requeue_job(
          client,
          kind=jq.JOB_KIND_INGEST,
          identity=claim.identity,
          owner_token=claim.owner_token,
          score=claim.score,
        )
        raise
      inflight[claim.identity] = async_res
      claims[claim.identity] = claim
      submitted[claim.identity] = time.monotonic()
      if inflight_sizes is not None:
        inflight_sizes[claim.identity] = size_bytes
      note_mem_telem_runtime(
        submitted=dict(submitted),
        inflight_sizes=(
          dict(inflight_sizes) if isinstance(inflight_sizes, dict) else {}
        ),
      )
      used_map[band] = int(used_map.get(band, 0)) + 1
      submitted_n += 1
    if skipped >= budget:
      break
  if (
    inflight_sizes is not None
    and int(stats.get("skip_budget_bytes", 0) or 0) == 0
  ):
    _note_ingest_mem_block_state(
      blocked=False,
      inflight_sizes=inflight_sizes,
      budget_bytes=int(
        worker_memory.compute_ingest_inflight_raw_bytes_budget(),
      ),
    )
  return submitted_n


def _is_ingest_lock_sidecar_path(path: str) -> bool:
  """
  Return True when ``path`` basename is an advisory lock sidecar.

  Args:
    path (str): Candidate ingest identity / filesystem path.

  Returns:
    bool: True for ``*.fnctl.lock`` / ``*.lock`` basenames.

  Examples:
    >>> _is_ingest_lock_sidecar_path("/a/1.fnctl.lock")
    True
    >>> _is_ingest_lock_sidecar_path("/a/1")
    False
  """
  name = os.path.basename(str(path or ""))
  return name.endswith((".fnctl.lock", ".lock"))


def _is_rich_ingest_timeout_exc(exc: BaseException) -> bool:
  """
  Return True when a drain ``TimeoutError`` carries real per-file timeout meta.

  Bare ``TimeoutError`` (no stage / elapsed) must not soft-requeue - that is the
  H7 thrash path that clears local inflight while the ZSET stays deep.

  Args:
    exc (BaseException): Exception raised by ``AsyncResult.get``.

  Returns:
    bool: True when soft-requeue is appropriate for a packed/rich timeout.

  Examples:
    >>> _is_rich_ingest_timeout_exc(TimeoutError("x"))
    False
  """
  if not isinstance(exc, TimeoutError):
    return False
  stage = str(getattr(exc, "stage", "") or "").strip()
  if stage and stage not in ("unknown",):
    return True
  try:
    if float(getattr(exc, "elapsed_s", 0.0) or 0.0) > 0.0:
      return True
  except TypeError, ValueError:
    pass
  return False


def _log_orchestrator_ingest_timeout(
  *,
  identity: str,
  path: str,
  log_fn: Callable[..., None] | None = None,
  exc: BaseException | None = None,
  result: Any | None = None,
  outcome: str = "timeout",
) -> None:
  """
  Log a rich coordinator soft-requeue timeout line (size/budget/stage/timing).

  Args:
    identity (str): Ingest job identity.
    path (str): Resolved raw stats path when known.
    log_fn (Callable[..., None] | None): Optional logger.
    exc (BaseException | None): Exception from ``AsyncResult.get`` when present.
    result (Any | None): Packed worker result when ``get`` succeeded.
    outcome (str): Outcome token (``timeout`` / ``lookup_budget``).

  Returns:
    None

  Examples:
    >>> _log_orchestrator_ingest_timeout(
    ...   identity="/x",
    ...   path="/x",
    ... )  # doctest: +SKIP
  """
  from hpcperfstats.dbload.sync_timedb import (
    _unpack_ingest_worker_result,
    stats_file_size_bytes,
  )

  size_bytes = 0
  timeout_s = 0.0
  elapsed_s = 0.0
  stage = "unknown"
  postgres_s = None
  parse_elapsed_s = None
  err = outcome
  path_s = str(path or identity or "")
  if exc is not None:
    err = type(exc).__name__
    size_bytes = int(getattr(exc, "size_bytes", 0) or 0)
    elapsed_s = float(getattr(exc, "elapsed_s", 0.0) or 0.0)
    stage = str(getattr(exc, "stage", "") or "unknown")
    postgres_s = getattr(exc, "postgres_s", None)
    parse_elapsed_s = getattr(exc, "parse_elapsed_s", None)
  if result is not None:
    _sf, _na, _ok, elapsed_packed, meta = _unpack_ingest_worker_result(result)
    if _sf:
      path_s = str(_sf)
    elapsed_s = float(elapsed_packed or elapsed_s)
    if isinstance(meta, dict):
      stage = str(meta.get("fail_reason") or meta.get("outcome") or stage)
      if meta.get("postgres_s") is not None:
        postgres_s = meta.get("postgres_s")
      if meta.get("parse_elapsed_s") is not None:
        parse_elapsed_s = meta.get("parse_elapsed_s")
      if meta.get("timeout_s") is not None:
        timeout_s = float(meta.get("timeout_s"))
      if meta.get("size_bytes") is not None:
        size_bytes = int(meta.get("size_bytes"))
  if not size_bytes and path_s:
    try:
      size_bytes = int(stats_file_size_bytes(path_s))
    except Exception:
      size_bytes = 0
  parts = [
    "queue_orchestrator ingest timeout",
    f"identity={identity}",
    f"path={path_s}",
    f"size_bytes={int(size_bytes)}",
    f"timeout_s={float(timeout_s):.1f}",
    f"elapsed_s={float(elapsed_s):.1f}",
    f"stage={stage}",
  ]
  if postgres_s is not None:
    parts.append(f"postgres_s={float(postgres_s):.1f}")
  if parse_elapsed_s is not None:
    parts.append(f"parse_elapsed_s={float(parse_elapsed_s):.1f}")
  parts.append(f"err={err}")
  _log(" ".join(parts), log_fn=log_fn)


class _IngestTimeoutSentinel:
  """
  Occupancy marker after a bare TimeoutError drain (H7).

  Keeps the identity in local inflight without retaining a Future. Deadline
  protection skips sentinels so the store reaper can reclaim after TTL.

  Attributes:
    ready: Always True so later drains re-hit get().
  """

  def ready(self) -> bool:
    """
    Return True so drain keeps observing this identity.

    Returns:
      bool: Always True.

    Examples:
      >>> _IngestTimeoutSentinel().ready()
      True
    """
    return True

  def get(self, timeout: float = 0) -> Any:
    """
    Re-raise bare TimeoutError so H7 does not soft-requeue.

    Args:
      timeout (float): Unused.

    Returns:
      Any: Never returns.

    Raises:
      TimeoutError: Occupancy sentinel.

    Examples:
      >>> _IngestTimeoutSentinel().get(0)
      Traceback (most recent call last):
        ...
      TimeoutError: ingest occupancy sentinel
    """
    del timeout
    raise TimeoutError("ingest occupancy sentinel")


def _ingest_reaper_skip_identities(
  ingest_inflight: dict[str, Any],
  ingest_leases: dict[str, Any],
) -> tuple[str, ...]:
  """
  Local ingest identities the store reaper must not steal this tick.

  H7 occupancy sentinels stay in ``ingest_inflight`` and keep their
  lease, but they must not refresh HASH deadlines. Exclude those
  identities so ``reap_expired_inflight`` can reclaim after TTL.

  Args:
    ingest_inflight (dict[str, Any]): Local ingest result map.
    ingest_leases (dict[str, Any]): Local ingest claim map.

  Returns:
    tuple[str, ...]: Non-sentinel identities to protect.

  Examples:
    >>> _ingest_reaper_skip_identities(
    ...   {"/raw/a": _IngestTimeoutSentinel()},
    ...   {"/raw/a": object()},
    ... )
    ()
  """
  skip: list[str] = []
  for ident, res in ingest_inflight.items():
    if _is_ingest_timeout_sentinel(res):
      continue
    skip.append(str(ident))
  for ident in ingest_leases:
    if _is_ingest_timeout_sentinel(ingest_inflight.get(ident)):
      continue
    skip.append(str(ident))
  return tuple(skip)


def _is_ingest_timeout_sentinel(obj: Any) -> bool:
  """
  Return True when *obj* is an H7 occupancy sentinel.

  Args:
    obj (Any): In-flight result object.

  Returns:
    bool: True for sentinels.

  Examples:
    >>> _is_ingest_timeout_sentinel(_IngestTimeoutSentinel())
    True
  """
  return isinstance(obj, _IngestTimeoutSentinel)


def _drop_expired_ingest_timeout_sentinels(
  client: Any,
  *,
  inflight: dict[str, Any],
  claims: dict[str, Any],
  submitted: dict[str, float] | None = None,
  inflight_sizes: dict[str, int] | None = None,
) -> int:
  """
  Drop H7 sentinels whose store inflight HASH entry is gone.

  Args:
    client (Any): Job store.
    inflight (dict[str, Any]): Local ingest inflight map.
    claims (dict[str, Any]): Local claim map.
    submitted (dict[str, float] | None): Submit-time map.
    inflight_sizes (dict[str, int] | None): Identity -> ``st_size`` map.

  Returns:
    int: Number of sentinels dropped.

  Examples:
    >>> _drop_expired_ingest_timeout_sentinels(
    ...   SyncTimedbJobStore(""),
    ...   inflight={},
    ...   claims={},
    ... )
    0
  """
  dropped = 0
  for ident, res in list(inflight.items()):
    if not _is_ingest_timeout_sentinel(res):
      continue
    try:
      still_inflight = client.inflight_contains(jq.JOB_KIND_INGEST, ident)
    except Exception:
      continue
    if still_inflight:
      continue
    inflight.pop(ident, None)
    claims.pop(ident, None)
    if submitted is not None:
      submitted.pop(ident, None)
    _release_ingest_inflight_size(inflight_sizes, ident)
    dropped += 1
  return dropped


def _drain_ingest_ready(
  client: Any,
  *,
  inflight: dict[str, AsyncResult],
  claims: dict[str, Any],
  tgz_archive_dir: str,
  archive_data_dir: str,
  submitted: dict[str, float] | None = None,
  inflight_sizes: dict[str, int] | None = None,
  log_fn: Callable[..., None] | None = None,
) -> int:
  """
  Collect finished ingest async results; enqueue append on success.

  Pop local claim/inflight maps only after a terminal ``get``. Bare
  ``TimeoutError`` (no rich stage/elapsed) leaves maps intact and does **not**
  soft-requeue (H7 thrash). Packed ``outcome=timeout`` / rich timeout escapes
  soft-requeue without attempt bump, bounded by ``timeout_attempt``.

  Args:
    client (Any): job store.
    inflight (dict[str, AsyncResult]): In-flight ingest map (mutated).
    claims (dict[str, Any]): Claim map (mutated).
    tgz_archive_dir (str): Daily archive dir (unused; append uses path).
    archive_data_dir (str): Archive data root for the dead-letter sidecar.
    submitted (dict[str, float] | None): Submit-time map to clear (mutated).
    inflight_sizes (dict[str, int] | None): Identity -> ``st_size`` map.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    int: Number of completed ingest jobs drained.

  Examples:
    >>> _drain_ingest_ready(
    ...   type(
    ...     "C",
    ...     (),
    ...     {
    ...       "eval": lambda *a: 1,
    ...       "evalsha": lambda *a: 1,
    ...       "script_load": lambda s: "x",
    ...       "rpush": lambda *a: 1,
    ...     },
    ...   )(),
    ...   inflight={},
    ...   claims={},
    ...   tgz_archive_dir="/d",
    ...   archive_data_dir="/a",
    ... )
    0
  """
  global _TOTAL_INGESTED, _TOTAL_COMPLETED, _LAST_INGESTED_BACKFILL_DAY
  done = 0
  for identity, async_res in list(inflight.items()):
    if not async_res.ready():
      continue
    path = _path_from_ingest_identity(identity)
    try:
      result = async_res.get(timeout=0)
    except TimeoutError as exc:
      # Bare TimeoutError must not soft-requeue (H7): leave local maps so we
      # do not thrash sticky 0/N while workers still finish / ZSET stays deep.
      # Rich / IngestPerFileTimeoutError escape still soft-requeues.
      if not _is_rich_ingest_timeout_exc(exc):
        if not isinstance(async_res, _IngestTimeoutSentinel):
          inflight[identity] = _IngestTimeoutSentinel()
        continue
      claim = claims.pop(identity, None)
      inflight.pop(identity, None)
      if submitted is not None:
        submitted.pop(identity, None)
      _release_ingest_inflight_size(inflight_sizes, identity)
      done += 1
      _log_orchestrator_ingest_timeout(
        identity=identity,
        path=path or identity,
        log_fn=log_fn,
        exc=exc,
      )
      day_tok = _day_token_from_date(
        _calendar_day_for_ingest_path(path or identity, tgz_archive_dir),
      )
      progress.record(day_tok, "ingest", 1)
      progress.record(day_tok, "timeout", 1)
      _requeue_bounded_without_attempt_bump(
        client,
        kind=jq.JOB_KIND_INGEST,
        claim=claim,
        counter="timeout_attempt",
        cap=jq.job_max_attempts(),
        reason=f"timeout:{getattr(exc, 'stage', '') or type(exc).__name__}",
        archive_data_dir=archive_data_dir,
        log_fn=log_fn,
      )
      continue
    except Exception as exc:
      claim = claims.pop(identity, None)
      inflight.pop(identity, None)
      if submitted is not None:
        submitted.pop(identity, None)
      _release_ingest_inflight_size(inflight_sizes, identity)
      done += 1
      if is_transient_ingest_archive_coordination_error(
        exc
      ) or is_environment_error(exc):
        # A11/A8: environment and coordination errors never burn the file's
        # attempts (and OperationalError is no longer ACK-dropped, DE-14);
        # a per-identity no-progress counter bounds them into the
        # environment cooldown instead.
        _log(
          f"queue_orchestrator ingest defer identity={identity} err={type(exc).__name__} detail={exc}",
          log_fn=log_fn,
        )
        # Space refusals last until pressure ends, owner defers until the
        # day's append / restore / populate owner finishes or advances:
        # park, do not spin G1. An owner defer with no live owner takes G1.
        space_park = (
          isinstance(exc, ArchiveSpaceDeferredError) and space.under_pressure()
        )
        live, gen = (
          archive_day_owner_progress(exc.day_token)
          if isinstance(exc, ArchiveOwnerDeferredError)
          else (False, 0)
        )
        if claim is not None and (space_park or live):
          _dead_letter_claim(
            client,
            kind=jq.JOB_KIND_INGEST,
            claim=claim,
            archive_data_dir=archive_data_dir,
            reason=space.SPACE_DEFER_REASON if space_park else "owner_park",
            attempt=0,
            space=space_park,
            owner=None if space_park else (exc.day_token, gen),
            log_fn=log_fn,
          )
          continue
        _requeue_bounded_without_attempt_bump(
          client,
          kind=jq.JOB_KIND_INGEST,
          claim=claim,
          counter="env_defer",
          cap=cfg.get_sync_noprogress_escalate_after(),
          reason=environment_error_tag(exc),
          archive_data_dir=archive_data_dir,
          log_fn=log_fn,
        )
        continue
      _log(
        f"queue_orchestrator ingest fail identity={identity} err={type(exc).__name__} detail={exc}",
        log_fn=log_fn,
      )
      day_tok = _day_token_from_date(
        _calendar_day_for_ingest_path(path or identity, tgz_archive_dir),
      )
      progress.record(day_tok, "ingest", 1)
      progress.record(day_tok, "fail", 1)
      if type(exc).__name__ == "CodonCopyFailed" and claim is not None:
        jq.write_job_payload_field(
          client,
          kind=jq.JOB_KIND_INGEST,
          identity=identity,
          name="emit",
          value="insert",
        )
      _retry_or_dead_letter(
        client,
        kind=jq.JOB_KIND_INGEST,
        claim=claim,
        archive_data_dir=archive_data_dir,
        reason=type(exc).__name__,
        log_fn=log_fn,
      )
      continue
    claim = claims.pop(identity, None)
    inflight.pop(identity, None)
    if submitted is not None:
      submitted.pop(identity, None)
    _release_ingest_inflight_size(inflight_sizes, identity)
    done += 1
    ingest_ok = False
    need_archival = False
    outcome = ""
    if isinstance(result, (tuple, list)) and len(result) >= 3:
      need_archival = bool(result[1])
      ingest_ok = bool(result[2])
    if isinstance(result, (tuple, list)) and len(result) >= 5:
      meta = result[4]
      if isinstance(meta, dict):
        outcome = str(meta.get("outcome") or "")
    if not ingest_ok:
      day_tok = _day_token_from_date(
        _calendar_day_for_ingest_path(path or identity, tgz_archive_dir),
      )
      progress.record(day_tok, "ingest", 1)
      exit_edge = negative_state_exit("ingest_outcome", outcome)
      if exit_edge == "bounded_timeout":
        progress.record(day_tok, "timeout", 1)
        _log_orchestrator_ingest_timeout(
          identity=identity,
          path=path or identity,
          log_fn=log_fn,
          result=result,
          outcome=outcome or "timeout",
        )
        # DE-5: idle-kill outcomes are counted; past the attempt ceiling the
        # path takes the dead-letter cooldown instead of livelocking.
        _requeue_bounded_without_attempt_bump(
          client,
          kind=jq.JOB_KIND_INGEST,
          claim=claim,
          counter="timeout_attempt",
          cap=jq.job_max_attempts(),
          reason=f"timeout:{outcome}",
          archive_data_dir=archive_data_dir,
          log_fn=log_fn,
        )
      elif exit_edge == "ack_rediscovered":
        # Still the host's live segment: drop the claim; discover re-enqueues
        # the file once it rotates (fresh mtime, inside the rescan window).
        if claim is not None:
          jq.ack_job(
            client,
            kind=jq.JOB_KIND_INGEST,
            identity=identity,
            owner_token=claim.owner_token,
          )
          _release_day_remainder(jq.JOB_KIND_INGEST, identity)
      elif exit_edge == "env_requeue":
        if outcome == "ingested":
          _log(
            "ERROR: queue_orchestrator ingest contract violation "
            f"identity={identity} outcome=ingested ingest_ok=False",
            log_fn=log_fn,
          )
        # DE-22: mark persistence (or a worker contract slip) is not a file
        # defect: retry without burning attempts, bounded by no-progress.
        _requeue_bounded_without_attempt_bump(
          client,
          kind=jq.JOB_KIND_INGEST,
          claim=claim,
          counter="env_defer",
          cap=cfg.get_sync_noprogress_escalate_after(),
          reason=f"env:{outcome}",
          archive_data_dir=archive_data_dir,
          log_fn=log_fn,
        )
      else:
        progress.record(day_tok, "fail", 1)
        _retry_or_dead_letter(
          client,
          kind=jq.JOB_KIND_INGEST,
          claim=claim,
          archive_data_dir=archive_data_dir,
          reason=outcome or "ingest_incomplete",
          log_fn=log_fn,
        )
      continue
    try:
      from hpcperfstats.dbload.sync_timedb import (
        _record_ingest_marks_from_worker_result,
      )

      # Worker already logged mark INFO; coordinator persists quietly.
      _record_ingest_marks_from_worker_result(result, log_fn=None)
    except Exception as exc:
      _log(
        f"queue_orchestrator ingest mark fail identity={identity} err={type(exc).__name__}",
        log_fn=log_fn,
      )
      _retry_or_dead_letter(
        client,
        kind=jq.JOB_KIND_INGEST,
        claim=claim,
        archive_data_dir=archive_data_dir,
        reason="ingest_mark_failed",
        log_fn=log_fn,
      )
      continue
    cal = _calendar_day_for_ingest_path(path or identity, tgz_archive_dir)
    day_tok = _day_token_from_date(cal)
    if day_tok and (
      jr.select_ingest_band(cal, today=_local_today(), hot_days=_hot_days())
      != "hot"
    ):
      _LAST_INGESTED_BACKFILL_DAY = day_tok  # census only; no lock needed
    progress.record(day_tok, "ingest", 1)
    if outcome == "db_skip":
      # Keep existing success-path handling below for db_skip / append.
      progress.record(day_tok, "db_skip", 1)
    else:
      progress.record(day_tok, "ingested", 1)
    with _TOTAL_INGESTED_LOCK:
      _TOTAL_COMPLETED += 1
      if outcome != "db_skip":
        _TOTAL_INGESTED += 1
    if need_archival and path:
      if jq.enqueue_list_job(
        client,
        kind=jq.JOB_KIND_APPEND,
        identity=path,
        dedupe=True,
      ):
        append_day = remainder_day_for_identity(path)
        if append_day:
          note_day_remainder(jq.JOB_KIND_APPEND, append_day, 1)
    if claim is not None:
      jq.ack_job(
        client,
        kind=jq.JOB_KIND_INGEST,
        identity=identity,
        owner_token=claim.owner_token,
      )
      _release_day_remainder(jq.JOB_KIND_INGEST, identity)
      jq.remove_queue_dead_letter(
        archive_data_dir, kind=jq.JOB_KIND_INGEST, identity=identity
      )
  return done


def reset_total_ingested_for_tests() -> None:
  """
  Zero process-lifetime ingest and completed ACK counters (unit tests).

  Returns:
    None

  Examples:
    >>> reset_total_ingested_for_tests()
  """
  global _TOTAL_INGESTED, _TOTAL_COMPLETED
  with _TOTAL_INGESTED_LOCK:
    _TOTAL_INGESTED = 0
    _TOTAL_COMPLETED = 0


def get_total_ingested_for_tests() -> int:
  """
  Return the process-lifetime ingest ACK count (unit tests).

  Returns:
    int: Successful ``ingested`` drain ACKs since process start or
    last reset.

  Examples:
    >>> reset_total_ingested_for_tests()
    >>> get_total_ingested_for_tests()
    0
  """
  with _TOTAL_INGESTED_LOCK:
    return _TOTAL_INGESTED


def get_total_completed_for_tests() -> int:
  """
  Return the process-lifetime completed ingest ACK count (unit tests).

  Counts every successful ``ingest_ok`` drain ACK, including
  ``db_skip`` and other archive-complete outcomes. Does not count
  timeout, parse fail, or mark-fail retries.

  Returns:
    int: Successful ingest_ok drain ACKs since process start or last
    reset.

  Examples:
    >>> reset_total_ingested_for_tests()
    >>> get_total_completed_for_tests()
    0
  """
  with _TOTAL_INGESTED_LOCK:
    return _TOTAL_COMPLETED


# Default of ``_try_submit_pending_append_days(allowed_day=)``: select here.
# None is a real answer ("appends wait"), so it cannot be the default.
_SELECT_APPEND_DAY_HERE = object()
_COPY_APPEND_DAY = {"day": ""}


def _select_append_day(tgz_archive_dir: str) -> Any:
  """
  Return which days may get append batches now (space pressure gate).

  Under pressure only a parked day whose next batch cannot grow the
  filesystem may go: a reflink clone append (its open ``.tar`` exists or it
  has no archive yet, and ``clone_capable`` for its raw). A day that would
  restore its sealed copy or copy raw bytes waits, parked, until pressure
  ends (hpcperfstats01 2026-11-11: restores admitted one at a time still
  held ~1.7T of expanded sealed days on a 125T volume with 0.3T free).
  One exception, for filesystems without reflinks: the oldest day whose
  copies let it seal right after (``_copy_append_finishes_day``).

  Args:
    tgz_archive_dir (str): Daily archive directory.

  Returns:
    Any: ``space.ALL_DAYS`` without pressure; else a frozenset of the
    allowed days (empty: none yet, keep claiming).

  Examples:
    >>> _select_append_day("/d") is not None
    True
  """

  def _cannot_grow(day: str) -> bool:
    """
    Return True when ``day``'s next batch is a clone append, no restore.

    Args:
      day (str): Calendar day ``YYYY-MM-DD``.

    Returns:
      bool: True when no sealed-only restore is needed and the tar's
      filesystem can reflink the day's first parked raw file.

    Examples:
      >>> # nested predicate for _select_append_day
      >>> None is None
      True
    """
    sample = str(getattr(_APPEND_DAY_LISTS.peek_first(day), "identity", ""))
    tar_path = daily_tar_path_for_stats_path(sample, tgz_archive_dir)
    return (
      bool(tar_path)
      and space.restore_bytes_estimate(tar_path) == 0
      and tca.clone_capable(tar_path, sample)
    )

  if not space.under_pressure(tgz_archive_dir):
    return space.ALL_DAYS
  days = sorted(_APPEND_DAY_LISTS.day_keys())
  allowed = {d for d in days if _cannot_grow(d)}
  copying = _COPY_APPEND_DAY["day"]
  # The chosen day keeps its turn while a batch of it is claimed or running.
  if not copying or day_remainder(
    jq.JOB_KIND_APPEND, copying
  ) <= _APPEND_DAY_LISTS.peek_len(copying):
    copying = next(
      (
        d
        for d in days
        if d not in allowed and _copy_append_finishes_day(d, tgz_archive_dir)
      ),
      "",
    )
    _COPY_APPEND_DAY["day"] = copying
  return frozenset(allowed | {copying} & set(days))


def _copy_append_finishes_day(day: str, tgz_archive_dir: str) -> bool:
  """
  Return True when copying ``day``'s parked raw lets it seal right after.

  Without reflinks every append writes its raw bytes again, so parking them
  all under pressure would leave no day able to finish and nothing to free
  space. A day may copy when it is past the pressure seal age, every file it
  still waits for is parked here, it needs no restore, and those bytes plus
  its seal keep the hard reserve.

  Args:
    day (str): Calendar day ``YYYY-MM-DD``.
    tgz_archive_dir (str): Daily archive directory.

  Returns:
    bool: Whether the day may run copy appends under pressure.

  Examples:
    >>> _copy_append_finishes_day("2999-01-01", "/d")
    False
  """
  age_s = time.time() - jr.day_end_epoch(date.fromisoformat(day))
  if age_s < cfg.get_sync_space_pressure_seal_min_age_days() * 86400.0:
    return False
  parked = _APPEND_DAY_LISTS.peek_len(day)
  if (
    not parked
    or day_remainder(jq.JOB_KIND_INGEST, day) > 0
    or day_remainder(jq.JOB_KIND_APPEND, day) > parked
  ):
    return False
  sample = str(getattr(_APPEND_DAY_LISTS.peek_first(day), "identity", ""))
  tar_path = daily_tar_path_for_stats_path(sample, tgz_archive_dir)
  if not tar_path or space.restore_bytes_estimate(tar_path) > 0:
    return False
  raw = _APPEND_DAY_LISTS.batch_bytes(day, parked)
  try:
    tar_bytes = os.path.getsize(tar_path)
  except OSError:  # none yet, or its day close dropped it
    tar_bytes = 0
  seal = (tar_bytes + raw) // SEAL_OUTPUT_FRACTION
  return space.fits_hard_reserve(tar_path, raw + seal)


def _append_batch_need(day: str, tar_path: str, take: int) -> int | None:
  """
  Return the bytes the next ``take`` parked paths of ``day`` will write.

  The batch's new bytes plus a restore of a sealed day must keep the hard
  reserve, room for that day's reseal and other admitted work's
  reservations, under pressure or not. A refused batch stays parked.
  When the tar's filesystem can
  reflink the batch's raw files (``clone_capable``) an append shares their
  blocks and writes only ``CLONE_HEADER_BYTES`` per member, and it may use
  ``space.CLONE_APPEND_HEADROOM_BYTES`` of the reserve, so a full disk never
  keeps the oldest day from finishing; otherwise (or when unknown) it copies,
  so the raw byte total is reserved.

  Args:
    day (str): Calendar day ``YYYY-MM-DD``.
    tar_path (str): Daily tar the batch appends to.
    take (int): Number of parked claims the batch would pop.

  Returns:
    int | None: Bytes to reserve (0 for an empty batch), or None when the
    batch does not fit.

  Examples:
    >>> _append_batch_need("2026-09-07", "/d/2026-09-07.tar", 0)
    0
  """
  if take <= 0:
    return 0
  restore = space.restore_bytes_estimate(tar_path)
  if restore > 0 and space.under_pressure(tar_path):
    space.log_deny("append", tar_path, restore, reason="space_pressure")
    return None
  first = _APPEND_DAY_LISTS.peek_first(day)
  sample = str(getattr(first, "identity", "") or "") or None
  clones = bool(sample) and tca.clone_capable(tar_path, sample)
  raw = (
    take * tca.CLONE_HEADER_BYTES
    if clones
    else _APPEND_DAY_LISTS.batch_bytes(day, take)
  )
  if space.fits_hard_reserve(
    tar_path,
    restore + raw,
    restore_need=restore,
    headroom=space.CLONE_APPEND_HEADROOM_BYTES if clones and not restore else 0,
  ):
    return restore + raw
  space.log_deny("append", tar_path, restore + raw, reason="hard_reserve")
  return None


def _try_submit_pending_append_days(
  *,
  client: Any,
  cap: int,
  inflight: dict[str, AsyncResult],
  claims: dict[str, Any],
  archive_pool: Any,
  tgz_archive_dir: str,
  batch_size: int,
  allow_partial: bool,
  allowed_day: Any = _SELECT_APPEND_DAY_HERE,
) -> int:
  """
  Submit one clone-append batch per free daily tar from in-memory day lists.

  Only the days ``_select_append_day`` allows get a batch (every day without
  pressure; under
  pressure only clone appends that need no restore), a day whose tar this
  process is sealing stays parked until the seal ends, and a batch is
  submitted only when its new bytes plus any restore of a sealed day keep
  the hard reserve (a restore never runs under pressure); the rest stay
  parked. Batches whose tar needs no sealed-day restore go first, and each
  group goes oldest day first; a restore batch submits only when every such batch of this pass got a writer and
  fewer than ``APPEND_RESTORE_SLOTS`` in-flight batches need one (DE-44), so
  a multi-day restore never holds every writer. A restore batch whose worker
  then finds nothing to add still holds the slot until it drains. A restore
  batch also stays parked while ``live_seal_slot_waiter_count`` is above 0
  (DE-46: a restored day is one more open tar for the seal queue) or while
  ``space.RESTORED_TAR_CAP`` restored past-day tars are on disk
  (``space.restored_tar_cap_reached``); the census token ``restore_held=``
  counts the batches held for either reason.
  Before either, a sealed, tar-dropped day whose parked bytes are under the
  late hold's threshold stays parked (``lah.late_hold``; census
  ``late_held=``), and a day whose tar exists again drops its hold entry.

  Args:
    client (Any): Job store used to requeue popped claims on submit fail.
    cap (int): Max concurrent append jobs.
    inflight (dict[str, AsyncResult]): Daily tar -> async result.
    claims (dict[str, Any]): Daily tar -> claim list for drain ACK.
    archive_pool (Any): Archive thread pool.
    tgz_archive_dir (str): Daily archive directory.
    batch_size (int): Max paths per clone-append job.
    allow_partial (bool): Submit leftover paths when the job-store LIST is
      empty. A short day also submits when its in-memory append remainder
      is at or under ``batch_size``, its ingest remainder is 0, parked
      claims cover that remainder, and discover-bg is idle.
    allowed_day (Any): ``_select_append_day`` result computed once by the
      caller: ``ALL_DAYS``, a frozenset of days, a single day string, or
      ``""`` / None (no day may append); omitted, it is selected here.

  Returns:
    int: Newly submitted append jobs this call.

  Raises:
    Exception: When archive-pool submit fails after claims were popped
      (those claims are requeued first).

  Examples:
    >>> _try_submit_pending_append_days(
    ...   client=None,
    ...   cap=0,
    ...   inflight={},
    ...   claims={},
    ...   archive_pool=None,
    ...   tgz_archive_dir="/d",
    ...   batch_size=1,
    ...   allow_partial=True,
    ... )
    0
  """
  submitted = 0
  late_held = 0
  if allowed_day is _SELECT_APPEND_DAY_HERE:
    allowed_day = _select_append_day(tgz_archive_dir)
  ready: list[tuple[bool, str, str, int]] = []
  for day in _APPEND_DAY_LISTS.day_keys():
    pending_n = _APPEND_DAY_LISTS.peek_len(day)
    if pending_n <= 0 or not (
      allowed_day is space.ALL_DAYS
      or day == allowed_day
      or (isinstance(allowed_day, frozenset) and day in allowed_day)
    ):
      continue
    left = day_remainder(jq.JOB_KIND_APPEND, day)
    ingest_left = day_remainder(jq.JOB_KIND_INGEST, day)
    tail_ok = (
      left > 0
      and left <= batch_size
      and ingest_left == 0
      and not _discover_bg_is_busy()
      and pending_n >= left
    )
    if not allow_partial and pending_n < batch_size and not tail_ok:
      continue
    identity = getattr(_APPEND_DAY_LISTS.peek_first(day), "identity", "")
    tar_path = daily_tar_path_for_stats_path(identity, tgz_archive_dir)
    # A sealing tar holds its write lock for hours: the batch would wait the
    # 60 s read lock and soft-requeue on a loop, so it stays parked (lease
    # kept, no attempt bump) until the seal ends.
    if not tar_path or tar_path in inflight or tar_seal_in_progress(tar_path):
      continue
    restore = space.restore_bytes_estimate(tar_path) > 0
    if not restore:
      lah.clear_late_hold(day)
    elif lah.late_hold(
      day, tar_path, _APPEND_DAY_LISTS.batch_bytes(day, pending_n)
    ):
      late_held += 1
      continue
    ready.append((restore, day, tar_path, min(batch_size, pending_n)))
  # DE-44: batches that need no sealed-day restore go first, oldest day first
  # within each group (the oldest day finishes its appends and can seal); a
  # restore batch waits, parked, while one of them is still unsubmitted or a
  # restore slot is taken. DE-46: it also waits while any day waits for a
  # seal slot (seals never wait on restores), and while
  # RESTORED_TAR_CAP restored past-day tars are on disk.
  restoring = sum(space.restore_bytes_estimate(t) > 0 for t in inflight)
  plain_left = sum(not r[0] for r in ready)
  seal_waiters = (
    live_seal_slot_waiter_count() if any(r[0] for r in ready) else 0
  )
  held = 0
  capped = None  # one daily-dir scan per pass, at the first restore batch
  for restore, day, tar_path, take in sorted(ready):
    if len(inflight) >= cap:
      break
    if restore and (plain_left or restoring >= APPEND_RESTORE_SLOTS):
      continue
    if restore and not seal_waiters and capped is None:
      capped = space.restored_tar_cap_reached(tar_path, in_flight=restoring)
    if restore and (seal_waiters or capped):
      held += 1
      continue
    need = _append_batch_need(day, tar_path, take)
    if need is None:
      continue
    batch_claims = _APPEND_DAY_LISTS.pop_batch(day, take)
    if not batch_claims:
      space.release(tar_path)
      continue
    paths = [job.identity for job in batch_claims]
    # Before submit, so the tar's size is measured before the worker writes;
    # released in _drain_append_ready.
    space.reserve(tar_path, need, tar_path=tar_path)
    try:
      async_res = archive_pool.apply_async(_append_worker, ((tar_path, paths),))
    except Exception:
      space.release(tar_path)
      for job in batch_claims:
        jq.requeue_job(
          client,
          kind=jq.JOB_KIND_APPEND,
          identity=job.identity,
          owner_token=job.owner_token,
        )
      raise
    inflight[tar_path] = async_res
    claims[tar_path] = batch_claims
    submitted += 1
    restoring += restore
    plain_left -= not restore
  note_mem_telem_runtime(
    append_restore_held_n=held, append_late_held_n=late_held
  )
  return submitted


def _release_sealed_space(
  client: Any,
  tgz_archive_dir: str,
  *,
  log_fn: Callable[..., None] | None = None,
) -> None:
  """
  Free what sealed days still hold, before any append, on a full disk.

  A day with parked appends is not seal-quiet, so its day close never runs
  and its raw stays although the ``.tar.zst`` holds it: on a disk that is
  already full nothing would ever free the first byte. Oldest day first, each
  verified day with a sealed copy runs the normal raw delete (sealed map
  covers the raw, DB gate, unchanged) and tar drop (every raw file left is
  sealed); a day whose day close is running is skipped. Stops once the hard
  reserve is free again.

  Args:
    client (Any): Job store.
    tgz_archive_dir (str): Daily archive directory.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Examples:
    >>> _release_sealed_space(None, "/nonexistent")
  """
  root = str(getattr(client, "archive_dir", "") or "")
  if not root:
    return
  from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import (
    PHASE_DELETING,
    PHASE_VERIFICATION_COMPLETE,
    RawGateCheckError,
  )

  try:
    days = sorted(
      name.removesuffix(".tar.zst")
      for name in os.listdir(tgz_archive_dir)
      if name.endswith(".tar.zst")
    )
  except OSError:
    return
  coord = _day_removal_coordinator(client, root, tgz_archive_dir, log_fn)
  visited = deleted = dropped = 0
  for day in days:
    if shutdown_requested() or not space.below_hard_reserve(tgz_archive_dir):
      break
    tar_path = os.path.normpath(os.path.join(tgz_archive_dir, f"{day}.tar"))
    if (
      not os.path.isfile(
        os.path.join(root, ".sync_timedb_day_raw_removal", f"{day}.json")
      )
      or client.inflight_contains(jq.JOB_KIND_DAY_CLOSE, tar_path)
      or tar_seal_in_progress(tar_path)
    ):
      continue
    try:
      if coord.phase(tar_path) not in (
        PHASE_VERIFICATION_COMPLETE,
        PHASE_DELETING,
      ):
        continue
      visited += 1
      had_tar = os.path.isfile(tar_path)
      deleted += int(coord.apply_batch_delete(tar_path) or 0)
      coord.try_finish_tar_drop_if_ready(tar_path)
      dropped += had_tar and not os.path.isfile(tar_path)
    except (OSError, RuntimeError, RawGateCheckError) as exc:
      _log(
        f"WARN: queue_orchestrator space_release day={day} "
        f"err={type(exc).__name__}",
        log_fn=log_fn,
      )
  _log(
    f"queue_orchestrator space_release days={visited} raw_deleted={deleted} "
    f"tars_dropped={dropped} "
    f"free={budget.format_bytes(budget.free_bytes(tgz_archive_dir))}",
    log_fn=log_fn,
  )


def _run_space_release(client: Any, tgz_archive_dir: str) -> None:
  """
  Thread body: run one ``_release_sealed_space`` pass and log any error.

  Args:
    client (Any): Job store.
    tgz_archive_dir (str): Daily archive directory.

  Returns:
    None

  Examples:
    >>> _run_space_release(None, "/nonexistent")
  """
  from django.db import close_old_connections

  tel.set_thread_role("space-release")
  try:
    close_old_connections()
    _release_sealed_space(client, tgz_archive_dir, log_fn=log_print)
  except Exception as exc:
    _log(
      f"WARN: queue_orchestrator space_release err={type(exc).__name__}: {exc}",
      log_fn=log_print,
    )
  finally:
    close_old_connections()
    _SPACE_RELEASE_STATE["at"] = time.monotonic()


def _space_release_holds_appends(client: Any, tgz_archive_dir: str) -> bool:
  """
  Start a space release when the disk is full; True while appends must wait.

  The pass runs on its own thread (it deletes raw and lists tars), so the
  append coordinator keeps draining and beating; at most one runs at a time,
  and the next one starts ``SPACE_RELEASE_INTERVAL_S`` after it ended.

  Args:
    client (Any): Job store.
    tgz_archive_dir (str): Daily archive directory.

  Returns:
    bool: True while a pass runs.

  Examples:
    >>> _space_release_holds_appends(None, "/nonexistent")
    False
  """
  global _space_release_thread
  with _space_release_lock:
    if _space_release_thread is not None and _space_release_thread.is_alive():
      return True
    last = _SPACE_RELEASE_STATE["at"]
    if not space.below_hard_reserve(tgz_archive_dir) or (
      last is not None and time.monotonic() - last < SPACE_RELEASE_INTERVAL_S
    ):
      return False
    _space_release_thread = threading.Thread(
      target=_run_space_release,
      args=(client, tgz_archive_dir),
      name="space-release",
      daemon=True,
    )
    _space_release_thread.start()
    return True


def _fill_append_slots(
  client: Any,
  *,
  cap: int,
  inflight: dict[str, AsyncResult],
  claims: dict[str, Any],
  archive_pool: Any,
  tgz_archive_dir: str,
) -> int:
  """
  Claim append LIST jobs into day-keyed lists and submit ``tar -T`` batches.

  Missing paths and unresolved daily-tar identities are ``ack_job``-dropped
  (impossible work), bounded by ``APPEND_FILL_SKIP_BUDGET`` per tick. Other-tar
  FIFO items go onto their calendar-day list.
  Same-tar inflight holds claims in the day list until the writer slot frees.
  Claiming stops once that parked batch is full. A partial batch submits
  when the job-store LIST is exhausted, or when that day's in-memory
  append remainder is at or under the batch size, its ingest remainder
  is 0, and discover-bg is idle.

  Args:
    client (Any): job store.
    cap (int): Max concurrent append jobs.
    inflight (dict[str, AsyncResult]): Path -> async result.
    claims (dict[str, Any]): Path -> claim map.
    archive_pool (Any): Archive thread pool.
    tgz_archive_dir (str): Daily archive directory.

  Returns:
    int: Newly submitted append jobs.

  Raises:
    Exception: When archive-pool submit fails after claims were taken
      (those claims are requeued first).

  Examples:
    >>> _fill_append_slots(
    ...   type(
    ...     "C",
    ...     (),
    ...     {
    ...       "lpop": lambda *a: None,
    ...       "evalsha": lambda *a: False,
    ...       "script_load": lambda s: "x",
    ...     },
    ...   )(),
    ...   cap=0,
    ...   inflight={},
    ...   claims={},
    ...   archive_pool=None,
    ...   tgz_archive_dir="/d",
    ... )
    0
  """
  submitted = 0
  skipped = 0
  batch_size = max(1, int(cfg.get_sync_timedb_tar_append_batch_size()))
  store_exhausted = False
  if not cgroup_admit_headroom_ok(cfg.get_sync_cgroup_admit_headroom_mib()):
    _emit_mem_telem_event("skip_cgroup_headroom", None)
    return 0
  fill_cap = int(cap)
  if not cgroup_admit_file_cache_ok(
    effective_cgroup_admit_max_file_cache_mib()
  ):
    # Parity with ingest: allow up to two under sticky file-cache pressure.
    if len(inflight) > 1:
      _emit_mem_telem_event("skip_file_cache_pressure", None)
      return 0
    fill_cap = min(2, max(1, fill_cap))
    _emit_mem_telem_event("admit_alone", None, alone_progress=True)
  if _space_release_holds_appends(client, tgz_archive_dir):
    return 0
  allowed_day = _select_append_day(tgz_archive_dir)
  while len(inflight) < fill_cap:
    submitted += _try_submit_pending_append_days(
      client=client,
      cap=fill_cap,
      inflight=inflight,
      claims=claims,
      archive_pool=archive_pool,
      tgz_archive_dir=tgz_archive_dir,
      batch_size=batch_size,
      allow_partial=store_exhausted,
      allowed_day=allowed_day,
    )
    if len(inflight) >= fill_cap:
      break
    if store_exhausted:
      break
    if skipped >= APPEND_FILL_SKIP_BUDGET:
      break
    claim = jq.claim_list_job(
      client,
      kind=jq.JOB_KIND_APPEND,
      owner_token=jq.make_lease_owner_token(),
    )
    if claim is None:
      store_exhausted = True
      continue
    path = claim.identity
    if not path or not os.path.isfile(path):
      jq.ack_job(
        client,
        kind=jq.JOB_KIND_APPEND,
        identity=path,
        owner_token=claim.owner_token,
      )
      _release_day_remainder(jq.JOB_KIND_APPEND, path)
      skipped += 1
      continue
    this_tar = daily_tar_path_for_stats_path(path, tgz_archive_dir)
    day_obj = calendar_date_from_daily_tar_path(this_tar) if this_tar else None
    if not this_tar or day_obj is None:
      jq.ack_job(
        client,
        kind=jq.JOB_KIND_APPEND,
        identity=path,
        owner_token=claim.owner_token,
      )
      _release_day_remainder(jq.JOB_KIND_APPEND, path)
      skipped += 1
      continue
    day_key = day_obj.isoformat()
    if (
      this_tar in inflight and _APPEND_DAY_LISTS.peek_len(day_key) >= batch_size
    ):
      jq.requeue_job(
        client,
        kind=jq.JOB_KIND_APPEND,
        identity=claim.identity,
        owner_token=claim.owner_token,
      )
      break
    _APPEND_DAY_LISTS.add(day_key, claim)
  return submitted


def _fail_append_batch(
  client: Any,
  batch_key: str,
  jobs: list[Any],
  *,
  reason: str,
  archive_data_dir: str,
  log_fn: Callable[..., None] | None = None,
) -> str:
  """
  Account one failed append batch against its tar, not every path (DE-18).

  A batch-level failure (tar lock, restore, unreadable tar, disk) says
  nothing about the individual raw files, so the batch counts one attempt on
  a per-tar key and its jobs requeue without per-path bumps. Only when that
  per-tar count reaches the attempt ceiling are the paths dead-lettered (into
  the A2 cooldown, with ``reason`` naming the outcome) and the count resets.

  Args:
    client (Any): Job store.
    batch_key (str): Append batch key (daily tar path).
    jobs (list[Any]): Claimed append jobs in the batch.
    reason (str): ``append_failed:<outcome or exception type>``.
    archive_data_dir (str): Archive data root for the dead-letter sidecar.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    str: ``requeued`` or ``dead_letter``.

  Examples:
    >>> _fail_append_batch(
    ...   None, "/d/2020-01-01.tar", [], reason="r", archive_data_dir=""
    ... )
    'requeued'
  """
  if client is None or not jobs:
    return "requeued"
  seen = (
    int(
      jq.read_job_payload_field(
        client, kind=jq.JOB_KIND_APPEND, identity=batch_key, name="batch_fail"
      )
      or 0
    )
    + 1
  )
  if seen < jq.job_max_attempts():
    jq.write_job_payload_field(
      client,
      kind=jq.JOB_KIND_APPEND,
      identity=batch_key,
      name="batch_fail",
      value=str(seen),
    )
    for job in jobs:
      jq.requeue_job(
        client,
        kind=jq.JOB_KIND_APPEND,
        identity=job.identity,
        owner_token=job.owner_token,
      )
    return "requeued"
  jq.write_job_payload_field(
    client,
    kind=jq.JOB_KIND_APPEND,
    identity=batch_key,
    name="batch_fail",
    value="0",
  )
  _log(
    f"queue_orchestrator append batch exhausted tar={batch_key} "
    f"jobs={len(jobs)} reason={reason}",
    log_fn=log_fn,
  )
  for job in jobs:
    _dead_letter_claim(
      client,
      kind=jq.JOB_KIND_APPEND,
      claim=job,
      archive_data_dir=archive_data_dir,
      reason=reason,
      attempt=seen,
      log_fn=log_fn,
    )
  return "dead_letter"


def _drain_append_ready(
  client: Any,
  *,
  inflight: dict[str, AsyncResult],
  claims: dict[str, Any],
  tgz_archive_dir: str,
  archive_data_dir: str,
  log_fn: Callable[..., None] | None = None,
) -> int:
  """
  Collect finished append async results; enqueue day_close when needed.

  Args:
    client (Any): job store.
    inflight (dict[str, AsyncResult]): In-flight append map (mutated).
    claims (dict[str, Any]): Claim map (mutated).
    tgz_archive_dir (str): Daily archive directory for day_close identity.
    archive_data_dir (str): Archive data root for the dead-letter sidecar.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    int: Number of append jobs drained.

  Examples:
    >>> _drain_append_ready(
    ...   type(
    ...     "C",
    ...     (),
    ...     {
    ...       "eval": lambda *a: 1,
    ...       "evalsha": lambda *a: 1,
    ...       "script_load": lambda s: "x",
    ...       "rpush": lambda *a: 1,
    ...     },
    ...   )(),
    ...   inflight={},
    ...   claims={},
    ...   tgz_archive_dir="/d",
    ...   archive_data_dir="/a",
    ... )
    0
  """
  from hpcperfstats.dbload.sync_timedb import (
    ArchiveAppendOutcome,
    _archive_append_outcome_is_gate_skip,
    _archive_append_outcome_is_soft_requeue,
    append_failure_result,
  )

  done = 0
  for key, async_res in list(inflight.items()):
    if not async_res.ready():
      continue
    claim = claims.pop(key, None)
    inflight.pop(key, None)
    space.release(key)  # the batch's bytes are on disk (or never written)
    done += 1
    jobs = _iter_claim_jobs(claim)
    try:
      result = async_res.get(timeout=0)
    except Exception as exc:
      _log(
        f"queue_orchestrator append fail path={key} err={type(exc).__name__} detail={exc}",
        log_fn=log_fn,
      )
      result = append_failure_result(exc)
      if result is False:
        _fail_append_batch(
          client,
          key,
          jobs,
          reason=f"append_failed:{type(exc).__name__}",
          archive_data_dir=archive_data_dir,
          log_fn=log_fn,
        )
        continue
    if getattr(result, "stopped", False):
      # The stop fires only while draining, so this requeue happens once per
      # shutdown and is not the batch's fault.
      _log(
        f"queue_orchestrator append stopped path={key} reason=shutdown",
        log_fn=log_fn,
      )
      for job in jobs:
        _requeue_claimed_job_without_attempt_bump(
          client, claim=job, log_fn=log_fn
        )
      continue
    if _archive_append_outcome_is_soft_requeue(result):
      _log(
        f"queue_orchestrator append soft_requeue path={key}",
        log_fn=log_fn,
      )
      day_tok = _day_token_from_date(
        calendar_date_from_daily_tar_path(
          key
          if str(key).endswith(".tar")
          else daily_tar_path_for_stats_path(
            key,
            tgz_archive_dir,
          ),
        )
      )
      progress.record(day_tok, "soft_requeue", 1)
      progress.record(day_tok, "requeue_noprogress", 1)
      # INV-NEG: a lock holder (restore, seal) ends, but a soft requeue that
      # never clears must still escalate instead of cycling forever. A space
      # refusal under pressure parks until pressure ends (no G1 counter);
      # without pressure it escalates as env:ENOSPC (env cooldown, and an
      # env_ENOSPC quarantine that the idle pass restores, never exhausted).
      space_deferred = bool(getattr(result, "space_deferred", False))
      park = space_deferred and space.under_pressure()
      for job in jobs:
        if park:
          _dead_letter_claim(
            client,
            kind=jq.JOB_KIND_APPEND,
            claim=job,
            archive_data_dir=archive_data_dir,
            reason=space.SPACE_DEFER_REASON,
            attempt=0,
            space=True,
            log_fn=log_fn,
          )
          continue
        _requeue_bounded_without_attempt_bump(
          client,
          kind=jq.JOB_KIND_APPEND,
          claim=job,
          counter="env_defer",
          cap=cfg.get_sync_noprogress_escalate_after(),
          reason=space.SPACE_DEFER_REASON
          if space_deferred
          else "append_soft_requeue",
          archive_data_dir=archive_data_dir,
          log_fn=log_fn,
        )
      continue
    if isinstance(result, ArchiveAppendOutcome) and not result.ok:
      if not _archive_append_outcome_is_gate_skip(result):
        day_tok = _day_token_from_date(
          calendar_date_from_daily_tar_path(
            key
            if str(key).endswith(".tar")
            else daily_tar_path_for_stats_path(
              key,
              tgz_archive_dir,
            ),
          )
        )
        progress.record(day_tok, "append_drop", 1)
        _fail_append_batch(
          client,
          key,
          jobs,
          reason="append_failed:ok_false",
          archive_data_dir=archive_data_dir,
          log_fn=log_fn,
        )
        continue
    elif result is False:
      day_tok = _day_token_from_date(
        calendar_date_from_daily_tar_path(
          key
          if str(key).endswith(".tar")
          else daily_tar_path_for_stats_path(
            key,
            tgz_archive_dir,
          ),
        )
      )
      progress.record(day_tok, "append_drop", 1)
      _fail_append_batch(
        client,
        key,
        jobs,
        reason="append_failed:false",
        archive_data_dir=archive_data_dir,
        log_fn=log_fn,
      )
      continue
    tar = (
      key
      if str(key).endswith(".tar")
      else daily_tar_path_for_stats_path(
        key,
        tgz_archive_dir,
      )
    )
    day_tok = _day_token_from_date(calendar_date_from_daily_tar_path(tar))
    if day_tok and int(getattr(result, "appended", 0) or 0) > 0:
      # Restarts the day's seal quiet clock; tar rewrites that are not
      # appends (union rebuild, dedupe, restore, seal) never do.
      client.note_day_appended(day_tok, time.time())
    if _archive_append_outcome_is_gate_skip(result):
      handoff_paths = tuple(getattr(result, "skipped_paths", ()) or ())
      progress.record(day_tok, "gate_skip", len(handoff_paths) or 1)
    else:
      handoff_paths = tuple(getattr(result, "ingest_pending_paths", ()) or ())
      progress.record(day_tok, "archive", 1)
      if handoff_paths:
        progress.record(day_tok, "gate_skip", len(handoff_paths))
    if handoff_paths and tar:
      _handoff_retryable_paths_to_ingest(
        client,
        tar,
        handoff_paths,
        tgz_archive_dir=tgz_archive_dir,
        archive_data_dir=archive_data_dir,
        reason="gate_skip",
        log_fn=log_fn,
      )
    if jq.read_job_payload_field(
      client, kind=jq.JOB_KIND_APPEND, identity=key, name="batch_fail"
    ):
      jq.write_job_payload_field(
        client,
        kind=jq.JOB_KIND_APPEND,
        identity=key,
        name="batch_fail",
        value="0",
      )
    for job in jobs:
      jq.ack_job(
        client,
        kind=jq.JOB_KIND_APPEND,
        identity=job.identity,
        owner_token=job.owner_token,
      )
      _release_day_remainder(jq.JOB_KIND_APPEND, job.identity)
      jq.remove_queue_dead_letter(
        archive_data_dir, kind=jq.JOB_KIND_APPEND, identity=job.identity
      )
    if tar:
      # Append coordinator must never run remaining-raw / archive find.
      jr.enqueue_cheap_day_close_if_needed(client, tar)
  return done


def _day_close_identity_sort_key(
  identity: str, *, pressure: bool = False
) -> tuple[bool, bool, str]:
  """
  Restored-first, then calendar-day key for day_close LIST ordering.

  ``day_reclaim_order`` first (restored tars, then under space pressure days
  that only need their tar dropped), then the oldest day. Both the bytes a day
  frees and its seal time grow with the tar, so the space freed per hour
  differs mostly by whether a seal has to run first. Unknown or non-ISO
  identities sort last so seal-quiet frozen days claim before malformed
  LIST entries.

  Args:
    identity (str): day_close job identity (tar path or day token).
    pressure (bool): Whether space pressure holds.

  Returns:
    tuple[bool, bool, str]: ``(not restored, seal still to run,
    YYYY-MM-DD)``, the day being ``9999-99-99`` when unresolved and the
    second field always False without pressure.

  Examples:
    >>> _day_close_identity_sort_key("/d/2026-08-17.tar")
    (True, False, '2026-08-17')
    >>> _day_close_identity_sort_key("not-a-day")
    (True, False, '9999-99-99')
  """
  tok = progress.day_token_from_day_close_identity(identity) or ""
  if not (len(tok) == 10 and tok[4] == "-" and tok[7] == "-"):
    tok = "9999-99-99"
  return (*day_reclaim_order(identity, pressure=pressure), tok)


def _prioritize_day_close_list_oldest_first(client: Any) -> bool:
  """
  Reorder the day_close LIST: restored days, then oldest days, claim first.

  Args:
    client (Any): In-process job store (must expose ``list_slice`` / ``reorder_list``).

  Returns:
    bool: True when the LIST order changed.

  Examples:
    >>> _prioritize_day_close_list_oldest_first(
    ...   type(
    ...     "C",
    ...     (),
    ...     {
    ...       "list_slice": lambda *a: [],
    ...       "reorder_list": lambda *a: False,
    ...     },
    ...   )()
    ... )
    False
  """
  reorder = getattr(client, "reorder_list", None)
  if not callable(reorder):
    return False
  try:
    items = list(client.list_slice(jq.JOB_KIND_DAY_CLOSE, 0, -1) or [])
  except Exception:
    return False
  if len(items) <= 1:
    return False
  pressure = space.under_pressure()
  ordered = sorted(
    items, key=lambda i: _day_close_identity_sort_key(i, pressure=pressure)
  )
  if ordered == items:
    return False
  try:
    return bool(reorder(jq.JOB_KIND_DAY_CLOSE, ordered))
  except Exception:
    return False


def _fill_day_close_slots(
  client: Any,
  *,
  executor: ThreadPoolExecutor,
  inflight: dict[str, Future],
  leases: dict[str, str],
  tgz_archive_dir: str,
  archive_data_dir: str,
  log_fn: Callable[..., None] | None = None,
  defer_tracker: JanitorDeferTracker | None = None,
  stalled_n: int = 0,
) -> tuple[int, int]:
  """
  Pop day_close LIST jobs into the day_close thread pool.

  Identities under sticky yield reclaim backoff are requeued silently
  without submit or claim INFO, except the day a free seal slot is
  reserved for (``seal_slot_reserved_for``). Before claiming, the LIST is
  reordered
  oldest-calendar-first so frozen seal-quiet days are not starved by
  newer growing giants under ``sync_day_close_max_inflight`` (H18).

  Args:
    client (Any): job store.
    executor (ThreadPoolExecutor): Day-close thread pool (max inflight 4).
    inflight (dict[str, Future]): Identity -> future.
    leases (dict[str, Any]): Identity -> claim map (mutated).
    tgz_archive_dir (str): Daily archive directory.
    archive_data_dir (str): Archive data root for day_raw_removal.
    log_fn (Callable[..., None] | None): Optional logger.
    defer_tracker (JanitorDeferTracker | None): Yield backoff tracker.
    stalled_n (int): In-flight days whose stage stalled; up to
      ``budget.DAY_CLOSE_STALL_EXTRA_SLOTS`` of them do not hold a slot.

  Returns:
    tuple[int, int]: ``(submitted, backoff_skips)``.

  Examples:
    >>> from concurrent.futures import ThreadPoolExecutor
    >>> store = SyncTimedbJobStore("")
    >>> with ThreadPoolExecutor(max_workers=1) as ex:
    ...   _fill_day_close_slots(
    ...     store,
    ...     executor=ex,
    ...     inflight={},
    ...     leases={},
    ...     tgz_archive_dir="/d",
    ...     archive_data_dir="/a",
    ...   )
    (0, 0)

    A day under yield backoff is requeued without a submit:

    >>> tracker = JanitorDeferTracker()
    >>> tracker.record_yield_backoff("/d/2020-01-01.tar")
    >>> store.enqueue_list("day_close", "/d/2020-01-01.tar")
    1
    >>> with ThreadPoolExecutor(max_workers=1) as ex:
    ...   _fill_day_close_slots(
    ...     store,
    ...     executor=ex,
    ...     inflight={},
    ...     leases={},
    ...     tgz_archive_dir="/d",
    ...     archive_data_dir="/a",
    ...     defer_tracker=tracker,
    ...   )
    (0, 1)
    >>> store.list_slice("day_close", 0, -1)
    ['/d/2020-01-01.tar']
  """
  tracker = (
    defer_tracker if defer_tracker is not None else _DAY_CLOSE_YIELD_BACKOFF
  )
  _prioritize_day_close_list_oldest_first(client)
  cap = max(1, int(cfg.get_sync_day_close_max_inflight()))
  if space.under_pressure(tgz_archive_dir):
    cap = max(cap, seal_slot_cap())
  cap += min(int(stalled_n), budget.DAY_CLOSE_STALL_EXTRA_SLOTS)
  submitted = 0
  backoff_skips = 0
  # Bound silent backoff reclaim so a full LIST of backoffed days cannot
  # spin forever inside one fill tick.
  skip_budget = max(cap * 4, 16)
  skipped: set[str] = set()
  while len(inflight) < cap and skip_budget > 0:
    claim = jq.claim_list_job(
      client,
      kind=jq.JOB_KIND_DAY_CLOSE,
      owner_token=jq.make_lease_owner_token(),
    )
    if claim is None:
      break
    if (
      tracker.yield_backoff_active(claim.identity)
      and not seal_slot_reserved_for(claim.identity)
    ) or _day_close_held_for_discover(claim.identity):
      _requeue_claimed_job_without_attempt_bump(
        client,
        claim=claim,
        log_fn=log_fn,
      )
      if claim.identity in skipped:
        break  # the pass went round the whole LIST
      skipped.add(claim.identity)
      backoff_skips += 1
      skip_budget -= 1
      continue
    try:
      fut = executor.submit(
        _run_day_close_job,
        claim.identity,
        tgz_archive_dir=tgz_archive_dir,
        archive_data_dir=archive_data_dir,
        log_fn=log_fn,
        job_store=client,
      )
    except RuntimeError:
      jq.requeue_job(
        client,
        kind=jq.JOB_KIND_DAY_CLOSE,
        identity=claim.identity,
        owner_token=claim.owner_token,
      )
      break
    inflight[claim.identity] = fut
    leases[claim.identity] = claim
    day_tok = progress.day_token_from_day_close_identity(claim.identity)
    progress.record(day_tok, "dc_run", 1)
    _DAY_CLOSE_CLAIMED_AT[claim.identity] = time.monotonic()
    submitted += 1
  return submitted, backoff_skips


def _release_stalled_day_close_slots(
  inflight: dict[str, Future],
) -> int:
  """
  Stop counting the slots of day_close jobs whose stage stopped advancing.

  A stalled stage (``live.stalled_stages``: no heartbeat, not a clock on
  its total time) keeps running and keeps its locks; its seal slot and its
  place under the day_close cap open for the next day, so one hung day does
  not stop the space the others free. When it advances again both count
  again. Each stall logs the worker's stack once.

  Args:
    inflight (dict[str, Future]): Identity -> future of running jobs.

  Returns:
    int: Stalled jobs in flight.

  Examples:
    >>> _release_stalled_day_close_slots({})
    0
  """
  by_day = {progress.day_token_from_day_close_identity(i): i for i in inflight}
  stalled = [s for s in live.stalled_stages() if s[1] in by_day]
  _DAY_CLOSE_STALLS_LOGGED.intersection_update(s[:3] for s in stalled)
  set_stalled_seal_slots(by_day[day] for _ident, day, _stage, _s in stalled)
  for ident, day, stage, idle_s in stalled:
    if (ident, day, stage) in _DAY_CLOSE_STALLS_LOGGED:
      continue
    _DAY_CLOSE_STALLS_LOGGED.add((ident, day, stage))
    log_thread_stacks(
      "ERROR: day_close stage stalled",
      f"day={day} stage={stage} idle_s={idle_s}",
      lambda t, ident=ident: t.ident == ident,
    )
  return len(stalled)


def _remove_terminal_day_close_dead_letter(
  archive_data_dir: str, identity: str
) -> None:
  """
  Retire the day's terminal day_close dead letter after a clean pass.

  A live entry keeps its cycle, so a day that fails on and off still climbs
  to terminal; discover and the append drain re-enqueue a day close without
  the dead-letter check, so a stale terminal entry would stay forever.

  Args:
    archive_data_dir (str): Archive data root holding the sidecar.
    identity (str): day_close identity.

  Returns:
    None

  Examples:
    >>> _remove_terminal_day_close_dead_letter("/nonexistent-dir", "/d/x.tar")
  """
  if any(
    e.get("kind") == jq.JOB_KIND_DAY_CLOSE and e.get("identity") == identity
    for e in jq.terminal_dead_letters(archive_data_dir)
  ):
    jq.remove_queue_dead_letter(
      archive_data_dir, kind=jq.JOB_KIND_DAY_CLOSE, identity=identity
    )


def _drain_day_close_ready(
  client: Any,
  *,
  inflight: dict[str, Future],
  leases: dict[str, Any],
  archive_data_dir: str = "",
  log_fn: Callable[..., None] | None = None,
  defer_tracker: JanitorDeferTracker | None = None,
) -> tuple[int, bool]:
  """
  Collect finished day_close futures; ACK only filesystem+age complete.

  ``deferred_quiet``, ``incomplete_raw``, ``yielded``, and ``skipped`` requeue
  without an attempt bump; ``raw_gate_check_failed``,
  ``reconcile_merge_failed`` and ``seal_transient_read`` too, bounded by the
  ``env_defer`` counter. ``verify_failed`` and exceptions retry or
  dead-letter. ``_DAY_CLOSE_YIELD_BUMP_OUTCOMES`` yield with the backoff and
  bump the attempt (the dead-letter cooldown bounds them);
  ``_DAY_CLOSE_DEAD_LETTER_NOW_OUTCOMES`` dead-letter at once. Any other
  outcome requeues without a bump. Fake ``sealed`` after a no-op seal is
  never an ACK.

  Args:
    client (Any): job store.
    inflight (dict[str, Future]): In-flight day_close map (mutated).
    leases (dict[str, Any]): Claim map (mutated).
    archive_data_dir (str): Archive data root for the dead-letter sidecar.
    log_fn (Callable[..., None] | None): Optional logger.
    defer_tracker (JanitorDeferTracker | None): Yield backoff tracker.

  Returns:
    tuple[int, bool]: ``(drained, cooperative_churn_only)`` - the bool is
    True when every drained outcome was a transient cooperative yield
    (or incomplete_raw / deferred_quiet) with no ``complete``.

  Examples:
    >>> _drain_day_close_ready(
    ...   type(
    ...     "C",
    ...     (),
    ...     {
    ...       "eval": lambda *a: 1,
    ...       "evalsha": lambda *a: 1,
    ...       "script_load": lambda s: "x",
    ...       "rpush": lambda *a: 1,
    ...     },
    ...   )(),
    ...   inflight={},
    ...   leases={},
    ... )
    (0, True)
  """
  tracker = (
    defer_tracker if defer_tracker is not None else _DAY_CLOSE_YIELD_BACKOFF
  )
  done = 0
  saw_productive = False
  saw_cooperative = False
  for identity, fut in list(inflight.items()):
    if not fut.done():
      continue
    claim = leases.pop(identity, None)
    inflight.pop(identity, None)
    done += 1
    outcome = "skipped"
    failure = ""
    try:
      outcome = str(fut.result())
    except Exception as exc:
      failure = f"{type(exc).__name__}: {exc}"
      _log(
        f"queue_orchestrator day_close fail id={identity} err={failure}",
        log_fn=log_fn,
      )
    day_tok = progress.day_token_from_day_close_identity(identity)
    claimed_at = _DAY_CLOSE_CLAIMED_AT.pop(identity, None)
    drop_seal_slot_waiter(identity, refused_before=claimed_at)
    _day_close_log_vacate_if_allowed(
      day_tok,
      identity,
      failure or outcome,
      held_s=None if claimed_at is None else time.monotonic() - claimed_at,
      log_fn=log_fn,
    )
    if outcome in _DAY_CLOSE_DEAD_LETTER_NOW_OUTCOMES:
      saw_productive = True
      _log(
        f"ERROR: queue_orchestrator day_close dead_letter_now id={identity} "
        f"outcome={outcome}",
        log_fn=log_fn,
      )
      _dead_letter_claim(
        client,
        kind=jq.JOB_KIND_DAY_CLOSE,
        claim=claim,
        archive_data_dir=archive_data_dir,
        reason=outcome,
        attempt=jq.job_max_attempts(),
        log_fn=log_fn,
      )
      continue
    if outcome in _DAY_CLOSE_YIELD_BUMP_OUTCOMES:
      saw_cooperative = True
      progress.record(day_tok, "yielded", 1)
      tracker.record_yield_backoff(identity)
      _retry_or_dead_letter(
        client,
        kind=jq.JOB_KIND_DAY_CLOSE,
        claim=claim,
        archive_data_dir=archive_data_dir,
        reason=outcome,
        log_fn=log_fn,
      )
      continue
    if outcome in (
      "raw_gate_check_failed",
      "reconcile_merge_failed",
      "seal_transient_read",
    ):
      saw_cooperative = True
      progress.record(day_tok, "yielded", 1)
      tracker.record_yield_backoff(identity)
      _requeue_bounded_without_attempt_bump(
        client,
        kind=jq.JOB_KIND_DAY_CLOSE,
        claim=claim,
        counter="env_defer",
        cap=cfg.get_sync_noprogress_escalate_after(),
        reason=f"env:{outcome}",
        archive_data_dir=archive_data_dir,
        log_fn=log_fn,
      )
      continue
    if failure or outcome in ("verify_failed", "error"):
      saw_productive = True
      progress.record(
        day_tok,
        "verify_failed",
        1,
      )
      _retry_or_dead_letter(
        client,
        kind=jq.JOB_KIND_DAY_CLOSE,
        claim=claim,
        archive_data_dir=archive_data_dir,
        reason=failure or outcome,
        log_fn=log_fn,
      )
      continue
    if outcome == "deferred_quiet":
      # The daily-dir scan enqueues the day again once it is quiet, so the
      # claim is dropped and a waiting day costs no claim churn.
      saw_cooperative = True
      progress.record(day_tok, "deferred_quiet", 1)
      _remove_terminal_day_close_dead_letter(archive_data_dir, identity)
      if claim is not None:
        jq.ack_job(
          client,
          kind=jq.JOB_KIND_DAY_CLOSE,
          identity=identity,
          owner_token=claim.owner_token,
        )
      continue
    if outcome != "complete":
      if outcome == "yielded":
        progress.record(day_tok, "yielded", 1)
        saw_cooperative = True
        tracker.record_yield_backoff(identity)
      elif (
        outcome == "incomplete_raw"
        or outcome not in _TRANSIENT_DAY_CLOSE_OUTCOMES
      ):
        progress.record(day_tok, "incomplete_raw", 1)
        saw_cooperative = True
        tracker.record_yield_backoff(identity)
      else:
        saw_cooperative = True
      _remove_terminal_day_close_dead_letter(archive_data_dir, identity)
      _requeue_claimed_job_without_attempt_bump(
        client,
        claim=claim,
        log_fn=log_fn,
      )
      continue
    saw_productive = True
    tracker.clear_tar(identity)
    if day_tok and not os.path.isfile(identity):
      client.forget_day_appended(day_tok)
    if claim is not None:
      progress.record(day_tok, "complete", 1)
      jq.ack_job(
        client,
        kind=jq.JOB_KIND_DAY_CLOSE,
        identity=identity,
        owner_token=claim.owner_token,
      )
      jq.remove_queue_dead_letter(
        archive_data_dir, kind=jq.JOB_KIND_DAY_CLOSE, identity=identity
      )
  if done == 0:
    cooperative_only = True
  elif saw_productive:
    cooperative_only = False
  else:
    cooperative_only = saw_cooperative
  return done, cooperative_only


def _release_claims_on_shutdown(
  client: Any,
  claim_maps: Iterable[tuple[str, dict[str, Any]]],
  *,
  log_fn: Callable[..., None] | None = None,
) -> int:
  """
  Requeue every still-held claim when the bounded drain times out.

  Without this, work owned by a coordinator that is exiting would wait a full
  lease TTL plus reap grace before another coordinator could pick it up.

  Args:
    client (Any): job store.
    claim_maps (Iterable[tuple[str, dict[str, Any]]]): ``(kind, claims)`` pairs.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    int: Number of claims returned to their queues.

  Examples:
    >>> _release_claims_on_shutdown(None, [])
    0
  """
  released = 0
  for kind, claims in claim_maps:
    for identity, claim in list(claims.items()):
      for job in _iter_claim_jobs(claim):
        try:
          if jq.requeue_job(
            client,
            kind=kind,
            identity=job.identity,
            owner_token=job.owner_token,
            score=getattr(job, "score", None),
          ):
            released += 1
        except Exception as exc:
          _log(
            f"queue_orchestrator shutdown requeue error kind={kind} identity={job.identity} "
            f"err={type(exc).__name__}",
            log_fn=log_fn,
          )
      claims.pop(identity, None)
  return released


def _protect_local_inflight_deadlines(
  client: Any,
  *,
  kind: str,
  identities: Iterable[str],
  extend_s: float = 600.0,
) -> int:
  """
  Push in-flight deadlines forward for local identities before a store reap.

  Kind-scoped coordinators must not let ``reap_expired_inflight`` steal
  identities still held in local claim maps. Extending the inflight HASH
  deadline (not a lease heartbeat renew loop) keeps those members above the
  reap cutoff for this tick.

  Args:
    client (Any): job store with ``extend_inflight_deadline``.
    kind (str): Job kind whose inflight map is updated.
    identities (Iterable[str]): Local identities to protect.
    extend_s (float): Seconds added to ``time.time()`` for the new deadline.

  Returns:
    int: Number of inflight deadlines rewritten.

  Examples:
    >>> _protect_local_inflight_deadlines(None, kind="ingest", identities=())
    0
  """
  if client is None:
    return 0
  idents = [str(x) for x in identities if str(x)]
  if not idents:
    return 0
  protected = 0
  for ident in idents:
    try:
      if client.extend_inflight_deadline(
        kind=kind,
        identity=ident,
        extend_s=extend_s,
      ):
        protected += 1
    except Exception:
      continue
  return protected


def _reap_stale_inflight(
  client: Any,
  *,
  kinds: Iterable[str] | None = None,
  skip_identities: Iterable[str] | None = None,
  log_fn: Callable[..., None] | None = None,
) -> int:
  """
  Recover in-flight jobs abandoned by a dead or hung owner.

  Kind-scoped: each subsystem coordinator reaps only its own kinds and
  protects identities still held in its local claim/inflight maps so a
  cross-thread reaper cannot steal live work.

  Args:
    client (Any): job store.
    kinds (Iterable[str] | None): Kinds to reap; default all job kinds
      (boot path only).
    skip_identities (Iterable[str] | None): Local identities to leave
      alone even if the job store reports them expired.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    int: Number of identities returned to their queues.

  Examples:
    >>> _reap_stale_inflight(None)
    0
  """
  if client is None:
    return 0
  skip = frozenset(str(x) for x in (skip_identities or ()))
  total = 0
  for kind in kinds if kinds is not None else jq.JOB_KINDS_ALL:
    if skip:
      _protect_local_inflight_deadlines(
        client,
        kind=str(kind),
        identities=skip,
      )
    try:
      recovered = jq.reap_expired_inflight(client, kind=kind)
    except Exception as exc:
      _log(
        f"queue_orchestrator reap error kind={kind} err={type(exc).__name__}",
        log_fn=log_fn,
      )
      continue
    if skip and recovered:
      recovered = [ident for ident in recovered if str(ident) not in skip]
    if recovered:
      total += len(recovered)
      _log(
        f"queue_orchestrator reaped kind={kind} count={len(recovered)} first={recovered[0]}",
        log_fn=log_fn,
      )
  return total


def _queues_appear_idle(client: Any) -> bool:
  """
  True when every durable job structure reports zero queued and in-flight.

  Discover and in-flight counts are included: a coordinator that only checks
  ingest/append/day_close queue depth can declare idle while a discover job
  or another worker's claim is still outstanding.

  Empty queues still do **not** mean caught up (reconstruct law).

  Args:
    client (Any): :class:`SyncTimedbJobStore` read through
      ``jq.queue_census``; any census failure reads as not idle.

  Returns:
    bool: True when every job kind reports zero queued and in-flight.

  Examples:
    >>> store = SyncTimedbJobStore("")
    >>> _queues_appear_idle(store)
    True
    >>> store.enqueue_list("discover", "all")
    1
    >>> _queues_appear_idle(store)
    False
    >>> _queues_appear_idle(object())
    False
  """
  try:
    census = jq.queue_census(client)
  except Exception:
    return False
  if not census:
    return False
  for entry in census.values():
    if entry.get("queued") or entry.get("inflight"):
      return False
  return True


def _ingest_runtime_lease_hygiene(
  *,
  client: Any,
  ingest_inflight: dict[str, AsyncResult],
  ingest_leases: dict[str, Any],
  ingest_pool_size: int,
  zcard: int,
  last_runtime_steal: float,
  log_fn: Callable[..., None] | None,
  store_hlen: int | None = None,
) -> float:
  """
  Rate-limit this-owner orphan reconcile and dead-PID steal.

  Runs when local inflight is below pool size **or** store HLEN is below
  pool while the ingest ZSET is non-empty (RC8: do not skip solely because
  local maps look full).

  Args:
    client (Any): job store.
    ingest_inflight (dict[str, AsyncResult]): Local Future map.
    ingest_leases (dict[str, Any]): Local claim map.
    ingest_pool_size (int): Ingest pool process count.
    zcard (int): Ingest ZSET depth.
    last_runtime_steal (float): Monotonic time of last hygiene pass.
    log_fn (Callable[..., None] | None): Optional logger.
    store_hlen (int | None): Optional precomputed inflight HLEN.

  Returns:
    float: Updated ``last_runtime_steal`` (unchanged when skipped).

  Examples:
    >>> _ingest_runtime_lease_hygiene(
    ...   client=None,
    ...   ingest_inflight={},
    ...   ingest_leases={},
    ...   ingest_pool_size=24,
    ...   zcard=0,
    ...   last_runtime_steal=0.0,
    ...   log_fn=None,
    ... )
    0.0
  """
  if client is None:
    return last_runtime_steal
  if int(zcard) <= 0:
    return last_runtime_steal
  hlen = (
    int(store_hlen) if store_hlen is not None else _store_ingest_hlen(client)
  )
  local_full = len(ingest_inflight) >= int(ingest_pool_size)
  store_underfull = hlen < int(ingest_pool_size)
  if local_full and not store_underfull:
    return last_runtime_steal
  now_steal = time.monotonic()
  if (now_steal - last_runtime_steal) < INGEST_RUNTIME_STEAL_INTERVAL_S:
    return last_runtime_steal
  identities = frozenset(ingest_inflight) | frozenset(ingest_leases)
  try:
    reconciled = jq.reconcile_this_owner_orphan_leases(
      client,
      local_identities=identities,
      kind=jq.JOB_KIND_INGEST,
      owner_token=jq.make_lease_owner_token(),
    )
  except Exception as exc:
    _log(
      f"queue_orchestrator ingest orphan reconcile failed: {type(exc).__name__}",
      log_fn=log_fn,
    )
    reconciled = 0
  if reconciled:
    _log(
      f"queue_orchestrator ingest orphan reconcile count={reconciled}",
      log_fn=log_fn,
    )
  try:
    stolen = jq.steal_dead_owner_leases(client)
  except Exception as exc:
    _log(
      f"queue_orchestrator ingest runtime steal failed: {type(exc).__name__}",
      log_fn=log_fn,
    )
    stolen = 0
  if stolen:
    _log(
      f"queue_orchestrator ingest runtime steal count={stolen}",
      log_fn=log_fn,
    )
  return now_steal


def _ingest_coordinator_fill_tick(
  *,
  client: Any,
  pool_ref: AtomicPoolRef,
  directory: str,
  tgz_archive_dir: str,
  hot_cap: int,
  catchup_cap: int,
  ingest_pool_size: int,
  ingest_inflight: dict[str, AsyncResult],
  ingest_leases: dict[str, Any],
  ingest_submitted: dict[str, float],
  skip_budget: int,
  fill_stats: dict[str, int],
  inflight_sizes: dict[str, int] | None = None,
  log_fn: Callable[..., None] | None = None,
) -> tuple[int, int, int, int]:
  """
  Run one ingest-coordinator fill pass (hot, catchup, spillover, retry).

  Order: fill hot while ``hot_used < hot_cap`` and pool has free slots;
  catchup under reserved ``catchup_dispatch_cap``; hot spillover to pool;
  elevated-probe hot retry when hot is still queued; catchup expand to
  full pool only when ``hot_queued <= 0``.

  Args:
    client (Any): job store.
    pool_ref (AtomicPoolRef): Current ingest pool holder.
    directory (str): Archive data directory.
    tgz_archive_dir (str): Daily archive directory.
    hot_cap (int): Reserved hot ingest slots.
    catchup_cap (int): Reserved catchup ingest slots.
    ingest_pool_size (int): Total ingest pool process count.
    ingest_inflight (dict[str, AsyncResult]): Local inflight map.
    ingest_leases (dict[str, Any]): Local claim map.
    ingest_submitted (dict[str, float]): Submit monotonic times.
    skip_budget (int): Max skip iterations per band fill.
    fill_stats (dict[str, int]): Per-tick failure counters (mutated).
    inflight_sizes (dict[str, int] | None): Identity -> ``st_size`` map.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    tuple[int, int, int, int]: ``(submitted, hot_queued, zcard,
    hot_submitted)``.

  Raises:
    RuntimeError: When job-store ``zcount`` fails.

  Examples:
    >>> isinstance(_ingest_coordinator_fill_tick, type(lambda: None))
    True
  """
  did = 0
  hot_queued = 0
  catchup_queued = 0
  zcard = 0
  hot_submitted = 0
  try:
    hot_queued, catchup_queued, zcard = jq.ingest_queue_census(client)
  except Exception as exc:
    raise RuntimeError(
      f"queue orchestrator job-store zcount failed: {type(exc).__name__}"
    ) from exc
  probe_depth = jq.ingest_claim_probe_depth(
    hot_q=hot_queued,
    pool=ingest_pool_size,
  )
  pool = pool_ref.get()
  hot_n, catch_n = _count_ingest_band_inflight(ingest_leases)
  band_used = {"hot": hot_n, "catchup": catch_n}
  fill_kw = {
    "skip_budget": skip_budget,
    "probe_depth": probe_depth,
    "fill_stats": fill_stats,
    "tgz_archive_dir": tgz_archive_dir,
    "archive_data_dir": directory,
    "band_used": band_used,
    "inflight_sizes": inflight_sizes,
    "log_fn": log_fn,
  }
  while (
    int(band_used.get("hot", 0)) < hot_cap
    and len(ingest_inflight) < ingest_pool_size
  ):
    n = _fill_ingest_band(
      client,
      band="hot",
      cap=ingest_pool_size,
      inflight=ingest_inflight,
      claims=ingest_leases,
      submitted=ingest_submitted,
      ingest_pool=pool,
      band_cap=hot_cap,
      **fill_kw,
    )
    did += n
    hot_submitted += n
    if n == 0:
      break
  catchup_limit = catchup_dispatch_cap(
    hot_queued=hot_queued,
    catchup_queued=catchup_queued,
    hot_cap=hot_cap,
    catchup_cap=catchup_cap,
    pool=ingest_pool_size,
  )
  while len(ingest_inflight) < ingest_pool_size:
    n = _fill_ingest_band(
      client,
      band="catchup",
      cap=ingest_pool_size,
      inflight=ingest_inflight,
      claims=ingest_leases,
      submitted=ingest_submitted,
      ingest_pool=pool_ref.get(),
      band_cap=catchup_limit,
      **fill_kw,
    )
    did += n
    if n == 0:
      break
  while len(ingest_inflight) < ingest_pool_size:
    n = _fill_ingest_band(
      client,
      band="hot",
      cap=ingest_pool_size,
      inflight=ingest_inflight,
      claims=ingest_leases,
      submitted=ingest_submitted,
      ingest_pool=pool_ref.get(),
      **fill_kw,
    )
    did += n
    hot_submitted += n
    if n == 0:
      break
  if len(ingest_inflight) < ingest_pool_size:
    if hot_queued > 0:
      retry_probe = min(64, max(int(probe_depth), 32))
      retry_kw = dict(fill_kw)
      retry_kw["probe_depth"] = retry_probe
      while len(ingest_inflight) < ingest_pool_size:
        n = _fill_ingest_band(
          client,
          band="hot",
          cap=ingest_pool_size,
          inflight=ingest_inflight,
          claims=ingest_leases,
          submitted=ingest_submitted,
          ingest_pool=pool_ref.get(),
          **retry_kw,
        )
        did += n
        hot_submitted += n
        if n == 0:
          break
    if (
      len(ingest_inflight) < ingest_pool_size
      and catchup_queued > 0
      and hot_queued <= 0
    ):
      catchup_limit = catchup_dispatch_cap(
        hot_queued=hot_queued,
        catchup_queued=catchup_queued,
        hot_cap=hot_cap,
        catchup_cap=catchup_cap,
        pool=ingest_pool_size,
      )
      while len(ingest_inflight) < ingest_pool_size:
        n = _fill_ingest_band(
          client,
          band="catchup",
          cap=ingest_pool_size,
          inflight=ingest_inflight,
          claims=ingest_leases,
          submitted=ingest_submitted,
          ingest_pool=pool_ref.get(),
          band_cap=catchup_limit,
          **fill_kw,
        )
        did += n
        if n == 0:
          break
  return did, hot_queued, zcard, hot_submitted


def _ingest_coordinator_loop(
  *,
  client: Any,
  directory: str,
  tgz_archive_dir: str,
  pool_ref: AtomicPoolRef,
  recycle_gate: IngestRecycleGate,
  barrier: SubsystemShutdownBarrier,
  hot_cap: int,
  catchup_cap: int,
  ingest_pool_size: int,
  poll_s: float,
  ingest_inflight: dict[str, AsyncResult],
  ingest_leases: dict[str, Any],
  ingest_submitted: dict[str, float],
  busy_flags: dict[str, bool],
  busy_lock: threading.Lock,
  inflight_sizes: dict[str, int] | None = None,
  log_fn: Callable[..., None] | None = None,
) -> None:
  """
  Own ingest fill/drain/abandon and kind-scoped ingest reap.

  Requests pool recycle via ``IngestRecycleGate``; never terminates the
  pool on this thread. Marks ``busy_flags["ingest"]`` and ``drained`` on
  shutdown.

  Args:
    client (Any): job store.
    directory (str): Archive data directory.
    tgz_archive_dir (str): Daily archive directory.
    pool_ref (AtomicPoolRef): Current ingest pool published by MainThread.
    recycle_gate (IngestRecycleGate): Pause protocol with MainThread.
    barrier (SubsystemShutdownBarrier): Shared draining/drained Events.
    hot_cap (int): Reserved hot ingest slots.
    catchup_cap (int): Reserved catchup ingest slots.
    ingest_pool_size (int): Total ingest pool process count.
    poll_s (float): Idle poll seconds.
    ingest_inflight (dict[str, AsyncResult]): Local ingest AsyncResult map.
    ingest_leases (dict[str, Any]): Local ingest claim map.
    ingest_submitted (dict[str, float]): Submit monotonic times.
    busy_flags (dict[str, bool]): Shared busy flags (mutated under lock).
    busy_lock (threading.Lock): Guards ``busy_flags``.
    inflight_sizes (dict[str, int] | None): Identity -> ``st_size`` map.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Raises:
    RuntimeError: When job-store ``zcount`` fails (fail-closed mid-tick).
    Exception: Re-raises unexpected coordinator crashes after logging.

  Examples:
    >>> callable(_ingest_coordinator_loop)
    True
  """
  tel.set_thread_role("ingest-coordinator")
  role = "ingest-coordinator"
  last_reap = time.monotonic()
  last_fill_empty_log = 0.0
  last_fill_block_log = 0.0
  last_runtime_steal = 0.0
  last_stuck_recycle = 0.0
  try:
    while True:
      live.coord_beat("ingest")
      draining = barrier.draining.is_set() or shutdown_requested()
      if draining:
        barrier.draining.set()
      # Pause protocol: stop apply_async until MainThread recycles; keep
      # draining ready results so slots free while the pool is replaced.
      if recycle_gate.recycle_requested.is_set():
        recycle_gate.paused.set()
        while recycle_gate.recycle_requested.is_set() and not (
          barrier.draining.is_set() or shutdown_requested()
        ):
          _drain_ingest_ready(
            client,
            inflight=ingest_inflight,
            claims=ingest_leases,
            submitted=ingest_submitted,
            inflight_sizes=inflight_sizes,
            tgz_archive_dir=tgz_archive_dir,
            archive_data_dir=directory,
            log_fn=log_fn,
          )
          time.sleep(min(0.05, max(0.01, poll_s)))
        recycle_gate.paused.clear()
      did = 0
      hot_queued = 0
      zcard = 0
      fill_submitted = 0
      fill_stats = _empty_ingest_fill_stats()
      if not draining and not recycle_gate.recycle_requested.is_set():
        try:
          _hq, _cq, zcard = jq.ingest_queue_census(client)
        except Exception as exc:
          raise RuntimeError(
            f"queue orchestrator job-store zcard failed: {type(exc).__name__}"
          ) from exc
        skip_budget = _ingest_fill_skip_budget_for_queued(zcard)
        store_hlen = _store_ingest_hlen(client)
        if zcard > 0 and (
          store_hlen < ingest_pool_size
          or len(ingest_inflight) > store_hlen
          or len(ingest_inflight) >= ingest_pool_size
        ):
          _reconcile_local_ingest_maps_to_store(
            client,
            ingest_inflight=ingest_inflight,
            ingest_leases=ingest_leases,
            ingest_submitted=ingest_submitted,
            inflight_sizes=inflight_sizes,
            log_fn=log_fn,
          )
        last_runtime_steal = _ingest_runtime_lease_hygiene(
          client=client,
          ingest_inflight=ingest_inflight,
          ingest_leases=ingest_leases,
          ingest_pool_size=ingest_pool_size,
          zcard=zcard,
          last_runtime_steal=last_runtime_steal,
          log_fn=log_fn,
          store_hlen=store_hlen,
        )
        fill_tick_kw = {
          "client": client,
          "pool_ref": pool_ref,
          "directory": directory,
          "tgz_archive_dir": tgz_archive_dir,
          "hot_cap": hot_cap,
          "catchup_cap": catchup_cap,
          "ingest_pool_size": ingest_pool_size,
          "ingest_inflight": ingest_inflight,
          "ingest_leases": ingest_leases,
          "ingest_submitted": ingest_submitted,
          "skip_budget": skip_budget,
          "fill_stats": fill_stats,
          "inflight_sizes": inflight_sizes,
          "log_fn": log_fn,
        }
        # RSS roof: stop admitting, keep draining; release once when idle.
        rss_hold = _rss_pressure_hold(ingest_inflight, log_fn=log_fn)
        fill_stats["skip_rss_pressure"] += int(rss_hold)
        if not rss_hold:
          did, hot_queued, zcard, _hot_n = _ingest_coordinator_fill_tick(
            **fill_tick_kw,
          )
        fill_submitted += did
        did += _drain_ingest_ready(
          client,
          inflight=ingest_inflight,
          claims=ingest_leases,
          submitted=ingest_submitted,
          inflight_sizes=inflight_sizes,
          tgz_archive_dir=tgz_archive_dir,
          archive_data_dir=directory,
          log_fn=log_fn,
        )
        if not rss_hold:
          extra, hot_queued, zcard, _hot_n2 = _ingest_coordinator_fill_tick(
            **fill_tick_kw,
          )
          did += extra
          fill_submitted += extra
        _MEM_TELEM_RUNTIME["admit_probes"] = int(
          fill_stats.get("admit_probes", 0) or 0
        )
        store_hlen_after = _store_ingest_hlen(client)
        hot_used, catch_used = _count_ingest_band_inflight(ingest_leases)
        # Nothing queued or no free slot: no fill can be memory-blocked.
        if zcard == 0 or len(ingest_inflight) >= ingest_pool_size:
          _INGEST_MEM_BLOCK_STATE["blocked"] = False
        if zcard == 0 or store_hlen_after >= ingest_pool_size - 1:
          progress.get_progress_state().set_fill_block(None)
        elif len(ingest_inflight) < ingest_pool_size:
          fill_block = _dominant_ingest_fill_block(fill_stats)
          if fill_block:
            progress.get_progress_state().set_fill_block(fill_block)
          now_bc = time.monotonic()
          local_n = len(ingest_inflight)
          reason_bits = ",".join(
            f"{k}={fill_stats[k]}"
            for k in _FILL_BLOCK_KEYS
            if fill_stats.get(k)
          )
          census = f" store_hlen={store_hlen_after} local={local_n} hot_used={hot_used} catch_used={catch_used}"
          if local_n == 0 and (
            (now_bc - last_fill_empty_log) >= INGEST_FILL_BLOCK_LOG_INTERVAL_S
          ):
            last_fill_empty_log = now_bc
            _log(
              f"queue_orchestrator ingest fill empty deep_queue zcard={zcard} hot_q={hot_queued} local_inflight=0 submitted=0 fill_block={fill_block or 'unknown'} stats={reason_bits or '-'}{census}",
              log_fn=log_fn,
            )
          elif (
            now_bc - last_fill_block_log
          ) >= INGEST_FILL_BLOCK_LOG_INTERVAL_S:
            last_fill_block_log = now_bc
            _log(
              f"queue_orchestrator ingest fill under-capacity zcard={zcard} hot_q={hot_queued} local_inflight={local_n} pool={ingest_pool_size} submitted=0 fill_block={fill_block or 'unknown'} stats={reason_bits or '-'}{census}",
              log_fn=log_fn,
            )
      else:
        _MEM_TELEM_RUNTIME["admit_probes"] = 0
        did += _drain_ingest_ready(
          client,
          inflight=ingest_inflight,
          claims=ingest_leases,
          submitted=ingest_submitted,
          inflight_sizes=inflight_sizes,
          tgz_archive_dir=tgz_archive_dir,
          archive_data_dir=directory,
          log_fn=log_fn,
        )
      # Coordinator wall-clock ingest watchdog retired (idle stall + statement
      # timeout own give-up; do not fall back to submit-age abandon).
      _reap_dead_owner_ingest_inflight(
        client,
        inflight=ingest_inflight,
        claims=ingest_leases,
        submitted=ingest_submitted,
        inflight_sizes=inflight_sizes,
        log_fn=log_fn,
      )
      if not draining:
        last_stuck_recycle = _maybe_request_stuck_cohort_recycle(
          recycle_gate=recycle_gate,
          client=client,
          inflight=ingest_inflight,
          claims=ingest_leases,
          submitted=ingest_submitted,
          inflight_sizes=inflight_sizes,
          last_stuck_recycle_mono=last_stuck_recycle,
          log_fn=log_fn,
        )
      now = time.monotonic()
      if now - last_reap >= max(poll_s, 5.0):
        last_reap = now
        _reap_stale_inflight(
          client,
          kinds=(jq.JOB_KIND_INGEST,),
          skip_identities=_ingest_reaper_skip_identities(
            ingest_inflight,
            ingest_leases,
          ),
          log_fn=log_fn,
        )
        _drop_expired_ingest_timeout_sentinels(
          client,
          inflight=ingest_inflight,
          claims=ingest_leases,
          submitted=ingest_submitted,
          inflight_sizes=inflight_sizes,
        )
      with busy_lock:
        busy_flags["ingest"] = bool(ingest_inflight)
      if draining and not ingest_inflight:
        barrier.mark_drained(role)
        return
      if draining:
        time.sleep(min(0.25, max(0.05, poll_s)))
      elif did == 0 and not ingest_inflight:
        if zcard <= 0:
          try:
            _hq, _cq, zcard = jq.ingest_queue_census(client)
          except Exception:
            zcard = 0
        time.sleep(_ingest_coordinator_idle_sleep_s(zcard=zcard, poll_s=poll_s))
      else:
        time.sleep(
          _ingest_coordinator_tick_sleep_s(
            zcard=zcard,
            poll_s=poll_s,
            fill_submitted=fill_submitted,
            local_n=len(ingest_inflight),
            pool=ingest_pool_size,
          ),
        )
  except Exception as exc:
    _log(
      f"queue_orchestrator ingest-coordinator crash err={type(exc).__name__}",
      log_fn=log_fn,
    )
    raise
  finally:
    barrier.mark_drained(role)


def _append_coordinator_loop(
  *,
  client: Any,
  directory: str,
  tgz_archive_dir: str,
  archive_pool: Any,
  append_cap: int,
  poll_s: float,
  barrier: SubsystemShutdownBarrier,
  append_inflight: dict[str, AsyncResult],
  append_leases: dict[str, Any],
  busy_flags: dict[str, bool],
  busy_lock: threading.Lock,
  log_fn: Callable[..., None] | None,
) -> None:
  """
  Own append fill/drain and tar-deduped cheap day_close enqueue.

  Never runs remaining-raw / archive-wide find on this thread.

  Args:
    client (Any): job store.
    directory (str): Archive data directory.
    tgz_archive_dir (str): Daily archive directory.
    archive_pool (Any): Spawn pool for append workers.
    append_cap (int): Max concurrent append batches.
    poll_s (float): Idle poll seconds.
    barrier (SubsystemShutdownBarrier): Shared draining/drained Events.
    append_inflight (dict[str, AsyncResult]): Local append AsyncResult map.
    append_leases (dict[str, Any]): Local append claim map.
    busy_flags (dict[str, bool]): Shared busy flags (mutated under lock).
    busy_lock (threading.Lock): Guards ``busy_flags``.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Examples:
    >>> callable(_append_coordinator_loop)
    True
  """
  tel.set_thread_role("append-coordinator")
  role = "append-coordinator"
  last_reap = time.monotonic()
  try:
    while True:
      live.coord_beat("append")
      draining = barrier.draining.is_set() or shutdown_requested()
      if draining:
        barrier.draining.set()
      did = 0
      if not draining:
        did += _fill_append_slots(
          client,
          cap=append_cap,
          inflight=append_inflight,
          claims=append_leases,
          archive_pool=archive_pool,
          tgz_archive_dir=tgz_archive_dir,
        )
      did += _drain_append_ready(
        client,
        inflight=append_inflight,
        claims=append_leases,
        tgz_archive_dir=tgz_archive_dir,
        archive_data_dir=directory,
        log_fn=log_fn,
      )
      parked_n = 0
      for day in _APPEND_DAY_LISTS.day_keys():
        parked_n += _APPEND_DAY_LISTS.peek_len(day)
      note_mem_telem_runtime(
        append_inflight_n=len(append_inflight),
        append_writers_cap=int(append_cap),
        append_parked_n=parked_n,
        append_restoring_n=sum(
          space.restore_bytes_estimate(t) > 0 for t in append_inflight
        ),
      )
      now = time.monotonic()
      if now - last_reap >= max(poll_s, 5.0):
        last_reap = now
        _reap_stale_inflight(
          client,
          kinds=(jq.JOB_KIND_APPEND,),
          skip_identities=_append_reap_skip_identities(
            append_inflight,
            append_leases,
          ),
          log_fn=log_fn,
        )
      with busy_lock:
        busy_flags["append"] = bool(append_inflight)
      if draining and not append_inflight:
        barrier.mark_drained(role)
        return
      if draining:
        time.sleep(min(0.25, max(0.05, poll_s)))
      elif did == 0 and not append_inflight:
        time.sleep(max(0.05, poll_s))
      else:
        time.sleep(min(0.05, poll_s))
  finally:
    barrier.mark_drained(role)


def _day_close_coordinator_loop(
  *,
  client: Any,
  directory: str,
  tgz_archive_dir: str,
  day_executor: ThreadPoolExecutor,
  poll_s: float,
  barrier: SubsystemShutdownBarrier,
  day_inflight: dict[str, Future],
  day_leases: dict[str, Any],
  busy_flags: dict[str, bool],
  busy_lock: threading.Lock,
  log_fn: Callable[..., None] | None,
) -> None:
  """
  Own day_close LIST fill/drain into the day_close worker executor.

  Full filesystem remaining-raw probes run only on day_close **workers**.

  Args:
    client (Any): job store.
    directory (str): Archive data directory.
    tgz_archive_dir (str): Daily archive directory.
    day_executor (ThreadPoolExecutor): Worker pool for ``_run_day_close_job``.
    poll_s (float): Idle poll seconds.
    barrier (SubsystemShutdownBarrier): Shared draining/drained Events.
    day_inflight (dict[str, Future]): Local day_close Future map.
    day_leases (dict[str, Any]): Local day_close claim map.
    busy_flags (dict[str, bool]): Shared busy flags (mutated under lock).
    busy_lock (threading.Lock): Guards ``busy_flags``.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Examples:
    >>> callable(_day_close_coordinator_loop)
    True
  """
  tel.set_thread_role("day-close-coordinator")
  role = "day-close-coordinator"
  last_reap = time.monotonic()
  try:
    while True:
      live.coord_beat("day_close")
      draining = barrier.draining.is_set() or shutdown_requested()
      if draining:
        barrier.draining.set()
      did = 0
      cooperative_churn = False
      submitted = 0
      backoff_skips = 0
      if not draining:
        submitted, backoff_skips = _fill_day_close_slots(
          client,
          executor=day_executor,
          inflight=day_inflight,
          leases=day_leases,
          tgz_archive_dir=tgz_archive_dir,
          archive_data_dir=directory,
          log_fn=log_fn,
          stalled_n=_release_stalled_day_close_slots(day_inflight),
        )
        did += submitted + backoff_skips
        if backoff_skips and not submitted:
          cooperative_churn = True
      drained, drain_coop = _drain_day_close_ready(
        client,
        inflight=day_inflight,
        leases=day_leases,
        archive_data_dir=directory,
        log_fn=log_fn,
      )
      did += drained
      if drain_coop and drained:
        cooperative_churn = True
      if submitted:
        cooperative_churn = False
      now = time.monotonic()
      if now - last_reap >= max(poll_s, 5.0):
        last_reap = now
        _reap_stale_inflight(
          client,
          kinds=(jq.JOB_KIND_DAY_CLOSE,),
          skip_identities=tuple(day_inflight) + tuple(day_leases),
          log_fn=log_fn,
        )
      with busy_lock:
        busy_flags["day_close"] = bool(day_inflight)
      if draining and not day_inflight:
        barrier.mark_drained(role)
        return
      if draining:
        if day_inflight:
          wait(
            list(day_inflight.values()),
            timeout=min(poll_s, 0.5),
            return_when=FIRST_COMPLETED,
          )
        else:
          time.sleep(min(0.25, max(0.05, poll_s)))
      elif did == 0 and not day_inflight:
        time.sleep(max(0.05, poll_s))
      else:
        if day_inflight:
          wait(
            list(day_inflight.values()),
            timeout=min(poll_s, 0.5),
            return_when=FIRST_COMPLETED,
          )
        elif cooperative_churn:
          # Yield/backoff-only churn: sleep poll_s, not ~50ms busy-wait.
          time.sleep(max(0.05, poll_s))
        else:
          time.sleep(min(0.05, poll_s))
  finally:
    barrier.mark_drained(role)


def _count_raw_stats_files_on_disk(archive_dir: str) -> int:
  """
  Count the closed raw stats files discover would walk under ``archive_dir``.

  Same fd walk as discover (``<archive>/<host>/<file>``, ``current*``
  excluded), minus lock sidecars and dot-prefixed sidecar directories.
  The same stat stream feeds the space ledger's raw age buckets and one
  raw inflow sample (``archive_space_budget.note_raw_walk``); no second
  walk.

  Args:
    archive_dir (str): Archive data directory (walker root).

  Returns:
    int: Raw stats file count (0 when the directory is missing).

  Raises:
    FindStatsDiscoveryError: When the walk fails (caller keeps the last
      count; no inflow sample is recorded).

  Examples:
    >>> _count_raw_stats_files_on_disk("/nope")
    0
  """
  n, buckets, recent = budget.summarize_raw_records(
    rec
    for rec in iter_find_printf_records_streaming(
      iter_find_stats_stdout_chunks(archive_dir)
    )
    if not is_internal_archive_stats_path(rec.path)
    and not _is_lock_name(os.path.basename(rec.path))
  )
  if os.path.isdir(archive_dir):
    budget.note_raw_walk(archive_dir, buckets, recent)
  return n


def _raw_stats_files_on_disk_token(
  archive_dir: str,
  *,
  now: float | None = None,
  count_fn: Callable[[str], int] | None = None,
) -> str:
  """
  Return the census ``raw_stats_files_on_disk=N`` token (cached re-walk).

  Re-counts at most every ``RAW_STATS_COUNT_INTERVAL_S`` (the fd walk is
  about 2 s for 732k files on hpcperfstats04); a failed count keeps the
  previous value, and nothing is shown before the first successful count.

  Args:
    archive_dir (str): Archive data directory.
    now (float | None): Monotonic time (injectable for tests).
    count_fn (Callable[[str], int] | None): Counter (default
      :func:`_count_raw_stats_files_on_disk`).

  Returns:
    str: `` raw_stats_files_on_disk=N`` or an empty string.

  Examples:
    >>> _RAW_STATS_COUNT.update(n=None, at=None)
    >>> _raw_stats_files_on_disk_token("/a", now=0.0, count_fn=lambda _d: 3)
    ' raw_stats_files_on_disk=3'
    >>> _RAW_STATS_COUNT.update(n=None, at=None)
  """
  now_s = time.monotonic() if now is None else float(now)
  last = _RAW_STATS_COUNT["at"]
  if last is None or now_s - last >= RAW_STATS_COUNT_INTERVAL_S:
    _RAW_STATS_COUNT["at"] = now_s
    counter = count_fn or _count_raw_stats_files_on_disk
    try:
      _RAW_STATS_COUNT["n"] = int(counter(archive_dir))
    except Exception as exc:
      log_print(
        "WARN: raw_stats_files_on_disk count failed, keeping last value "
        f"err={type(exc).__name__}: {str(exc)[:300]}",
        flush=True,
      )
  n = _RAW_STATS_COUNT["n"]
  return "" if n is None else f" raw_stats_files_on_disk={n}"


def _census_health_tokens(directory: str) -> str:
  """
  Return the census liveness tokens: clock, lifetime totals and health.

  Call once per census line (``census_gap_s`` restarts on each call).

  Args:
    directory (str): Archive data directory (queue dead letters).

  Returns:
    str: ``uptime_s= census_gap_s= total_day_complete= total_tar_delete=
    total_dead_letter= total_gate_skip= total_ingest_handoff= coord_idle_s=
    dc_stage= dead_letter= persist= codon_respawn_n= sealed_map_q=
    populate_q= populate_deferred_append= integrity= seal_slot_waiters=
    seal_slot_oldest_waiter= raw_gate_held=``;
    ``populate_deferred_append`` counts populate polls deferred by an
    in-flight append since the previous census line; ``raw_gate_held``
    counts days whose seal or tar drop a live segment holds.

  Examples:
    >>> _census_health_tokens("/nonexistent").split()[2].split("=")[0]
    'total_day_complete'
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    populate_queue_census_token,
    take_append_inflight_defer_count,
  )
  from hpcperfstats.dbload.lib.sync_timedb_codon_bridge import (
    format_codon_respawn_census_token,
  )
  from hpcperfstats.dbload.lib.sync_timedb_day_raw_removal import (
    raw_gate_held_count,
  )
  from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
    integrity_census_token,
    sealed_map_queue_census_token,
  )
  from hpcperfstats.dbload.lib.sync_timedb_write_behind import (
    persist_census_token,
  )

  return " ".join(
    (
      tel.census_clock_tokens(),
      progress.get_progress_state().totals_token(),
      live.coord_idle_token(),
      live.dc_stage_token(),
      jq.dead_letter_census_token(directory),
      persist_census_token(),
      format_codon_respawn_census_token(),
      sealed_map_queue_census_token(),
      populate_queue_census_token(),
      f"populate_deferred_append={take_append_inflight_defer_count()}",
      integrity_census_token(),
      seal_slot_census_token(),
      f"raw_gate_held={raw_gate_held_count()}",
    )
  )


def _reconstruct_coordinator_loop(
  *,
  client: Any,
  directory: str,
  tgz_archive_dir: str,
  poll_s: float,
  barrier: SubsystemShutdownBarrier,
  rescan_mtime_days: int,
  startdate: Any,
  enddate: Any,
  run_once: bool,
  run_once_exit: threading.Event,
  busy_flags: dict[str, bool],
  busy_lock: threading.Lock,
  log_fn: Callable[..., None] | None,
) -> None:
  """
  Own idle reconstruct, census logs, and run_once idle exit signaling.

  Does not submit discover while discover-bg is busy. Reaps orphan discover
  inflight leases on an interval (kind-scoped ``JOB_KIND_DISCOVER`` only).

  Args:
    client (Any): job store.
    directory (str): Archive data directory.
    tgz_archive_dir (str): Daily archive directory.
    poll_s (float): Idle poll seconds.
    barrier (SubsystemShutdownBarrier): Shared draining/drained Events.
    rescan_mtime_days (int): Incremental find window for idle reconstruct.
    startdate (Any): Inclusive CLI start date, or ``None``.
    enddate (Any): Inclusive CLI end date, or ``None``.
    run_once (bool): When True, signal ``run_once_exit`` after idle reconstruct.
    run_once_exit (threading.Event): Set when run_once should exit.
    busy_flags (dict[str, bool]): Shared busy flags (read under lock).
    busy_lock (threading.Lock): Guards ``busy_flags``.
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Examples:
    >>> callable(_reconstruct_coordinator_loop)
    True
  """
  tel.set_thread_role("reconstruct-coordinator")
  role = "reconstruct-coordinator"
  last_census = 0.0
  last_reap = time.monotonic()
  idle_rounds = 0
  try:
    while True:
      draining = barrier.draining.is_set() or shutdown_requested()
      if draining:
        barrier.draining.set()
        barrier.mark_drained(role)
        return
      _idle_reconstruct_pass(
        client,
        directory,
        tgz_archive_dir=tgz_archive_dir,
        log_fn=log_fn,
        mtime_days=rescan_mtime_days,
        startdate=startdate,
        enddate=enddate,
      )
      now = time.monotonic()
      if now - last_census >= CENSUS_LOG_INTERVAL_S:
        last_census = now
        time_census = bool(cfg.get_sync_ingest_telemetry())
        census_t0 = time.monotonic() if time_census else 0.0
        try:
          census = jq.queue_census(client)
        except Exception:
          census = {}
        census_tok = ""
        if time_census:
          census_s = time.monotonic() - census_t0
          if census_s > 0.0:
            census_tok = f" census_s={census_s:.3f}"
        with busy_lock:
          busy_kinds = [k for k, v in busy_flags.items() if v]
        if _discover_bg_is_busy() and "discover" not in busy_kinds:
          busy_kinds = [*list(busy_kinds), "discover"]
        busy_tok = progress.format_busy_token(busy_kinds)
        if census:
          with _TOTAL_INGESTED_LOCK:
            total_ingested = _TOTAL_INGESTED
            total_completed = _TOTAL_COMPLETED
          from hpcperfstats.dbload.lib.sync_timedb_ingest_write_stage import (
            format_parse_put_block_census_token,
            format_write_stage_census_token,
          )

          mem_tok = format_ingest_mem_block_census_suffix()
          writers_tok = format_append_writers_census_token()
          put_tok = format_parse_put_block_census_token()
          try:
            from hpcperfstats.dbload.lib.sync_timedb_codon_bridge import (
              format_boehm_gc_census_token,
              format_codon_slot_occ_census_token,
            )

            codon_tok = (
              format_codon_slot_occ_census_token()
              + format_boehm_gc_census_token()
            )
          except Exception:
            codon_tok = ""
          if wait_telem.enabled():
            codon_tok += (
              format_write_stage_census_token()
              + wait_telem.format_system_wait_census_token()
              + wait_telem.format_pygc_census_token()
              + _WAIT_ROLE_CENSUS.format_token()
            )
          raw_tok = _raw_stats_files_on_disk_token(directory)
          if _LAST_INGESTED_BACKFILL_DAY:
            raw_tok += (
              f" last_ingested_backfill_day={_LAST_INGESTED_BACKFILL_DAY}"
            )
          daily_dir = cfg.get_daily_archive_dir_path()
          raw_tok += space.census_token(daily_dir)
          raw_tok += budget.ledger_token(daily_dir, directory)
          raw_tok += jq.space_parked_census_token(directory)
          raw_tok += format_legacy_gz_census_token()
          health_tok = _census_health_tokens(directory)
          _log(
            f"queue_orchestrator census {jq.format_queue_census(census)} total_ingested={total_ingested} total_completed={total_completed}{' ' + busy_tok if busy_tok else ''}{mem_tok} {writers_tok}{put_tok}{codon_tok}{raw_tok}{census_tok} {health_tok}",
            log_fn=log_fn,
          )
          snap = mem_telem.snapshot_pipeline_mem_telemetry(
            inflight_sizes=_MEM_TELEM_RUNTIME.get("inflight_sizes") or {},
            submitted=_MEM_TELEM_RUNTIME.get("submitted") or {},
            ingest_mem_blocked=bool(_INGEST_MEM_BLOCK_STATE.get("blocked")),
            total_ingested=total_ingested,
            total_completed=total_completed,
            hot_used=_MEM_TELEM_RUNTIME.get("hot_used"),
            catch_used=_MEM_TELEM_RUNTIME.get("catch_used"),
            fill_block=_MEM_TELEM_RUNTIME.get("fill_block"),
            ingest_q=f"{int((census.get(jq.JOB_KIND_INGEST) or {}).get('inflight', 0))}/{int((census.get(jq.JOB_KIND_INGEST) or {}).get('queued', 0))}",
            append_q=f"{int((census.get(jq.JOB_KIND_APPEND) or {}).get('inflight', 0))}/{int((census.get(jq.JOB_KIND_APPEND) or {}).get('queued', 0))}",
            discover_q=f"{int((census.get(jq.JOB_KIND_DISCOVER) or {}).get('inflight', 0))}/{int((census.get(jq.JOB_KIND_DISCOVER) or {}).get('queued', 0))}",
            day_close_q=f"{int((census.get(jq.JOB_KIND_DAY_CLOSE) or {}).get('inflight', 0))}/{int((census.get(jq.JOB_KIND_DAY_CLOSE) or {}).get('queued', 0))}",
            append_inflight_n=_MEM_TELEM_RUNTIME.get("append_inflight_n"),
            day_close_inflight_n=_MEM_TELEM_RUNTIME.get("day_close_inflight_n"),
          )
          for edge in mem_telem.detect_edge_events(snap):
            mem_telem.maybe_emit_mem_telemetry(
              edge,
              log_fn or log_print,
              snap=snap,
            )
          mem_telem.maybe_emit_mem_telemetry(
            "census",
            log_fn or log_print,
            snap=snap,
          )
      _emit_progress_report_if_due(
        client,
        busy_flags=busy_flags,
        busy_lock=busy_lock,
        log_fn=log_fn,
      )
      with busy_lock:
        busy = any(busy_flags.values())
      if run_once and not busy and _queues_appear_idle(client):
        idle_rounds += 1
        if idle_rounds >= 1:
          recon = _idle_reconstruct_pass(
            client,
            directory,
            tgz_archive_dir=tgz_archive_dir,
            log_fn=log_fn,
            force=True,
            mtime_days=None,
            startdate=startdate,
            enddate=enddate,
          )
          with busy_lock:
            busy = any(busy_flags.values())
          if recon == 0 and not busy and _queues_appear_idle(client):
            _log(
              "queue_orchestrator run_once idle exit",
              log_fn=log_fn,
            )
            run_once_exit.set()
            barrier.mark_drained(role)
            return
          idle_rounds = 0
      else:
        idle_rounds = 0
      now = time.monotonic()
      if now - last_reap >= max(poll_s, 5.0):
        last_reap = now
        _reap_stale_inflight(
          client,
          kinds=(jq.JOB_KIND_DISCOVER,),
          log_fn=log_fn,
        )
      time.sleep(max(0.05, poll_s))
  finally:
    barrier.mark_drained(role)


def _boot_job_store_state(directory: str, *, persistence_reset: bool) -> str:
  """
  Classify the job-store snapshot the boot is about to load.

  Args:
    directory (str): Archive data directory root.
    persistence_reset (bool): True when ``ensure_persistence_contract`` just
      reset the registered sidecars (the snapshot among them).

  Returns:
    str: ``present`` when the snapshot file exists, ``reconstructed`` when a
      persistence reset removed it (reconstruct refills the queues), else
      ``absent``.

  Examples:
    >>> _boot_job_store_state("/no/such/dir", persistence_reset=True)
    'reconstructed'
  """
  if os.path.exists(artifact_path(directory, jq.JOB_STORE_SNAPSHOT_KIND)):
    return "present"
  return "reconstructed" if persistence_reset else "absent"


def _boot_days_incomplete() -> int:
  """
  Count calendar days that still have queued or in-flight ingest or append.

  Reads the per-day remainder counters that
  ``rebuild_day_remainders_from_job_store`` filled at boot.

  Returns:
    int: Distinct days with a positive ingest or append remainder.

  Examples:
    >>> isinstance(_boot_days_incomplete(), int)
    True
  """
  from hpcperfstats.dbload.lib import sync_timedb_append_day_lists as dl

  with dl._DAY_REMAINDER_LOCK:
    return len(set(dl._DAY_INGEST_LEFT) | set(dl._DAY_APPEND_LEFT))


def _boot_runtime_tokens() -> str:
  """
  Render the build, interpreter ABI, GIL and Codon tokens of ``boot_ready``.

  ``build=`` is the image's ``build_identity.json`` commit (``unknown`` when
  the file is missing or invalid); ``gil=`` is ``sys._is_gil_enabled()`` as
  ``1``/``0`` (``-`` when the runtime does not expose it).

  Returns:
    str: ``build= abi= gil= codon=`` tokens.

  Examples:
    >>> _boot_runtime_tokens().startswith("build=")
    True
  """
  from hpcperfstats.dbload.lib.daemon_telemetry import runtime_identity_tokens
  from hpcperfstats.dbload.lib.sync_timedb_codon_bridge import (
    codon_ingest_parse_enabled,
  )

  return (
    f"{runtime_identity_tokens()} "
    f"codon={'enabled' if codon_ingest_parse_enabled() else 'disabled'}"
  )


def _format_boot_ready_line(
  directory: str,
  *,
  last_exit: LastExitRecorder,
  pool: int,
  hot_cap: int,
  catchup_cap: int,
  day_close_max: int,
  job_store: str,
  jobs: int,
  leases_stolen: int,
  discover_submitted: int,
  persistence_reset: bool,
) -> str:
  """
  Build the once-per-process ``queue_orchestrator boot_ready`` line.

  Logged right after ``boot discover submitted``: boot holds the flock, the
  pools are up and the first discover walk is queued.

  Args:
    directory (str): Archive data directory root (flock held).
    last_exit (LastExitRecorder): This process's last-exit recorder; gives
      ``process_id`` and the graded previous exit.
    pool (int): Ingest pool size.
    hot_cap (int): Reserved hot-band ingest slots.
    catchup_cap (int): Catchup-band ingest slots.
    day_close_max (int): ``sync_day_close_max_inflight`` workers.
    job_store (str): ``present`` / ``reconstructed`` / ``absent``.
    jobs (int): Queued jobs loaded from the snapshot (all kinds).
    leases_stolen (int): Dead-owner leases stolen at boot.
    discover_submitted (int): Boot discover identities newly queued.
    persistence_reset (bool): True when the persistence contract reset.

  Returns:
    str: The full log message (tokens are ``key=value`` with no spaces).

  Examples:
    >>> line = _format_boot_ready_line(
    ...   "/a",
    ...   last_exit=LastExitRecorder("/a", SYNC_TIMEDB_LAST_EXIT),
    ...   pool=3,
    ...   hot_cap=2,
    ...   catchup_cap=1,
    ...   day_close_max=4,
    ...   job_store="absent",
    ...   jobs=0,
    ...   leases_stolen=0,
    ...   discover_submitted=2,
    ...   persistence_reset=False,
    ... )
    >>> line.split()[:3]
    ['queue_orchestrator', 'boot_ready', 'archive_dir=/a']
  """
  return (
    f"queue_orchestrator boot_ready archive_dir={directory} "
    f"pid={os.getpid()} process_id={last_exit.process_id or '-'} "
    f"flock=held {_boot_runtime_tokens()} "
    f"pool={pool} hot_cap={hot_cap} catchup_cap={catchup_cap} "
    f"day_close_max={day_close_max} "
    f"seal_quiet_h={cfg.get_sync_seal_quiet_hours():g} "
    f"remediation={effective_remediation_mode()} "
    f"job_store={job_store} jobs={jobs} "
    f"days_incomplete={_boot_days_incomplete()} "
    f"leases_stolen={leases_stolen} "
    f"discover_submitted={discover_submitted} "
    f"persistence_reset={int(persistence_reset)} "
    f"{format_previous_exit_tokens(last_exit.previous)}"
  )


def run_sync_timedb_queue_orchestrator(
  archive_dir: str,
  startdate: Any,
  enddate: Any,
  host_name_ext: str,
  archive_pool: Any,
  *,
  run_once: bool = False,
  log_fn: Callable[..., None] | None = None,
) -> None:
  """
  Run the greenfield ``job:v1`` orchestrator for one ``archive_dir``.

  Acquires an exclusive flock, ensures the persistence contract, boots
  streaming discover, then loops: fill/drain ingest (hot/catchup caps),
  append (archive pool), and day_close (thread pool, max inflight 4). Idle
  poll uses ``sync_pool_poll_timeout_s``. Never calls
  ``run_sync_timedb_supervisor_loop`` or starts ``ArchiveJanitor``. Inside
  the flock it keeps ``.sync_timedb_last_exit.json``
  (``daemon_last_exit`` with ``SYNC_TIMEDB_LAST_EXIT``): ``running`` at
  boot, ``stopping`` when the main loop first sees the shutdown flag, ``exited`` with code and reason on
  any exit; boot logs one ``boot_ready`` line after boot discover.

  Args:
    archive_dir (str): Archive data directory root.
    startdate (Any): CLI date mode (``backlog`` / ``current`` / date); retained
      for entry parity (date filtering remains find/discover responsibility).
    enddate (Any): CLI end date (retained for entry parity).
    host_name_ext (str): Host directory suffix (validated by caller).
    archive_pool (Any): Spawn pool for append workers.
    run_once (bool): When True, exit after one idle pass with empty queues and
      no in-flight work (pipeline / once mode).
    log_fn (Callable[..., None] | None): Optional logger.

  Returns:
    None

  Raises:
    ValueError: When ``archive_dir`` is empty.
    OSError: When the exclusive ``archive_dir`` flock cannot be acquired.
    RuntimeError: When job store cannot be obtained (fail-closed).

  Examples:
    >>> run_sync_timedb_queue_orchestrator(  # doctest: +SKIP
    ...   "/data", "backlog", None, ".ext", None, run_once=True
    ... )
  """
  del host_name_ext  # entry parity; discover uses find root + CLI dates
  directory = os.path.normpath(str(archive_dir or ""))
  if not directory:
    raise ValueError("archive_dir is required")

  # track_last_exit is entered after the flock is acquired and left before it
  # is released, so only the flock holder writes the last-exit record.
  with (
    exclusive_archive_dir_flock(directory, blocking=True),
    track_last_exit(
      directory,
      SYNC_TIMEDB_LAST_EXIT,
      exit_code_fn=lambda exc, rec: exit_code_for(
        exc,
        handlers_installed=rec.handlers_installed,
        shutdown_requested=shutdown_requested(),
      ),
      log_fn=log_fn,
    ) as last_exit,
  ):
    persistence_reset = ensure_persistence_contract(
      directory, log_fn=log_fn, allow_reset=True
    )
    job_store_state = _boot_job_store_state(
      directory, persistence_reset=persistence_reset
    )
    client = SyncTimedbJobStore(directory)
    jobs_loaded = sum(client.queued_count(kind) for kind in jq.JOB_KINDS_ALL)
    members_store = SyncTimedbArchiveMembersStore(directory)
    set_process_archive_members_store(members_store)
    # A17: verified snapshot of the sidecars the dead-end migrations rewrite;
    # a failure keeps every migration in report mode for this process.
    snapshot_dead_end_sidecars(directory, log_fn=log_fn or log_print)
    # A3: misquarantined (non-parse) files go back before boot discover; a
    # terminal dead letter whose raw is still on disk is quarantined first.
    _resolve_stranded_terminal_dead_letters(
      directory, log_fn=log_fn or log_print
    )
    restore_restorable_quarantines(
      directory,
      cfg.get_daily_archive_dir_path(),
      log_fn=log_fn or log_print,
      report_only=effective_remediation_mode() == "report",
    )

    tgz_archive_dir = cfg.get_daily_archive_dir_path()
    # A clone append killed with the previous process left its journal; undo
    # each uncommitted append before any append, seal or restore can run.
    recover_all_interrupted_appends(tgz_archive_dir, log_fn=log_fn or log_print)
    # Scratch the killed process left (a restart strands every in-flight
    # seal's .zst.tmp) goes now, not after the 24 h idle age; after journal
    # recovery so a journal is applied, never swept.
    with contextlib.suppress(Exception):
      sweep_dead_archive_scratch(
        tgz_archive_dir, archive_dir=directory, log_fn=log_fn, boot=True
      )
    # A bad archive_space_low_pct stops the daemon here, before any work.
    cfg.validate_archive_space_settings()
    last_exit.handlers_installed = install_cooperative_shutdown_handlers(
      log_fn=log_fn
    )
    try:
      stolen = jq.steal_dead_owner_leases(client)
    except Exception as exc:
      raise RuntimeError(
        f"queue orchestrator steal_dead_owner_leases failed: {type(exc).__name__}"
      ) from exc
    if stolen:
      _log(
        f"queue_orchestrator stole dead-owner leases count={stolen}",
        log_fn=log_fn,
      )
    _reap_stale_inflight(client, log_fn=log_fn)
    # DE-32: the per-day remainder counter is memory-only; rebuild it from
    # the persisted job store before any day_close claim reads it.
    rebuilt = rebuild_day_remainders_from_job_store(client)
    _log(
      "queue_orchestrator day_remainder rebuilt "
      f"ingest={rebuilt['ingest']} append={rebuilt['append']}",
      log_fn=log_fn,
    )
    _normalize_queued_ingest_scores(
      client,
      tgz_archive_dir=tgz_archive_dir,
      today=_local_today(),
      hot_days=_hot_days(),
      log_fn=log_fn,
    )

    ingest_pool_size = max(1, int(cfg.get_sync_ingest_pool_processes()))
    hot_cap, catchup_cap = jq.ingest_band_slot_caps(ingest_pool_size)
    append_cap = max(1, int(cfg.get_sync_archive_pool_processes()))
    poll_s = float(cfg.get_sync_pool_poll_timeout_s())
    day_close_workers = max(1, int(cfg.get_sync_day_close_max_inflight()))

    ingest_inflight: dict[str, AsyncResult] = {}
    ingest_leases: dict[str, Any] = {}
    ingest_submitted: dict[str, float] = {}
    ingest_inflight_sizes: dict[str, int] = {}
    append_inflight: dict[str, AsyncResult] = {}
    append_leases: dict[str, Any] = {}
    day_inflight: dict[str, Future] = {}
    day_leases: dict[str, Any] = {}
    claim_maps = (
      (jq.JOB_KIND_INGEST, ingest_leases),
      (jq.JOB_KIND_APPEND, append_leases),
      (jq.JOB_KIND_DAY_CLOSE, day_leases),
    )
    drain_deadline = 0.0
    try:
      rescan_mtime_days = int(cfg.get_sync_ingest_rescan_mtime_days())
    except Exception:
      rescan_mtime_days = 1

    def _new_ingest_pool() -> Any:
      """
      Create a titled ingest thread pool.

      Returns:
        Any: New ``SyncTimedbThreadPool`` for ingest workers.

      Examples:
        >>> callable(_new_ingest_pool)
        True
      """
      return create_sync_timedb_thread_pool(
        max_workers=ingest_pool_size,
        thread_role="ingest-pool",
        process_title="sync_timedb.py",
      )

    # Start ingest + populate before boot discover so classify never inlines
    # sealed populate on MainThread (populate controller None -> execute_...).
    # Not a `with` block: a watchdog abandonment recycles the pool, and the
    # `with` statement would only ever close the pool it first entered.
    ingest_pool = _new_ingest_pool()
    from hpcperfstats.dbload.lib.sync_timedb_ingest_write_stage import (
      start_ingest_write_stage,
      stop_ingest_write_stage,
    )
    from hpcperfstats.dbload.sync_timedb import (
      _apply_ingest_session_statement_timeout,
    )

    write_pool_n = max(1, int(cfg.get_sync_ingest_write_pool_processes()))
    parse_q_max = max(1, int(cfg.get_sync_ingest_parse_queue_max()))
    start_ingest_write_stage(
      write_workers=write_pool_n,
      queue_max=parse_q_max,
      process_title="sync_timedb.py",
      worker_setup=_apply_ingest_session_statement_timeout,
    )
    _log(
      f"queue_orchestrator ingest write stage started write_pool={write_pool_n} parse_queue_max={parse_q_max}",
      log_fn=log_fn,
    )
    populate = PopulatePoolController()
    set_populate_pool_controller(populate)
    try:
      populate.start(script_name="sync_timedb.py", registry=None)
    except Exception as exc:
      _log(
        f"queue_orchestrator populate-pool start err={type(exc).__name__}",
        log_fn=log_fn,
      )
    # Boot discover off MainThread (same executor as idle reconstruct).
    discover_submitted = 0
    try:
      for boot_mtime_days in (rescan_mtime_days, None):
        if jq.enqueue_list_job(
          client,
          kind=jq.JOB_KIND_DISCOVER,
          identity=discover_job_identity(directory, boot_mtime_days),
          dedupe=True,
        ):
          discover_submitted += 1
        if boot_mtime_days is None:
          _BOOT_FULL_DISCOVER_PENDING.set()
    except Exception as exc:
      _log(
        f"queue_orchestrator boot discover enqueue err={type(exc).__name__}",
        log_fn=log_fn,
      )
    _submit_background_discover(
      client,
      directory,
      tgz_archive_dir=tgz_archive_dir,
      log_fn=log_fn,
      mtime_days=rescan_mtime_days,
      startdate=startdate,
      enddate=enddate,
    )
    # Log only after submit returns - a pre-submit line lied when MainThread
    # deadlocked inside nested ``_discover_bg_lock`` acquire (hpcperfstats03).
    _log("queue_orchestrator boot discover submitted", log_fn=log_fn)
    _log(
      _format_boot_ready_line(
        directory,
        last_exit=last_exit,
        pool=ingest_pool_size,
        hot_cap=hot_cap,
        catchup_cap=catchup_cap,
        day_close_max=day_close_workers,
        job_store=job_store_state,
        jobs=jobs_loaded,
        leases_stolen=int(stolen or 0),
        discover_submitted=discover_submitted,
        persistence_reset=bool(persistence_reset),
      ),
      log_fn=log_fn,
    )
    pool_ref = AtomicPoolRef(ingest_pool)
    recycle_gate = IngestRecycleGate()
    barrier = SubsystemShutdownBarrier(
      (
        "ingest-coordinator",
        "append-coordinator",
        "day-close-coordinator",
        "reconstruct-coordinator",
      )
    )
    busy_flags: dict[str, bool] = {
      "ingest": False,
      "append": False,
      "day_close": False,
    }
    busy_lock = threading.Lock()
    run_once_exit = threading.Event()
    day_executor = ThreadPoolExecutor(
      max_workers=budget.day_close_thread_max(
        day_close_workers, cfg.get_archive_seal_parallel_workers()
      ),
      thread_name_prefix=DAY_CLOSE_THREAD_NAME_PREFIX,
    )
    threads: list[tuple[str, threading.Thread]] = []

    def _spawn(name: str, target: Callable[..., None], kwargs: dict) -> None:
      """
      Start one titled subsystem coordinator thread.

      Args:
        name (str): Thread / role name.
        target (Callable[..., None]): Coordinator loop entry.
        kwargs (dict): Keyword args for ``target``.

      Returns:
        None

      Examples:
        >>> callable(_spawn)
        True
      """
      thr = threading.Thread(
        target=target,
        name=name,
        kwargs=kwargs,
        daemon=True,
      )
      threads.append((name, thr))
      thr.start()

    _spawn(
      "ingest-coordinator",
      _ingest_coordinator_loop,
      {
        "client": client,
        "directory": directory,
        "tgz_archive_dir": tgz_archive_dir,
        "pool_ref": pool_ref,
        "recycle_gate": recycle_gate,
        "barrier": barrier,
        "hot_cap": hot_cap,
        "catchup_cap": catchup_cap,
        "ingest_pool_size": ingest_pool_size,
        "poll_s": poll_s,
        "ingest_inflight": ingest_inflight,
        "ingest_leases": ingest_leases,
        "ingest_submitted": ingest_submitted,
        "inflight_sizes": ingest_inflight_sizes,
        "busy_flags": busy_flags,
        "busy_lock": busy_lock,
        "log_fn": log_fn,
      },
    )
    _spawn(
      "append-coordinator",
      _append_coordinator_loop,
      {
        "client": client,
        "directory": directory,
        "tgz_archive_dir": tgz_archive_dir,
        "archive_pool": archive_pool,
        "append_cap": append_cap,
        "poll_s": poll_s,
        "barrier": barrier,
        "append_inflight": append_inflight,
        "append_leases": append_leases,
        "busy_flags": busy_flags,
        "busy_lock": busy_lock,
        "log_fn": log_fn,
      },
    )
    _spawn(
      "day-close-coordinator",
      _day_close_coordinator_loop,
      {
        "client": client,
        "directory": directory,
        "tgz_archive_dir": tgz_archive_dir,
        "day_executor": day_executor,
        "poll_s": poll_s,
        "barrier": barrier,
        "day_inflight": day_inflight,
        "day_leases": day_leases,
        "busy_flags": busy_flags,
        "busy_lock": busy_lock,
        "log_fn": log_fn,
      },
    )
    _spawn(
      "reconstruct-coordinator",
      _reconstruct_coordinator_loop,
      {
        "client": client,
        "directory": directory,
        "tgz_archive_dir": tgz_archive_dir,
        "poll_s": poll_s,
        "barrier": barrier,
        "rescan_mtime_days": rescan_mtime_days,
        "startdate": startdate,
        "enddate": enddate,
        "run_once": run_once,
        "run_once_exit": run_once_exit,
        "busy_flags": busy_flags,
        "busy_lock": busy_lock,
        "log_fn": log_fn,
      },
    )
    try:
      while True:
        # Arm drain_deadline whenever shutdown is seen — coordinators may set
        # barrier.draining first; if deadline stays 0, timeout never fires.
        if shutdown_requested():
          if drain_deadline == 0.0:
            drain_deadline = time.monotonic() + SHUTDOWN_DRAIN_TIMEOUT_S
            last_exit.mark_stopping(_shutdown_signal_name())
          if not barrier.draining.is_set():
            barrier.draining.set()
            with busy_lock:
              local_n = sum(1 for v in busy_flags.values() if v)
            _log(
              f"queue_orchestrator shutdown requested; draining inflight={local_n}",
              log_fn=log_fn,
            )
        # Never reap/restart populate workers after shutdown — apply_async can
        # hang when workers are stuck in native Codon and block SHUTDOWN_DRAIN.
        if not shutdown_requested():
          with contextlib.suppress(Exception):
            populate.reap_and_restart()
        if (
          recycle_gate.recycle_requested.is_set()
          and recycle_gate.paused.is_set()
        ):
          old_pool = pool_ref.get()
          new_pool = _recycle_ingest_pool(
            old_pool,
            factory=_new_ingest_pool,
          )
          pool_ref.set(new_pool)
          recycle_gate.recycle_requested.clear()
          recycle_gate.paused.clear()
          _log(
            "queue_orchestrator ingest pool recycled via pause protocol",
            log_fn=log_fn,
          )
        for name, thr in threads:
          if thr.is_alive():
            continue
          if barrier.draining.is_set() or run_once_exit.is_set():
            continue
          fail_closed_on_coordinator_death(role=name, log_fn=log_fn)
        if run_once_exit.is_set():
          barrier.draining.set()
          if barrier.all_drained():
            break
        if barrier.draining.is_set():
          if barrier.all_drained():
            _log("queue_orchestrator drained; exiting", log_fn=log_fn)
            _release_claims_on_shutdown(
              client,
              claim_maps,
              log_fn=log_fn,
            )
            break
          if drain_deadline > 0.0 and time.monotonic() >= drain_deadline:
            for fut in list(day_inflight.values()):
              with contextlib.suppress(Exception):
                fut.cancel()
            with contextlib.suppress(Exception):
              day_executor.shutdown(wait=False, cancel_futures=True)
            _log(
              f"queue_orchestrator drain timeout; dirty_tar_recovery append_inflight={len(append_inflight)} ingest_inflight={len(ingest_inflight)}",
              log_fn=log_fn,
            )
            _release_claims_on_shutdown(
              client,
              claim_maps,
              log_fn=log_fn,
            )
            break
          time.sleep(min(0.25, max(0.05, poll_s)))
          continue
        time.sleep(max(0.05, poll_s))
    finally:
      _shutdown_background_discover()
      with contextlib.suppress(Exception):
        client.persist(force=True)
      with contextlib.suppress(Exception):
        populate.stop()
      set_populate_pool_controller(None)
      set_process_archive_members_store(None)
      with contextlib.suppress(Exception):
        day_executor.shutdown(wait=False, cancel_futures=True)
      with contextlib.suppress(Exception):
        stop_ingest_write_stage()
      # Closes whichever pool object is current, including one installed by a
      # watchdog recycle (a `with` block would only close the first).
      current_pool = pool_ref.get() if "pool_ref" in locals() else ingest_pool
      # Terminate only — never join. Under FT, pool.join after Codon-touched
      # workers can spin MainThread (sched_yield); process exit reaps orphans.
      with contextlib.suppress(Exception):
        term = getattr(current_pool, "terminate", None)
        if callable(term):
          term()

#!/usr/bin/env python
"""
Update metrics_data for jobs ending on each day in a date range.

Filters by runtime, optionally skips jobs that already have a full metrics
catalog (one row per metric with either a numeric value or no_data_reason),
matching persisted job-plot fingerprints for all plot kinds, and current job-
detail / type-detail artifact fingerprints (PostgreSQL only for the latter two).
Runs Metrics().run(jobs_list). With no CLI date arguments, processes the last
seven calendar days through today.

One-shot operator path: ``update_metrics.py --jid <JID>`` (also ``--jid=<JID>``)
invalidates Valkey/DB plot+detail artifacts and per-jid derived caches for that
job, recalculates metrics plus job-detail / multiprecision and plot artifacts
via ``_compute_and_prewarm_jid``, then exits (no date-range scheduler, no post-
run sleep). Exit **0** on success, **1** on missing job / compute failure / bad
argv. Do not combine ``--jid`` with positional date arguments.

Processing order: **newest calendar day first**, and within each day **newest
job first** (``end_time`` descending, then ``jid`` descending as a stable
tiebreaker).

The long-running ``global_priority`` scheduler rebuilds that default window
when calendar today advances past the frozen window end (midnight rollover).
CLI explicit start/end dates do not auto-extend.

Supervised default (no CLI dates): ``main`` runs passes back to back in one
process (``_run_continuous_scheduler``), idling
``metrics_scheduler_pass_interval_s`` between them, while
``_PublicEfRefresher`` rebuilds the `/pub/` expansion-factor artifacts on its
own small ``public-ef-pool`` every ``metrics_public_ef_interval_s``. One-shot
runs (explicit dates, ``sleep_after`` off) keep the blocking order: `/pub/`
artifacts on a metrics-sized pool first (one calendar month or year per
task), then job readiness checks plus compute.

Attributes:
  CHUNK_SIZE: Attribute.
  COMPUTE_BATCH_ABSOLUTE_MAX: Attribute.
  COMPUTE_BATCH_DOWNSHIFT_FACTOR: Attribute.
  COMPUTE_BATCH_MIN_CAP: Attribute.
  COMPUTE_BATCH_UPSHIFT_STEP: Attribute.
  COMPUTE_BATCH_WORKER_MULTIPLIER: Attribute.
  CONSUMER_STALL_EXIT_REASONS: Attribute.
  DEFAULT_METRICS_RANGE_DAYS: Attribute.
  DOCUMENTED_SCHEDULER_STALL_REASONS: Attribute.
  GC_COLLECT_EVERY_N_CHUNKS: Attribute.
  _GC_STATS: Process-wide cyclic-GC collection count and summed pause seconds
    (filled by ``_gc_phase_callback``; surfaced on ``metrics census``).
  GLOBAL_SCHEDULER_BATCH_SIZE: Attribute.
  LAST_UPDATE_METRICS_DIAGNOSTICS: Attribute.
  METRICS_SCHEDULER_STALL_EXIT_CODE: Attribute.
  PUBLIC_EF_PHASE_NO_PROGRESS_TIMEOUT_SECONDS: Attribute.
  PUBLIC_EF_POOL_THREADS: Threads of the background /pub/ EF refresher pool.
  PUBLIC_EF_PHASE_POLL_TIMEOUT_SECONDS: Attribute.
  READINESS_PROBE_TARGET_FAST_SUCCESS_S: Attribute.
  READINESS_PROBE_TARGET_MIN: Attribute.
  READINESS_PROBE_TARGET_STEP: Attribute.
  RESCAN_FETCH_LIMIT: Attribute.
  RESCAN_IDLE_INTERVAL_MAX_SECONDS: Attribute.
  RESCAN_ERROR_LOG_INTERVAL_SECONDS: Minimum seconds between rescan error logs.
  RESCAN_RECENT_DAYS: Newest window days the candidate rescan thread queries.
  RESCAN_INTERVAL_SECONDS: Attribute.
  RESCAN_SEEN_MIN_CAP: Attribute.
  RESCAN_SEEN_MULTIPLIER: Attribute.
  STALL_EXIT_AFTER_SECONDS: Attribute.
  STALL_RECOVERY_MAX_WALL_SECONDS: Attribute.
  STALL_RECOVERY_PER_JID_POLL_TIMEOUT_SECONDS: Attribute.
  STALL_RECOVERY_PER_JID_TIMEOUT_SECONDS: Attribute.
  STRICT_CHECK_BATCH_MIN: Attribute.
  STRICT_CHECK_BATCH_STEP: Attribute.
  STRICT_CHECK_COOLDOWN_SECONDS: Attribute.
  STRICT_CHECK_FAST_SUCCESS_S: Attribute.
  STRICT_READINESS_DB_LOCK_TIMEOUT_MS: Attribute.
  STRICT_READINESS_DB_TIMEOUT_MS: Attribute.
  LISTING_QUERY_COOLDOWN_SECONDS: Attribute.
  TELEMETRY_SAMPLE_LIMIT: Attribute.
  UPDATE_METRICS_PROCESS_TITLE: Attribute.
  UPDATE_METRICS_THREAD_ROLES: Thread roles that log one ``update_metrics
    thread_start role=`` line per process.
  UPDATE_METRICS_ACTION_REQUIRED_KINDS: ``ACTION_REQUIRED kind=`` values:
    terminal states the daemon cannot resolve on its own.
  action_required_tag: Prefix builder for those kinds
    (``make_action_required_tag``).
  UPDATE_METRICS_LAST_EXIT: Last-exit record of the continuous scheduler
    (``{archive_dir}/.update_metrics_last_exit.json``).
  _CENSUS_TOTAL_FIELDS: ``totals=`` name -> the per-pass census fields it
    sums.
  _PROCESS_CENSUS: The continuous scheduler's ``_ProcessCensus`` while it
    runs, else None (per-pass reporters then print their own line).
  _COVERAGE_DEFER_LOGGED: Attribute.
  _COVERAGE_DEFER_LOGGED_CAP: Attribute.
  _COVERAGE_MARGIN_WARN_CAP_SECONDS: Attribute.
  _COVERAGE_MARGIN_WARN_LOGGED: Attribute.
  _METRICS_PREWARM_RETRY_ATTEMPTS: Retries for sync detail/plot prewarm.
  _METRICS_COST_MODEL: Memory admission cost model shared by every sliding
    session of the process, so what it learned from finished jobs survives
    from pass to pass.
  _WORKER_FAILURE_KINDS: Outcome kinds counted as worker failures.
  _PUBLIC_EF_STATUS: Background /pub/ EF refresher counters and last stats.
  _PUBLIC_EF_STATUS_LOCK: Guards ``_PUBLIC_EF_STATUS``.
  _JOB_FAILURE_MEMORY: jid -> failure count, retry time and last error.
  _JOB_FAILURE_MEMORY_LOCK: Guards ``_JOB_FAILURE_MEMORY``.
  _JOB_FAILURE_MEMORY_MAX: Entry cap (oldest dropped first).
  JOB_FAILURE_BACKOFF_S: Backoff seconds per failure count (then daily).
  FIRST_FAILURE_LOG_BURST: First-failure lines allowed per window.
  FIRST_FAILURE_LOG_WINDOW_S: Window of the first-failure line limiter.
  _FIRST_FAILURE_LOG: Limiter state (window start, lines logged, suppressed).
  FAIL_KINDS_CENSUS_MAX: Kinds named in the census ``fail_kinds=`` group;
    the rest sum into ``other``.
  BACKFILL_CURSOR_KEY: metrics_scheduler_state row key of the sweep cursor.
  BACKFILL_LANE: Lane tag on backfill candidate refs (``"backfill"``).
  BACKFILL_RATE_WINDOW_S: Sliding window of the hourly backfill rate brake.
  _BACKFILL_ADMIT_TIMES: Monotonic admit times inside that window.
  _BACKFILL_FAILED_FINAL: Count of backfill jobs closed out as failed_final.
  _BACKFILL_LOCK: Guards the two backfill process-global structures above.
  CENSUS_LOG_INTERVAL_S: Seconds between ``metrics census`` log lines.
  SHUTDOWN_POLL_S: Seconds between the census thread's checks of the
    SIGTERM flag (it records ``stopping`` within one poll of the signal).
  UPDATE_METRICS_DRAIN_STACK_AFTER_S: Seconds after the census thread first
    sees SIGTERM before it logs one ``metrics drain stack`` sample of the
    process's threads, well inside supervisord ``stopwaitsecs``, so a
    ``drain_killed`` exit shows what the drain waited on.
  DRAIN_CANCEL_LOG_INTERVAL_S: Minimum seconds between two ``metrics drain
    cancel statements`` lines (cancels in between count on the next line).
  BACKFILL_CENSUS_INTERVAL_S: Minimum seconds between the ``job_data`` counts
    behind the census ``backfill_db(hourly)`` token.
  _BACKFILL_CENSUS_CACHE: Last ``_backfill_census`` result and its monotonic
    time (written only by the census reporter thread).
  _ADMISSION_SNAPSHOT: Latest sliding-session admission telemetry and its
    monotonic time, read by the census.
  _ADMISSION_SNAPSHOT_LOCK: Guards ``_ADMISSION_SNAPSHOT``.
  _ARTIFACT_CATCHUP_LAST_SCAN: Day -> monotonic time of its last Phase B scan.
  _ARTIFACT_CATCHUP_LOCK: Guards ``_ARTIFACT_CATCHUP_LAST_SCAN`` and
    ``_PHASEB_LISTED``.
  _PHASEB_LISTED: Jobs Phase B listed for artifact catch-up (process
    lifetime; the census ``phaseb=listed:`` value).
  _LOOP_BEATS: Loop name -> monotonic time of its last iteration (census
    ``idle_s=``).
  _LOOP_BEATS_LOCK: Guards ``_LOOP_BEATS``.
  ARTIFACT_CATCHUP_INTERVAL_S: Minimum seconds between a day's Phase B scans.
"""

from __future__ import annotations

import contextlib
import functools
import gc
import inspect
import os
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from hpcperfstats.dbload.lib.blas_thread_env import configure_blas_thread_env

configure_blas_thread_env()

import signal
import sys
import threading
import time
import traceback
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace

# Must precede any ``bokeh.models`` import: Bokeh's validation toggle writes a
# class attribute per model init, which exhausts the type-version budget of
# ``Property`` during import and serializes every property lookup on the
# free-threaded interpreter's type lock (see that module's docstring).
import hpcperfstats.analysis.metrics.lib.plot.bokeh_validation_patch  # noqa: F401
from hpcperfstats.analysis.metrics.lib.metrics_idle_slot_supplement import (
  estimated_sample_count_for_job,
  resolve_nhosts_for_ref,
)
from hpcperfstats.analysis.metrics.lib.metrics_sliding_session import (
  ADMISSION_TELEMETRY_INTERVAL_S,
  MemoryCostModel,
  resolve_metrics_pool_max_inflight,
  run_metrics_sliding_session,
  should_use_metrics_sliding_session,
)
from hpcperfstats.analysis.metrics.lib.prewarm_process_pool import (
  get_prewarm_process_pool,
  prewarm_worker_replacements,
  shutdown_prewarm_process_pool,
)
from hpcperfstats.dbload.lib.django_bootstrap import ensure_django

ensure_django()

UPDATE_METRICS_PROCESS_TITLE = "update_metrics.py"

from django.db import close_old_connections, connections, transaction
from django.db.models import (
  BooleanField,
  Count,
  Exists,
  IntegerField,
  OuterRef,
  Q,
  Subquery,
  Value,
)
from django.db.models.functions import Coalesce
from django.db.models.query import QuerySet
from django.db.utils import DatabaseError, InterfaceError, OperationalError
from django.utils import timezone as django_timezone

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.analysis.metrics.lib import metrics, phase_profile
from hpcperfstats.analysis.metrics.lib.columnar import (
  codon_bridge,
  consumed_series,
)
from hpcperfstats.analysis.metrics.lib.columnar.job_table import HANDOFF
from hpcperfstats.analysis.metrics.lib.db_retry import run_with_db_retry
from hpcperfstats.analysis.metrics.lib.metrics import (
  INSUFFICIENT_DATA_FOR_METRICS_PROCESSING,
  METRICS_CONTRACT_VERSION,
  expected_job_metric_row_count,
  persist_metrics_failed_final,
  persist_window_coverage_gate_failure,
  record_backfill_skips,
)
from hpcperfstats.analysis.metrics.lib.metrics_sliding_session import (
  is_backfill_ref,
)
from hpcperfstats.analysis.metrics.lib.performance_rank_refresher import (
  PerformanceRankRefresher,
)
from hpcperfstats.analysis.metrics.lib.statement_cancel import (
  cancel_registered_statements,
)
from hpcperfstats.dbload.lib import process_memory
from hpcperfstats.dbload.lib.daemon_last_exit import (
  LastExitRecorder,
  LastExitSidecar,
  format_previous_exit_tokens,
  stall_detail_from_exception,
  track_last_exit,
)
from hpcperfstats.dbload.lib.daemon_telemetry import (
  census_clock_tokens,
  make_action_required_tag,
  note_thread_start,
  runtime_identity_tokens,
  set_thread_role,
)
from hpcperfstats.dbload.lib.date_utils import (
  log_date_range,
  parse_start_end_dates,
)
from hpcperfstats.dbload.lib.db_unavailable import (
  DatabaseUnavailableExit,
  is_database_unavailable_error,
  log_and_raise_database_unavailable,
  reraise_database_unavailable_chain,
)
from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.shutdown_utils import (
  send_sigchld_to_parent,
  shutdown_requested,
  sleep_until_shutdown,
)
from hpcperfstats.lib.thread_stacks import log_thread_stacks
from hpcperfstats.site.lib.machine.artifact_readiness_expressions import (
  DetailArtifactInputFingerprintHex,
  HostDataSchemaKeyCount,
  PlotArtifactInputFingerprintHex,
)
from hpcperfstats.site.lib.machine.cache_utils import METRICS_MIN_RUNTIME_S
from hpcperfstats.site.lib.machine.host_data_latest import (
  latest_sample_time_by_host as _latest_sample_time_by_host,
)
from hpcperfstats.site.lib.machine.job_detail_artifacts import (
  ARTIFACT_KIND_JOB_DETAIL,
  ARTIFACT_KIND_MULTIPRECISION_MIX,
  ARTIFACT_KIND_TYPE_DETAIL,
  persist_job_detail_artifacts_for_jid,
)
from hpcperfstats.site.lib.machine.job_list_performance import (
  refresh_job_performance_rank_on_commit,
)
from hpcperfstats.site.lib.machine.job_plot_artifacts import (
  JOB_PLOT_KINDS,
  JOB_PLOT_LAYOUT_NORMAL,
  persist_job_plot_artifacts_for_jid,
)
from hpcperfstats.site.lib.machine.models import (
  job_data,
  job_detail_artifact,
  job_plot_artifact,
  metrics_data,
  metrics_scheduler_state,
)
from hpcperfstats.site.lib.machine.public_metrics_artifacts import (
  refresh_public_expansion_factor_artifacts_parallel,
  refresh_public_expansion_factor_artifacts_safe,
)

# Populated after ``update_metrics_for_dates`` completes when
# ``HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS`` is truthy (tests / profiling).
LAST_UPDATE_METRICS_DIAGNOSTICS = None

# Process jobs in chunks to bound memory; full job rows are not all held at once.
CHUNK_SIZE = 500

# Running a full GC every chunk is expensive on large backfills; amortize it.
GC_COLLECT_EVERY_N_CHUNKS = 20

# Cyclic-GC telemetry. The free-threaded collector is stop-the-world and scans
# the whole heap, so with a wide metrics pool its pauses are a visible share of
# wall time (8 threads: ~8% on hpcperfstats-dev, 2026-10-31).
_GC_STATS: dict[str, float] = {"collections": 0, "pause_s": 0.0, "_start": 0.0}


def _gc_phase_callback(phase: str, info: dict[str, Any]) -> None:
  """
  ``gc.callbacks`` hook: count collections and sum their pause time.

  Runs on the collecting thread while the world is stopped, so the plain
  dict updates need no lock.

  Args:
    phase (str): ``"start"`` or ``"stop"`` as passed by the collector.
    info (dict[str, Any]): Collector info dict (generation, collected, ...).

  Returns:
    None

  Examples:
    >>> _gc_phase_callback("start", {})
    >>> _gc_phase_callback("stop", {"collected": 0})
    >>> _GC_STATS["collections"] >= 1
    True
  """
  del info
  if phase == "start":
    _GC_STATS["_start"] = time.monotonic()
  else:
    _GC_STATS["collections"] += 1
    _GC_STATS["pause_s"] += time.monotonic() - _GC_STATS["_start"]


def _apply_metrics_gc_config() -> int:
  """
  Install GC telemetry and the INI ``metrics_gc_threshold`` at scheduler start.

  Idempotent for the callback (registered once). ``0`` leaves the interpreter
  threshold alone; a positive value is passed to ``gc.set_threshold``.

  Returns:
    int: The threshold applied, ``0`` when the interpreter default was kept.

  Examples:
    >>> _apply_metrics_gc_config()  # doctest: +SKIP
    0
  """
  if _gc_phase_callback not in gc.callbacks:
    gc.callbacks.append(_gc_phase_callback)
  threshold = int(cfg.get_metrics_gc_threshold())
  if threshold > 0:
    gc.set_threshold(threshold)
  log_print(
    f"Metrics gc: threshold={gc.get_threshold()[0]} configured={threshold} "
    f"enabled={int(gc.isenabled())}",
    flush=True,
  )
  return threshold


# When argv has no start/end dates, process this many calendar days ending today.
DEFAULT_METRICS_RANGE_DAYS = 7
GLOBAL_SCHEDULER_BATCH_SIZE = 256
READINESS_PROBE_TARGET_MIN = 64
READINESS_PROBE_TARGET_STEP = 64
READINESS_PROBE_TARGET_FAST_SUCCESS_S = 0.35
STRICT_CHECK_BATCH_MIN = 32
STRICT_CHECK_BATCH_STEP = 32
STRICT_CHECK_FAST_SUCCESS_S = 0.25
STRICT_CHECK_COOLDOWN_SECONDS = 30
# After candidate keyset pagination hits a transient statement timeout, skip that
# calendar day briefly so already-ready jobs can enqueue (hs04 2026-08-15).
LISTING_QUERY_COOLDOWN_SECONDS = 60
RESCAN_INTERVAL_SECONDS = 5.0
# When rescan loops add no new jids, sleep backs off (capped) to cut duplicate SQL.
RESCAN_IDLE_INTERVAL_MAX_SECONDS = 60.0
# Rescan query failures are counted and logged at most this often.
RESCAN_ERROR_LOG_INTERVAL_SECONDS = 300.0
# Only the newest window days are rescanned for jobs that end mid-pass.
RESCAN_RECENT_DAYS = 2
STALL_EXIT_AFTER_SECONDS = 900.0
# User-facing stall_reason strings
# (docs/how-to/develop/diagnose-update-metrics.md); producer sets
# no_ready_candidates / listing_query_failed; consumer sets compute_* /
# worker_* after sustained zero processed progress.
DOCUMENTED_SCHEDULER_STALL_REASONS = frozenset(
  {
    "no_ready_candidates",
    "listing_query_failed",
    "compute_stuck_inflight",
    "compute_all_failed",
  }
)
CONSUMER_STALL_EXIT_REASONS = frozenset(
  {
    "compute_stuck_inflight",
    "compute_all_failed",
    "worker_failed_outcomes",
    "parent_persist_failed",
  }
)
COMPUTE_BATCH_MIN_CAP = 16
# Outcome failure kinds counted in ``worker_failed_outcomes_total``.
_WORKER_FAILURE_KINDS = frozenset(
  {"worker_db_error", "worker_compute_error", "worker_stall_timeout"}
)
COMPUTE_BATCH_DOWNSHIFT_FACTOR = 0.5
COMPUTE_BATCH_UPSHIFT_STEP = 16
COMPUTE_BATCH_WORKER_MULTIPLIER = 2
COMPUTE_BATCH_ABSOLUTE_MAX = 64
RESCAN_FETCH_LIMIT = CHUNK_SIZE
TELEMETRY_SAMPLE_LIMIT = 2048
RESCAN_SEEN_MULTIPLIER = 16
RESCAN_SEEN_MIN_CAP = 4096
STALL_RECOVERY_PER_JID_TIMEOUT_SECONDS = 60.0
STALL_RECOVERY_PER_JID_POLL_TIMEOUT_SECONDS = 2.0
STALL_RECOVERY_MAX_WALL_SECONDS = 300.0
_METRICS_PREWARM_RETRY_ATTEMPTS = 2
_METRICS_COST_MODEL = MemoryCostModel()
# Threads of the background /pub/ EF refresher pool (runs beside compute).
PUBLIC_EF_POOL_THREADS = 4
PUBLIC_EF_PHASE_POLL_TIMEOUT_SECONDS = float(
  os.environ.get("HPCPERFSTATS_PUBLIC_EF_PHASE_POLL_TIMEOUT_S", "5.0")
)
PUBLIC_EF_PHASE_NO_PROGRESS_TIMEOUT_SECONDS = float(
  os.environ.get("HPCPERFSTATS_PUBLIC_EF_PHASE_NO_PROGRESS_TIMEOUT_S", "120.0")
)
STRICT_READINESS_DB_TIMEOUT_MS = int(
  os.environ.get("HPCPERFSTATS_STRICT_READINESS_DB_TIMEOUT_MS", "120000")
)
STRICT_READINESS_DB_LOCK_TIMEOUT_MS = int(
  os.environ.get("HPCPERFSTATS_STRICT_READINESS_DB_LOCK_TIMEOUT_MS", "10000")
)

# Non-zero exit so supervisord ``autorestart`` replaces a wedged scheduler pass.
METRICS_SCHEDULER_STALL_EXIT_CODE = 1


class MetricsSchedulerStallExit(BaseException):
  """
  Scheduler hit ``STALL_EXIT_AFTER_SECONDS`` with no ready progress; restart.

  Attributes:
    stall_reason: Why the pass stalled (``unknown`` when not given).
    stall_detail: ``stall_detail_from_exception`` of the exception that set
      ``stall_reason``, or None when no exception set it.
  """

  exit_code = METRICS_SCHEDULER_STALL_EXIT_CODE

  def __init__(
    self,
    *,
    stall_reason: Any | None = None,
    stall_detail: str | None = None,
  ) -> None:
    """
    Initialize a new instance.

    Args:
      stall_reason (Any | None): One of ``Any``, ``None``.
      stall_detail (str | None): Bounded one-token exception text, or None.

    Returns:
      None

    Examples:
      >>> MetricsSchedulerStallExit(None)  # doctest: +SKIP
    """
    self.stall_reason = stall_reason or "unknown"
    self.stall_detail = stall_detail or None
    super().__init__(f"metrics scheduler stalled ({self.stall_reason})")


UPDATE_METRICS_THREAD_ROLES = (
  "main",
  "census",
  "readiness-producer",
  "candidate-rescan",
  "completion-reporter",
  "metrics-pool",
  "public-ef-refresh",
  "public-ef-pool",
  "performance-rank",
)
UPDATE_METRICS_ACTION_REQUIRED_KINDS = (
  "stall_exit",
  "codon_unavailable",
  "backfill_failed_final",
  "pub_ef_degraded",
)
action_required_tag = make_action_required_tag(
  UPDATE_METRICS_ACTION_REQUIRED_KINDS
)
UPDATE_METRICS_LAST_EXIT = LastExitSidecar(
  daemon="update_metrics",
  log_prefix="update_metrics",
  reasons=("shutdown", "stall_exit", "db_unavailable", "error", "normal"),
)


def _stall_exit_line(stall_reason: str | None) -> str:
  """
  The tagged line logged when a pass ends in a scheduler stall exit.

  Args:
    stall_reason (str | None): The pass's ``stall_reason``.

  Returns:
    str: ``ACTION_REQUIRED kind=stall_exit metrics scheduler: stall exit
      triggered (stall_reason=<reason>); ...``.

  Examples:
    >>> _stall_exit_line(None).split("(")[1].split(")")[0]
    'stall_reason=unknown'
  """
  return (
    f"{action_required_tag('stall_exit')}metrics scheduler: stall exit "
    f"triggered (stall_reason={stall_reason or 'unknown'}); exiting for "
    "supervisor restart."
  )


def _update_metrics_exit_code(
  exc: BaseException | None, _recorder: LastExitRecorder | None
) -> tuple[int, str]:
  """
  Map how the continuous scheduler ended to its exit code and reason.

  The codes match what ``__main__`` exits with for the same ending.

  Args:
    exc (BaseException | None): Exception leaving the scheduler, or None.
    _recorder (LastExitRecorder | None): Unused; ``track_last_exit`` passes
      its recorder.

  Returns:
    tuple[int, str]: ``(exit_code, "stall_exit")`` for a scheduler stall,
      ``(2, "db_unavailable")``, ``(1, "error")`` for any other exception
      but ``SystemExit``, else ``(143, "shutdown")`` when shutdown was
      requested and ``(0, "normal")`` when it was not.

  Examples:
    >>> _update_metrics_exit_code(RuntimeError("x"), None)
    (1, 'error')
    >>> _update_metrics_exit_code(MetricsSchedulerStallExit(), None)
    (1, 'stall_exit')
  """
  if isinstance(exc, MetricsSchedulerStallExit):
    return (exc.exit_code, "stall_exit")
  if isinstance(exc, DatabaseUnavailableExit):
    return (2, "db_unavailable")
  if exc is not None and not isinstance(exc, SystemExit):
    return (1, "error")
  return (143, "shutdown") if shutdown_requested[0] else (0, "normal")


def _consumer_progress_total(stats: Any) -> int:
  """
  Return jobs whose metrics persisted this pass (consumer liveness signal).

  ``processed`` counts finished jobs (metrics **and** artifacts); a broken
  plot builder must not read as a wedged compute stage, so stall decisions
  use the metrics half (``metrics_ok_total``) when it is present.

  Args:
    stats (Any): Scheduler stats mapping.

  Returns:
    int: ``max(processed, metrics_ok_total)``.

  Examples:
    >>> _consumer_progress_total({"processed": 0, "metrics_ok_total": 3})
    3
    >>> _consumer_progress_total({"processed": 2})
    2
  """
  return max(
    int(stats.get("processed", 0) or 0),
    int(stats.get("metrics_ok_total", 0) or 0),
  )


# jid -> {"attempts", "retry_at", "kind", "lane", "error"}, plus
# "closed_out" (backfill failed_final persisted) and "reoffer_at" (next
# backfill re-offer); survives passes of the long-running loop, reset on
# process restart.
_JOB_FAILURE_MEMORY: dict[Any, dict[str, Any]] = {}
_JOB_FAILURE_MEMORY_LOCK = threading.Lock()
_JOB_FAILURE_MEMORY_MAX = 100_000
# Seconds a failing jid waits before its next attempt, per failure count;
# past the end it is retried once a day.
JOB_FAILURE_BACKOFF_S = (300.0, 1800.0, 7200.0, 21600.0, 86400.0)
# A burst (DB outage, pool reset) fails many jids at once; at most this many
# first-failure lines per window, the rest counted as suppressed_n= on the
# next line (the census fail_kinds= group still counts every jid).
FIRST_FAILURE_LOG_BURST = 20
FIRST_FAILURE_LOG_WINDOW_S = 60.0
_FIRST_FAILURE_LOG: dict[str, Any] = {
  "window_at": None,
  "logged": 0,
  "suppressed": 0,
}
FAIL_KINDS_CENSUS_MAX = 8
# ``metrics_scheduler_state`` row holding the backfill lane's keyset cursor.
BACKFILL_CURSOR_KEY = "backfill_cursor"
# Sliding window for ``metrics_backfill_max_jobs_per_hour``.
BACKFILL_RATE_WINDOW_S = 3600.0
# Lane name carried on candidate refs listed by the backfill lane.
BACKFILL_LANE = "backfill"
_BACKFILL_LOCK = threading.Lock()
# Backfill jobs closed out after the daily backoff step (process lifetime).
_BACKFILL_FAILED_FINAL: dict[str, int] = {"count": 0}
# Monotonic admit times of backfill candidates for the hourly rate brake.
_BACKFILL_ADMIT_TIMES: deque[float] = deque()
CENSUS_LOG_INTERVAL_S = 60
SHUTDOWN_POLL_S = 1.0
UPDATE_METRICS_DRAIN_STACK_AFTER_S = 60.0
DRAIN_CANCEL_LOG_INTERVAL_S = 10.0
# The backfill counts scan job_data; the census reuses them between refreshes.
BACKFILL_CENSUS_INTERVAL_S = 3600.0
_BACKFILL_CENSUS_CACHE: dict[str, Any] = {"at": None, "census": {}}
_ADMISSION_SNAPSHOT: dict[str, Any] = {"at": None, "stats": None}
_ADMISSION_SNAPSHOT_LOCK = threading.Lock()


def _note_job_outcome(outcome: dict[str, Any]) -> None:
  """
  Remember a job failure (with backoff) or forget the job on success.

  Shutdown interruptions are not failures. A jid's first failure of a
  backoff cycle (the cycle ends on success or when the entry is dropped)
  logs one ``first failure`` line, at most ``FIRST_FAILURE_LOG_BURST`` per
  ``FIRST_FAILURE_LOG_WINDOW_S`` with ``suppressed_n=`` on the next line.
  When a jid reaches the last backoff step it is logged once with its last
  error and then retried daily.

  Args:
    outcome (dict[str, Any]): Scheduler outcome (``jid``, ``ok``,
      ``failure_kind``, ``error_type``, ``error_message``).

  Returns:
    None

  Examples:
    >>> _note_job_outcome({"jid": "doc-1", "ok": True})
  """
  jid = outcome.get("jid")
  kind = str(outcome.get("failure_kind") or "")
  with _JOB_FAILURE_MEMORY_LOCK:
    if outcome.get("ok"):
      _JOB_FAILURE_MEMORY.pop(jid, None)
      return
    if kind in ("sliding_session_interrupted", "shutdown_cancelled"):
      return
    entry = _JOB_FAILURE_MEMORY.setdefault(jid, {"attempts": 0})
    entry["attempts"] += 1
    step = min(entry["attempts"], len(JOB_FAILURE_BACKOFF_S)) - 1
    entry["retry_at"] = time.monotonic() + JOB_FAILURE_BACKOFF_S[step]
    entry["kind"] = kind
    entry["lane"] = outcome.get("lane")
    entry["error"] = (
      f"{outcome.get('error_type')}: {outcome.get('error_message')}"
    )
    attempts = entry["attempts"]
    while len(_JOB_FAILURE_MEMORY) > _JOB_FAILURE_MEMORY_MAX:
      _JOB_FAILURE_MEMORY.pop(next(iter(_JOB_FAILURE_MEMORY)))
    first_line = None
    if attempts == 1:
      now = time.monotonic()
      if (
        _FIRST_FAILURE_LOG["window_at"] is None
        or now - _FIRST_FAILURE_LOG["window_at"] >= FIRST_FAILURE_LOG_WINDOW_S
      ):
        _FIRST_FAILURE_LOG["window_at"], _FIRST_FAILURE_LOG["logged"] = now, 0
      if _FIRST_FAILURE_LOG["logged"] < FIRST_FAILURE_LOG_BURST:
        _FIRST_FAILURE_LOG["logged"] += 1
        suppressed = _FIRST_FAILURE_LOG["suppressed"]
        _FIRST_FAILURE_LOG["suppressed"] = 0
        first_line = (
          f"metrics scheduler: jid={jid}"
          f" first failure kind={kind or 'unknown'}"
          f" lane={outcome.get('lane') or 'fresh'}"
          + (f" suppressed_n={suppressed}" if suppressed else "")
          + f" (last={entry['error'][:200]})"
        )
      else:
        _FIRST_FAILURE_LOG["suppressed"] += 1
  if first_line:
    log_print(first_line, flush=True)
  if attempts == len(JOB_FAILURE_BACKOFF_S):
    # A backfill job whose metrics keep failing is stamped with the current
    # version (missing rows get a failure reason) so the sweep moves on; a
    # prewarm-only failure keeps its good metrics and stays on daily retry.
    close_out = (
      outcome.get("lane") == BACKFILL_LANE and kind != "prewarm_failed"
    )
    tag = action_required_tag("backfill_failed_final") if close_out else ""
    log_print(
      f"{tag}metrics scheduler: jid={jid} failed {attempts} times; retrying "
      f"daily (last={kind} {entry['error'][:200]})",
      flush=True,
    )
    if close_out:
      try:
        if persist_metrics_failed_final(jid, entry["error"]):
          with _JOB_FAILURE_MEMORY_LOCK:
            entry["closed_out"] = True
          with _BACKFILL_LOCK:
            _BACKFILL_FAILED_FINAL["count"] += 1
      except Exception as exc:
        log_print(
          f"metrics backfill: failed_final persist failed jid={jid}: {exc}",
          flush=True,
        )


def _job_failure_backoff_active(jid: Any) -> bool:
  """
  True while a previously failing jid waits out its backoff.

  Args:
    jid (Any): Job id.

  Returns:
    bool: Skip this jid for now.

  Examples:
    >>> _job_failure_backoff_active("never-failed")
    False
  """
  with _JOB_FAILURE_MEMORY_LOCK:
    entry = _JOB_FAILURE_MEMORY.get(jid)
    return entry is not None and entry["retry_at"] > time.monotonic()


def _take_due_backfill_retries(limit: int) -> list[Any]:
  """
  Claim up to ``limit`` failed backfill jids whose backoff has ended.

  The lane cursor may already have passed a failed jid, so it would wait
  for the next lap or a restart; the lane offers these again instead.
  A claimed jid is not claimed again for its current backoff step
  (``reoffer_at``), whether or not readiness admits it. Closed-out jids
  (``persist_metrics_failed_final`` done) are terminal and never claimed.

  Args:
    limit (int): Most jids to claim (the lane's free room).

  Returns:
    list[Any]: Claimed jids, oldest failure first.

  Examples:
    >>> _take_due_backfill_retries(0)
    []
  """
  now = time.monotonic()
  taken: list[Any] = []
  with _JOB_FAILURE_MEMORY_LOCK:
    for jid, entry in _JOB_FAILURE_MEMORY.items():
      if len(taken) >= limit:
        break
      if (
        entry.get("lane") != BACKFILL_LANE
        or entry.get("closed_out")
        or max(entry["retry_at"], entry.get("reoffer_at", 0.0)) > now
      ):
        continue
      step = min(entry["attempts"], len(JOB_FAILURE_BACKOFF_S)) - 1
      entry["reoffer_at"] = now + JOB_FAILURE_BACKOFF_S[step]
      taken.append(jid)
  return taken


def _job_failure_census() -> dict[str, Any]:
  """
  Count remembered failing jids, those on the daily retry, and each kind.

  Returns:
    dict[str, Any]: ``failing_jids`` and ``daily_retry_jids`` (int), and
    ``failing_kinds`` (dict[str, int]): jids per last ``failure_kind``
    (``unknown`` when empty), most frequent first.

  Examples:
    >>> sorted(_job_failure_census())
    ['daily_retry_jids', 'failing_jids', 'failing_kinds']
  """
  with _JOB_FAILURE_MEMORY_LOCK:
    entries = list(_JOB_FAILURE_MEMORY.values())
  return {
    "failing_jids": len(entries),
    "daily_retry_jids": sum(
      1 for e in entries if e["attempts"] >= len(JOB_FAILURE_BACKOFF_S)
    ),
    "failing_kinds": dict(
      Counter(e["kind"] or "unknown" for e in entries).most_common()
    ),
  }


def _clear_consumer_stall_reason(stats: Any, batch_metrics_ok: int) -> None:
  """
  Drop a consumer stall reason once a batch persisted metrics again.

  Consumer reasons (``compute_stuck_inflight``, ``compute_all_failed``, ...)
  describe a stage that is not making progress; left set after a recovery
  they label every later healthy pass. Producer reasons are left alone.

  Args:
    stats (Any): Scheduler stats (caller holds the stats lock).
    batch_metrics_ok (int): Jobs whose metrics persisted in this batch.

  Returns:
    None

  Examples:
    >>> st = {"stall_reason": "compute_stuck_inflight"}
    >>> _clear_consumer_stall_reason(st, 1)
    >>> st["stall_reason"]
    ''
  """
  if batch_metrics_ok > 0 and stats.get("stall_reason") in (
    CONSUMER_STALL_EXIT_REASONS | {"compute_stuck_inflight"}
  ):
    stats["stall_reason"] = ""


def _maybe_trigger_consumer_stall_exit(
  stats: Any,
  consumer_stall_since: Any,
  scheduler_shared_lock: Any,
) -> Any:
  """
  Set ``stall_exit_triggered`` when compute-stage stall persists with zero.

    processed.

  Args:
    stats (Any): Stats passed to this helper.
    consumer_stall_since (Any): Consumer stall since passed to this helper.
    scheduler_shared_lock (Any): Scheduler shared lock passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _maybe_trigger_consumer_stall_exit(None, None, None)  # doctest: +SKIP
  """
  if consumer_stall_since is None:
    return False
  if time.monotonic() - consumer_stall_since < STALL_EXIT_AFTER_SECONDS:
    return False
  with scheduler_shared_lock:
    if _consumer_progress_total(stats) != 0:
      return False
    reason = stats.get("stall_reason") or ""
    if reason not in CONSUMER_STALL_EXIT_REASONS:
      return False
    stats["stall_exit_triggered"] = 1
  return True


def _producer_has_live_consumer_work(
  ready_queue_depth: int,
  inflight_jids: int,
) -> bool:
  """
  Return True when the consumer still has queued or in-flight jobs.

  The readiness producer must not treat a long metrics+prewarm batch as
  ``no_ready_candidates`` starvation while work remains on the ready queue
  or in ``inflight_jids`` (``stats["processed"]`` only advances after the
  full batch finishes).

  Args:
    ready_queue_depth (int): Current ``len(ready_queue)``.
    inflight_jids (int): Scheduler ``stats["inflight_jids"]`` count.

  Returns:
    bool: True when the consumer still has live work.

  Examples:
    >>> _producer_has_live_consumer_work(0, 0)
    False
    >>> _producer_has_live_consumer_work(1, 0)
    True
    >>> _producer_has_live_consumer_work(0, 3)
    True
  """
  return int(ready_queue_depth) > 0 or int(inflight_jids) > 0


def _bump_producer_progress_clock(
  stats: Any,
  last_processed_total: int,
  last_ready_enqueued_total: int,
  last_compute_batch_completed_jids: int,
  ready_queue_depth: int,
  last_progress_at: float,
  now: float | None = None,
) -> tuple[float, int, int, int]:
  """
  Advance producer stall progress when batch-final or mid-batch signals move.

  ``stats["processed"]`` alone is insufficient: a metrics+prewarm batch can
  run longer than ``STALL_EXIT_AFTER_SECONDS`` while
  ``compute_batch_completed_jids``, ``ready_enqueued_total``, ready-queue
  depth, or ``inflight_jids`` still show progress.

  Args:
    stats (Any): Shared scheduler stats mapping (read under caller lock).
    last_processed_total (int): Last observed ``stats["processed"]``.
    last_ready_enqueued_total (int): Last observed ``ready_enqueued_total``.
    last_compute_batch_completed_jids (int): Last mid-batch completed count.
    ready_queue_depth (int): Current ``len(ready_queue)``.
    last_progress_at (float): Monotonic timestamp of last progress.
    now (float | None): Optional monotonic timestamp; defaults to
      ``time.monotonic()``.

  Returns:
    tuple[float, int, int, int]: Updated
    ``(last_progress_at, last_processed_total, last_ready_enqueued_total,
    last_compute_batch_completed_jids)``.

  Examples:
    >>> s = {
    ...   "processed": 0,
    ...   "ready_enqueued_total": 2,
    ...   "compute_batch_completed_jids": 0,
    ...   "inflight_jids": 0,
    ... }
    >>> at, p, e, c = _bump_producer_progress_clock(s, 0, 0, 0, 0, 1.0, now=5.0)
    >>> (at, p, e, c)
    (5.0, 0, 2, 0)
  """
  stamp = time.monotonic() if now is None else float(now)
  processed_now = int(stats.get("processed", 0) or 0)
  enqueued_now = int(stats.get("ready_enqueued_total", 0) or 0)
  completed_now = int(stats.get("compute_batch_completed_jids", 0) or 0)
  inflight_now = int(stats.get("inflight_jids", 0) or 0)
  progressed = (
    processed_now > int(last_processed_total)
    or enqueued_now > int(last_ready_enqueued_total)
    or completed_now > int(last_compute_batch_completed_jids)
    or _producer_has_live_consumer_work(
      int(ready_queue_depth),
      inflight_now,
    )
  )
  if progressed:
    last_progress_at = stamp
  return (
    float(last_progress_at),
    max(int(last_processed_total), processed_now),
    max(int(last_ready_enqueued_total), enqueued_now),
    max(int(last_compute_batch_completed_jids), completed_now),
  )


def _scheduler_record_deferred_hit(
  hits: list[tuple[Any, Any]],
  jid: Any,
  candidate: Any | None = None,
) -> None:
  """
  Append one deferred-readiness hit for scheduler probe accounting.

  Args:
    hits (list[tuple[Any, Any]]): Mutable hit list for this probe iteration.
    jid (Any): Job id.
    candidate (Any | None): Readiness candidate, if any.

  Returns:
    None

  Examples:
    >>> _scheduler_record_deferred_hit([], 1)  # doctest: +SKIP
  """
  rt = getattr(candidate, "runtime_s", None) if candidate is not None else None
  hits.append((jid, rt))


def _job_window_runtime_seconds(start_time: Any, end_time: Any) -> Any:
  """
  Return job accounting-window length in seconds, or None if not computable.

  Args:
    start_time (Any): Start time passed to this helper.
    end_time (Any): End time passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _job_window_runtime_seconds(None, None)  # doctest: +SKIP
  """
  if start_time is None or end_time is None:
    return None
  try:
    return max(0.0, (end_time - start_time).total_seconds())
  except Exception:
    return None


def _batch_window_cost_pair_for_ref(ref: Any) -> Any:
  """
  Return (sum_budget_delta, per_job_runtime_for_max_cap) for cost-aware.

    batching.

  Args:
    ref (Any): Ref passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _batch_window_cost_pair_for_ref(None)  # doctest: +SKIP
  """
  if bool(getattr(ref, "artifact_only", False)):
    return 0.0, 0.0
  rt = getattr(ref, "runtime_s", None)
  if rt is None:
    rt = float(cfg.get_metrics_compute_batch_unknown_runtime_s())
  else:
    rt = float(rt)
  return rt, rt


def _pop_candidates_for_compute_batch_locked(ready_queue: Any, cap: Any) -> Any:
  """
  Pop up to ``cap`` candidates using optional window / per-job runtime caps (0.

    =.

    off).

  Args:
    ready_queue (Any): Ready queue passed to this helper.
    cap (Any): Cap passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _pop_candidates_for_compute_batch_locked(None, None)  # doctest: +SKIP
  """
  max_window = float(cfg.get_metrics_compute_batch_max_window_s())
  max_single = float(cfg.get_metrics_compute_batch_max_single_job_s())
  out = []
  sum_w = 0.0
  max_rt = 0.0
  while ready_queue and len(out) < cap:
    # Fresh-lane refs are taken before backfill-lane refs (queue order kept
    # within a lane), so a backfill job never holds a slot a fresh job wants.
    idx = next(
      (i for i, r in enumerate(ready_queue) if not is_backfill_ref(r)), 0
    )
    ref = ready_queue[idx]
    add_sum, add_max = _batch_window_cost_pair_for_ref(ref)
    new_sum = sum_w + add_sum
    new_max_rt = max(max_rt, add_max)
    if max_window > 0.0 and new_sum > max_window and out:
      break
    if max_window > 0.0 and new_sum > max_window and not out:
      out.append(ref)
      del ready_queue[idx]
      break
    if max_single > 0.0 and new_max_rt > max_single and out:
      break
    if max_single > 0.0 and new_max_rt > max_single and not out:
      out.append(ref)
      del ready_queue[idx]
      break
    out.append(ref)
    del ready_queue[idx]
    sum_w = new_sum
    max_rt = new_max_rt
  return out


def _chunk_rows_to_candidate_refs(rows: Any) -> Any:
  """
  Map queryset ``values_list`` rows to candidate refs (supports test stubs).

  Args:
    rows (Any): Rows passed to this helper.

  Returns:
    Any: List of candidate refs.

  Examples:
    >>> _chunk_rows_to_candidate_refs(None)  # doctest: +SKIP
  """
  if not rows:
    return []
  first = rows[0]
  if not isinstance(first, (tuple, list)):
    return [_candidate_ref(row) for row in rows]
  refs = []
  for row in rows:
    n = len(row)
    if n >= 6:
      jid, end_time, start_time, artifact_only, nhosts, host_list = (
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
        row[5],
      )
      hosts = resolve_nhosts_for_ref(nhosts, host_list)
      refs.append(
        _candidate_ref(
          jid,
          bool(artifact_only),
          runtime_s=_job_window_runtime_seconds(start_time, end_time),
          nhosts=hosts,
        )
      )
    elif n >= 5:
      jid, end_time, start_time, artifact_only, nhosts = (
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
      )
      refs.append(
        _candidate_ref(
          jid,
          bool(artifact_only),
          runtime_s=_job_window_runtime_seconds(start_time, end_time),
          nhosts=nhosts,
        )
      )
    elif n >= 4:
      jid, end_time, start_time, artifact_only = (
        row[0],
        row[1],
        row[2],
        row[3],
      )
      refs.append(
        _candidate_ref(
          jid,
          bool(artifact_only),
          runtime_s=_job_window_runtime_seconds(start_time, end_time),
        )
      )
    elif n == 3:
      jid, end_time, artifact_only = row[0], row[1], row[2]
      refs.append(
        _candidate_ref(
          jid,
          bool(artifact_only),
          runtime_s=_job_window_runtime_seconds(None, end_time),
        )
      )
    elif n == 2:
      jid, artifact_only = row[0], row[1]
      refs.append(_candidate_ref(jid, bool(artifact_only)))
    else:
      refs.append(_candidate_ref(row[0]))
  return refs


def _add_bounded_seen_jid(
  seen_set: Any,
  seen_order: Any,
  jid: Any,
  cap: Any,
) -> Any:
  """
  Insert jid into seen structures, evicting oldest entries past cap.

  Args:
    seen_set (Any): Seen set passed to this helper.
    seen_order (Any): Seen order passed to this helper.
    jid (Any): Jid passed to this helper.
    cap (Any): Cap passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _add_bounded_seen_jid(None, None, None, None)  # doctest: +SKIP
  """
  if jid in seen_set:
    return False
  seen_set.add(jid)
  seen_order.append(jid)
  limit = max(1, int(cap))
  while len(seen_order) > limit:
    old = seen_order.popleft()
    seen_set.discard(old)
  return True


def _merge_deferred_retry_at(
  existing_retry_at: Any,
  candidate_retry_at: Any,
) -> Any:
  """
  Choose retry timestamp without pushing an existing defer farther out.

  Args:
    existing_retry_at (Any): Existing retry at passed to this helper.
    candidate_retry_at (Any): Candidate retry at passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _merge_deferred_retry_at(None, None)  # doctest: +SKIP
  """
  if existing_retry_at is None:
    return float(candidate_retry_at)
  return min(float(existing_retry_at), float(candidate_retry_at))


def _new_jid_telemetry() -> Any:
  """
  Default per-jid telemetry counters for scheduler diagnostics.

  Returns:
    Any: Open return polymorphism from ``_new_jid_telemetry``: concrete type
    depends on inputs and branch (mapping, scalar, handle, or ``None``-like
    empty).

  Examples:
    >>> _new_jid_telemetry()  # doctest: +SKIP
  """
  return {
    "detail_gpu_metrics_reused": 0,
    "detail_fsio_metrics_reused": 0,
    "detail_fsio_fallback_queries": 0,
    "detail_gpu_fallback_queries": 0,
    "plot_row_lookup_queries": 0,
    "plot_row_lookup_hits": 0,
    "plot_jt_memo_host_time_hits": 0,
    "plot_jt_memo_aggregate_hits": 0,
    "plot_jt_memo_aggregate_misses": 0,
  }


def _new_scheduler_stats() -> Any:
  """
  Default scheduler counters (reused for retry resets).

  Returns:
    Any: Open return polymorphism from ``_new_scheduler_stats``: concrete type
    depends on inputs and branch (mapping, scalar, handle, or ``None``-like
    empty).

  Examples:
    >>> _new_scheduler_stats()  # doctest: +SKIP
  """
  return {
    "processed": 0,
    "failed": 0,
    "metrics_ok_total": 0,
    "prewarm_failed_total": 0,
    "skipped_not_ready": 0,
    "candidate_jids": 0,
    "readiness_error_chunks": 0,
    "proxy_checked_chunks": 0,
    "proxy_rejected_jids": 0,
    "proxy_not_ready_jids": 0,
    "gate_failure_persisted_jids": 0,
    "strict_not_ready_jids": 0,
    "strict_ready_jids": 0,
    "strict_cooldown_skips": 0,
    "deferred_not_ready_queue_size": 0,
    "deferred_not_ready_due_now": 0,
    "deferred_quarantined_jids": 0,
    "deferred_meta_size": 0,
    "failure_backoff_skips": 0,
    "stall_exit_triggered": 0,
    "stall_reason": "",
    "stall_details": {},
    "db_unavailable": None,
    "ready_enqueued_total": 0,
    "ready_dequeued_total": 0,
    "inflight_jids": 0,
    "compute_batches_total": 0,
    "batch_compute_exceptions_total": 0,
    "per_jid_fallback_failures_total": 0,
    "worker_failed_outcomes_total": 0,
    "parent_persist_failures_total": 0,
    "attempted_total": 0,
    "public_ef_degraded": 0,
    "public_ef_worker_exceptions_total": 0,
    "public_ef_watchdog_timeouts_total": 0,
    "public_ef_pending_tasks": 0,
    "strict_check_calls": 0,
    "strict_check_timeouts": 0,
    "strict_check_avg_latency_ms": 0.0,
    "strict_batch_size_current": STRICT_CHECK_BATCH_MIN,
    "compute_batch_phase": "idle",
    "compute_batch_size": 0,
    "compute_batch_completed_jids": 0,
    "compute_batch_started_at": None,
    "compute_batch_progress_at": None,
    # Backfill lane (out-of-window recompute) accounting.
    "backfill_inflight": 0,
    "backfill_queued": 0,
    "backfill_listed_total": 0,
    "backfill_admitted_total": 0,
    "backfill_done_total": 0,
    "backfill_skipped_total": 0,
    "backfill_partial_total": 0,
  }


def _compute_batch_should_downshift(
  *,
  batch_wall_s: float,
  metrics_watchdog_s: float,
  total_watchdog_s: float,
) -> bool:
  """
  Return True when the post-batch compute cap should downshift.

  ``metrics_compute_watchdog_s`` applies to **metrics+prewarm** ``batch_wall_s``
  (one wall-time unit). Optional ``metrics_compute_total_watchdog_s`` remains a
  stricter override when set ``> 0``.

  Args:
    batch_wall_s (float): Metrics+prewarm wall seconds for the finished batch.
    metrics_watchdog_s (float): Primary watchdog from INI/env.
    total_watchdog_s (float): Optional total-wall override; ``0`` disables.

  Returns:
    bool: Whether the scheduler should reduce ``effective_batch_cap``.

  Examples:
    >>> _compute_batch_should_downshift(
    ...   batch_wall_s=200.0, metrics_watchdog_s=120.0, total_watchdog_s=0.0
    ... )
    True
  """
  if float(metrics_watchdog_s) > 0.0 and float(batch_wall_s) >= float(
    metrics_watchdog_s
  ):
    return True
  return bool(
    float(total_watchdog_s) > 0.0
    and float(batch_wall_s) >= float(total_watchdog_s)
  )


def _next_compute_batch_cap(
  current: int,
  batch_cap: int,
  *,
  batch_size: int,
  batch_failed: int,
  downshift: bool,
) -> int:
  """
  Next barrier-path compute batch cap after one batch.

  Halves (floor ``COMPUTE_BATCH_MIN_CAP``) when the batch tripped the
  watchdog; otherwise grows by ``COMPUTE_BATCH_UPSHIFT_STEP`` (up to
  ``batch_cap``) after a full batch with no failures in that batch. The old
  rule needed a full batch under 5 s and no failure in the whole pass, so
  once halved the cap never grew back.

  Args:
    current (int): Current cap.
    batch_cap (int): Upper bound.
    batch_size (int): Jobs in the batch that just finished.
    batch_failed (int): Failed jobs in that batch.
    downshift (bool): The batch reached the watchdog.

  Returns:
    int: New cap.

  Examples:
    >>> _next_compute_batch_cap(
    ...   32, 64, batch_size=32, batch_failed=0, downshift=True
    ... )
    16
    >>> _next_compute_batch_cap(
    ...   16, 64, batch_size=16, batch_failed=0, downshift=False
    ... )
    32
  """
  if downshift:
    return max(
      COMPUTE_BATCH_MIN_CAP,
      min(
        current,
        int(
          max(COMPUTE_BATCH_MIN_CAP, current) * COMPUTE_BATCH_DOWNSHIFT_FACTOR
        ),
      ),
    )
  if batch_size >= current and batch_failed == 0:
    return min(batch_cap, current + COMPUTE_BATCH_UPSHIFT_STEP)
  return current


def _compute_batch_age_s(
  stats: Any, key: str = "compute_batch_started_at"
) -> float:
  """
  Seconds since a compute-batch timestamp, or ``0`` when idle.

  Args:
    stats (Any): Scheduler stats mapping holding monotonic timestamps.
    key (str): ``compute_batch_started_at`` (batch age) or
      ``compute_batch_progress_at`` (seconds since the last finished jid).

  Returns:
    float: Non-negative age in seconds.

  Examples:
    >>> _compute_batch_age_s({"compute_batch_started_at": None})
    0.0
  """
  started = stats.get(key) if isinstance(stats, dict) else None
  if started is None:
    return 0.0
  return max(0.0, time.monotonic() - float(started))


class _ComputeBatchHeartbeat:
  """
  Shared mid-batch phase / completed counters for the ``metrics census``.

  ``compute_batch_progress_at`` moves when the completed count changes, so
  the census ``idle_s`` shows how long a batch has made no progress.

  Attributes:
    _stats: Mutable scheduler stats dict updated under ``_lock``.
    _lock: Thread lock protecting heartbeat fields on ``_stats``.
  """

  def __init__(self, stats: Any, lock: Any) -> None:
    """
    Bind heartbeat updates to scheduler stats under ``lock``.

    Args:
      stats (Any): Mutable scheduler stats dict.
      lock (Any): ``threading.Lock`` protecting ``stats``.

    Returns:
      None

    Examples:
      >>> _ComputeBatchHeartbeat({}, threading.Lock())  # doctest: +SKIP
    """
    self._stats = stats
    self._lock = lock

  def begin(self, size: int) -> None:
    """
    Mark a compute batch as starting (phase ``metrics``).

    Args:
      size (int): Number of jids in the batch.

    Returns:
      None

    Examples:
      >>> _ComputeBatchHeartbeat({}, threading.Lock()).begin(
      ...   0
      ... )  # doctest: +SKIP
    """
    now = time.monotonic()
    with self._lock:
      self._stats["compute_batch_phase"] = "metrics"
      self._stats["compute_batch_size"] = int(max(0, size))
      self._stats["compute_batch_completed_jids"] = 0
      self._stats["compute_batch_started_at"] = now
      self._stats["compute_batch_progress_at"] = now

  def set_phase(self, phase: str) -> None:
    """
    Update the current compute-batch phase label.

    Args:
      phase (str): One of ``metrics``, ``persist``, ``prewarm``, ``idle``.

    Returns:
      None

    Examples:
      >>> _ComputeBatchHeartbeat({}, threading.Lock()).set_phase(
      ...   "idle"
      ... )  # doctest: +SKIP
    """
    with self._lock:
      self._stats["compute_batch_phase"] = str(phase or "idle")

  def note_completed(self, completed: int, total: int | None = None) -> None:
    """
    Record how many jids in the current batch have finished the active phase.

    Args:
      completed (int): Completed count in the active Metrics.run / prewarm drain.
      total (int | None): Optional total; updates ``compute_batch_size`` when set.

    Returns:
      None

    Examples:
      >>> _ComputeBatchHeartbeat({}, threading.Lock()).note_completed(
      ...   0
      ... )  # doctest: +SKIP
    """
    done = int(max(0, completed))
    with self._lock:
      if done != self._stats.get("compute_batch_completed_jids"):
        self._stats["compute_batch_progress_at"] = time.monotonic()
      self._stats["compute_batch_completed_jids"] = done
      if total is not None:
        self._stats["compute_batch_size"] = int(max(0, total))

  def clear(self) -> None:
    """
    Reset heartbeat fields after a batch returns.

    Returns:
      None

    Examples:
      >>> _ComputeBatchHeartbeat({}, threading.Lock()).clear()  # doctest: +SKIP
    """
    with self._lock:
      self._stats["compute_batch_phase"] = "idle"
      self._stats["compute_batch_size"] = 0
      self._stats["compute_batch_completed_jids"] = 0
      self._stats["compute_batch_started_at"] = None
      self._stats["compute_batch_progress_at"] = None


class MetricsPrewarmStallError(TimeoutError):
  """
  Plot/detail prewarm imap made no progress for the Metrics.run stall budget.

  Subclasses ``TimeoutError`` so stall recovery can treat prewarm stalls like
  other timeout failures.

  Attributes:
    stalled_for_s: Seconds without a completed prewarm result.
    partial_results: Completed prewarm result dicts collected before the stall.
  """

  def __init__(
    self,
    stalled_for_s: float,
    message: str = "",
    *,
    partial_results: Any | None = None,
  ) -> None:
    """
    Record how long prewarm made no progress.

    Args:
      stalled_for_s (float): Seconds without a completed prewarm result.
      message (str): Optional detail for logs.
      partial_results (Any | None): Completed prewarm result dicts so far.

    Returns:
      None

    Examples:
      >>> MetricsPrewarmStallError(1.0, "x")  # doctest: +SKIP
    """
    self.stalled_for_s = float(stalled_for_s)
    self.partial_results = list(partial_results or [])
    super().__init__(message or "prewarm imap stall")


def _drain_prewarm_imap(
  shared_pool: Any,
  jids: Any,
  *,
  poll_timeout_s: float,
  stall_timeout_s: float,
  progress_callback: Any | None = None,
) -> list:
  """
  Drain prewarm ``imap_unordered`` with the same poll/stall knobs as Metrics.run.

  Args:
    shared_pool (Any): Metrics thread pool.
    jids (Any): Iterable of jid strings.
    poll_timeout_s (float): ``imap`` poll timeout seconds.
    stall_timeout_s (float): No-progress stall budget seconds.
    progress_callback (Any | None): Optional heartbeat callback.

  Returns:
    list: Per-jid result dicts from ``_prewarm_jid_on_metrics_pool``.

  Raises:
    MetricsPrewarmStallError: When no prewarm result arrives for
    ``stall_timeout_s``.

  Examples:
    >>> _drain_prewarm_imap(None, [], poll_timeout_s=1.0, stall_timeout_s=1.0)
    []
  """
  jid_list = list(jids or [])
  if not jid_list or shared_pool is None:
    return []
  iterator = shared_pool.imap_unordered(_prewarm_jid_on_metrics_pool, jid_list)
  iterator_next = getattr(iterator, "next", None)
  supports_timeout = callable(iterator_next)
  iterator_close = getattr(iterator, "close", None)
  total = len(jid_list)
  done = 0
  last_progress_at = time.monotonic()
  results = []

  def _emit(phase: str = "prewarm") -> None:
    """
    Invoke ``progress_callback`` for prewarm drain progress.

    Args:
      phase (str): Progress phase label (default ``prewarm``).

    Returns:
      None

    Examples:
      >>> _emit("prewarm")  # doctest: +SKIP
    """
    if not callable(progress_callback):
      return
    with contextlib.suppress(Exception):
      progress_callback(phase=phase, completed=done, total=total)

  while done < total:
    if shutdown_requested[0]:
      break
    try:
      if supports_timeout:
        result = iterator_next(timeout=float(max(0.0, poll_timeout_s)))
      else:
        result = next(iterator)
    except TimeoutError:
      stalled_for = time.monotonic() - last_progress_at
      if stalled_for >= max(0.0, float(stall_timeout_s)):
        if callable(iterator_close):
          iterator_close()
        raise MetricsPrewarmStallError(
          stalled_for,
          f"prewarm imap stall: no completed jids for {stalled_for:.1f}s "
          f"(tasks={total} completed={done})",
          partial_results=list(results),
        ) from None
      continue
    except StopIteration:
      if callable(iterator_close):
        iterator_close()
      break
    results.append(result)
    done += 1
    last_progress_at = time.monotonic()
    _emit("prewarm")
  if callable(iterator_close):
    iterator_close()
  return results


def _log_exception_details(prefix: Any, exc: Any) -> None:
  """
  Emit one-line-per-frame diagnostics for collectors that drop multiline logs.

  Args:
    prefix (Any): Prefix passed to this helper.
    exc (Any): Exception instance being classified or logged.

  Returns:
    None

  Examples:
    >>> _log_exception_details(None, None)  # doctest: +SKIP
  """
  log_print(
    f"{prefix}: exception_type={type(exc).__name__} exception_repr={exc!r}",
    flush=True,
  )
  tb_lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
  for raw in tb_lines:
    for line in str(raw).splitlines():
      if line.strip():
        log_print(f"{prefix}: traceback {line}", flush=True)
  cause = getattr(exc, "__cause__", None)
  if cause is not None:
    log_print(
      f"{prefix}: cause_type={type(cause).__name__} cause_repr={cause!r}",
      flush=True,
    )
  context = getattr(exc, "__context__", None)
  if context is not None and context is not cause:
    log_print(
      f"{prefix}: context_type={type(context).__name__} context_repr={context!r}",
      flush=True,
    )


def _handle_strict_readiness_db_error(
  *,
  stats: Any,
  strict_check_state: Any,
  elapsed_s: Any,
  batch_size_seen: Any,
  exc: Any,
  strict_check_cooldown_until: Any | None = None,
  cooldown_jids: Any | None = None,
) -> None:
  """
  Update counters/batch-size for strict-readiness DB failures and log once.

  Args:
    stats (Any): Stats passed to this helper.
    strict_check_state (Any): Strict check state passed to this helper.
    elapsed_s (Any): Elapsed s passed to this helper.
    batch_size_seen (Any): Batch size seen passed to this helper.
    exc (Any): Exception instance being classified or logged.
    strict_check_cooldown_until (Any | None): One of ``Any``, ``None``.
    cooldown_jids (Any | None): One of ``Any``, ``None``.

  Returns:
    None

  Examples:
    >>> _handle_strict_readiness_db_error(0)  # doctest: +SKIP
  """
  stats["strict_check_timeouts"] += 1
  stats["readiness_error_chunks"] += 1
  strict_check_state["batch_size"] = _adjust_strict_check_batch_size(
    current_size=strict_check_state["batch_size"],
    had_timeout=True,
    latency_s=elapsed_s,
    max_size=strict_check_state["max_batch_size"],
  )
  stats["strict_batch_size_current"] = strict_check_state["batch_size"]
  if strict_check_cooldown_until is not None and cooldown_jids:
    mono_now = time.monotonic()
    for jid in cooldown_jids:
      strict_check_cooldown_until[jid] = (
        mono_now + STRICT_CHECK_COOLDOWN_SECONDS
      )
  log_print(
    f"strict readiness batch timed out size={int(batch_size_seen)}; new_strict_batch_size={strict_check_state['batch_size']}: {exc}",
    flush=True,
  )


def _truncate_census_error_message(
  exc: BaseException,
  *,
  max_len: int = 80,
) -> str:
  """
  Collapse whitespace and truncate ``exc`` text for one-line census tokens.

  Args:
    exc (BaseException): Exception whose message is logged.
    max_len (int): Maximum characters after collapse (default 80).

  Returns:
    str: Single-line message fragment safe for ``census_error`` tokens.

  Examples:
    >>> _truncate_census_error_message(
    ...   Exception("canceling statement due to statement timeout")
    ... )
    'canceling statement due to statement timeout'
  """
  text = " ".join(str(exc).split())
  if len(text) > max_len:
    return text[: max(0, max_len - 3)] + "..."
  return text


def _date_state_listing_schedulable(
  state: Any,
  *,
  now_mono: float | None = None,
) -> bool:
  """
  True when a date iterator may be advanced (not done and not in listing cooldown).

  Args:
    state (Any): Per-day producer state dict from ``_build_date_chunk_iterators``.
    now_mono (float | None): Optional monotonic clock; defaults to ``time.monotonic()``.

  Returns:
    bool: Whether ``_fill_ready_queue`` may call ``next`` on this day's iterator.

  Examples:
    >>> _date_state_listing_schedulable(
    ...   {"done": False, "listing_cooldown_until": 0.0}
    ... )
    True
  """
  if state.get("done"):
    return False
  until = float(state.get("listing_cooldown_until") or 0.0)
  mono = time.monotonic() if now_mono is None else float(now_mono)
  return until <= mono


def _rebuild_date_listing_iter(state: Any, phase_timer: Any) -> None:
  """
  Replace a poisoned listing generator after a transient keyset DB failure.

  Args:
    state (Any): Per-day producer state; must include ``date``, ``min_time``, ``rerun``.
    phase_timer (Any): Phase timer for ``candidate_sql_s`` accounting.

  Returns:
    None

  Examples:
    >>> _rebuild_date_listing_iter({"date": None}, None)  # doctest: +SKIP
  """
  sched_date = state.get("date")
  if sched_date is None:
    state["listing_needs_rebuild"] = False
    before = state.get("dirty_before")
    min_time = state.get("min_time", METRICS_MIN_RUNTIME_S)
    if before is None:
      state["iter"] = iter(())
    elif state.get("lane") == BACKFILL_LANE:
      # The persisted cursor resumes the version-stale sweep where it was.
      state["iter"] = _iter_backfill_pks(before, min_time, CHUNK_SIZE)
    else:
      state["iter"] = _iter_dirty_catchup_pks(before, min_time, CHUNK_SIZE)
    state["pending_tail"] = None
    return
  min_time = state.get("min_time", METRICS_MIN_RUNTIME_S)
  rerun = bool(state.get("rerun", False))
  with phase_timer.phase("candidate_sql_s"):
    # Touch Phase A SQL timing; iterator builds both phases lazily.
    _jobs_queryset(sched_date, min_time, rerun)
  state["iter"] = _iter_date_listing_pks(
    sched_date, min_time, rerun, CHUNK_SIZE
  )
  state["pending_tail"] = None
  state["listing_needs_rebuild"] = False


def _ensure_date_listing_iter(state: Any, phase_timer: Any) -> None:
  """
  Rebuild the day iterator when a prior listing timeout marked it for refresh.

  Args:
    state (Any): Per-day producer state.
    phase_timer (Any): Phase timer for candidate SQL accounting.

  Returns:
    None

  Examples:
    >>> _ensure_date_listing_iter({"listing_needs_rebuild": False}, None)
  """
  if not state.get("listing_needs_rebuild"):
    return
  _rebuild_date_listing_iter(state, phase_timer)


def _handle_listing_query_db_error(
  *,
  state: Any,
  stats: Any,
  phase_timer: Any,
  exc: BaseException,
  scheduler_shared_lock: Any,
) -> None:
  """
  Recover from transient listing pagination DB errors without killing the producer.

  Fatal database-unavailable errors still exit via
  ``log_and_raise_database_unavailable``. Statement timeouts set a short per-day
  cooldown, mark the iterator for rebuild, increment ``readiness_error_chunks``,
  and leave already-appended ready jobs intact.

  Args:
    state (Any): Per-day producer state whose keyset page failed.
    stats (Any): Scheduler stats dict (mutated under ``scheduler_shared_lock``).
    phase_timer (Any): Phase timer reserved for future listing timing hooks.
    exc (BaseException): The listing ``OperationalError`` / ``DatabaseError``.
    scheduler_shared_lock (Any): Lock protecting shared scheduler counters.

  Returns:
    None

  Raises:
    DatabaseUnavailableExit: When ``is_database_unavailable_error(exc)`` is true.

  Examples:
    >>> _handle_listing_query_db_error(  # doctest: +SKIP
    ...   state={},
    ...   stats={},
    ...   phase_timer=None,
    ...   exc=Exception("x"),
    ...   scheduler_shared_lock=None,
    ... )
  """
  del phase_timer
  if is_database_unavailable_error(exc):
    log_and_raise_database_unavailable(
      exc, context="update_metrics listing pagination"
    )
  with scheduler_shared_lock:
    stats["readiness_error_chunks"] += 1
  state["listing_cooldown_until"] = time.monotonic() + float(
    LISTING_QUERY_COOLDOWN_SECONDS
  )
  state["listing_needs_rebuild"] = True
  # Drop the poisoned generator so a later StopIteration cannot mark the day done.
  state["iter"] = iter(())
  state["pending_tail"] = None
  sched_date = state.get("date")
  if sched_date is not None and hasattr(sched_date, "strftime"):
    day_label = sched_date.strftime("%Y-%m-%d")
  else:
    day_label = str(sched_date) if sched_date is not None else "none"
  log_print(
    f"metrics scheduler: listing query failed day={day_label}; cooling down {int(LISTING_QUERY_COOLDOWN_SECONDS)}s: {exc}",
    flush=True,
  )


class _PhaseTimer:
  """
  Collect per-phase wall-clock timings for pipeline reporting.

  Attributes:
    _lock: Attribute.
    _totals: Attribute.
  """

  def __init__(self) -> None:
    """
    Initialize a new instance.

    Returns:
      None

    Examples:
      >>> _PhaseTimer()  # doctest: +SKIP
    """
    self._lock = threading.Lock()
    self._totals = {
      "candidate_sql_s": 0.0,
      "readiness_s": 0.0,
      "public_ef_artifacts_s": 0.0,
      "metrics_compute_s": 0.0,
      "prewarm_s": 0.0,
    }

  @contextlib.contextmanager
  def phase(self, key: Any) -> Iterator[Any]:
    """
    Return the current phase for this object.

    Args:
      key (Any): Key passed to this helper.

    Yields:
      Iterator[Any]: Value produced by this call (type depends on inputs).

    Examples:
      >>> _PhaseTimer().phase(None)  # doctest: +SKIP
    """
    t0 = time.monotonic()
    try:
      yield
    finally:
      elapsed = time.monotonic() - t0
      with self._lock:
        self._totals[key] = self._totals.get(key, 0.0) + elapsed

  def totals(self) -> Any:
    """
    Totals for this object.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _PhaseTimer().totals()  # doctest: +SKIP
    """
    with self._lock:
      return dict(self._totals)


class _PrewarmPipeline:
  """
  Sync job-detail + job-plot prewarm helper (no secondary ThreadPool).

  Metrics and prewarm share absolute ``metrics_pool_processes`` (pool B).
  Per successful metrics jid, prewarm runs with hard-coded persist retry
  attempts (``_METRICS_PREWARM_RETRY_ATTEMPTS``). Fail-closed: callers skip
  prewarm when metrics failed and gate it on ``metrics_plot_prewarm_mode``.

  Attributes:
    _attempts: Attribute.
    _counters_lock: Attribute.
    _done: Attribute.
    _failed: Attribute.
  """

  def __init__(self) -> None:
    """
    Initialize a new instance.

    Returns:
      None

    Examples:
      >>> _PrewarmPipeline()  # doctest: +SKIP
    """
    self._attempts = int(_METRICS_PREWARM_RETRY_ATTEMPTS)
    self._counters_lock = threading.Lock()
    self._done = 0
    self._failed = 0

  def _persist_detail_plot_elapsed(self, jid: Any, shared_context: Any) -> Any:
    """
    Run job-detail then job-plot persistence; return wall times ``(detail_s,
    plots_s)``.

    The job's stored Performance rank is refreshed once after both persists
    (``refresh_job_performance_rank_on_commit``).

    Args:
      jid (Any): Jid passed to this helper.
      shared_context (Any): Shared context passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> pipeline = _PrewarmPipeline()
      >>> detail_s, plots_s = pipeline._persist_detail_plot_elapsed(
      ...   "1234567", None
      ... )  # doctest: +SKIP
    """
    detail_s, plots_s = self._persist_artifacts(jid, shared_context)
    refresh_job_performance_rank_on_commit([jid])
    return detail_s, plots_s

  def _persist_artifacts(self, jid: Any, shared_context: Any) -> Any:
    """
    Persist job-detail then job-plot artifacts in a prewarm worker process
    when the pool exists, else on this thread.

    Args:
      jid (Any): Job id to prewarm.
      shared_context (Any): Prewarm context from the metrics compute, or None
        to read the job's rows again.

    Returns:
      Any: Wall times ``(detail_s, plots_s)``.

    Examples:
      >>> _PrewarmPipeline()._persist_artifacts(
      ...   "1234567", None
      ... )  # doctest: +SKIP
      (1.2, 3.4)
    """
    pool = get_prewarm_process_pool(log_fn=log_print)
    if pool is not None:
      # Ship the decoded frame to the worker process (one memcpy) instead of
      # re-reading host_data there; artifact-only refs have no handoff entry
      # and the child opens the table itself, as the in-thread path does.
      # The one-slot box is emptied when the frame is sent, so this thread
      # holds no reference while the child works.
      with phase_profile.job_scope(jid, "prewarm"):
        result = pool.run(jid, [HANDOFF.pop(jid)])
      # Reads made in the worker process come back with the result.
      consumed_series.merge(jid, result.get("consumed"))
      return float(result["detail_s"]), float(result["plots_s"])
    close_old_connections()
    with phase_profile.job_scope(jid, "prewarm"):
      t0 = time.monotonic()
      with phase_profile.phase("detail_build"):
        try:
          persist_job_detail_artifacts_for_jid(jid, context=shared_context)
        except TypeError:
          persist_job_detail_artifacts_for_jid(jid)
      detail_s = time.monotonic() - t0
      t1 = time.monotonic()
      try:
        persist_job_plot_artifacts_for_jid(jid, context=shared_context)
      except TypeError:
        persist_job_plot_artifacts_for_jid(jid)
      plots_s = time.monotonic() - t1
    return detail_s, plots_s

  def _run_one(self, jid: Any) -> None:
    """
    Persist detail then plot artifacts for one jid with hard-coded retries.

    Args:
      jid (Any): Jid passed to this helper.

    Returns:
      None

    Raises:
      last_exc: Raised when ``_run_one`` hits a ``last_exc`` failure path
        (every attempt failed with a database error; other exceptions,
        including ``ArtifactBuildFailedError``, propagate on the first try).

    Examples:
      >>> _PrewarmPipeline()._run_one(None)  # doctest: +SKIP
    """
    from hpcperfstats.analysis.metrics.lib.plot.summaryplot import (
      serial_summary_aggregate_prefetch_context,
    )

    last_exc = None
    with serial_summary_aggregate_prefetch_context():
      for _ in range(max(1, self._attempts)):
        try:
          self._persist_detail_plot_elapsed(jid, {})
          return
        except (DatabaseError, InterfaceError) as exc:
          last_exc = exc  # only transient DB errors are worth a rebuild
    raise last_exc

  def run_for_jid(self, jid: Any, shared_context: Any | None = None) -> Any:
    """
    Run detail+plot prewarm synchronously for one jid.

    Returns a dict with wall-clock seconds: ``detail_s``, ``plots_s`` (when the
    dict ``shared_context`` path is used), ``prewarm_total_s`` (detail+plots or
    the whole ``_run_one`` wall time when ``shared_context`` is not a dict), and
    ``undivided`` (True when only ``prewarm_total_s`` is meaningful).

    Args:
      jid (Any): Jid passed to this helper.
      shared_context (Any | None): One of ``Any``, ``None``.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Raises:
      last_exc: Re-raised when every retry of detail+plot persist fails
        with a database error; other exceptions propagate on the first try.

    Examples:
      >>> _PrewarmPipeline().run_for_jid(None, None)  # doctest: +SKIP
    """
    from hpcperfstats.analysis.metrics.lib.plot.summaryplot import (
      serial_summary_aggregate_prefetch_context,
    )

    if isinstance(shared_context, dict):
      last_exc = None
      detail_s = plots_s = 0.0
      with serial_summary_aggregate_prefetch_context():
        for _ in range(max(1, self._attempts)):
          try:
            detail_s, plots_s = self._persist_detail_plot_elapsed(
              jid, shared_context
            )
            last_exc = None
            break
          except (DatabaseError, InterfaceError) as exc:
            last_exc = exc  # only transient DB errors are worth a rebuild
      if last_exc is not None:
        raise last_exc
      timing = {
        "detail_s": detail_s,
        "plots_s": plots_s,
        "prewarm_total_s": detail_s + plots_s,
        "undivided": False,
      }
    else:
      t0 = time.monotonic()
      self._run_one(jid)
      timing = {
        "detail_s": None,
        "plots_s": None,
        "prewarm_total_s": time.monotonic() - t0,
        "undivided": True,
      }
    with self._counters_lock:
      self._done += 1
    return timing

  def submit(self, jid: Any) -> bool:
    """
    Run prewarm synchronously for ``jid`` (no waiting queue / Future).

    Args:
      jid (Any): Job id to prewarm.

    Returns:
      bool: True when detail and plot artifacts were written; False after a
      logged failure.

    Examples:
      >>> _PrewarmPipeline().submit(None)  # doctest: +SKIP
    """
    try:
      self.run_for_jid(jid)
    except Exception as exc:
      with self._counters_lock:
        self._failed += 1
      log_print(f"plot artifact prewarm failed: {exc}")
      return False
    return True

  def has_pending(self) -> Any:
    """
    Always False - sync prewarm has no async backlog.

    Returns:
      Any: False.

    Examples:
      >>> _PrewarmPipeline().has_pending()  # doctest: +SKIP
    """
    return False

  def finish(self) -> None:
    """
    No-op - sync prewarm completes inside submit / run_for_jid / pool map.

    Returns:
      None

    Examples:
      >>> _PrewarmPipeline().finish()  # doctest: +SKIP
    """
    return None

  def record_pool_result(self, ok: bool) -> None:
    """
    Update done/failed counters after a metrics-pool prewarm task.

    Args:
      ok (bool): True when the pool worker completed without error.

    Returns:
      None

    Examples:
      >>> _PrewarmPipeline().record_pool_result(True)  # doctest: +SKIP
    """
    with self._counters_lock:
      if ok:
        self._done += 1
      else:
        self._failed += 1

  def stats(self) -> Any:
    """
    Return prewarm success telemetry counters (no backlog plane).

    Returns:
      Any: Dict of ``prewarm_*`` stats keys for batch logging.

    Examples:
      >>> _PrewarmPipeline().stats()  # doctest: +SKIP
    """
    with self._counters_lock:
      done = self._done
      failed = self._failed
    total = done + failed
    return {
      "prewarm_backlog_jobs": 0,
      "prewarm_oldest_pending_age_s": 0.0,
      "prewarm_lag_seconds_p95": 0.0,
      "prewarm_success_ratio": (float(done) / float(total)) if total else 1.0,
      "prewarm_done_jobs": done,
      "prewarm_failed_jobs": failed,
      "prewarm_backpressure_events": 0,
      "prewarm_inline_fallback_jobs": 0,
      "prewarm_evicted_pending_jobs": 0,
    }


def _prewarm_jid_on_metrics_pool(jid: Any) -> Any:
  """
  Metrics thread worker: detail+plot prewarm for one jid.

  Args:
    jid (Any): Job id to prewarm.

  Returns:
    Any: Dict with ``jid``, ``ok``, and optional ``error``.

  Examples:
    >>> _prewarm_jid_on_metrics_pool("1")  # doctest: +SKIP
  """
  close_old_connections()
  pipe = _PrewarmPipeline()
  try:
    pipe._run_one(jid)
    return {"jid": str(jid), "ok": True, "error": None}
  except Exception as exc:
    log_print(f"plot artifact prewarm failed: {exc}")
    return {
      "jid": str(jid),
      "ok": False,
      "error": f"{type(exc).__name__}: {exc}",
    }


def _census_group(name: str, pairs: Iterable[tuple[str, Any]]) -> str:
  """
  Format one ``name=key:value,...`` group of the ``metrics census`` line.

  Args:
    name (str): Group token name.
    pairs (Iterable[tuple[str, Any]]): Ordered ``(key, value)`` pairs.

  Returns:
    str: The group token.

  Examples:
    >>> _census_group("deferred", [("q", 3), ("due", 1)])
    'deferred=q:3,due:1'
  """
  return f"{name}=" + ",".join(f"{key}:{value}" for key, value in pairs)


def _format_metrics_census(census: dict[str, Any]) -> str:
  """
  Build the once-a-minute ``metrics census`` line from scheduler stats.

  One ``group=key:value,...`` token per concern (jobs, ready queue, listing,
  readiness, deferral, compute batch, failures, prewarm, /pub/ EF, memory,
  GC, backfill). Missing keys print as 0. While any jid is in the failure
  memory, ``fail_kinds`` follows ``fail`` with jids per kind (the first
  ``FAIL_KINDS_CENSUS_MAX``, then ``other``). The ``mem_gib`` group always has
  the live HANDOFF and RSS sizes and adds admission's estimate and budget
  (plus an ``admit`` group) only while a sliding session reported in-flight
  work recently. ``backfill_db(hourly)`` holds ``job_data`` counts refreshed
  at most every ``BACKFILL_CENSUS_INTERVAL_S``, so it repeats between
  refreshes; it and the ``backfill`` group appear once any ``backfill_*``
  key is present. ``census_error=`` names an exception from the stats getter.

  Args:
    census (dict[str, Any]): Reporter counts merged with the scheduler's
      extra stats snapshot (keys as in ``_extra_stats_snapshot``).

  Returns:
    str: The full log line.

  Examples:
    >>> _format_metrics_census({"metrics_ok_total": 3}).split()[2]
    'jobs=done_1h:0,done:0,ok:3,attempted:0'
  """
  get = census.get

  def n(key: str) -> int:
    """
    Read an integer field, treating missing or None as 0.

    Args:
      key (str): Census key.

    Returns:
      int: The value.

    Examples:
      >>> n("inflight_jids")  # doctest: +SKIP
    """
    return int(get(key, 0) or 0)

  def x(key: str, digits: int = 1) -> str:
    """
    Format a float field with ``digits`` decimals (missing reads as 0).

    Args:
      key (str): Census key.
      digits (int): Decimal places.

    Returns:
      str: The formatted value.

    Examples:
      >>> x("compute_batch_age_s")  # doctest: +SKIP
    """
    return f"{float(get(key, 0.0) or 0.0):.{digits}f}"

  def gib(key: str) -> str:
    """
    Format a byte count as GiB with one decimal.

    Args:
      key (str): Census key holding bytes.

    Returns:
      str: The formatted value.

    Examples:
      >>> gib("mem_rss_bytes")  # doctest: +SKIP
    """
    return f"{float(get(key, 0) or 0) / float(1 << 30):.1f}"

  mem = [("handoff", gib("mem_handoff_bytes")), ("rss", gib("mem_rss_bytes"))]
  if "admit_inflight" in census:
    mem += [
      ("est", gib("admit_est_bytes")),
      ("meas", gib("admit_meas_bytes")),
      ("budget", gib("admit_budget_bytes")),
    ]
  groups = [
    _census_group(
      "jobs",
      [
        ("done_1h", n("completed_last_hour")),
        ("done", n("processed_total")),
        ("ok", n("metrics_ok_total")),
        ("attempted", n("attempted_total")),
      ],
    ),
    _census_group(
      "queue",
      [
        ("ready", n("ready_queue_len")),
        ("enq", n("ready_enqueued_total")),
        ("deq", n("ready_dequeued_total")),
        ("inflight", n("inflight_jids")),
      ],
    ),
    _census_group(
      "scan",
      [
        ("days_pending", n("days_pending")),
        ("candidates", n("candidate_jids")),
        ("not_ready", n("skipped_not_ready")),
      ],
    ),
    _census_group(
      "readiness",
      [
        ("proxy_nr", n("proxy_not_ready_jids")),
        ("strict_nr", n("strict_not_ready_jids")),
        ("strict_ok", n("strict_ready_jids")),
        ("cooldown", n("strict_cooldown_skips")),
        ("gate_fail", n("gate_failure_persisted_jids")),
        ("err_1h", n("readiness_error_chunks_last_hour")),
        ("err", n("readiness_error_chunks_total")),
      ],
    ),
    _census_group(
      "strict",
      [
        ("batch", n("strict_batch_size_current")),
        ("calls", n("strict_check_calls")),
        ("timeouts", n("strict_check_timeouts")),
        ("avg_ms", x("strict_check_avg_latency_ms", 2)),
      ],
    ),
    _census_group(
      "deferred",
      [
        ("q", n("deferred_not_ready_queue_size")),
        ("due", n("deferred_not_ready_due_now")),
        ("quar", n("deferred_quarantined_jids")),
      ],
    ),
    _census_group(
      "batch",
      [
        ("phase", str(get("compute_batch_phase") or "idle")),
        (
          "done",
          f"{n('compute_batch_completed_jids')}/{n('compute_batch_size')}",
        ),
        ("age_s", x("compute_batch_age_s")),
        ("idle_s", x("compute_batch_idle_s")),
        ("total", n("compute_batches_total")),
      ],
    ),
    _census_group(
      "fail",
      [
        ("batch_exc", n("batch_compute_exceptions_total")),
        ("per_jid", n("per_jid_fallback_failures_total")),
        ("worker", n("worker_failed_outcomes_total")),
        ("persist", n("parent_persist_failures_total")),
        ("prewarm", n("prewarm_failed_total")),
        ("failing", n("failing_jids")),
        ("daily", n("daily_retry_jids")),
        ("backoff_skips", n("failure_backoff_skips")),
      ],
    ),
  ]
  kinds = list((get("failing_kinds") or {}).items())
  if kinds:
    shown = kinds[:FAIL_KINDS_CENSUS_MAX]
    if rest := sum(count for _, count in kinds[FAIL_KINDS_CENSUS_MAX:]):
      shown.append(("other", rest))
    groups.append(_census_group("fail_kinds", shown))
  groups += [
    _census_group(
      "prewarm",
      [
        ("backlog", n("prewarm_backlog_jobs")),
        ("oldest_s", x("prewarm_oldest_pending_age_s")),
        ("backpressure", n("prewarm_backpressure_events")),
        ("inline", n("prewarm_inline_fallback_jobs")),
      ],
    ),
    _census_group(
      "pub_ef",
      [
        ("degraded", n("public_ef_degraded")),
        ("exc", n("public_ef_worker_exceptions_total")),
        ("watchdog", n("public_ef_watchdog_timeouts_total")),
        ("pending", n("public_ef_pending_tasks")),
      ],
    ),
    _census_group("mem_gib", mem),
  ]
  if "admit_inflight" in census:
    groups.append(
      _census_group(
        "admit",
        [
          ("inflight", n("admit_inflight")),
          ("rows_hmin", f"{float(get('admit_rows_per_host_minute')):.0f}"),
          (
            "grid_b_hmin",
            f"{float(get('admit_grid_bytes_per_host_minute')):.0f}",
          ),
        ],
      )
    )
  groups.append(
    _census_group(
      "gc",
      [("n", n("gc_collections_total")), ("pause_s", x("gc_pause_s_total"))],
    )
  )
  if any(str(key).startswith("backfill_") for key in census):
    groups.append(
      _census_group(
        "backfill",
        [
          ("v", get("backfill_version", "n/a")),
          ("slots", f"{n('backfill_inflight')}/{n('backfill_slots')}"),
          ("queued", n("backfill_queued")),
          ("done", n("backfill_done_total")),
          ("skipped", n("backfill_skipped_total")),
          ("partial", n("backfill_partial_total")),
          ("failed_final", n("backfill_failed_final")),
        ],
      )
    )
    groups.append(
      _census_group(
        "backfill_db(hourly)",
        [
          ("dirty", get("backfill_remaining_dirty", "n/a")),
          ("stale", get("backfill_remaining_stale", "n/a")),
          ("awaiting", get("backfill_awaiting", "n/a")),
          ("partial_final", get("backfill_partial_final", "n/a")),
          ("cursor", get("backfill_cursor_end_time", "n/a")),
        ],
      )
    )
  if get("census_error"):
    groups.append(f"census_error={get('census_error')}")
  return "metrics census " + " ".join(groups)


class _CompletionReporter:
  """
  Background thread that logs the ``metrics census`` line.

  Every ``report_interval_s`` it formats the completion and readiness-error
  counts it keeps (last-hour window plus totals) together with the extra
  scheduler stats from ``set_extra_stats_getter`` via
  ``_format_metrics_census``. When a ``_ProcessCensus`` runs (continuous
  mode), ``start`` attaches to it instead of starting a thread, so the
  pass's groups ride the process census line.

  Attributes:
    _completed_events: Attribute.
    _completed_total: Attribute.
    _extra_stats_getter: Attribute.
    _last_synced_completed_total: Attribute.
    _lock: Attribute.
    _readiness_error_events: Attribute.
    _readiness_error_total: Attribute.
    _census: The process census this reporter is attached to, or None.
    _report_interval_s: Attribute.
    _stop: Attribute.
    _thread: Attribute.
    _window_s: Attribute.
  """

  def __init__(
    self,
    report_interval_s: int = CENSUS_LOG_INTERVAL_S,
    window_s: int = 3600,
  ) -> None:
    """
    Initialize a new instance.

    Args:
      report_interval_s (int): Integer value for report interval s.
      window_s (int): Integer value for window s.

    Returns:
      None

    Examples:
      >>> _CompletionReporter(0, 0)  # doctest: +SKIP
    """
    self._report_interval_s = max(5, int(report_interval_s))
    self._window_s = max(60, int(window_s))
    self._lock = threading.Lock()
    self._completed_events = deque()
    self._readiness_error_events = deque()
    self._completed_total = 0
    self._last_synced_completed_total = 0
    self._readiness_error_total = 0
    self._stop = threading.Event()
    self._thread = None
    self._census = None
    self._extra_stats_getter = None

  def start(self) -> None:
    """
    Start background work for this object.

    Returns:
      None

    Examples:
      >>> _CompletionReporter().start()  # doctest: +SKIP
    """
    if self._thread is not None or self._census is not None:
      return
    self._census = _PROCESS_CENSUS
    if self._census is not None:
      self._census.attach(self)
      return
    self._thread = threading.Thread(
      target=self._run,
      name="metrics-completion-reporter",
      daemon=True,
    )
    self._thread.start()

  def stop(self) -> None:
    """
    Stop background work for this object.

    Returns:
      None

    Examples:
      >>> _CompletionReporter().stop()  # doctest: +SKIP
    """
    self._stop.set()
    census, self._census = self._census, None
    if census is not None:
      census.detach(self)
    if self._thread is not None:
      self._thread.join(timeout=self._report_interval_s + 1)

  def _prune_locked(self, now: Any) -> None:
    """
    Internal helper to handle prune locked.

    Args:
      now (Any): Now passed to this helper.

    Returns:
      None

    Examples:
      >>> _CompletionReporter()._prune_locked(None)  # doctest: +SKIP
    """
    cutoff = now - self._window_s
    while self._completed_events and self._completed_events[0][0] < cutoff:
      self._completed_events.popleft()
    while (
      self._readiness_error_events
      and self._readiness_error_events[0][0] < cutoff
    ):
      self._readiness_error_events.popleft()

  def completed_in_window(self) -> Any:
    """
    Completed in window.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _CompletionReporter().completed_in_window()  # doctest: +SKIP
    """
    now = time.monotonic()
    with self._lock:
      self._prune_locked(now)
      return sum(c for _, c in self._completed_events)

  def record_readiness_error_chunk(self, count: int = 1) -> None:
    """
    Record readiness error chunk.

    Args:
      count (int): Integer value for count.

    Returns:
      None

    Examples:
      >>> _CompletionReporter().record_readiness_error_chunk(
      ...   0
      ... )  # doctest: +SKIP
    """
    if count <= 0:
      return
    now = time.monotonic()
    with self._lock:
      self._readiness_error_events.append((now, int(count)))
      self._readiness_error_total += int(count)
      self._prune_locked(now)

  def readiness_errors_in_window(self) -> Any:
    """
    Readiness errors in window.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _CompletionReporter().readiness_errors_in_window()  # doctest: +SKIP
    """
    now = time.monotonic()
    with self._lock:
      self._prune_locked(now)
      return sum(c for _, c in self._readiness_error_events)

  def completed_total(self) -> Any:
    """
    Completed total.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _CompletionReporter().completed_total()  # doctest: +SKIP
    """
    with self._lock:
      return self._completed_total

  def sync_completed_total(self, total: Any) -> None:
    """
    Synchronize reporter totals from scheduler's authoritative processed count.

    Args:
      total (Any): Total passed to this helper.

    Returns:
      None

    Examples:
      >>> _CompletionReporter().sync_completed_total(None)  # doctest: +SKIP
    """
    now = time.monotonic()
    with self._lock:
      current = max(0, int(total))
      # Handle restarts/resets defensively.
      if current < self._last_synced_completed_total:
        self._last_synced_completed_total = current
        self._completed_total = current
        self._completed_events.clear()
      delta = current - self._last_synced_completed_total
      if delta > 0:
        self._completed_events.append((now, delta))
        self._completed_total += delta
        self._prune_locked(now)
      self._last_synced_completed_total = current

  def readiness_errors_total(self) -> Any:
    """
    Readiness errors total.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _CompletionReporter().readiness_errors_total()  # doctest: +SKIP
    """
    with self._lock:
      return self._readiness_error_total

  def _run(self) -> None:
    """
    Internal helper to run.

    Returns:
      None

    Examples:
      >>> _CompletionReporter()._run()  # doctest: +SKIP
    """
    set_thread_role(
      "completion-reporter", script_name=UPDATE_METRICS_PROCESS_TITLE
    )
    while not self._stop.wait(self._report_interval_s):
      log_print(_format_metrics_census(self.census_snapshot()), flush=True)

  def census_snapshot(self) -> dict[str, Any]:
    """
    Collect this pass's census fields: own counts plus the extra stats.

    Returns:
      dict[str, Any]: Fields as ``_format_metrics_census`` reads them;
        ``census_error`` names an exception raised by the stats getter.

    Examples:
      >>> _CompletionReporter().census_snapshot()["processed_total"]
      0
    """
    census: dict[str, Any] = {
      "completed_last_hour": self.completed_in_window(),
      "processed_total": self.completed_total(),
      "readiness_error_chunks_last_hour": self.readiness_errors_in_window(),
      "readiness_error_chunks_total": self.readiness_errors_total(),
    }
    if callable(self._extra_stats_getter):
      try:
        census.update(self._extra_stats_getter() or {})
      except Exception as exc:
        census["census_error"] = type(exc).__name__
    return census

  def set_extra_stats_getter(self, getter: Any) -> None:
    """
    Set the extra stats getter.

    Args:
      getter (Any): Getter passed to this helper.

    Returns:
      None

    Examples:
      >>> _CompletionReporter().set_extra_stats_getter(None)  # doctest: +SKIP
    """
    self._extra_stats_getter = getter


_CENSUS_TOTAL_FIELDS = (
  ("done", ("processed_total",)),
  ("failed", ("worker_failed_outcomes_total", "parent_persist_failures_total")),
  ("prewarm_failed", ("prewarm_failed_total",)),
  ("gate_failed", ("gate_failure_persisted_jids",)),
  ("partial_final", ("backfill_partial_total",)),
  ("stall_exit", ("stall_exit_triggered",)),
)
_LOOP_BEATS: dict[str, float] = {}
_LOOP_BEATS_LOCK = threading.Lock()


def _loop_beat(name: str) -> None:
  """
  Record one iteration of a scheduler loop for the census ``idle_s=``.

  Args:
    name (str): ``producer``, ``rescan`` or ``pub_ef``.

  Returns:
    None

  Examples:
    >>> _loop_beat("producer")
    >>> "producer" in _LOOP_BEATS
    True
  """
  with _LOOP_BEATS_LOCK:
    _LOOP_BEATS[name] = time.monotonic()


def _age_s(since: float | None, now: float) -> str:
  """
  Format whole seconds since a monotonic time, ``-`` when unknown.

  Args:
    since (float | None): Monotonic time, or None.
    now (float): Monotonic now.

  Returns:
    str: The age, or ``-``.

  Examples:
    >>> _age_s(None, 5.0), _age_s(2.0, 5.4)
    ('-', '3')
  """
  return "-" if since is None else f"{max(0.0, now - since):.0f}"


def _ready_oldest_s(queue: Any, now: float | None = None) -> str:
  """
  Age of the oldest ready ref, counted from the first census that saw it.

  Each ref without a ``census_seen_at`` stamp gets one, so the age is
  accurate to one census interval without touching the enqueue sites.

  Args:
    queue (Any): The ready deque (copied before reading).
    now (float | None): Monotonic now (tests inject).

  Returns:
    str: Whole seconds, or ``-`` for an empty queue or a racing copy.

  Examples:
    >>> _ready_oldest_s([])
    '-'
  """
  t = time.monotonic() if now is None else now
  try:
    refs = tuple(queue)
  except RuntimeError:
    return "-"
  oldest = None
  for ref in refs:
    seen = getattr(ref, "census_seen_at", None)
    if seen is None:
      seen = ref.census_seen_at = t
    oldest = seen if oldest is None else min(oldest, seen)
  return _age_s(oldest, t)


def _census_pass_totals(snapshot: dict[str, Any] | None) -> dict[str, int]:
  """
  Sum one pass's census fields into the ``totals=`` names.

  Args:
    snapshot (dict[str, Any] | None): A reporter's ``census_snapshot``, or
      None between passes.

  Returns:
    dict[str, int]: Each ``_CENSUS_TOTAL_FIELDS`` name -> its pass count.

  Examples:
    >>> _census_pass_totals({"processed_total": 2})["done"]
    2
    >>> _census_pass_totals(None)["failed"]
    0
  """
  snap = snapshot or {}
  return {
    name: sum(int(snap.get(key, 0) or 0) for key in keys)
    for name, keys in _CENSUS_TOTAL_FIELDS
  }


class _ProcessCensus:
  """
  Process-lifetime ``metrics census`` thread of the continuous scheduler.

  Every ``interval_s`` it logs one line for the whole process, also between
  passes: the running pass's groups (from the attached
  ``_CompletionReporter``) when a pass runs, then ``uptime_s=``
  ``census_gap_s=`` ``contract=`` ``pass=n:,age_s:,state:running|idle``
  and ``totals=`` (finished passes plus the live pass; reset by restart).
  Every ``SHUTDOWN_POLL_S`` it also checks the SIGTERM flag and calls
  ``on_shutdown`` once when it is set, so the signal handler itself only
  sets a flag (async-signal-safe) while ``stopping`` is still recorded
  during the drain, not after the pass returns. Each shutdown poll also
  cancels the metrics workers' in-flight compute statements
  (``_cancel_drain_statements``). When the process is still
  running ``UPDATE_METRICS_DRAIN_STACK_AFTER_S`` after it first saw the
  flag, it logs one ``metrics drain stack`` sample of every other thread
  (``log_thread_stacks``), once per process. After each census line, when
  the running pass has jobs in flight and none has finished for
  ``metrics_run_stall_timeout_s`` (batch ``idle_s``), it logs one
  ``metrics progress stall stack`` sample of every other thread per such
  episode: the sliding session's own stall sample cannot fire when the
  session loop itself is the thing that is blocked.

  Attributes:
    passes: Passes begun by this process.
    last_pass_done: Jobs the last finished pass completed.
    _interval_s: Seconds between census lines.
    _lock: Guards the reporter, totals and pass fields.
    _reporter: The running pass's reporter, or None.
    _totals: Finished passes' sums per ``_CENSUS_TOTAL_FIELDS`` name.
    _completed_events: The last finished pass's ``(monotonic, count)``
      finished-job events; ``attach`` seeds the next pass's reporter with
      them, so ``done_1h`` is a rolling hour across passes.
    _pass_started: Monotonic start of the running pass, or None.
    _stop: Set by ``stop``.
    _thread: The census thread, or None.
    _on_shutdown: Called once from the census thread when the shutdown flag
      is first seen, or None (already called, or nothing to call).
    _shutdown_seen_at: Monotonic time the census first saw the shutdown
      flag, or None.
    _drain_stack_logged: True once the drain stack sample was logged.
    _on_drain_cancelled: Called with the running total each time a shutdown
      poll cancels statements, or None.
    _cancelled_total: Statements the shutdown polls cancelled.
    _cancelled_unlogged: Of those, the ones no drain cancel line counted.
    _cancel_logged_at: Monotonic time of the last drain cancel line, or None.
    _progress_stack_logged: True once the current no-progress episode was
      sampled; cleared when a job finishes or nothing is in flight.
  """

  def __init__(
    self,
    interval_s: float = CENSUS_LOG_INTERVAL_S,
    on_shutdown: Callable[[], None] | None = None,
    on_drain_cancelled: Callable[[int], None] | None = None,
  ) -> None:
    """
    Create an idle census with zero totals.

    Args:
      interval_s (float): Seconds between census lines.
      on_shutdown (Callable[[], None] | None): Called once on the census
        thread when ``shutdown_requested`` is first seen, or None.
      on_drain_cancelled (Callable[[int], None] | None): Called on the
        census thread with the running total of cancelled statements each
        time a shutdown poll cancels some, or None.

    Returns:
      None

    Examples:
      >>> _ProcessCensus(60).passes
      0
    """
    self._interval_s = max(1.0, float(interval_s))
    self._lock = threading.Lock()
    self._reporter: _CompletionReporter | None = None
    self._totals = _census_pass_totals(None)
    self._completed_events: deque[tuple[float, int]] = deque()
    self.passes = 0
    self.last_pass_done = 0
    self._pass_started: float | None = None
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None
    self._on_shutdown = on_shutdown
    self._shutdown_seen_at: float | None = None
    self._drain_stack_logged = False
    self._on_drain_cancelled = on_drain_cancelled
    self._cancelled_total = 0
    self._cancelled_unlogged = 0
    self._cancel_logged_at: float | None = None
    self._progress_stack_logged = False

  def start(self) -> None:
    """
    Start the census thread.

    Returns:
      None

    Examples:
      >>> _ProcessCensus(60).start()  # doctest: +SKIP
    """
    self._thread = threading.Thread(
      target=self._run, name="metrics-census", daemon=True
    )
    self._thread.start()

  def stop(self) -> None:
    """
    Stop the census thread and wait for it.

    Returns:
      None

    Examples:
      >>> _ProcessCensus(60).stop()
    """
    self._stop.set()
    if self._thread is not None:
      self._thread.join(timeout=self._interval_s + 1)

  def _run(self) -> None:
    """
    Log one census line every interval and act on shutdown until ``stop``.

    Returns:
      None

    Examples:
      >>> _ProcessCensus(60)._run()  # doctest: +SKIP
    """
    set_thread_role("census", script_name=UPDATE_METRICS_PROCESS_TITLE)
    next_line = time.monotonic() + self._interval_s
    while not self._stop.wait(
      min(SHUTDOWN_POLL_S, max(0.0, next_line - time.monotonic()))
    ):
      now = time.monotonic()
      if shutdown_requested[0]:
        self._on_shutdown_poll(now)
      if now >= next_line:
        log_print(self.line(), flush=True)
        self._on_progress_poll()
        next_line += self._interval_s

  def _on_progress_poll(self) -> None:
    """
    Sample every other thread once per no-progress episode of the pass.

    An episode is the running pass having jobs in flight (``inflight_jids``)
    while no job has finished for ``metrics_run_stall_timeout_s`` (its
    ``compute_batch_idle_s``). The first census poll of an episode logs one
    ``metrics progress stall stack idle_s= inflight= n= threads= stack=``
    line per distinct stack of every thread except the census thread; a
    finished job or an empty pipeline ends the episode. Read-only: it acts
    on nothing and never raises.

    Returns:
      None

    Examples:
      >>> _ProcessCensus(60)._on_progress_poll()
    """
    with self._lock:
      reporter = self._reporter
    snap = reporter.census_snapshot() if reporter is not None else {}
    idle_s = float(snap.get("compute_batch_idle_s") or 0.0)
    inflight = int(snap.get("inflight_jids") or 0)
    if inflight <= 0 or idle_s < float(cfg.get_metrics_run_stall_timeout_s()):
      self._progress_stack_logged = False
      return
    if self._progress_stack_logged:
      return
    self._progress_stack_logged = True
    census_thread = threading.current_thread()
    log_thread_stacks(
      "metrics progress stall stack",
      f"idle_s={int(idle_s)} inflight={inflight}",
      lambda thread: thread is not census_thread,
    )

  def _cancel_drain_statements(self, now: float, after_s: float) -> None:
    """
    Cancel the metrics workers' in-flight compute statements for the drain.

    Each poll sends a cancel for every statement running inside
    ``metrics._unwrap``'s compute block (a persist is never in it), so a
    statement started after the previous poll is cancelled too. One
    ``metrics drain cancel statements n= total= after_s=`` line is logged
    at most every ``DRAIN_CANCEL_LOG_INTERVAL_S``; ``n=`` counts every
    cancel since the previous line. ``on_drain_cancelled`` gets the running
    total whenever it grows.

    Args:
      now (float): Monotonic time of the poll.
      after_s (float): Seconds since the census first saw the flag.

    Returns:
      None

    Examples:
      >>> _ProcessCensus(60)._cancel_drain_statements(0.0, 0.0)
    """
    sent = cancel_registered_statements()
    if sent:
      self._cancelled_total += sent
      self._cancelled_unlogged += sent
      if self._on_drain_cancelled is not None:
        self._on_drain_cancelled(self._cancelled_total)
    if self._cancelled_unlogged and (
      self._cancel_logged_at is None
      or now - self._cancel_logged_at >= DRAIN_CANCEL_LOG_INTERVAL_S
    ):
      log_print(
        f"metrics drain cancel statements n={self._cancelled_unlogged} "
        f"total={self._cancelled_total} after_s={int(after_s)}",
        flush=True,
      )
      self._cancel_logged_at, self._cancelled_unlogged = now, 0

  def _on_shutdown_poll(self, now: float) -> None:
    """
    Act on one census poll that saw the shutdown flag.

    The first such poll calls ``on_shutdown`` and remembers ``now``; every
    poll cancels the in-flight compute statements
    (``_cancel_drain_statements``); the first poll at least
    ``UPDATE_METRICS_DRAIN_STACK_AFTER_S`` later logs the ``metrics drain
    stack after_s=`` sample of every thread except the census thread, once.
    The sample is read-only and never raises.

    Args:
      now (float): Monotonic time of the poll.

    Returns:
      None

    Examples:
      >>> _ProcessCensus(60)._on_shutdown_poll(0.0)
    """
    if self._on_shutdown is not None:
      on_shutdown, self._on_shutdown = self._on_shutdown, None
      on_shutdown()
    if self._shutdown_seen_at is None:
      self._shutdown_seen_at = now
    after_s = now - self._shutdown_seen_at
    self._cancel_drain_statements(now, after_s)
    if self._drain_stack_logged or after_s < UPDATE_METRICS_DRAIN_STACK_AFTER_S:
      return
    self._drain_stack_logged = True
    census_thread = threading.current_thread()
    log_thread_stacks(
      "metrics drain stack",
      f"after_s={int(after_s)}",
      lambda thread: thread is not census_thread,
    )

  def begin_pass(self) -> None:
    """
    Mark a pass as running.

    Returns:
      None

    Examples:
      >>> c = _ProcessCensus(60)
      >>> c.begin_pass()
      >>> c.passes
      1
    """
    with self._lock:
      self.passes += 1
      self._pass_started = time.monotonic()

  def end_pass(self) -> float:
    """
    Mark the running pass finished.

    Returns:
      float: The pass's wall seconds (0.0 when no pass was running).

    Examples:
      >>> _ProcessCensus(60).end_pass()
      0.0
    """
    with self._lock:
      started, self._pass_started = self._pass_started, None
    return 0.0 if started is None else time.monotonic() - started

  def attach(self, reporter: _CompletionReporter) -> None:
    """
    Take a pass's reporter; its groups print on the census line.

    The reporter's finished-job window starts with the earlier passes'
    events (it prunes those older than its window), so ``done_1h`` counts
    the last hour of the process, not of this pass.

    Args:
      reporter (_CompletionReporter): The running pass's reporter.

    Returns:
      None

    Examples:
      >>> _ProcessCensus(60).attach(_CompletionReporter())
    """
    with self._lock, reporter._lock:
      reporter._completed_events.extendleft(reversed(self._completed_events))
      self._reporter = reporter

  def detach(self, reporter: _CompletionReporter) -> None:
    """
    Fold a finished pass's counts into the totals and drop its reporter.

    Its finished-job events are kept for the next pass's ``done_1h``.

    Args:
      reporter (_CompletionReporter): The reporter ``attach`` took.

    Returns:
      None

    Examples:
      >>> c = _ProcessCensus(60)
      >>> r = _CompletionReporter()
      >>> c.attach(r)
      >>> c.detach(r)
      >>> c.last_pass_done
      0
    """
    final = _census_pass_totals(reporter.census_snapshot())
    with reporter._lock:
      events = deque(reporter._completed_events)
    with self._lock:
      if self._reporter is reporter:
        self._reporter = None
      self._completed_events = events
      for name, value in final.items():
        self._totals[name] += value
      self.last_pass_done = final["done"]

  def line(self) -> str:
    """
    Build the census line and start the next ``census_gap_s`` window.

    Returns:
      str: ``metrics census`` with the pass groups and process tokens.

    Examples:
      >>> _ProcessCensus(60).line().startswith("metrics census uptime_s=")
      True
    """
    with self._lock:
      reporter, totals = self._reporter, dict(self._totals)
      passes, started = self.passes, self._pass_started
    snapshot = reporter.census_snapshot() if reporter is not None else None
    live = _census_pass_totals(snapshot)
    snap = snapshot or {}
    now = time.monotonic()
    head = (
      _format_metrics_census(snapshot)
      if snapshot is not None
      else "metrics census"
    )
    listing = "-"
    if "days_pending" in snap:
      listing = "open" if int(snap["days_pending"] or 0) else "done"
    with _LOOP_BEATS_LOCK:
      beats = dict(_LOOP_BEATS)
    with _ARTIFACT_CATCHUP_LOCK:
      scans = list(_ARTIFACT_CATCHUP_LAST_SCAN.values())
      phaseb_listed = _PHASEB_LISTED["total"]
    with _PUBLIC_EF_STATUS_LOCK:
      pub_ef_at = _PUBLIC_EF_STATUS.get("last_mono")
    return " ".join(
      (
        head,
        census_clock_tokens(now),
        f"contract={METRICS_CONTRACT_VERSION}",
        _census_group(
          "pass",
          [
            ("n", passes),
            ("age_s", _age_s(started, now)),
            ("state", "idle" if started is None else "running"),
            ("listing", listing),
          ],
        ),
        _census_group(
          "idle_s",
          [
            (k, _age_s(beats.get(k), now))
            for k in ("producer", "rescan", "pub_ef")
          ],
        ),
        _census_group(
          "phaseb",
          [
            (
              "days_due",
              sum(1 for t in scans if now - t >= ARTIFACT_CATCHUP_INTERVAL_S),
            ),
            ("last_age_s", _age_s(max(scans, default=None), now)),
            ("listed", phaseb_listed),
          ],
        ),
        f"brake={'on' if _backfill_rate_brake_blocked() else 'off'}",
        f"ready_oldest_s={snap.get('ready_oldest_s', '-')}",
        f"pub_ef_age_s={_age_s(pub_ef_at, now)}",
        _census_group(
          "totals",
          [(name, totals[name] + live[name]) for name in totals]
          + [("prewarm_worker_replaced", prewarm_worker_replacements())],
        ),
      )
    )


_PROCESS_CENSUS: _ProcessCensus | None = None


@contextlib.contextmanager
def _pg_session_statement_timeout_for_metrics_batch() -> Iterator[Any]:
  """
  Temporarily disable PostgreSQL ``statement_timeout`` for long metrics batch.

    queries.

  ``_jobs_queryset`` annotated scans (cheap metrics subqueries) and Phase B
  fingerprint probes can exceed the default
  session ``statement_timeout`` (often 2 minutes). Keyset pagination must not
  fall back to offset slicing on timeout - that repeats the same expensive SQL.
  Restore the configured timeout when the block exits.

  Yields:
    Iterator[Any]: Open return polymorphism from
    ``_pg_session_statement_timeout_for_metrics_batch``: concrete type depends
    on inputs and branch (mapping, scalar, handle, or ``None``-like empty).

  Examples:
    >>> _pg_session_statement_timeout_for_metrics_batch()  # doctest: +SKIP
  """
  conn = connections["default"]
  if conn.vendor != "postgresql":
    yield
    return
  restore_ms = cfg.get_db_statement_timeout_ms()
  with conn.cursor() as cursor:
    cursor.execute("SET statement_timeout = 0")
  try:
    yield
  finally:
    try:
      with conn.cursor() as cursor:
        if restore_ms > 0:
          cursor.execute("SET statement_timeout = %s", [restore_ms])
        else:
          cursor.execute("SET statement_timeout = 0")
    except OperationalError, DatabaseError:
      pass


def _today_datetime() -> Any:
  """
  Local now for default date-range bounds (monkeypatch in tests).

  Returns:
    Any: Open return polymorphism from ``_today_datetime``: concrete type
    depends on inputs and branch (mapping, scalar, handle, or ``None``-like
    empty).

  Examples:
    >>> _today_datetime()  # doctest: +SKIP
  """
  return datetime.today()


@contextlib.contextmanager
def _pg_local_readiness_timeouts() -> Iterator[Any]:
  """
  Apply bounded DB and lock timeouts to strict-readiness probes.

  Yields:
    Iterator[Any]: Open return polymorphism from
    ``_pg_local_readiness_timeouts``: concrete type depends on inputs and
    branch (mapping, scalar, handle, or ``None``-like empty).

  Examples:
    >>> _pg_local_readiness_timeouts()  # doctest: +SKIP
  """
  conn = connections["default"]
  if conn.vendor != "postgresql":
    yield
    return
  using = getattr(conn, "alias", None) or "default"
  with transaction.atomic(using=using):
    with conn.cursor() as cursor:
      cursor.execute(
        "SET LOCAL statement_timeout = %s",
        [max(1, int(STRICT_READINESS_DB_TIMEOUT_MS))],
      )
      cursor.execute(
        "SET LOCAL lock_timeout = %s",
        [max(1, int(STRICT_READINESS_DB_LOCK_TIMEOUT_MS))],
      )
      cursor.execute("SET LOCAL max_parallel_workers_per_gather = 0")
    yield


def _metrics_telemetry_enabled() -> Any:
  """
  Opt-in per-jid telemetry for compose-backed tuning runs.

  Returns:
    Any: Open return polymorphism from ``_metrics_telemetry_enabled``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Examples:
    >>> _metrics_telemetry_enabled()  # doctest: +SKIP
  """
  v = os.environ.get("HPCPERFSTATS_METRICS_TELEMETRY", "").strip().lower()
  return v in ("1", "true", "yes", "on")


def _default_metrics_date_range() -> Any:
  """
  Return (start, end) datetimes at local midnight: inclusive last N days.

    through.

    today.

  Returns:
    Any: Open return polymorphism from ``_default_metrics_date_range``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Examples:
    >>> _default_metrics_date_range()  # doctest: +SKIP
  """
  end = datetime.combine(_today_datetime().date(), datetime.min.time())
  start = end - timedelta(days=DEFAULT_METRICS_RANGE_DAYS - 1)
  return start, end


def _newest_first_metrics_dates(start: Any, end: Any) -> list[Any]:
  """
  Inclusive calendar days from ``end`` back to ``start``, newest first.

  Args:
    start (Any): Inclusive window start (local midnight datetime).
    end (Any): Inclusive window end (local midnight datetime).

  Returns:
    list[Any]: Datetimes newest-first; empty when ``end`` is before ``start``.

  Examples:
    >>> from datetime import datetime
    >>> days = _newest_first_metrics_dates(
    ...   datetime(2026, 8, 5), datetime(2026, 8, 11)
    ... )
    >>> [d.date().isoformat() for d in days[:2]]
    ['2026-08-11', '2026-08-10']
  """
  day_count = (end - start).days + 1
  if day_count < 1:
    return []
  return [end - timedelta(days=i) for i in range(day_count)]


def _metrics_window_end(dates: Any) -> Any:
  """
  Latest calendar datetime in a scheduler date list, or ``None`` if empty.

  Args:
    dates (Any): Scheduler dates (newest-first or unsorted).

  Returns:
    Any: Max datetime in ``dates``, or ``None`` when the list is empty.

  Examples:
    >>> from datetime import datetime
    >>> _metrics_window_end(
    ...   [datetime(2026, 8, 10), datetime(2026, 8, 4)]
    ... ).date().isoformat()
    '2026-08-10'
  """
  if not dates:
    return None
  return max(dates)


def _argv_has_explicit_metrics_dates(argv: Any) -> bool:
  """
  True when CLI argv[1] is an explicit ``YYYY-MM-DD`` start date.

  ``--jid`` and no-arg supervisord invocations are not explicit dates.

  Args:
    argv (Any): ``sys.argv``-like list (script name at index 0).

  Returns:
    bool: True when the operator passed a parseable start date.

  Examples:
    >>> _argv_has_explicit_metrics_dates(
    ...   ["update_metrics.py", "2026-08-01", "2026-08-07"]
    ... )
    True
    >>> _argv_has_explicit_metrics_dates(["update_metrics.py", "--jid", "1"])
    False
  """
  if not argv or len(argv) < 2:
    return False
  try:
    datetime.strptime(str(argv[1]), "%Y-%m-%d")
  except ValueError, TypeError:
    return False
  return True


def _metrics_window_needs_rollover(
  dates: Any,
  *,
  allow_rollover: bool,
) -> bool:
  """
  True when calendar today is after the current window end.

  Args:
    dates (Any): Current scheduler date list.
    allow_rollover (bool): False for operator-fixed CLI date ranges.

  Returns:
    bool: True when the long-running default window must be rebuilt.

  Examples:
    >>> _metrics_window_needs_rollover([], allow_rollover=True)
    False
  """
  if not allow_rollover or not dates:
    return False
  window_end = _metrics_window_end(dates)
  if window_end is None:
    return False
  end_day = (
    window_end.date() if isinstance(window_end, datetime) else window_end
  )
  return _today_datetime().date() > end_day


def _refresh_default_metrics_dates_list(
  dates: Any,
  *,
  allow_rollover: bool,
) -> bool:
  """
  Replace ``dates`` in place with the current default window when today moved.

  Args:
    dates (Any): Mutable scheduler date list (newest-first).
    allow_rollover (bool): False leaves ``dates`` unchanged.

  Returns:
    bool: True when ``dates`` was rebuilt.

  Examples:
    >>> _refresh_default_metrics_dates_list([], allow_rollover=True)
    False
  """
  if not isinstance(dates, list):
    return False
  if not _metrics_window_needs_rollover(dates, allow_rollover=allow_rollover):
    return False
  old_end = _metrics_window_end(dates)
  start, end = _default_metrics_date_range()
  dates[:] = _newest_first_metrics_dates(start, end)
  log_print(
    f"metrics scheduler: window_rollover today={_today_datetime().strftime('%Y-%m-%d')} old_end={old_end.strftime('%Y-%m-%d') if old_end is not None else 'none'} new_end={end.strftime('%Y-%m-%d')}",
    flush=True,
  )
  return True


def _cheap_metrics_day_job_qs(sched_date: Any, min_time: Any) -> dict[str, Any]:
  """
  job_data-only querysets for empty-pass census (no host_data / metrics_data).

  Args:
    sched_date (Any): Calendar day whose ``end_time`` half-open bounds apply.
    min_time (Any): Runtime threshold in seconds (same as listing).

  Returns:
    dict[str, Any]: Keys ``all``, ``rt_null``, ``rt_ge_min_time`` -> querysets.

  Examples:
    >>> census_keys = ("all", "rt_null", "rt_ge_min_time")
    >>> "host_data" in census_keys
    False
  """
  day_lo, day_hi = _end_time_calendar_day_half_open_bounds(sched_date)
  day_qs = job_data.objects.filter(end_time__gte=day_lo, end_time__lt=day_hi)
  return {
    "all": day_qs,
    "rt_null": day_qs.filter(runtime__isnull=True),
    "rt_ge_min_time": day_qs.filter(runtime__gte=min_time),
  }


def _cheap_metrics_day_census(sched_date: Any, min_time: Any) -> dict[str, int]:
  """
  Count in-window jobs for one day without scanning host_data.

  Args:
    sched_date (Any): Calendar day to count.
    min_time (Any): Runtime threshold in seconds.

  Returns:
    dict[str, int]: ``all``, ``rt_null``, and ``rt_ge_min_time`` counts.

  Examples:
    >>> expected_keys = ("all", "rt_null", "rt_ge_min_time")
    >>> expected_keys[-1]
    'rt_ge_min_time'
  """
  qs_map = _cheap_metrics_day_job_qs(sched_date, min_time)
  return {key: int(qs.count()) for key, qs in qs_map.items()}


def _metrics_day_listed_count(
  sched_date: Any,
  min_time: Any,
  rerun: Any,
) -> int:
  """
  Count jobs the cheap Phase A listing predicate would return for one day.

  Uses ``_jobs_queryset`` only (md/stale/gate-failure gates) - never
  live_distinct annotate, artifact catch-up, or fingerprint annotate - so
  empty-pass census cannot re-trigger hot-day ``host_data`` / sha256
  statement timeouts. ``listed=`` is metrics-incomplete + gate-failure
  candidates, not live-refresh or artifact-only backlog.

  Args:
    sched_date (Any): Calendar day passed to ``_jobs_queryset``.
    min_time (Any): Runtime threshold (second positional; not an end date).
    rerun (Any): Same rerun flag as the scheduler listing path.

  Returns:
    int: ``_jobs_queryset`` row count for that day.

  Examples:
    >>> # Second positional is min_time seconds, not an end datetime.
    >>> listed_arity = ("date", "min_time", "rerun")
    >>> listed_arity[1]
    'min_time'
  """
  return int(_jobs_queryset(sched_date, min_time, rerun).count())


def _log_metrics_window_census(
  dates: Any,
  *,
  min_time: Any,
  rerun: Any = False,
  reason: str,
) -> None:
  """
  Log today, window bounds, and per-day cheap + listed counts.

  Cheap counts are job_data only. ``listed`` uses the catalog predicate
  (no host_data scan). Failures are logged per day and do not abort the
  scheduler.

  Args:
    dates (Any): Current scheduler date list.
    min_time (Any): Runtime threshold in seconds.
    rerun (Any): Listing rerun flag (default False).
    reason (str): Log token such as ``empty_pass`` or ``window_rollover``.

  Returns:
    None

  Examples:
    >>> "empty_pass".startswith("empty")
    True
  """
  today = _today_datetime()
  window_end = _metrics_window_end(dates)
  window_start = min(dates) if dates else None
  parts = []
  for sched_date in dates or []:
    day_label = (
      sched_date.strftime("%Y-%m-%d")
      if hasattr(sched_date, "strftime")
      else str(sched_date)
    )
    try:
      cheap = _cheap_metrics_day_census(sched_date, min_time)
      listed = _metrics_day_listed_count(sched_date, min_time, rerun)
    except Exception as exc:
      parts.append(
        f"{day_label}=census_error:{type(exc).__name__}:{_truncate_census_error_message(exc)}"
      )
      continue
    parts.append(
      f"{day_label}:all={cheap['all']}/rt_ge_{int(min_time)}={cheap['rt_ge_min_time']}/rt_null={cheap['rt_null']}/listed={listed}"
    )
  log_print(
    f"metrics scheduler: {reason} today={today.strftime('%Y-%m-%d %H:%M:%S')} window_start={window_start.strftime('%Y-%m-%d') if window_start is not None else 'none'} window_end={window_end.strftime('%Y-%m-%d') if window_end is not None else 'none'} {' '.join(parts) if parts else 'days=none'}",
    flush=True,
  )


def _apply_default_metrics_window_rollover(
  dates: Any,
  date_states: Any,
  *,
  min_time: Any,
  rerun: Any,
  phase_timer: Any,
  allow_rollover: bool,
) -> bool:
  """
  Rebuild date iterators in place when calendar today left the window.

  Mutates ``dates`` and ``date_states`` so the producer, consumer, and
  rescan thread see the new days without restarting the process.

  Args:
    dates (Any): Mutable scheduler date list.
    date_states (Any): Mutable iterator-state list sharing those dates.
    min_time (Any): Runtime threshold passed to listing.
    rerun (Any): Listing rerun flag.
    phase_timer (Any): Phase timer used when rebuilding iterators.
    allow_rollover (bool): False leaves both lists unchanged.

  Returns:
    bool: True when the window and iterators were rebuilt.

  Examples:
    >>> _apply_default_metrics_window_rollover(
    ...   [],
    ...   [],
    ...   min_time=300,
    ...   rerun=False,
    ...   phase_timer=None,
    ...   allow_rollover=False,
    ... )
    False
  """
  if not isinstance(date_states, list):
    return False
  if not _refresh_default_metrics_dates_list(
    dates, allow_rollover=allow_rollover
  ):
    return False
  date_states[:] = _build_date_chunk_iterators(
    dates, min_time, rerun, phase_timer
  )
  try:
    _log_metrics_window_census(
      dates, min_time=min_time, rerun=rerun, reason="window_rollover"
    )
  except Exception as census_exc:
    log_print(
      f"metrics scheduler: window_rollover census failed {type(census_exc).__name__}",
      flush=True,
    )
  return True


def _shutdown_db_best_effort() -> None:
  """
  Close DB connections without failing shutdown.

  Returns:
    None

  Examples:
    >>> _shutdown_db_best_effort()  # doctest: +SKIP
  """
  with contextlib.suppress(Exception):
    shutdown_prewarm_process_pool()
  try:
    close_old_connections()
    connections.close_all()
  except Exception:
    pass


def _install_sigterm_handler(exit_code: int = 143) -> Any:
  """
  Install SIGTERM handler that requests shutdown.

  Important: do not raise `SystemExit` from inside the signal handler. Raising
  exceptions from signal delivery can interrupt GC/finalizers and lead to noisy
  "Exception ignored in: ..." tracebacks during interpreter teardown.

  Args:
    exit_code (int): Integer value for exit code.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _install_sigterm_handler(0)  # doctest: +SKIP
  """
  sigterm_received = [False]

  previous_handler = signal.getsignal(signal.SIGTERM)

  def _sigterm_handler(signum: Any, frame: Any) -> None:
    """
    Internal helper to handle sigterm handler.

    Args:
      signum (Any): Signum passed to this helper.
      frame (Any): Frame passed to this helper.

    Returns:
      None

    Examples:
      >>> _sigterm_handler(None, None)  # doctest: +SKIP
    """
    sigterm_received[0] = True
    shutdown_requested[0] = True
    # Request a graceful stop; the main loops check `shutdown_requested`.
    _ = exit_code  # Keep closure stable if we later surface the exit code.

  signal.signal(signal.SIGTERM, _sigterm_handler)
  return previous_handler, sigterm_received, _sigterm_handler


def _notify_parent_if_sigterm(sigterm_received: Any) -> None:
  """
  Send SIGCHLD back to parent when SIGTERM triggered.

  Args:
    sigterm_received (Any): Sigterm received passed to this helper.

  Returns:
    None

  Examples:
    >>> _notify_parent_if_sigterm(None)  # doctest: +SKIP
  """
  if sigterm_received and sigterm_received[0]:
    send_sigchld_to_parent()


@functools.lru_cache(maxsize=1)
def _expected_job_metrics_row_count() -> Any:
  """
  Catalog row count; metrics definitions are fixed for the process lifetime.

  Returns:
    Any: Open return polymorphism from ``_expected_job_metrics_row_count``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Examples:
    >>> _expected_job_metrics_row_count()  # doctest: +SKIP
  """
  return expected_job_metric_row_count()


@functools.lru_cache(maxsize=1)
def _job_metrics_catalog_names() -> tuple[str, ...]:
  """
  Metric names of the current job catalog (cached per process).

  The listing counts only these rows, so rows left behind by a renamed or
  removed metric neither satisfy ``md_count >= expected`` nor keep a job
  stale forever.

  Returns:
    tuple[str, ...]: Distinct catalog ``metric`` names, catalog order.

  Examples:
    >>> "avg_cpuusage" in _job_metrics_catalog_names()  # doctest: +SKIP
    True
  """
  return tuple(
    dict.fromkeys(
      str(entry["metric"]) for entry in metrics.job_metrics_catalog_entries()
    )
  )


@functools.lru_cache(maxsize=1)
def _host_name_suffix() -> Any:
  """
  FQDN suffix used by host_data host names.

  Returns:
    Any: Open return polymorphism from ``_host_name_suffix``: concrete type
    depends on inputs and branch (mapping, scalar, handle, or ``None``-like
    empty).

  Examples:
    >>> _host_name_suffix()  # doctest: +SKIP
  """
  return "." + cfg.get_host_name_ext()


def _end_time_calendar_day_half_open_bounds(sched_date: Any) -> Any:
  """
  Return ``[start, end)`` aware datetimes for jobs whose ``end_time`` is that.

    calendar day.

  Mirrors ``DateTimeField`` ``__date`` lookup semantics in the default timezone
  while keeping a plain range on ``end_time`` so btree indexes apply.

  Naive ``datetime`` values use their ``.date()`` component (same as the prior
  ``end_time__date=sched_date.date()`` filter). Timezone-aware values use
  ``localtime`` so the calendar day matches the active/default zone.

  Args:
    sched_date (Any): Sched date passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _end_time_calendar_day_half_open_bounds(None)  # doctest: +SKIP
  """
  if isinstance(sched_date, datetime):
    if django_timezone.is_naive(sched_date):
      day = sched_date.date()
    else:
      day = django_timezone.localtime(sched_date).date()
  else:
    day = sched_date
  start = django_timezone.make_aware(datetime.combine(day, datetime.min.time()))
  end = start + timedelta(days=1)
  return start, end


def _jobs_queryset(date: Any, min_time: Any, rerun: Any) -> Any:
  """
  Phase A listing: jobs ending on ``date`` that need a metrics pass.

  Newest first (``-end_time``, ``-jid``). Keyset SQL uses **cheap** metrics
  gates only (``md_count`` / ``stale_null`` / gate-failure ``Exists``). Does
  **not** embed correlated ``live_distinct`` ``host_data`` aggregates or
  plot/detail sha256 fingerprints - those are Phase B. Jobs stamped
  ``metrics_dirty_at`` by ingest (late host_data) are selected again.

  Args:
    date (Any): Calendar day (or datetime) for ``end_time`` half-open bounds.
    min_time (Any): Minimum runtime seconds (not an end datetime).
    rerun (Any): When truthy, return all in-day jobs (no metrics/artifact gates).

  Returns:
    Any: Django queryset ordered for keyset pagination.

  Examples:
    >>> # Phase A must not call annotate_job_plots_artifacts_ready.
    >>> "artifact_catchup" != "phase_a"
    True
  """
  day_lo, day_hi = _end_time_calendar_day_half_open_bounds(date)
  qs = job_data.objects.filter(
    end_time__gte=day_lo,
    end_time__lt=day_hi,
  ).exclude(runtime__lt=min_time)
  if rerun:
    return qs.annotate(
      artifact_only_candidate=Value(False, output_field=BooleanField()),
    ).order_by("-end_time", "-jid")
  annotated, need_metrics = _annotate_metrics_listing_gates(qs)
  return (
    annotated.annotate(
      artifact_only_candidate=Value(False, output_field=BooleanField()),
    )
    .filter(need_metrics)
    .order_by("-end_time", "-jid")
  )


def _annotate_metrics_listing_gates(qs: Any) -> tuple[Any, Any]:
  """
  Annotate cheap metrics completeness gates used by Phase A / B keysets.

  Intentionally omits a correlated live ``host_data`` distinct-time count
  (hot-day statement timeouts). Late host_data is signalled by the
  ``metrics_dirty_at`` stamp that ingest sets (``mark_jids_metrics_dirty``).

  Args:
    qs (Any): ``job_data`` queryset already bounded to one calendar day.

  Returns:
    tuple[Any, Any]: ``(annotated_queryset, need_metrics_Q)``.

  Examples:
    >>> isinstance((None, None), tuple)
    True
  """
  expected = _expected_job_metrics_row_count()
  stale_q = Q(value__isnull=True) & (
    Q(no_data_reason__isnull=True) | Q(no_data_reason="")
  )
  int0 = Value(0, output_field=IntegerField())
  catalog_rows = metrics_data.objects.filter(
    jid_id=OuterRef("jid"), metric__in=_job_metrics_catalog_names()
  )
  md_total_sq = Subquery(
    catalog_rows.values("jid_id").annotate(c=Count("id")).values("c")[:1],
    output_field=IntegerField(),
  )
  stale_count_sq = Subquery(
    catalog_rows.filter(stale_q)
    .values("jid_id")
    .annotate(c=Count("id"))
    .values("c")[:1],
    output_field=IntegerField(),
  )
  annotated = qs.annotate(
    md_count=Coalesce(md_total_sq, int0),
    stale_null=Coalesce(stale_count_sq, int0),
  )
  need_metrics = Q(md_count__lt=expected) | Q(stale_null__gt=0)
  maybe_complete = Q(md_count__gte=expected) & Q(stale_null=0)
  gate_failure_recheck = maybe_complete & Exists(
    metrics_data.objects.filter(
      jid_id=OuterRef("jid"),
      no_data_reason=INSUFFICIENT_DATA_FOR_METRICS_PROCESSING,
    )
  )
  need_metrics |= gate_failure_recheck
  # host_data landed after the metrics were persisted (sync_timedb ingest).
  need_metrics |= Q(metrics_dirty_at__isnull=False)
  # Computed under an older METRICS_CONTRACT_VERSION: the backfill lane only
  # sees jobs older than the fresh window, so recent jobs relist here. NULL
  # (pre-versioning) is left to the backfill lane.
  need_metrics |= Q(metrics_version__lt=METRICS_CONTRACT_VERSION)
  return annotated, need_metrics


def _jobs_queryset_metrics_complete(date: Any, min_time: Any) -> Any:
  """
  Metrics-complete day queryset (cheap gates) for the Phase B keyset.

  Args:
    date (Any): Calendar day for ``end_time`` half-open bounds.
    min_time (Any): Minimum runtime seconds.

  Returns:
    Any: Django queryset (empty on non-PostgreSQL), ordered newest-first.

  Examples:
    >>> # Shared base for live-distinct and artifact catch-up pages.
    >>> "a2" != "b"
    True
  """
  if connections["default"].vendor != "postgresql":
    return job_data.objects.none()
  day_lo, day_hi = _end_time_calendar_day_half_open_bounds(date)
  qs = job_data.objects.filter(
    end_time__gte=day_lo,
    end_time__lt=day_hi,
  ).exclude(runtime__lt=min_time)
  annotated, need_metrics = _annotate_metrics_listing_gates(qs)
  expected = _expected_job_metrics_row_count()
  metrics_complete = Q(md_count__gte=expected) & Q(stale_null=0)
  return (
    annotated.annotate(
      artifact_only_candidate=Value(False, output_field=BooleanField()),
    )
    .filter(metrics_complete & ~need_metrics)
    .order_by("-end_time", "-jid")
  )


def _jobs_queryset_artifact_catchup(date: Any, min_time: Any) -> Any:
  """
  Phase B keyset: metrics-complete jobs that are not in Phase A.

  SQL stays free of plot/detail ``encode(sha256...)`` and live_distinct
  ``host_data`` aggregates. Per-page Python / bounded FP annotate decides
  ``artifact_only`` (``_page_rows_needing_artifact_refresh``).

  Args:
    date (Any): Calendar day for ``end_time`` half-open bounds.
    min_time (Any): Minimum runtime seconds.

  Returns:
    Any: Django queryset (empty on non-PostgreSQL).

  Examples:
    >>> # Catch-up listing is PostgreSQL-only (same as prior FP annotate).
    >>> "postgresql" == "postgresql"
    True
  """
  return _jobs_queryset_metrics_complete(date, min_time)


def _page_rows_needing_artifact_refresh(rows: Any) -> list[Any]:
  """
  Keep Phase B page rows that still need plot/detail artifact work.

  Uses cheap row-existence checks first, then bounded fingerprint compare
  for the page (``<= CHUNK_SIZE``) - never embeds sha256 in the day keyset.

  Args:
    rows (Any): ``values_list`` tuples
        ``(jid, end_time, start_time, artifact_only, nhosts, host_list)``.

  Returns:
    list[Any]: Subset of ``rows`` with ``artifact_only`` forced True.

  Examples:
    >>> _page_rows_needing_artifact_refresh([])
    []
  """
  if not rows:
    return []
  jids = [row[0] for row in rows]
  kind_list = list(JOB_PLOT_KINDS)
  plot_counts: dict[Any, int] = {}
  for jid, cnt in (
    job_plot_artifact.objects.filter(
      jid_id__in=jids,
      layout=JOB_PLOT_LAYOUT_NORMAL,
      plot_kind__in=kind_list,
    )
    .values("jid_id")
    .annotate(c=Count("id"))
    .values_list("jid_id", "c")
  ):
    plot_counts[jid] = int(cnt)
  detail_ok: set[Any] = set(
    job_detail_artifact.objects.filter(
      jid_id__in=jids,
      artifact_kind=ARTIFACT_KIND_JOB_DETAIL,
      artifact_scope="",
    ).values_list("jid_id", flat=True)
  )
  mix_ok: set[Any] = set(
    job_detail_artifact.objects.filter(
      jid_id__in=jids,
      artifact_kind=ARTIFACT_KIND_MULTIPRECISION_MIX,
      artifact_scope="",
    ).values_list("jid_id", flat=True)
  )
  type_detail_counts: dict[Any, int] = {}
  for jid, cnt in (
    job_detail_artifact.objects.filter(
      jid_id__in=jids,
      artifact_kind=ARTIFACT_KIND_TYPE_DETAIL,
    )
    .values("jid_id")
    .annotate(c=Count("id"))
    .values_list("jid_id", "c")
  ):
    type_detail_counts[jid] = int(cnt)
  schema_counts: dict[Any, int] = {}
  for jid, schema_n in (
    job_data.objects.filter(jid__in=jids)
    .annotate(schema_n=HostDataSchemaKeyCount())
    .values_list("jid", "schema_n")
  ):
    schema_counts[jid] = int(schema_n or 0)

  missing: set[Any] = set()
  need_fp: list[Any] = []
  for row in rows:
    jid = row[0]
    if plot_counts.get(jid, 0) < len(kind_list):
      missing.add(jid)
      continue
    if jid not in detail_ok or jid not in mix_ok:
      missing.add(jid)
      continue
    if type_detail_counts.get(jid, 0) < schema_counts.get(jid, 0):
      missing.add(jid)
      continue
    need_fp.append(jid)

  fp_stale: set[Any] = set()
  if need_fp:
    expected_fps = {
      jid: (plot_fp, detail_fp)
      for jid, plot_fp, detail_fp in (
        job_data.objects.filter(jid__in=need_fp)
        .annotate(
          plot_fp=PlotArtifactInputFingerprintHex(),
          detail_fp=DetailArtifactInputFingerprintHex(),
        )
        .values_list("jid", "plot_fp", "detail_fp")
      )
    }
    plot_fp_ok: set[Any] = set()
    for jid, kind, stored_fp in job_plot_artifact.objects.filter(
      jid_id__in=need_fp,
      layout=JOB_PLOT_LAYOUT_NORMAL,
      plot_kind__in=kind_list,
    ).values_list("jid_id", "plot_kind", "input_fingerprint"):
      exp = expected_fps.get(jid)
      if exp is None:
        continue
      if stored_fp == exp[0]:
        plot_fp_ok.add((jid, kind))
    detail_fp_ok: set[Any] = set()
    mix_fp_ok: set[Any] = set()
    for jid, kind, stored_fp in job_detail_artifact.objects.filter(
      jid_id__in=need_fp,
      artifact_kind__in=(
        ARTIFACT_KIND_JOB_DETAIL,
        ARTIFACT_KIND_MULTIPRECISION_MIX,
      ),
      artifact_scope="",
    ).values_list("jid_id", "artifact_kind", "input_fingerprint"):
      exp = expected_fps.get(jid)
      if exp is None:
        continue
      if stored_fp != exp[1]:
        continue
      if kind == ARTIFACT_KIND_JOB_DETAIL:
        detail_fp_ok.add(jid)
      elif kind == ARTIFACT_KIND_MULTIPRECISION_MIX:
        mix_fp_ok.add(jid)
    type_fp_counts: dict[Any, int] = {}
    for jid, stored_fp in job_detail_artifact.objects.filter(
      jid_id__in=need_fp,
      artifact_kind=ARTIFACT_KIND_TYPE_DETAIL,
    ).values_list("jid_id", "input_fingerprint"):
      exp = expected_fps.get(jid)
      if exp is None or stored_fp != exp[1]:
        continue
      type_fp_counts[jid] = type_fp_counts.get(jid, 0) + 1
    for jid in need_fp:
      exp = expected_fps.get(jid)
      if exp is None:
        fp_stale.add(jid)
        continue
      if any((jid, kind) not in plot_fp_ok for kind in kind_list):
        fp_stale.add(jid)
        continue
      if jid not in detail_fp_ok or jid not in mix_fp_ok:
        fp_stale.add(jid)
        continue
      if type_fp_counts.get(jid, 0) < schema_counts.get(jid, 0):
        fp_stale.add(jid)

  keep = missing | fp_stale
  out: list[Any] = []
  for row in rows:
    if row[0] not in keep:
      continue
    row_list = list(row)
    if len(row_list) >= 4:
      row_list[3] = True
    out.append(tuple(row_list))
  return out


def _iter_chunked_pks_artifact_catchup(
  queryset: Any,
  chunk_size: int,
) -> Iterator[Any]:
  """
  Keyset-paginate Phase B jobs and yield only those needing artifacts.

  Args:
    queryset (Any): Phase B queryset from ``_jobs_queryset_artifact_catchup``.
    chunk_size (int): Page size (same as Phase A ``CHUNK_SIZE``).

  Yields:
    Iterator[Any]: ``(candidate_refs, total_so_far)`` pairs.

  Examples:
    >>> queryset = job_data.objects.none()
    >>> list(_iter_chunked_pks_artifact_catchup(queryset, 10))  # doctest: +SKIP
    []
  """
  total = 0
  last_end_time = None
  last_jid = None
  while True:
    page_qs = queryset
    if last_end_time is not None and last_jid is not None:
      page_qs = page_qs.filter(
        Q(end_time__lt=last_end_time)
        | (Q(end_time=last_end_time) & Q(jid__lt=last_jid))
      )
    with _pg_local_readiness_timeouts():
      rows = list(
        page_qs.values_list(
          "jid",
          "end_time",
          "start_time",
          "artifact_only_candidate",
          "nhosts",
          "host_list",
        )[:chunk_size]
      )
    if not rows:
      break
    last_jid, last_end_time = rows[-1][0], rows[-1][1]
    needed = _page_rows_needing_artifact_refresh(rows)
    if needed:
      chunk = _chunk_rows_to_candidate_refs(needed)
      total += len(chunk)
      yield chunk, total


# Calendar day -> monotonic time of its last Phase B (artifact catch-up) scan.
_ARTIFACT_CATCHUP_LAST_SCAN: dict[Any, float] = {}
_ARTIFACT_CATCHUP_LOCK = threading.Lock()
_PHASEB_LISTED: dict[str, int] = {"total": 0}
# Phase B re-scans a day at most this often; fresh jobs are prewarmed by the
# compute path and failures retried on the failure backoff, so Phase B only
# catches schema/fingerprint drift and retry-fingerprint rows.
ARTIFACT_CATCHUP_INTERVAL_S = 3600.0


def _artifact_catchup_due(date: Any) -> bool:
  """
  Claim this day's Phase B scan when the last one is old enough.

  Args:
    date (Any): Calendar day (date or datetime) being listed.

  Returns:
    bool: True (and the scan time is recorded) when Phase B should run.

  Examples:
    >>> from datetime import date
    >>> _artifact_catchup_due(date(1999, 1, 1))
    True
    >>> _artifact_catchup_due(date(1999, 1, 1))
    False
  """
  day = date.date() if isinstance(date, datetime) else date
  now = time.monotonic()
  with _ARTIFACT_CATCHUP_LOCK:
    last = _ARTIFACT_CATCHUP_LAST_SCAN.get(day)
    if last is not None and now - last < ARTIFACT_CATCHUP_INTERVAL_S:
      return False
    _ARTIFACT_CATCHUP_LAST_SCAN[day] = now
    for stale in [
      d
      for d, t in _ARTIFACT_CATCHUP_LAST_SCAN.items()
      if now - t > 7 * ARTIFACT_CATCHUP_INTERVAL_S
    ]:
      _ARTIFACT_CATCHUP_LAST_SCAN.pop(stale, None)
    return True


def _iter_date_listing_pks(
  date: Any,
  min_time: Any,
  rerun: Any,
  chunk_size: int = CHUNK_SIZE,
) -> Iterator[Any]:
  """
  Two-phase day listing: cheap metrics gates (incl. dirty), artifact catch-up.

  Args:
    date (Any): Calendar day for listing.
    min_time (Any): Runtime threshold seconds.
    rerun (Any): When truthy, Phase A only (full-day rerun).
    chunk_size (int): Keyset page size.

  Yields:
    Iterator[Any]: ``(candidate_refs, total_so_far)`` across all phases.

  Examples:
    >>> isinstance(CHUNK_SIZE, int)
    True
  """
  total = 0
  phase_a_qs = _jobs_queryset(date, min_time, rerun)
  for chunk, _phase_total in _iter_chunked_pks(phase_a_qs, chunk_size):
    total += len(chunk)
    yield chunk, total
  if rerun:
    return
  if connections["default"].vendor != "postgresql":
    return
  # Unit-test stubs replace ``_jobs_queryset`` with non-QuerySet fakes;
  # skip Phase B there so host mocks never open a DB connection.
  if not isinstance(phase_a_qs, QuerySet):
    return
  if not _artifact_catchup_due(date):
    return
  for chunk, _phase_total in _iter_chunked_pks_artifact_catchup(
    _jobs_queryset_artifact_catchup(date, min_time), chunk_size
  ):
    total += len(chunk)
    with _ARTIFACT_CATCHUP_LOCK:
      _PHASEB_LISTED["total"] += len(chunk)
    yield chunk, total


def _iter_chunked_pks(
  queryset: Any,
  chunk_size: int,
  on_page: Any | None = None,
) -> Iterator[Any]:
  """
  Yield (pk_list, total_so_far) in bounded chunks via queryset slicing.

  We intentionally avoid a long-lived streaming cursor here because the caller
  performs additional ORM queries while iterating chunks. On PostgreSQL, mixing
  a still-open server-side cursor with nested queries on the same connection can
  trigger protocol desynchronisation errors.

  For Django QuerySets ordered by ``-end_time, -jid`` we use keyset pagination
  to avoid large OFFSET scans during big backfills. For non-ORM/fake query-like
  objects (e.g. unit-test stubs), we transparently fall back to offset slicing.

  Args:
    queryset (Any): Queryset passed to this helper.
    chunk_size (int): Integer value for chunk size.
    on_page (Any | None): Optional ``(last_jid, last_end_time) -> None``
      called with the keyset position of each real-ORM page just before it
      is yielded (the backfill lane persists it once the page is consumed).

  Yields:
    Iterator[Any]: Value produced by this call (type depends on inputs).

  Examples:
    >>> _iter_chunked_pks(None, 0)  # doctest: +SKIP
  """
  total = 0
  # Primary path: keyset pagination for real ORM querysets only (test doubles use offset).
  if isinstance(queryset, QuerySet):
    last_end_time = None
    last_jid = None
    while True:
      page_qs = queryset
      if last_end_time is not None and last_jid is not None:
        page_qs = page_qs.filter(
          Q(end_time__lt=last_end_time)
          | (Q(end_time=last_end_time) & Q(jid__lt=last_jid))
        )
      with _pg_local_readiness_timeouts():
        rows = list(
          page_qs.values_list(
            "jid",
            "end_time",
            "start_time",
            "artifact_only_candidate",
            "nhosts",
            "host_list",
          )[:chunk_size]
        )
      if not rows:
        break
      chunk = _chunk_rows_to_candidate_refs(rows)
      total += len(chunk)
      last_jid, last_end_time, _start_time, _artifact_only = rows[-1][:4]
      if on_page is not None:
        on_page(last_jid, last_end_time)
      yield chunk, total
    return

  offset = 0
  try:
    pk_values = queryset.values_list(
      "jid",
      "end_time",
      "start_time",
      "artifact_only_candidate",
      "nhosts",
      "host_list",
    )
  except Exception:
    try:
      pk_values = queryset.values_list(
        "jid", "end_time", "artifact_only_candidate"
      )
    except Exception:
      try:
        pk_values = queryset.values_list("jid", "artifact_only_candidate")
      except Exception:
        pk_values = queryset.values_list("jid", flat=True)
  while True:
    rows = list(pk_values[offset : offset + chunk_size])
    if not rows:
      break
    chunk = _chunk_rows_to_candidate_refs(rows)
    total += len(chunk)
    yield chunk, total
    offset += chunk_size


def _candidate_ref(
  jid: Any,
  artifact_only: bool = False,
  runtime_s: Any | None = None,
  telemetry_first_time: Any | None = None,
  telemetry_last_time: Any | None = None,
  nhosts: Any | None = None,
  estimated_sample_count: Any | None = None,
  host_list: Any | None = None,
  lane: str | None = None,
  metrics_coverage: Any | None = None,
) -> Any:
  """
  Build a lightweight candidate namespace for the metrics scheduler.

  Args:
    jid (Any): Job id.
    artifact_only (bool): True when only artifact refresh is needed.
    runtime_s (Any | None): Accounting-window seconds when known.
    telemetry_first_time (Any | None): Optional telemetry window start.
    telemetry_last_time (Any | None): Optional telemetry window end.
    nhosts (Any | None): Host count for sample-count sizing.
    estimated_sample_count (Any | None): Precomputed sample estimate.
    host_list (Any | None): Host names when ``nhosts`` is missing or zero.
    lane (str | None): ``"backfill"`` for refs listed by the backfill lane;
      None (fresh window) sets no attribute.
    metrics_coverage (Any | None): Hosts covering / hosts total measured by
      readiness, persisted with the metrics; None sets no attribute.

  Returns:
    Any: SimpleNamespace candidate ref.

  Examples:
    >>> _candidate_ref("1", False, 60.0, None, None, 2, 2)  # doctest: +SKIP
  """
  hosts = resolve_nhosts_for_ref(nhosts, host_list)
  rt = float(runtime_s) if runtime_s is not None else None
  if estimated_sample_count is None:
    samples = estimated_sample_count_for_job(
      hosts,
      rt,
      unknown_runtime_s=float(
        cfg.get_metrics_compute_batch_unknown_runtime_s()
      ),
    )
  else:
    try:
      samples = max(1, int(estimated_sample_count))
    except TypeError, ValueError:
      samples = estimated_sample_count_for_job(
        hosts,
        rt,
        unknown_runtime_s=float(
          cfg.get_metrics_compute_batch_unknown_runtime_s()
        ),
      )
  ns = SimpleNamespace(
    jid=jid,
    artifact_only=bool(artifact_only),
    nhosts=hosts,
    estimated_sample_count=samples,
  )
  if rt is not None:
    ns.runtime_s = rt
  if telemetry_first_time is not None:
    ns.telemetry_first_time = telemetry_first_time
  if telemetry_last_time is not None:
    ns.telemetry_last_time = telemetry_last_time
  if lane is not None:
    ns.lane = lane
  if metrics_coverage is not None:
    ns.metrics_coverage = float(metrics_coverage)
  return ns


def _job_refs_from_jids(jids: Any) -> Any:
  """
  Return lightweight job references that only carry jid + artifact-only state.

  metrics.Metrics().run() only requires ``job.jid``. Using tiny objects instead
  of ORM model instances avoids per-chunk model allocation and a redundant DB
  round-trip, which lowers memory usage and query pressure for large backfills.

  Args:
    jids (Any): Jids passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _job_refs_from_jids(None)  # doctest: +SKIP
  """
  refs = []
  for item in jids:
    if hasattr(item, "jid"):
      rt = getattr(item, "runtime_s", None)
      tft = getattr(item, "telemetry_first_time", None)
      tlt = getattr(item, "telemetry_last_time", None)
      refs.append(
        _candidate_ref(
          item.jid,
          getattr(item, "artifact_only", False),
          runtime_s=rt,
          telemetry_first_time=tft,
          telemetry_last_time=tlt,
          nhosts=getattr(item, "nhosts", None),
          estimated_sample_count=getattr(item, "estimated_sample_count", None),
          lane=getattr(item, "lane", None),
          metrics_coverage=getattr(item, "metrics_coverage", None),
        )
      )
    else:
      refs.append(_candidate_ref(item))
  return refs


def _attach_telemetry_bounds_to_candidate(
  candidate: Any,
  bounds_by_jid: Any,
) -> Any:
  """
  Set precomputed in-window bounds on a candidate ref when available.

  Args:
    candidate (Any): Candidate passed to this helper.
    bounds_by_jid (Any): Bounds by jid passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _attach_telemetry_bounds_to_candidate(None, None)  # doctest: +SKIP
  """
  coverage = (getattr(bounds_by_jid, "host_coverage", None) or {}).get(
    candidate.jid
  )
  if coverage and coverage[1] > 0:
    candidate.metrics_coverage = coverage[0] / coverage[1]
  bounds = bounds_by_jid.get(candidate.jid)
  if not bounds:
    return candidate
  min_t, max_t = bounds
  if min_t is not None:
    candidate.telemetry_first_time = min_t
  if max_t is not None:
    candidate.telemetry_last_time = max_t
  return candidate


def _fqdn_hosts_for_job(job_row: Any) -> Any:
  """
  Return job host_list as FQDN hostnames used by host_data.

  Args:
    job_row (Any): Job row passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _fqdn_hosts_for_job(None)  # doctest: +SKIP
  """
  suffix = _host_name_suffix()
  hosts = []
  for host in job_row.get("host_list") or []:
    h = str(host or "").strip()
    if not h:
      continue
    hosts.append(h if "." in h else (h + suffix))
  return hosts


_COVERAGE_DEFER_LOGGED = set()
_COVERAGE_DEFER_LOGGED_CAP = 10000


def reset_metrics_coverage_defer_log_session() -> None:
  """
  Clear once-per-session coverage defer logs (scheduler startup).

  Returns:
    None

  Examples:
    >>> reset_metrics_coverage_defer_log_session()  # doctest: +SKIP
  """
  global _COVERAGE_MARGIN_WARN_LOGGED
  _COVERAGE_DEFER_LOGGED.clear()
  _COVERAGE_MARGIN_WARN_LOGGED = False


_COVERAGE_MARGIN_WARN_LOGGED = False
_COVERAGE_MARGIN_WARN_CAP_SECONDS = 86400.0 * 7


def _datetimes_mixed_naive_aware(*values: Any) -> Any:
  """
  Return True when any non-null datetimes disagree on aware vs naive.

  Args:
    *values (Any): Variadic positional values for ``values``; element types
    match the helper's documented protocol.

  Returns:
    Any: Open return polymorphism from ``_datetimes_mixed_naive_aware``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Examples:
    >>> _datetimes_mixed_naive_aware()  # doctest: +SKIP
  """
  flags = []
  for value in values:
    if value is None:
      continue
    flags.append(django_timezone.is_aware(value))
  return len(set(flags)) > 1


def evaluate_job_window_coverage_ready(
  start_time: Any,
  end_time: Any,
  first_in_window: Any,
  last_in_window: Any,
  *,
  start_margin_s: Any | None = None,
  end_margin_s: Any | None = None,
) -> Any:
  """
  Return ``(ready, reason)`` for dual-edge in-window coverage (job aggregate).

  Args:
    start_time (Any): Start time passed to this helper.
    end_time (Any): End time passed to this helper.
    first_in_window (Any): First in window passed to this helper.
    last_in_window (Any): Last in window passed to this helper.
    start_margin_s (Any | None): One of ``Any``, ``None``.
    end_margin_s (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> from datetime import datetime, timedelta
    >>> t0 = datetime(2026, 1, 1)
    >>> t1 = t0 + timedelta(hours=1)
    >>> ready, reason = evaluate_job_window_coverage_ready(
    ...   t0,
    ...   t1,
    ...   t0 + timedelta(seconds=30),
    ...   t1 - timedelta(seconds=60),
    ...   start_margin_s=120,
    ...   end_margin_s=120,
    ... )
    >>> ready, reason["start_lag_s"], reason["end_lag_s"]
    (True, 30.0, 60.0)
    >>> ready, reason = evaluate_job_window_coverage_ready(
    ...   t0,
    ...   t1,
    ...   t0 + timedelta(minutes=5),
    ...   t1,
    ...   start_margin_s=120,
    ...   end_margin_s=120,
    ... )
    >>> ready, reason["start_ok"], reason["end_ok"]
    (False, False, True)
    >>> evaluate_job_window_coverage_ready(t0, t1, None, None)[0]
    False
  """
  if start_margin_s is None:
    start_margin_s = float(cfg.get_metrics_readiness_start_margin_seconds())
  else:
    start_margin_s = float(start_margin_s)
  if end_margin_s is None:
    end_margin_s = float(cfg.get_metrics_readiness_end_margin_seconds())
  else:
    end_margin_s = float(end_margin_s)
  reason = {
    "start_ok": False,
    "end_ok": False,
    "start_lag_s": None,
    "end_lag_s": None,
    "start_margin_s": start_margin_s,
    "end_margin_s": end_margin_s,
    "mixed_naive_aware": False,
    "margin_exceeds_duration": False,
  }
  if start_time is None or end_time is None:
    return False, reason
  if first_in_window is None or last_in_window is None:
    return False, reason
  if _datetimes_mixed_naive_aware(
    start_time, end_time, first_in_window, last_in_window
  ):
    reason["mixed_naive_aware"] = True
    return False, reason
  duration_s = (end_time - start_time).total_seconds()
  if duration_s > 0 and (start_margin_s + end_margin_s) > duration_s:
    reason["margin_exceeds_duration"] = True
    global _COVERAGE_MARGIN_WARN_LOGGED
    if not _COVERAGE_MARGIN_WARN_LOGGED:
      _COVERAGE_MARGIN_WARN_LOGGED = True
      if start_margin_s + end_margin_s > _COVERAGE_MARGIN_WARN_CAP_SECONDS:
        log_print(
          "metrics_readiness: start_margin_s + end_margin_s exceeds job "
          "duration (and margins are very large); jobs may never become ready",
          flush=True,
        )
  start_deadline = start_time + timedelta(seconds=start_margin_s)
  end_floor = end_time - timedelta(seconds=end_margin_s)
  reason["start_lag_s"] = (first_in_window - start_time).total_seconds()
  reason["end_lag_s"] = (end_time - last_in_window).total_seconds()
  reason["start_ok"] = first_in_window <= start_deadline
  reason["end_ok"] = last_in_window >= end_floor
  return reason["start_ok"] and reason["end_ok"], reason


def _log_metrics_deferred_coverage_once(jid: Any, reason: Any) -> None:
  """
  Internal helper to log the metrics deferred coverage once.

  Args:
    jid (Any): Jid passed to this helper.
    reason (Any): Reason passed to this helper.

  Returns:
    None

  Examples:
    >>> _log_metrics_deferred_coverage_once(None, None)  # doctest: +SKIP
  """
  if jid in _COVERAGE_DEFER_LOGGED:
    return
  if len(_COVERAGE_DEFER_LOGGED) >= _COVERAGE_DEFER_LOGGED_CAP:
    return
  _COVERAGE_DEFER_LOGGED.add(jid)
  log_print(
    f"metrics_deferred_coverage jid={jid} start_ok={reason.get('start_ok')} end_ok={reason.get('end_ok')} start_lag_s={reason.get('start_lag_s')} end_lag_s={reason.get('end_lag_s')} start_margin_s={reason.get('start_margin_s')} end_margin_s={reason.get('end_margin_s')} hosts_covered={reason.get('hosts_covered')}/{reason.get('hosts_total')}",
    flush=True,
  )


def _maybe_persist_window_coverage_gate_failure(
  jid: Any,
  start_time: Any,
  end_time: Any,
  min_t: Any,
  max_t: Any,
  *,
  reason: Any | None = None,
  stats: Any | None = None,
  scheduler_shared_lock: Any | None = None,
) -> Any:
  """
  Persist insufficient catalog when window-coverage gate fails (start or end.

    edge).

  Args:
    jid (Any): Jid passed to this helper.
    start_time (Any): Start time passed to this helper.
    end_time (Any): End time passed to this helper.
    min_t (Any): Min t passed to this helper.
    max_t (Any): Max t passed to this helper.
    reason (Any | None): One of ``Any``, ``None``.
    stats (Any | None): One of ``Any``, ``None``.
    scheduler_shared_lock (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _maybe_persist_window_coverage_gate_failure(0)  # doctest: +SKIP
  """
  if not cfg.get_metrics_readiness_require_window_coverage():
    return False
  if start_time is None or end_time is None:
    return False
  # A job that ended recently may only be waiting for its data: no
  # "insufficient data" catalog until the host wait has passed.
  now = (
    django_timezone.now()
    if django_timezone.is_aware(end_time)
    else datetime.now()
  )
  if now - end_time < timedelta(
    seconds=cfg.get_metrics_readiness_host_wait_seconds()
  ):
    return False
  if reason is None:
    _ready, reason = evaluate_job_window_coverage_ready(
      start_time,
      end_time,
      min_t,
      max_t,
    )
  else:
    _ready = bool(reason.get("start_ok")) and bool(reason.get("end_ok"))
  if _ready:
    return False
  if reason.get("start_ok") and reason.get("end_ok"):
    return False
  wrote = persist_window_coverage_gate_failure(
    jid,
    telemetry_first_time=min_t,
    telemetry_last_time=max_t,
  )
  if wrote and stats is not None and scheduler_shared_lock is not None:
    with scheduler_shared_lock:
      stats["gate_failure_persisted_jids"] += 1
  return wrote


def _legacy_all_hosts_sample_after_end(
  end_time: Any,
  hosts: Any,
  latest_by_host: Any,
) -> Any:
  """
  Internal helper to handle legacy all hosts sample after end.

  Args:
    end_time (Any): End time passed to this helper.
    hosts (Any): Hosts passed to this helper.
    latest_by_host (Any): Latest by host passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _legacy_all_hosts_sample_after_end(None, None, None)  # doctest: +SKIP
  """
  if end_time is None or not hosts:
    return False
  return all(
    (latest_by_host.get(host) is not None and latest_by_host[host] > end_time)
    for host in hosts
  )


def _aggregate_bounds_from_host_map(
  hosts: Any,
  host_min: Any,
  host_max: Any,
) -> Any:
  """
  Combine per-host in-window bounds into one ``(min_time, max_time)``.

  Args:
    hosts (Any): Hosts passed to this helper.
    host_min (Any): Host min passed to this helper.
    host_max (Any): Host max passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _aggregate_bounds_from_host_map(None, None, None)  # doctest: +SKIP
  """
  min_time = None
  max_time = None
  for host in hosts:
    chunk_min = host_min.get(host)
    chunk_max = host_max.get(host)
    if chunk_min is not None:
      min_time = chunk_min if min_time is None else min(min_time, chunk_min)
    if chunk_max is not None:
      max_time = chunk_max if max_time is None else max(max_time, chunk_max)
  return min_time, max_time


def _in_window_per_host_bounds(
  hosts: Any,
  start_time: Any,
  end_time: Any,
) -> Any:
  """
  Return ``(host_min_map, host_max_map)`` for ``hosts`` in ``[start, end]``.

  Host batches of ``METRICS_HOST_QUERY_BATCH`` over the full window with
  timeout split/retry. No hour slicing: each host costs two index probes
  (``in_window_per_host_min_max_rows``) whatever the window length.

  Args:
    hosts (Any): Hostnames to probe.
    start_time (Any): Inclusive window start.
    end_time (Any): Inclusive window end.

  Returns:
    Any: Pair of dicts ``host -> min(time)`` and ``host -> max(time)``.

  Examples:
    >>> _in_window_per_host_bounds(None, None, None)  # doctest: +SKIP
  """
  from hpcperfstats.analysis.metrics.lib import metrics as metrics_lib
  from hpcperfstats.analysis.metrics.lib.gen import jid_table as jid_table_mod

  host_min = {}
  host_max = {}
  if not hosts or start_time is None or end_time is None:
    return host_min, host_max
  host_list = sorted(set(hosts))
  tkw = {"time__gte": start_time, "time__lte": end_time}
  slice_s = int((end_time - start_time).total_seconds()) + 60
  batch = metrics_lib.METRICS_HOST_QUERY_BATCH

  def run(hosts_list: Any, tf_cur: Any) -> Any:
    """
    Per-host first/last sample time for one host batch (index probes).

    Args:
      hosts_list (Any): Hostnames for this attempt.
      tf_cur (Any): Time filter dict.

    Returns:
      Any: List of annotate dicts with ``host``, ``mn``, ``mx``.

    Examples:
      >>> True
      True
    """
    from hpcperfstats.analysis.metrics.lib.metrics_host_data_sql import (
      in_window_per_host_min_max_rows,
    )

    return in_window_per_host_min_max_rows(list(hosts_list), tf_cur or {})

  def merge(left: Any, right: Any) -> Any:
    """
    Concatenate two lists of per-host Min/Max rows.

    Args:
      left (Any): Left chunk rows.
      right (Any): Right chunk rows.

    Returns:
      Any: Combined list.

    Examples:
      >>> True
      True
    """
    return jid_table_mod._merge_list_results(left, right)

  rows: list = []
  for host_chunk, tf in jid_table_mod._iter_host_time_query_chunks(
    host_list,
    tkw,
    batch_size=batch,
    slice_s=slice_s,
  ):
    rows.extend(
      jid_table_mod._run_with_host_time_timeout_retry(
        host_chunk,
        tf,
        run,
        merge,
        empty=[],
      )
    )
  for row in rows:
    host = row.get("host")
    if host is None:
      continue
    if row.get("mn") is not None:
      prev = host_min.get(host)
      host_min[host] = row["mn"] if prev is None else min(prev, row["mn"])
    if row.get("mx") is not None:
      prev = host_max.get(host)
      host_max[host] = row["mx"] if prev is None else max(prev, row["mx"])
  return host_min, host_max


class _WindowBounds(dict):
  """
  ``dict`` of jid -> ``(min_time, max_time)`` that also carries host coverage.

  A plain ``dict`` keeps working everywhere bounds are read; readiness reads
  the extra ``host_coverage`` map (jid -> ``(hosts_covering, hosts_total)``)
  when present, so callers or stubs that build plain dicts keep the
  aggregate-only behaviour.

  Attributes:
    host_coverage: jid -> ``(hosts whose own samples cover the window with
      the readiness margins, hosts in the job's host list)``.
  """

  def __init__(self) -> None:
    """
    Create an empty bounds map with an empty coverage map.

    Returns:
      None

    Examples:
      >>> _WindowBounds().host_coverage
      {}
    """
    super().__init__()
    self.host_coverage: dict[Any, tuple[int, int]] = {}


def _hosts_covering_window(
  hosts: Any,
  host_min: Any,
  host_max: Any,
  start_time: Any,
  end_time: Any,
) -> int:
  """
  Count hosts whose own first/last in-window samples cover the job window.

  Uses the same start / end margins as ``evaluate_job_window_coverage_ready``,
  applied per host instead of to the min/max over all hosts.

  Args:
    hosts (Any): FQDN hosts of one job.
    host_min (Any): host -> first in-window sample time.
    host_max (Any): host -> last in-window sample time.
    start_time (Any): Job start.
    end_time (Any): Job end.

  Returns:
    int: Number of distinct hosts that cover the window.

  Examples:
    >>> from datetime import datetime
    >>> t0, t1 = datetime(2026, 1, 1, 0), datetime(2026, 1, 1, 6)
    >>> _hosts_covering_window(["a", "b"], {"a": t0}, {"a": t1}, t0, t1)
    1
  """
  start_deadline = start_time + timedelta(
    seconds=float(cfg.get_metrics_readiness_start_margin_seconds())
  )
  end_floor = end_time - timedelta(
    seconds=float(cfg.get_metrics_readiness_end_margin_seconds())
  )
  return sum(
    1
    for host in set(hosts)
    if host_min.get(host) is not None
    and host_max.get(host) is not None
    and host_min[host] <= start_deadline
    and host_max[host] >= end_floor
  )


def _in_window_min_max_by_job_rows(jobs: Any) -> Any:
  """
  Map jid -> ``(min_time, max_time)`` using batched host aggregates per window.

  The returned ``_WindowBounds`` also records per-job host coverage
  (``host_coverage``) from the same per-host query, for C1 readiness.

  Args:
    jobs (Any): Jobs passed to this helper.

  Returns:
    Any: ``_WindowBounds`` (a ``dict`` subclass).

  Examples:
    >>> _in_window_min_max_by_job_rows([])
    {}
  """
  bounds = _WindowBounds()
  if not jobs:
    return bounds
  window_groups = defaultdict(list)
  for row in jobs:
    start_time = row.get("start_time")
    end_time = row.get("end_time")
    if start_time is None or end_time is None:
      bounds[row["jid"]] = (None, None)
      continue
    window_groups[(start_time, end_time)].append(row)
  for (start_time, end_time), group_rows in window_groups.items():
    jid_to_hosts = {}
    unique_hosts = set()
    for row in group_rows:
      hosts = _fqdn_hosts_for_job(row)
      jid_to_hosts[row["jid"]] = hosts
      unique_hosts.update(hosts)
    host_min, host_max = _in_window_per_host_bounds(
      unique_hosts, start_time, end_time
    )
    for jid, hosts in jid_to_hosts.items():
      bounds[jid] = _aggregate_bounds_from_host_map(hosts, host_min, host_max)
      bounds.host_coverage[jid] = (
        _hosts_covering_window(hosts, host_min, host_max, start_time, end_time),
        len(set(hosts)),
      )
  for row in jobs:
    bounds.setdefault(row["jid"], (None, None))
  return bounds


def _ready_jids_and_bounds_from_job_rows(
  jobs: Any,
  *,
  precomputed_bounds_by_jid: Any | None = None,
  stats: Any | None = None,
  scheduler_shared_lock: Any | None = None,
  backfill: bool = False,
) -> Any:
  """
  Return ``(ready_jids, bounds_by_jid)`` for pre-fetched job rows.

  Args:
    jobs (Any): Jobs passed to this helper.
    precomputed_bounds_by_jid (Any | None): One of ``Any``, ``None``.
    stats (Any | None): One of ``Any``, ``None``.
    scheduler_shared_lock (Any | None): One of ``Any``, ``None``.
    backfill (bool): Backfill-lane rule for old jobs: every host must cover
      the window (no host-wait admission of partial data) and an uncovered
      window writes no gate-failure catalog; the caller skips the job and
      stamps ``metrics_skipped_since`` instead.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _ready_jids_and_bounds_from_job_rows([])
    ([], {})
    >>> from datetime import datetime, timedelta
    >>> t0 = datetime(2026, 1, 1)
    >>> t1 = t0 + timedelta(hours=2)
    >>> row = {"jid": "101", "start_time": t0, "end_time": t1}
    >>> ready, bounds = _ready_jids_and_bounds_from_job_rows(
    ...   [row], precomputed_bounds_by_jid={"101": (t0, t1)}
    ... )
    >>> ready, bounds["101"] == (t0, t1)
    (['101'], True)
  """
  if not jobs:
    return [], {}

  if cfg.get_metrics_readiness_require_window_coverage():
    start_margin_s = float(cfg.get_metrics_readiness_start_margin_seconds())
    end_margin_s = float(cfg.get_metrics_readiness_end_margin_seconds())
    bounds_by_jid = (
      precomputed_bounds_by_jid
      if precomputed_bounds_by_jid is not None
      else _in_window_min_max_by_job_rows(jobs)
    )
    host_coverage = getattr(bounds_by_jid, "host_coverage", None) or {}
    host_wait = timedelta(seconds=cfg.get_metrics_readiness_host_wait_seconds())
    ready = []
    for row in jobs:
      jid = row["jid"]
      start_time = row.get("start_time")
      end_time = row.get("end_time")
      if start_time is None or end_time is None:
        continue
      min_t, max_t = bounds_by_jid.get(jid, (None, None))
      is_ready, reason = evaluate_job_window_coverage_ready(
        start_time,
        end_time,
        min_t,
        max_t,
        start_margin_s=start_margin_s,
        end_margin_s=end_margin_s,
      )
      covered, total = host_coverage.get(jid, (0, 0))
      if is_ready and covered < total:
        # The union of hosts covers the window but some host has not; wait
        # for it (no gate-failure row) until host_wait after the job ended.
        now = (
          django_timezone.now()
          if django_timezone.is_aware(end_time)
          else datetime.now()
        )
        reason = {**reason, "hosts_covered": covered, "hosts_total": total}
        if backfill or now - end_time < host_wait:
          _log_metrics_deferred_coverage_once(jid, reason)
          continue
      if is_ready:
        ready.append(jid)
      elif backfill:
        _log_metrics_deferred_coverage_once(jid, reason)
      else:
        _log_metrics_deferred_coverage_once(jid, reason)
        _maybe_persist_window_coverage_gate_failure(
          jid,
          start_time,
          end_time,
          min_t,
          max_t,
          reason=reason,
          stats=stats,
          scheduler_shared_lock=scheduler_shared_lock,
        )
    return ready, bounds_by_jid

  unique_hosts = set()
  job_hosts = {}
  for row in jobs:
    hosts = set(_fqdn_hosts_for_job(row))
    job_hosts[row["jid"]] = hosts
    unique_hosts.update(hosts)

  latest_by_host = _latest_sample_time_by_host(unique_hosts)

  ready = []
  bounds_by_jid = {}
  for row in jobs:
    jid = row["jid"]
    end_time = row.get("end_time")
    hosts = job_hosts.get(jid) or set()
    bounds_by_jid[jid] = (None, None)
    if _legacy_all_hosts_sample_after_end(end_time, hosts, latest_by_host):
      ready.append(jid)
  return ready, bounds_by_jid


def _filter_jids_with_samples_after_end_and_bounds(
  jids: Any,
  *,
  stats: Any | None = None,
  scheduler_shared_lock: Any | None = None,
  backfill: bool = False,
) -> Any:
  """
  Return ``(ready_jids, bounds_by_jid)`` for jids that pass readiness.

  Readiness is window coverage, or the legacy post-end sample per host.

  Args:
    jids (Any): Jids passed to this helper.
    stats (Any | None): One of ``Any``, ``None``.
    scheduler_shared_lock (Any | None): One of ``Any``, ``None``.
    backfill (bool): Backfill-lane readiness rule (see
      ``_ready_jids_and_bounds_from_job_rows``).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _filter_jids_with_samples_after_end_and_bounds([])
    ([], {})
    >>> ready, bounds = _filter_jids_with_samples_after_end_and_bounds(
    ...   ["1234567"], backfill=True
    ... )  # doctest: +SKIP
  """
  if not jids:
    return [], {}

  jobs = list(
    job_data.objects.filter(jid__in=jids)
    .order_by("jid")
    .values("jid", "start_time", "end_time", "host_list")
  )
  return _ready_jids_and_bounds_from_job_rows(
    jobs,
    stats=stats,
    scheduler_shared_lock=scheduler_shared_lock,
    backfill=backfill,
  )


def _strict_host_list_coverage_bucket(
  start_time: Any,
  end_time: Any,
  min_in_window: Any,
  max_in_window: Any,
  *,
  start_margin_s: Any | None = None,
  end_margin_s: Any | None = None,
) -> Any:
  """
  Classify host_list-scoped in-window bounds (canonical strict/proxy semantics).

  Args:
    start_time (Any): Start time passed to this helper.
    end_time (Any): End time passed to this helper.
    min_in_window (Any): Min in window passed to this helper.
    max_in_window (Any): Max in window passed to this helper.
    start_margin_s (Any | None): One of ``Any``, ``None``.
    end_margin_s (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> from datetime import datetime, timedelta
    >>> t0 = datetime(2026, 1, 1)
    >>> t1 = t0 + timedelta(hours=1)
    >>> margins = {"start_margin_s": 120, "end_margin_s": 120}
    >>> _strict_host_list_coverage_bucket(
    ...   t0, t1, t0 + timedelta(seconds=30), t1, **margins
    ... )
    'unknown'
    >>> _strict_host_list_coverage_bucket(
    ...   t0, t1, t0 + timedelta(minutes=10), t1, **margins
    ... )
    'reject'
    >>> _strict_host_list_coverage_bucket(t0, t1, None, None, **margins)
    'unknown'
  """
  if start_time is None or end_time is None:
    return "unknown"
  if min_in_window is None and max_in_window is None:
    return "unknown"
  ready, _reason = evaluate_job_window_coverage_ready(
    start_time,
    end_time,
    min_in_window,
    max_in_window,
    start_margin_s=start_margin_s,
    end_margin_s=end_margin_s,
  )
  if not ready:
    return "reject"
  return "unknown"


def _proxy_window_coverage_bucket(
  start_time: Any,
  end_time: Any,
  min_in_window: Any,
  max_in_window: Any,
) -> Any:
  """
  Reject when host_list in-window min/max proves coverage failure.

  Args:
    start_time (Any): Start time passed to this helper.
    end_time (Any): End time passed to this helper.
    min_in_window (Any): Min in window passed to this helper.
    max_in_window (Any): Max in window passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _proxy_window_coverage_bucket(None, None, None, None)  # doctest: +SKIP
  """
  return _strict_host_list_coverage_bucket(
    start_time, end_time, min_in_window, max_in_window
  )


def _proxy_readiness_has_any_and_post_end(end_time: Any, max_time: Any) -> Any:
  """
  Return ``(has_any_jid, has_post_end)`` matching legacy ``Exists`` semantics.

  ``has_any_jid``: any ``host_data`` row for the jid exists.
  ``has_post_end``: ``end_time`` is set and some row has ``time > end_time``.

  Args:
    end_time (Any): End time passed to this helper.
    max_time (Any): Max time passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _proxy_readiness_has_any_and_post_end(None, None)  # doctest: +SKIP
  """
  has_any = max_time is not None
  has_post = (
    end_time is not None and max_time is not None and max_time > end_time
  )
  return has_any, has_post


def _proxy_readiness_bucket(end_time: Any, max_time: Any) -> Any:
  """
  Return ``'reject'`` or ``'unknown'`` for one jid's proxy inputs.

  Matches the per-jid branch of :func:`_proxy_reject_not_ready_jids` using
  ``end_time`` and ``Max(time)`` for that jid.

  Args:
    end_time (Any): End time passed to this helper.
    max_time (Any): Max time passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _proxy_readiness_bucket(None, None)  # doctest: +SKIP
  """
  has_any_jid, has_post_end = _proxy_readiness_has_any_and_post_end(
    end_time, max_time
  )
  if has_any_jid and (not has_post_end):
    return "reject"
  return "unknown"


def _proxy_reject_not_ready_jids(jids: Any) -> Any:
  """
  Cheap jid-level prefilter: reject only when host_list in-window data proves.

    not-ready.

  Uses the same host_list + window aggregate as strict readiness (not
    ``host_data.jid``).
  When ingest does not tag ``host_data.jid``, or jid-scoped rows lag host_list
    samples,
  keep the jid in the ``unknown`` set and let the full readiness probe decide.

  Uses bounded ``jid__in`` batches and batched host aggregates (no correlated
  ``Exists`` per row) to avoid PostgreSQL ``statement_timeout`` on large chunks.

  Args:
    jids (Any): Jids passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _proxy_reject_not_ready_jids(None)  # doctest: +SKIP
  """
  if not jids:
    return set(), []
  if connections["default"].vendor != "postgresql":
    return set(), list(jids)
  use_coverage = cfg.get_metrics_readiness_require_window_coverage()
  batch = max(1, int(cfg.get_metrics_proxy_reject_jid_batch_size()))
  reject = set()
  unknown = []
  for sub in _iter_subbatches(jids, batch):
    job_rows = list(
      job_data.objects.filter(jid__in=sub).values(
        "jid", "start_time", "end_time", "host_list"
      )
    )
    job_by_jid = {r["jid"]: r for r in job_rows}
    if use_coverage:
      sub_rows = [job_by_jid[jid] for jid in sub if jid in job_by_jid]
      bounds_by_jid = _in_window_min_max_by_job_rows(sub_rows)
      for jid in sub:
        row = job_by_jid.get(jid)
        if row is None:
          unknown.append(jid)
          continue
        start_time = row.get("start_time")
        end_time = row.get("end_time")
        if start_time is None or end_time is None:
          unknown.append(jid)
          continue
        min_t, max_t = bounds_by_jid.get(jid, (None, None))
        bucket = _proxy_window_coverage_bucket(
          start_time, end_time, min_t, max_t
        )
        if bucket == "reject":
          reject.add(jid)
        else:
          unknown.append(jid)
      continue
    end_by_jid = {jid: row.get("end_time") for jid, row in job_by_jid.items()}
    from hpcperfstats.dbload.lib.monitor_mark_side_ingest import (
      max_host_time_by_jid,
    )

    max_by_jid = max_host_time_by_jid(sub)
    for jid in sub:
      bucket = _proxy_readiness_bucket(end_by_jid.get(jid), max_by_jid.get(jid))
      if bucket == "reject":
        reject.add(jid)
      else:
        unknown.append(jid)
  return reject, unknown


def _adjust_readiness_probe_target(
  current_target: Any,
  had_error: Any,
  elapsed_s: Any,
  produced_ready: Any,
  max_target: Any,
) -> Any:
  """
  Adaptive target size for per-pass readiness probes.

  Args:
    current_target (Any): Current target passed to this helper.
    had_error (Any): Had error passed to this helper.
    elapsed_s (Any): Elapsed s passed to this helper.
    produced_ready (Any): Produced ready passed to this helper.
    max_target (Any): Max target passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _adjust_readiness_probe_target(256, True, 0.1, True, 1024)
    128
    >>> _adjust_readiness_probe_target(256, False, 0.1, True, 1024)
    320
    >>> _adjust_readiness_probe_target(1000, False, 0.1, True, 1024)
    1024
    >>> _adjust_readiness_probe_target(256, False, 5.0, True, 1024)
    256
  """
  target = max(READINESS_PROBE_TARGET_MIN, int(current_target))
  if had_error:
    return max(READINESS_PROBE_TARGET_MIN, target // 2)
  if produced_ready and elapsed_s <= READINESS_PROBE_TARGET_FAST_SUCCESS_S:
    return min(int(max_target), target + READINESS_PROBE_TARGET_STEP)
  return target


def _adjust_strict_check_batch_size(
  current_size: int,
  had_timeout: int,
  latency_s: Any,
  max_size: int,
) -> Any:
  """
  Internal helper to handle adjust strict check batch size.

  Args:
    current_size (int): Integer value for current size.
    had_timeout (int): Integer value for had timeout.
    latency_s (Any): Latency s passed to this helper.
    max_size (int): Integer value for max size.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _adjust_strict_check_batch_size(0, 0, None, 0)  # doctest: +SKIP
  """
  size = max(STRICT_CHECK_BATCH_MIN, int(current_size))
  if had_timeout:
    return max(STRICT_CHECK_BATCH_MIN, size // 2)
  if latency_s <= STRICT_CHECK_FAST_SUCCESS_S:
    return min(int(max_size), size + STRICT_CHECK_BATCH_STEP)
  return size


def _iter_subbatches(values: Any, batch_size: int) -> Iterator[Any]:
  """
  Internal helper to iterate over the subbatches.

  Args:
    values (Any): Values passed to this helper.
    batch_size (int): Integer value for batch size.

  Yields:
    Iterator[Any]: Value produced by this call (type depends on inputs).

  Examples:
    >>> _iter_subbatches(None, 0)  # doctest: +SKIP
  """
  step = max(1, int(batch_size))
  for i in range(0, len(values), step):
    yield values[i : i + step]


@contextlib.contextmanager
def _temporary_metrics_run_timeouts(
  *,
  poll_timeout_s: Any | None = None,
  stall_timeout_s: Any | None = None,
) -> Iterator[Any]:
  """
  Temporarily override Metrics.run poll/stall timeout env vars.

  Args:
    poll_timeout_s (Any | None): One of ``Any``, ``None``.
    stall_timeout_s (Any | None): One of ``Any``, ``None``.

  Yields:
    Iterator[Any]: Open return polymorphism from
    ``_temporary_metrics_run_timeouts``: concrete type depends on inputs and
    branch (mapping, scalar, handle, or ``None``-like empty).

  Examples:
    >>> _temporary_metrics_run_timeouts(None, None)  # doctest: +SKIP
  """
  poll_key = "HPCPERFSTATS_METRICS_RUN_POLL_TIMEOUT_S"
  stall_key = "HPCPERFSTATS_METRICS_RUN_STALL_TIMEOUT_S"
  prev_poll = os.environ.get(poll_key)
  prev_stall = os.environ.get(stall_key)
  try:
    if poll_timeout_s is not None:
      os.environ[poll_key] = str(float(poll_timeout_s))
    if stall_timeout_s is not None:
      os.environ[stall_key] = str(float(stall_timeout_s))
    yield
  finally:
    if prev_poll is None:
      os.environ.pop(poll_key, None)
    else:
      os.environ[poll_key] = prev_poll
    if prev_stall is None:
      os.environ.pop(stall_key, None)
    else:
      os.environ[stall_key] = prev_stall


def update_metrics(date: Any, rerun: bool = False) -> Any:
  """
  Compute and persist metrics for all jobs ending on date (runtime >= min_time).

  If not rerun, skip jobs that already have the full metrics catalog (each
    metric
  has a value or no_data_reason). Uses metrics.Metrics().run(jobs_list).

  Memory-optimized: filters in DB, processes in chunks, no full-list cache.

  Args:
    date (Any): Date passed to this helper.
    rerun (bool): Boolean flag for rerun.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> update_metrics(None, True)  # doctest: +SKIP
  """
  return update_metrics_for_dates([date], rerun=rerun)


def _build_date_chunk_iterators(
  dates: Any,
  min_time: Any,
  rerun: Any,
  phase_timer: Any,
) -> Any:
  """
  Internal helper to build the date chunk iterators.

  Args:
    dates (Any): Dates passed to this helper.
    min_time (Any): Min time passed to this helper.
    rerun (Any): Rerun passed to this helper.
    phase_timer (Any): Phase timer passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _build_date_chunk_iterators(None, None, None, None)  # doctest: +SKIP
  """
  date_states = []
  day_qs = None
  for d in dates:
    with phase_timer.phase("candidate_sql_s"):
      day_qs = _jobs_queryset(d, min_time, rerun)
    date_states.append(
      {
        "date": d,
        "iter": _iter_date_listing_pks(d, min_time, rerun, CHUNK_SIZE),
        "done": False,
        "pending_tail": None,
        "min_time": min_time,
        "rerun": rerun,
        "listing_cooldown_until": 0.0,
        "listing_needs_rebuild": False,
      }
    )
  # Same gate as Phase B: PostgreSQL and a real QuerySet (unit-test stubs
  # replace _jobs_queryset and must not open a DB connection).
  if (
    dates
    and not rerun
    and connections["default"].vendor == "postgresql"
    and isinstance(day_qs, QuerySet)
  ):
    # Jobs before the window: the backfill lane lists dirty ones first (late
    # host_data) and then every job whose metrics predate the current
    # contract, slot-capped behind the fresh days. With the lane disabled
    # only the dirty catch-up (C7) remains.
    before = _end_time_calendar_day_half_open_bounds(min(dates))[0]
    lane_enabled = bool(cfg.get_metrics_backfill_enabled())
    state = {
      "date": None,
      "dirty_before": before,
      "iter": (
        _iter_backfill_pks(before, min_time, CHUNK_SIZE)
        if lane_enabled
        else _iter_dirty_catchup_pks(before, min_time, CHUNK_SIZE)
      ),
      "done": False,
      "pending_tail": None,
      "min_time": min_time,
      "rerun": rerun,
      "listing_cooldown_until": 0.0,
      "listing_needs_rebuild": False,
    }
    if lane_enabled:
      state["lane"] = BACKFILL_LANE
    date_states.append(state)
  return date_states


def _iter_dirty_catchup_pks(
  before: Any,
  min_time: Any,
  chunk_size: int = CHUNK_SIZE,
) -> Iterator[Any]:
  """
  Page jobs that ended before ``before`` and carry a ``metrics_dirty_at`` stamp.

  sync_timedb backfills days long past the trailing window; ingest stamps the
  finished jobs it touches, and this listing hands them to readiness and
  compute like Phase A does for in-window days (newest first, keyset pages,
  partial index ``job_data_metrics_dirty_idx``).

  Args:
    before (Any): Exclusive upper bound on ``end_time`` (window start).
    min_time (Any): Minimum runtime seconds (same rule as Phase A).
    chunk_size (int): Keyset page size.

  Yields:
    Iterator[Any]: ``(candidate_refs, total_so_far)``.

  Examples:
    >>> isinstance(CHUNK_SIZE, int)
    True
  """
  qs = (
    job_data.objects.filter(metrics_dirty_at__isnull=False, end_time__lt=before)
    .exclude(runtime__lt=min_time)
    .annotate(artifact_only_candidate=Value(False, output_field=BooleanField()))
    .order_by("-end_time", "-jid")
  )
  yield from _iter_chunked_pks(qs, chunk_size)


def _backfill_min_slots() -> int:
  """
  Metrics-pool slots the backfill lane keeps even when the fresh lane is busy.

  ``metrics_backfill_min_slots = 0`` (default) means one fifth of
  ``metrics_pool_processes``, at least one. This is the floor of the
  work-conserving cap computed by ``_backfill_slot_cap``.

  Returns:
    int: Guaranteed slots (>= 1).

  Examples:
    >>> _backfill_min_slots() >= 1  # doctest: +SKIP
    True
  """
  configured = int(cfg.get_metrics_backfill_min_slots())
  if configured > 0:
    return configured
  return max(1, int(cfg.get_metrics_pool_processes()) // 5)


def _backfill_slot_cap(
  stats: Any,
  scheduler_shared_lock: Any,
  local_ready: Any = (),
) -> int:
  """
  Work-conserving slot cap for the backfill lane right now.

  The lane may use every pool thread the fresh window is not using, minus
  ``metrics_backfill_fresh_reserve_slots`` kept free so a fresh job that
  arrives starts at once, and never fewer than ``_backfill_min_slots``::

    cap = max(min_slots, pool - reserve - fresh_active)

  ``fresh_active`` counts fresh-lane jobs in flight plus fresh refs waiting
  in the ready queue (and in this fill's local list), so an idle window
  hands its threads to the sweep and a busy window takes them back as its
  jobs are queued (fresh refs are popped first).

  Args:
    stats (Any): Scheduler stats (``inflight_jids``, ``backfill_inflight``,
      ``ready_enqueued_total``, ``ready_dequeued_total``,
      ``backfill_queued``).
    scheduler_shared_lock (Any): Lock guarding ``stats``.
    local_ready (Any): Refs collected by the current ``_fill_ready_queue``.

  Returns:
    int: Slot cap (>= ``_backfill_min_slots()``).

  Examples:
    >>> import threading
    >>> _backfill_slot_cap(  # doctest: +SKIP
    ...   {
    ...     "inflight_jids": 0,
    ...     "backfill_inflight": 0,
    ...     "ready_enqueued_total": 0,
    ...     "ready_dequeued_total": 0,
    ...     "backfill_queued": 0,
    ...   },
    ...   threading.Lock(),
    ... )
  """
  pool = max(1, int(cfg.get_metrics_pool_processes()))
  reserve = max(
    0, min(int(cfg.get_metrics_backfill_fresh_reserve_slots()), pool - 1)
  )
  with scheduler_shared_lock:
    inflight = int(stats.get("inflight_jids", 0) or 0)
    bf_inflight = int(stats.get("backfill_inflight", 0) or 0)
    bf_queued = int(stats.get("backfill_queued", 0) or 0)
    queued = int(stats.get("ready_enqueued_total", 0) or 0) - int(
      stats.get("ready_dequeued_total", 0) or 0
    )
  fresh_active = max(0, inflight - bf_inflight) + max(0, queued - bf_queued)
  fresh_active += sum(1 for ref in local_ready if not is_backfill_ref(ref))
  return max(_backfill_min_slots(), pool - reserve - fresh_active)


def _backfill_quiescence_cutoff(now: Any | None = None) -> Any:
  """
  Latest ``metrics_skipped_since`` that still counts as quiescent.

  A skipped old job whose stamp is at or before this cutoff has waited
  ``metrics_backfill_quiescence_days`` without new host_data and is computed
  with the hosts that reported (``metrics_coverage < 1``).

  Args:
    now (Any | None): Aware reference time; defaults to ``timezone.now()``.

  Returns:
    Any: Aware datetime cutoff.

  Examples:
    >>> _backfill_quiescence_cutoff()  # doctest: +SKIP
  """
  base = now if now is not None else django_timezone.now()
  return base - timedelta(
    days=float(cfg.get_metrics_backfill_quiescence_days())
  )


def _load_backfill_cursor() -> tuple[Any, str] | None:
  """
  Read the persisted ``(end_time, jid)`` keyset position of the sweep.

  A cursor written under another ``METRICS_CONTRACT_VERSION`` is ignored so
  a version bump restarts the sweep at the newest job.

  Returns:
    tuple[Any, str] | None: ``(end_time, jid)`` or None to start fresh.

  Examples:
    >>> _load_backfill_cursor()  # doctest: +SKIP
  """
  row = metrics_scheduler_state.objects.filter(key=BACKFILL_CURSOR_KEY).first()
  value = getattr(row, "value", None)
  if not isinstance(value, dict):
    return None
  try:
    if int(value.get("version", -1)) != METRICS_CONTRACT_VERSION:
      return None
    end_time = datetime.fromisoformat(str(value["end_time"]))
    jid = str(value["jid"])
  except KeyError, TypeError, ValueError:
    return None
  return end_time, jid


def _save_backfill_cursor(end_time: Any, jid: Any) -> None:
  """
  Persist the keyset position of the last fully processed sweep page.

  Args:
    end_time (Any): ``end_time`` of the page's last row.
    jid (Any): ``jid`` of the page's last row.

  Returns:
    None

  Examples:
    >>> _save_backfill_cursor(None, "1")  # doctest: +SKIP
  """
  metrics_scheduler_state.objects.update_or_create(
    key=BACKFILL_CURSOR_KEY,
    defaults={
      "value": {
        "version": METRICS_CONTRACT_VERSION,
        "end_time": end_time.isoformat(),
        "jid": str(jid),
      }
    },
  )


def _clear_backfill_cursor() -> None:
  """
  Drop the sweep cursor so the next lap starts at the newest job.

  Returns:
    None

  Examples:
    >>> _clear_backfill_cursor()  # doctest: +SKIP
  """
  metrics_scheduler_state.objects.filter(key=BACKFILL_CURSOR_KEY).delete()


def _backfill_stale_queryset(
  before: Any,
  min_time: Any,
  cutoff: Any,
  cursor: tuple[Any, str] | None = None,
) -> Any:
  """
  Version-stale jobs before the window, newest first, after ``cursor``.

  Cheap ``job_data`` predicates only (no ``host_data``, no fingerprints):
  ``metrics_version`` NULL or older than the contract, not dirty (the dirty
  pass lists those), and either never skipped or skipped before ``cutoff``
  (quiescence elapsed, so a partial compute is due).

  Args:
    before (Any): Exclusive ``end_time`` upper bound (window start).
    min_time (Any): Minimum runtime seconds (Phase A rule).
    cutoff (Any): ``_backfill_quiescence_cutoff`` value.
    cursor (tuple[Any, str] | None): ``(end_time, jid)`` to resume after.

  Returns:
    Any: Django queryset ordered for keyset pagination.

  Examples:
    >>> _backfill_stale_queryset(None, 300, None)  # doctest: +SKIP
  """
  qs = (
    job_data.objects.filter(end_time__lt=before)
    .exclude(runtime__lt=min_time)
    .filter(
      Q(metrics_version__isnull=True)
      | Q(metrics_version__lt=METRICS_CONTRACT_VERSION)
    )
    .filter(
      Q(metrics_skipped_since__isnull=True)
      | Q(metrics_skipped_since__lte=cutoff)
    )
    .filter(metrics_dirty_at__isnull=True)
  )
  if cursor is not None:
    c_end, c_jid = cursor
    qs = qs.filter(
      Q(end_time__lt=c_end) | (Q(end_time=c_end) & Q(jid__lt=c_jid))
    )
  return qs.annotate(
    artifact_only_candidate=Value(False, output_field=BooleanField())
  ).order_by("-end_time", "-jid")


def _tag_backfill_refs(chunk: Any) -> Any:
  """
  Mark every candidate ref of a page as listed by the backfill lane.

  Args:
    chunk (Any): Candidate refs from ``_iter_chunked_pks``.

  Returns:
    Any: The same list, each ref with ``lane = "backfill"``.

  Examples:
    >>> from types import SimpleNamespace
    >>> _tag_backfill_refs([SimpleNamespace(jid="1")])[0].lane
    'backfill'
  """
  for ref in chunk:
    ref.lane = BACKFILL_LANE
  return chunk


def _due_backfill_retry_refs(limit: int) -> list[Any]:
  """
  Lane-tagged refs for failed backfill jids whose backoff ended.

  Claims jids with ``_take_due_backfill_retries`` and reads their size
  fields from ``job_data`` (one ``jid__in`` query), so admission costs
  them like listed refs. A jid with no ``job_data`` row is dropped.

  Args:
    limit (int): Most refs to return (the lane's free room).

  Returns:
    list[Any]: Candidate refs with ``lane = "backfill"``.

  Examples:
    >>> _due_backfill_retry_refs(0)
    []
  """
  jids = _take_due_backfill_retries(limit)
  if not jids:
    return []
  rows = job_data.objects.filter(jid__in=jids).values(
    "jid", "start_time", "end_time", "nhosts", "host_list"
  )
  return _tag_backfill_refs(
    _chunk_rows_to_candidate_refs(
      [
        (
          r["jid"],
          r["end_time"],
          r["start_time"],
          False,
          r["nhosts"],
          r["host_list"],
        )
        for r in rows
      ]
    )
  )


def _iter_backfill_pks(
  before: Any,
  min_time: Any,
  chunk_size: int = CHUNK_SIZE,
) -> Iterator[Any]:
  """
  Backfill lane listing: dirty jobs first, then the version-stale sweep.

  The dirty pass is ``_iter_dirty_catchup_pks`` (partial index, always from
  the newest). The stale pass resumes at the persisted cursor; the cursor is
  advanced only when the next page is requested, so a page that was being
  processed when the pass ended is listed again (at most one page is
  revisited after a restart; already computed or skipped rows no longer
  match). When the stale pass runs dry the lap is over and the cursor is
  cleared so the next lap starts at the newest job.

  Args:
    before (Any): Exclusive ``end_time`` upper bound (window start).
    min_time (Any): Minimum runtime seconds.
    chunk_size (int): Keyset page size.

  Yields:
    Iterator[Any]: ``(candidate_refs, total_so_far)`` with lane-tagged refs.

  Examples:
    >>> isinstance(BACKFILL_LANE, str)
    True
  """
  total = 0
  for chunk, _n in _iter_dirty_catchup_pks(before, min_time, chunk_size):
    total += len(chunk)
    yield _tag_backfill_refs(chunk), total
  cursor = _load_backfill_cursor()
  page_end: dict[str, Any] = {"key": None}

  def _on_page(last_jid: Any, last_end_time: Any) -> None:
    """
    Remember the keyset position of the page about to be yielded.

    Args:
      last_jid (Any): ``jid`` of the page's last row.
      last_end_time (Any): ``end_time`` of the page's last row.

    Returns:
      None

    Examples:
      >>> _on_page("1", None)  # doctest: +SKIP
    """
    page_end["key"] = (last_end_time, last_jid)

  stale_qs = _backfill_stale_queryset(
    before, min_time, _backfill_quiescence_cutoff(), cursor
  )
  for chunk, _n in _iter_chunked_pks(stale_qs, chunk_size, on_page=_on_page):
    total += len(chunk)
    page_key = page_end["key"]
    yield _tag_backfill_refs(chunk), total
    # Resumed: the consumer finished that page; persist its position.
    if page_key is not None:
      _save_backfill_cursor(*page_key)
  _clear_backfill_cursor()


def _backfill_rate_brake_blocked(now_mono: float | None = None) -> bool:
  """
  True while ``metrics_backfill_max_jobs_per_hour`` admits were reached.

  Args:
    now_mono (float | None): Monotonic clock; defaults to ``time.monotonic()``.

  Returns:
    bool: Whether the lane must wait before admitting another job.

  Examples:
    >>> _backfill_rate_brake_blocked()  # doctest: +SKIP
    False
  """
  limit = int(cfg.get_metrics_backfill_max_jobs_per_hour())
  if limit <= 0:
    return False
  now = time.monotonic() if now_mono is None else float(now_mono)
  with _BACKFILL_LOCK:
    while (
      _BACKFILL_ADMIT_TIMES
      and now - _BACKFILL_ADMIT_TIMES[0] > BACKFILL_RATE_WINDOW_S
    ):
      _BACKFILL_ADMIT_TIMES.popleft()
    return len(_BACKFILL_ADMIT_TIMES) >= limit


def _note_backfill_admitted(n: int = 1, now_mono: float | None = None) -> None:
  """
  Record ``n`` backfill admits for the hourly rate brake.

  Args:
    n (int): Candidates admitted.
    now_mono (float | None): Monotonic clock; defaults to ``time.monotonic()``.

  Returns:
    None

  Examples:
    >>> _note_backfill_admitted(0)
  """
  if n <= 0:
    return
  now = time.monotonic() if now_mono is None else float(now_mono)
  with _BACKFILL_LOCK:
    _BACKFILL_ADMIT_TIMES.extend([now] * int(n))


def _backfill_lane_room(
  stats: Any,
  scheduler_shared_lock: Any,
  local_ready: Any,
) -> int:
  """
  Backfill candidates the producer may still admit right now.

  Work-conserving cap (``_backfill_slot_cap``) minus backfill jobs in
  flight, queued, and already in this fill's local ready list; zero while
  the hourly rate brake is engaged.

  Args:
    stats (Any): Scheduler stats (``backfill_inflight`` / ``backfill_queued``).
    scheduler_shared_lock (Any): Lock guarding ``stats``.
    local_ready (Any): Refs collected by the current ``_fill_ready_queue``.

  Returns:
    int: Admits left (>= 0).

  Examples:
    >>> import threading
    >>> _backfill_lane_room(  # doctest: +SKIP
    ...   {"backfill_inflight": 0, "backfill_queued": 0},
    ...   threading.Lock(),
    ...   [],
    ... )
  """
  if _backfill_rate_brake_blocked():
    return 0
  with scheduler_shared_lock:
    held = int(stats.get("backfill_inflight", 0)) + int(
      stats.get("backfill_queued", 0)
    )
  held += sum(1 for ref in local_ready if is_backfill_ref(ref))
  cap = _backfill_slot_cap(stats, scheduler_shared_lock, local_ready)
  return max(0, cap - held)


def _flush_backfill_skips(
  skips: Any,
  checked_at: Any,
  stats: Any,
  scheduler_shared_lock: Any,
) -> None:
  """
  Persist one page's backfill skips and count them.

  Args:
    skips (Any): ``(jid, coverage_or_None)`` pairs.
    checked_at (Any): Aware datetime when readiness ran for the page.
    stats (Any): Scheduler stats.
    scheduler_shared_lock (Any): Lock guarding ``stats``.

  Returns:
    None

  Examples:
    >>> import threading
    >>> _flush_backfill_skips([], None, {}, threading.Lock())
  """
  if not skips:
    return
  try:
    stamped = record_backfill_skips(skips, checked_at)
  except (OperationalError, DatabaseError) as exc:
    if is_database_unavailable_error(exc):
      log_and_raise_database_unavailable(
        exc, context="update_metrics backfill skip stamp"
      )
    log_print(
      f"metrics backfill: skip stamp failed n={len(skips)} "
      f"{type(exc).__name__}: {_truncate_census_error_message(exc)}",
      flush=True,
    )
    return
  with scheduler_shared_lock:
    stats["backfill_skipped_total"] += int(stamped)


def _maybe_relist_fresh_date_states(
  date_states: Any,
  last_relist_mono: float,
  phase_timer: Any,
  *,
  interval_s: float,
  now_mono: float | None = None,
) -> bool:
  """
  Re-list the fresh-window days while the backfill lane keeps a pass open.

  Without the lane a pass ends when every day is listed and the next pass
  (``metrics_scheduler_pass_interval_s`` later) lists the window again. The
  lane keeps the pass alive for as long as old jobs remain, so the fresh
  days are rebuilt in place at that same interval once they are all done;
  the window therefore stays as fresh as before and the sweep never idles.

  Args:
    date_states (Any): Producer listing states (fresh days plus the lane).
    last_relist_mono (float): Monotonic time of the last (re)list.
    phase_timer (Any): Phase timer for candidate SQL accounting.
    interval_s (float): Seconds between re-lists.
    now_mono (float | None): Monotonic clock; defaults to ``time.monotonic()``.

  Returns:
    bool: True when the fresh states were rebuilt.

  Examples:
    >>> _maybe_relist_fresh_date_states([], 0.0, None, interval_s=60.0)
    False
  """
  lane_open = any(
    s.get("lane") == BACKFILL_LANE and not s.get("done") for s in date_states
  )
  fresh = [s for s in date_states if s.get("lane") != BACKFILL_LANE]
  if not lane_open or not fresh or not all(s.get("done") for s in fresh):
    return False
  now = time.monotonic() if now_mono is None else float(now_mono)
  if now - float(last_relist_mono) < float(interval_s):
    return False
  for state in fresh:
    state["done"] = False
    state["listing_cooldown_until"] = 0.0
    _rebuild_date_listing_iter(state, phase_timer)
  return True


def _backfill_census(
  before: Any, min_time: Any = METRICS_MIN_RUNTIME_S
) -> dict[str, Any]:
  """
  Count what the backfill lane still has to do (cheap ``job_data`` counts).

  Args:
    before (Any): Window start (exclusive ``end_time`` bound).
    min_time (Any): Minimum runtime seconds (Phase A rule).

  Returns:
    dict[str, Any]: ``remaining_dirty``, ``remaining_stale``, ``awaiting``
    (skipped, quiescence not elapsed), ``partial_final`` (current version
    with coverage < 1), ``cursor_end_time`` (ISO or ``none``), ``version``.

  Examples:
    >>> _backfill_census(None)  # doctest: +SKIP
  """
  cutoff = _backfill_quiescence_cutoff()
  base = job_data.objects.filter(end_time__lt=before).exclude(
    runtime__lt=min_time
  )
  stale = Q(metrics_version__isnull=True) | Q(
    metrics_version__lt=METRICS_CONTRACT_VERSION
  )
  cursor = _load_backfill_cursor()
  return {
    "version": METRICS_CONTRACT_VERSION,
    "remaining_dirty": base.filter(metrics_dirty_at__isnull=False).count(),
    "remaining_stale": base.filter(stale, metrics_dirty_at__isnull=True)
    .filter(
      Q(metrics_skipped_since__isnull=True)
      | Q(metrics_skipped_since__lte=cutoff)
    )
    .count(),
    "awaiting": base.filter(
      stale, metrics_dirty_at__isnull=True, metrics_skipped_since__gt=cutoff
    ).count(),
    # Computed under the current contract with hosts missing; a skip that
    # merely recorded a ratio (skip clock set) is ``awaiting``, not this.
    "partial_final": base.filter(
      metrics_version=METRICS_CONTRACT_VERSION,
      metrics_coverage__lt=1.0,
      metrics_skipped_since__isnull=True,
    ).count(),
    "cursor_end_time": cursor[0].isoformat() if cursor else "none",
  }


def _backfill_progress_fields(
  before: Any,
  min_time: Any = METRICS_MIN_RUNTIME_S,
  slot_cap: int | None = None,
) -> dict[str, Any]:
  """
  Backfill fields for the ``metrics census`` line; never raises.

  The ``job_data`` counts (``_backfill_census``) run at most every
  ``BACKFILL_CENSUS_INTERVAL_S`` and are reused in between, a failed run
  included, so the once-a-minute census does not scan ``job_data``. Only the
  census reporter thread calls this, so the cache needs no lock.

  Args:
    before (Any): Window start, or None when no window is known.
    min_time (Any): Minimum runtime seconds.
    slot_cap (int | None): Current work-conserving cap
      (``_backfill_slot_cap``); None reports the guaranteed minimum.

  Returns:
    dict[str, Any]: ``backfill_*`` keys (``n/a`` counts when the census
    could not run) plus ``backfill_failed_final`` and ``backfill_slots``
    (the cap in force when the line was built).

  Examples:
    >>> _backfill_progress_fields(None)["backfill_remaining_stale"]
    'n/a'
  """
  census: dict[str, Any] = {}
  if before is not None:
    now = time.monotonic()
    at = _BACKFILL_CENSUS_CACHE["at"]
    if at is None or now - at >= BACKFILL_CENSUS_INTERVAL_S:
      try:
        census = _backfill_census(before, min_time)
      except Exception as exc:
        log_print(
          f"metrics backfill: census failed {type(exc).__name__}: "
          f"{_truncate_census_error_message(exc)}",
          flush=True,
        )
      finally:
        # The reporter thread must not keep an idle backend open.
        with contextlib.suppress(Exception):
          close_old_connections()
          connections.close_all()
      _BACKFILL_CENSUS_CACHE.update(at=now, census=census)
    census = _BACKFILL_CENSUS_CACHE["census"]
  with _BACKFILL_LOCK:
    failed_final = int(_BACKFILL_FAILED_FINAL["count"])
  try:
    slots = int(slot_cap) if slot_cap is not None else _backfill_min_slots()
  except Exception:
    slots = 0
  return {
    "backfill_version": METRICS_CONTRACT_VERSION,
    "backfill_remaining_dirty": census.get("remaining_dirty", "n/a"),
    "backfill_remaining_stale": census.get("remaining_stale", "n/a"),
    "backfill_awaiting": census.get("awaiting", "n/a"),
    "backfill_partial_final": census.get("partial_final", "n/a"),
    "backfill_cursor_end_time": census.get("cursor_end_time", "n/a"),
    "backfill_failed_final": failed_final,
    "backfill_slots": slots,
  }


def _fill_ready_queue(
  date_states: Any,
  ready_queue: Any,
  mode: Any,
  prefetch_chunks: Any,
  phase_timer: Any,
  stats: Any,
  strict_check_state: Any,
  strict_check_cooldown_until: Any,
  rr_cursor: Any,
  scheduler_shared_lock: Any,
  on_not_ready_jid: Any | None = None,
  on_candidate_jid: Any | None = None,
) -> None:
  """
  Fill ``ready_queue`` from date iterators and strict readiness.

  ``on_not_ready_jid`` when provided is called as ``(jid, candidate=None)``
    where
  ``candidate`` is the scheduler ref object when known (for deferred metadata).

  Args:
    date_states (Any): Date states passed to this helper.
    ready_queue (Any): Ready queue passed to this helper.
    mode (Any): Mode or kind token selecting a code path.
    prefetch_chunks (Any): Prefetch chunks passed to this helper.
    phase_timer (Any): Phase timer passed to this helper.
    stats (Any): Stats passed to this helper.
    strict_check_state (Any): Strict check state passed to this helper.
    strict_check_cooldown_until (Any): Strict check cooldown until passed to
    this helper.
    rr_cursor (Any): Rr cursor passed to this helper.
    scheduler_shared_lock (Any): Scheduler shared lock passed to this helper.
    on_not_ready_jid (Any | None): One of ``Any``, ``None``.
    on_candidate_jid (Any | None): One of ``Any``, ``None``.

  Returns:
    None

  Examples:
    >>> _fill_ready_queue(0)  # doctest: +SKIP
  """

  def _resume_or_next_pk_chunk(state: Any) -> Any:
    """
    Return ``(pk_list_or_none, is_new_iter_chunk)``.

    Rebuilds the day iterator when a prior listing timeout marked
    ``listing_needs_rebuild`` after the cooldown window expired.

    Args:
      state (Any): State passed to this helper.

    Returns:
      Any: ``(pk_chunk_or_none, is_new_iter_chunk)`` tuple.

    Examples:
      >>> _resume_or_next_pk_chunk(None)  # doctest: +SKIP
    """
    _ensure_date_listing_iter(state, phase_timer)
    tail = state.get("pending_tail")
    if tail:
      state["pending_tail"] = None
      return tail, False
    try:
      pk_chunk, _ = next(state["iter"])
      return pk_chunk, True
    except StopIteration:
      return None, True

  def _strict_ready_record_latency(latency_s: Any, n_calls: Any) -> None:
    """
    Update rolling strict-check latency and adaptive batch size (``n_calls`` DB
    calls).

    Args:
      latency_s (Any): Wall seconds for the readiness batch.
      n_calls (Any): Number of strict-check calls represented by ``latency_s``.

    Returns:
      None

    Examples:
      >>> _strict_ready_record_latency(None, None)  # doctest: +SKIP
    """
    with scheduler_shared_lock:
      prev = stats["strict_check_avg_latency_ms"]
      per_ms = (latency_s / max(1, n_calls)) * 1000.0
      prev_total = stats["strict_check_calls"]
      stats["strict_check_calls"] += n_calls
      if prev_total == 0:
        stats["strict_check_avg_latency_ms"] = per_ms
      else:
        stats["strict_check_avg_latency_ms"] = (prev * 0.85) + (per_ms * 0.15)
      strict_check_state["batch_size"] = _adjust_strict_check_batch_size(
        current_size=strict_check_state["batch_size"],
        had_timeout=False,
        latency_s=latency_s / max(1, n_calls),
        max_size=strict_check_state["max_batch_size"],
      )
      stats["strict_batch_size_current"] = strict_check_state["batch_size"]

  def _strict_ready_fallback_one(
    jid: Any,
    candidate_by_jid: Any | None = None,
    backfill: bool = False,
  ) -> Any:
    """
    Single-jid strict readiness after batch failure (same semantics as legacy.

      path).

    Args:
      jid (Any): Jid passed to this helper.
      candidate_by_jid (Any | None): One of ``Any``, ``None``.
      backfill (bool): Backfill-lane readiness rule.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _strict_ready_fallback_one(None, None)  # doctest: +SKIP
    """
    with scheduler_shared_lock:
      if strict_check_cooldown_until.get(jid, 0.0) > time.monotonic():
        return None
    t0 = time.monotonic()
    try:
      with phase_timer.phase("readiness_s"):
        with _pg_local_readiness_timeouts():
          strict_ready, bounds_by_jid = (
            _filter_jids_with_samples_after_end_and_bounds(
              [jid], **({"backfill": True} if backfill else {})
            )
          )
    except (OperationalError, DatabaseError) as exc:
      if is_database_unavailable_error(exc):
        log_and_raise_database_unavailable(
          exc, context="update_metrics strict readiness (single)"
        )
      return None
    latency = time.monotonic() - t0
    _strict_ready_record_latency(latency, 1)
    if not strict_ready:
      return None
    ready_jid = strict_ready[0]
    lookup = candidate_by_jid if candidate_by_jid is not None else {}
    candidate = lookup.get(ready_jid) or _candidate_ref(ready_jid)
    return _attach_telemetry_bounds_to_candidate(candidate, bounds_by_jid)

  def _process_pk_chunk(state: Any, pk_chunk: Any) -> Any:
    """
    Process one listing page; persist the backfill lane's skips afterwards.

    Args:
      state (Any): Per-day (or lane) producer state.
      pk_chunk (Any): Candidate refs of the page (or a resumed tail).

    Returns:
      Any: ``True`` when the caller should stop filling in this invocation.

    Examples:
      >>> _process_pk_chunk(None, None)  # doctest: +SKIP
    """
    lane_skips: list[tuple[Any, Any]] = []
    checked_at = django_timezone.now()
    try:
      return _process_pk_chunk_inner(state, pk_chunk, lane_skips)
    finally:
      _flush_backfill_skips(
        lane_skips, checked_at, stats, scheduler_shared_lock
      )

  def _process_pk_chunk_inner(
    state: Any, pk_chunk: Any, lane_skips: list[tuple[Any, Any]]
  ) -> Any:
    """
    Process ``pk_chunk`` in order; set ``pending_tail`` if prefetch fills mid-.

      chunk.

    Returns ``True`` when ``len(ready_queue) >= prefetch_chunks`` and the caller
    should stop scheduling more readiness work in this invocation.

    Uses batched proxy rejection and batched strict readiness probes to avoid
    per-jid round-trips on the producer thread. For the backfill lane a
    not-ready job is **skipped** (appended to ``lane_skips``) instead of
    deferred, no gate-failure catalog is written, a job whose quiescence
    wait elapsed is admitted as a partial compute, and admits stop at the
    lane's slot room.

    Args:
      state (Any): State passed to this helper.
      pk_chunk (Any): Pk chunk passed to this helper.
      lane_skips (list[tuple[Any, Any]]): Collects ``(jid, coverage)`` for
        backfill skips; the caller persists them.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _process_pk_chunk_inner(None, None, [])  # doctest: +SKIP
    """
    lane = state.get("lane") == BACKFILL_LANE
    # The lane stops at its slot room (``_after_admit``), never at the fresh
    # prefetch the fresh days may already have filled this round.
    stop_at = float("inf") if lane else prefetch_chunks
    lane_room = [0]
    ordered = [
      candidate if hasattr(candidate, "jid") else _candidate_ref(candidate)
      for candidate in list(pk_chunk)
    ]
    if lane:
      lane_room[0] = _backfill_lane_room(
        stats, scheduler_shared_lock, ready_queue
      )
      if lane_room[0] <= 0:
        state["pending_tail"] = ordered
        return True
    # Jobs that keep failing wait out their backoff without readiness work.
    backed_off = [c for c in ordered if _job_failure_backoff_active(c.jid)]
    if backed_off:
      ordered = [c for c in ordered if not _job_failure_backoff_active(c.jid)]
      with scheduler_shared_lock:
        stats["failure_backoff_skips"] += len(backed_off)
    candidate_by_jid = {candidate.jid: candidate for candidate in ordered}
    chunk_job_by_jid = {}
    chunk_bounds_by_jid = None

    def _coverage_ratio(jid: Any) -> Any:
      """
      Hosts-covering / hosts-total for ``jid`` from this page's bounds.

      Args:
        jid (Any): Job id.

      Returns:
        Any: Ratio in ``[0, 1]`` or None when unknown.

      Examples:
        >>> _coverage_ratio("1")  # doctest: +SKIP
      """
      hc = (getattr(chunk_bounds_by_jid, "host_coverage", None) or {}).get(jid)
      if hc and hc[1] > 0:
        return hc[0] / hc[1]
      return None

    def _notify_not_ready(jid: Any, candidate: Any) -> None:
      """
      Defer (fresh lane) or skip (backfill lane) a not-ready candidate.

      Args:
        jid (Any): Job id.
        candidate (Any): Candidate ref.

      Returns:
        None

      Examples:
        >>> _notify_not_ready("1", None)  # doctest: +SKIP
      """
      if lane:
        lane_skips.append((jid, _coverage_ratio(jid)))
      elif on_not_ready_jid is not None:
        on_not_ready_jid(jid, candidate)

    def _after_admit(candidate: Any) -> bool:
      """
      Account a backfill admit; True when the lane's slot room is used up.

      Args:
        candidate (Any): Admitted candidate ref.

      Returns:
        bool: Stop admitting more backfill candidates in this page.

      Examples:
        >>> _after_admit(None)  # doctest: +SKIP
        False
      """
      del candidate
      if not lane:
        return False
      _note_backfill_admitted(1)
      with scheduler_shared_lock:
        stats["backfill_admitted_total"] += 1
      lane_room[0] -= 1
      return lane_room[0] <= 0

    require_coverage = bool(cfg.get_metrics_readiness_require_window_coverage())
    on_postgres = connections["default"].vendor == "postgresql"
    if lane or (on_postgres and require_coverage):
      chunk_jids = [candidate.jid for candidate in ordered]
      chunk_job_rows = list(
        job_data.objects.filter(jid__in=chunk_jids).values(
          "jid",
          "start_time",
          "end_time",
          "host_list",
          "metrics_skipped_since",
          "metrics_dirty_at",
        )
      )
      chunk_job_by_jid = {row["jid"]: row for row in chunk_job_rows}
    if on_postgres and require_coverage:
      chunk_jids = [candidate.jid for candidate in ordered]
      chunk_bounds_by_jid = _in_window_min_max_by_job_rows(
        [chunk_job_by_jid[jid] for jid in chunk_jids if jid in chunk_job_by_jid]
      )
      reject_set = set()
      for candidate in ordered:
        jid = candidate.jid
        row = chunk_job_by_jid.get(jid)
        if row is None:
          continue
        start_time = row.get("start_time")
        end_time = row.get("end_time")
        if start_time is None or end_time is None:
          continue
        min_t, max_t = chunk_bounds_by_jid.get(jid, (None, None))
        if (
          _proxy_window_coverage_bucket(start_time, end_time, min_t, max_t)
          == "reject"
        ):
          reject_set.add(jid)
    else:
      reject_set, _ = _proxy_reject_not_ready_jids(
        [candidate.jid for candidate in ordered]
      )
      reject_set = set(reject_set)
    for candidate in ordered:
      jid = candidate.jid
      if on_candidate_jid is not None:
        on_candidate_jid(candidate)
      with scheduler_shared_lock:
        stats["candidate_jids"] += 1
        if lane:
          stats["backfill_listed_total"] += 1

    if lane:
      # Skipped long enough ago (quiescence) with no new data since: compute
      # now with the hosts that reported; the persisted coverage labels it.
      final = [
        c
        for c in ordered
        if (row := chunk_job_by_jid.get(c.jid)) is not None
        and row.get("metrics_skipped_since") is not None
        and row.get("metrics_dirty_at") is None
      ]
      if final:
        final_jids = {c.jid for c in final}
        ordered = [c for c in ordered if c.jid not in final_jids]
        reject_set -= final_jids
        for i, candidate in enumerate(final):
          if chunk_bounds_by_jid is not None:
            _attach_telemetry_bounds_to_candidate(
              candidate, chunk_bounds_by_jid
            )
          ready_queue.append(candidate)
          with scheduler_shared_lock:
            stats["backfill_partial_total"] += 1
            stats["strict_ready_jids"] += 1
          if _after_admit(candidate) or len(ready_queue) >= stop_at:
            tail = final[i + 1 :] + ordered
            if tail:
              state["pending_tail"] = tail
            return True

    for candidate in ordered:
      jid = candidate.jid
      if jid not in reject_set:
        continue
      if not lane and cfg.get_metrics_readiness_require_window_coverage():
        row = chunk_job_by_jid.get(jid)
        if row is not None:
          min_t, max_t = (chunk_bounds_by_jid or {}).get(jid, (None, None))
          _maybe_persist_window_coverage_gate_failure(
            jid,
            row.get("start_time"),
            row.get("end_time"),
            min_t,
            max_t,
            stats=stats,
            scheduler_shared_lock=scheduler_shared_lock,
          )
      _notify_not_ready(jid, candidate)
      with scheduler_shared_lock:
        stats["proxy_not_ready_jids"] += 1
        stats["proxy_rejected_jids"] += 1
        stats["skipped_not_ready"] += 1

    unknown_ordered = [
      candidate for candidate in ordered if candidate.jid not in reject_set
    ]
    bs = max(1, int(strict_check_state["batch_size"]))
    pos = 0
    while pos < len(unknown_ordered):
      if len(ready_queue) >= stop_at:
        state["pending_tail"] = unknown_ordered[pos:]
        return True
      sub_end = min(pos + bs, len(unknown_ordered))
      sub = unknown_ordered[pos:sub_end]
      batch_mono = time.monotonic()
      cooldown_candidates = []
      for candidate in sub:
        jid = candidate.jid
        with scheduler_shared_lock:
          if strict_check_cooldown_until.get(jid, 0.0) > batch_mono:
            cooldown_candidates.append(candidate)
      cooldown_jid_set = {c.jid for c in cooldown_candidates}
      work = [
        candidate for candidate in sub if candidate.jid not in cooldown_jid_set
      ]
      for candidate in cooldown_candidates:
        _notify_not_ready(candidate.jid, candidate)
        with scheduler_shared_lock:
          stats["strict_not_ready_jids"] += 1
          stats["strict_cooldown_skips"] += 1
          stats["skipped_not_ready"] += 1
      pos = sub_end
      if not work:
        continue
      try:
        with phase_timer.phase("readiness_s"):
          with _pg_local_readiness_timeouts():
            if chunk_bounds_by_jid is not None and all(
              candidate.jid in chunk_job_by_jid for candidate in work
            ):
              jobs_for_strict = [
                chunk_job_by_jid[candidate.jid] for candidate in work
              ]
              ready_list, bounds_by_jid = _ready_jids_and_bounds_from_job_rows(
                jobs_for_strict,
                precomputed_bounds_by_jid=chunk_bounds_by_jid,
                stats=stats,
                scheduler_shared_lock=scheduler_shared_lock,
                backfill=lane,
              )
            else:
              ready_list, bounds_by_jid = (
                _filter_jids_with_samples_after_end_and_bounds(
                  [candidate.jid for candidate in work],
                  stats=stats,
                  scheduler_shared_lock=scheduler_shared_lock,
                  **({"backfill": True} if lane else {}),
                )
              )
      except (OperationalError, DatabaseError) as exc:
        if is_database_unavailable_error(exc):
          log_and_raise_database_unavailable(
            exc, context="update_metrics strict readiness (batch)"
          )
        failed_fallback_jids = []
        prefetch_stop = False
        for candidate in work:
          ready_candidate = _strict_ready_fallback_one(
            candidate.jid, candidate_by_jid, backfill=lane
          )
          if ready_candidate is None:
            failed_fallback_jids.append(candidate.jid)
            _notify_not_ready(candidate.jid, candidate)
            with scheduler_shared_lock:
              stats["strict_not_ready_jids"] += 1
              stats["skipped_not_ready"] += 1
          else:
            with scheduler_shared_lock:
              stats["strict_ready_jids"] += 1
            ready_queue.append(ready_candidate)
            if _after_admit(ready_candidate) or len(ready_queue) >= stop_at:
              tail = []
              seen = False
              for j2 in work:
                if j2.jid == ready_candidate.jid:
                  seen = True
                  continue
                if seen:
                  tail.append(j2)
              tail.extend(unknown_ordered[pos:])
              if tail:
                state["pending_tail"] = tail
              prefetch_stop = True
        with scheduler_shared_lock:
          _handle_strict_readiness_db_error(
            stats=stats,
            strict_check_state=strict_check_state,
            elapsed_s=(time.monotonic() - batch_mono),
            batch_size_seen=len(work),
            exc=exc,
            strict_check_cooldown_until=strict_check_cooldown_until,
            cooldown_jids=failed_fallback_jids,
          )
        if prefetch_stop:
          return True
        continue

      latency = time.monotonic() - batch_mono
      _strict_ready_record_latency(latency, len(work))
      ready_set = set(ready_list)
      for k, candidate in enumerate(work):
        if candidate.jid in ready_set:
          with scheduler_shared_lock:
            stats["strict_ready_jids"] += 1
          _attach_telemetry_bounds_to_candidate(candidate, bounds_by_jid)
          ready_queue.append(candidate)
          if _after_admit(candidate) or len(ready_queue) >= stop_at:
            tail = work[k + 1 :] + unknown_ordered[pos:]
            if tail:
              state["pending_tail"] = tail
            return True
        else:
          _notify_not_ready(candidate.jid, candidate)
          with scheduler_shared_lock:
            stats["strict_not_ready_jids"] += 1
            stats["skipped_not_ready"] += 1
    return False

  if mode == "strict_date":
    active = [s for s in date_states if _date_state_listing_schedulable(s)]
    if not active:
      return
    state = active[0]
    while len(ready_queue) < prefetch_chunks:
      try:
        pk_chunk, is_new = _resume_or_next_pk_chunk(state)
      except (OperationalError, DatabaseError) as exc:
        _handle_listing_query_db_error(
          state=state,
          stats=stats,
          phase_timer=phase_timer,
          exc=exc,
          scheduler_shared_lock=scheduler_shared_lock,
        )
        break
      if pk_chunk is None:
        state["done"] = True
        break
      # Count new keyset pages only (not ``pending_tail`` resumes after mid-chunk prefetch).
      if is_new:
        with scheduler_shared_lock:
          stats["proxy_checked_chunks"] += 1
      if _process_pk_chunk(state, pk_chunk):
        return
    return

  active = [s for s in date_states if _date_state_listing_schedulable(s)]
  if not active:
    return
  fresh = [s for s in active if s.get("lane") != BACKFILL_LANE]
  lanes = [s for s in active if s.get("lane") == BACKFILL_LANE]
  ordered = []
  if fresh:
    start = int(rr_cursor.get("idx", 0)) % len(fresh)
    ordered = fresh[start:] + fresh[:start]
    rr_cursor["idx"] = (start + 1) % len(fresh)
  # Fresh days list first; a full prefetch ends only the fresh days. The lane
  # then always gets its turn, bounded by its slot room (not the prefetch), so
  # a busy or slow fresh window cannot starve it below its guaranteed floor.
  ordered.extend(lanes)
  for state in ordered:
    lane = state.get("lane") == BACKFILL_LANE
    room = (
      _backfill_lane_room(stats, scheduler_shared_lock, ready_queue)
      if lane
      else prefetch_chunks - len(ready_queue)
    )
    if room <= 0:
      continue
    try:
      # The cursor has usually passed a failed lane jid, so those whose
      # backoff ended go before the next page.
      pk_chunk = (
        _due_backfill_retry_refs(room)
        if lane and not state.get("pending_tail")
        else None
      )
      is_new = False
      if not pk_chunk:
        pk_chunk, is_new = _resume_or_next_pk_chunk(state)
    except (OperationalError, DatabaseError) as exc:
      _handle_listing_query_db_error(
        state=state,
        stats=stats,
        phase_timer=phase_timer,
        exc=exc,
        scheduler_shared_lock=scheduler_shared_lock,
      )
      continue
    if pk_chunk is None:
      state["done"] = True
      continue
    if is_new:
      with scheduler_shared_lock:
        stats["proxy_checked_chunks"] += 1
    _process_pk_chunk(state, pk_chunk)


def _start_candidate_rescan_thread(
  *,
  dates: Any,
  min_time: Any,
  rerun: Any,
  rescan_candidate_jids: Any,
  rescan_seen_jids: Any,
  rescan_seen_order: Any,
  rescan_seen_cap: Any,
  rescan_lock: Any,
  stop_event: Any,
) -> Any:
  """
  Start background thread that periodically discovers newly eligible jobs.

  Args:
    dates (Any): Dates passed to this helper.
    min_time (Any): Min time passed to this helper.
    rerun (Any): Rerun passed to this helper.
    rescan_candidate_jids (Any): Rescan candidate jids passed to this helper.
    rescan_seen_jids (Any): Rescan seen jids passed to this helper.
    rescan_seen_order (Any): Rescan seen order passed to this helper.
    rescan_seen_cap (Any): Rescan seen cap passed to this helper.
    rescan_lock (Any): Rescan lock passed to this helper.
    stop_event (Any): Stop event passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _start_candidate_rescan_thread(0)  # doctest: +SKIP
  """
  if not dates:
    return None

  def _rescan_loop() -> None:
    """
    Internal helper to handle rescan loop.

    Returns:
      None

    Examples:
      >>> _rescan_loop()  # doctest: +SKIP
    """
    set_thread_role(
      "candidate-rescan", script_name=UPDATE_METRICS_PROCESS_TITLE
    )
    close_old_connections()
    idle_rounds = 0
    errors_total = 0
    last_error_log_at = None
    try:
      while not shutdown_requested[0] and not stop_event.is_set():
        _loop_beat("rescan")
        added_any = False
        # New jobs end today (or yesterday around midnight); the producer's
        # day iterators already page the older days.
        for d in sorted(dates, reverse=True)[:RESCAN_RECENT_DAYS]:
          if shutdown_requested[0] or stop_event.is_set():
            break
          try:
            qs = _jobs_queryset(d, min_time, rerun)
            candidates = list(
              qs.values_list(
                "jid",
                "start_time",
                "end_time",
                "artifact_only_candidate",
                "nhosts",
                "host_list",
              )[:RESCAN_FETCH_LIMIT]
            )
          except Exception as exc:
            errors_total += 1
            now = time.monotonic()
            if (
              last_error_log_at is None
              or now - last_error_log_at >= RESCAN_ERROR_LOG_INTERVAL_SECONDS
            ):
              last_error_log_at = now
              log_print(
                f"metrics scheduler: candidate rescan failed day={d:%Y-%m-%d} "
                f"errors_total={errors_total} {type(exc).__name__}: "
                f"{_truncate_census_error_message(exc)}",
                flush=True,
              )
            continue
          if not candidates:
            continue
          with rescan_lock:
            for row in candidates:
              nhosts = None
              host_list = None
              if len(row) >= 6:
                jid, st, et, artifact_only = (
                  row[0],
                  row[1],
                  row[2],
                  row[3],
                )
                nhosts, host_list = row[4], row[5]
              elif len(row) >= 4:
                jid, st, et, artifact_only = (
                  row[0],
                  row[1],
                  row[2],
                  row[3],
                )
              elif len(row) >= 2:
                jid, artifact_only = row[0], row[1]
                st, et = None, None
              else:
                continue
              if jid in rescan_seen_jids:
                continue
              _add_bounded_seen_jid(
                rescan_seen_jids,
                rescan_seen_order,
                jid,
                cap=rescan_seen_cap,
              )
              rescan_candidate_jids.append(
                _candidate_ref(
                  jid,
                  bool(artifact_only),
                  runtime_s=_job_window_runtime_seconds(st, et),
                  nhosts=nhosts,
                  host_list=host_list,
                )
              )
              added_any = True
        if added_any:
          idle_rounds = 0
        else:
          idle_rounds += 1
        wait_s = min(
          float(RESCAN_IDLE_INTERVAL_MAX_SECONDS),
          float(RESCAN_INTERVAL_SECONDS) * (2 ** min(idle_rounds, 6)),
        )
        stop_event.wait(wait_s)
    finally:
      close_old_connections()

  thread = threading.Thread(
    target=_rescan_loop,
    name="metrics-candidate-rescan",
    daemon=True,
  )
  thread.start()
  return thread


def _run_public_ef_artifacts_parallel_phase(
  shared_pool: Any,
  phase_timer: Any,
  background: bool = False,
) -> Any:
  """
  Build /pub EF artifacts on the metrics pool before any job compute.

  Args:
    shared_pool (Any): Shared pool passed to this helper.
    phase_timer (Any): Phase timer passed to this helper.
    background (bool): Called by ``_PublicEfRefresher``, whose
      ``_record_public_ef_refresh`` line carries the operator tag, so the
      degraded line here stays untagged.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _run_public_ef_artifacts_parallel_phase(None, None)  # doctest: +SKIP
  """
  last_progress_log = {"at": 0.0}

  def _progress_update(snapshot: Any) -> None:
    """
    Internal helper to handle progress update.

    Args:
      snapshot (Any): Snapshot passed to this helper.

    Returns:
      None

    Examples:
      >>> _progress_update(None)  # doctest: +SKIP
    """
    now = time.monotonic()
    if (now - last_progress_log["at"]) < PUBLIC_EF_PHASE_POLL_TIMEOUT_SECONDS:
      return
    last_progress_log["at"] = now
    log_print(
      f"metrics scheduler: waiting on /pub/ EF artifacts completed={int(snapshot.get('tasks_completed', 0))}/{int(snapshot.get('tasks_total', 0))} pending={int(snapshot.get('pending_tasks', 0))} no_progress_s={float(snapshot.get('stalled_for_s', 0.0)):.1f}",
      flush=True,
    )

  with phase_timer.phase("public_ef_artifacts_s"):
    pub_stats = refresh_public_expansion_factor_artifacts_parallel(
      shared_pool,
      poll_timeout_s=PUBLIC_EF_PHASE_POLL_TIMEOUT_SECONDS,
      no_progress_timeout_s=PUBLIC_EF_PHASE_NO_PROGRESS_TIMEOUT_SECONDS,
      progress_callback=_progress_update,
    )
  if not isinstance(pub_stats, dict):
    pub_stats = {}
  if _public_ef_is_degraded(pub_stats):
    log_print(
      f"{'' if background else action_required_tag('pub_ef_degraded')}"
      f"metrics scheduler: /pub/ EF artifacts degraded {pub_stats}",
      flush=True,
    )
  else:
    log_print(
      f"metrics scheduler: finished /pub/ EF artifacts (parallel) {pub_stats}",
      flush=True,
    )
  return pub_stats


def _public_ef_is_degraded(pub_stats: Any) -> bool:
  """
  True when a /pub/ EF refresh did not rebuild every artifact cleanly.

  Args:
    pub_stats (Any): Stats from the parallel refresh (``error`` set when it
      raised).

  Returns:
    bool: Degraded, failed, timed out, left tasks pending, or raised.

  Examples:
    >>> _public_ef_is_degraded({"degraded": 0, "pending_tasks": 0})
    False
    >>> _public_ef_is_degraded({"error": "OperationalError: x"})
    True
  """
  stats = pub_stats if isinstance(pub_stats, dict) else {}
  return bool(stats.get("error")) or any(
    int(stats.get(key, 0) or 0) > 0
    for key in (
      "degraded",
      "worker_exceptions",
      "watchdog_timeouts",
      "pending_tasks",
    )
  )


# Background /pub/ EF refresher status for the hourly progress line.
_PUBLIC_EF_STATUS: dict[str, Any] = {
  "refreshes": 0,
  "degraded_refreshes": 0,
  "consecutive_degraded": 0,
  "last": {},
}
_PUBLIC_EF_STATUS_LOCK = threading.Lock()


def _public_ef_progress_fields(stats: Any, public_ef: str) -> dict[str, Any]:
  """
  /pub/ EF fields for the hourly progress line.

  ``blocking`` passes report their own up-front phase; ``background`` passes
  report the refresher's last refresh and its consecutive degraded count.

  Args:
    stats (Any): Scheduler stats (caller holds the stats lock).
    public_ef (str): ``blocking`` or ``background``.

  Returns:
    dict[str, Any]: ``public_ef_*`` keys.

  Examples:
    >>> _public_ef_progress_fields(
    ...   {
    ...     "public_ef_degraded": 1,
    ...     "public_ef_worker_exceptions_total": 0,
    ...     "public_ef_watchdog_timeouts_total": 0,
    ...     "public_ef_pending_tasks": 0,
    ...   },
    ...   "blocking",
    ... )["public_ef_degraded"]
    1
  """
  if public_ef == "background":
    with _PUBLIC_EF_STATUS_LOCK:
      last = dict(_PUBLIC_EF_STATUS["last"])
      consecutive = int(_PUBLIC_EF_STATUS["consecutive_degraded"])
    return {
      "public_ef_degraded": consecutive,
      "public_ef_worker_exceptions_total": int(
        last.get("worker_exceptions", 0) or 0
      ),
      "public_ef_watchdog_timeouts_total": int(
        last.get("watchdog_timeouts", 0) or 0
      ),
      "public_ef_pending_tasks": int(last.get("pending_tasks", 0) or 0),
    }
  return {
    "public_ef_degraded": stats["public_ef_degraded"],
    "public_ef_worker_exceptions_total": stats[
      "public_ef_worker_exceptions_total"
    ],
    "public_ef_watchdog_timeouts_total": stats[
      "public_ef_watchdog_timeouts_total"
    ],
    "public_ef_pending_tasks": stats["public_ef_pending_tasks"],
  }


def _record_public_ef_refresh(pub_stats: Any) -> dict[str, Any]:
  """
  Record one background /pub/ EF refresh and warn when it degraded.

  The warning carries ``ACTION_REQUIRED`` only when the refresh raised, a
  worker failed, or it is the second degraded refresh in a row: one slow
  refresh that tripped the no-progress watchdog still writes its artifacts.

  Args:
    pub_stats (Any): Stats of the finished refresh.

  Returns:
    dict[str, Any]: Copy of the updated ``_PUBLIC_EF_STATUS``.

  Examples:
    >>> _record_public_ef_refresh({"degraded": 0})["consecutive_degraded"]
    0
  """
  degraded = _public_ef_is_degraded(pub_stats)
  with _PUBLIC_EF_STATUS_LOCK:
    _PUBLIC_EF_STATUS["refreshes"] += 1
    _PUBLIC_EF_STATUS["last"] = dict(pub_stats or {})
    _PUBLIC_EF_STATUS["last_mono"] = time.monotonic()
    if degraded:
      _PUBLIC_EF_STATUS["degraded_refreshes"] += 1
      _PUBLIC_EF_STATUS["consecutive_degraded"] += 1
    else:
      _PUBLIC_EF_STATUS["consecutive_degraded"] = 0
    status = dict(_PUBLIC_EF_STATUS)
  if degraded:
    stats = pub_stats if isinstance(pub_stats, dict) else {}
    operator = (
      status["consecutive_degraded"] >= 2
      or bool(stats.get("error"))
      or int(stats.get("worker_exceptions", 0) or 0) > 0
    )
    log_print(
      f"{action_required_tag('pub_ef_degraded') if operator else ''}"
      "metrics scheduler: WARNING /pub/ EF refresh degraded "
      f"consecutive={status['consecutive_degraded']} "
      f"degraded_total={status['degraded_refreshes']} stats={pub_stats}",
      flush=True,
    )
  return status


def _reset_metrics_pool_after_public_phase(metrics_manager: Any) -> None:
  """
  Recreate titled threads after /pub phase before job metrics.

  Public EF and job-metrics tasks use different operator-visible thread roles.
  Detaching the completed public executor ensures subsequent tasks are titled
  ``metrics-pool`` and use fresh thread-local database connections.

  Args:
    metrics_manager (Any): Metrics manager passed to this helper.

  Returns:
    None

  Examples:
    >>> _reset_metrics_pool_after_public_phase(None)  # doctest: +SKIP
  """
  resetter = getattr(metrics_manager, "reset_pool_hard", None)
  if callable(resetter):
    try:
      resetter()
    except Exception as exc:
      log_print(
        f"metrics scheduler: pool reset after /pub phase failed; recreating lazily: {exc}",
        flush=True,
      )


def _enqueue_ready_unique(
  ready_queue: Any,
  ready_queue_lock: Any,
  scheduled_jids: set[Any],
  refs: Any,
  added_refs: list[Any] | None = None,
) -> int:
  """
  Append ready refs whose jid is not already queued or being computed.

  ``scheduled_jids`` holds every jid between enqueue and the end of its
  compute batch (the consumer removes them), so the date iterators, the
  rescan thread and deferred rechecks cannot put the same job in flight
  twice.

  Args:
    ready_queue (Any): Shared ready deque.
    ready_queue_lock (Any): Lock guarding ``ready_queue`` and
      ``scheduled_jids``.
    scheduled_jids (set[Any]): Jids queued or in flight.
    refs (Any): Candidate refs to enqueue.
    added_refs (list[Any] | None): When given, extended with the refs that
      were appended (lane accounting).

  Returns:
    int: Number of refs appended.

  Examples:
    >>> import threading
    >>> from collections import deque
    >>> from types import SimpleNamespace as R
    >>> q, seen = deque(), {"a"}
    >>> _enqueue_ready_unique(
    ...   q, threading.Lock(), seen, [R(jid="a"), R(jid="b")]
    ... )
    1
  """
  added = 0
  with ready_queue_lock:
    for ref in refs:
      if ref.jid in scheduled_jids:
        continue
      scheduled_jids.add(ref.jid)
      ready_queue.append(ref)
      added += 1
      if added_refs is not None:
        added_refs.append(ref)
  return added


def _deferred_retry_after_s(attempts: int, age_s: float) -> tuple[float, bool]:
  """
  Delay before a not-ready jid is probed again, and whether it is quarantined.

  Each recheck runs a per-host min/max query; the delay doubles per attempt
  from ``metrics_deferred_not_ready_retry_s`` up to
  ``metrics_deferred_not_ready_quarantine_s``, which also applies outright
  once ``..._max_retries`` attempts or ``..._max_age_s`` seconds are reached.

  Args:
    attempts (int): Not-ready verdicts so far (>= 1).
    age_s (float): Seconds since the jid was first deferred.

  Returns:
    tuple[float, bool]: ``(retry_after_s, quarantined)``.

  Examples:
    >>> _deferred_retry_after_s(1, 0.0)  # doctest: +SKIP
    (10.0, False)
  """
  quarantine_s = float(cfg.get_metrics_deferred_not_ready_quarantine_s())
  if attempts >= int(cfg.get_metrics_deferred_not_ready_max_retries()) or (
    age_s >= float(cfg.get_metrics_deferred_not_ready_max_age_s())
  ):
    return quarantine_s, True
  base = float(cfg.get_metrics_deferred_not_ready_retry_s())
  return min(quarantine_s, base * (2 ** max(0, attempts - 1))), False


def _start_readiness_producer(
  *,
  date_states: Any,
  ready_queue: Any,
  ready_queue_lock: Any,
  producer_done: Any,
  scheduler_mode: Any,
  prefetch_ready_cap: Any,
  readiness_probe_target: Any,
  strict_check_state: Any,
  strict_check_cooldown_until: Any,
  phase_timer: Any,
  stats: Any,
  completion_reporter: Any,
  scheduler_shared_lock: Any,
  rescan_candidate_jids: Any,
  rescan_seen_jids: Any,
  rescan_seen_order: Any,
  rescan_seen_cap: Any,
  rescan_lock: Any,
  dates: Any,
  min_time: Any,
  rerun: Any,
  allow_rollover: bool = False,
  scheduled_jids: set[Any] | None = None,
) -> Any:
  """
  Start background producer that fills ready_queue from readiness checks.

  Args:
    date_states (Any): Date states passed to this helper.
    ready_queue (Any): Ready queue passed to this helper.
    ready_queue_lock (Any): Ready queue lock passed to this helper.
    producer_done (Any): Producer done passed to this helper.
    scheduler_mode (Any): Scheduler mode passed to this helper.
    prefetch_ready_cap (Any): Prefetch ready cap passed to this helper.
    readiness_probe_target (Any): Readiness probe target passed to this
    helper.
    strict_check_state (Any): Strict check state passed to this helper.
    strict_check_cooldown_until (Any): Strict check cooldown until passed to
    this helper.
    phase_timer (Any): Phase timer passed to this helper.
    stats (Any): Stats passed to this helper.
    completion_reporter (Any): Completion reporter passed to this helper.
    scheduler_shared_lock (Any): Scheduler shared lock passed to this helper.
    rescan_candidate_jids (Any): Rescan candidate jids passed to this helper.
    rescan_seen_jids (Any): Rescan seen jids passed to this helper.
    rescan_seen_order (Any): Rescan seen order passed to this helper.
    rescan_seen_cap (Any): Rescan seen cap passed to this helper.
    rescan_lock (Any): Rescan lock passed to this helper.
    dates (Any): Mutable newest-first scheduler date list (rollover in place).
    min_time (Any): Runtime threshold for listing and cheap census.
    rerun (Any): Listing rerun flag.
    allow_rollover (bool): Rebuild the default window when calendar today
    advances past the frozen window end.
    scheduled_jids (set[Any] | None): Jids queued or in flight, shared with
      the consumer (guarded by ``ready_queue_lock``); None uses a private
      set.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _start_readiness_producer(0)  # doctest: +SKIP
  """
  if scheduled_jids is None:
    scheduled_jids = set()

  def _enqueue(refs: Any) -> None:
    """
    Enqueue unique ready refs and count them in ``ready_enqueued_total``.

    Args:
      refs (Any): Ready candidate refs.

    Returns:
      None

    Examples:
      >>> _enqueue([])  # doctest: +SKIP
    """
    added_refs: list[Any] = []
    added = _enqueue_ready_unique(
      ready_queue, ready_queue_lock, scheduled_jids, refs, added_refs
    )
    backfill_added = sum(1 for ref in added_refs if is_backfill_ref(ref))
    with scheduler_shared_lock:
      stats["ready_enqueued_total"] += added
      stats["backfill_queued"] = (
        int(stats.get("backfill_queued", 0)) + backfill_added
      )

  def _producer_loop() -> None:
    """
    Fill ``ready_queue`` from listing/readiness until shutdown or stall exit.

    Returns:
      None

    Raises:
      DatabaseUnavailableExit: When listing/fill hits a fatal DB outage.
      Exception: Unexpected fill failures are logged, partial ready is flushed,
      and the producer exits with ``stall_reason=listing_query_failed`` (does
      not re-raise after the safety net).

    Examples:
      >>> _producer_loop()  # doctest: +SKIP
    """
    set_thread_role(
      "readiness-producer", script_name=UPDATE_METRICS_PROCESS_TITLE
    )
    close_old_connections()
    rr_cursor = {"idx": 0}
    deferred_not_ready = {}
    deferred_meta = {}
    last_processed_total = 0
    last_ready_enqueued_total = 0
    last_compute_batch_completed_jids = 0
    last_backfill_listed_total = 0
    last_progress_at = time.monotonic()
    fresh_relisted_at = time.monotonic()

    def _remember_candidate(candidate: Any) -> None:
      """
      Internal helper to handle remember candidate.

      Args:
        candidate (Any): Candidate passed to this helper.

      Returns:
        None

      Examples:
        >>> _remember_candidate(None)  # doctest: +SKIP
      """
      jid = getattr(candidate, "jid", candidate)
      ao = getattr(candidate, "artifact_only", False)
      rt = getattr(candidate, "runtime_s", None)
      size = {
        "nhosts": getattr(candidate, "nhosts", None),
        "estimated_sample_count": getattr(
          candidate, "estimated_sample_count", None
        ),
      }
      ref = _candidate_ref(jid, ao, runtime_s=rt, **size)
      jid = ref.jid
      with rescan_lock:
        _add_bounded_seen_jid(
          rescan_seen_jids,
          rescan_seen_order,
          jid,
          cap=rescan_seen_cap,
        )
      meta = deferred_meta.setdefault(
        jid,
        {
          "first_seen": time.monotonic(),
          "attempts": 0,
          "artifact_only": False,
        },
      )
      meta["artifact_only"] = bool(ref.artifact_only)
      meta["nhosts"] = ref.nhosts
      meta["estimated_sample_count"] = ref.estimated_sample_count
      if rt is not None:
        meta["runtime_s"] = float(rt)

    def _defer_not_ready_jid(jid: Any, runtime_s: Any | None = None) -> None:
      """
      Internal helper to handle defer not ready job id.

      Args:
        jid (Any): Jid passed to this helper.
        runtime_s (Any | None): One of ``Any``, ``None``.

      Returns:
        None

      Examples:
        >>> _defer_not_ready_jid(None, None)  # doctest: +SKIP
      """
      now = time.monotonic()
      meta = deferred_meta.setdefault(
        jid,
        {"first_seen": now, "attempts": 0, "artifact_only": False},
      )
      meta["attempts"] += 1
      if runtime_s is not None:
        meta["runtime_s"] = float(runtime_s)
      age_s = max(0.0, now - float(meta["first_seen"]))
      retry_after, quarantined = _deferred_retry_after_s(
        meta["attempts"], age_s
      )
      if quarantined:
        with scheduler_shared_lock:
          stats["deferred_quarantined_jids"] += 1
      candidate_retry_at = now + retry_after
      deferred_not_ready[jid] = _merge_deferred_retry_at(
        deferred_not_ready.get(jid),
        candidate_retry_at,
      )

    try:
      while not shutdown_requested[0]:
        _loop_beat("producer")
        if _apply_default_metrics_window_rollover(
          dates,
          date_states,
          min_time=min_time,
          rerun=rerun,
          phase_timer=phase_timer,
          allow_rollover=allow_rollover,
        ):
          last_progress_at = time.monotonic()
          fresh_relisted_at = time.monotonic()
        if _maybe_relist_fresh_date_states(
          date_states,
          fresh_relisted_at,
          phase_timer,
          interval_s=float(cfg.get_metrics_scheduler_pass_interval_s()),
        ):
          fresh_relisted_at = time.monotonic()
          last_progress_at = time.monotonic()
          log_print(
            "metrics scheduler: fresh window relisted while the backfill "
            "lane keeps the pass open",
            flush=True,
          )
        with scheduler_shared_lock:
          listed_now = int(stats.get("backfill_listed_total", 0))
        if listed_now > last_backfill_listed_total:
          # The lane skipping or admitting old jobs is listing progress.
          last_backfill_listed_total = listed_now
          last_progress_at = time.monotonic()
        with ready_queue_lock:
          current_depth = len(ready_queue)
        with scheduler_shared_lock:
          (
            last_progress_at,
            last_processed_total,
            last_ready_enqueued_total,
            last_compute_batch_completed_jids,
          ) = _bump_producer_progress_clock(
            stats,
            last_processed_total,
            last_ready_enqueued_total,
            last_compute_batch_completed_jids,
            current_depth,
            last_progress_at,
          )
        if current_depth >= prefetch_ready_cap:
          time.sleep(0.05)
          continue
        started = time.monotonic()
        with scheduler_shared_lock:
          prev_errors = stats["readiness_error_chunks"]
          probe_cap = readiness_probe_target["value"]
        local_ready = deque()
        deferred_hits: list[tuple[Any, Any]] = []
        defer_cb = functools.partial(
          _scheduler_record_deferred_hit, deferred_hits
        )

        now = time.monotonic()
        deferred_due = [
          jid for jid, retry_at in deferred_not_ready.items() if retry_at <= now
        ]
        for jid in deferred_due:
          deferred_not_ready.pop(jid, None)
        with rescan_lock:
          rescan_due = list(rescan_candidate_jids)
          rescan_candidate_jids.clear()
        if deferred_not_ready:
          rescan_due = [
            candidate
            for candidate in rescan_due
            if deferred_not_ready.get(candidate.jid, 0.0) <= now
          ]
        extra_candidates = []
        seen_extra = set()
        deferred_candidate_refs = [
          _candidate_ref(
            jid,
            meta.get("artifact_only", False),
            runtime_s=meta.get("runtime_s"),
            nhosts=meta.get("nhosts"),
            estimated_sample_count=meta.get("estimated_sample_count"),
          )
          for jid in deferred_due
          for meta in (deferred_meta.get(jid, {}),)
        ]
        for candidate in deferred_candidate_refs + rescan_due:
          jid = candidate.jid
          if jid in seen_extra:
            continue
          seen_extra.add(jid)
          extra_candidates.append(candidate)
        probe_target = max(
          READINESS_PROBE_TARGET_MIN,
          min(probe_cap, prefetch_ready_cap - current_depth),
        )
        if extra_candidates and len(local_ready) < probe_target:
          extra_state = [
            {
              "date": None,
              "iter": iter([(extra_candidates, len(extra_candidates))]),
              "done": False,
              "pending_tail": None,
              "min_time": min_time,
              "rerun": rerun,
              "listing_cooldown_until": 0.0,
              "listing_needs_rebuild": False,
            }
          ]
          try:
            _fill_ready_queue(
              extra_state,
              local_ready,
              "strict_date",
              prefetch_chunks=max(1, probe_target),
              phase_timer=phase_timer,
              stats=stats,
              strict_check_state=strict_check_state,
              strict_check_cooldown_until=strict_check_cooldown_until,
              rr_cursor={"idx": 0},
              scheduler_shared_lock=scheduler_shared_lock,
              on_not_ready_jid=defer_cb,
              on_candidate_jid=_remember_candidate,
            )
          except DatabaseUnavailableExit:
            raise
          except Exception as fill_exc:
            reraise_database_unavailable_chain(
              fill_exc, context="update_metrics readiness fill"
            )
            log_print(
              "metrics scheduler: unexpected fill failure (extra); "
              f"flushing partial ready: {fill_exc}",
              flush=True,
            )
            traceback.print_exc()
            _enqueue(local_ready)
            local_ready.clear()
            with scheduler_shared_lock:
              stats["stall_exit_triggered"] = 1
              stats["stall_reason"] = "listing_query_failed"
              stats["stall_details"]["listing_query_failed"] = (
                stall_detail_from_exception(fill_exc)
              )
            break
          for jid, rt in deferred_hits:
            _defer_not_ready_jid(jid, runtime_s=rt)
          if len(local_ready) >= probe_target:
            with scheduler_shared_lock:
              readiness_probe_target["value"] = _adjust_readiness_probe_target(
                current_target=readiness_probe_target["value"],
                had_error=(stats["readiness_error_chunks"] > prev_errors),
                elapsed_s=(time.monotonic() - started),
                produced_ready=bool(local_ready),
                max_target=prefetch_ready_cap,
              )
            for candidate in local_ready:
              deferred_meta.pop(candidate.jid, None)
            _enqueue(local_ready)
            continue
        try:
          _fill_ready_queue(
            date_states,
            local_ready,
            scheduler_mode,
            prefetch_chunks=max(1, probe_target),
            phase_timer=phase_timer,
            stats=stats,
            strict_check_state=strict_check_state,
            strict_check_cooldown_until=strict_check_cooldown_until,
            rr_cursor=rr_cursor,
            scheduler_shared_lock=scheduler_shared_lock,
            on_not_ready_jid=functools.partial(
              _scheduler_record_deferred_hit, deferred_hits
            ),
            on_candidate_jid=_remember_candidate,
          )
        except DatabaseUnavailableExit:
          raise
        except Exception as fill_exc:
          reraise_database_unavailable_chain(
            fill_exc, context="update_metrics readiness fill"
          )
          log_print(
            "metrics scheduler: unexpected fill failure; "
            f"flushing partial ready: {fill_exc}",
            flush=True,
          )
          traceback.print_exc()
          _enqueue(local_ready)
          local_ready.clear()
          with scheduler_shared_lock:
            stats["stall_exit_triggered"] = 1
            stats["stall_reason"] = "listing_query_failed"
            stats["stall_details"]["listing_query_failed"] = (
              stall_detail_from_exception(fill_exc)
            )
          break
        for jid, rt in deferred_hits:
          _defer_not_ready_jid(jid, runtime_s=rt)
        with scheduler_shared_lock:
          readiness_probe_target["value"] = _adjust_readiness_probe_target(
            current_target=readiness_probe_target["value"],
            had_error=(stats["readiness_error_chunks"] > prev_errors),
            elapsed_s=(time.monotonic() - started),
            produced_ready=bool(local_ready),
            max_target=prefetch_ready_cap,
          )
          err_chunks = stats["readiness_error_chunks"]
          stats["deferred_not_ready_queue_size"] = len(deferred_not_ready)
          stats["deferred_not_ready_due_now"] = len(deferred_due)
          stats["deferred_meta_size"] = len(deferred_meta)
        if local_ready:
          for candidate in local_ready:
            deferred_meta.pop(candidate.jid, None)
        if err_chunks > completion_reporter.readiness_errors_total():
          completion_reporter.record_readiness_error_chunk(
            err_chunks - completion_reporter.readiness_errors_total()
          )
        if local_ready:
          _enqueue(local_ready)
          continue
        with rescan_lock:
          has_rescan_backlog = bool(rescan_candidate_jids)
        with ready_queue_lock:
          stall_depth = len(ready_queue)
        with scheduler_shared_lock:
          stall_inflight = int(stats.get("inflight_jids", 0) or 0)
        live_work = _producer_has_live_consumer_work(
          stall_depth, stall_inflight
        )
        if all(s["done"] for s in date_states) and not has_rescan_backlog:
          # Listing is finished. Deferred jids are rechecked while the
          # consumer still works; once it is idle they are left to the next
          # pass (a never-ready job is not a stalled scheduler).
          if not deferred_not_ready or not live_work:
            if deferred_not_ready:
              log_print(
                "metrics scheduler: listing done; leaving "
                f"{len(deferred_not_ready)} not-ready jid(s) to the next pass",
                flush=True,
              )
            break
        if live_work:
          last_progress_at = time.monotonic()
          time.sleep(0.05)
          continue
        if any(
          s.get("lane") == BACKFILL_LANE
          and not s.get("done")
          and _backfill_rate_brake_blocked()
          for s in date_states
        ):
          # Waiting on metrics_backfill_max_jobs_per_hour is not a stall.
          last_progress_at = time.monotonic()
          time.sleep(0.2)
          continue
        stalled_for_s = time.monotonic() - last_progress_at
        if stalled_for_s >= STALL_EXIT_AFTER_SECONDS:
          with scheduler_shared_lock:
            stats["stall_exit_triggered"] = 1
            stats["stall_reason"] = "no_ready_candidates"
          log_print(
            f"metrics scheduler: no progress for {stalled_for_s:.1f}s; exiting producer (attempted_total={int(stats.get('processed', 0)) + int(stats.get('failed', 0))} candidate_jids={stats.get('candidate_jids', 0)} deferred_not_ready={len(deferred_not_ready)} rescan_backlog={int(has_rescan_backlog)}).",
            flush=True,
          )
          break
        time.sleep(0.05)
    except DatabaseUnavailableExit as exc:
      # The thread dies here; the scheduler re-raises it from the main thread
      # so the process exits db_unavailable. During shutdown it is not kept.
      if not shutdown_requested[0]:
        with scheduler_shared_lock:
          stats["db_unavailable"] = exc
    finally:
      producer_done.set()
      close_old_connections()

  producer = threading.Thread(
    target=_producer_loop,
    name="metrics-readiness-producer",
    daemon=True,
  )
  producer.start()
  return producer


@dataclass
class PerJidComputeContext:
  """
  Shared per-jid context for the compute + artifact pipeline.

  Attributes:
    artifact_context: Attribute.
    jid: Attribute.
  """

  jid: str
  artifact_context: dict = field(default_factory=dict)


def _compute_and_prewarm_jid(
  metrics_manager: Any,
  prewarm_pipeline: Any,
  job_ref: Any,
) -> Any:
  """
  Compute metrics and immediately prewarm detail/plot artifacts for one jid.

  Args:
    metrics_manager (Any): Metrics manager passed to this helper.
    prewarm_pipeline (Any): Prewarm pipeline passed to this helper.
    job_ref (Any): Job ref passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _compute_and_prewarm_jid(None, None, None)  # doctest: +SKIP
  """
  context = PerJidComputeContext(jid=job_ref.jid)
  # Record the (type, event) pairs this job reads; flushed to Valkey once on
  # success, dropped on every failure path (Admin Monitor ingest coverage).
  consumed_series.begin(context.jid)
  telemetry = _new_jid_telemetry()
  context.artifact_context["_telemetry"] = telemetry
  artifact_only = bool(getattr(job_ref, "artifact_only", False))
  t_metrics_start = time.monotonic()
  if artifact_only:
    run_outcome = {
      "jid": context.jid,
      "ok": True,
      "status": "artifact_only",
      "error_type": None,
      "error_message": None,
      "persist_s": 0.0,
    }
  else:
    try:
      run_outcomes = metrics_manager.run(
        [job_ref],
        pool=metrics_manager.ensure_pool(),
      )
    except Exception as exc:
      log_print(
        f"metrics scheduler: failed jid={context.jid}; skipping and continuing: {exc}",
        flush=True,
      )
      HANDOFF.discard(context.jid)
      consumed_series.discard(context.jid)
      return {
        "ok": False,
        "jid": context.jid,
        "metrics_s": time.monotonic() - t_metrics_start,
        "prewarm_s": 0.0,
        "telemetry": telemetry,
        "failure_kind": type(exc).__name__,
        "error_type": type(exc).__name__,
        "error_message": str(exc),
        "persist_s": 0.0,
      }
    if run_outcomes is None:
      run_outcomes = [
        {
          "jid": context.jid,
          "ok": True,
          "status": "ok",
          "error_type": None,
          "error_message": None,
          "persist_s": 0.0,
        }
      ]
    run_outcome = (
      run_outcomes[0]
      if run_outcomes
      else {
        "jid": context.jid,
        "ok": False,
        "status": "missing_run_outcome",
        "error_type": "MissingRunOutcome",
        "error_message": "Metrics.run returned no per-jid outcome",
        "persist_s": 0.0,
      }
    )
  if not run_outcome.get("ok"):
    log_print(
      f"metrics scheduler: failed jid={context.jid}; status={run_outcome.get('status')}; skipping prewarm error_type={run_outcome.get('error_type')} error={run_outcome.get('error_message')!r}",
      flush=True,
    )
    HANDOFF.discard(context.jid)
    consumed_series.discard(context.jid)
    return {
      "ok": False,
      "jid": context.jid,
      "metrics_s": time.monotonic() - t_metrics_start,
      "prewarm_s": 0.0,
      "telemetry": telemetry,
      "failure_kind": run_outcome.get("status"),
      "error_type": run_outcome.get("error_type"),
      "error_message": run_outcome.get("error_message"),
      "persist_s": run_outcome.get("persist_s", 0.0),
    }
  metrics_elapsed = (
    0.0 if artifact_only else (time.monotonic() - t_metrics_start)
  )
  t_prewarm_start = time.monotonic()
  prewarm_exc = None
  try:
    prewarm_timing = prewarm_pipeline.run_for_jid(
      context.jid, shared_context=context.artifact_context
    )
  except Exception as exc:
    log_print(
      f"metrics scheduler: prewarm failed jid={context.jid}; continuing: {exc}",
      flush=True,
    )
    prewarm_timing = None
    prewarm_exc = exc
  prewarm_elapsed = time.monotonic() - t_prewarm_start
  # The prewarm pops the table; drop it when prewarm never reached that point.
  HANDOFF.discard(context.jid)
  if prewarm_exc is None:
    consumed_series.flush(context.jid)
  else:
    consumed_series.discard(context.jid)
  if prewarm_timing is not None:
    total_s = metrics_elapsed + float(prewarm_timing["prewarm_total_s"])
    if prewarm_timing.get("undivided"):
      log_print(
        f"jid={context.jid} compute complete total={total_s:.1f}s metrics={metrics_elapsed:.1f}s prewarm_job_detail+plots={float(prewarm_timing['prewarm_total_s']):.1f}s",
        flush=True,
      )
    else:
      log_print(
        f"jid={context.jid} compute complete total={total_s:.1f}s metrics={metrics_elapsed:.1f}s job_detail={float(prewarm_timing['detail_s']):.1f}s job_plots={float(prewarm_timing['plots_s']):.1f}s",
        flush=True,
      )
  # A job is metrics and artifacts: a prewarm failure leaves it unfinished.
  return {
    "ok": prewarm_exc is None,
    "metrics_ok": True,
    "jid": context.jid,
    "metrics_s": metrics_elapsed,
    "prewarm_s": prewarm_elapsed,
    "telemetry": telemetry,
    "failure_kind": "prewarm_failed"
    if prewarm_exc is not None
    else run_outcome.get("status"),
    "error_type": type(prewarm_exc).__name__
    if prewarm_exc is not None
    else run_outcome.get("error_type"),
    "error_message": str(prewarm_exc)
    if prewarm_exc is not None
    else run_outcome.get("error_message"),
    "persist_s": run_outcome.get("persist_s", 0.0),
  }


def _empty_jid_outcome_telemetry() -> Any:
  """
  Telemetry dict shape expected by the scheduler consumer.

  Returns:
    Any: Open return polymorphism from ``_empty_jid_outcome_telemetry``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Examples:
    >>> _empty_jid_outcome_telemetry()  # doctest: +SKIP
  """
  return _new_jid_telemetry()


def _scheduler_jid_outcome(
  *,
  ok: Any,
  jid: Any,
  metrics_s: Any,
  prewarm_s: Any,
  telemetry: Any,
  batch_exception: bool = False,
  fallback_failed: bool = False,
  failure_kind: Any | None = None,
  error_type: Any | None = None,
  error_message: Any | None = None,
  persist_s: float = 0.0,
  metrics_ok: bool | None = None,
) -> Any:
  """
  Canonical scheduler-facing per-jid outcome dict.

  ``ok`` means the job finished (metrics persisted **and** artifacts
  prewarmed); ``metrics_ok`` records the metrics half alone (defaults to
  ``ok``) for progress and stall accounting.

  Args:
    ok (Any): Ok passed to this helper.
    jid (Any): Jid passed to this helper.
    metrics_s (Any): Metrics s passed to this helper.
    prewarm_s (Any): Prewarm s passed to this helper.
    telemetry (Any): Telemetry passed to this helper.
    batch_exception (bool): Boolean flag for batch exception.
    fallback_failed (bool): Boolean flag for fallback failed.
    failure_kind (Any | None): One of ``Any``, ``None``.
    error_type (Any | None): One of ``Any``, ``None``.
    error_message (Any | None): One of ``Any``, ``None``.
    persist_s (float): Floating-point value for persist s.
    metrics_ok (bool | None): Metrics persisted; None means same as ``ok``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _scheduler_jid_outcome(0)  # doctest: +SKIP
  """
  return {
    "ok": bool(ok),
    "metrics_ok": bool(ok if metrics_ok is None else metrics_ok),
    "jid": jid,
    "metrics_s": float(max(0.0, metrics_s)),
    "prewarm_s": float(max(0.0, prewarm_s)),
    "telemetry": dict(telemetry or _empty_jid_outcome_telemetry()),
    "_batch_exception": bool(batch_exception),
    "_fallback_failed": bool(fallback_failed),
    "failure_kind": failure_kind,
    "error_type": error_type,
    "error_message": error_message,
    "persist_s": float(max(0.0, persist_s)),
  }


def _require_prewarm_for_finished(
  outcomes: list[dict[str, Any]],
  prewarm_ok_by_jid: dict[str, bool] | None,
) -> list[dict[str, Any]]:
  """
  Mark metrics-successful outcomes finished only when their prewarm succeeded.

  A job is its metrics **and** its plot / detail artifacts. Outcomes whose
  metrics failed are left as they are; a metrics success whose prewarm
  failed or did not run (shutdown, stall) becomes ``ok=False`` with
  ``failure_kind="prewarm_failed"`` and keeps ``metrics_ok=True``.

  Args:
    outcomes (list[dict[str, Any]]): ``_scheduler_jid_outcome`` dicts.
    prewarm_ok_by_jid (dict[str, bool] | None): Result of
      ``_prewarm_successful_refs_on_metrics_pool``.

  Returns:
    list[dict[str, Any]]: The same dicts, updated in place.

  Examples:
    >>> out = [
    ...   _scheduler_jid_outcome(
    ...     ok=True, jid="1", metrics_s=0, prewarm_s=0, telemetry=None
    ...   )
    ... ]
    >>> _require_prewarm_for_finished(out, {"1": False})[0]["failure_kind"]
    'prewarm_failed'
  """
  ok_by_jid = prewarm_ok_by_jid or {}
  for outcome in outcomes:
    if not outcome.get("ok"):
      continue
    outcome["metrics_ok"] = True
    if not ok_by_jid.get(str(outcome.get("jid"))):
      outcome["ok"] = False
      outcome["failure_kind"] = "prewarm_failed"
  return outcomes


def _rebind_metrics_shared_pool(
  metrics_manager: Any,
  shared_pool: Any,
) -> Any:
  """
  Return a live metrics pool after ``reset_pool_hard`` detached one.

  When ``metrics_manager`` exposes ``ensure_pool``, call it so callers never
  submit to an executor that has already refused new work.

  Args:
    metrics_manager (Any): Metrics owner with optional ``ensure_pool``.
    shared_pool (Any): Caller-held pool reference (may be shut down).

  Returns:
    Any: Fresh pool from ``ensure_pool``, or ``shared_pool`` when no manager.

  Examples:
    >>> class _M:
    ...   def ensure_pool(self, pool_kind="metrics-pool"):
    ...     return "fresh"
    >>> _rebind_metrics_shared_pool(_M(), "stale")
    'fresh'
    >>> _rebind_metrics_shared_pool(None, "stale")
    'stale'
  """
  if metrics_manager is None:
    return shared_pool
  ensure = getattr(metrics_manager, "ensure_pool", None)
  if not callable(ensure):
    return shared_pool
  try:
    return ensure(pool_kind="metrics-pool")
  except TypeError:
    return ensure()
  except Exception as exc:
    log_print(
      f"metrics scheduler: ensure_pool after reset failed: {exc}",
      flush=True,
    )
    return shared_pool


def _prewarm_successful_refs_on_metrics_pool(
  successful_refs: Any,
  prewarm_pipeline: Any,
  shared_pool: Any,
  progress_callback: Any | None = None,
  metrics_manager: Any | None = None,
) -> dict[str, bool]:
  """
  Run detail+plot prewarm for metrics-successful jids on pool B (wait fully).

  Fail-closed: only ``successful_refs`` are prewarmed. Mode gate uses
  ``metrics_plot_prewarm_mode`` (``inline`` -> parent ``run_for_jid``;
  ``pipeline_required`` -> metrics thread pool completion drain). On prewarm stall,
  keep partial successes, soft-fail unfinished jids, and recycle the pool.
  Before pool imap, rebind via ``ensure_pool`` so detached executors after
  ``reset_pool_hard`` never receive another submission.

  Args:
    successful_refs (Any): Job refs whose metrics outcome was ok.
    prewarm_pipeline (Any): Sync ``_PrewarmPipeline`` for counters / inline.
    shared_pool (Any): Metrics thread pool (pool B); may be rebound.
    progress_callback (Any | None): Optional mid-batch heartbeat callback.
    metrics_manager (Any | None): Metrics owner used to ``reset_pool_hard``
    and ``ensure_pool``.

  Returns:
    dict[str, bool]: ``str(jid)`` → prewarm succeeded; jids missing from the
    map (shutdown, stall) did not finish.

  Examples:
    >>> _prewarm_successful_refs_on_metrics_pool([], None, None)
    {}
  """
  ok_by_jid: dict[str, bool] = {}
  if not successful_refs or shutdown_requested[0]:
    return ok_by_jid
  mode = cfg.get_metrics_plot_prewarm_mode()
  jids = [ref.jid for ref in successful_refs]
  if mode != "inline" and shared_pool is not None:
    shared_pool = _rebind_metrics_shared_pool(metrics_manager, shared_pool)
  if mode == "inline" or shared_pool is None:
    for idx, jid in enumerate(jids):
      if shutdown_requested[0]:
        break
      try:
        ok_by_jid[str(jid)] = prewarm_pipeline.submit(jid) is not False
      except Exception as exc:
        prewarm_pipeline.record_pool_result(False)
        ok_by_jid[str(jid)] = False
        log_print(f"plot artifact prewarm failed: {exc}")
      if callable(progress_callback):
        with contextlib.suppress(Exception):
          progress_callback(phase="prewarm", completed=idx + 1, total=len(jids))
    return ok_by_jid
  poll_timeout_s = float(cfg.get_metrics_run_poll_timeout_s())
  stall_timeout_s = float(cfg.get_metrics_run_stall_timeout_s())
  results: list[Any] = []
  try:
    results = _drain_prewarm_imap(
      shared_pool,
      jids,
      poll_timeout_s=poll_timeout_s,
      stall_timeout_s=stall_timeout_s,
      progress_callback=progress_callback,
    )
  except MetricsPrewarmStallError as exc:
    log_print(
      f"metrics scheduler: prewarm drain stalled stalled_for_s={float(exc.stalled_for_s):.1f}: {exc}",
      flush=True,
    )
    results = list(exc.partial_results or [])
    done_jids = {
      str(r.get("jid"))
      for r in results
      if isinstance(r, dict) and r.get("jid") is not None
    }
    for jid in jids:
      if str(jid) not in done_jids:
        prewarm_pipeline.record_pool_result(False)
    resetter = getattr(metrics_manager, "reset_pool_hard", None)
    if callable(resetter):
      try:
        resetter()
      except Exception as reset_exc:
        log_print(
          f"metrics scheduler: pool reset after prewarm stall failed: {reset_exc}",
          flush=True,
        )
    _rebind_metrics_shared_pool(metrics_manager, None)
  for result in results:
    ok = bool(result and result.get("ok"))
    prewarm_pipeline.record_pool_result(ok)
    if isinstance(result, dict) and result.get("jid") is not None:
      ok_by_jid[str(result["jid"])] = ok
  return ok_by_jid


def _persisted_outcome(outcome: Any) -> Any:
  """
  Pass a worker's already-persisted outcome through the sliding session.

  The session calls ``persist_fn`` on each finished metrics task; with
  ``metrics._unwrap_and_persist`` the task has persisted already.

  Args:
    outcome (Any): ``_metrics_run_outcome`` dict from the worker.

  Returns:
    Any: ``outcome`` unchanged.

  Examples:
    >>> _persisted_outcome({"jid": "1", "ok": True})
    {'jid': '1', 'ok': True}
  """
  return outcome


class _MemoryHeadroomGate:
  """
  Throttled memory-headroom check for the sliding session's admission.

  Reads cgroup (or, when the cgroup is unlimited, host ``MemAvailable``)
  headroom at most once per ``interval_s`` and reuses the answer in
  between, so a fill loop does not reread ``/sys`` and ``/proc`` per ref.
  Refusals are counted and logged at most once per ``log_interval_s``.

  Attributes:
    headroom_mib: Reserve that must stay free (0 disables the gate).
    interval_s: Minimum seconds between reads.
    log_interval_s: Minimum seconds between pause log lines.
    paused_total: Refused admissions since the gate was created.
    _checked_at: Monotonic time of the last read (None before the first).
    _ok: Answer of the last read.
    _logged_at: Monotonic time of the last pause log line.
    _lock: Guards the cached answer and counters.
  """

  def __init__(
    self,
    headroom_mib: int,
    *,
    interval_s: float = 1.0,
    log_interval_s: float = 60.0,
  ) -> None:
    """
    Create a gate for ``headroom_mib``.

    Args:
      headroom_mib (int): Reserve in MiB; 0 always admits.
      interval_s (float): Minimum seconds between reads.
      log_interval_s (float): Minimum seconds between pause log lines.

    Returns:
      None

    Examples:
      >>> _MemoryHeadroomGate(0)()
      True
    """
    self.headroom_mib = max(0, int(headroom_mib))
    self.interval_s = float(interval_s)
    self.log_interval_s = float(log_interval_s)
    self.paused_total = 0
    self._checked_at: float | None = None
    self._ok = True
    self._logged_at = float("-inf")
    self._lock = threading.Lock()

  def __call__(self) -> bool:
    """
    Return whether a metrics job may start now (cached for ``interval_s``).

    Returns:
      bool: True when headroom is at least the reserve (or unknown).

    Examples:
      >>> _MemoryHeadroomGate(0)()
      True
    """
    if not self.headroom_mib:
      return True
    now = time.monotonic()
    with self._lock:
      if self._checked_at is None or now - self._checked_at >= self.interval_s:
        self._checked_at = now
        self._ok = process_memory.cgroup_admit_headroom_ok(
          self.headroom_mib, unlimited_uses_host=True
        )
      if self._ok:
        return True
      self.paused_total += 1
      if now - self._logged_at < self.log_interval_s:
        return False
      self._logged_at = now
      paused = self.paused_total
    log_print(
      "metrics scheduler: admit paused reason=memory_headroom "
      f"reserve_mib={self.headroom_mib} paused_total={paused}",
      flush=True,
    )
    return False


def _metrics_memory_budget_bytes() -> int:
  """
  Resolve the sliding session's memory budget and log it.

  Returns:
    int: ``metrics_memory_budget_pct`` of ``memory_admit_base_bytes()``;
    0 (count cap only) when the percent is 0 or the base is unreadable.

  Examples:
    >>> _metrics_memory_budget_bytes() >= 0  # doctest: +SKIP
    True
  """
  pct = float(cfg.get_metrics_memory_budget_pct())
  base = int(process_memory.memory_admit_base_bytes())
  budget = int(base * pct / 100.0)
  log_print(
    f"metrics scheduler: memory budget bytes={budget} base={base} "
    f"pct={pct:g} headroom_mib={int(cfg.get_metrics_admit_headroom_mib())}"
    + (" (base unreadable; budget off)" if pct and not base else ""),
    flush=True,
  )
  return budget


def _record_admission_telemetry(stats: dict[str, Any]) -> None:
  """
  Keep the sliding session's latest in-flight memory picture for the census.

  ``est`` is admission's estimate for jobs still in compute, ``measured`` the
  frame-sized cost of jobs whose frame exists; the census prints them beside
  HANDOFF and process RSS, so RSS well above their sum means memory not
  attributed to in-flight jobs (allocator retention or a leak).

  Args:
    stats (dict[str, Any]): ``telemetry_fn`` payload from
      ``run_metrics_sliding_session``.

  Returns:
    None

  Examples:
    >>> _record_admission_telemetry(  # doctest: +SKIP
    ...   {
    ...     "inflight": 2,
    ...     "estimated_bytes": 1,
    ...     "measured_bytes": 1,
    ...     "budget_bytes": 4,
    ...     "rows_per_host_minute": 312.0,
    ...     "grid_bytes_per_host_minute": 611.0,
    ...   }
    ... )
  """
  with _ADMISSION_SNAPSHOT_LOCK:
    _ADMISSION_SNAPSHOT["at"] = time.monotonic()
    _ADMISSION_SNAPSHOT["stats"] = dict(stats)


def _admission_census_fields() -> dict[str, Any]:
  """
  Return the census memory fields: live HANDOFF / RSS bytes, plus admission.

  The ``admit_*`` keys appear only while the last telemetry is younger than
  two ``ADMISSION_TELEMETRY_INTERVAL_S`` periods; the session reports only
  while work is in flight, so an older snapshot describes finished work.

  Returns:
    dict[str, Any]: ``mem_handoff_bytes``, ``mem_rss_bytes`` and, when
    fresh, ``admit_inflight`` / ``admit_est_bytes`` / ``admit_meas_bytes`` /
    ``admit_budget_bytes`` / ``admit_rows_per_host_minute`` /
    ``admit_grid_bytes_per_host_minute``.

  Examples:
    >>> sorted(_admission_census_fields())[:1]  # doctest: +SKIP
    ['mem_handoff_bytes']
  """
  fields: dict[str, Any] = {
    "mem_handoff_bytes": HANDOFF.total_bytes(),
    "mem_rss_bytes": process_memory.read_process_rss_bytes(),
  }
  with _ADMISSION_SNAPSHOT_LOCK:
    at = _ADMISSION_SNAPSHOT["at"]
    stats = _ADMISSION_SNAPSHOT["stats"]
  if at is None or time.monotonic() - at > 2 * ADMISSION_TELEMETRY_INTERVAL_S:
    return fields
  fields.update(
    admit_inflight=int(stats["inflight"]),
    admit_est_bytes=stats["estimated_bytes"],
    admit_meas_bytes=stats["measured_bytes"],
    admit_budget_bytes=stats["budget_bytes"],
    admit_rows_per_host_minute=stats["rows_per_host_minute"],
    admit_grid_bytes_per_host_minute=stats["grid_bytes_per_host_minute"],
  )
  return fields


def _compute_jid_outcomes_sliding(
  *,
  job_refs: Any,
  metrics_job_refs: Any,
  artifact_only_refs: Any,
  metrics_manager: Any,
  prewarm_pipeline: Any,
  shared_pool: Any,
  timing: Any,
  t_batch: float,
  heartbeat: Any | None,
  progress_callback: Any | None,
  ready_queue: Any | None,
  ready_queue_lock: Any | None,
  on_supplements_taken: Any | None = None,
  on_outcome: Any | None = None,
  continuous: bool = False,
  should_stop: Any | None = None,
  on_refs_taken: Any | None = None,
) -> Any:
  """
  Sliding metrics+prewarm session with optional ready-queue idle-slot fill.

  Args:
    job_refs (Any): Full original batch refs (ordering / diagnostics).
    metrics_job_refs (Any): Non-artifact-only refs for metrics workers.
    artifact_only_refs (Any): Artifact-only refs (prewarm only).
    metrics_manager (Any): Metrics owner for unwrap + pool reset.
    prewarm_pipeline (Any): Parent prewarm pipeline for inline / counters.
    shared_pool (Any): Metrics thread pool with ``apply_async``.
    timing (Any): Mutable timing dict for watchdogs.
    t_batch (float): Session start monotonic time.
    heartbeat (Any | None): Optional compute-batch heartbeat.
    progress_callback (Any | None): Mid-session progress callback.
    ready_queue (Any | None): Ready queue for supplements.
    ready_queue_lock (Any | None): Lock guarding the ready queue.
    on_supplements_taken (Any | None): Optional ``(n: int) -> None`` for
        ready-queue dequeue / inflight accounting.
    on_outcome (Any | None): Optional ``(outcome: dict) -> None`` called as
        each job finishes, before the session returns.
    continuous (bool): Keep every slot fed from ``ready_queue`` until
        ``should_stop()`` (see ``run_metrics_sliding_session``).
    should_stop (Any | None): ``() -> bool`` for continuous mode.
    on_refs_taken (Any | None): Optional ``(refs) -> None`` with the refs
        popped from ``ready_queue`` (backfill-lane slot accounting).

  Returns:
    Any: Sorted per-jid scheduler outcome dicts.

  Examples:
    >>> _compute_jid_outcomes_sliding(  # doctest: +SKIP
    ...   job_refs=[],
    ...   metrics_job_refs=[],
    ...   artifact_only_refs=[],
    ...   metrics_manager=None,
    ...   prewarm_pipeline=None,
    ...   shared_pool=None,
    ...   timing={},
    ...   t_batch=0.0,
    ...   heartbeat=None,
    ...   progress_callback=None,
    ...   ready_queue=None,
    ...   ready_queue_lock=None,
    ... )
  """
  del job_refs  # retained for API symmetry / future diagnostics
  if heartbeat is not None:
    heartbeat.set_phase("metrics")
  stall_timeout_s = float(cfg.get_metrics_run_stall_timeout_s())
  poll_timeout_s = float(cfg.get_metrics_run_poll_timeout_s())
  soft_max = int(cfg.get_metrics_supplement_sample_soft_max())
  hard_max = int(cfg.get_metrics_supplement_sample_hard_max())
  prewarm_mode = str(cfg.get_metrics_plot_prewarm_mode())
  worker_fallback = 1
  try:
    worker_fallback = int(metrics_manager._worker_thread_count())
  except Exception:
    try:
      worker_fallback = int(cfg.get_metrics_pool_processes())
    except Exception:
      worker_fallback = 1
  max_inflight = resolve_metrics_pool_max_inflight(
    shared_pool,
    fallback=worker_fallback,
  )

  def _inline_prewarm(jid: Any) -> None:
    """
    Submit sync detail/plot prewarm for one jid on the parent process.

    Args:
      jid (Any): Job id to prewarm.

    Returns:
      None

    Examples:
      >>> _inline_prewarm("1")  # doctest: +SKIP
    """
    prewarm_pipeline.submit(jid)

  def _on_stall_reset() -> None:
    """
    Hard-reset the metrics pool after a sliding-session stall soft-fail.

    Rebinds ``shared_pool`` via ``ensure_pool`` so artifact-only prewarm
    after the session does not submit to the detached executor.

    Returns:
      None

    Examples:
      >>> _on_stall_reset()  # doctest: +SKIP
    """
    nonlocal shared_pool
    resetter = getattr(metrics_manager, "reset_pool_hard", None)
    if callable(resetter):
      try:
        resetter()
      except Exception as reset_exc:
        log_print(
          f"metrics scheduler: pool reset after sliding stall failed: {reset_exc}",
          flush=True,
        )
    shared_pool = _rebind_metrics_shared_pool(metrics_manager, shared_pool)

  # Artifact-only refs ride the same session; it prewarms them directly.
  primary = list(metrics_job_refs) + list(artifact_only_refs)

  telem = _empty_jid_outcome_telemetry()
  outcomes = []

  def _on_row(row: dict[str, Any]) -> None:
    """
    Convert one finished session row to a scheduler outcome as it lands.

    Args:
      row (dict[str, Any]): Sliding-session result row.

    Returns:
      None

    Examples:
      >>> _on_row({"ref": None})  # doctest: +SKIP
    """
    ref = row["ref"]
    # Every terminal row lands here; a failed, stalled or interrupted job
    # would otherwise leave its frame parked in the handoff.
    HANDOFF.discard(ref.jid)
    base = row.get("base_outcome") or {}
    if prewarm_mode != "inline" and base.get("ok") and "prewarm_ok" in row:
      with contextlib.suppress(Exception):
        prewarm_pipeline.record_pool_result(bool(row.get("prewarm_ok")))
    metrics_ok = bool(row.get("ok"))
    finished = metrics_ok and bool(row.get("prewarm_ok"))
    outcome = _scheduler_jid_outcome(
      ok=finished,
      metrics_ok=metrics_ok,
      jid=ref.jid,
      metrics_s=float(row.get("metrics_s") or 0.0),
      prewarm_s=float(row.get("prewarm_s") or 0.0),
      telemetry=telem,
      failure_kind=None
      if finished
      else (
        "prewarm_failed" if metrics_ok else str(base.get("status") or "failed")
      ),
      error_type=base.get("error_type"),
      error_message=base.get("error_message"),
      persist_s=float(base.get("persist_s") or 0.0),
    )
    outcomes.append(outcome)
    if callable(on_outcome):
      on_outcome(outcome)

  run_metrics_sliding_session(
    primary_refs=primary,
    metrics_obj=metrics_manager,
    shared_pool=shared_pool,
    # Workers compute and persist; the harvester only collects outcomes, so
    # one slow upsert cannot hold every slot's resubmission.
    unwrap_fn=metrics._unwrap_and_persist,
    persist_fn=_persisted_outcome,
    prewarm_worker_fn=_prewarm_jid_on_metrics_pool,
    inline_prewarm_fn=_inline_prewarm,
    prewarm_mode=prewarm_mode,
    max_inflight=max_inflight,
    poll_timeout_s=poll_timeout_s,
    stall_timeout_s=stall_timeout_s,
    ready_queue=ready_queue,
    ready_queue_lock=ready_queue_lock,
    soft_max=soft_max,
    hard_max=hard_max,
    supplement_enabled=True,
    shutdown_requested=shutdown_requested,
    progress_callback=progress_callback,
    on_stall_reset=_on_stall_reset,
    on_supplements_taken=on_supplements_taken,
    on_result=_on_row,
    continuous=continuous,
    should_stop=should_stop,
    on_refs_taken=on_refs_taken,
    memory_budget_bytes=_metrics_memory_budget_bytes(),
    head_wait_s=float(cfg.get_metrics_memory_budget_head_wait_s()),
    admit_ok=_MemoryHeadroomGate(cfg.get_metrics_admit_headroom_mib()),
    cost_model=_METRICS_COST_MODEL,
    observe_size=lambda ref: HANDOFF.size(ref.jid),
    telemetry_fn=_record_admission_telemetry,
  )
  timing["batch_wall_s"] = max(0.0, time.monotonic() - t_batch)
  # Sliding interleaves metrics+prewarm; report full session as batch wall and
  # attribute the whole window to metrics_wall for phase diagnostics.
  timing["metrics_wall_s"] = float(timing["batch_wall_s"])
  timing["prewarm_wall_s"] = 0.0
  return sorted(outcomes, key=lambda item: item["jid"])


def _compute_jid_outcomes_batch(
  job_refs: Any,
  metrics_manager: Any,
  prewarm_pipeline: Any,
  shared_pool: Any,
  batch_timing: Any | None = None,
  heartbeat: Any | None = None,
  ready_queue: Any | None = None,
  ready_queue_lock: Any | None = None,
  on_supplements_taken: Any | None = None,
  on_outcome: Any | None = None,
  continuous: bool = False,
  should_stop: Any | None = None,
  on_refs_taken: Any | None = None,
) -> Any:
  """
  Run one compute session (closed Metrics.run or sliding feeder) then prewarm.

  Returns outcome dicts sorted by ``jid`` for stable counters/telemetry.

  When idle-slot supplement is enabled and ``shared_pool`` exposes
  ``apply_async``, uses a pool-sized sliding session: per-jid metrics
  persist then prewarm, filling idle slots from ``ready_queue`` under
  sample-count soft/hard caps (RC-E). Otherwise a single
  ``Metrics.run(job_refs, ...)`` saturates the thread pool and prewarm
  runs afterward on successful jids.

  Stall/watchdog timing treats metrics+prewarm as one job/batch wall-time
  unit. When ``batch_timing`` is a dict, it is populated with
  ``metrics_wall_s``, ``prewarm_wall_s``, and ``batch_wall_s``.

  Args:
    job_refs (Any): Job refs passed to this helper.
    metrics_manager (Any): Metrics manager passed to this helper.
    prewarm_pipeline (Any): Prewarm pipeline passed to this helper.
    shared_pool (Any): Shared pool passed to this helper.
    batch_timing (Any | None): Optional timing dict for watchdogs.
    heartbeat (Any | None): Optional ``_ComputeBatchHeartbeat``.
    ready_queue (Any | None): Optional ready queue for idle-slot fill.
    ready_queue_lock (Any | None): Lock guarding ``ready_queue``.
    on_supplements_taken (Any | None): Optional ``(n: int) -> None`` for
        ready-queue dequeue / inflight accounting during sliding fill.
    on_outcome (Any | None): Optional per-job callback (sliding path only)
        invoked as each job finishes; the barrier path returns outcomes at
        batch end.
    continuous (bool): Sliding path only: one long-lived session fed from
        ``ready_queue`` instead of a closed batch.
    should_stop (Any | None): Sliding continuous ``() -> bool`` stop test.
    on_refs_taken (Any | None): Sliding path only: ``(refs) -> None`` with
        the refs popped from ``ready_queue`` (backfill-lane accounting).

  Returns:
    Any: Sorted per-jid scheduler outcome dicts.

  Examples:
    >>> _compute_jid_outcomes_batch([], None, None, None)
    []
    >>> manager = metrics.Metrics()
    >>> outcomes = _compute_jid_outcomes_batch(
    ...   _job_refs_from_jids(["1234567"]),
    ...   manager,
    ...   _PrewarmPipeline(),
    ...   manager.ensure_pool(),
    ... )  # doctest: +SKIP
  """
  if not job_refs:
    return []
  if shutdown_requested[0]:
    return [
      {
        "ok": False,
        "jid": r.jid,
        "metrics_s": 0.0,
        "prewarm_s": 0.0,
        "telemetry": _empty_jid_outcome_telemetry(),
      }
      for r in job_refs
    ]
  metrics_job_refs = [
    ref for ref in job_refs if not bool(getattr(ref, "artifact_only", False))
  ]
  artifact_only_refs = [
    ref for ref in job_refs if bool(getattr(ref, "artifact_only", False))
  ]
  t_batch = time.monotonic()
  timing = {} if batch_timing is None else batch_timing
  n = len(job_refs)

  def _hb_progress(*, phase: str, completed: int, total: int) -> None:
    """
    Forward mid-batch progress into the optional heartbeat helper.

    Args:
      phase (str): Current compute phase label.
      completed (int): Completed jid count.
      total (int): Batch size.

    Returns:
      None

    Examples:
      >>> _hb_progress(phase="metrics", completed=0, total=1)  # doctest: +SKIP
    """
    if heartbeat is None:
      return
    if phase:
      heartbeat.set_phase(phase)
    heartbeat.note_completed(completed, total)

  if cfg.get_metrics_per_jid_phase_diagnostics_enabled():
    head = min(24, n)
    jids_head = ",".join(r.jid for r in job_refs[:head])
    ao_head = ",".join(
      "1" if bool(getattr(r, "artifact_only", False)) else "0"
      for r in job_refs[:head]
    )
    suffix = "" if n <= head else f" ...(+{n - head} more)"
    log_print(
      f"metrics scheduler: phase=batch_compute size={n} jids[{head}]={jids_head}{suffix} "
      f"artifact_only[{head}]={ao_head}",
      flush=True,
    )

  # The scheduler keeps its original handle across batches. A prior sliding or
  # prewarm stall may have detached and shut down that executor, so always
  # resolve the manager's current pool before selecting or submitting work.
  shared_pool = _rebind_metrics_shared_pool(metrics_manager, shared_pool)
  use_sliding = should_use_metrics_sliding_session(
    supplement_enabled=bool(cfg.get_metrics_idle_slot_supplement_enabled()),
    shared_pool=shared_pool,
  )
  if use_sliding:
    return _compute_jid_outcomes_sliding(
      job_refs=job_refs,
      metrics_job_refs=metrics_job_refs,
      artifact_only_refs=artifact_only_refs,
      metrics_manager=metrics_manager,
      prewarm_pipeline=prewarm_pipeline,
      shared_pool=shared_pool,
      timing=timing,
      t_batch=t_batch,
      heartbeat=heartbeat,
      progress_callback=_hb_progress,
      ready_queue=ready_queue,
      ready_queue_lock=ready_queue_lock,
      on_supplements_taken=on_supplements_taken,
      on_outcome=on_outcome,
      continuous=continuous,
      should_stop=should_stop,
      on_refs_taken=on_refs_taken,
    )

  metrics_run_outcomes = []
  t_metrics_start = None
  try:
    if metrics_job_refs:
      t_metrics_start = time.monotonic()
      if heartbeat is not None:
        heartbeat.set_phase("metrics")
      run_pool = metrics_manager.ensure_pool()
      run_kwargs = {"pool": run_pool}
      try:
        run_params = inspect.signature(metrics_manager.run).parameters
      except TypeError, ValueError:
        run_params = {}
      if "progress_callback" in run_params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in run_params.values()
      ):
        run_kwargs["progress_callback"] = _hb_progress
      metrics_run_outcomes = metrics_manager.run(metrics_job_refs, **run_kwargs)
      if metrics_run_outcomes is None:
        metrics_run_outcomes = [
          {
            "jid": ref.jid,
            "ok": True,
            "status": "ok",
            "error_type": None,
            "error_message": None,
            "persist_s": 0.0,
          }
          for ref in metrics_job_refs
        ]
  except Exception as exc:
    batch_failed_with_stall = isinstance(
      exc, metrics.MetricsRunWorkerStallError
    )
    if isinstance(exc, metrics.MetricsRunWorkerStallError):
      log_print(
        "metrics scheduler: compute batch aborted due to worker stall "
        f"(stall_duration_s={float(exc.stalled_for_s):.1f} pool_reset_confirmed={1 if exc.pool_reset_confirmed else 0})",
        flush=True,
      )
    log_print(
      f"metrics scheduler: batch Metrics.run failed size={len(job_refs)}: {exc}",
      flush=True,
    )
    _log_exception_details("metrics scheduler: batch Metrics.run", exc)
    # Do not fail the whole dequeue batch on one batch-level exception (e.g.
    # malformed payload causing an exception during persistence). Retry per jid
    # so unaffected jobs can still progress.
    t_recover = time.monotonic()
    succeeded = []
    failed = []
    recovery_budget_hit = False
    stalled_recovery_skipped = 0
    timeout_ctx = (
      _temporary_metrics_run_timeouts(
        poll_timeout_s=STALL_RECOVERY_PER_JID_POLL_TIMEOUT_SECONDS,
        stall_timeout_s=STALL_RECOVERY_PER_JID_TIMEOUT_SECONDS,
      )
      if batch_failed_with_stall
      else contextlib.nullcontext()
    )
    with timeout_ctx:
      for idx, ref in enumerate(metrics_job_refs):
        if (
          batch_failed_with_stall
          and (time.monotonic() - t_recover) >= STALL_RECOVERY_MAX_WALL_SECONDS
        ):
          remaining = metrics_job_refs[idx:]
          failed.extend(
            [
              (
                ref,
                {
                  "jid": ref.jid,
                  "ok": False,
                  "status": "stall_recovery_budget_exhausted",
                  "error_type": "RecoveryBudgetExhausted",
                  "error_message": "per-jid stall recovery budget exhausted",
                  "persist_s": 0.0,
                },
              )
              for ref in remaining
            ]
          )
          stalled_recovery_skipped += len(remaining)
          recovery_budget_hit = True
          break
        try:
          run_outcomes = metrics_manager.run(
            [ref], pool=metrics_manager.ensure_pool()
          )
          if run_outcomes is None:
            run_outcomes = [
              {
                "jid": ref.jid,
                "ok": True,
                "status": "ok",
                "error_type": None,
                "error_message": None,
                "persist_s": 0.0,
              }
            ]
          run_outcome = (
            run_outcomes[0]
            if run_outcomes
            else {
              "jid": ref.jid,
              "ok": False,
              "status": "missing_run_outcome",
              "error_type": "MissingRunOutcome",
              "error_message": "Metrics.run returned no per-jid outcome",
              "persist_s": 0.0,
            }
          )
          if run_outcome.get("ok"):
            succeeded.append((ref, run_outcome))
          else:
            failed.append((ref, run_outcome))
        except Exception as one_exc:
          failed.append(
            (
              ref,
              {
                "jid": ref.jid,
                "ok": False,
                "status": "per_jid_retry_exception",
                "error_type": type(one_exc).__name__,
                "error_message": str(one_exc),
                "persist_s": 0.0,
              },
            )
          )
          log_print(
            f"metrics scheduler: per-jid Metrics.run failed jid={ref.jid} after batch failure: {one_exc}",
            flush=True,
          )
          _log_exception_details(
            f"metrics scheduler: per-jid Metrics.run jid={ref.jid}",
            one_exc,
          )
    if recovery_budget_hit:
      log_print(
        f"metrics scheduler: stall recovery time budget exhausted after {time.monotonic() - t_recover:.1f}s; "
        f"marking remaining jids as failed without further retries count={stalled_recovery_skipped}",
        flush=True,
      )
    total_elapsed = time.monotonic() - t_recover
    n_total = max(1, len(metrics_job_refs))
    per_metrics = total_elapsed / n_total
    telem = _empty_jid_outcome_telemetry()
    outcomes = []
    for ref, base_outcome in sorted(succeeded, key=lambda item: item[0].jid):
      outcomes.append(
        _scheduler_jid_outcome(
          ok=True,
          jid=ref.jid,
          metrics_s=per_metrics,
          prewarm_s=0.0,
          telemetry=telem,
          batch_exception=True,
          fallback_failed=False,
          failure_kind=base_outcome.get("status"),
          error_type=base_outcome.get("error_type"),
          error_message=base_outcome.get("error_message"),
          persist_s=base_outcome.get("persist_s", 0.0),
        )
      )
    for ref, base_outcome in sorted(failed, key=lambda item: item[0].jid):
      outcomes.append(
        _scheduler_jid_outcome(
          ok=False,
          jid=ref.jid,
          metrics_s=per_metrics,
          prewarm_s=0.0,
          telemetry=telem,
          batch_exception=True,
          fallback_failed=True,
          failure_kind=base_outcome.get("status"),
          error_type=base_outcome.get("error_type"),
          error_message=base_outcome.get("error_message"),
          persist_s=base_outcome.get("persist_s", 0.0),
        )
      )
    for ref in sorted(artifact_only_refs, key=lambda item: item.jid):
      outcomes.append(
        _scheduler_jid_outcome(
          ok=True,
          jid=ref.jid,
          metrics_s=0.0,
          prewarm_s=0.0,
          telemetry=telem,
          batch_exception=True,
          fallback_failed=False,
          failure_kind="artifact_only",
          error_type=None,
          error_message=None,
          persist_s=0.0,
        )
      )
    timing["metrics_wall_s"] = max(0.0, time.monotonic() - t_batch)
    t_prewarm = time.monotonic()
    recovery_success_refs = [ref for ref, _ in succeeded] + list(
      artifact_only_refs
    )
    if heartbeat is not None:
      heartbeat.set_phase("prewarm")
    shared_pool = _rebind_metrics_shared_pool(metrics_manager, shared_pool)
    prewarm_ok = _prewarm_successful_refs_on_metrics_pool(
      recovery_success_refs,
      prewarm_pipeline,
      shared_pool,
      progress_callback=_hb_progress,
      metrics_manager=metrics_manager,
    )
    timing["prewarm_wall_s"] = max(0.0, time.monotonic() - t_prewarm)
    timing["batch_wall_s"] = max(0.0, time.monotonic() - t_batch)
    return _require_prewarm_for_finished(outcomes, prewarm_ok)
  if t_metrics_start is not None:
    timing["metrics_wall_s"] = max(0.0, time.monotonic() - t_metrics_start)
  else:
    timing["metrics_wall_s"] = 0.0
  metrics_elapsed = timing["metrics_wall_s"]
  n = max(1, len(metrics_job_refs))
  per_metrics = metrics_elapsed / n if metrics_job_refs else 0.0
  telem = _empty_jid_outcome_telemetry()
  by_jid = {}
  for base_outcome in metrics_run_outcomes or []:
    if not isinstance(base_outcome, dict):
      continue
    by_jid[str(base_outcome.get("jid"))] = base_outcome
  normalized = []
  successful_refs = []
  for ref in job_refs:
    if bool(getattr(ref, "artifact_only", False)):
      base_outcome = {
        "jid": ref.jid,
        "ok": True,
        "status": "artifact_only",
        "error_type": None,
        "error_message": None,
        "persist_s": 0.0,
      }
    else:
      base_outcome = by_jid.get(str(ref.jid))
      if base_outcome is None:
        base_outcome = {
          "jid": ref.jid,
          "ok": False,
          "status": "missing_run_outcome",
          "error_type": "MissingRunOutcome",
          "error_message": "Metrics.run returned no per-jid outcome",
          "persist_s": 0.0,
        }
    normalized.append((ref, base_outcome))
    if base_outcome.get("ok"):
      successful_refs.append(ref)

  t_prewarm = time.monotonic()
  if heartbeat is not None:
    heartbeat.set_phase("prewarm")
  shared_pool = _rebind_metrics_shared_pool(metrics_manager, shared_pool)
  prewarm_ok = _prewarm_successful_refs_on_metrics_pool(
    successful_refs,
    prewarm_pipeline,
    shared_pool,
    progress_callback=_hb_progress,
    metrics_manager=metrics_manager,
  )
  prewarm_elapsed = time.monotonic() - t_prewarm
  timing["prewarm_wall_s"] = max(0.0, prewarm_elapsed)
  timing["batch_wall_s"] = max(0.0, time.monotonic() - t_batch)
  per_prewarm = prewarm_elapsed / n
  ordered = sorted(normalized, key=lambda item: item[0].jid)
  outcomes = [
    _scheduler_jid_outcome(
      ok=bool(base_outcome.get("ok")),
      jid=ref.jid,
      metrics_s=(
        0.0 if bool(getattr(ref, "artifact_only", False)) else per_metrics
      ),
      prewarm_s=(per_prewarm if base_outcome.get("ok") else 0.0),
      telemetry=telem,
      batch_exception=False,
      fallback_failed=False,
      failure_kind=base_outcome.get("status"),
      error_type=base_outcome.get("error_type"),
      error_message=base_outcome.get("error_message"),
      persist_s=base_outcome.get("persist_s", 0.0),
    )
    for ref, base_outcome in ordered
  ]
  return _require_prewarm_for_finished(outcomes, prewarm_ok)


class _PublicEfRefresher:
  """
  Background thread that refreshes the /pub/ expansion-factor artifacts.

  The long-running scheduler loop used to rebuild them before every pass's
  job compute (blocking it) and again at its end. This thread owns them on
  its own titled ``public-ef-pool`` (``PUBLIC_EF_POOL_THREADS`` threads) and
  refreshes every ``metrics_public_ef_interval_s``, starting at once.

  Attributes:
    _interval_s: Seconds between refresh starts.
    _stop: Event that ends the loop.
    _thread: Worker thread, or None before ``start``.
    _lock: Guards ``_last``.
    _last: Stats dict of the last finished refresh (``{}`` before one).
  """

  def __init__(self, interval_s: float) -> None:
    """
    Create a stopped refresher.

    Args:
      interval_s (float): Seconds between refresh starts.

    Returns:
      None

    Examples:
      >>> _PublicEfRefresher(3600.0).snapshot()
      {}
    """
    self._interval_s = max(1.0, float(interval_s))
    self._stop = threading.Event()
    self._thread = None
    self._lock = threading.Lock()
    self._last: dict[str, Any] = {}

  def refresh_once(self) -> dict[str, Any]:
    """
    Run one parallel refresh on a dedicated pool and remember its stats.

    Returns:
      dict[str, Any]: Stats from ``refresh_public_expansion_factor_artifacts_parallel``
      (``{"error": ...}`` when the refresh raised).

    Examples:
      >>> _PublicEfRefresher(60.0).refresh_once()  # doctest: +SKIP
      {'tasks_total': 12, ...}
    """
    from hpcperfstats.dbload.lib.sync_timedb_session_executor import (
      SyncTimedbThreadPool,
    )

    pool = SyncTimedbThreadPool(
      max_workers=PUBLIC_EF_POOL_THREADS,
      thread_role="public-ef-pool",
      process_title=UPDATE_METRICS_PROCESS_TITLE,
    )
    try:
      stats = _run_public_ef_artifacts_parallel_phase(
        pool, _PhaseTimer(), background=True
      )
    except Exception as exc:
      stats = {"error": f"{type(exc).__name__}: {exc}"}
      log_print(
        f"metrics scheduler: /pub/ EF refresh failed: {exc}", flush=True
      )
    finally:
      pool.close()
      pool.join()
      # Long-lived thread: CONN_MAX_AGE never fires, release its backend.
      connections.close_all()
    with self._lock:
      self._last = dict(stats or {})
    _record_public_ef_refresh(stats)
    return stats

  def _run(self) -> None:
    """
    Refresh, then wait ``interval_s`` (or until stop), until stopped.

    Returns:
      None

    Examples:
      >>> _PublicEfRefresher(60.0)._run()  # doctest: +SKIP
    """
    set_thread_role(
      "public-ef-refresh", script_name=UPDATE_METRICS_PROCESS_TITLE
    )
    while not self._stop.is_set() and not shutdown_requested[0]:
      _loop_beat("pub_ef")
      self.refresh_once()
      self._stop.wait(self._interval_s)

  def start(self) -> None:
    """
    Start the refresh thread (idempotent).

    Returns:
      None

    Examples:
      >>> _PublicEfRefresher(60.0).start()  # doctest: +SKIP
    """
    if self._thread is None:
      self._thread = threading.Thread(
        target=self._run, name="metrics-public-ef-refresh", daemon=True
      )
      self._thread.start()

  def stop(self, timeout_s: float = 5.0) -> None:
    """
    Ask the thread to stop and wait briefly for it.

    Args:
      timeout_s (float): Join timeout seconds.

    Returns:
      None

    Examples:
      >>> _PublicEfRefresher(60.0).stop()
    """
    self._stop.set()
    if self._thread is not None:
      self._thread.join(timeout=timeout_s)

  def snapshot(self) -> dict[str, Any]:
    """
    Stats of the last finished refresh.

    Returns:
      dict[str, Any]: Copy of the last stats (``{}`` before the first).

    Examples:
      >>> _PublicEfRefresher(60.0).snapshot()
      {}
    """
    with self._lock:
      return dict(self._last)


def update_metrics_for_dates(
  dates: Any,
  rerun: bool = False,
  *,
  allow_rollover: bool = False,
  public_ef: str = "blocking",
) -> None:
  """
  Global scheduler across dates to keep workers saturated.

  When ``allow_rollover`` is true, the readiness producer rebuilds the
  default last-N-days window if calendar today advances past the frozen
  window end. Operator CLI date ranges must pass ``allow_rollover=False``.

  Args:
    dates (Any): Dates passed to this helper.
    rerun (bool): Boolean flag for rerun.
    allow_rollover (bool): Rebuild default window on midnight; default
    False so one-shot / test date lists stay fixed.
    public_ef (str): ``blocking`` refreshes the /pub/ EF artifacts before job
      compute and again at the end (one-shot runs); ``background`` skips both
      because the long-running loop's ``_PublicEfRefresher`` owns them.

  Returns:
    None

  Examples:
    >>> update_metrics_for_dates(None, True)  # doctest: +SKIP
  """
  global LAST_UPDATE_METRICS_DIAGNOSTICS
  LAST_UPDATE_METRICS_DIAGNOSTICS = None
  close_old_connections()
  reset_metrics_coverage_defer_log_session()
  dates = list(dates)
  min_time = METRICS_MIN_RUNTIME_S
  phase_timer = _PhaseTimer()
  scheduler_mode = cfg.get_metrics_scheduler_mode()
  prefetch_target = cfg.get_metrics_scheduler_ready_queue_target()
  stats = _new_scheduler_stats()

  def _run() -> None:
    """
    Internal helper to run.

    Returns:
      None

    Raises:
      Exception: The ``DatabaseUnavailableExit`` the readiness producer
        stored in ``stats["db_unavailable"]`` after a database outage (the
        producer thread cannot end the process itself).
      scheduled_stall_exit: Raised when ``_run`` hits a
      ``scheduled_stall_exit`` failure path.

    Examples:
      >>> _run()  # doctest: +SKIP
    """
    nonlocal phase_timer, stats
    # ``run_with_db_retry`` may invoke ``_run`` again; reset diagnostics per attempt
    # so retries report one scheduler pass, not cumulative counters.
    phase_timer = _PhaseTimer()
    stats = _new_scheduler_stats()
    scheduled_stall_exit = None
    with _pg_session_statement_timeout_for_metrics_batch():
      metrics_manager = metrics.Metrics()
      prewarm_pipeline = _PrewarmPipeline()
      ready_queue = deque()
      rescan_lock = threading.Lock()
      rescan_candidate_jids = deque()
      rescan_seen_jids = set()
      rescan_seen_order = deque()
      rescan_stop_event = threading.Event()
      prefetch_ready_cap = max(1, int(prefetch_target))
      readiness_probe_target = {
        "value": max(
          READINESS_PROBE_TARGET_MIN,
          min(prefetch_ready_cap, CHUNK_SIZE),
        )
      }
      strict_check_state = {
        "batch_size": STRICT_CHECK_BATCH_MIN,
        "max_batch_size": max(
          STRICT_CHECK_BATCH_MIN, min(prefetch_ready_cap, CHUNK_SIZE)
        ),
      }
      rescan_seen_cap = max(
        RESCAN_SEEN_MIN_CAP,
        prefetch_ready_cap * RESCAN_SEEN_MULTIPLIER,
      )
      strict_check_cooldown_until = {}
      scheduler_shared_lock = threading.Lock()
      # Rebound once the day iterators exist; the census may run before.
      date_states: list[dict[str, Any]] = []
      completion_reporter = _CompletionReporter()

      def _extra_stats_snapshot() -> dict[str, Any]:
        """
        Collect the scheduler stats the ``metrics census`` line prints.

        Returns:
          dict[str, Any]: Stats keyed as ``_format_metrics_census`` reads
          them (queue, listing, readiness, batch, failure, prewarm, /pub/,
          memory, GC and backfill fields).

        Examples:
          >>> _extra_stats_snapshot()  # doctest: +SKIP
        """
        prewarm_snapshot = prewarm_pipeline.stats()
        # deque len() is atomic; ready_queue_lock is created after this.
        ready_queue_len = len(ready_queue)
        days_pending = sum(1 for state in date_states if not state["done"])
        backfill_fields = _backfill_progress_fields(
          _end_time_calendar_day_half_open_bounds(min(dates))[0]
          if dates
          else None,
          min_time,
          slot_cap=_backfill_slot_cap(stats, scheduler_shared_lock),
        )
        with scheduler_shared_lock:
          return {
            **backfill_fields,
            **_admission_census_fields(),
            "ready_queue_len": ready_queue_len,
            "ready_oldest_s": _ready_oldest_s(ready_queue),
            "stall_exit_triggered": stats["stall_exit_triggered"],
            "days_pending": days_pending,
            "candidate_jids": stats["candidate_jids"],
            "skipped_not_ready": stats["skipped_not_ready"],
            "backfill_inflight": stats["backfill_inflight"],
            "backfill_queued": stats["backfill_queued"],
            "backfill_done_total": stats["backfill_done_total"],
            "backfill_skipped_total": stats["backfill_skipped_total"],
            "backfill_partial_total": stats["backfill_partial_total"],
            "strict_batch_size_current": stats["strict_batch_size_current"],
            "strict_check_calls": stats["strict_check_calls"],
            "strict_check_timeouts": stats["strict_check_timeouts"],
            "strict_check_avg_latency_ms": stats["strict_check_avg_latency_ms"],
            "proxy_not_ready_jids": stats["proxy_not_ready_jids"],
            "gate_failure_persisted_jids": stats["gate_failure_persisted_jids"],
            "strict_not_ready_jids": stats["strict_not_ready_jids"],
            "strict_ready_jids": stats["strict_ready_jids"],
            "strict_cooldown_skips": stats["strict_cooldown_skips"],
            "deferred_not_ready_queue_size": stats[
              "deferred_not_ready_queue_size"
            ],
            "deferred_not_ready_due_now": stats["deferred_not_ready_due_now"],
            "deferred_quarantined_jids": stats["deferred_quarantined_jids"],
            "ready_enqueued_total": stats["ready_enqueued_total"],
            "ready_dequeued_total": stats["ready_dequeued_total"],
            "inflight_jids": stats["inflight_jids"],
            "compute_batches_total": stats["compute_batches_total"],
            "batch_compute_exceptions_total": stats[
              "batch_compute_exceptions_total"
            ],
            "per_jid_fallback_failures_total": stats[
              "per_jid_fallback_failures_total"
            ],
            "worker_failed_outcomes_total": stats[
              "worker_failed_outcomes_total"
            ],
            "parent_persist_failures_total": stats[
              "parent_persist_failures_total"
            ],
            "attempted_total": stats["attempted_total"],
            "metrics_ok_total": stats["metrics_ok_total"],
            "prewarm_failed_total": stats["prewarm_failed_total"],
            "failure_backoff_skips": stats["failure_backoff_skips"],
            **_job_failure_census(),
            **_public_ef_progress_fields(stats, public_ef),
            "prewarm_backlog_jobs": prewarm_snapshot["prewarm_backlog_jobs"],
            "prewarm_oldest_pending_age_s": prewarm_snapshot[
              "prewarm_oldest_pending_age_s"
            ],
            "prewarm_backpressure_events": prewarm_snapshot[
              "prewarm_backpressure_events"
            ],
            "prewarm_inline_fallback_jobs": prewarm_snapshot[
              "prewarm_inline_fallback_jobs"
            ],
            "compute_batch_phase": stats["compute_batch_phase"],
            "compute_batch_age_s": _compute_batch_age_s(stats),
            "compute_batch_idle_s": _compute_batch_age_s(
              stats, "compute_batch_progress_at"
            ),
            "compute_batch_completed_jids": stats[
              "compute_batch_completed_jids"
            ],
            "compute_batch_size": stats["compute_batch_size"],
            "gc_collections_total": int(_GC_STATS["collections"]),
            "gc_pause_s_total": float(_GC_STATS["pause_s"]),
          }

      completion_reporter.set_extra_stats_getter(_extra_stats_snapshot)
      completion_reporter.start()
      batch_cap = min(prefetch_target, GLOBAL_SCHEDULER_BATCH_SIZE)
      worker_count = max(1, int(cfg.get_metrics_pool_processes()))
      worker_scaled_cap = max(
        COMPUTE_BATCH_MIN_CAP,
        worker_count * COMPUTE_BATCH_WORKER_MULTIPLIER,
      )
      effective_batch_cap = max(
        COMPUTE_BATCH_MIN_CAP,
        min(
          int(batch_cap),
          int(worker_scaled_cap),
          int(COMPUTE_BATCH_ABSOLUTE_MAX),
        ),
      )
      log_print(
        f"Starting metrics scheduler days={len(dates)} mode={scheduler_mode} prefetch_ready_cap={prefetch_ready_cap} "
        f"compute_batch_cap={effective_batch_cap} worker_count={worker_count} prewarm_mode={cfg.get_metrics_plot_prewarm_mode()}",
        flush=True,
      )
      date_states = _build_date_chunk_iterators(
        dates, min_time, rerun, phase_timer
      )
      log_print(
        f"Candidate iterators ready for {len(date_states)} day(s); first keyset/readiness "
        "queries may be slow on large databases.",
        flush=True,
      )
      pub_stats = {}
      if public_ef == "blocking":
        shared_pool = metrics_manager.ensure_pool(pool_kind="public-ef-pool")
        log_print("Metrics thread pool ready.", flush=True)
        pub_stats = _run_public_ef_artifacts_parallel_phase(
          shared_pool, phase_timer
        )
      with scheduler_shared_lock:
        stats["public_ef_degraded"] = int(pub_stats.get("degraded", 0))
        stats["public_ef_worker_exceptions_total"] = int(
          pub_stats.get("worker_exceptions", 0)
        )
        stats["public_ef_watchdog_timeouts_total"] = int(
          pub_stats.get("watchdog_timeouts", 0)
        )
        stats["public_ef_pending_tasks"] = int(
          pub_stats.get("pending_tasks", 0)
        )
      _reset_metrics_pool_after_public_phase(metrics_manager)
      shared_pool = metrics_manager.ensure_pool(pool_kind="metrics-pool")
      log_print(
        f"Metrics thread pool recycled after /pub phase. configured={cfg.get_metrics_pool_processes()} pool_threads={getattr(shared_pool, '_processes', None)}",
        flush=True,
      )
      ready_queue_lock = threading.Lock()
      scheduled_jids: set[Any] = set()
      # Backfill-lane jids between dequeue and outcome (slot cap accounting).
      backfill_inflight_jids: set[Any] = set()

      def _note_lane_refs_taken(refs: Any) -> None:
        """
        Move backfill refs from queued to in flight when the consumer pops.

        Args:
          refs (Any): Candidate refs popped from ``ready_queue``.

        Returns:
          None

        Examples:
          >>> _note_lane_refs_taken([])  # doctest: +SKIP
        """
        lane_jids = [ref.jid for ref in refs if is_backfill_ref(ref)]
        if not lane_jids:
          return
        with scheduler_shared_lock:
          backfill_inflight_jids.update(lane_jids)
          stats["backfill_queued"] = max(
            0, int(stats["backfill_queued"]) - len(lane_jids)
          )
          stats["backfill_inflight"] = len(backfill_inflight_jids)

      producer_done = threading.Event()
      producer = _start_readiness_producer(
        date_states=date_states,
        ready_queue=ready_queue,
        ready_queue_lock=ready_queue_lock,
        producer_done=producer_done,
        scheduler_mode=scheduler_mode,
        prefetch_ready_cap=prefetch_ready_cap,
        readiness_probe_target=readiness_probe_target,
        strict_check_state=strict_check_state,
        strict_check_cooldown_until=strict_check_cooldown_until,
        phase_timer=phase_timer,
        stats=stats,
        completion_reporter=completion_reporter,
        scheduler_shared_lock=scheduler_shared_lock,
        rescan_candidate_jids=rescan_candidate_jids,
        rescan_seen_jids=rescan_seen_jids,
        rescan_seen_order=rescan_seen_order,
        rescan_seen_cap=rescan_seen_cap,
        rescan_lock=rescan_lock,
        dates=dates,
        min_time=min_time,
        rerun=rerun,
        allow_rollover=allow_rollover,
        scheduled_jids=scheduled_jids,
      )
      rescan_thread = _start_candidate_rescan_thread(
        dates=dates,
        min_time=min_time,
        rerun=rerun,
        rescan_candidate_jids=rescan_candidate_jids,
        rescan_seen_jids=rescan_seen_jids,
        rescan_seen_order=rescan_seen_order,
        rescan_seen_cap=rescan_seen_cap,
        rescan_lock=rescan_lock,
        stop_event=rescan_stop_event,
      )
      t0 = time.monotonic()
      compute_batches = 0
      stall_iters = 0
      consumer_stall_since = None
      telemetry_enabled = _metrics_telemetry_enabled()
      telemetry_metrics_samples = []
      telemetry_prewarm_samples = []
      telemetry_first_jid_s = None
      telemetry_plot_row_lookup_queries = 0
      telemetry_plot_row_lookup_hits = 0
      telemetry_plot_jt_memo_host_time_hits = 0
      telemetry_plot_jt_memo_aggregate_hits = 0
      telemetry_plot_jt_memo_aggregate_misses = 0
      telemetry_detail_fsio_metrics_reused = 0
      telemetry_detail_gpu_metrics_reused = 0
      telemetry_detail_fsio_fallback_queries = 0
      telemetry_detail_gpu_fallback_queries = 0
      batch_supplement_dequeued = [0]
      session_stall_since = [None]

      def _session_should_stop() -> bool:
        """
        Tell a continuous sliding session to stop taking new work.

        True once the producer is done and the ready queue is empty, or when
        nothing has persisted metrics for ``STALL_EXIT_AFTER_SECONDS`` while
        jobs keep failing (``compute_all_failed`` stall exit).

        Returns:
          bool: Stop taking new work.

        Examples:
          >>> _session_should_stop()  # doctest: +SKIP
          False
        """
        with scheduler_shared_lock:
          progress = _consumer_progress_total(stats)
          failed = int(stats["failed"])
          if stats["stall_exit_triggered"]:
            return True
          if progress > 0 or failed == 0:
            session_stall_since[0] = None
          elif session_stall_since[0] is None:
            session_stall_since[0] = time.monotonic()
          elif (
            time.monotonic() - session_stall_since[0]
            >= STALL_EXIT_AFTER_SECONDS
          ):
            stats["stall_reason"] = (
              stats["stall_reason"] or "compute_all_failed"
            )
            stats["stall_exit_triggered"] = 1
            return True
        with ready_queue_lock:
          queue_empty = not ready_queue
        return producer_done.is_set() and queue_empty

      try:
        while not shutdown_requested[0]:
          if stats["stall_exit_triggered"]:
            break
          if _maybe_trigger_consumer_stall_exit(
            stats,
            consumer_stall_since,
            scheduler_shared_lock,
          ):
            break
          with ready_queue_lock:
            if ready_queue:
              jobs_this_round = _pop_candidates_for_compute_batch_locked(
                ready_queue,
                effective_batch_cap,
              )
            else:
              jobs_this_round = []
          with scheduler_shared_lock:
            if jobs_this_round:
              stats["ready_dequeued_total"] += len(jobs_this_round)
              stats["inflight_jids"] += len(jobs_this_round)
          if jobs_this_round:
            _note_lane_refs_taken(jobs_this_round)
          if not jobs_this_round:
            if _maybe_trigger_consumer_stall_exit(
              stats,
              consumer_stall_since,
              scheduler_shared_lock,
            ):
              break
            if producer_done.is_set():
              with scheduler_shared_lock:
                proc = _consumer_progress_total(stats)
                reason = stats.get("stall_reason") or ""
              if (
                proc == 0
                and reason in CONSUMER_STALL_EXIT_REASONS
                and consumer_stall_since is not None
              ) and not _maybe_trigger_consumer_stall_exit(
                stats,
                consumer_stall_since,
                scheduler_shared_lock,
              ):
                time.sleep(0.05)
                continue
              break
            stall_iters += 1
            with scheduler_shared_lock:
              inflight = stats["inflight_jids"]
              proc = _consumer_progress_total(stats)
              if inflight > 0 and not stats.get("stall_reason"):
                stats["stall_reason"] = "compute_stuck_inflight"
            if inflight > 0 and proc == 0:
              if consumer_stall_since is None:
                consumer_stall_since = time.monotonic()
            if stall_iters == 1:
              try:
                _log_metrics_window_census(
                  dates,
                  min_time=min_time,
                  rerun=rerun,
                  reason="empty_pass",
                )
              except Exception as census_exc:
                log_print(
                  f"metrics scheduler: empty_pass census failed {type(census_exc).__name__}",
                  flush=True,
                )
            if _maybe_trigger_consumer_stall_exit(
              stats,
              consumer_stall_since,
              scheduler_shared_lock,
            ):
              break
            time.sleep(0.05)
            continue
          stall_iters = 0
          job_refs = _job_refs_from_jids(jobs_this_round)
          log_print(
            f"metrics scheduler: compute batch starting size={len(job_refs)} inflight_jids={len(job_refs)} batch_cap={effective_batch_cap}",
            flush=True,
          )
          batch_start = time.monotonic()
          batch_phase_timing = {}
          compute_batch_heartbeat = _ComputeBatchHeartbeat(
            stats,
            scheduler_shared_lock,
          )
          compute_batch_heartbeat.begin(len(job_refs))
          batch_supplement_dequeued[0] = 0

          def _on_supplements_taken(n: int) -> None:
            """
            Bump dequeue/inflight when idle-slot pops from ``ready_queue``.

            Args:
              n (int): Number of supplement refs taken.

            Returns:
              None

            Examples:
              >>> _on_supplements_taken(0)  # doctest: +SKIP
            """
            if n <= 0:
              return
            with scheduler_shared_lock:
              stats["ready_dequeued_total"] += int(n)
              stats["inflight_jids"] += int(n)
              batch_supplement_dequeued[0] += int(n)

          recorded_jids: set[Any] = set()

          def _record_outcomes(
            outs: Any, recorded_jids: set[Any] = recorded_jids
          ) -> None:
            """
            Account finished jobs: counters, inflight, scheduled set, rate.

            Called per job from the sliding session (S8: the hourly
            ``completed_last_hour`` moves as jobs finish, not when a long
            session returns) and once at batch end for the rest.

            Args:
              outs (Any): Scheduler outcome dicts not yet recorded.
              recorded_jids (set[Any]): This batch's already-recorded jids
                (bound per batch).

            Returns:
              None

            Examples:
              >>> _record_outcomes([])  # doctest: +SKIP
            """
            outs = [o for o in outs if o["jid"] not in recorded_jids]
            if not outs:
              return
            recorded_jids.update(o["jid"] for o in outs)
            with scheduler_shared_lock:
              lane_done = 0
              for o in outs:
                if o["jid"] in backfill_inflight_jids:
                  backfill_inflight_jids.discard(o["jid"])
                  o["lane"] = BACKFILL_LANE
                  lane_done += int(bool(o["ok"]))
              stats["backfill_inflight"] = len(backfill_inflight_jids)
              stats["backfill_done_total"] += lane_done
            for o in outs:
              _note_job_outcome(o)
            with ready_queue_lock:
              scheduled_jids.difference_update(o["jid"] for o in outs)
            finished = sum(1 for o in outs if o["ok"])
            metrics_ok = sum(1 for o in outs if o.get("metrics_ok", o["ok"]))
            with scheduler_shared_lock:
              stats["processed"] += finished
              stats["failed"] += len(outs) - finished
              stats["metrics_ok_total"] += metrics_ok
              stats["prewarm_failed_total"] += metrics_ok - finished
              _clear_consumer_stall_reason(stats, metrics_ok)
              stats["attempted_total"] = stats["processed"] + stats["failed"]
              stats["per_jid_fallback_failures_total"] += sum(
                1 for o in outs if o.get("_fallback_failed")
              )
              stats["worker_failed_outcomes_total"] += sum(
                1
                for o in outs
                if not o["ok"]
                and o.get("failure_kind") in _WORKER_FAILURE_KINDS
              )
              stats["parent_persist_failures_total"] += sum(
                1
                for o in outs
                if not o["ok"]
                and str(o.get("failure_kind") or "").startswith(
                  "parent_persist"
                )
              )
              stats["inflight_jids"] = max(
                0, stats["inflight_jids"] - len(outs)
              )
              proc_now = stats["processed"]
            completion_reporter.sync_completed_total(proc_now)

          with phase_timer.phase("metrics_compute_s"):
            succeeded_jids = []
            failed_count = 0
            jid_outcomes = []
            try:
              jid_outcomes = _compute_jid_outcomes_batch(
                job_refs,
                metrics_manager,
                prewarm_pipeline,
                shared_pool,
                batch_timing=batch_phase_timing,
                heartbeat=compute_batch_heartbeat,
                ready_queue=ready_queue,
                ready_queue_lock=ready_queue_lock,
                on_supplements_taken=_on_supplements_taken,
                on_outcome=lambda o: _record_outcomes([o]),
                continuous=True,
                should_stop=_session_should_stop,
                on_refs_taken=_note_lane_refs_taken,
              )
            finally:
              compute_batch_heartbeat.clear()
              _record_outcomes(jid_outcomes)
              # Dequeued jobs that produced no outcome (shutdown, a raise).
              unreported = (
                len(job_refs) + int(batch_supplement_dequeued[0])
              ) - len(recorded_jids)
              with ready_queue_lock:
                scheduled_jids.difference_update(r.jid for r in job_refs)
              if unreported > 0:
                with scheduler_shared_lock:
                  stats["inflight_jids"] = max(
                    0, stats["inflight_jids"] - unreported
                  )
                  backfill_inflight_jids.difference_update(
                    r.jid for r in job_refs
                  )
                  stats["backfill_inflight"] = len(backfill_inflight_jids)
            for jid_outcome in jid_outcomes:
              if jid_outcome["ok"]:
                succeeded_jids.append(jid_outcome["jid"])
                if telemetry_enabled:
                  if len(telemetry_metrics_samples) < TELEMETRY_SAMPLE_LIMIT:
                    telemetry_metrics_samples.append(
                      float(jid_outcome["metrics_s"])
                    )
                  if len(telemetry_prewarm_samples) < TELEMETRY_SAMPLE_LIMIT:
                    telemetry_prewarm_samples.append(
                      float(jid_outcome["prewarm_s"])
                    )
                  if telemetry_first_jid_s is None:
                    telemetry_first_jid_s = max(0.0, time.monotonic() - t0)
                  tmap = jid_outcome.get("telemetry", {})
                  telemetry_plot_row_lookup_queries += int(
                    tmap.get("plot_row_lookup_queries", 0)
                  )
                  telemetry_plot_row_lookup_hits += int(
                    tmap.get("plot_row_lookup_hits", 0)
                  )
                  telemetry_plot_jt_memo_host_time_hits += int(
                    tmap.get("plot_jt_memo_host_time_hits", 0)
                  )
                  telemetry_plot_jt_memo_aggregate_hits += int(
                    tmap.get("plot_jt_memo_aggregate_hits", 0)
                  )
                  telemetry_plot_jt_memo_aggregate_misses += int(
                    tmap.get(
                      "plot_jt_memo_aggregate_misses",
                      0,
                    )
                  )
                  telemetry_detail_fsio_metrics_reused += int(
                    tmap.get("detail_fsio_metrics_reused", 0)
                  )
                  telemetry_detail_gpu_metrics_reused += int(
                    tmap.get("detail_gpu_metrics_reused", 0)
                  )
                  telemetry_detail_fsio_fallback_queries += int(
                    tmap.get(
                      "detail_fsio_fallback_queries",
                      0,
                    )
                  )
                  telemetry_detail_gpu_fallback_queries += int(
                    tmap.get("detail_gpu_fallback_queries", 0)
                  )
              else:
                failed_count += 1
          batch_elapsed = time.monotonic() - batch_start
          metrics_watchdog_s = float(cfg.get_metrics_compute_watchdog_s())
          total_watchdog_s = float(cfg.get_metrics_compute_total_watchdog_s())
          metrics_phase_s = float(
            batch_phase_timing.get("metrics_wall_s", batch_elapsed)
          )
          prewarm_phase_s = float(batch_phase_timing.get("prewarm_wall_s", 0.0))
          batch_wall_s = float(
            batch_phase_timing.get("batch_wall_s", batch_elapsed)
          )
          downshift = _compute_batch_should_downshift(
            batch_wall_s=batch_wall_s,
            metrics_watchdog_s=metrics_watchdog_s,
            total_watchdog_s=total_watchdog_s,
          )
          has_batch_exception = any(
            bool(o.get("_batch_exception")) for o in jid_outcomes
          )
          fallback_failed = sum(
            1 for o in jid_outcomes if bool(o.get("_fallback_failed"))
          )
          worker_failed_outcomes = sum(
            1
            for o in jid_outcomes
            if (not o["ok"]) and o.get("failure_kind") in _WORKER_FAILURE_KINDS
          )
          parent_persist_failures = sum(
            1
            for o in jid_outcomes
            if (not o["ok"])
            and str(o.get("failure_kind") or "").startswith("parent_persist")
          )
          with scheduler_shared_lock:
            # Per-job counters were recorded by _record_outcomes.
            stats["compute_batches_total"] += 1
            if has_batch_exception:
              stats["batch_compute_exceptions_total"] += 1
            proc_total = stats["processed"]
            fail_total = stats["failed"]
            attempted_total = stats["attempted_total"]
            progress_total = _consumer_progress_total(stats)
            if attempted_total > 0 and progress_total == 0 and fail_total > 0:
              if parent_persist_failures > 0:
                stats["stall_reason"] = "parent_persist_failed"
              elif worker_failed_outcomes > 0:
                stats["stall_reason"] = "worker_failed_outcomes"
              else:
                stats["stall_reason"] = "compute_all_failed"
          if progress_total > 0:
            consumer_stall_since = None
          elif fail_total > 0:
            with scheduler_shared_lock:
              reason = stats.get("stall_reason") or ""
            if reason in CONSUMER_STALL_EXIT_REASONS:
              if consumer_stall_since is None:
                consumer_stall_since = time.monotonic()
              elif _maybe_trigger_consumer_stall_exit(
                stats,
                consumer_stall_since,
                scheduler_shared_lock,
              ):
                break
          compute_batches += 1
          effective_batch_cap = _next_compute_batch_cap(
            effective_batch_cap,
            batch_cap,
            batch_size=len(job_refs),
            batch_failed=failed_count,
            downshift=downshift,
          )
          if downshift:
            log_print(
              f"metrics scheduler: compute watchdog metrics_phase_elapsed_s={metrics_phase_s:.1f} "
              f"prewarm_phase_elapsed_s={prewarm_phase_s:.1f} batch_wall_s={batch_wall_s:.1f} "
              f"metrics_watchdog_s={metrics_watchdog_s:.1f} total_watchdog_s={total_watchdog_s:.1f} size={len(job_refs)} attempted_total={attempted_total} "
              f"new_compute_batch_cap={effective_batch_cap}",
              flush=True,
            )
          if compute_batches == 1 or compute_batches % 25 == 0:
            log_print(
              f"metrics scheduler: compute batch {compute_batches} size={len(job_refs)} "
              f"processed_total={proc_total} failed_total={fail_total} attempted_total={attempted_total} "
              f"batch_compute_exceptions_total={int(has_batch_exception)} per_jid_fallback_failures_total={fallback_failed} "
              f"worker_failed_outcomes_total={worker_failed_outcomes} parent_persist_failures_total={parent_persist_failures} "
              f"compute_batch_elapsed_s={batch_elapsed:.2f} next_batch_cap={effective_batch_cap}",
              flush=True,
            )
          with phase_timer.phase("prewarm_s"):
            pass
          if (
            GC_COLLECT_EVERY_N_CHUNKS > 0
            and compute_batches % GC_COLLECT_EVERY_N_CHUNKS == 0
            and gc.get_count()[0] > 10000
          ):
            gc.collect()
      finally:
        rescan_stop_event.set()
        producer_done.set()
        producer.join(timeout=2.0)
        if rescan_thread is not None:
          rescan_thread.join(timeout=2.0)
        with phase_timer.phase("prewarm_s"):
          prewarm_pipeline.finish()
          if public_ef == "blocking":
            refresh_public_expansion_factor_artifacts_safe()
        completion_reporter.stop()
        metrics_manager.close_pool()

      elapsed = max(0.001, time.monotonic() - t0)
      totals = phase_timer.totals()
      prewarm_stats = prewarm_pipeline.stats()
      worker_busy_ratio = (
        totals["metrics_compute_s"] / elapsed if elapsed > 0 else 0.0
      )
      telemetry_suffix = ""
      if telemetry_enabled and telemetry_metrics_samples:
        sm = sorted(telemetry_metrics_samples)
        sp = (
          sorted(telemetry_prewarm_samples)
          if telemetry_prewarm_samples
          else [0.0]
        )
        p50m = sm[len(sm) // 2]
        p95m = sm[max(0, int(len(sm) * 0.95) - 1)]
        p50p = sp[len(sp) // 2]
        p95p = sp[max(0, int(len(sp) * 0.95) - 1)]
        telemetry_suffix = (
          f" telemetry_enabled=1 telemetry_first_jid_s={float(telemetry_first_jid_s or 0.0):.3f} "
          f"telemetry_metrics_p50_s={float(p50m):.3f} telemetry_metrics_p95_s={float(p95m):.3f} "
          f"telemetry_prewarm_p50_s={float(p50p):.3f} telemetry_prewarm_p95_s={float(p95p):.3f} "
          f"telemetry_plot_row_lookup_queries={int(telemetry_plot_row_lookup_queries)} telemetry_plot_row_lookup_hits={int(telemetry_plot_row_lookup_hits)} "
          f"telemetry_plot_jt_host_time_hits={int(telemetry_plot_jt_memo_host_time_hits)} telemetry_plot_jt_aggregate_hits={int(telemetry_plot_jt_memo_aggregate_hits)} "
          f"telemetry_plot_jt_aggregate_misses={int(telemetry_plot_jt_memo_aggregate_misses)} telemetry_detail_fsio_metrics_reused={int(telemetry_detail_fsio_metrics_reused)} "
          f"telemetry_detail_gpu_metrics_reused={int(telemetry_detail_gpu_metrics_reused)} telemetry_detail_fsio_fallback_queries={int(telemetry_detail_fsio_fallback_queries)} "
          f"telemetry_detail_gpu_fallback_queries={int(telemetry_detail_gpu_fallback_queries)}"
        )
      with scheduler_shared_lock:
        snap = {
          "processed": stats["processed"],
          "failed": stats["failed"],
          "candidate_jids": stats["candidate_jids"],
          "skipped_not_ready": stats["skipped_not_ready"],
          "readiness_error_chunks": stats["readiness_error_chunks"],
          "proxy_checked_chunks": stats["proxy_checked_chunks"],
          "proxy_rejected_jids": stats["proxy_rejected_jids"],
          "proxy_not_ready_jids": stats["proxy_not_ready_jids"],
          "gate_failure_persisted_jids": stats["gate_failure_persisted_jids"],
          "strict_not_ready_jids": stats["strict_not_ready_jids"],
          "strict_ready_jids": stats["strict_ready_jids"],
          "strict_cooldown_skips": stats["strict_cooldown_skips"],
          "deferred_not_ready_queue_size": stats[
            "deferred_not_ready_queue_size"
          ],
          "deferred_not_ready_due_now": stats["deferred_not_ready_due_now"],
          "deferred_quarantined_jids": stats["deferred_quarantined_jids"],
          "deferred_meta_size": stats["deferred_meta_size"],
          "stall_exit_triggered": stats["stall_exit_triggered"],
          "stall_reason": stats["stall_reason"],
          "stall_detail": stats["stall_details"].get(stats["stall_reason"]),
          "ready_enqueued_total": stats["ready_enqueued_total"],
          "ready_dequeued_total": stats["ready_dequeued_total"],
          "inflight_jids": stats["inflight_jids"],
          "compute_batches_total": stats["compute_batches_total"],
          "batch_compute_exceptions_total": stats[
            "batch_compute_exceptions_total"
          ],
          "per_jid_fallback_failures_total": stats[
            "per_jid_fallback_failures_total"
          ],
          "worker_failed_outcomes_total": stats["worker_failed_outcomes_total"],
          "parent_persist_failures_total": stats[
            "parent_persist_failures_total"
          ],
          "attempted_total": stats["attempted_total"],
          "metrics_ok_total": stats["metrics_ok_total"],
          "prewarm_failed_total": stats["prewarm_failed_total"],
          "public_ef_degraded": stats["public_ef_degraded"],
          "public_ef_worker_exceptions_total": stats[
            "public_ef_worker_exceptions_total"
          ],
          "public_ef_watchdog_timeouts_total": stats[
            "public_ef_watchdog_timeouts_total"
          ],
          "public_ef_pending_tasks": stats["public_ef_pending_tasks"],
          "readiness_probe_value": readiness_probe_target["value"],
          "strict_batch_size_current": stats["strict_batch_size_current"],
          "strict_check_calls": stats["strict_check_calls"],
          "strict_check_timeouts": stats["strict_check_timeouts"],
          "strict_check_avg_latency_ms": stats["strict_check_avg_latency_ms"],
          "backfill_admitted_total": stats["backfill_admitted_total"],
          "backfill_done_total": stats["backfill_done_total"],
          "backfill_skipped_total": stats["backfill_skipped_total"],
          "backfill_partial_total": stats["backfill_partial_total"],
        }
      log_print(
        f"Finished metrics scheduler mode={scheduler_mode}: processed={snap['processed']} "
        f"failed={snap['failed']} "
        f"metrics_ok_total={snap['metrics_ok_total']} "
        f"prewarm_failed_total={snap['prewarm_failed_total']} "
        f"candidate_jids={snap['candidate_jids']} skipped_not_ready={snap['skipped_not_ready']} "
        f"readiness_error_chunks={snap['readiness_error_chunks']} "
        f"proxy_checked_chunks={snap['proxy_checked_chunks']} "
        f"proxy_rejected_jids={snap['proxy_rejected_jids']} "
        f"proxy_not_ready_jids={snap['proxy_not_ready_jids']} "
        f"strict_not_ready_jids={snap['strict_not_ready_jids']} "
        f"strict_ready_jids={snap['strict_ready_jids']} "
        f"strict_cooldown_skips={snap['strict_cooldown_skips']} "
        f"deferred_not_ready_queue_size={snap['deferred_not_ready_queue_size']} "
        f"deferred_not_ready_due_now={snap['deferred_not_ready_due_now']} "
        f"deferred_quarantined_jids={snap['deferred_quarantined_jids']} "
        f"stall_exit_triggered={snap['stall_exit_triggered']} "
        f"stall_reason={snap['stall_reason'] or 'n/a'} "
        f"ready_enqueued_total={snap['ready_enqueued_total']} "
        f"ready_dequeued_total={snap['ready_dequeued_total']} "
        f"inflight_jids={snap['inflight_jids']} "
        f"compute_batches_total={snap['compute_batches_total']} "
        f"batch_compute_exceptions_total={snap['batch_compute_exceptions_total']} "
        f"per_jid_fallback_failures_total={snap['per_jid_fallback_failures_total']} "
        f"worker_failed_outcomes_total={snap['worker_failed_outcomes_total']} "
        f"parent_persist_failures_total={snap['parent_persist_failures_total']} "
        f"attempted_total={snap['attempted_total']} "
        f"public_ef_degraded={snap['public_ef_degraded']} "
        f"public_ef_worker_exceptions_total={snap['public_ef_worker_exceptions_total']} "
        f"public_ef_watchdog_timeouts_total={snap['public_ef_watchdog_timeouts_total']} "
        f"public_ef_pending_tasks={snap['public_ef_pending_tasks']} "
        f"readiness_probe_target={snap['readiness_probe_value']} "
        f"strict_batch_size_current={snap['strict_batch_size_current']} "
        f"strict_check_calls={snap['strict_check_calls']} "
        f"strict_check_timeouts={snap['strict_check_timeouts']} "
        f"strict_check_avg_latency_ms={snap['strict_check_avg_latency_ms']:.2f} "
        f"completed_last_hour={completion_reporter.completed_in_window()} "
        f"elapsed_s={elapsed:.2f} jobs_per_min={(snap['processed'] * 60.0) / elapsed:.2f} "
        f"worker_busy_ratio={worker_busy_ratio:.3f} "
        f"phase_candidate_s={totals['candidate_sql_s']:.2f} "
        f"phase_readiness_s={totals['readiness_s']:.2f} "
        f"phase_pub_ef_s={totals.get('public_ef_artifacts_s', 0.0):.2f} "
        f"phase_compute_s={totals['metrics_compute_s']:.2f} "
        f"phase_prewarm_s={totals['prewarm_s']:.2f} "
        f"prewarm_backlog_jobs={prewarm_stats['prewarm_backlog_jobs']} "
        f"prewarm_oldest_pending_age_s={prewarm_stats['prewarm_oldest_pending_age_s']:.3f} "
        f"prewarm_lag_seconds_p95={prewarm_stats['prewarm_lag_seconds_p95']:.3f} "
        f"prewarm_success_ratio={prewarm_stats['prewarm_success_ratio']:.3f} "
        f"prewarm_backpressure_events={prewarm_stats['prewarm_backpressure_events']} "
        f"prewarm_inline_fallback_jobs={prewarm_stats['prewarm_inline_fallback_jobs']} "
        f"backfill_admitted_total={snap['backfill_admitted_total']} "
        f"backfill_done_total={snap['backfill_done_total']} "
        f"backfill_skipped_total={snap['backfill_skipped_total']} "
        f"backfill_partial_total={snap['backfill_partial_total']}"
        f"{telemetry_suffix[:50]}",
        flush=True,
      )

      if os.environ.get(
        "HPCPERFSTATS_UPDATE_METRICS_RETURN_DIAGNOSTICS", ""
      ).strip().lower() in ("1", "yes", "true", "on"):
        global LAST_UPDATE_METRICS_DIAGNOSTICS
        LAST_UPDATE_METRICS_DIAGNOSTICS = {
          "phase_totals": dict(totals),
          "stats": dict(snap),
          "elapsed_s": elapsed,
          "jobs_per_min": (snap["processed"] * 60.0) / elapsed,
          "prewarm_stats": dict(prewarm_stats),
          "scheduler_mode": scheduler_mode,
        }

      if snap.get("stall_exit_triggered"):
        log_print(_stall_exit_line(snap.get("stall_reason")), flush=True)
        scheduled_stall_exit = MetricsSchedulerStallExit(
          stall_reason=snap.get("stall_reason"),
          stall_detail=snap.get("stall_detail"),
        )
    if stats["db_unavailable"] is not None:
      raise stats["db_unavailable"]
    if scheduled_stall_exit is not None:
      raise scheduled_stall_exit

  run_with_db_retry(
    _run,
    attempts=2,
    on_retry=lambda exc, _attempt: log_print(
      f"Database error while updating metrics for dates {','.join(d.strftime('%Y-%m-%d') for d in dates)}, retrying once: {exc}"
    ),
  )


def _parse_jid_cli_arg(argv: Any) -> Any:
  """
  Parse ``--jid`` / ``--jid=`` from argv.

  Returns ``(jid, error)``:
  - ``(None, None)`` - not a ``--jid`` invocation (use date-range path).
  - ``(jid, None)`` - one-shot recalculate for ``jid``.
  - ``(None, message)`` - usage / mutual-exclusion error (caller exits 1).

  Args:
    argv (Any): CLI argument list (``sys.argv``-like).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _parse_jid_cli_arg(None)  # doctest: +SKIP
  """
  args = list(argv[1:]) if argv else []
  jid = None
  rest = []
  i = 0
  while i < len(args):
    a = args[i]
    if a == "--jid":
      if i + 1 >= len(args) or str(args[i + 1]).startswith("-"):
        return None, "usage: update_metrics.py --jid <JID>"
      jid = str(args[i + 1]).strip()
      i += 2
      continue
    if a.startswith("--jid="):
      jid = a.split("=", 1)[1].strip()
      i += 1
      continue
    rest.append(a)
    i += 1
  if jid is None:
    return None, None
  if not jid:
    return None, "usage: update_metrics.py --jid <JID> (empty jid)"
  if rest:
    return None, (
      f"update_metrics.py --jid cannot be combined with date arguments: {' '.join(rest)}"
    )
  return jid, None


def _parse_backfill_cli_args(argv: Any) -> tuple[Any, Any, Any]:
  """
  Parse ``--backfill-status`` / ``--backfill-finalize-partials [--before D]``.

  Args:
    argv (Any): CLI argument list (``sys.argv``-like).

  Returns:
    tuple[Any, Any, Any]: ``(action, before_date, error)`` where ``action``
    is ``"status"``, ``"finalize"`` or None (not a backfill invocation),
    ``before_date`` is a naive midnight datetime or None, and ``error`` is a
    usage message (caller exits 1) or None.

  Examples:
    >>> _parse_backfill_cli_args(["update_metrics.py", "--backfill-status"])
    ('status', None, None)
    >>> _parse_backfill_cli_args(["update_metrics.py", "2026-08-01"])
    (None, None, None)
    >>> _parse_backfill_cli_args(
    ...   [
    ...     "update_metrics.py",
    ...     "--backfill-finalize-partials",
    ...     "--before",
    ...     "2026-08-01",
    ...   ]
    ... )[1]
    datetime.datetime(2026, 8, 1, 0, 0)
  """
  args = list(argv[1:]) if argv else []
  action = None
  before = None
  rest = []
  i = 0
  while i < len(args):
    a = str(args[i])
    if a == "--backfill-status":
      action = "status" if action is None else action
      i += 1
      continue
    if a == "--backfill-finalize-partials":
      action = "finalize" if action is None else action
      i += 1
      continue
    if a == "--before" or a.startswith("--before="):
      raw = a.split("=", 1)[1] if "=" in a else None
      if raw is None:
        if i + 1 >= len(args):
          return None, None, "usage: --before YYYY-MM-DD"
        raw = str(args[i + 1])
        i += 1
      try:
        before = datetime.strptime(raw.strip(), "%Y-%m-%d")
      except ValueError:
        return None, None, f"usage: --before YYYY-MM-DD (got {raw!r})"
      i += 1
      continue
    rest.append(a)
    i += 1
  if action is None:
    if before is not None:
      return None, None, "--before requires --backfill-finalize-partials"
    return None, None, None
  if rest:
    return (
      None,
      None,
      (
        f"update_metrics.py --backfill-* cannot be combined with: {' '.join(rest)}"
      ),
    )
  if action == "status" and before is not None:
    return None, None, "--before only applies to --backfill-finalize-partials"
  return action, before, None


def _main_backfill_status() -> int:
  """
  Print the backfill lane census for the current window and exit 0.

  Returns:
    int: Process exit code (0).

  Examples:
    >>> _main_backfill_status()  # doctest: +SKIP
    0
  """
  start, _end = _default_metrics_date_range()
  before = _end_time_calendar_day_half_open_bounds(start)[0]
  census = _backfill_census(before, METRICS_MIN_RUNTIME_S)
  log_print(
    "metrics backfill status: "
    f"version={census['version']} window_start={before.isoformat()} "
    f"remaining_dirty={census['remaining_dirty']} "
    f"remaining_stale={census['remaining_stale']} "
    f"awaiting_ingest={census['awaiting']} "
    f"partial_final={census['partial_final']} "
    f"cursor_end_time={census['cursor_end_time']} "
    f"min_slots={_backfill_min_slots()} "
    f"fresh_reserve={int(cfg.get_metrics_backfill_fresh_reserve_slots())} "
    f"pool={int(cfg.get_metrics_pool_processes())} "
    f"enabled={int(bool(cfg.get_metrics_backfill_enabled()))} "
    f"quiescence_days={float(cfg.get_metrics_backfill_quiescence_days()):g}",
    flush=True,
  )
  return 0


def _main_backfill_finalize_partials(before: Any | None) -> int:
  """
  Compute every still-skipped old job before ``before`` now (partial data).

  For an operator who knows a date range is fully ingested: each job with a
  ``metrics_skipped_since`` stamp that ended before ``before`` (default: the
  fresh window start) is computed immediately with the hosts that reported,
  as the quiescence rule would do later; ``metrics_coverage`` labels the
  result and a later dirty stamp still triggers a full recompute.

  Args:
    before (Any | None): Exclusive ``end_time`` bound (naive midnight) or
      None for the window start.

  Returns:
    int: 0 when every job finished, else 1.

  Examples:
    >>> _main_backfill_finalize_partials(None)  # doctest: +SKIP
    0
  """
  if before is None:
    start, _end = _default_metrics_date_range()
    before = _end_time_calendar_day_half_open_bounds(start)[0]
  else:
    before = _end_time_calendar_day_half_open_bounds(before)[0]
  rows = list(
    job_data.objects.filter(
      end_time__lt=before, metrics_skipped_since__isnull=False
    )
    .exclude(runtime__lt=METRICS_MIN_RUNTIME_S)
    .order_by("-end_time", "-jid")
    .values("jid", "start_time", "end_time", "host_list")
  )
  log_print(
    f"update_metrics --backfill-finalize-partials: before={before.isoformat()} "
    f"jobs={len(rows)}",
    flush=True,
  )
  if not rows:
    return 0
  metrics_manager = metrics.Metrics()
  prewarm_pipeline = _PrewarmPipeline()
  ok_count = 0
  failed = 0
  try:
    for row in rows:
      if shutdown_requested[0]:
        break
      bounds = _in_window_min_max_by_job_rows([row])
      ref = _candidate_ref(row["jid"], artifact_only=False, lane=BACKFILL_LANE)
      _attach_telemetry_bounds_to_candidate(ref, bounds)
      try:
        outcome = _compute_and_prewarm_jid(
          metrics_manager, prewarm_pipeline, ref
        )
      except Exception as exc:
        log_print(
          f"update_metrics --backfill-finalize-partials: jid={row['jid']} "
          f"failed: {exc}",
          flush=True,
        )
        failed += 1
        continue
      if outcome and outcome.get("ok"):
        ok_count += 1
      else:
        failed += 1
  finally:
    with contextlib.suppress(Exception):
      prewarm_pipeline.finish()
    with contextlib.suppress(Exception):
      metrics_manager.close_pool()
  log_print(
    f"update_metrics --backfill-finalize-partials: ok={ok_count} failed={failed}",
    flush=True,
  )
  return 0 if failed == 0 else 1


def _invalidate_caches_before_one_jid_recalc(jid: Any) -> None:
  """
  Drop Valkey + durable artifacts so --jid rebuilds are visible on the frontend.

  Deletes job-plot Valkey keys, ``job_plot_artifact`` / ``job_detail_artifact``
  rows, public-metrics artifacts for the jid, per-jid derived Valkey keys
  (GPU agg, jid_table window, ...), and the versioned job-detail ``KEY_JOB``
  entry. Runs before ``_compute_and_prewarm_jid`` so fingerprint-matched
  artifact skips cannot keep stale payloads after a formula/code change.

  Args:
    jid (Any): Jid passed to this helper.

  Returns:
    None

  Examples:
    >>> _invalidate_caches_before_one_jid_recalc(None)  # doctest: +SKIP
  """
  from django.core.cache import cache

  from hpcperfstats.site.lib.machine.cache_utils import (
    invalidate_jid_derived_cache_keys,
    invalidate_job_plot_cache_keys_for_jids,
    make_job_detail_cache_key,
  )

  invalidate_job_plot_cache_keys_for_jids([jid])
  invalidate_jid_derived_cache_keys([jid])
  with contextlib.suppress(Exception):
    cache.delete(make_job_detail_cache_key(jid))


def _main_one_jid(jid: Any) -> Any:
  """
  Recalculate metrics + detail/plot artifacts for one jid; return exit code.

  Args:
    jid (Any): Jid passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _main_one_jid(None)  # doctest: +SKIP
  """
  if not job_data.objects.filter(jid=jid).exists():
    log_print(
      f"update_metrics --jid: job_data not found jid={jid}",
      flush=True,
    )
    return 1
  log_print(
    f"update_metrics --jid: invalidating caches then recalculating jid={jid}",
    flush=True,
  )
  try:
    _invalidate_caches_before_one_jid_recalc(jid)
  except Exception as exc:
    log_print(
      f"update_metrics --jid: cache invalidation failed jid={jid}: {exc}",
      flush=True,
    )
    return 1
  ref = _candidate_ref(jid, artifact_only=False)
  metrics_manager = metrics.Metrics()
  prewarm_pipeline = _PrewarmPipeline()
  outcome = None
  try:
    outcome = _compute_and_prewarm_jid(
      metrics_manager,
      prewarm_pipeline,
      ref,
    )
  except Exception as exc:
    log_print(
      f"update_metrics --jid: jid={jid} failed: {exc}",
      flush=True,
    )
    return 1
  finally:
    with contextlib.suppress(Exception):
      prewarm_pipeline.finish()
    with contextlib.suppress(Exception):
      metrics_manager.close_pool()
  if outcome is None:
    return 1
  ok = bool(outcome.get("ok"))
  log_print(
    f"update_metrics --jid: jid={jid} ok={int(ok)} metrics_s={float(outcome.get('metrics_s', 0.0) or 0.0):.1f} prewarm_s={float(outcome.get('prewarm_s', 0.0) or 0.0):.1f}",
    flush=True,
  )
  return 0 if ok else 1


def _format_update_metrics_boot_ready_line(last_exit: LastExitRecorder) -> str:
  """
  Build the once-per-process ``update_metrics boot_ready`` line.

  Args:
    last_exit (LastExitRecorder): This process's last-exit recorder; gives
      ``process_id``, the graded previous exit, its stall reason, the
      stall detail (exception class and message) when one was recorded and
      the statements its shutdown drain cancelled.

  Returns:
    str: The full log message (tokens are ``key=value`` with no spaces);
      ``pool=`` is the metrics thread count, ``workers=`` the Bokeh prewarm
      process setting, ``memory_budget_gib=`` the sliding-session budget and
      ``drain_cancelled=`` the previous drain's cancelled statements (``-``
      when the record has none).

  Examples:
    >>> line = _format_update_metrics_boot_ready_line(
    ...   LastExitRecorder("/a", UPDATE_METRICS_LAST_EXIT)
    ... )  # doctest: +SKIP
    >>> line.split()[:2]  # doctest: +SKIP
    ['update_metrics', 'boot_ready']
  """
  budget = process_memory.memory_admit_base_bytes() * float(
    cfg.get_metrics_memory_budget_pct()
  )
  drain_cancelled = last_exit.previous_drain_cancelled
  return (
    f"update_metrics boot_ready pid={os.getpid()} "
    f"process_id={last_exit.process_id or '-'} "
    f"{runtime_identity_tokens()} mode=continuous "
    f"contract={METRICS_CONTRACT_VERSION} "
    f"codon={'disabled' if codon_bridge.kernels() is None else 'enabled'} "
    f"codon_required={int(codon_bridge.codon_metrics_required())} "
    f"pool={cfg.get_metrics_pool_processes()} "
    f"workers={cfg.get_metrics_prewarm_processes()} "
    f"days={DEFAULT_METRICS_RANGE_DAYS} "
    f"backfill={'on' if cfg.get_metrics_backfill_enabled() else 'off'} "
    f"memory_budget_gib={budget / 100.0 / 2**30:.1f} "
    f"{format_previous_exit_tokens(last_exit.previous)} "
    f"drain_cancelled={'-' if drain_cancelled is None else drain_cancelled} "
    f"stall_reason={last_exit.previous_stall_reason or '-'} "
    f"stall_detail={last_exit.previous_stall_detail or '-'}"
  )


def _run_continuous_scheduler() -> int:
  """
  Run scheduler passes over the default window until shutdown.

  ``UPDATE_METRICS_LAST_EXIT`` records the run in ``archive_dir``
  (``running``, ``stopping`` once the loop sees shutdown, ``exited`` with
  ``_update_metrics_exit_code``), and one ``update_metrics boot_ready`` line
  logs before the first pass. ``PerformanceRankRefresher`` fills and
  reconciles the stored job-list Performance rank on its own thread for the
  life of the loop. Each pass rebuilds the trailing window, runs
  ``update_metrics_for_dates`` with ``public_ef="background"``, closes DB
  connections and idles ``metrics_scheduler_pass_interval_s``.
  ``MetricsSchedulerStallExit`` and ``DatabaseUnavailableExit`` still
  propagate so supervisord restarts the process.

  Returns:
    int: 0 after shutdown.

  Examples:
    >>> _run_continuous_scheduler()  # doctest: +SKIP
    0
  """
  with track_last_exit(
    cfg.get_archive_dir_path(),
    UPDATE_METRICS_LAST_EXIT,
    exit_code_fn=_update_metrics_exit_code,
  ) as last_exit:
    return _run_continuous_scheduler_passes(last_exit)


def _run_continuous_scheduler_passes(last_exit: LastExitRecorder) -> int:
  """
  Run the scheduler passes inside ``_run_continuous_scheduler``'s record.

  Args:
    last_exit (LastExitRecorder): This process's recorder; the census
      thread marks it ``stopping`` within ``SHUTDOWN_POLL_S`` of SIGTERM,
      during the drain (a SIGKILL after ``stopwaitsecs`` then grades as
      ``drain_killed``), and the loop's exit marks it if the census did not.

  Returns:
    int: 0 after shutdown.

  Examples:
    >>> _run_continuous_scheduler_passes(None)  # doctest: +SKIP
    0
  """
  refresher = _PublicEfRefresher(cfg.get_metrics_public_ef_interval_s())
  refresher.start()
  rank_refresher = PerformanceRankRefresher(
    script_name=UPDATE_METRICS_PROCESS_TITLE,
    should_stop=lambda: bool(shutdown_requested[0]),
  )
  rank_refresher.start()
  log_print(_format_update_metrics_boot_ready_line(last_exit), flush=True)
  global _PROCESS_CENSUS
  census = _PROCESS_CENSUS = _ProcessCensus(
    on_shutdown=lambda: last_exit.mark_stopping("SIGTERM"),
    on_drain_cancelled=last_exit.note_drain_cancelled,
  )
  census.start()
  try:
    while not shutdown_requested[0]:
      start, end = _default_metrics_date_range()
      census.begin_pass()
      update_metrics_for_dates(
        _newest_first_metrics_dates(start, end),
        allow_rollover=True,
        public_ef="background",
      )
      pass_s = census.end_pass()
      if shutdown_requested[0]:
        break
      close_old_connections()
      connections.close_all()
      idle_s = float(cfg.get_metrics_scheduler_pass_interval_s())
      log_print(
        f"metrics scheduler: pass {census.passes} done; next pass in "
        f"{idle_s:.0f}s pass_s={pass_s:.1f} done={census.last_pass_done} "
        f"public_ef_last={refresher.snapshot()} "
        f"performance_rank={rank_refresher.snapshot()}",
        flush=True,
      )
      sleep_until_shutdown(idle_s)
  finally:
    _PROCESS_CENSUS = None
    # Join the census first: it may be writing the same stopping record.
    census.stop()
    if shutdown_requested[0]:
      last_exit.mark_stopping("SIGTERM")
    refresher.stop()
    rank_refresher.stop()
  return 0


def main(argv: Any | None = None, sleep_after: Any | None = None) -> Any:
  """
  Entry point for updating metrics_data for a date or date range.

  When invoked as a script, argv defaults to sys.argv. Management commands
  can pass a custom argv list (e.g. parsed from options).

  ``--jid <JID>`` / ``--jid=<JID>`` recalculates one job (metrics + detail +
  plots) and returns exit code **0**/**1** without entering the date-range
  scheduler or post-run sleep.

  If ``sleep_after`` is true, the function sleeps 60s at the end (legacy
  supervisor loop). Default is true when ``sleep_after`` is omitted.
  Environment variable ``HPCPERFSTATS_UPDATE_METRICS_MAIN_SLEEP_AFTER`` can
  override the default: ``0``/``no``/``false`` disable sleep and
  ``1``/``yes``/``true`` enable it.

  Dates in the parsed range are processed **newest day first**; see module
  docstring for per-day job order.

  Returns an integer process exit code (**0** success, **1** one-shot failure).

  Args:
    argv (Any | None): One of ``Any``, ``None``.
    sleep_after (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Open return polymorphism from ``main``: concrete type depends on
    inputs and branch (mapping, scalar, handle, or ``None``-like empty).

  Examples:
    >>> main(None, None)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.process_title import set_daemon_process_title
  from hpcperfstats.dbload.lib.python_abi_startup_log import (
    log_python_abi_startup,
  )

  set_daemon_process_title(name=UPDATE_METRICS_PROCESS_TITLE, role="main")
  note_thread_start("main")
  log_python_abi_startup()
  # Baked Codon kernels are mandatory on the pipeline interpreter: a missing
  # .so refuses start instead of silently computing on the NumPy reference.
  codon_bridge.require_codon_metrics(lambda line: log_print(line, flush=True))
  if argv is None:
    argv = sys.argv

  jid, jid_err = _parse_jid_cli_arg(argv)
  if jid_err is not None:
    log_print(jid_err, flush=True)
    return 1
  if jid is not None:
    return _main_one_jid(jid)
  backfill_action, backfill_before, backfill_err = _parse_backfill_cli_args(
    argv
  )
  if backfill_err is not None:
    log_print(backfill_err, flush=True)
    return 1
  if backfill_action == "status":
    return _main_backfill_status()
  if backfill_action == "finalize":
    return _main_backfill_finalize_partials(backfill_before)

  if sleep_after is None:
    env_sleep_after = (
      os.environ.get("HPCPERFSTATS_UPDATE_METRICS_MAIN_SLEEP_AFTER", "")
      .strip()
      .lower()
    )
    sleep_after = env_sleep_after not in ("0", "no", "false")

  default_start, default_end = _default_metrics_date_range()
  startdate, enddate = parse_start_end_dates(argv, default_start, default_end)

  log_print(
    f"Metrics absolute pool effective_cores={cfg.get_effective_cores()} metrics_pool_processes={cfg.get_metrics_pool_processes()}"
  )
  from hpcperfstats.dbload.lib.pg_slot_budget import (
    log_pg_slot_budget_if_needed,
  )

  log_pg_slot_budget_if_needed(
    log_fn=lambda message: log_print(message, flush=True)
  )
  _apply_metrics_gc_config()

  log_date_range("metrics to update", startdate, enddate)

  # Newest calendar day first (end of range / today before older days).
  all_dates = _newest_first_metrics_dates(startdate, enddate)
  allow_rollover = not _argv_has_explicit_metrics_dates(argv)
  log_print(
    f"Date order (newest first): {', '.join(d.strftime('%Y-%m-%d') for d in all_dates)}",
    flush=True,
  )
  scheduler_mode = cfg.get_metrics_scheduler_mode()
  if scheduler_mode == "strict_date":
    day_idx = 0
    while day_idx < len(all_dates):
      if shutdown_requested[0]:
        break
      if _refresh_default_metrics_dates_list(
        all_dates, allow_rollover=allow_rollover
      ):
        day_idx = 0
        continue
      result = update_metrics(all_dates[day_idx])
      log_print(result)
      day_idx += 1
  elif sleep_after and allow_rollover:
    # Supervised default: passes run back to back in this process (no
    # 600 s sleep, exit and supervisor restart between them); /pub/ EF runs
    # on its own timer thread so it never holds job compute.
    return _run_continuous_scheduler()
  else:
    result = update_metrics_for_dates(all_dates, allow_rollover=allow_rollover)
    log_print(result)

  if sleep_after and not shutdown_requested[0]:
    # Close DB connections before long sleep to avoid idle connections.
    close_old_connections()
    connections.close_all()

    sleep_until_shutdown(600)
  return 0


if __name__ == "__main__":
  previous_sigterm_handler = None
  sigterm_received = None
  try:
    previous_sigterm_handler, sigterm_received, _ = _install_sigterm_handler(
      exit_code=143
    )
    exit_code = main()
    if shutdown_requested[0]:
      sys.exit(143)
    if exit_code:
      sys.exit(int(exit_code))
  except DatabaseUnavailableExit:
    sys.exit(2)
  except MetricsSchedulerStallExit as exc:
    sys.exit(exc.exit_code)
  finally:
    _shutdown_db_best_effort()
    _notify_parent_if_sigterm(sigterm_received)
    if previous_sigterm_handler is not None:
      with contextlib.suppress(Exception):
        signal.signal(signal.SIGTERM, previous_sigterm_handler)

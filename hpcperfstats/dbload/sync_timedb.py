#!/usr/bin/env python3
"""
Load raw stats files into TimescaleDB (host_data, proc_data).

Production coordinator is the greenfield ``job:v1`` queue orchestrator
(``run_sync_timedb_queue_orchestrator``): exclusive ``archive_dir`` flock,
streaming discover → ingest/append/day_close jobs, sliding-window threads
pools for ingest/append, and day_close threads (seal → raw removal → tar-drop).
The B ``run_sync_timedb_supervisor_loop`` / ``ArchiveJanitor`` coordinator is
retired.

CLI: no args (``startdate=enddate=None``) streams the full fd ``-X`` GNU stat into
single orchestrator with hot+catchup ingest bands over the archive. One
``YYYY-MM-DD`` or two dates set an explicit discover range hint at entry
(orchestrator reconstruct still uses full find). Prefix ``once`` to exit after
one idle reconstruct pass. ``backlog`` / ``current`` dual-mode CLI is retired.
``--jid <JID>`` is a one-shot ingest-only path (no archival / day_close).

DB access is process-safe: pool workers use close_old_connections() at task
start and connections.close_all() at task end. Uniqueness is Postgres unique
indexes plus ``ON CONFLICT`` / ``ignore_conflicts``.

Attributes:
  DEBUG: Attribute.
  EMPTY_QUEUE_DAY_CLOSE_POLL_SECONDS: Attribute.
  EMPTY_QUEUE_RESCAN_SLEEP_SECONDS: Attribute.
  FINALIZE_POLL_TIMEOUT_SECONDS: Attribute.
  _CODON_WRITE_PIPELINE_DEPTH: Outstanding Codon write frames before join.
  _ingest_emit: Task-local emit mode (``insert`` or empty for COPY bytes).
  _ingest_codon_slot_lock: Guards sticky Codon slot assignment.
  _ingest_codon_slot_next: Next sticky slot index for an ingest thread.
  INGEST_STALL_WATCHDOG_IDLE_S: Attribute.
  SYNC_TIMEDB_CHECKPOINT_BASENAME: Attribute.
  SYNC_TIMEDB_PROCESS_TITLE: Attribute.
  _ARCHIVE_SKIP_FROM_OUTCOME: Attribute.
  _DB_COMPLETE_REASON_TO_SKIP: Attribute.
  _DIRTY_STAMP_LOG_STATE: ``_log_once_per_key`` state of the ingest dirty
    stamp failure WARN.
  _DIRTY_STAMP_WARN_INTERVAL_S: Seconds between ingest dirty stamp failure
    WARN lines.
  _HOST_ITIMES_CACHE: Attribute.
  _HOST_ITIMES_CACHE_MAX_ENTRIES: Attribute.
  _HOST_ITIMES_CACHE_REFRESH_SECONDS: Attribute.
  _HOST_ITIMES_SET_OVERFLOW: Attribute.
  _HOST_SECOND_PRESENT_CACHE: Attribute.
  _HOST_SECOND_PRESENT_CACHE_MAX_ENTRIES: Attribute.
  _HOST_SECOND_PRESENT_CACHE_TTL_S: Attribute.
  _HEAP_RELEASE_EVERY_N_CHUNKS: Mid-chunk gc.collect / malloc_trim cadence.
  _heap_release_chunk_n: Per-task mid-chunk heap-release counter ContextVar.
  _INGEST_WRITE_FRAME_SLICE_ROWS: Internal COPY/ORM slice width per flush.
  INGEST_WRITE_PHASE_KEYS: Closed-book write-phase timing key names.
  INGEST_WRITE_DETAIL_KEYS: COPY detail phases nested under db_execute (logged).
  INGEST_WRITE_LOG_KEYS: Phase + detail keys emitted on ingest outcome lines.
  INGEST_FRESH_CAMPAIGN_LOG_KEYS: F1/F2 baseline tokens (not residual-summed).
  INGEST_OUTCOME_TELEMETRY_KEYS: Every telemetry key on an ingest outcome line.
  _ingest_postgres_campaign: Process-wide postgres_s campaign total.
  _ingest_postgres_s: Per-file postgres_s ContextVar.
  _ingest_orm_rows: Per-file Django model row count when telemetry is on.
  _ingest_write_campaign: Process-wide write-phase campaign totals.
  _ingest_write_campaign_lock: Mutex for write campaign totals.
  _ingest_write_phases: Per-file write-phase ContextVar.
  _ingest_write_telem_on: Process-wide closed-book write telemetry enable.
  _sealed_archive_ingest_progress: Attribute.
  archive_thread_count: Attribute.
  chunk_size: Attribute.
  days_to_process: Attribute.
  local_timezone: Attribute.
  processed_files_max_size: Attribute.
  rescan_every_chunks: Attribute.
  should_archive: Attribute.
  tgz_archive_dir: Attribute.
  thread_count: Attribute.
"""

from __future__ import annotations

import contextlib
import contextvars
import gc
import itertools
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any

from hpcperfstats.dbload.lib.blas_thread_env import configure_blas_thread_env

configure_blas_thread_env()

import signal
import sys
import tarfile
import time
import warnings
from dataclasses import dataclass
from datetime import UTC, date as date_cls, datetime, timedelta

from hpcperfstats.dbload.lib.daemon_telemetry import note_thread_start
from hpcperfstats.dbload.lib.django_bootstrap import ensure_django
from hpcperfstats.dbload.lib.process_title import set_daemon_process_title

ensure_django()

SYNC_TIMEDB_PROCESS_TITLE = "sync_timedb.py"

from django.db import (
  DEFAULT_DB_ALIAS,
  IntegrityError,
  InterfaceError,
  close_old_connections,
  connections,
)
from django.db.utils import DatabaseError, OperationalError

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.dbload.lib import (
  sync_timedb_host_itimes,
  sync_timedb_wait_telemetry as wait_telem,
)
from hpcperfstats.dbload.lib.archive_compress import (
  compressed_sibling_paths,
  daily_compressed_path_for_date,
  daily_tar_path_from_compressed,
  detect_compressed_format,
)
from hpcperfstats.dbload.lib.date_utils import (
  log_date_range,
  parse_start_end_dates,
)
from hpcperfstats.dbload.lib.db_unavailable import (
  DatabaseUnavailableExit,
  is_database_unavailable_error,
  log_and_raise_database_unavailable,
)
from hpcperfstats.dbload.lib.file_locking import file_write_lock
from hpcperfstats.dbload.lib.io_helpers import host_data_instance_from_stats_row
from hpcperfstats.dbload.lib.multiprocessing_pool_health import (
  MultiprocessingWorkerExitError,
  alive_pool_worker_count,
  hard_exit_pool_worker_error,
  pool_workers_all_idle,
)
from hpcperfstats.dbload.lib.print_utils import (
  ingest_logging,
  log_print,
)
from hpcperfstats.dbload.lib.shutdown_utils import (
  send_sigchld_to_parent,
  shutdown_requested,
)
from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
  INGEST_PARSE_FAILED_QUARANTINE_REASON,
  _log_once_per_key,
  build_tar_append_member_map,
  calendar_date_from_daily_tar_path,
  clear_daily_archive_members_cache,  # noqa: F401
  consume_archive_members_populate_source,
  day_skip_blocks_tar_write,
  ensure_daily_tar_restored_for_append,
  ensure_open_daily_tar_readable,
  filter_files_to_add_to_archive,
  get_existing_archive_members_for_daily_archive,
  invalidate_after_daily_tar_mutation,
  load_checkpoint_path_set,
  merge_daily_archive_members_l1_cache,
  normalize_daily_compressed_path,
  quarantine_ingest_failed_raw_path,
  raw_stats_path_tar_append_decision,
  read_stats_file_tail_identity,
  stats_file_is_active_segment,
  update_mutable_tar_authority_after_append,
  verify_tar_archive_readable,
)
from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
  ArchiveMembersPopulateStalledError,
  ArchiveMembersStoreConnectionError,
  ArchiveMembersStoreUnavailableError,
  IngestArchiveLookupBudgetExceededError,
  archive_append_inflight_for_day,
  archive_members_populate_shows_progress_for_day,
  build_archive_members_keys,
  describe_archive_members_populate_for_day,
  is_populate_pool_unavailable_error,
  is_transient_fnctl_populate_unavailable,
  maybe_clear_orphan_incomplete_archive_members,
  members_cache_is_fully_warm,
)
from hpcperfstats.dbload.lib.sync_timedb_host_data_insert import (
  _write_host_copy_payload,
  bulk_insert_host_rows,
  coerce_host_stats_to_columnar,
  host_insert_arm,
  insert_host_data_batch,
  use_copy_host_insert,
)
from hpcperfstats.dbload.lib.sync_timedb_ingest_readiness import (
  _path_ready_via_file_complete_mark,
  _path_ready_via_zero_host_mark,
  filter_paths_head_ingested,
  head_timestamp_present_in_db,
  reset_sync_ingest_readiness_caches,
)
from hpcperfstats.dbload.lib.sync_timedb_ingest_timeout import (
  calendar_day_from_sealed_archive_path,
)
from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
  count_worker_registry_entries,
  format_worker_stages_snapshot,
  prune_stale_worker_stages,
  record_worker_stage,
  update_worker_substage,
  worker_registry_shows_member_match_wait,
  worker_registry_shows_recent_progress,
)
from hpcperfstats.dbload.lib.sync_timedb_negative_states import is_space_error
from hpcperfstats.dbload.lib.sync_timedb_parsing import (
  EVENTMAPS_BY_TYPE,
  HOST_PROC_KEYS,
  PARSE_STAGE_LOG_KEYS,
  DeltaCarryState,
  _held_parse_stage,
  attach_parse_unaccounted,
  build_stats_dataframes,
  compute_deltas_and_arc,
  compute_deltas_and_arc_chunk,
  exclude_types,
  find_processing_start_index,
  find_processing_start_index_streaming,
  load_stats_file_lines,
  parse_first_timestamp_line,
  parse_first_timestamp_line_streaming,
  parse_last_timestamp_line,
  parse_last_timestamp_line_streaming,
  parse_stats_file_path,
  parse_stats_file_streaming_incremental,
  parse_stats_lines,
  reset_parse_stage_timing,
  snapshot_parse_stage_timing,
  stats_file_size_bytes,
  stats_payload_row_count,
  tail_window_timestamps_all_present_streaming,
)
from hpcperfstats.dbload.lib.sync_timedb_persistence import (
  ensure_persistence_contract,
  load_persistence_document,
  save_persistence_document,
)
from hpcperfstats.dbload.lib.sync_timedb_proc_data_insert import (
  _write_proc_copy_payload,
  bulk_insert_proc_rows,
  insert_proc_data_batch,
  proc_insert_arm,
  use_copy_proc_insert,
)
from hpcperfstats.dbload.lib.sync_timedb_progress_io import (
  ProgressIdleError,
  SubprocessStopped,
)
from hpcperfstats.dbload.lib.sync_timedb_queue_orchestrator import (
  run_sync_timedb_queue_orchestrator,
)
from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
  preserved_copy_names,
)
from hpcperfstats.dbload.lib.sync_timedb_session_executor import (
  create_sync_timedb_thread_pool,
)
from hpcperfstats.dbload.lib.sync_timedb_tar_clone_append import (
  CloneAppendResult,
  clone_append,
)
from hpcperfstats.dbload.lib.sync_timedb_wait_telemetry import (
  WAIT_COUNT_KEYS,
  WAIT_LOG_KEYS,
)
from hpcperfstats.site.lib.machine.models import proc_data

# archive toggle
should_archive = True

# DEBUG message toggle
DEBUG = cfg.get_debug()

local_timezone = cfg.get_local_timezone()

# zstd ``-T`` for archive decompress/seal (``[PIPELINE]`` / ``archive_zstd_threads``; 0 → ``-T0``).

archive_thread_count = cfg.get_sync_archive_pool_processes()

# How many days to process if run without any arguments
days_to_process = 5

# Bound processed-file tracking to avoid unbounded set growth in long runs.
processed_files_max_size = 200000
SYNC_TIMEDB_CHECKPOINT_BASENAME = ".sync_timedb_state.json"


class IngestPerFileTimeoutError(TimeoutError):
  """
  Raised when one ingest pool task exceeds its resolved per-file budget.

  Attributes:
    elapsed_s: Elapsed seconds at timeout.
    path: Stats file path.
    size_bytes: On-disk size captured at raise (0 if missing).
    stage: Worker stage token.
  """

  def __init__(
    self,
    path: str,
    stage: Any,
    elapsed_s: Any,
    size_bytes: Any = None,
  ) -> None:
    """
    Initialize a new instance.

    Args:
      path (str): String for path.
      stage (Any): Mode or kind token selecting a code path.
      elapsed_s (Any): Elapsed s passed to this helper.
      size_bytes (Any): Optional pre-stat size; otherwise ``stats_file_size_bytes``.

    Returns:
      None

    Examples:
      >>> IngestPerFileTimeoutError("x", None, None)  # doctest: +SKIP
    """
    self.path = str(path)
    self.stage = str(stage)
    self.elapsed_s = float(elapsed_s)
    if size_bytes is None:
      try:
        self.size_bytes = int(stats_file_size_bytes(self.path))
      except Exception:
        self.size_bytes = 0
    else:
      try:
        self.size_bytes = int(size_bytes)
      except TypeError, ValueError:
        self.size_bytes = 0
    rate = (
      float(self.size_bytes) / float(self.elapsed_s)
      if float(self.elapsed_s) > 0.0
      else 0.0
    )
    super().__init__(
      f"ingest per-file timeout path={self.path} size_bytes={self.size_bytes} elapsed_s={self.elapsed_s:.3f} bytes_per_s={rate:.0f} stage={self.stage}"
    )


def _note_ingest_write_progress() -> None:
  """
  Record a write batch as forward progress for the ingest idle-stall window.

  Called before each DB write batch: the previous batch completed, or the
  parse that produced the payload did, so a long write or a wait before it
  never counts as idle.

  Returns:
    None

  Examples:
    >>> _note_ingest_write_progress()
  """
  from hpcperfstats.dbload.lib.sync_timedb_ingest_progress import (
    touch_ingest_progress,
  )

  touch_ingest_progress()


def _run_ingest_timed(
  stats_file: str,
  stage: Any,
  fn: Any,
) -> Any:
  """
  Run ingest worker body under idle-stall progress tracking (no wall timers).

  Internal wall soft-kill is deleted. Idle stall uses heartbeats from
  ``touch_ingest_progress`` / checkpoint ``raise_if_ingest_idle_stalled``.
  Postgres ``statement_timeout`` remains the external ceiling.

  Args:
    stats_file (str): Absolute closed raw stats path.
    stage (Any): Worker stage token for registry / logs.
    fn (Any): Callable invoked by this helper.

  Returns:
    Any: Value produced by ``fn``.

  Examples:
    >>> _run_ingest_timed("x", None, lambda: 1)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_ingest_progress import (
    begin_ingest_progress,
    end_ingest_progress,
    touch_ingest_progress,
  )

  timeout_s = 0.0
  idle_s = float(cfg.get_sync_ingest_stall_idle_s())
  progress_tokens = begin_ingest_progress(stats_file, idle_s=idle_s)
  record_worker_stage(stats_file, stage, timeout_s=timeout_s)
  try:
    touch_ingest_progress()
    return fn()
  finally:
    end_ingest_progress(progress_tokens)


def _log_ingest_per_file_timeout(exc: Any) -> None:
  """
  Internal helper to log the ingest per file timeout.

  Args:
    exc (Any): Exception instance being classified or logged.

  Returns:
    None

  Examples:
    >>> _log_ingest_per_file_timeout(None)  # doctest: +SKIP
  """
  size_bytes = int(getattr(exc, "size_bytes", 0) or 0)
  elapsed_s = float(getattr(exc, "elapsed_s", 0.0) or 0.0)
  rate = (float(size_bytes) / elapsed_s) if elapsed_s > 0.0 else 0.0
  log_print(
    f"ERROR: ingest per-file timeout path={exc.path} size_bytes={size_bytes} elapsed={elapsed_s:.1f}s bytes_per_s={rate:.0f} stage={exc.stage}",
    flush=True,
  )


def _log_ingest_archive_lookup_budget_exceeded(exc: Any) -> None:
  """
  Internal helper to log the ingest archive lookup budget exceeded.

  Args:
    exc (Any): Exception instance being classified or logged.

  Returns:
    None

  Examples:
    >>> _log_ingest_archive_lookup_budget_exceeded(None)  # doctest: +SKIP
  """
  log_print(
    f"ERROR: ingest archive lookup budget exceeded: {exc}",
    flush=True,
  )


def _signal_ingest_hot_for_populate(
  day_token: Any,
  tar_path: str,
  *,
  reason: Any,
) -> None:
  """
  Early hot-path signal before populate fnctl wait (non-blocking).

  Args:
    day_token (Any): Day token passed to this helper.
    tar_path (str): String for tar path.
    reason (Any): Reason passed to this helper.

  Returns:
    None

  Examples:
    >>> _signal_ingest_hot_for_populate(None, "x", None)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    set_ingest_tar_hot,
  )

  del tar_path  # retained for API compatibility
  if day_token:
    set_ingest_tar_hot(day_token, reason=reason)


def _prewarm_archive_members_for_days(
  day_items: Any,
  *,
  gated_tar_restore_day_tokens: Any | None = None,
) -> Any:
  """
  Single-flight populate on supervisor before imap when the members store is cold.

  Args:
    day_items (Any): Day items passed to this helper.
    gated_tar_restore_day_tokens (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    ArchiveMembersStoreUnavailableError: Raised when
    ``_prewarm_archive_members_for_days`` hits a
    ``ArchiveMembersStoreUnavailableError`` failure path.

  Examples:
    >>> _prewarm_archive_members_for_days(None, None)  # doctest: +SKIP
  """
  summary_parts = []
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _FNCTL_POPULATE_RETRY_DELAYS_S,
    _daily_archive_members_cache_key,
    _resolve_sealed_daily_archive_path,
    daily_archive_populate_source_exists,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveDayIngestSkipError,
    request_archive_members_populate_and_wait,
  )

  gated_restore = set(gated_tar_restore_day_tokens or ())
  for compressed, day_token in day_items or ():
    canonical = normalize_daily_compressed_path(compressed)
    cache_key = _daily_archive_members_cache_key(canonical)
    keys = build_archive_members_keys(cache_key)
    maybe_clear_orphan_incomplete_archive_members(keys)
    if members_cache_is_fully_warm(keys):
      summary_parts.append(f"{day_token}:store_warm")
      continue
    if not daily_archive_populate_source_exists(canonical):
      summary_parts.append(f"{day_token}:no_daily_archive")
      continue
    sealed_path = _resolve_sealed_daily_archive_path(canonical)
    tar_path = daily_tar_path_from_compressed(canonical)
    if (
      day_token in gated_restore
      and sealed_path is not None
      and not os.path.isfile(tar_path)
    ):
      restored = False
      with contextlib.suppress(OSError):
        restored = ensure_daily_tar_restored_for_append(
          tar_path,
          cfg.get_archive_zstd_threads(),
          space_gate="growth",
        )
      if restored:
        log_print(
          f"INFO: populate_prewarm restored tar day={day_token} path={tar_path}",
          flush=True,
        )
      else:
        summary_parts.append(f"{day_token}:restore_failed")
        continue
    log_print(
      f"Prewarming archive members store for day={day_token} sealed={sealed_path or tar_path}",
      flush=True,
    )
    _signal_ingest_hot_for_populate(day_token, tar_path, reason="chunk_prewarm")
    prewarm_recovered = False
    last_transient_exc = None
    for attempt, delay in enumerate((0.0, *_FNCTL_POPULATE_RETRY_DELAYS_S)):
      if delay:
        time.sleep(delay)
      try:
        members = request_archive_members_populate_and_wait(
          canonical,
        )
        source = consume_archive_members_populate_source(canonical)
        # Wait may re-resolve to a post-append identity (T1→T2); do not warm-check
        # the frozen entry-time keys (empty-after-prewarm with members_n>0).
        cache_key = _daily_archive_members_cache_key(canonical)
        keys = build_archive_members_keys(cache_key)
        if not members_cache_is_fully_warm(keys):
          from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
            get_archive_day_ingest_skip,
            lookup_full_members,
          )

          if get_archive_day_ingest_skip(keys) is not None:
            summary_parts.append(f"{day_token}:day_ingest_skip")
            last_transient_exc = None
            break
          complete = lookup_full_members(keys) is not None
          if complete and not (members or {}):
            source = source or "empty_archive"
          elif attempt < len(_FNCTL_POPULATE_RETRY_DELAYS_S) and (
            archive_append_inflight_for_day(day_token) or len(members or {}) > 0
          ):
            prewarm_recovered = True
            last_transient_exc = ArchiveMembersStoreUnavailableError(
              f"archive members store cold after prewarm for day={day_token} canonical={canonical} source={source or 'none'} members_n={len(members or {})} append_inflight={archive_append_inflight_for_day(day_token)}",
            )
            if archive_append_inflight_for_day(day_token):
              log_print(
                f"WARNING: archive_append_inflight during archive members prewarm day={day_token} attempt={attempt + 1}/{len(_FNCTL_POPULATE_RETRY_DELAYS_S) + 1}: retrying after identity drift",
                flush=True,
              )
            else:
              log_print(
                f"WARNING: members returned but store cold during archive members prewarm day={day_token} attempt={attempt + 1}/{len(_FNCTL_POPULATE_RETRY_DELAYS_S) + 1} members_n={len(members or {})} source={source or 'none'}: retrying",
                flush=True,
              )
            continue
          else:
            maybe_clear_orphan_incomplete_archive_members(keys)
            raise ArchiveMembersStoreUnavailableError(
              f"archive members store empty after prewarm for day={day_token} canonical={canonical} source={source or 'none'} members_n={len(members or {})}",
            )
        if not source:
          source = "store_warm"
        if prewarm_recovered:
          summary_parts.append(
            f"{day_token}:populate_recovering:{source}",
          )
        else:
          summary_parts.append(f"{day_token}:{source}")
        last_transient_exc = None
        break
      except ArchiveDayIngestSkipError:
        summary_parts.append(f"{day_token}:day_ingest_skip")
        last_transient_exc = None
        break
      except ArchiveMembersPopulateStalledError as exc:
        maybe_clear_orphan_incomplete_archive_members(keys)
        _exit_on_archive_members_store_unavailable(exc)
      except ArchiveMembersStoreUnavailableError as exc:
        maybe_clear_orphan_incomplete_archive_members(keys)
        if is_transient_fnctl_populate_unavailable(
          exc
        ) or is_populate_pool_unavailable_error(
          exc,
        ):
          prewarm_recovered = True
          last_transient_exc = exc
          if is_populate_pool_unavailable_error(exc):
            from hpcperfstats.dbload.lib.sync_timedb_populate_pool import (
              get_populate_pool_controller,
            )

            controller = get_populate_pool_controller()
            if controller is not None:
              with suppress(Exception):
                controller.reap_and_restart()
          if attempt < len(_FNCTL_POPULATE_RETRY_DELAYS_S):
            label = (
              "populate-pool unavailable"
              if is_populate_pool_unavailable_error(exc)
              else "transient fnctl"
            )
            log_print(
              f"WARNING: {label} during archive members prewarm day={day_token} attempt={attempt + 1}/{len(_FNCTL_POPULATE_RETRY_DELAYS_S) + 1}: {exc}",
              flush=True,
            )
            continue
        _exit_on_archive_members_store_unavailable(exc)
    else:
      if last_transient_exc is not None:
        _exit_on_archive_members_store_unavailable(last_transient_exc)
  return ",".join(summary_parts) if summary_parts else "-"


def _prewarm_archive_members_for_sealed_chunk(sealed_paths: Any) -> Any:
  """
  Prewarm members store member maps for unique calendar days in a sealed archive chunk.

  Args:
    sealed_paths (Any): Iterable of filesystem paths as strings.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _prewarm_archive_members_for_sealed_chunk(None)  # doctest: +SKIP
  """
  with ingest_logging():
    return _prewarm_archive_members_for_sealed_chunk_inner(sealed_paths)


def _prewarm_archive_members_for_sealed_chunk_inner(
  sealed_paths: Any,
) -> Any:
  """
  Prewarm members store member maps for unique calendar days in a sealed archive chunk.

  Args:
    sealed_paths (Any): Iterable of filesystem paths as strings.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _prewarm_archive_members_for_sealed_chunk_inner(
    ...   []
    ... )  # doctest: +ELLIPSIS
    [...] archive chunk prewarm begin sealed_paths=0 days=[]
    [...] archive chunk prewarm complete elapsed_s=... days=-
    '-'
    >>> _prewarm_archive_members_for_sealed_chunk_inner(
    ...   ["/hpcperfstats/daily/2026-01-01.tar.zst"]
    ... )  # doctest: +SKIP
  """
  day_items = []
  seen = set()
  for sealed_path in sealed_paths or ():
    if not sealed_path:
      continue
    norm = os.path.normpath(str(sealed_path))
    if norm in seen:
      continue
    seen.add(norm)
    day_token = calendar_day_from_sealed_archive_path(sealed_path)
    if not day_token:
      continue
    day_items.append((sealed_path, day_token))
  day_tokens = sorted({token for _, token in day_items})
  log_print(
    f"archive chunk prewarm begin sealed_paths={len(day_items)} days={day_tokens}",
    flush=True,
  )
  prewarm_t0 = time.time()
  summary = _prewarm_archive_members_for_days(day_items)
  log_print(
    f"archive chunk prewarm complete elapsed_s={time.time() - prewarm_t0:.3f} days={summary}",
    flush=True,
  )
  return summary


def _calendar_day_hint_from_paths(paths: Any) -> Any:
  """
  Best-effort calendar day from first in-flight stats path filename epoch.

  Args:
    paths (Any): Iterable of filesystem paths as strings.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _calendar_day_hint_from_paths(None)  # doctest: +SKIP
  """
  for path in paths or ():
    if not path:
      continue
    base = os.path.basename(str(path))
    if base.isdigit():
      try:
        return datetime.fromtimestamp(
          int(base),
          tz=UTC,
        ).strftime("%Y-%m-%d")
      except TypeError, ValueError, OSError, OverflowError:
        pass
  return ""


def _calendar_day_hint_from_sealed_paths(sealed_paths: Any) -> Any:
  """
  Best-effort calendar day from sealed daily archive paths.

  Args:
    sealed_paths (Any): Iterable of filesystem paths as strings.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _calendar_day_hint_from_sealed_paths(None)  # doctest: +SKIP
  """
  for path in sealed_paths or ():
    day = calendar_day_from_sealed_archive_path(path)
    if day:
      return day
  return ""


def _distinct_calendar_days_from_sealed_paths(
  sealed_paths: Any,
  max_days: int = 8,
) -> Any:
  """
  Internal helper to handle distinct calendar days from sealed paths.

  Args:
    sealed_paths (Any): Iterable of filesystem paths as strings.
    max_days (int): Integer value for max days.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _distinct_calendar_days_from_sealed_paths(None, 0)  # doctest: +SKIP
  """
  return _distinct_calendar_days_from_paths(
    sealed_paths,
    max_days=max_days,
    day_fn=calendar_day_from_sealed_archive_path,
  )


def _distinct_calendar_days_from_paths(
  paths: Any,
  max_days: int = 8,
  *,
  day_fn: Any = None,
) -> Any:
  """
  Internal helper to handle distinct calendar days from paths.

  Args:
    paths (Any): Iterable of filesystem paths as strings.
    max_days (int): Integer value for max days.
    day_fn (Any): Optional per-path day extractor. Default uses the
      in-flight path hint.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _distinct_calendar_days_from_paths(None, 0)  # doctest: +SKIP
  """
  extract = day_fn or (lambda path: _calendar_day_hint_from_paths([path]))
  days = []
  seen = set()
  for path in paths or ():
    day = extract(path)
    if not day or day in seen:
      continue
    seen.add(day)
    days.append(day)
    if len(days) >= max(1, int(max_days)):
      break
  return days


def _in_flight_file_meta_from_paths(paths: Any, max_n: int = 10) -> Any:
  """
  Internal helper to handle in flight file meta from paths.

  Args:
    paths (Any): Iterable of filesystem paths as strings.
    max_n (int): Integer value for max n.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _in_flight_file_meta_from_paths(None, 0)  # doctest: +SKIP
  """
  parts = []
  for path in (paths or [])[: max(0, int(max_n))]:
    if not path:
      continue
    base = os.path.basename(str(path))
    try:
      size_bytes = os.path.getsize(path)
    except OSError:
      size_bytes = -1
    parts.append(f"{base}:{int(size_bytes)}")
  return ",".join(parts) if parts else "-"


class IngestStallDiagnostics:
  """
  Supervisor-thread state included on pool imap stall WARN/ERROR lines.

  Attributes:
    chunk_archive_elapsed_s: Attribute.
    chunk_batch_size: Attribute.
    chunk_ingest_elapsed_s: Attribute.
    chunk_prewarm_elapsed_s: Attribute.
    chunk_prewarm_summary: Attribute.
    current_imap_batch_max_timeout_s: Attribute.
    current_imap_batch_size: Attribute.
    current_imap_in_flight: Attribute.
    day_close_manifest: Attribute.
    dynamic_stall_abort_after_polls: Attribute.
    dynamic_stall_wall_s: Attribute.
    imap_batch_cap: Attribute.
    ingest_pipeline: Attribute.
    last_imap_completion_monotonic: Attribute.
    worker_registry: Attribute.
  """

  def __init__(self) -> None:
    """
    Initialize a new instance.

    Returns:
      None

    Examples:
      >>> IngestStallDiagnostics()  # doctest: +SKIP
    """
    self.last_imap_completion_monotonic = None
    self.ingest_pipeline = "combined"
    self.imap_batch_cap = 0
    self.chunk_batch_size = 0
    self.current_imap_batch_size = 0
    self.current_imap_in_flight = 0
    self.current_imap_batch_max_timeout_s = 0.0
    self.dynamic_stall_abort_after_polls = 0
    self.dynamic_stall_wall_s = 0.0
    self.day_close_manifest = None
    self.worker_registry = None
    self.chunk_prewarm_summary = "-"
    self.chunk_prewarm_elapsed_s = 0.0
    self.chunk_ingest_elapsed_s = 0.0
    self.chunk_archive_elapsed_s = 0.0

  def note_imap_completion(self) -> None:
    """
    Note imap completion.

    Returns:
      None

    Examples:
      >>> IngestStallDiagnostics().note_imap_completion()  # doctest: +SKIP
    """
    self.last_imap_completion_monotonic = time.monotonic()

  def seconds_since_last_imap_completion(self) -> Any:
    """
    Seconds since last imap completion.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> diag = IngestStallDiagnostics()
      >>> diag.seconds_since_last_imap_completion()
      -1.0
      >>> diag.note_imap_completion()
      >>> diag.seconds_since_last_imap_completion() >= 0.0
      True
    """
    last = self.last_imap_completion_monotonic
    if last is None:
      return -1.0
    return max(0.0, time.monotonic() - float(last))

  def format_day_close_pipeline_detail(self) -> Any:
    """
    Format the day close pipeline detail.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> IngestStallDiagnostics().format_day_close_pipeline_detail()
      '0 detail=-'
    """
    coord = self.day_close_manifest
    if coord is None:
      return "0 detail=-"
    try:
      active = coord.active_or_submitted_tar_paths()
    except Exception:
      return "0 detail=unavailable"
    details = []
    for tar_path in sorted(active)[:8]:
      snap = coord.entry_progress_snapshot(tar_path) or {}
      age_s = snap.get("last_progress_age_s")
      age_text = f"{float(age_s):.0f}" if age_s is not None else ""
      details.append(
        f"{os.path.basename(str(tar_path))}:{snap.get('status') or ''}:{snap.get('last_progress') or ''}:{age_text}"
      )
    detail = ";".join(details) if details else "-"
    return f"{len(active)} detail={detail}"


def _pool_stall_wall_seconds() -> Any:
  """
  Poll-count stall wall is deleted (always ``0``).

  Returns:
    float: Always ``0.0``.

  Examples:
    >>> _pool_stall_wall_seconds()
    0.0
  """
  return 0.0


def _dynamic_stall_wall_seconds(stall_diagnostics: Any) -> Any:
  """
  Active imap sub-batch stall wall, or INI ceiling when unset.

  Args:
    stall_diagnostics (Any): Stall diagnostics passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _dynamic_stall_wall_seconds(None)  # doctest: +SKIP
  """
  if stall_diagnostics is not None:
    dynamic_wall = float(
      getattr(stall_diagnostics, "dynamic_stall_wall_s", 0.0) or 0.0,
    )
    if dynamic_wall > 0.0:
      return dynamic_wall
  return _pool_stall_wall_seconds()


def _ingest_stall_defer_long_budget(
  stall_diagnostics: Any,
  consecutive_timeouts: Any,
) -> Any:
  """
  Defer when worker registry budget exceeds batch precompute (safety net).

  Args:
    stall_diagnostics (Any): Stall diagnostics passed to this helper.
    consecutive_timeouts (Any): Consecutive timeouts passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _ingest_stall_defer_long_budget(None, None)  # doctest: +SKIP
  """
  if stall_diagnostics is None:
    return False, ""
  effective = _max_effective_ingest_timeout_from_registry(
    getattr(stall_diagnostics, "worker_registry", None),
  )
  if effective is None:
    return False, ""
  batch_max_s = float(
    getattr(stall_diagnostics, "current_imap_batch_max_timeout_s", 0.0) or 0.0,
  )
  if batch_max_s <= 0.0 or effective <= batch_max_s:
    return False, ""
  poll_s = float(cfg.get_sync_pool_poll_timeout_s())
  estimated_stall_s = int(consecutive_timeouts) * poll_s
  if estimated_stall_s < effective:
    return True, "long_ingest_budget"
  return False, ""


def _ingest_stall_defer_state(
  day_hint: Any,
  progress_state: Any,
  *,
  stall_diagnostics: Any | None = None,
  consecutive_timeouts: int = 0,
  pool: Any | None = None,
  sample: Any | None = None,
  day_hint_from_sample_fn: Any | None = None,
) -> Any:
  """
  Internal helper to ingest the stall defer state.

  Args:
    day_hint (Any): Day hint passed to this helper.
    progress_state (Any): Progress state passed to this helper.
    stall_diagnostics (Any | None): One of ``Any``, ``None``.
    consecutive_timeouts (int): Integer value for consecutive timeouts.
    pool (Any | None): One of ``Any``, ``None``.
    sample (Any | None): One of ``Any``, ``None``.
    day_hint_from_sample_fn (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _ingest_stall_defer_state("", None)
    (False, 'no_day_hint')
    >>> _ingest_stall_defer_state(
    ...   "2026-01-01",
    ...   None,
    ...   stall_diagnostics=IngestStallDiagnostics(),
    ...   consecutive_timeouts=3,
    ... )  # doctest: +SKIP
  """
  registry = (
    getattr(stall_diagnostics, "worker_registry", None)
    if stall_diagnostics is not None
    else None
  )
  active_pool = pool
  if active_pool is None and stall_diagnostics is not None:
    active_pool = getattr(stall_diagnostics, "active_pool", None)
  sample_list = list(sample or ())
  # Check members-store populate / long-budget defer BEFORE idle-ghost: workers
  # blocked in hrtimer_nanosleep during populate wait look idle to ps/wchan.
  defer_on, defer_reason = _ingest_stall_defer_long_budget(
    stall_diagnostics,
    consecutive_timeouts,
  )
  if defer_on:
    return True, defer_reason
  if worker_registry_shows_member_match_wait(registry, pool=active_pool):
    return True, "member_match_wait"
  if worker_registry_shows_recent_progress(registry, pool=active_pool):
    return True, "worker_progress_active"
  day_hint_resolved = day_hint
  if not day_hint_resolved:
    if callable(day_hint_from_sample_fn) and sample:
      day_hint_resolved = day_hint_from_sample_fn(sample)
    elif sample:
      day_hint_resolved = _calendar_day_hint_from_sealed_paths(sample)
  if day_hint_resolved and archive_members_populate_shows_progress_for_day(
    day_hint_resolved,
    tgz_archive_dir,
    progress_state=progress_state,
  ):
    return True, "store_populate_active"
  if (
    active_pool is not None
    and sample_list
    and pool_workers_all_idle(active_pool)
    and not worker_registry_shows_recent_progress(registry, pool=active_pool)
  ):
    return False, "idle_pool_ghost_inflight"
  if not day_hint_resolved:
    return False, "no_day_hint"
  try:
    day_date = date_cls.fromisoformat(day_hint_resolved)
    compressed = daily_compressed_path_for_date(tgz_archive_dir, day_date)
    from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
      _daily_archive_members_cache_key,
    )

    cache_key = _daily_archive_members_cache_key(
      normalize_daily_compressed_path(compressed),
    )
    keys = build_archive_members_keys(cache_key)
    if members_cache_is_fully_warm(keys):
      return False, "store_warm"
  except ValueError, TypeError:
    pass
  return False, "store_populate_inactive"


def _format_store_populate_for_in_flight_days(
  paths: Any,
  max_days: int = 3,
  *,
  days_fn: Any = None,
) -> Any:
  """
  Internal helper to format the store populate for in flight days.

  Args:
    paths (Any): Iterable of filesystem paths as strings.
    max_days (int): Integer value for max days.
    days_fn (Any): Optional day-list extractor. Default uses in-flight
      path days.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _format_store_populate_for_in_flight_days(None, 0)  # doctest: +SKIP
  """
  days = (days_fn or _distinct_calendar_days_from_paths)(
    paths,
    max_days=max_days,
  )
  if not days:
    return ""
  parts = [
    f"{day}{{{describe_archive_members_populate_for_day(day, tgz_archive_dir)}}}"
    for day in days
  ]
  return " store_by_day=" + " ".join(parts)


def _format_store_populate_for_sealed_paths(
  sealed_paths: Any,
  max_days: int = 3,
) -> Any:
  """
  Internal helper to format the store populate for sealed paths.

  Args:
    sealed_paths (Any): Iterable of filesystem paths as strings.
    max_days (int): Integer value for max days.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _format_store_populate_for_sealed_paths(None, 0)  # doctest: +SKIP
  """
  return _format_store_populate_for_in_flight_days(
    sealed_paths,
    max_days=max_days,
    days_fn=_distinct_calendar_days_from_sealed_paths,
  )


def _max_effective_ingest_timeout_from_registry(registry: Any) -> Any:
  """
  Internal helper to handle max effective ingest timeout from registry.

  Args:
    registry (Any): Registry passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _max_effective_ingest_timeout_from_registry(None)  # doctest: +SKIP
  """
  if registry is None:
    return None
  best = None
  try:
    items = registry.items()
  except Exception:
    return None
  for _pid, raw in items:
    if not isinstance(raw, dict):
      continue
    raw_timeout = raw.get("timeout_s")
    if raw_timeout is None:
      continue
    try:
      value = float(raw_timeout)
    except TypeError, ValueError:
      continue
    if best is None or value > best:
      best = value
  return best


def _build_ingest_stall_log_suffix(
  *,
  sample: Any,
  day_hint: Any,
  stall_diagnostics: Any,
  progress_state: Any,
  alive_workers: Any,
  consecutive: Any,
  poll_timeout_s: Any,
  distinct_days_from_sample_fn: Any | None = None,
  store_populate_for_sample_fn: Any | None = None,
) -> Any:
  """
  Internal helper to build the ingest stall log suffix.

  Args:
    sample (Any): Sample passed to this helper.
    day_hint (Any): Day hint passed to this helper.
    stall_diagnostics (Any): Stall diagnostics passed to this helper.
    progress_state (Any): Progress state passed to this helper.
    alive_workers (Any): Alive workers passed to this helper.
    consecutive (Any): Consecutive passed to this helper.
    poll_timeout_s (Any): Poll timeout s passed to this helper.
    distinct_days_from_sample_fn (Any | None): One of ``Any``, ``None``.
    store_populate_for_sample_fn (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _build_ingest_stall_log_suffix(0)  # doctest: +SKIP
  """
  defer_on, defer_reason = _ingest_stall_defer_state(
    day_hint,
    progress_state,
    stall_diagnostics=stall_diagnostics,
    consecutive_timeouts=consecutive,
    pool=getattr(stall_diagnostics, "active_pool", None),
    sample=sample,
  )
  max_timeout_s = float(cfg.get_sync_ingest_per_file_timeout_max_s())
  diag = stall_diagnostics or IngestStallDiagnostics()
  worker_registry = diag.worker_registry
  if worker_registry is not None:
    prune_stale_worker_stages(worker_registry, max_age_s=900.0)
  worker_stages = format_worker_stages_snapshot(
    worker_registry,
    prefer_paths=sample,
  )
  registry_n = count_worker_registry_entries(worker_registry)
  effective_timeout_s = _max_effective_ingest_timeout_from_registry(
    worker_registry
  )
  effective_text = (
    f"{effective_timeout_s:.1f}" if effective_timeout_s is not None else "-"
  )
  in_flight_n = len(sample or ())
  since_last = diag.seconds_since_last_imap_completion()
  since_text = f"{since_last:.1f}" if since_last >= 0.0 else "-"
  ingest_pool_n = int(cfg.get_sync_ingest_pool_processes())
  registry_gap = ""
  if registry_n < in_flight_n:
    registry_gap = f" worker_registry_gap={in_flight_n - registry_n}"
  batch_max_s = float(
    getattr(diag, "current_imap_batch_max_timeout_s", 0.0) or 0.0
  )
  dynamic_abort = int(getattr(diag, "dynamic_stall_abort_after_polls", 0) or 0)
  dynamic_wall = float(getattr(diag, "dynamic_stall_wall_s", 0.0) or 0.0)
  if distinct_days_from_sample_fn is None:
    distinct_days_fn = _distinct_calendar_days_from_paths
  else:
    distinct_days_fn = distinct_days_from_sample_fn
  if store_populate_for_sample_fn is None:
    store_suffix_fn = _format_store_populate_for_in_flight_days
  else:
    store_suffix_fn = store_populate_for_sample_fn
  return f" sync_ingest_per_file_timeout_max_s={max_timeout_s} batch_max_ingest_timeout_s={batch_max_s:.1f} dynamic_stall_abort_after={dynamic_abort} dynamic_stall_wall_s={dynamic_wall:.0f} effective_ingest_timeout_s={effective_text} stall_defer={'on' if defer_on else 'off'} defer_reason={defer_reason} imap_batch_cap={int(diag.imap_batch_cap or 0)} chunk_batch={int(diag.chunk_batch_size or 0)} imap_batch={int(diag.current_imap_batch_size or len(sample))} distinct_in_flight_days={','.join(distinct_days_fn(sample)) or '-'} in_flight_file_meta={_in_flight_file_meta_from_paths(sample)} seconds_since_last_imap_completion={since_text} ingest_pipeline={diag.ingest_pipeline or 'combined'} sync_ingest_pool_processes={ingest_pool_n} day_close={diag.format_day_close_pipeline_detail()} chunk_prewarm={diag.chunk_prewarm_summary or '-'} worker_registry_n={registry_n} in_flight_n={in_flight_n} worker_stages={worker_stages}{registry_gap}{store_suffix_fn(sample)}"


def _make_ingest_stall_warning_fn(
  tracker: Any,
  *,
  pool: Any,
  thread_count: int,
  chunk_counter: Any,
  pending_count: int,
  stall_diagnostics: Any | None = None,
  progress_state: Any | None = None,
  day_hint_from_sample_fn: Any | None = None,
  distinct_days_from_sample_fn: Any | None = None,
  store_populate_for_sample_fn: Any | None = None,
) -> Any:
  """
  Internal helper to make the ingest stall warning function.

  Args:
    tracker (Any): Tracker passed to this helper.
    pool (Any): Live handle (pool, client, or connection).
    thread_count (int): Integer value for thread count.
    chunk_counter (Any): Chunk counter passed to this helper.
    pending_count (int): Integer value for pending count.
    stall_diagnostics (Any | None): One of ``Any``, ``None``.
    progress_state (Any | None): One of ``Any``, ``None``.
    day_hint_from_sample_fn (Any | None): One of ``Any``, ``None``.
    distinct_days_from_sample_fn (Any | None): One of ``Any``, ``None``.
    store_populate_for_sample_fn (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _make_ingest_stall_warning_fn(0)  # doctest: +SKIP
  """

  def on_stall_warning(
    consecutive: Any,
    abort_after: Any,
    poll_timeout_s: Any,
    context: Any,
  ) -> None:
    """
    On stall warning.

    Args:
      consecutive (Any): Consecutive passed to this helper.
      abort_after (Any): Abort after passed to this helper.
      poll_timeout_s (Any): Poll timeout s passed to this helper.
      context (Any): Context passed to this helper.

    Returns:
      None

    Examples:
      >>> on_stall_warning(None, None, None, None)  # doctest: +SKIP
    """
    sample = tracker.sample_in_flight() if tracker is not None else []
    active_pool = pool() if callable(pool) else pool
    alive_workers = alive_pool_worker_count(active_pool)
    pool_workers = int(thread_count) if thread_count else alive_workers
    if callable(day_hint_from_sample_fn):
      day_hint = day_hint_from_sample_fn(sample)
    else:
      day_hint = _calendar_day_hint_from_paths(sample)
    extra = _build_ingest_stall_log_suffix(
      sample=sample,
      day_hint=day_hint,
      stall_diagnostics=stall_diagnostics,
      progress_state=progress_state or {},
      alive_workers=alive_workers,
      consecutive=consecutive,
      poll_timeout_s=poll_timeout_s,
      distinct_days_from_sample_fn=distinct_days_from_sample_fn,
      store_populate_for_sample_fn=store_populate_for_sample_fn,
    )
    store_hint = ""
    if day_hint and "store_by_day=" not in extra:
      store_hint = " " + describe_archive_members_populate_for_day(
        day_hint,
        tgz_archive_dir,
      )
    log_print(
      f"WARN: pool imap stall progress consecutive_timeouts={consecutive}/{abort_after} poll_timeout_s={poll_timeout_s:.3f} estimated_stall_s={consecutive * poll_timeout_s:.1f} context={context or 'pool'} chunk={int(chunk_counter)} pending={int(pending_count)} pool_workers_alive={alive_workers}/{pool_workers} in_flight_n={len(sample)} in_flight_day_hint={day_hint or '-'} in_flight_sample={sample}{store_hint}{extra}",
      flush=True,
    )

  return on_stall_warning


def _should_emit_stall_defer_warn(
  defer_reason: Any,
  defer_log_state: Any,
  interval_s: Any,
) -> Any:
  """
  Return True when a pool imap stall defer WARN should be logged.

  Args:
    defer_reason (Any): Defer reason passed to this helper.
    defer_log_state (Any): Defer log state passed to this helper.
    interval_s (Any): Interval s passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _should_emit_stall_defer_warn(None, None, None)  # doctest: +SKIP
  """
  if interval_s <= 0.0:
    return True
  now_mono = time.monotonic()
  if defer_log_state.get("last_defer_reason") != defer_reason:
    defer_log_state["last_defer_reason"] = defer_reason
    defer_log_state["last_log_mono"] = now_mono
    return True
  last_log_mono = float(defer_log_state.get("last_log_mono") or 0.0)
  if now_mono - last_log_mono >= interval_s:
    defer_log_state["last_log_mono"] = now_mono
    return True
  return False


def _make_ingest_stall_poll_fn(
  tracker: Any,
  progress_state: Any,
  stall_diagnostics: Any | None = None,
  *,
  day_hint_from_sample_fn: Any | None = None,
  supervisor_reap_fn: Any | None = None,
) -> Any:
  """
  Defer pool imap stall abort while members-store populate shows progress.

  Args:
    tracker (Any): Tracker passed to this helper.
    progress_state (Any): Progress state passed to this helper.
    stall_diagnostics (Any | None): One of ``Any``, ``None``.
    day_hint_from_sample_fn (Any | None): One of ``Any``, ``None``.
    supervisor_reap_fn (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> on_stall_poll = _make_ingest_stall_poll_fn(None, None)
    >>> on_stall_poll(1, None, {"in_flight_sample": []})
    False
  """
  defer_log_state = {}

  def on_stall_poll(
    consecutive: Any,
    context: Any,
    pool_health_context: Any,
  ) -> Any:
    """
    On stall poll.

    Args:
      consecutive (Any): Consecutive passed to this helper.
      context (Any): Context passed to this helper.
      pool_health_context (Any): Pool health context passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> on_stall_poll(None, None, None)  # doctest: +SKIP
    """
    del context
    if supervisor_reap_fn is not None:
      with suppress(Exception):
        supervisor_reap_fn()
    sample = []
    if tracker is not None:
      sample = tracker.sample_in_flight()
    elif pool_health_context.get("in_flight_sample"):
      sample = pool_health_context["in_flight_sample"]
    active_pool = pool_health_context.get("active_pool")
    if callable(day_hint_from_sample_fn):
      day_hint = day_hint_from_sample_fn(sample)
    else:
      day_hint = _calendar_day_hint_from_paths(sample)
    defer_on, defer_reason = _ingest_stall_defer_state(
      day_hint,
      progress_state,
      stall_diagnostics=stall_diagnostics,
      consecutive_timeouts=consecutive,
      pool=active_pool,
      sample=sample,
      day_hint_from_sample_fn=day_hint_from_sample_fn,
    )
    if not defer_on:
      defer_log_state.clear()
      return False
    log_interval_s = float(cfg.get_sync_pool_stall_defer_log_interval_s())
    if not _should_emit_stall_defer_warn(
      defer_reason, defer_log_state, log_interval_s
    ):
      return True
    poll_s = float(cfg.get_sync_pool_poll_timeout_s())
    estimated_stall_s = consecutive * poll_s
    worker_stages = format_worker_stages_snapshot(
      getattr(stall_diagnostics, "worker_registry", None)
      if stall_diagnostics is not None
      else None,
      prefer_paths=sample,
    )
    if defer_reason == "long_ingest_budget":
      effective = _max_effective_ingest_timeout_from_registry(
        getattr(stall_diagnostics, "worker_registry", None)
        if stall_diagnostics is not None
        else None,
      )
      batch_max_s = float(
        getattr(stall_diagnostics, "current_imap_batch_max_timeout_s", 0.0)
        if stall_diagnostics is not None
        else 0.0,
      )
      log_print(
        f"WARN: pool imap stall deferred: long ingest budget effective_ingest_timeout_s={effective or 0.0:.1f} batch_max_ingest_timeout_s={batch_max_s:.1f} dynamic_stall_wall_s={_dynamic_stall_wall_seconds(stall_diagnostics):.0f} consecutive_timeouts={int(consecutive)} estimated_stall_s={estimated_stall_s:.1f} in_flight_n={len(sample)} worker_stages={worker_stages}",
        flush=True,
      )
      return True
    if defer_reason == "worker_progress_active":
      log_print(
        f"WARN: pool imap stall deferred: worker progress active consecutive_timeouts={int(consecutive)} in_flight_n={len(sample)} estimated_stall_s={estimated_stall_s:.1f} worker_stages={worker_stages}",
        flush=True,
      )
      return True
    store_snapshot = describe_archive_members_populate_for_day(
      day_hint,
      tgz_archive_dir,
    )
    log_print(
      f"WARN: pool imap stall deferred: members-store populate active for day={day_hint} ({store_snapshot}) consecutive_timeouts={int(consecutive)} in_flight_n={len(sample)} estimated_stall_s={consecutive * float(cfg.get_sync_pool_poll_timeout_s()):.1f} worker_stages={worker_stages}",
      flush=True,
    )
    return True

  return on_stall_poll


def _clear_ingest_worker_file_caches() -> None:
  """
  Drop per-process host itimes caches after parse segments.

  Returns:
    None

  Examples:
    >>> _clear_ingest_worker_file_caches()  # doctest: +SKIP
  """
  sync_timedb_host_itimes.reset_host_itimes_caches()


# Mid-chunk heap release cadence (gc.collect + malloc_trim). End-of-file
# ``_release_ingest_worker_memory`` still force-trims every task.
_HEAP_RELEASE_EVERY_N_CHUNKS = 16
_heap_release_chunk_n: contextvars.ContextVar[int] = contextvars.ContextVar(
  "heap_release_chunk_n",
  default=0,
)


def _release_ingest_worker_heap(*, force: bool = False) -> None:
  """
  Return parse heap to the OS on Linux (mid-task or end-of-task trim).

  Mid-chunk calls throttle ``gc.collect`` / ``malloc_trim`` to every
  ``_HEAP_RELEASE_EVERY_N_CHUNKS`` invocations (soak: ``heap_release_s``
  ~155-220 s/file). Pass ``force=True`` for end-of-file paths.

  Args:
    force (bool): When True, always collect+trim.

  Returns:
    None

  Examples:
    >>> _release_ingest_worker_heap()  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_worker_memory import _libc_handle

  _clear_ingest_worker_file_caches()
  if not cfg.get_sync_ingest_malloc_trim_after_file():
    return
  n = int(_heap_release_chunk_n.get()) + 1
  _heap_release_chunk_n.set(n)
  if not force and (n % _HEAP_RELEASE_EVERY_N_CHUNKS) != 0:
    return
  gc.collect()
  libc = _libc_handle()
  if libc is not None:
    with suppress(AttributeError):
      libc.malloc_trim(0)


def _release_ingest_worker_memory() -> None:
  """
  Full per-task worker memory release after one ingest or append task.

  Resets the mid-chunk heap-release cadence, then clears the per-task caches
  and trims the heap through ``release_spawn_pool_worker_memory``.

  Returns:
    None

  Examples:
    >>> _release_ingest_worker_memory()  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_worker_memory import (
    release_spawn_pool_worker_memory,
  )

  # Reset mid-chunk cadence; end-of-file trim lives in release_spawn.
  _heap_release_chunk_n.set(0)
  release_spawn_pool_worker_memory()


@dataclass
class SealedArchiveIngestProgress:
  """
  Per-sealed-day file counter for ``sync_timedb_archive`` completion logs.

  Attributes:
    completed_files: Attribute.
    total_files: Attribute.
  """

  total_files: int
  completed_files: int = 0


_sealed_archive_ingest_progress: contextvars.ContextVar = (
  contextvars.ContextVar(
    "sealed_archive_ingest_progress",
    default=None,
  )
)


def set_sealed_archive_ingest_progress(total_files: int) -> None:
  """
  Begin sealed-archive member progress (``sync_timedb_archive`` workers only).

  Args:
    total_files (int): Integer value for total files.

  Returns:
    None

  Examples:
    >>> set_sealed_archive_ingest_progress(0)  # doctest: +SKIP
  """
  try:
    total = int(total_files)
  except TypeError, ValueError:
    total = 0
  _sealed_archive_ingest_progress.set(
    SealedArchiveIngestProgress(total_files=max(0, total)),
  )


def clear_sealed_archive_ingest_progress() -> None:
  """
  Clear sealed archive ingest progress.

  Returns:
    None

  Examples:
    >>> clear_sealed_archive_ingest_progress()  # doctest: +SKIP
  """
  _sealed_archive_ingest_progress.set(None)


def advance_sealed_archive_ingest_progress(count: int = 1) -> None:
  """
  Count sealed-archive members done without ingest (for example oversize skips).

  Args:
    count (int): Integer value for count.

  Returns:
    None

  Examples:
    >>> advance_sealed_archive_ingest_progress(0)  # doctest: +SKIP
  """
  progress = _sealed_archive_ingest_progress.get()
  if progress is None or progress.total_files <= 0:
    return
  try:
    n = int(count)
  except TypeError, ValueError:
    n = 0
  if n > 0:
    progress.completed_files += n


def _sealed_archive_ingest_remaining_pair() -> Any:
  """
  Return ``(remaining, total)`` after incrementing completed, or ``None``.

  Returns:
    Any: Open return polymorphism from
    ``_sealed_archive_ingest_remaining_pair``: concrete type depends on inputs
    and branch (mapping, scalar, handle, or ``None``-like empty).

  Examples:
    >>> _sealed_archive_ingest_remaining_pair()  # doctest: +SKIP
  """
  progress = _sealed_archive_ingest_progress.get()
  if progress is None or progress.total_files <= 0:
    return None
  advance_sealed_archive_ingest_progress(1)
  remaining = max(0, progress.total_files - progress.completed_files)
  return remaining, progress.total_files


# Internal COPY/ORM slice width within one write-stage flush (not an INI knob).
_INGEST_WRITE_FRAME_SLICE_ROWS = 10000


def _ingest_write_frame_slice_rows() -> int:
  """
  Rows per COPY/ORM slice inside one write-stage flush payload.

  Returns:
    int: Positive slice width.

  Examples:
    >>> _ingest_write_frame_slice_rows() >= 1
    True
  """
  return max(1, int(_INGEST_WRITE_FRAME_SLICE_ROWS))


def _ingest_parse_flush_max_bytes() -> int:
  """
  Soft max raw bytes for one streaming parse→write flush window.

  Returns:
    int: Bytes from ``sync_ingest_parse_flush_max_mib``.

  Examples:
    >>> _ingest_parse_flush_max_bytes() >= 1  # doctest: +SKIP
    True
  """
  return max(1, int(cfg.get_sync_ingest_parse_flush_max_mib()) * 1024 * 1024)


_CODON_WRITE_PIPELINE_DEPTH = 2

_ingest_emit: contextvars.ContextVar[str] = contextvars.ContextVar(
  "hpcperfstats_ingest_emit",
  default="",
)


class CodonCopyFailed(RuntimeError):
  """COPY body write failed; the orchestrator requeues with emit=insert."""


def current_ingest_emit() -> str:
  """
  Return this task's ingest emit mode.

  Returns:
    str: ``insert`` for per-row INSERT, or empty for COPY bytes.

  Examples:
    >>> current_ingest_emit()
    ''
  """
  return _ingest_emit.get()


@contextmanager
def bind_ingest_emit(emit: str) -> Iterator[None]:
  """
  Bind the ingest emit mode for the current task.

  Args:
    emit (str): ``insert`` or empty for COPY bytes.

  Yields:
    None: Scope where ``current_ingest_emit`` returns ``emit``.

  Examples:
    >>> with bind_ingest_emit("insert"):
    ...   current_ingest_emit()
    'insert'
  """
  token = _ingest_emit.set(str(emit or ""))
  try:
    yield
  finally:
    _ingest_emit.reset(token)


def _join_ingest_write_payload(payload: Any) -> tuple[bool, bool]:
  """
  Wait for one enqueued write payload and return archival + success flags.

  Args:
    payload (Any): ``IngestWritePayload`` from the write stage.

  Returns:
    tuple[bool, bool]: ``(archival_out, ingest_ok)``.

  Raises:
    err: Re-raises ``payload.error`` when the write failed.

  Examples:
    >>> callable(_join_ingest_write_payload)
    True
  """
  from hpcperfstats.dbload.lib.sync_timedb_ingest_write_stage import (
    ingest_write_stage_started,
  )

  queued = ingest_write_stage_started()
  wait_t0 = time.perf_counter()
  payload.done.wait()
  wait_telem.apply_payload(payload, time.perf_counter() - wait_t0)
  if queued:
    _apply_ingest_write_timing_from_payload(payload.write_timing)
  err = payload.error
  if err is not None:
    raise err
  return bool(payload.archival_out), bool(payload.ingest_ok)


def _submit_stats_payload_write(
  stats_file: str,
  stats: Any,
  proc_stats: Any,
  *,
  need_archival: bool = True,
  copy_unique: bool = False,
  pipeline_depth: int = 0,
  outstanding: list[Any] | None = None,
) -> tuple[str, bool, bool]:
  """
  Enqueue one flush on the ingest write stage and wait for completion.

  When the write stage is not started, executes inline on the caller.

  Args:
    stats_file (str): Stats path for the payload.
    stats (Any): Host dataframe for this flush.
    proc_stats (Any): Proc dataframe for this flush.
    need_archival (bool): Archive-needed flag carried across flushes.
    copy_unique (bool): Skip pre-COPY collapse on Codon-normalized SoA.
    pipeline_depth (int): When >0 and write stage is running, keep up to
      this many outstanding payloads (Codon marshaller pipeline).
    outstanding (list[Any] | None): Mutable queue for pipeline mode.

  Returns:
    tuple[str, bool, bool]: ``(stats_file, archival_out, ingest_ok)``.

  Raises:
    err: Re-raised write-stage failure stored on the payload.

  Examples:
    >>> callable(_submit_stats_payload_write)
    True
  """
  from hpcperfstats.dbload.lib.sync_timedb_ingest_write_stage import (
    IngestWritePayload,
    ingest_write_stage_started,
    submit_ingest_write,
    submit_ingest_write_and_wait,
  )

  queued = ingest_write_stage_started()
  payload = IngestWritePayload(
    stats_file=stats_file,
    stats=stats,
    proc_stats=proc_stats,
    need_archival=need_archival,
    copy_unique=copy_unique,
    emit=current_ingest_emit(),
  )
  if pipeline_depth > 0 and outstanding is not None and queued:
    submit_ingest_write(payload)
    outstanding.append(payload)
    archival_out = need_archival
    ingest_ok = True
    while len(outstanding) >= pipeline_depth:
      front = outstanding.pop(0)
      archival_out, ingest_ok = _join_ingest_write_payload(front)
      if not ingest_ok:
        return stats_file, archival_out, ingest_ok
    return stats_file, archival_out, ingest_ok
  wait_t0 = time.perf_counter()
  submit_ingest_write_and_wait(payload)
  wait_telem.apply_payload(payload, time.perf_counter() - wait_t0)
  if queued:
    _apply_ingest_write_timing_from_payload(payload.write_timing)
  err = payload.error
  if err is not None:
    raise err
  return stats_file, bool(payload.archival_out), bool(payload.ingest_ok)


def _drain_ingest_write_pipeline(outstanding: list[Any]) -> tuple[bool, bool]:
  """
  Wait for all outstanding pipelined write payloads.

  Args:
    outstanding (list[Any]): Pending ``IngestWritePayload`` instances.

  Returns:
    tuple[bool, bool]: Final ``(archival_out, ingest_ok)``.

  Raises:
    BaseException: Re-raises the first write failure.

  Examples:
    >>> _drain_ingest_write_pipeline([])
    (True, True)
  """
  archival_out = True
  ingest_ok = True
  while outstanding:
    archival_out, ingest_ok = _join_ingest_write_payload(outstanding.pop(0))
    if not ingest_ok:
      break
  return archival_out, ingest_ok


_HOST_ITIMES_CACHE = sync_timedb_host_itimes._HOST_ITIMES_CACHE
_HOST_ITIMES_CACHE_REFRESH_SECONDS = (
  sync_timedb_host_itimes._HOST_ITIMES_CACHE_REFRESH_SECONDS
)
_HOST_ITIMES_CACHE_MAX_ENTRIES = (
  sync_timedb_host_itimes._HOST_ITIMES_CACHE_MAX_ENTRIES
)
_HOST_ITIMES_SET_OVERFLOW = sync_timedb_host_itimes.HOST_ITIMES_SET_OVERFLOW
_HOST_SECOND_PRESENT_CACHE = sync_timedb_host_itimes._HOST_SECOND_PRESENT_CACHE
_HOST_SECOND_PRESENT_CACHE_TTL_S = (
  sync_timedb_host_itimes._HOST_SECOND_PRESENT_CACHE_TTL_S
)
_HOST_SECOND_PRESENT_CACHE_MAX_ENTRIES = (
  sync_timedb_host_itimes._HOST_SECOND_PRESENT_CACHE_MAX_ENTRIES
)

tgz_archive_dir = cfg.get_daily_archive_dir_path()


def _exit_on_archive_members_store_unavailable(exc: Any) -> None:
  """
  Fatal exit when the members-store contract fails during ingest or startup.

  Populate-pool-down / refuse-stream is recoverable (enqueue + wait / ensure
  pool) and must not map to immediate ``sys.exit(1)``.

  Args:
    exc (Any): Exception instance being classified or logged.

  Returns:
    None

  Examples:
    >>> _exit_on_archive_members_store_unavailable(None)  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    is_populate_pool_unavailable_error,
  )

  log_print(f"ERROR: {exc}", flush=True)
  if is_populate_pool_unavailable_error(exc):
    log_print(
      "WARNING: populate-pool unavailable is not an immediate L2 fatal; "
      "ensure/restart populate-pool and wait within populate_max_seconds "
      "(ingest/archive must enqueue, never sealed-stream).",
      flush=True,
    )
    return
  if isinstance(exc, ArchiveMembersStoreConnectionError):
    log_print(
      "ERROR: archive members store is not installed.",
      flush=True,
    )
  elif isinstance(exc, ArchiveMembersPopulateStalledError):
    log_print(
      "ERROR: archive members populate stalled or timed out.",
      flush=True,
    )
  else:
    log_print(
      "ERROR: archive members populate contract failed.",
      flush=True,
    )
  sys.exit(1)


@contextmanager
def _sync_worker_db_task() -> Iterator[Any]:
  """
  Refresh DB connections at worker task start and release them at end.

  Yields:
    Iterator[Any]: Open return polymorphism from ``_sync_worker_db_task``:
    concrete type depends on inputs and branch (mapping, scalar, handle, or
    ``None``-like empty).

  Examples:
    >>> _sync_worker_db_task()  # doctest: +SKIP
  """
  close_old_connections()
  try:
    yield
  finally:
    with suppress(Exception):
      connections.close_all()


INGEST_WRITE_PHASE_KEYS: tuple[str, ...] = (
  "orm_materialize_s",
  "orm_bulk_prep_s",
  "db_execute_s",
  "db_commit_s",
  "batch_iter_s",
  "write_setup_s",
)
# Detail keys nest inside db_execute (COPY path); logged but not residual-summed.
INGEST_WRITE_DETAIL_KEYS: tuple[str, ...] = (
  "copy_s",
  "conflict_insert_s",
  "stage_ddl_s",
  "reconnect_s",
  "copy_encode_s",
)
INGEST_WRITE_LOG_KEYS: tuple[str, ...] = (
  INGEST_WRITE_PHASE_KEYS + INGEST_WRITE_DETAIL_KEYS
)
# Fresh-campaign baseline meters. Not phase keys: orm_rows is a count and
# overlap_headroom_s is derived from parse_elapsed_s and postgres_s.
INGEST_FRESH_CAMPAIGN_LOG_KEYS: tuple[str, ...] = (
  "overlap_headroom_s",
  "orm_rows",
)

INGEST_OUTCOME_TELEMETRY_KEYS: tuple[str, ...] = (
  *PARSE_STAGE_LOG_KEYS,
  *INGEST_WRITE_LOG_KEYS,
  *INGEST_FRESH_CAMPAIGN_LOG_KEYS,
  *WAIT_LOG_KEYS,
)

_ingest_write_telem_on = False
_ingest_write_campaign: dict[str, float] = dict.fromkeys(
  INGEST_WRITE_LOG_KEYS, 0.0
)
_ingest_postgres_campaign = 0.0
_ingest_write_campaign_lock = threading.Lock()
_ingest_postgres_s: contextvars.ContextVar[float] = contextvars.ContextVar(
  "ingest_postgres_s",
  default=0.0,
)
_ingest_orm_rows: contextvars.ContextVar[int] = contextvars.ContextVar(
  "ingest_orm_rows",
  default=0,
)
_ingest_write_phases: contextvars.ContextVar[dict[str, float] | None] = (
  contextvars.ContextVar(
    "ingest_write_phases",
    default=None,
  )
)


def _ingest_write_phases_acc() -> dict[str, float]:
  """
  Return per-context write-phase accumulator, lazily initialized when enabled.

  Returns:
    dict[str, float]: Mutable write-phase seconds map for the current context.

  Examples:
    >>> isinstance(_ingest_write_phases_acc(), dict)
    True
  """
  cur = _ingest_write_phases.get()
  if cur is None:
    cur = dict.fromkeys(INGEST_WRITE_LOG_KEYS, 0.0)
    _ingest_write_phases.set(cur)
  return cur


def _reset_ingest_write_timing(*, enabled: bool | None = None) -> None:
  """
  Zero per-file write ContextVars; optionally set process-wide enable.

  Process-wide enable is sticky across per-file ``enabled=None`` resets so
  ingest pool workers keep recording after a controller enable. Explicit
  ``enabled=True`` also zeros campaign totals used by closed-book E2.

  Args:
    enabled (bool | None): When ``None``, keep process-wide enable if already
      on; otherwise prefer test env
      ``HPCPERFSTATS_SYNC_INGEST_TELEMETRY``, else
      ``sync_ingest_telemetry`` from conf. When ``False``, no
      ``perf_counter`` holds run for write phases.

  Returns:
    None

  Examples:
    >>> _reset_ingest_write_timing(enabled=False)
  """
  global _ingest_write_telem_on, _ingest_postgres_campaign
  if enabled is None:
    if not _ingest_write_telem_on:
      from hpcperfstats.dbload.lib import conf_parser as cfg

      with _ingest_write_campaign_lock:
        if cfg.ingest_telemetry_enabled_from_env():
          _ingest_write_telem_on = True
        else:
          _ingest_write_telem_on = bool(cfg.get_sync_ingest_telemetry())
        if _ingest_write_telem_on:
          _ingest_postgres_campaign = 0.0
          for key in INGEST_WRITE_LOG_KEYS:
            _ingest_write_campaign[key] = 0.0
  else:
    with _ingest_write_campaign_lock:
      _ingest_write_telem_on = bool(enabled)
      _ingest_postgres_campaign = 0.0
      for key in INGEST_WRITE_LOG_KEYS:
        _ingest_write_campaign[key] = 0.0
  from hpcperfstats.dbload.lib.sync_timedb_store_lock_timing import (
    set_store_lock_timing_enabled,
  )

  set_store_lock_timing_enabled(_ingest_write_telem_on)
  _ingest_postgres_s.set(0.0)
  _ingest_orm_rows.set(0)
  _ingest_write_phases.set(dict.fromkeys(INGEST_WRITE_LOG_KEYS, 0.0))


def _add_ingest_write_phase(name: str, delta_s: float) -> None:
  """
  Accumulate non-negative seconds into per-file and campaign write phases.

  Args:
    name (str): A key in ``INGEST_WRITE_PHASE_KEYS``.
    delta_s (float): Hold duration in seconds (non-positive values ignored).

  Returns:
    None

  Examples:
    >>> _reset_ingest_write_timing(enabled=True)
    >>> _add_ingest_write_phase("db_execute_s", 0.25)
  """
  if not _ingest_write_telem_on:
    return
  delta = float(delta_s)
  if delta <= 0.0 or name not in INGEST_WRITE_LOG_KEYS:
    return
  acc = dict(_ingest_write_phases_acc())
  acc[name] = float(acc.get(name, 0.0)) + delta
  _ingest_write_phases.set(acc)
  with _ingest_write_campaign_lock:
    _ingest_write_campaign[name] = (
      float(_ingest_write_campaign.get(name, 0.0)) + delta
    )


def _add_ingest_postgres_s(delta_s: float) -> None:
  """
  Add seconds spent in the ORM write body (``bulk_create`` / fallback).

  Args:
    delta_s (float): Non-negative hold seconds to accumulate.

  Returns:
    None

  Examples:
    >>> _reset_ingest_write_timing()
    >>> _add_ingest_postgres_s(0.5)
  """
  global _ingest_postgres_campaign
  delta = float(delta_s)
  if delta <= 0.0:
    return
  _ingest_postgres_s.set(float(_ingest_postgres_s.get()) + delta)
  if _ingest_write_telem_on:
    with _ingest_write_campaign_lock:
      _ingest_postgres_campaign = float(_ingest_postgres_campaign) + delta


def _add_ingest_orm_rows(count: int) -> None:
  """
  Count host and proc rows that paid Django model construction.

  Args:
    count (int): Rows materialized in the current batch.

  Returns:
    None

  Examples:
    >>> _reset_ingest_write_timing(enabled=True)
    >>> _add_ingest_orm_rows(3)
    >>> _snapshot_ingest_write_timing()["orm_rows"]
    3.0
  """
  if not _ingest_write_telem_on or count <= 0:
    return
  _ingest_orm_rows.set(int(_ingest_orm_rows.get()) + int(count))


def _fresh_overlap_headroom_s(
  parse_elapsed_s: float | None,
  postgres_s: float | None,
) -> float | None:
  """
  Return the serial parse/write wall that one-chunk overlap could hide.

  Postgres time is nested inside ``parse_elapsed_s``. The hideable portion is
  the smaller of parse-without-database and database time.

  Args:
    parse_elapsed_s (float | None): Parse wall including nested postgres.
    postgres_s (float | None): Nested ORM/COPY wall.

  Returns:
    float | None: Hideable seconds, or ``None`` when either input is missing.

  Examples:
    >>> _fresh_overlap_headroom_s(10.0, 4.0)
    4.0
    >>> _fresh_overlap_headroom_s(10.0, 8.0)
    2.0
    >>> _fresh_overlap_headroom_s(None, 1.0) is None
    True
  """
  if parse_elapsed_s is None or postgres_s is None:
    return None
  parse_cpu = max(0.0, float(parse_elapsed_s) - float(postgres_s))
  return min(parse_cpu, max(0.0, float(postgres_s)))


def _snapshot_ingest_write_timing() -> dict[str, float]:
  """
  Return per-file ``postgres_s`` and optional closed-book write phases.

  Returns:
    dict[str, float]: ``postgres_s`` always; phase keys only when telemetry is
      enabled.

  Examples:
    >>> _reset_ingest_write_timing(enabled=False)
    >>> _snapshot_ingest_write_timing()["postgres_s"]
    0.0
  """
  out = {
    "postgres_s": float(_ingest_postgres_s.get()),
  }
  if not _ingest_write_telem_on:
    return out
  acc = _ingest_write_phases_acc()
  for key in INGEST_WRITE_LOG_KEYS:
    out[key] = float(acc.get(key, 0.0))
  out["orm_rows"] = float(_ingest_orm_rows.get())
  return out


def _apply_ingest_write_timing_from_payload(
  timing: dict[str, float] | None,
) -> None:
  """
  Add a write-thread timing snapshot into this thread's per-file ContextVars.

  Does not bump process-wide campaign totals (those were already updated on
  the write thread during COPY/upsert). Used after
  ``submit_ingest_write_and_wait`` when the write stage ran on another thread.

  Args:
    timing (dict[str, float] | None): Snapshot from
      ``IngestWritePayload.write_timing``, or ``None``/empty to no-op.

  Returns:
    None

  Examples:
    >>> _reset_ingest_write_timing(enabled=True)
    >>> _apply_ingest_write_timing_from_payload({"postgres_s": 0.1})
    >>> _snapshot_ingest_write_timing()["postgres_s"] >= 0.1
    True
  """
  if not timing:
    return
  pg = float(timing.get("postgres_s", 0.0) or 0.0)
  if pg > 0.0:
    _ingest_postgres_s.set(float(_ingest_postgres_s.get()) + pg)
  if not _ingest_write_telem_on:
    return
  acc = dict(_ingest_write_phases_acc())
  for key in INGEST_WRITE_LOG_KEYS:
    delta = float(timing.get(key, 0.0) or 0.0)
    if delta > 0.0:
      acc[key] = float(acc.get(key, 0.0)) + delta
  _ingest_write_phases.set(acc)
  orm = float(timing.get("orm_rows", 0.0) or 0.0)
  if orm > 0.0:
    _ingest_orm_rows.set(int(_ingest_orm_rows.get()) + int(orm))


def _snapshot_ingest_write_campaign_timing() -> dict[str, float]:
  """
  Return process-wide write-phase totals across ingest threads.

  Returns:
    dict[str, float]: Empty when disabled; else ``postgres_s`` plus phase keys.

  Examples:
    >>> _reset_ingest_write_timing(enabled=False)
    >>> _snapshot_ingest_write_campaign_timing()
    {}
  """
  if not _ingest_write_telem_on:
    return {}
  with _ingest_write_campaign_lock:
    out = {"postgres_s": float(_ingest_postgres_campaign)}
    for key in INGEST_WRITE_LOG_KEYS:
      out[key] = float(_ingest_write_campaign.get(key, 0.0))
  return out


def _merge_ingest_write_timing_into_meta(meta: Any) -> dict[str, Any]:
  """
  Copy outcome meta and attach write-path and optional parse-stage timing.

  Args:
    meta (Any): Existing outcome meta mapping or ``None``.

  Returns:
    dict[str, Any]: Meta with ``postgres_s`` set; when parse-stage telemetry
      is enabled, also hold/derived stage keys and ``parse_unaccounted_s``.

  Examples:
    >>> _reset_ingest_write_timing()
    >>> _merge_ingest_write_timing_into_meta({})["postgres_s"]
    0.0
  """
  out = dict(meta or {})
  out.update(_snapshot_ingest_write_timing())
  stage = snapshot_parse_stage_timing()
  if stage:
    out.update(stage)
    out.update(wait_telem.snapshot())
    attach_parse_unaccounted(out)
  if _ingest_write_telem_on:
    headroom = _fresh_overlap_headroom_s(
      out.get("parse_elapsed_s"),
      out.get("postgres_s"),
    )
    if headroom is not None:
      out["overlap_headroom_s"] = headroom
  return out


@dataclass(frozen=True)
class ArchiveAppendOutcome:
  """
  Archive pool append result plumbed to supervisor finalize.

  Attributes:
    ok: Attribute.
    store_merge_ok: Attribute.
    skip_finalize_invalidate: Attribute.
    skipped_paths: Attribute.
    soft_requeue: Attribute.
    gate_skipped: Attribute.
    ingest_pending_paths: Attribute.
    space_deferred: The soft requeue is a space-gate refusal (parks under
      pressure instead of counting toward ``env_defer``).
    appended: Members this job wrote to the daily tar; above 0 restarts the
      day's seal quiet clock (the job store append stamp).
    stopped: Shutdown stopped the batch's restore (``SubprocessStopped``);
      the drain requeues it with no attempt bump and no ``env_defer`` count.
  """

  ok: bool = True
  store_merge_ok: bool = False
  skip_finalize_invalidate: bool = True
  # Oversized paths skipped after convert_fail_skip (still finalized as archived).
  skipped_paths: tuple = ()
  # Restore race: requeue on heap without burning archive_retry attempts.
  soft_requeue: bool = False
  # DB ingest gate blocked every path; hand off to ingest before append ACK.
  gate_skipped: bool = False
  # Mixed batch: paths the DB gate rejected while others appended.
  ingest_pending_paths: tuple = ()
  space_deferred: bool = False
  appended: int = 0
  stopped: bool = False

  def __bool__(self) -> Any:
    """
    Return the truth value of this object.

    Returns:
      Any: Open return polymorphism from ``__bool__``: concrete type depends
      on inputs and branch (mapping, scalar, handle, or ``None``-like empty).

    Examples:
      >>> __bool__()  # doctest: +SKIP
    """
    return self.ok


def append_failure_result(exc: BaseException) -> ArchiveAppendOutcome | bool:
  """
  Return the append worker result for a failed append (``False`` or deferral).

  A space errno (``is_space_error``: ENOSPC, EDQUOT) says nothing about the
  batch's raw files, so it is a soft requeue with ``space_deferred`` (parked
  under space pressure, else bounded by ``env_defer`` with an
  ``env:ENOSPC`` reason), never a counted batch failure; the clone writer has
  already rolled the tar back.

  Args:
    exc (BaseException): Exception the append (or the worker) raised.

  Returns:
    ArchiveAppendOutcome | bool: The deferral for a space errno, else
    ``False`` (the batch failure ``_fail_append_batch`` counts per tar).

  Examples:
    >>> append_failure_result(OSError(28, "full")).space_deferred
    True
    >>> append_failure_result(OSError(5, "io"))
    False
  """
  if not is_space_error(exc):
    return False
  return ArchiveAppendOutcome(ok=False, soft_requeue=True, space_deferred=True)


def _archive_append_outcome_is_soft_requeue(result: Any) -> Any:
  """
  Internal helper to archive the append outcome is soft requeue.

  Args:
    result (Any): Result passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _archive_append_outcome_is_soft_requeue(None)  # doctest: +SKIP
  """
  return isinstance(result, ArchiveAppendOutcome) and bool(result.soft_requeue)


def _archive_append_outcome_is_gate_skip(result: Any) -> Any:
  """
  Internal helper: append worker returned gate-skipped paths only.

  Args:
    result (Any): Result passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _archive_append_outcome_is_gate_skip(None)  # doctest: +SKIP
  """
  return isinstance(result, ArchiveAppendOutcome) and bool(result.gate_skipped)


def _handle_pool_worker_exit_fatal(
  exc: Any,
  *,
  ingest_pool: Any | None = None,
  archive_pool: Any | None = None,
) -> None:
  """
  ``os._exit`` immediately — do not wait on pool terminate or context managers.

  Args:
    exc (Any): Exception instance being classified or logged.
    ingest_pool (Any | None): One of ``Any``, ``None``.
    archive_pool (Any | None): One of ``Any``, ``None``.

  Returns:
    None

  Examples:
    >>> _handle_pool_worker_exit_fatal(None, None, None)  # doctest: +SKIP
  """
  del ingest_pool, archive_pool
  hard_exit_pool_worker_error(exc)


def _host_recent_timestamps_cached(
  hostname: Any,
  ts_low: Any,
  ts_high: Any,
) -> Any:
  """
  Internal helper to handle host recent timestamps cached.

  Args:
    hostname (Any): Hostname passed to this helper.
    ts_low (Any): Ts low passed to this helper.
    ts_high (Any): Ts high passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _host_recent_timestamps_cached(None, None, None)  # doctest: +SKIP
  """
  return sync_timedb_host_itimes.host_recent_timestamps_cached(
    hostname, ts_low, ts_high
  )


def _host_timestamp_second_present_in_db(host: Any, unix_second: Any) -> Any:
  """
  Internal helper to handle host timestamp second present in db.

  Args:
    host (Any): Host passed to this helper.
    unix_second (Any): Unix second passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _host_timestamp_second_present_in_db(None, None)  # doctest: +SKIP
  """
  return sync_timedb_host_itimes.host_timestamp_second_present_in_db(
    host, unix_second
  )


def _reset_sync_runtime_caches() -> None:
  """
  Clear per-process ingest caches between sync_timedb sessions.

  Returns:
    None

  Examples:
    >>> _reset_sync_runtime_caches()  # doctest: +SKIP
  """
  reset_sync_ingest_readiness_caches()
  sync_timedb_host_itimes.reset_host_itimes_caches()


def _should_stream_stats_file(stats_file: str, stats_file_contents: Any) -> Any:
  """
  Internal helper to check whether we should stream stats file.

  Args:
    stats_file (str): String for stats file.
    stats_file_contents (Any): Stats file contents passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _should_stream_stats_file("x", None)  # doctest: +SKIP
  """
  return stats_file_contents is None


def _timestamp_second_present_for_duplicate(
  host: Any,
  unix_second: Any,
  timestamp_utc: Any,
) -> Any:
  """
  Return whether ``unix_second`` for ``host`` is present in DB (indexed exists.

    probe).

  Args:
    host (Any): Host passed to this helper.
    unix_second (Any): Unix second passed to this helper.
    timestamp_utc (Any): Timestamp utc passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _timestamp_second_present_for_duplicate(
    ...   "c401-001", 1767225600, None
    ... )  # doctest: +SKIP
    True
  """
  del (
    timestamp_utc
  )  # kept for call-site stability; wide itimes window not needed here
  return _host_timestamp_second_present_in_db(host, unix_second)


def _try_db_complete_head_tail_fast_path(
  stats_file: str,
  host: Any,
  head_timestamp_utc: Any,
  *,
  lines: Any | None = None,
) -> Any:
  """
  When head and tail seconds are in DB, skip full duplicate scan (returns.

    start_idx=-1).

  Args:
    stats_file (str): String for stats file.
    host (Any): Host passed to this helper.
    head_timestamp_utc (Any): Head timestamp utc passed to this helper.
    lines (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _try_db_complete_head_tail_fast_path(
    ...   "/a/1767225600", "c401-001", None, lines=["$hostname c401-001\\n"]
    ... ) is None
    True
    >>> _try_db_complete_head_tail_fast_path(
    ...   "/a/1767225600", "c401-001", None
    ... )  # doctest: +SKIP
    (-1, True)
  """
  # Live listend dual-write can place head+tail while middles were dropped from
  # the live queue — never trust this weak probe when live ingest is enabled.
  if cfg.get_listend_db_ingest_enabled():
    return None
  del (
    head_timestamp_utc
  )  # callers pass head ts for API stability; fast path uses tail only
  if lines is not None:
    tail_t, _tail_jid, tail_host = parse_last_timestamp_line(lines)
  else:
    tail_t, _tail_jid, tail_host = parse_last_timestamp_line_streaming(
      stats_file
    )
  if tail_t is None:
    return None
  tail_host = str(tail_host or host).strip()
  tail_unix = int(float(tail_t))
  tail_ts_utc = datetime.fromtimestamp(tail_unix, tz=UTC)
  if not _timestamp_second_present_for_duplicate(
    tail_host, tail_unix, tail_ts_utc
  ):
    return None
  return -1, True


def _try_db_complete_tail_window_fast_path(
  stats_file: str,
  host: Any,
  timestamp_utc: Any,
  *,
  itimes_set: Any | None = None,
  timestamp_present: Any | None = None,
) -> Any:
  """
  Bounded tail-line probe for large head-present files before full duplicate.

    scan.

  Args:
    stats_file (str): String for stats file.
    host (Any): Host passed to this helper.
    timestamp_utc (Any): Timestamp utc passed to this helper.
    itimes_set (Any | None): One of ``Any``, ``None``.
    timestamp_present (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> import os, shutil, tempfile
    >>> from datetime import UTC, datetime
    >>> d = tempfile.mkdtemp()
    >>> p = os.path.join(d, "1767225600")
    >>> with open(p, "w") as fh:
    ...   _ = fh.write("1767225600.0 1234 c401-001\\ncpu 0 1 2\\n")
    >>> ts = datetime.fromtimestamp(1767225600, tz=UTC)
    >>> _try_db_complete_tail_window_fast_path(p, "c401-001", ts) is None
    True
    >>> shutil.rmtree(d)
  """
  if cfg.get_listend_db_ingest_enabled():
    return None
  stream_thresh = cfg.get_sync_ingest_stream_duplicate_scan_bytes()
  if stream_thresh <= 0:
    return None
  if stats_file_size_bytes(stats_file) <= stream_thresh:
    return None
  update_worker_substage("parse:tail_window")
  if itimes_set is None and timestamp_present is None:
    ts_low = timestamp_utc - timedelta(hours=48)
    ts_high = timestamp_utc + timedelta(hours=72)
    itimes_set = _host_recent_timestamps_cached(host, ts_low, ts_high)
    if itimes_set is _HOST_ITIMES_SET_OVERFLOW:
      itimes_set = None
      probe_count = {"n": 0}
      max_overflow_probes = (
        cfg.get_sync_host_itimes_cache_max_timestamps_per_entry()
      )

      def _timestamp_present_with_budget(unix_second: Any) -> Any:
        """
        Internal helper to handle timestamp present with budget.

        Args:
          unix_second (Any): Unix second passed to this helper.

        Returns:
          Any: Value produced by this call (type depends on inputs).

        Raises:
          IngestArchiveLookupBudgetExceededError: Raised when
          ``_timestamp_present_with_budget`` hits a
          ``IngestArchiveLookupBudgetExceededError`` failure path.

        Examples:
          >>> _timestamp_present_with_budget(None)  # doctest: +SKIP
        """
        probe_count["n"] += 1
        if probe_count["n"] > max_overflow_probes:
          raise IngestArchiveLookupBudgetExceededError(
            f"itimes overflow DB probe budget exceeded path={stats_file} probes={probe_count['n']}",
          )
        update_worker_substage("itimes_overflow_db")
        return _host_timestamp_second_present_in_db(host, unix_second)

      timestamp_present = _timestamp_present_with_budget
  if tail_window_timestamps_all_present_streaming(
    stats_file,
    itimes_set,
    timestamp_present=timestamp_present,
  ):
    return -1, True
  return None


def _jids_from_host_or_proc_payload(payload: Any) -> set[str]:
  """
  Collect jid strings from a host/proc dataframe or columnar SoA Mapping.

  Args:
    payload (Any): DataFrame with a ``jid`` column, Mapping with a ``jid``
      list, or ``None``/empty.

  Returns:
    set[str]: Distinct jid tokens (idle ``-`` omitted).

  Examples:
    >>> _jids_from_host_or_proc_payload({"jid": ["1", "-"]})
    {'1'}
  """
  from collections.abc import Mapping

  import pandas as pd

  out: set[str] = set()
  if payload is None:
    return out
  if isinstance(payload, Mapping) and not isinstance(payload, pd.DataFrame):
    for x in payload.get("jid", []) or []:
      if x is None:
        continue
      s = str(x)
      if s and s not in ("-", "nan", "None"):
        out.add(s)
    return out
  empty = getattr(payload, "empty", True)
  columns = getattr(payload, "columns", ())
  if empty or "jid" not in columns:
    return out
  out.update(
    str(x) for x in payload["jid"].dropna().unique() if str(x) not in ("-",)
  )
  return out


_DIRTY_STAMP_WARN_INTERVAL_S = 300.0
_DIRTY_STAMP_LOG_STATE: dict[str, list[float]] = {}


def _merge_host_span(spans: dict, host: str, first: Any, last: Any) -> None:
  """
  Widen ``spans[host]`` to cover ``[first, last]``.

  Args:
    spans (dict): ``host -> (first, last)`` being built.
    host (str): ``host_data.host``.
    first (Any): Earliest row time.
    last (Any): Latest row time.

  Returns:
    None

  Examples:
    >>> s = {}
    >>> _merge_host_span(s, "h", 2, 3)
    >>> _merge_host_span(s, "h", 1, 2)
    >>> s
    {'h': (1, 3)}
  """
  old = spans.get(host)
  spans[host] = (
    (first, last) if old is None else (min(old[0], first), max(old[1], last))
  )


def _invalidate_jid_caches(jids: Any = (), host_spans: Any = None) -> None:
  """
  Clear jid and plot caches and stamp ``metrics_dirty_at`` after an ingest.

  Every ``host_data`` write calls it once: payloads that carry a ``jid``
  column pass ``jids``; COPY writes and ``db_skip`` files pass the hosts and
  time span of their rows, and ``cache_utils.jids_for_host_spans`` finds the
  jobs in one ``job_data`` query. ``mark_jids_metrics_dirty`` stamps only
  ended jobs that need a recompute. Best effort: a failure never fails the
  ingest and logs one WARN per ``_DIRTY_STAMP_WARN_INTERVAL_S``
  (``suppressed_n=``).

  Args:
    jids (Any): Iterable of jid strings from the payload.
    host_spans (Any): Mapping ``host -> (first, last)`` of written rows, or
      None.

  Returns:
    None

  Examples:
    >>> _invalidate_jid_caches()
  """
  found: set[str] = set(jids or ())
  try:
    from hpcperfstats.site.lib.machine.cache_utils import (
      invalidate_jid_derived_cache_keys,
      invalidate_job_plot_cache_keys_for_jids,
      jids_for_host_spans,
      mark_jids_metrics_dirty,
    )

    if host_spans:
      found |= jids_for_host_spans(host_spans)
    if found:
      invalidate_jid_derived_cache_keys(found, ingest_fast=True)
      invalidate_job_plot_cache_keys_for_jids(found, ingest_fast=True)
      # Late rows for a finished job: update_metrics must recompute it.
      mark_jids_metrics_dirty(found)
  except Exception as exc:
    _log_once_per_key(
      _DIRTY_STAMP_LOG_STATE,
      "dirty_stamp",
      f"WARN: ingest dirty stamp failed jids={len(found)}"
      f" hosts={len(host_spans or ())} err={type(exc).__name__}: {exc}",
      interval_s=_DIRTY_STAMP_WARN_INTERVAL_S,
      log_fn=log_print,
    )


@contextmanager
def _held_ingest_write_phase(name: str) -> Iterator[None]:
  """
  Hold ``perf_counter`` for a write phase only when telemetry is enabled.

  Args:
    name (str): A key in ``INGEST_WRITE_PHASE_KEYS``.

  Yields:
    None

  Examples:
    >>> _reset_ingest_write_timing(enabled=False)
    >>> with _held_ingest_write_phase("db_execute_s"):
    ...   pass
  """
  if not _ingest_write_telem_on:
    yield
    return
  t0 = time.perf_counter()
  try:
    yield
  finally:
    _add_ingest_write_phase(name, time.perf_counter() - t0)


@contextmanager
def _held_ingest_write_timing() -> Iterator[None]:
  """
  Time the ORM write body into ``postgres_s``.

  Yields:
    Iterator[None]: Control while the ORM write body runs.

  Examples:
    >>> with _held_ingest_write_timing():
    ...   pass
  """
  hold_t0 = time.monotonic()
  try:
    yield
  finally:
    _add_ingest_postgres_s(time.monotonic() - hold_t0)


def _reset_ingest_db_connection_after_write_error() -> None:
  """
  Best-effort rollback + close so the next ORM call gets a fresh socket.

  Required after a failed or interrupted ``bulk_create`` before single-row
  fallback; otherwise psycopg raises ``another command is already in progress``.

  Returns:
    None

  Examples:
    >>> _reset_ingest_db_connection_after_write_error()  # doctest: +SKIP
  """
  with suppress(Exception):
    connections[DEFAULT_DB_ALIAS].rollback()
  with suppress(Exception):
    close_old_connections()


def _is_psycopg_connection_desync(exc: Any) -> Any:
  """
  True for wire-protocol errors that warrant connection reset (ingest write.

    path).

  Args:
    exc (Any): Exception instance being classified or logged.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _is_psycopg_connection_desync(None)  # doctest: +SKIP
  """
  if isinstance(exc, (InterfaceError, OperationalError)):
    return True
  msg = str(exc).lower()
  return "already in progress" in msg or "lost synchronization" in msg


def _apply_ingest_session_statement_timeout() -> None:
  """
  Raise this worker's Postgres ``statement_timeout`` to the ingest file budget.

  Default portal ``db_statement_timeout_ms`` (~120s) aborts multi-hour
  ``bulk_create`` on giant files. Ingest workers use the per-file timeout
  ceiling instead (P1-20).

  Returns:
    None

  Examples:
    >>> callable(_apply_ingest_session_statement_timeout)
    True
  """
  try:
    max_s = float(cfg.get_sync_ingest_per_file_timeout_max_s())
  except Exception:
    max_s = 86400.0
  ms = max(0, int(max_s * 1000.0))
  try:
    from django.db import connection

    with connection.cursor() as cursor:
      cursor.execute(f"SET statement_timeout = {ms}")
  except Exception:
    return


def _ingest_ok_from_host_write_path(
  *,
  individual_need_archival: bool | None,
) -> bool:
  """
  Map host-write fallback outcome onto the packed ingest ``ingest_ok`` flag.

  Bulk-create success leaves ``individual_need_archival`` unset (``None``) and
  is ingest-ok. The individual-insert path returns ``need_archival=False``
  when non-integrity errors occurred; that must not report ingest-ok.

  Args:
    individual_need_archival (bool | None): ``None`` when bulk host insert
      succeeded; otherwise the boolean from
      :func:`_insert_host_data_individually`.

  Returns:
    bool: True when host rows were written or skipped as duplicates only.

  Examples:
    >>> _ingest_ok_from_host_write_path(individual_need_archival=None)
    True
    >>> _ingest_ok_from_host_write_path(individual_need_archival=False)
    False
    >>> _ingest_ok_from_host_write_path(individual_need_archival=True)
    True
  """
  if individual_need_archival is None:
    return True
  return bool(individual_need_archival)


def _time_ingest_db_reconnect() -> None:
  """
  Time a closed Django connection's handshake as ``reconnect_s``.

  A live socket is left alone. Telemetry off skips the check. The connect
  that runs here is the one the next cursor would have performed.

  Returns:
    None

  Examples:
    >>> _reset_ingest_write_timing(enabled=False)
    >>> _time_ingest_db_reconnect()
  """
  if not _ingest_write_telem_on:
    return
  from django.db import connection

  if getattr(connection, "connection", None) is not None:
    return
  with _held_ingest_write_phase("reconnect_s"):
    connection.ensure_connection()


def _copy_frame_row_count(frame: Any) -> int:
  """
  Return row count for a dataframe or columnar host SoA Mapping.

  Args:
    frame (Any): Host/proc dataframe or ``Mapping`` of parallel lists.

  Returns:
    int: Number of rows (``0`` when empty/unknown).

  Examples:
    >>> _copy_frame_row_count({"time": [1.0]})
    1
  """
  from collections.abc import Mapping

  import pandas as pd

  if isinstance(frame, Mapping) and not isinstance(frame, pd.DataFrame):
    times = frame.get("time")
    return len(times) if times is not None else 0
  try:
    return len(frame)
  except TypeError:
    return 0


def _slice_copy_frame(frame: Any, offset: int, end: int) -> Any:
  """
  Slice a COPY batch from a dataframe (``iloc``) or columnar SoA Mapping.

  Args:
    frame (Any): Host/proc dataframe or column Mapping.
    offset (int): Inclusive start index.
    end (int): Exclusive end index.

  Returns:
    Any: Same kind of object as ``frame``, restricted to ``[offset:end)``.

  Examples:
    >>> _slice_copy_frame({"time": [1.0, 2.0]}, 1, 2)["time"]
    [2.0]
  """
  from collections.abc import Mapping

  import pandas as pd

  if isinstance(frame, Mapping) and not isinstance(frame, pd.DataFrame):
    return {
      key: list(vals[offset:end]) if hasattr(vals, "__getitem__") else vals
      for key, vals in frame.items()
    }
  return frame.iloc[offset:end]


def _copy_bytes_slices(payload: bytes, rows: int) -> Iterator[bytes]:
  """
  Split COPY text into line-aligned slices of at most ``rows`` rows.

  The DataFrame path writes ``_ingest_write_frame_slice_rows()`` rows per
  COPY + INSERT transaction. A whole Codon payload as one statement held
  table-extension / buffer locks for tens of seconds and stalled every other
  writer, so prebuilt COPY bytes are sliced the same way.

  Args:
    payload (bytes): UTF-8 COPY text, one row per ``\\n``-terminated line.
    rows (int): Maximum rows per slice (``>= 1``).

  Yields:
    bytes: Consecutive slices whose concatenation is ``payload``.

  Examples:
    >>> list(_copy_bytes_slices(b"a\\nb\\nc\\n", 2))
    [b'a\\nb\\n', b'c\\n']
  """
  rows = max(1, int(rows))
  start, end, n = 0, 0, len(payload)
  while start < n:
    for _ in range(rows):
      nl = payload.find(b"\n", end)
      if nl < 0:
        end = n
        break
      end = nl + 1
    yield payload[start:end]
    start = end


def _write_copy_frame_batches(
  frame: Any,
  insert_batch: Any,
) -> None:
  """
  COPY ``frame`` in ``iloc`` (or SoA list) slices.

  ``write_setup_s`` times each slice when telemetry is on. Byte encoding
  stays inside ``insert_batch`` under ``db_execute_s``. An empty frame
  does nothing.

  Args:
    frame (Any): Host or proc dataframe, or columnar host SoA Mapping
      (``time`` list length is the row count). ``len``/``iloc`` or Mapping
      list slices are required.
    insert_batch (Any): Callable that accepts one dataframe or SoA slice.

  Returns:
    None

  Examples:
    >>> _write_copy_frame_batches(
    ...   type("E", (), {"__len__": lambda self: 0})(),
    ...   lambda batch: None,
    ... )
  """
  step = _ingest_write_frame_slice_rows()
  total = _copy_frame_row_count(frame)
  offset = 0
  while offset < total:
    _note_ingest_write_progress()
    end = min(offset + step, total)
    if _ingest_write_telem_on:
      with _held_ingest_write_timing():
        with _held_ingest_write_phase("write_setup_s"):
          batch = _slice_copy_frame(frame, offset, end)
        offset = end
        if _copy_frame_row_count(batch) == 0:
          break
        with _held_ingest_write_phase("db_execute_s"):
          insert_batch(batch)
    else:
      batch = _slice_copy_frame(frame, offset, end)
      offset = end
      if _copy_frame_row_count(batch) == 0:
        break
      with _held_ingest_write_timing():
        insert_batch(batch)


def _write_stats_payload_to_db(
  stats_file: str,
  stats: Any,
  proc_stats: Any,
  need_archival: bool = True,
  *,
  copy_unique: bool = False,
  emit: str = "",
) -> Any:
  """
  Persist parsed payload into DB using fixed-size batches.

  Uniqueness is Postgres unique indexes plus ``ON CONFLICT`` /
  ``ignore_conflicts``.

  Args:
    stats_file (str): String for stats file.
    stats (Any): Stats passed to this helper.
    proc_stats (Any): Proc stats passed to this helper.
    need_archival (bool): Boolean flag for need archival.
    copy_unique (bool): Skip pre-COPY collapse for Codon-normalized SoA.
    emit (str): ``insert`` uses per-row INSERT. Empty writes COPY bytes
      when ``stats`` contains ``host_copy``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    CodonCopyFailed: When a prebuilt COPY body fails and the database
      is still reachable.
    Exception: Raised when ``_write_stats_payload_to_db`` hits a ``Exception``
    failure path.

  Examples:
    >>> _write_stats_payload_to_db(
    ...   "/a/1767225600", {"host_copy": b"", "proc_copy": b""}, {}
    ... )
    ('/a/1767225600', True, True)
    >>> _write_stats_payload_to_db(
    ...   "/a/1767225600",
    ...   {"host_copy": b"...", "proc_copy": b""},
    ...   {},
    ...   copy_unique=True,
    ... )  # doctest: +SKIP
    ('/a/1767225600', True, True)
  """
  update_worker_substage("db_write")
  if emit == "insert":
    from collections.abc import Mapping as _InsertMapping

    import pandas as _insert_pd

    if isinstance(stats, _InsertMapping) and not isinstance(
      stats, _insert_pd.DataFrame
    ):
      cols = coerce_host_stats_to_columnar(stats)
      stats = _insert_pd.DataFrame(
        cols if cols.get("time") else {},
      )
    if not isinstance(proc_stats, _insert_pd.DataFrame):
      proc_stats = _insert_pd.DataFrame(proc_stats or {})
    _time_ingest_db_reconnect()
    with _held_ingest_write_timing():
      _insert_proc_data_individually(proc_stats)
      individual_need = _insert_host_data_individually(stats)
    _invalidate_jid_caches(
      _jids_from_host_or_proc_payload(stats)
      | _jids_from_host_or_proc_payload(proc_stats)
    )
    return (
      stats_file,
      individual_need if individual_need is not None else need_archival,
      True,
    )
  if isinstance(stats, dict) and "host_copy" in stats:
    host_copy = stats.get("host_copy") or b""
    proc_copy = stats.get("proc_copy") or b""
    host_spans: dict[str, tuple[Any, Any]] = {}
    try:
      _time_ingest_db_reconnect()
      step = _ingest_write_frame_slice_rows()
      with _held_ingest_write_timing():
        for part in _copy_bytes_slices(host_copy, step):
          _note_ingest_write_progress()
          for host, span in (_write_host_copy_payload(part) or {}).items():
            _merge_host_span(host_spans, host, *span)
        for part in _copy_bytes_slices(proc_copy, step):
          _note_ingest_write_progress()
          _write_proc_copy_payload(part)
    except Exception as copy_exc:
      _reraise_if_ingest_control_flow(copy_exc)
      if is_database_unavailable_error(copy_exc):
        log_and_raise_database_unavailable(
          copy_exc,
          context="sync_timedb copy bytes",
        )
      raise CodonCopyFailed(str(copy_exc)) from copy_exc
    _invalidate_jid_caches(host_spans=host_spans)
    return stats_file, need_archival, True
  individual_need_archival = None
  copy_proc = use_copy_proc_insert()
  from collections.abc import Mapping as _Mapping

  import pandas as _pd

  # Codon-hit may pass columnar SoA; ORM baseline still needs a DataFrame.
  if (
    isinstance(stats, _Mapping)
    and not isinstance(stats, _pd.DataFrame)
    and not use_copy_host_insert()
  ):
    cols = coerce_host_stats_to_columnar(stats)
    stats = _pd.DataFrame(cols) if cols.get("time") else _pd.DataFrame()
  try:
    _time_ingest_db_reconnect()
    if copy_proc:
      _write_copy_frame_batches(
        proc_stats,
        lambda batch: bulk_insert_proc_rows(batch, copy_unique=copy_unique),
      )
    elif _ingest_write_telem_on:
      with _held_ingest_write_timing():
        with _held_ingest_write_phase("write_setup_s"):
          proc_it = proc_stats.itertuples(index=False)
      while True:
        _note_ingest_write_progress()
        with _held_ingest_write_timing():
          with _held_ingest_write_phase("batch_iter_s"):
            batch = list(
              itertools.islice(proc_it, _ingest_write_frame_slice_rows())
            )
          if not batch:
            break
          with _held_ingest_write_phase("orm_materialize_s"):
            proc_objs = [
              proc_data(**_proc_data_row_kwargs(row)) for row in batch
            ]
          _add_ingest_orm_rows(len(batch))
          with _held_ingest_write_phase("db_execute_s"):
            insert_proc_data_batch(proc_objs)
    else:
      proc_it = proc_stats.itertuples(index=False)
      while True:
        _note_ingest_write_progress()
        batch = list(
          itertools.islice(proc_it, _ingest_write_frame_slice_rows())
        )
        if not batch:
          break
        proc_objs = [proc_data(**_proc_data_row_kwargs(row)) for row in batch]
        with _held_ingest_write_timing():
          insert_proc_data_batch(proc_objs)
  except Exception as e:
    _reraise_if_ingest_control_flow(e)
    if is_database_unavailable_error(e):
      log_and_raise_database_unavailable(
        e, context="sync_timedb proc_data bulk_create"
      )
    if DEBUG:
      log_print(f"error in proc_data bulk_create: {e}\nFile {stats_file}")
    _reset_ingest_db_connection_after_write_error()
    with _held_ingest_write_timing():
      _insert_proc_data_individually(proc_stats)
  try:
    with warnings.catch_warnings():
      warnings.filterwarnings(
        "ignore",
        message=".*[Dd]iscarding nonzero nanoseconds.*",
        category=UserWarning,
      )
      copy_host = use_copy_host_insert()
      if copy_host:
        _write_copy_frame_batches(
          stats,
          lambda batch: bulk_insert_host_rows(batch, copy_unique=copy_unique),
        )
      elif _ingest_write_telem_on:
        with _held_ingest_write_timing():
          with _held_ingest_write_phase("write_setup_s"):
            stats_it = stats.itertuples(index=False)
        while True:
          _note_ingest_write_progress()
          with _held_ingest_write_timing():
            with _held_ingest_write_phase("batch_iter_s"):
              batch = list(
                itertools.islice(stats_it, _ingest_write_frame_slice_rows())
              )
            if not batch:
              break
            with _held_ingest_write_phase("orm_materialize_s"):
              host_objs = [
                host_data_instance_from_stats_row(row) for row in batch
              ]
            _add_ingest_orm_rows(len(batch))
            with _held_ingest_write_phase("db_execute_s"):
              insert_host_data_batch(host_objs)
      else:
        stats_it = stats.itertuples(index=False)
        while True:
          _note_ingest_write_progress()
          batch = list(
            itertools.islice(stats_it, _ingest_write_frame_slice_rows())
          )
          if not batch:
            break
          host_objs = [host_data_instance_from_stats_row(row) for row in batch]
          with _held_ingest_write_timing():
            insert_host_data_batch(host_objs)
  except Exception as e:
    _reraise_if_ingest_control_flow(e)
    if is_database_unavailable_error(e):
      log_and_raise_database_unavailable(
        e, context="sync_timedb host_data bulk_create"
      )
    if DEBUG:
      log_print("error in host_data bulk_create:", str(e))
    _reset_ingest_db_connection_after_write_error()
    with _held_ingest_write_timing():
      need_archival = _insert_host_data_individually(stats)
      individual_need_archival = need_archival

  with _held_parse_stage("jid_invalidate_s"):
    _invalidate_jid_caches(
      _jids_from_host_or_proc_payload(stats)
      | _jids_from_host_or_proc_payload(proc_stats)
    )
  if DEBUG:
    log_print("File successfully added to DB")
  return (
    stats_file,
    need_archival,
    _ingest_ok_from_host_write_path(
      individual_need_archival=individual_need_archival,
    ),
  )


_DB_COMPLETE_REASON_TO_SKIP = {
  "db_complete_head_tail": "head_tail",
  "db_complete_tail_window": "tail_window",
  "db_complete_full_scan": "full_scan",
}

_ARCHIVE_SKIP_FROM_OUTCOME = {
  "quarantine": "quarantine",
  "parse_fail": "parse_fail",
  "active_segment": "active_segment",
  "lookup_budget": "lookup_budget",
  "timeout": "timeout",
}


def _db_skip_token_from_complete_reason(reason: Any) -> Any:
  """
  Internal helper to handle db skip token from complete reason.

  Args:
    reason (Any): Reason passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _db_skip_token_from_complete_reason(None)  # doctest: +SKIP
  """
  if not reason:
    return "no"
  return _DB_COMPLETE_REASON_TO_SKIP.get(str(reason), "no")


def _ingest_outcome_meta(**kwargs: Any) -> Any:
  """
  Internal helper to ingest the outcome meta.

  Args:
    **kwargs (Any): Extra keyword arguments forwarded to the wrapped API; keys
    and value types match that callee's signature.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _ingest_outcome_meta()  # doctest: +SKIP
  """
  return {key: value for key, value in kwargs.items() if value is not None}


@dataclass
class IngestFileOutcome:
  """
  Packed per-file ingest outcome for logging and mark recording.

  Attributes:
    archive_skip: Archive skip token when archival was skipped.
    db_skip: DB-complete skip token (``no`` when not skipped).
    elapsed_s: Total wall seconds for the worker task.
    fail_reason: Failure / timeout stage token when present.
    ingest_ok: Whether the path finished ingest-ok.
    need_archival: Whether tar append is still needed.
    outcome: Outcome token (``ingested``, ``timeout``, …).
    parse_elapsed_s: Parse/load stage seconds when known.
    path: Stats file path.
    postgres_s: Sum of ORM write body seconds.
    proc_rows: Proc row count when known.
    stats_rows: Host stats row count when known.
    stats_rows_parsed: Parsed stats rows when known.
    timeout_s: Resolved per-file timeout budget (seconds) when known.
    parse_stage: Optional exhaustive parse-stage seconds when telemetry is on.
  """

  path: str
  elapsed_s: float
  ingest_ok: bool
  need_archival: bool
  outcome: str
  db_skip: str = "no"
  parse_elapsed_s: float | None = None
  postgres_s: float | None = None
  timeout_s: float | None = None
  stats_rows: int | None = None
  stats_rows_parsed: int | None = None
  proc_rows: int | None = None
  fail_reason: str | None = None
  archive_skip: str | None = None
  parse_stage: dict[str, float] | None = None


def _archive_skip_token_for_outcome(outcome: Any) -> Any:
  """
  Infer archive log token when meta omitted but archival was skipped.

  Args:
    outcome (Any): Outcome passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _archive_skip_token_for_outcome(None)  # doctest: +SKIP
  """
  if outcome.need_archival:
    return "yes"
  if outcome.archive_skip:
    return outcome.archive_skip
  mapped = _ARCHIVE_SKIP_FROM_OUTCOME.get(outcome.outcome)
  if mapped:
    return mapped
  if (
    outcome.outcome == "parse_fail"
    and outcome.fail_reason == "invalid_stats_path"
  ):
    return "invalid_stats_path"
  if outcome.ingest_ok and outcome.outcome == "ingested":
    return "db_write_error"
  return "not_needed"


def _need_archival_and_archive_skip_meta(stats_file: str) -> Any:
  """
  Tar-append decision for DB-complete ingest; returns meta fragment.

  Args:
    stats_file (str): String for stats file.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _need_archival_and_archive_skip_meta("x")  # doctest: +SKIP
  """
  if not should_archive:
    return False, {"archive_skip": "should_archive_false"}
  need_archival, skip_reason = raw_stats_path_tar_append_decision(
    stats_file,
    tgz_archive_dir,
  )
  meta = {}
  if not need_archival and skip_reason:
    meta["archive_skip"] = skip_reason
  return need_archival, meta


def _pack_ingest_worker_result(
  stats_file: str,
  need_archival: Any,
  ingest_ok: Any,
  elapsed_s: Any,
  outcome_meta: Any | None = None,
) -> Any:
  """
  Internal helper to handle pack ingest worker result.

  Args:
    stats_file (str): String for stats file.
    need_archival (Any): Need archival passed to this helper.
    ingest_ok (Any): Ingest ok passed to this helper.
    elapsed_s (Any): Elapsed s passed to this helper.
    outcome_meta (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _pack_ingest_worker_result("/a/1767225600", True, True, 1.5)
    ('/a/1767225600', True, True, 1.5, {})
    >>> _pack_ingest_worker_result(
    ...   "/a/1767225600", False, True, 2, {"db_skip": "head_tail"}
    ... )
    ('/a/1767225600', False, True, 2.0, {'db_skip': 'head_tail'})
  """
  meta = dict(outcome_meta or {})
  return (stats_file, need_archival, ingest_ok, float(elapsed_s), meta)


def _unpack_ingest_worker_result(result: Any) -> Any:
  """
  Internal helper to handle unpack ingest worker result.

  Args:
    result (Any): Result passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _unpack_ingest_worker_result(None)  # doctest: +SKIP
  """
  if not isinstance(result, (tuple, list)) or not result:
    return ("", False, False, 0.0, {})
  if len(result) >= 5:
    meta = result[4]
    return (
      result[0],
      result[1],
      result[2],
      float(result[3]),
      dict(meta) if isinstance(meta, dict) else {},
    )
  if len(result) >= 4:
    return result[0], result[1], result[2], float(result[3]), {}
  if len(result) >= 3:
    return result[0], result[1], result[2], 0.0, {}
  return result[0], result[1], True, 0.0, {}


def _unpack_parse_payload_result(result: Any) -> Any:
  """
  Internal helper to handle unpack parse payload result.

  Args:
    result (Any): Result passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _unpack_parse_payload_result(None)  # doctest: +SKIP
  """
  if not isinstance(result, (tuple, list)):
    return ("", None, False, False, 0.0, {})
  if len(result) >= 6:
    meta = result[5]
    return (
      result[0],
      result[1],
      result[2],
      result[3],
      float(result[4]),
      dict(meta) if isinstance(meta, dict) else {},
    )
  if len(result) >= 5:
    return result[0], result[1], result[2], result[3], float(result[4]), {}
  return ("", None, False, False, 0.0, {})


def _ingest_file_outcome_from_worker(
  stats_file: str,
  need_archival: Any,
  ingest_ok: Any,
  elapsed_s: Any,
  outcome_meta: Any,
) -> Any:
  """
  Internal helper to ingest the file outcome from worker.

  Args:
    stats_file (str): String for stats file.
    need_archival (Any): Need archival passed to this helper.
    ingest_ok (Any): Ingest ok passed to this helper.
    elapsed_s (Any): Elapsed s passed to this helper.
    outcome_meta (Any): Outcome meta passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> o = _ingest_file_outcome_from_worker(
    ...   "/a/1767225600", True, True, 1.5, {"stats_rows": 10}
    ... )
    >>> o.outcome, o.db_skip, o.elapsed_s, o.stats_rows
    ('ingested', 'no', 1.5, 10)
    >>> _ingest_file_outcome_from_worker(
    ...   "/a/1767225600", False, False, 0.2, None
    ... ).outcome
    'parse_fail'
  """
  meta = dict(outcome_meta or {})
  outcome = str(meta.get("outcome") or "")
  if not outcome:
    if ingest_ok:
      outcome = "ingested" if meta.get("stats_rows") else "db_skip"
    else:
      outcome = "parse_fail"
  db_skip = str(meta.get("db_skip") or "no")
  timeout_s = meta.get("timeout_s")
  stage = {
    key: float(meta[key])
    for key in INGEST_OUTCOME_TELEMETRY_KEYS
    if meta.get(key) is not None
  }
  return IngestFileOutcome(
    path=str(stats_file or ""),
    elapsed_s=float(elapsed_s),
    ingest_ok=bool(ingest_ok),
    need_archival=bool(need_archival),
    outcome=outcome,
    db_skip=db_skip,
    parse_elapsed_s=meta.get("parse_elapsed_s"),
    postgres_s=meta.get("postgres_s"),
    timeout_s=(float(timeout_s) if timeout_s is not None else None),
    stats_rows=meta.get("stats_rows"),
    stats_rows_parsed=meta.get("stats_rows_parsed"),
    proc_rows=meta.get("proc_rows"),
    fail_reason=meta.get("fail_reason"),
    archive_skip=meta.get("archive_skip"),
    parse_stage=stage or None,
  )


def _resolve_outcome_timeout_s(outcome: Any) -> float:
  """
  Resolve the per-file timeout budget for an outcome log line.

  Prefers ``outcome.timeout_s``; wall budgets are deleted so missing values
  become ``0.0`` on the log line.

  Args:
    outcome (Any): ``IngestFileOutcome`` (or duck-typed) instance.

  Returns:
    float: Timeout budget in seconds (``0.0`` when disabled/unknown).

  Examples:
    >>> class _O:
    ...   timeout_s = 3600.0
    ...   path = "/x"
    >>> _resolve_outcome_timeout_s(_O())
    3600.0
  """
  if getattr(outcome, "timeout_s", None) is not None:
    return float(outcome.timeout_s)
  return 0.0


def _log_ingest_file_outcome(
  outcome: Any,
  *,
  remaining: Any | None = None,
  supplement: bool = False,
) -> None:
  """
  Log one end-of-file ingest outcome line (SOP size/budget/timing).

  Args:
    outcome (Any): ``IngestFileOutcome`` for this path.
    remaining (Any | None): Optional remaining-file counter.
    supplement (bool): When True, append ``supplement=yes``.

  Returns:
    None

  Examples:
    >>> _log_ingest_file_outcome(None, None, True)  # doctest: +SKIP
  """
  timeout_s = _resolve_outcome_timeout_s(outcome)
  parts = [
    f"ingest file path={outcome.path}",
    f"outcome={outcome.outcome}",
    f"elapsed_s={float(outcome.elapsed_s):.1f}",
    f"timeout_s={float(timeout_s):.1f}",
    f"ingest_ok={'yes' if outcome.ingest_ok else 'no'}",
    f"archive={_archive_skip_token_for_outcome(outcome)}",
    "db_skip=%s" % (outcome.db_skip or "no"),
    f"size_bytes={stats_file_size_bytes(outcome.path)}",
  ]
  if outcome.parse_elapsed_s is not None:
    parts.append(f"parse_elapsed_s={float(outcome.parse_elapsed_s):.1f}")
  if outcome.postgres_s is not None:
    parts.append(f"postgres_s={float(outcome.postgres_s):.1f}")
  if outcome.parse_stage:
    for key in INGEST_OUTCOME_TELEMETRY_KEYS:
      if key not in outcome.parse_stage:
        continue
      value = float(outcome.parse_stage[key])
      if key == "orm_rows" or key in WAIT_COUNT_KEYS:
        parts.append(f"{key}={int(value)}")
      else:
        parts.append(f"{key}={value:.1f}")
  if outcome.stats_rows is not None:
    parts.append(f"stats_rows={int(outcome.stats_rows)}")
  if outcome.stats_rows_parsed is not None:
    parts.append(f"stats_rows_parsed={int(outcome.stats_rows_parsed)}")
  if outcome.proc_rows is not None:
    parts.append(f"proc_rows={int(outcome.proc_rows)}")
  parts.append(f"host_insert_arm={host_insert_arm()}")
  parts.append(f"proc_insert_arm={proc_insert_arm()}")
  if outcome.fail_reason:
    parts.append(f"fail_reason={outcome.fail_reason}")
  if remaining is not None:
    parts.append(f"remaining={max(0, int(remaining))}")
  if supplement:
    parts.append("supplement=yes")
  remaining_pair = _sealed_archive_ingest_remaining_pair()
  if remaining_pair is not None:
    sealed_remaining, sealed_total = remaining_pair
    parts.append(f"sealed_remaining={sealed_remaining}/{sealed_total}")
  log_print(" ".join(parts), flush=True)


def _log_ingest_outcome_from_packed_result(
  result: Any,
  *,
  remaining: Any | None = None,
  supplement: bool = False,
) -> None:
  """
  Log ``ingest file`` outcome from a packed worker result (no mark side effects).

  Args:
    result (Any): Packed ingest tuple from ``add_stats_file_to_db``.
    remaining (Any | None): Optional remaining-file counter.
    supplement (bool): When True, append ``supplement=yes``.

  Returns:
    None

  Examples:
    >>> _log_ingest_outcome_from_packed_result(
    ...   ("", False, True, 0.0, {"outcome": "ingested"}),
    ... )  # doctest: +SKIP
  """
  stats_file, need_archival, ingest_ok, elapsed_s, outcome_meta = (
    _unpack_ingest_worker_result(result)
  )
  outcome = _ingest_file_outcome_from_worker(
    stats_file,
    need_archival,
    ingest_ok,
    elapsed_s,
    outcome_meta,
  )
  _log_ingest_file_outcome(
    outcome,
    remaining=remaining,
    supplement=supplement,
  )


def _record_ingest_marks_from_worker_result(
  result: Any,
  *,
  log_fn: Any = log_print,
) -> None:
  """
  Persist file-complete and zero-host ingest marks from a packed worker result.

  Called from the spawn ingest worker, ``--jid``, and the orchestrator drain
  before ACK so reconstruct complete predicates can skip the path. Pass
  ``log_fn=None`` from the coordinator drain to avoid a second INFO line when
  the worker already logged the mark.

  Args:
    result (Any): Packed ingest tuple from ``add_stats_file_to_db``.
    log_fn (Any): Logger for mark INFO lines; ``None`` suppresses INFO.

  Returns:
    None

  Examples:
    >>> _record_ingest_marks_from_worker_result(
    ...   ("", False, False, 0.0, {}),
    ... ) is None
    True
  """
  stats_file, need_archival, ingest_ok, elapsed_s, outcome_meta = (
    _unpack_ingest_worker_result(result)
  )
  # An idle ``current`` the node resumed during the ingest is live again: the
  # ingest may have read only a prefix, and a mark fingerprinted now would
  # claim the grown file is in the DB. It is re-ingested once it closes.
  if stats_file_is_active_segment(stats_file):
    return
  outcome = _ingest_file_outcome_from_worker(
    stats_file,
    need_archival,
    ingest_ok,
    elapsed_s,
    outcome_meta,
  )
  from hpcperfstats.dbload.lib.sync_timedb_zero_host_ingest_mark import (
    maybe_record_zero_host_ingest_mark_from_outcome,
  )

  maybe_record_zero_host_ingest_mark_from_outcome(
    stats_file,
    ingest_ok=outcome.ingest_ok,
    outcome=outcome.outcome,
    stats_rows=outcome.stats_rows,
    log_fn=log_fn,
  )
  from hpcperfstats.dbload.lib.sync_timedb_file_complete_ingest_mark import (
    maybe_record_file_complete_ingest_mark_from_outcome,
  )

  maybe_record_file_complete_ingest_mark_from_outcome(
    stats_file,
    ingest_ok=outcome.ingest_ok,
    outcome=outcome.outcome,
    db_skip=outcome.db_skip,
    log_fn=log_fn,
  )


def _quarantine_failed_ingest_parse(
  stats_file: str,
  error_detail: Any | None = None,
) -> Any:
  """
  Move permanently unparseable closed raw into DLO; return True when handled.

  Args:
    stats_file (str): String for stats file.
    error_detail (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _quarantine_failed_ingest_parse("x", None)  # doctest: +SKIP
  """
  archive_dir = cfg.get_archive_dir_path()
  if not archive_dir:
    return False
  return quarantine_ingest_failed_raw_path(
    stats_file,
    archive_dir,
    INGEST_PARSE_FAILED_QUARANTINE_REASON,
    error_detail=error_detail,
  )


def _parse_failure_after_quarantine(
  stats_file: str,
  parse_elapsed: Any,
  error_detail: Any | None = None,
) -> Any:
  """
  Quarantine on permanent parse failure; ingest_ok=True when DLO move succeeds.

  Args:
    stats_file (str): String for stats file.
    parse_elapsed (Any): Parse elapsed passed to this helper.
    error_detail (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _parse_failure_after_quarantine("x", None, None)  # doctest: +SKIP
  """
  if _quarantine_failed_ingest_parse(stats_file, error_detail=error_detail):
    meta = _ingest_outcome_meta(
      outcome="quarantine",
      fail_reason=error_detail,
      archive_skip="quarantine",
    )
    return (stats_file, None, False, True, parse_elapsed, meta)
  meta = _ingest_outcome_meta(
    outcome="parse_fail",
    fail_reason=error_detail,
    archive_skip="parse_fail",
  )
  return (stats_file, None, False, False, parse_elapsed, meta)


def _reraise_if_ingest_control_flow(exc: Any) -> None:
  """
  Do not swallow timeout / lookup-budget control flow into DLO quarantine.

  Bare ``except Exception`` around parse helpers previously converted
  ``IngestPerFileTimeoutError`` into ``outcome=quarantine`` /
  ``reason=ingest_parse_failed``, permanently dead-lettering paths that must
  remain on disk for retry (``ingest_ok=False``, ``outcome=timeout``).

  Args:
    exc (Any): Exception instance being classified or logged.

  Returns:
    None

  Raises:
    exc: Raised when ``_reraise_if_ingest_control_flow`` hits a ``exc``
    failure path.

  Examples:
    >>> _reraise_if_ingest_control_flow(None)  # doctest: +SKIP
  """
  if isinstance(
    exc,
    (IngestPerFileTimeoutError, IngestArchiveLookupBudgetExceededError),
  ):
    raise exc
  return


def _parse_stats_file_payload(
  stats_file: str,
  stats_file_contents: Any | None = None,
  *,
  use_ingest_timer: bool = True,
) -> Any:
  """
  Parse stats file into payload for deferred DB writer stage.

  Returns (stats_file, payload, need_archival, ingest_ok, parse_elapsed_s).

  Args:
    stats_file (str): String for stats file.
    stats_file_contents (Any | None): One of ``Any``, ``None``.
    use_ingest_timer (bool): Whether to enable use ingest timer.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _parse_stats_file_payload("x", None, True)  # doctest: +SKIP
  """
  impl = lambda: _parse_stats_file_payload_impl(
    stats_file,
    stats_file_contents=stats_file_contents,
  )
  if not use_ingest_timer:
    try:
      return impl()
    except IngestArchiveLookupBudgetExceededError as exc:
      _log_ingest_archive_lookup_budget_exceeded(exc)
      return (
        stats_file,
        None,
        False,
        False,
        0.0,
        _ingest_outcome_meta(
          outcome="lookup_budget", archive_skip="lookup_budget"
        ),
      )
  try:
    return _run_ingest_timed(
      stats_file,
      "parse",
      impl,
    )
  except IngestPerFileTimeoutError as exc:
    _log_ingest_per_file_timeout(exc)
    return (
      stats_file,
      None,
      False,
      False,
      exc.elapsed_s,
      _ingest_outcome_meta(
        outcome="timeout",
        fail_reason=exc.stage,
        archive_skip="timeout",
      ),
    )
  except IngestArchiveLookupBudgetExceededError as exc:
    _log_ingest_archive_lookup_budget_exceeded(exc)
    return (
      stats_file,
      None,
      False,
      False,
      0.0,
      _ingest_outcome_meta(
        outcome="lookup_budget", archive_skip="lookup_budget"
      ),
    )


def _duplicate_window_start_index(
  stats_file: str,
  *,
  host: Any,
  timestamp_utc: Any,
  lines: Any | None = None,
) -> Any:
  """
  Return (start_idx, need_archival) for duplicate detection.

  Args:
    stats_file (str): String for stats file.
    host (Any): Host passed to this helper.
    timestamp_utc (Any): Timestamp utc passed to this helper.
    lines (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _duplicate_window_start_index("x", None, None, None)  # doctest: +SKIP
  """
  ts_low = timestamp_utc - timedelta(hours=48)
  ts_high = timestamp_utc + timedelta(hours=72)
  itimes_set = _host_recent_timestamps_cached(host, ts_low, ts_high)
  timestamp_present = None
  if itimes_set is _HOST_ITIMES_SET_OVERFLOW:
    itimes_set = None
    overflow_logged = {"done": False}
    probe_count = {"n": 0}
    max_overflow_probes = (
      cfg.get_sync_host_itimes_cache_max_timestamps_per_entry()
    )

    def _timestamp_present_with_budget(unix_second: Any) -> Any:
      """
      Internal helper to handle timestamp present with budget.

      Args:
        unix_second (Any): Unix second passed to this helper.

      Returns:
        Any: Value produced by this call (type depends on inputs).

      Raises:
        IngestArchiveLookupBudgetExceededError: Raised when
        ``_timestamp_present_with_budget`` hits a
        ``IngestArchiveLookupBudgetExceededError`` failure path.

      Examples:
        >>> _timestamp_present_with_budget(None)  # doctest: +SKIP
      """
      probe_count["n"] += 1
      if probe_count["n"] == 1 and not overflow_logged["done"]:
        log_print(
          f"WARN: duplicate scan itimes_set overflow path={stats_file} host={host}",
          flush=True,
        )
        overflow_logged["done"] = True
      if probe_count["n"] > max_overflow_probes:
        raise IngestArchiveLookupBudgetExceededError(
          f"itimes overflow DB probe budget exceeded path={stats_file} probes={probe_count['n']}",
        )
      update_worker_substage("itimes_overflow_db")
      return _host_timestamp_second_present_in_db(host, unix_second)

    timestamp_present = _timestamp_present_with_budget
  if lines is not None:
    return find_processing_start_index(
      lines,
      itimes_set,
      timestamp_present=timestamp_present,
    )
  return find_processing_start_index_streaming(
    stats_file,
    itimes_set,
    timestamp_present=timestamp_present,
  )


def _resolve_streaming_ingest_start(
  stats_file: str,
  parse_elapsed_fn: Any,
  lines: Any | None = None,
) -> Any:
  """
  Duplicate scan for streaming-eligible segments.

  Returns ``(True, early_return)`` when parse can be skipped (including failures
  encoded as a 5-tuple), or ``(False, (start_line_idx, need_archival))`` when
  parsing should proceed.

  Args:
    stats_file (str): String for stats file.
    parse_elapsed_fn (Any): Callable invoked by this helper.
    lines (Any | None): In-memory stats lines. When set, first/last
      timestamp helpers use the list instead of streaming the file.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _resolve_streaming_ingest_start("x", None)  # doctest: +SKIP
  """
  with _held_parse_stage("start_s"):
    return _resolve_streaming_ingest_start_impl(
      stats_file,
      parse_elapsed_fn,
      lines=lines,
    )


def _resolve_streaming_ingest_start_impl(
  stats_file: str,
  parse_elapsed_fn: Any,
  lines: Any | None = None,
) -> Any:
  """
  Implementation for :func:`_resolve_streaming_ingest_start`.

  Args:
    stats_file (str): String for stats file.
    parse_elapsed_fn (Any): Callable invoked by this helper.
    lines (Any | None): Optional in-memory lines.

  Returns:
    Any: Same return contract as ``_resolve_streaming_ingest_start``.

  Examples:
    >>> _resolve_streaming_ingest_start_impl("x", None)  # doctest: +SKIP
  """
  update_worker_substage("parse:start_resolve")
  if lines is not None:
    t, _jid, host = parse_first_timestamp_line(lines)
  else:
    t, _jid, host = parse_first_timestamp_line_streaming(stats_file)
  if t is None:
    return (
      True,
      _parse_failure_after_quarantine(
        stats_file,
        parse_elapsed_fn(),
        error_detail="initial_timestamp_not_found",
      ),
    )
  if not host:
    return (
      True,
      _parse_failure_after_quarantine(
        stats_file,
        parse_elapsed_fn(),
        error_detail="initial_host_not_found",
      ),
    )
  host = str(host).strip()
  timestamp_utc = datetime.fromtimestamp(int(float(t)), tz=UTC)
  head_present = head_timestamp_present_in_db(host, timestamp_utc)
  if not head_present:
    return False, (0, True)
  db_complete_reason = None
  fast = _try_db_complete_head_tail_fast_path(
    stats_file,
    host,
    timestamp_utc,
    lines=lines,
  )
  if fast is not None:
    start_idx, need_archival = fast
    db_complete_reason = "db_complete_head_tail"
  else:
    tail_fast = _try_db_complete_tail_window_fast_path(
      stats_file,
      host,
      timestamp_utc,
    )
    if tail_fast is not None:
      start_idx, need_archival = tail_fast
      db_complete_reason = "db_complete_tail_window"
    else:
      start_idx, need_archival = _duplicate_window_start_index(
        stats_file,
        host=host,
        timestamp_utc=timestamp_utc,
        lines=lines,
      )
      if start_idx == -1:
        db_complete_reason = "db_complete_full_scan"
  if start_idx == -1:
    # Every row is in the DB already; stamp their jobs anyway as a safety
    # net for live rows that listend dropped and this file now covers.
    spans = {host: (timestamp_utc, timestamp_utc)}
    with suppress(OSError):
      tail_host, tail_utc = read_stats_file_tail_identity(stats_file)
      if tail_host:
        _merge_host_span(spans, tail_host, tail_utc, tail_utc)
    _invalidate_jid_caches(host_spans=spans)
    need_archival, archive_skip_meta = _need_archival_and_archive_skip_meta(
      stats_file
    )
    parse_elapsed = parse_elapsed_fn()
    meta = _ingest_outcome_meta(
      outcome="db_skip",
      db_skip=_db_skip_token_from_complete_reason(
        db_complete_reason or "db_complete_full_scan",
      ),
      parse_elapsed_s=parse_elapsed,
      **archive_skip_meta,
    )
    return True, (stats_file, None, need_archival, True, parse_elapsed, meta)
  return False, (int(start_idx), need_archival)


def _parse_stats_file_payload_impl_streaming(stats_file: str) -> Any:
  """
  Bounded-memory parse path for segments larger than.

    ``sync_ingest_max_file_read_bytes``.

  Args:
    stats_file (str): String for stats file.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _parse_stats_file_payload_impl_streaming("x")  # doctest: +SKIP
  """
  parse_t0 = time.time()

  def _parse_elapsed() -> Any:
    """
    Internal helper to parse the elapsed.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _parse_elapsed()  # doctest: +SKIP
    """
    return time.time() - parse_t0

  with _sync_worker_db_task():
    try:
      done, result = _resolve_streaming_ingest_start(stats_file, _parse_elapsed)
      if done:
        return result
      start_line_idx, need_archival = result
      carry = DeltaCarryState()
      stats_parts: list = []
      proc_parts: list = []
      parsed_n = 0

      def _on_parse_chunk(stats_payload: Any, proc_payload: Any) -> None:
        """
        Collapse one flushed sample batch without holding raw event dicts.

        Args:
          stats_payload (Any): Columnar hardware stats or empty payload.
          proc_payload (Any): Parsed host_proc row dicts.

        Returns:
          None

        Examples:
          >>> callable(_on_parse_chunk)
          True
        """
        nonlocal parsed_n
        with _held_parse_stage("chunk_setup_s"):
          parsed_n += stats_payload_row_count(stats_payload)
          update_worker_substage("parse:dataframes")
        stats_chunk, proc_chunk = build_stats_dataframes(
          stats_payload,
          proc_payload,
        )
        if stats_chunk.empty and proc_chunk.empty:
          return
        update_worker_substage("parse:deltas_arc")
        if not stats_chunk.empty:
          if getattr(carry, "codon_finished_chunk", False):
            # Codon already returned delta/arc for this chunk (bridge
            # updated carry.raw/arc); do not re-run the CPython delta/arc
            # path on top of an already-finished frame.
            carry.codon_finished_chunk = False
          else:
            stats_chunk = compute_deltas_and_arc_chunk(stats_chunk, carry=carry)
          stats_parts.append(stats_chunk)
        if not proc_chunk.empty:
          proc_parts.append(proc_chunk)

      try:
        update_worker_substage("parse:accumulate")
        parse_stats_file_streaming_incremental(
          stats_file,
          start_line_idx=start_line_idx,
          parse_start_idx=0,
          flush_max_bytes=_ingest_parse_flush_max_bytes(),
          on_chunk=_on_parse_chunk,
          exclude_types_list=exclude_types,
          delta_carry=carry,
        )
      except Exception as e:
        _reraise_if_ingest_control_flow(e)
        return _parse_failure_after_quarantine(
          stats_file,
          _parse_elapsed(),
          error_detail=str(e),
        )
      from pandas import concat as _pd_concat

      empty_stats, empty_proc = build_stats_dataframes([], [])
      with _held_parse_stage("concat_s"):
        stats = (
          _pd_concat(stats_parts, ignore_index=True)
          if stats_parts
          else empty_stats
        )
        proc_stats = (
          _pd_concat(proc_parts, ignore_index=True)
          if proc_parts
          else empty_proc
        )
      # Quarantine only a file with no lines: host lines that collapse to no
      # rows still ingest (zero-host marked downstream).
      if parsed_n == 0 and proc_stats.empty:
        if DEBUG:
          log_print(f"Unable to process stats file {stats_file}")
        return _parse_failure_after_quarantine(
          stats_file,
          _parse_elapsed(),
          error_detail="empty stats and proc_stats",
        )
      parse_elapsed = _parse_elapsed()
      meta = _ingest_outcome_meta(
        outcome="ingested",
        parse_elapsed_s=parse_elapsed,
        stats_rows=len(stats),
        stats_rows_parsed=parsed_n,
        proc_rows=len(proc_stats),
      )
      meta = _merge_ingest_write_timing_into_meta(meta)
      return (
        stats_file,
        (stats, proc_stats),
        need_archival,
        True,
        parse_elapsed,
        meta,
      )
    except FileNotFoundError:
      load_err = "stats_file_disappeared"
      return _parse_failure_after_quarantine(
        stats_file,
        _parse_elapsed(),
        error_detail=load_err,
      )


_ingest_codon_slot_lock = threading.Lock()
_ingest_codon_slot_next = 0


def _ensure_ingest_codon_sticky_slot() -> None:
  """
  Bind this ingest thread to a fixed Codon Popen worker index (once).

  Returns:
    None

  Examples:
    >>> _ensure_ingest_codon_sticky_slot()  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_codon_bridge import (
    bind_codon_worker_slot,
    codon_context_pool_size,
    codon_sticky_worker_slot,
  )

  if codon_sticky_worker_slot() is not None:
    return
  global _ingest_codon_slot_next
  with _ingest_codon_slot_lock:
    idx = _ingest_codon_slot_next % max(1, codon_context_pool_size())
    _ingest_codon_slot_next += 1
  bind_codon_worker_slot(idx)


def _add_stats_file_to_db_streaming_incremental(
  stats_file: str,
  t0: Any,
) -> Any:
  """
  Parse one chunk, write it, then parse the next chunk.

  Carry stays on the parser thread. The file is archive-ready only after
  every chunk write on that thread succeeds.

  Args:
    stats_file (str): String for stats file.
    t0 (Any): T0 passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Write-stage, shutdown, DB and code faults during the parse or
      write drain are re-raised for the coordinator to retry (DE-2/DE-19),
      never quarantined.

  Examples:
    >>> import time
    >>> _add_stats_file_to_db_streaming_incremental(
    ...   "/hpcperfstats/archive/c401-001.example.com/1767225600",
    ...   time.time(),
    ... )  # doctest: +SKIP
  """
  _ensure_ingest_codon_sticky_slot()
  parse_t0 = time.time()
  carry = DeltaCarryState()
  codon_write_outstanding: list[Any] = []
  total_stats_rows = 0
  total_stats_rows_parsed = 0
  total_proc_rows = 0
  need_archival = True
  ingest_ok = True
  flush_max_bytes = _ingest_parse_flush_max_bytes()

  def _parse_elapsed() -> Any:
    """
    Internal helper to parse the elapsed.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _parse_elapsed()  # doctest: +SKIP
    """
    return time.time() - parse_t0

  def _on_chunk(stats_list: Any, proc_stats_list: Any) -> None:
    """
    Build one chunk and enqueue it on the write stage (depth-1 wait).

    Codon-finished host/proc payloads stay columnar SoA (no DataFrames).

    Args:
      stats_list (Any): Stats list passed to this helper.
      proc_stats_list (Any): Proc stats list passed to this helper.

    Returns:
      None

    Examples:
      >>> _on_chunk(None, None)  # doctest: +SKIP
    """
    nonlocal need_archival, ingest_ok, total_stats_rows
    nonlocal total_stats_rows_parsed, total_proc_rows
    if isinstance(stats_list, dict) and "host_copy" in stats_list:
      host_b = stats_list.get("host_copy") or b""
      proc_b = stats_list.get("proc_copy") or b""
      host_rows = host_b.count(b"\n")
      # RC-0: the kernel's pre-collapse host count. Only frames that lack it
      # (host fakes, a pre-PROTO_VER-5 sender) fall back to the post-collapse
      # COPY rows, which cannot see host lines dropped inside Codon.
      parsed_rows = stats_list.get("parsed_host_rows")
      parsed_rows = host_rows if parsed_rows is None else int(parsed_rows)
      if not host_b and not proc_b:
        total_stats_rows_parsed += parsed_rows
        return
      try:
        _unused, archival, chunk_ok = _submit_stats_payload_write(
          stats_file,
          stats_list,
          {},
          need_archival=need_archival,
          copy_unique=True,
          pipeline_depth=_CODON_WRITE_PIPELINE_DEPTH,
          outstanding=codon_write_outstanding,
        )
        del _unused
      finally:
        with _held_parse_stage("heap_release_s"):
          _release_ingest_worker_heap()
      need_archival = archival
      if not chunk_ok:
        ingest_ok = False
        return
      total_stats_rows += host_rows
      total_stats_rows_parsed += parsed_rows
      total_proc_rows += proc_b.count(b"\n")
      return
    with _held_parse_stage("chunk_setup_s"):
      parsed_stats_n = stats_payload_row_count(stats_list)
      update_worker_substage("parse:dataframes")
    codon_hit = bool(getattr(carry, "codon_finished_chunk", False))
    copy_unique = bool(getattr(carry, "codon_copy_unique", False))
    if codon_hit:
      carry.codon_finished_chunk = False
      carry.codon_copy_unique = False
      # RC-0: Codon columns are post-collapse; count the kernel's parsed rows.
      kernel_parsed = getattr(carry, "codon_parsed_host_rows", None)
      carry.codon_parsed_host_rows = None
      if kernel_parsed is not None:
        parsed_stats_n = int(kernel_parsed)
      stats_chunk = coerce_host_stats_to_columnar(stats_list)
      if isinstance(proc_stats_list, dict):
        proc_chunk = proc_stats_list
      else:
        _empty_host, proc_chunk = build_stats_dataframes([], proc_stats_list)
        del _empty_host
    else:
      stats_chunk, proc_chunk = build_stats_dataframes(
        stats_list, proc_stats_list
      )
    del stats_list
    del proc_stats_list
    host_empty = (
      stats_payload_row_count(stats_chunk) == 0
      if codon_hit
      else bool(getattr(stats_chunk, "empty", True))
    )
    proc_empty = (
      stats_payload_row_count(proc_chunk) == 0
      if isinstance(proc_chunk, dict)
      else bool(getattr(proc_chunk, "empty", True))
    )
    if host_empty and proc_empty:
      total_stats_rows_parsed += parsed_stats_n
      del stats_chunk
      del proc_chunk
      return
    update_worker_substage("parse:deltas_arc")
    if not codon_hit:
      stats_chunk = compute_deltas_and_arc_chunk(stats_chunk, carry=carry)
    chunk_stats_rows = (
      stats_payload_row_count(stats_chunk) if codon_hit else len(stats_chunk)
    )
    chunk_proc_rows = (
      stats_payload_row_count(proc_chunk)
      if isinstance(proc_chunk, dict)
      else len(proc_chunk)
    )
    if parsed_stats_n > 0 and chunk_stats_rows == 0:
      log_print(
        f"WARN: sync_timedb: nonempty stats frame collapsed to empty delta/arc path={stats_file} parsed_rows={parsed_stats_n}",
        flush=True,
      )
    if not ingest_ok:
      del stats_chunk
      del proc_chunk
      return
    try:
      _stats_file_local, archival, chunk_ok = _submit_stats_payload_write(
        stats_file,
        stats_chunk,
        proc_chunk,
        need_archival=need_archival,
        copy_unique=copy_unique,
        pipeline_depth=(_CODON_WRITE_PIPELINE_DEPTH if codon_hit else 0),
        outstanding=codon_write_outstanding if codon_hit else None,
      )
    finally:
      del stats_chunk
      del proc_chunk
      with _held_parse_stage("heap_release_s"):
        _release_ingest_worker_heap()
    del _stats_file_local
    need_archival = archival
    if not chunk_ok:
      ingest_ok = False
      return
    total_stats_rows += chunk_stats_rows
    total_stats_rows_parsed += parsed_stats_n
    total_proc_rows += chunk_proc_rows

  _pack_quarantine = lambda failure: (
    lambda unpacked: _pack_ingest_worker_result(
      unpacked[0],
      unpacked[2],
      unpacked[3],
      time.time() - t0,
      unpacked[5],
    )
  )(_unpack_parse_payload_result(failure))

  with _sync_worker_db_task():
    try:
      done, result = _resolve_streaming_ingest_start(stats_file, _parse_elapsed)
      if done:
        (
          _stats_file,
          _payload,
          need_archival,
          early_ok,
          _early_parse_elapsed,
          outcome_meta,
        ) = _unpack_parse_payload_result(result)
        elapsed_total = time.time() - t0
        if not early_ok:
          return _pack_ingest_worker_result(
            _stats_file,
            need_archival,
            False,
            elapsed_total,
            outcome_meta,
          )
        if _payload is None:
          return _pack_ingest_worker_result(
            _stats_file,
            need_archival,
            True,
            elapsed_total,
            outcome_meta,
          )
      else:
        start_line_idx, need_archival = result
        try:
          update_worker_substage("parse:accumulate")
          # Feed the prefix (parse_start_idx) so schema registers; do not
          # physically skip lines (RC-0).
          parse_stats_file_streaming_incremental(
            stats_file,
            start_line_idx=0,
            parse_start_idx=start_line_idx,
            flush_max_bytes=flush_max_bytes,
            on_chunk=_on_chunk,
            exclude_types_list=exclude_types,
            delta_carry=carry,
          )
          if codon_write_outstanding:
            archival_d, ok_d = _drain_ingest_write_pipeline(
              codon_write_outstanding
            )
            need_archival = archival_d
            if not ok_d:
              ingest_ok = False
        except Exception as e:
          _reraise_if_ingest_control_flow(e)
          # DE-2/DE-19: the streaming parser raises nothing for bad *input*
          # (empty / no-timestamp files are handled as values above and
          # below), so an exception here is a write-stage, shutdown, DB or
          # code fault. Re-raise for the coordinator to retry (environment
          # cooldown or attempts) instead of quarantining an intact file.
          raise
        if (
          ingest_ok
          and total_stats_rows_parsed == 0
          and total_stats_rows == 0
          and total_proc_rows == 0
        ):
          if DEBUG:
            log_print(f"Unable to process stats file {stats_file}")
          return _pack_quarantine(
            _parse_failure_after_quarantine(
              stats_file,
              _parse_elapsed(),
              error_detail="empty stats and proc_stats",
            ),
          )
      elapsed = time.time() - t0
      meta = _ingest_outcome_meta(
        # DE-22: a failed chunk write is not "ingested" (that pair was the
        # ``ingested`` + ``ingest_ok=False`` dead letters on hpcperfstats04).
        outcome="ingested" if ingest_ok else "write_failed",
        parse_elapsed_s=_parse_elapsed(),
        stats_rows=total_stats_rows,
        stats_rows_parsed=total_stats_rows_parsed,
        proc_rows=total_proc_rows,
      )
      return _pack_ingest_worker_result(
        stats_file,
        need_archival,
        ingest_ok,
        elapsed,
        _merge_ingest_write_timing_into_meta(meta),
      )
    except FileNotFoundError:
      return _pack_quarantine(
        _parse_failure_after_quarantine(
          stats_file,
          _parse_elapsed(),
          error_detail="stats_file_disappeared",
        ),
      )


def _parse_stats_file_payload_impl(
  stats_file: str,
  stats_file_contents: Any | None = None,
) -> Any:
  """
  Implementation for :func:`_parse_stats_file_payload` (parse stage only).

  Args:
    stats_file (str): String for stats file.
    stats_file_contents (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _parse_stats_file_payload_impl("x", None)  # doctest: +SKIP
  """
  lines = None
  parse_t0 = time.time()

  def _parse_elapsed() -> Any:
    """
    Internal helper to parse the elapsed.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _parse_elapsed()  # doctest: +SKIP
    """
    return time.time() - parse_t0

  with _sync_worker_db_task():
    try:
      from hpcperfstats.dbload.lib.sync_timedb_stats_find import (
        is_internal_archive_stats_path,
      )

      if is_internal_archive_stats_path(stats_file):
        return (
          stats_file,
          None,
          False,
          False,
          _parse_elapsed(),
          _ingest_outcome_meta(
            outcome="skip",
            fail_reason="internal_archive_sidecar",
            archive_skip="internal_archive_sidecar",
          ),
        )
      hostname, _ = parse_stats_file_path(stats_file)
      if hostname is None:
        return (
          stats_file,
          None,
          False,
          False,
          _parse_elapsed(),
          _ingest_outcome_meta(
            outcome="parse_fail",
            fail_reason="invalid_stats_path",
            archive_skip="invalid_stats_path",
          ),
        )
      if stats_file_is_active_segment(stats_file):
        if DEBUG:
          log_print(
            f"Skipping active segment (still linked to current): {stats_file}"
          )
        return (
          stats_file,
          None,
          False,
          False,
          _parse_elapsed(),
          _ingest_outcome_meta(
            outcome="active_segment",
            archive_skip="active_segment",
          ),
        )
      if _should_stream_stats_file(stats_file, stats_file_contents):
        return _parse_stats_file_payload_impl_streaming(stats_file)
      lines, load_err = load_stats_file_lines(stats_file, stats_file_contents)
      if load_err is not None:
        return _parse_failure_after_quarantine(
          stats_file,
          _parse_elapsed(),
          error_detail=load_err,
        )
      done, result = _resolve_streaming_ingest_start(
        stats_file,
        _parse_elapsed,
        lines=lines,
      )
      if done:
        return result
      start_idx, need_archival = result
      try:
        update_worker_substage("parse:accumulate")
        carry = DeltaCarryState()
        stats_list, proc_stats_list = parse_stats_lines(
          lines,
          start_idx,
          eventmaps_by_type=EVENTMAPS_BY_TYPE,
          exclude_types_list=exclude_types,
          delta_carry=carry,
        )
      except Exception as e:
        _reraise_if_ingest_control_flow(e)
        return _parse_failure_after_quarantine(
          stats_file,
          _parse_elapsed(),
          error_detail=str(e),
        )
      parsed_n = stats_payload_row_count(stats_list)
      update_worker_substage("parse:dataframes")
      stats, proc_stats = build_stats_dataframes(stats_list, proc_stats_list)
      del stats_list
      del proc_stats_list
      if stats.empty and proc_stats.empty:
        if DEBUG:
          log_print(f"Unable to process stats file {stats_file}")
        return _parse_failure_after_quarantine(
          stats_file,
          _parse_elapsed(),
          error_detail="empty stats and proc_stats",
        )
      # Codon-finished rows already carry delta/arc; recomputing would diff
      # collapsed values.
      if "arc" not in stats.columns:
        update_worker_substage("parse:deltas_arc")
        stats = compute_deltas_and_arc(stats, carry=carry)
      parse_elapsed = _parse_elapsed()
      meta = _ingest_outcome_meta(
        outcome="ingested",
        parse_elapsed_s=parse_elapsed,
        stats_rows=len(stats),
        stats_rows_parsed=parsed_n,
        proc_rows=len(proc_stats),
      )
      return (
        stats_file,
        (stats, proc_stats),
        need_archival,
        True,
        parse_elapsed,
        meta,
      )
    finally:
      if lines is not None:
        del lines


# This routine will read the file until a timestamp is read that is not in the database. It then reads in the rest of the file.
def add_stats_file_to_db(
  stats_file: str,
  stats_file_contents: Any | None = None,
) -> Any:
  """
  Parse a stats file, map hardware counters, compute deltas/arc, and bulk-.

    insert.

    into host_data and proc_data.

  Returns (stats_file, need_archival, ingest_ok, elapsed_s) where elapsed_s is
    wall
  seconds for the attempted ingest path.

  Args:
    stats_file (str): String for stats file.
    stats_file_contents (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> add_stats_file_to_db("x", None)  # doctest: +SKIP
  """
  result = None
  record_worker_stage(stats_file, "ingest", substage="worker_entry")
  _apply_ingest_session_statement_timeout()
  try:
    try:
      result = _run_ingest_timed(
        stats_file,
        "ingest",
        lambda: _add_stats_file_to_db_impl(
          stats_file, stats_file_contents=stats_file_contents
        ),
      )
    except IngestPerFileTimeoutError as exc:
      _log_ingest_per_file_timeout(exc)
      result = _pack_ingest_worker_result(
        stats_file,
        False,
        False,
        exc.elapsed_s,
        _merge_ingest_write_timing_into_meta(
          _ingest_outcome_meta(
            outcome="timeout",
            fail_reason=exc.stage,
            archive_skip="timeout",
          ),
        ),
      )
    except IngestArchiveLookupBudgetExceededError as exc:
      _log_ingest_archive_lookup_budget_exceeded(exc)
      result = _pack_ingest_worker_result(
        stats_file,
        False,
        False,
        0.0,
        _merge_ingest_write_timing_into_meta(
          _ingest_outcome_meta(
            outcome="lookup_budget",
            archive_skip="lookup_budget",
          ),
        ),
      )
  finally:
    if stats_file:
      try:
        from hpcperfstats.dbload.lib.zstd_cli import drop_page_cache_for_paths

        drop_page_cache_for_paths(stats_file)
      except Exception:
        pass
    _release_ingest_worker_memory()
  return result


def _add_stats_file_to_db_impl(
  stats_file: str,
  stats_file_contents: Any | None = None,
) -> Any:
  """
  Implementation for :func:`add_stats_file_to_db` (parse + write combined).

  Args:
    stats_file (str): String for stats file.
    stats_file_contents (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    Exception: Raised when ``_add_stats_file_to_db_impl`` hits a ``Exception``
    failure path.

  Examples:
    >>> _add_stats_file_to_db_impl("x", None)  # doctest: +SKIP
  """
  stats = None
  proc_stats = None
  payload = None
  t0 = time.time()
  _reset_ingest_write_timing()
  reset_parse_stage_timing()
  if _should_stream_stats_file(stats_file, stats_file_contents):
    return _add_stats_file_to_db_streaming_incremental(
      stats_file,
      t0,
    )
  with _sync_worker_db_task():
    try:
      parse_result = _parse_stats_file_payload(
        stats_file,
        stats_file_contents=stats_file_contents,
        use_ingest_timer=False,
      )
      (
        stats_file,
        payload,
        need_archival,
        ingest_ok,
        parse_elapsed,
        outcome_meta,
      ) = _unpack_parse_payload_result(parse_result)
      elapsed_total = time.time() - t0
      if not ingest_ok:
        return _pack_ingest_worker_result(
          stats_file,
          need_archival,
          False,
          elapsed_total,
          outcome_meta,
        )
      if payload is None:
        return _pack_ingest_worker_result(
          stats_file,
          need_archival,
          True,
          elapsed_total,
          outcome_meta,
        )
      stats, proc_stats = payload
      stats_rows = len(stats)
      proc_rows = len(proc_stats)
      stats_file, need_archival, ingest_ok = _submit_stats_payload_write(
        stats_file, stats, proc_stats, need_archival=need_archival
      )
      elapsed_total = time.time() - t0
      meta = dict(outcome_meta)
      meta.update(
        outcome="ingested" if ingest_ok else "write_failed",
        parse_elapsed_s=parse_elapsed,
        stats_rows=stats_rows,
        proc_rows=proc_rows,
      )
      parsed_n = outcome_meta.get("stats_rows_parsed")
      if parsed_n is not None:
        meta["stats_rows_parsed"] = parsed_n
      return _pack_ingest_worker_result(
        stats_file,
        need_archival,
        ingest_ok,
        elapsed_total,
        _merge_ingest_write_timing_into_meta(meta),
      )
    except (OperationalError, DatabaseError) as exc:
      if is_database_unavailable_error(exc):
        log_and_raise_database_unavailable(
          exc, context="sync_timedb add_stats_file_to_db"
        )
      raise
    finally:
      if stats is not None:
        del stats
      if proc_stats is not None:
        del proc_stats
      if payload is not None:
        del payload


def _load_sync_checkpoint(state_path: str) -> Any:
  """
  Load checkpoint entries from persistence envelope, returning [] on invalid.

  Args:
    state_path (str): String for state path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _load_sync_checkpoint("x")  # doctest: +SKIP
  """
  raw = load_persistence_document(state_path, "ingest_checkpoint", default=[])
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


def _save_sync_checkpoint(state_path: str, completed_entries: Any) -> None:
  """
  Atomically save checkpoint entries via persistence API.

  Args:
    state_path (str): String for state path.
    completed_entries (Any): Completed entries passed to this helper.

  Returns:
    None

  Examples:
    >>> _save_sync_checkpoint("x", None)  # doctest: +SKIP
  """
  save_persistence_document(
    state_path,
    "ingest_checkpoint",
    list(completed_entries),
  )


def _path_fingerprint(path: str) -> Any:
  """
  Return path fingerprint used for restart-safe processed tracking.

  Args:
    path (str): String for path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _path_fingerprint("x")  # doctest: +SKIP
  """
  try:
    return {
      "path": path,
      "size": int(os.path.getsize(path)),
      "mtime": int(os.path.getmtime(path)),
    }
  except OSError:
    return None


def _add_processed_path(
  path: str,
  processed_files: Any,
  processed_files_order: Any,
  checkpoint_entries: Any,
  checkpoint_path: str,
  *,
  file_states: Any | None = None,
) -> Any:
  """
  Record processed path in memory and checkpoint buffer.

  Args:
    path (str): String for path.
    processed_files (Any): Iterable of filesystem paths as strings.
    processed_files_order (Any): Processed files order passed to this helper.
    checkpoint_entries (Any): Checkpoint entries passed to this helper.
    checkpoint_path (str): String for checkpoint path.
    file_states (Any | None): One of ``Any``, ``None``.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> import os, shutil, tempfile
    >>> from collections import deque
    >>> d = tempfile.mkdtemp()
    >>> p = os.path.join(d, "1767225600")
    >>> open(p, "w").close()
    >>> done, order, entries = set(), deque(), deque()
    >>> ck = os.path.join(d, ".sync_timedb_state.json")
    >>> _add_processed_path(p, done, order, entries, ck)
    True
    >>> p in done, len(order), len(entries)
    (True, 1, 1)
    >>> _add_processed_path(os.path.join(d, "gone"), done, order, entries, ck)
    False
    >>> shutil.rmtree(d)
  """
  fp = _path_fingerprint(path)
  if fp is None:
    return False
  processed_files.add(path)
  processed_files_order.append(path)
  checkpoint_entries.append(fp)
  while len(processed_files_order) > processed_files_max_size:
    old_path = processed_files_order.popleft()
    processed_files.discard(old_path)
    if file_states is not None:
      file_states.pop(old_path, None)
  while len(checkpoint_entries) > processed_files_max_size:
    checkpoint_entries.popleft()
  return True


def _proc_field_or_none(row: Any, name: Any) -> Any:
  """
  Return a scalar proc_data field from an itertuples row.

  Maps NaN to None and coerces pandas/numpy floats to ``int`` for bigint
  HOST_PROC_KEYS. String ``device`` attributes stay unchanged.

  Args:
    row (Any): Named row (itertuples / SimpleNamespace) with field attrs.
    name (Any): Attribute name to read from ``row``.

  Returns:
    Any: ``None``, ``int``, or unchanged non-numeric value (e.g. device str).

  Examples:
    >>> from types import SimpleNamespace
    >>> _proc_field_or_none(SimpleNamespace(uid=0.0), "uid")
    0
  """
  val = getattr(row, name, None)
  if val is None:
    return None
  try:
    # pandas may emit float('nan') for missing numeric cells.
    if val != val:
      return None
  except Exception:
    pass
  # Coerce pandas/numpy floats to int for bigint fields; keep str (device).
  if isinstance(val, float):
    return int(val)
  if type(val).__module__ == "numpy":
    try:
      return int(val)
    except TypeError, ValueError, OverflowError:
      return None
  return val


def _proc_data_row_kwargs(row: Any) -> Any:
  """
  Build kwargs for proc_data create/update from a parsed DataFrame row.

  Args:
    row (Any): Value to inspect (typically a numeric scalar).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _proc_data_row_kwargs(None)  # doctest: +SKIP
  """
  kwargs = {
    "jid": row.jid,
    "host": row.host,
    "proc": row.proc,
    "device": _proc_field_or_none(row, "device"),
  }
  for key in HOST_PROC_KEYS:
    kwargs[key] = _proc_field_or_none(row, key)
  return kwargs


def _insert_proc_data_individually(proc_stats_df: Any) -> None:
  """
  Fallback: upsert proc_data rows one by one (update on unique conflict).

  Args:
    proc_stats_df (Any): Proc stats df passed to this helper.

  Returns:
    None

  Examples:
    >>> _insert_proc_data_individually(None)  # doctest: +SKIP
  """

  def _save_proc_row(row: Any) -> None:
    """
    Internal helper to save the proc row.

    Args:
      row (Any): Value to inspect (typically a numeric scalar).

    Returns:
      None

    Examples:
      >>> _save_proc_row(None)  # doctest: +SKIP
    """
    from hpcperfstats.dbload.lib.sync_timedb_proc_data_insert import (
      insert_proc_data_batch,
    )

    insert_proc_data_batch([proc_data(**_proc_data_row_kwargs(row))])

  unique_violations = _insert_rows_individually(
    rows=proc_stats_df.itertuples(index=False),
    save_row=_save_proc_row,
    error_prefix="error in single proc_data insert:",
  )
  if DEBUG:
    log_print(f"Existing Rows Found in DB: {unique_violations}")


def _insert_host_data_individually(stats_df: Any) -> Any:
  """
  Fallback: insert host_data rows one by one, skipping duplicates. Returns.

    need_archival.

  Args:
    stats_df (Any): Host dataframe or columnar SoA Mapping.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _insert_host_data_individually(None)  # doctest: +SKIP
  """
  from collections.abc import Mapping as _Mapping

  import pandas as _pd

  if isinstance(stats_df, _Mapping) and not isinstance(stats_df, _pd.DataFrame):
    cols = coerce_host_stats_to_columnar(stats_df)
    stats_df = _pd.DataFrame(cols) if cols.get("time") else _pd.DataFrame()
  need_archival = True
  unique_violations = 0
  with warnings.catch_warnings():
    warnings.filterwarnings(
      "ignore",
      message=".*[Dd]iscarding nonzero nanoseconds.*",
      category=UserWarning,
    )

    def _save_host_row(row: Any) -> None:
      """
      Internal helper to save the host row.

      Args:
        row (Any): Value to inspect (typically a numeric scalar).

      Returns:
        None

      Examples:
        >>> _save_host_row(None)  # doctest: +SKIP
      """
      host_data_instance_from_stats_row(row).save(force_insert=True)

    unique_violations, non_integrity_errors = _insert_rows_individually(
      rows=stats_df.itertuples(index=False),
      save_row=_save_host_row,
      error_prefix="error in single host_data insert:",
      return_non_integrity_errors=True,
    )
    if non_integrity_errors > 0:
      need_archival = False
  if DEBUG:
    log_print(f"Existing Rows Found in DB: {unique_violations}")
  return need_archival


def _insert_rows_individually(
  *,
  rows: Any,
  save_row: Any,
  error_prefix: Any,
  return_non_integrity_errors: bool = False,
) -> Any:
  """
  Insert rows one-by-one and count duplicate violations.

  On psycopg connection desync (``another command is already in progress``),
  reset once, retry the current row, then abort the loop so remaining rows do
  not spam identical errors on a dead connection.

  Args:
    rows (Any): Rows passed to this helper.
    save_row (Any): Save row passed to this helper.
    error_prefix (Any): Error prefix passed to this helper.
    return_non_integrity_errors (bool): Boolean flag for return non integrity
    errors.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _insert_rows_individually(None, None, None, True)  # doctest: +SKIP
  """
  unique_violations = 0
  non_integrity_errors = 0
  desync_reset_used = False
  for row in rows:
    try:
      save_row(row)
      continue
    except IntegrityError:
      unique_violations += 1
      continue
    except Exception as e:
      if (not desync_reset_used) and _is_psycopg_connection_desync(e):
        desync_reset_used = True
        _reset_ingest_db_connection_after_write_error()
        try:
          save_row(row)
          continue
        except IntegrityError:
          unique_violations += 1
          continue
        except Exception as e2:
          non_integrity_errors += 1
          log_print(error_prefix, str(e2), "row:", row)
          break
      non_integrity_errors += 1
      log_print(error_prefix, str(e), "row:", row)
      if _is_psycopg_connection_desync(e):
        break
  if return_non_integrity_errors:
    return unique_violations, non_integrity_errors
  return unique_violations


def _decompress_compressed_archive(archive_compressed_path: str) -> Any:
  """
  Decompress ``.tar.zst`` or legacy ``.tar.gz`` to sibling ``.tar``.

  Returns True when a verified sibling ``.tar`` exists afterward.

  Args:
    archive_compressed_path (str): String for archive compressed path.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _decompress_compressed_archive("x")  # doctest: +SKIP
  """
  if not archive_compressed_path or not os.path.isfile(archive_compressed_path):
    zst_path, gz_path = compressed_sibling_paths(
      daily_tar_path_from_compressed(archive_compressed_path or ""),
    )
    if os.path.isfile(zst_path):
      archive_compressed_path = zst_path
    elif os.path.isfile(gz_path):
      archive_compressed_path = gz_path
    else:
      return False
  tar_path = daily_tar_path_from_compressed(archive_compressed_path)
  fmt = detect_compressed_format(archive_compressed_path)
  if fmt not in ("zst", "gz"):
    return os.path.isfile(tar_path)
  # Append path: the space gate ran at dispatch (_try_submit_pending_append_days).
  return ensure_daily_tar_restored_for_append(
    tar_path, cfg.get_archive_zstd_threads(), space_gate="off"
  )


def _restore_daily_tar_or_log_failure(
  archive_tar_fname: Any,
  *,
  context: Any,
) -> Any:
  """
  Internal helper to handle restore daily tar or log failure.

  Args:
    archive_tar_fname (Any): Archive tar fname passed to this helper.
    context (Any): Context passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _restore_daily_tar_or_log_failure(None, None)  # doctest: +SKIP
  """
  if ensure_daily_tar_restored_for_append(
    archive_tar_fname, cfg.get_archive_zstd_threads(), space_gate="off"
  ):
    return True
  log_print(
    f"ERROR: could not restore daily tar {context}; leaving raw stats files in place: {archive_tar_fname}",
    flush=True,
  )
  return False


def _decompress_sealed_or_log_append_fail(
  compressed_path: str,
  label: str,
) -> bool:
  """Decompress a sealed archive before tar append, or log and fail closed.

  Args:
    compressed_path (str): Sealed ``.tar.zst`` / ``.tar.gz`` path.
    label (str): ERROR-line token (``sealed zst``, ``sealed gzip``,
      or ``sealed archive``).

  Returns:
    bool: True when decompress succeeded; False after logging.

  Examples:
    >>> _decompress_sealed_or_log_append_fail(
    ...   "/nonexistent/2026-01-01.tar.zst", "sealed zst"
    ... )  # doctest: +ELLIPSIS
    [...] ERROR: could not restore daily tar from sealed zst before append; ...
    False
  """
  if _decompress_compressed_archive(compressed_path):
    return True
  log_print(
    f"ERROR: could not restore daily tar from {label} before append; leaving raw stats files in place: {compressed_path}",
    flush=True,
  )
  return False


def format_tar_append_failure_log(
  tar_path: str,
  exc: Any,
  *,
  retry: bool = False,
) -> Any:
  """
  Build the ERROR line for a failed daily-tar append.

  Args:
    tar_path (str): Daily tar the append targeted.
    exc (Any): Exception the append raised.
    retry (bool): True for the post-repair retry append.

  Returns:
    Any: The ``ERROR: [retry ]tar append failed`` line.

  Examples:
    >>> format_tar_append_failure_log("/d/x.tar", OSError(28, "No space"))
    'ERROR: tar append failed for /d/x.tar ([Errno 28] No space); leaving raw stats files in place'
  """
  prefix = (
    "ERROR: retry tar append failed" if retry else "ERROR: tar append failed"
  )
  return f"{prefix} for {tar_path} ({exc}); leaving raw stats files in place"


def _append_to_tar(
  tar_path: str,
  file_paths: Any,
  member_names: dict[str, str] | None = None,
) -> CloneAppendResult:
  """
  Append ``file_paths`` to the daily tar by cloning their blocks into it.

  Under ``file_write_lock(tar_path)``: re-filter paths that vanished (F13),
  refuse to create a tar while a sealed sibling exists, then run
  ``clone_append`` (pax members, 4 KiB-aligned cloned data, ``dd`` copy
  fallback under the progress idle kill, journal + truncate rollback).

  Args:
    tar_path (str): Daily ``.tar`` path.
    file_paths (Any): Sequence of raw stats paths.
    member_names (dict[str, str] | None): Raw path -> stored member name for
      ``.vN`` preservation copies; other paths keep their own name.

  Returns:
    CloneAppendResult: Append counts and timing (empty when nothing to add).

  Raises:
    RuntimeError: A sealed sibling exists without the tar, the tar cannot be
      walked, or the copy fallback stalled (``ProgressIdleError``); the tar
      was left or rolled back to its pre-append content.
    OSError: A write failed (for example ENOSPC) after the rollback (DE-23).

  Examples:
    >>> _append_to_tar("/d/2026-07-31.tar", []).appended
    0
  """
  if not file_paths:
    return CloneAppendResult()
  with file_write_lock(tar_path):
    # F13: re-filter under the write lock so a concurrent delete/day_close
    # cannot race lexists with a stale path list.
    present = [p for p in file_paths if os.path.lexists(p)]
    if len(present) < len(file_paths):
      log_print(
        f"Archive append: skipped {len(file_paths) - len(present)} missing path(s) tar={tar_path}",
        flush=True,
      )
    zst_path, gz_path = compressed_sibling_paths(tar_path)
    if not os.path.exists(tar_path) and (
      os.path.isfile(zst_path) or os.path.isfile(gz_path)
    ):
      raise RuntimeError(
        f"refusing to create daily tar while sealed archive exists without restored sibling: {tar_path}",
      )
    try:
      return clone_append(
        tar_path, present, log_fn=log_print, member_names=member_names
      )
    except ProgressIdleError as exc:
      # Operator grep token (docs/reference/sync-timedb-stall-signatures.md).
      raise RuntimeError(
        f"tar append idle stall path={tar_path} idle_s={getattr(exc, 'idle_s', None)}",
      ) from exc
    except tarfile.TarError as exc:
      raise RuntimeError(
        f"daily tar not walkable for append tar={tar_path}: {exc}"
      ) from exc


def archive_stats_files(archive_info: Any) -> Any:
  """
  Append stats files to a daily ``.tar`` (verify, recover, dedupe).

  zstd sealing and removal of raw stats run on the day_close queue workers
  (seal → raw removal → tar-drop), not after each append. A restore that the
  shutdown drain stops returns ``ArchiveAppendOutcome(stopped=True)``.

  Args:
    archive_info (Any): Archive info passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> archive_stats_files(None)  # doctest: +SKIP
  """
  archive_path = archive_info[0] if archive_info else ""
  record_worker_stage(archive_path, "archive_append")
  result = None
  try:
    with _sync_worker_db_task():
      result = _archive_stats_files_body(archive_info)
  except SubprocessStopped:
    # Shutdown stopped the batch's sealed-day restore; raw files stay.
    result = ArchiveAppendOutcome(ok=False, soft_requeue=True, stopped=True)
  finally:
    _release_ingest_worker_memory()
  return result


def _lookup_existing_members_for_archive_append(
  archive_fname: Any,
  archive_tar_fname: Any,
) -> Any:
  """
  Return (members, members_source) for archive append.

  When a sibling mutable ``.tar`` exists, membership comes from an open-tar
  scan (authoritative for append). Sealed-only days (no mutable ``.tar``)
  answer from the sealed member map when it is valid for the zst identity,
  else from the store / sealed stream.

  Args:
    archive_fname (Any): Archive fname passed to this helper.
    archive_tar_fname (Any): Archive tar fname passed to this helper.

  Returns:
    Any: ``(member_map, members_source)`` where ``members_source`` is one of
    ``sealed_map``, ``store``, ``sealed_stream``, or ``tar_scan``.

  Examples:
    >>> import os, shutil, tarfile, tempfile
    >>> d = tempfile.mkdtemp()
    >>> raw = os.path.join(d, "1767225600")
    >>> with open(raw, "w") as fh:
    ...   _ = fh.write("1767225600.0 1234 c401-001\\n")
    >>> tar_path = os.path.join(d, "2026-01-01.tar")
    >>> with tarfile.open(tar_path, "w") as tf:
    ...   tf.add(raw, arcname="c401-001.example.com/1767225600")
    >>> _lookup_existing_members_for_archive_append(
    ...   os.path.join(d, "2026-01-01.tar.zst"), tar_path
    ... )
    ({'c401-001.example.com/1767225600': 27}, 'tar_scan')
    >>> shutil.rmtree(d)
  """
  canonical = normalize_daily_compressed_path(archive_fname)
  tar_exists = os.path.exists(archive_tar_fname)
  if tar_exists:
    from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
      get_mutable_tar_authority_member_map,
    )

    return (
      get_mutable_tar_authority_member_map(archive_tar_fname),
      "tar_scan",
    )
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _daily_archive_members_cache_key,
    _resolve_sealed_daily_archive_path,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    archive_pre_append_member_lookup_context,
    build_archive_members_keys,
    members_cache_is_fully_warm,
  )
  from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
    sealed_members_lookup,
  )

  # T0 sealed member map (keyed by zst identity) first: a store/populate
  # answer of {} restored whole sealed days (hpcperfstats01 2026-11-02).
  sealed = _resolve_sealed_daily_archive_path(canonical)
  mapped = sealed_members_lookup(sealed) if sealed else None
  if mapped is not None:
    return dict(mapped), "sealed_map"
  keys = build_archive_members_keys(
    _daily_archive_members_cache_key(canonical),
  )
  was_warm = members_cache_is_fully_warm(keys)
  with archive_pre_append_member_lookup_context():
    members = get_existing_archive_members_for_daily_archive(canonical)
  members_source = "store" if was_warm else "sealed_stream"
  return members, members_source


def _members_archive(
  members_source: str, archive_fname: str, archive_tar_fname: str
) -> str:
  """
  Return the archive a member map from the append lookup describes.

  ``tar_scan`` maps list the open tar; every other source lists the sealed
  archive. DL-3 prefix coverage keys its cache on that archive's identity.

  Args:
    members_source (str): Source token from
      ``_lookup_existing_members_for_archive_append``.
    archive_fname (str): Sealed daily archive path.
    archive_tar_fname (str): Open daily tar path.

  Returns:
    str: The archive path.

  Examples:
    >>> _members_archive("tar_scan", "/d/a.tar.zst", "/d/a.tar")
    '/d/a.tar'
    >>> _members_archive("sealed_map", "/d/a.tar.zst", "/d/a.tar")
    '/d/a.tar.zst'
  """
  return archive_tar_fname if members_source == "tar_scan" else archive_fname


def _log_archive_job_begin(archive_tar_fname: Any, members_source: Any) -> int:
  """
  Capture tar size for archive_job_done; DEBUG-only begin line.

  Args:
    archive_tar_fname (Any): Archive tar fname passed to this helper.
    members_source (Any): Members source passed to this helper.

  Returns:
    int: On-disk tar size in bytes (0 when missing).

  Examples:
    >>> _log_archive_job_begin(None, None)  # doctest: +SKIP
  """
  day_token = calendar_date_from_daily_tar_path(archive_tar_fname) or "?"
  tar_bytes = (
    os.path.getsize(archive_tar_fname)
    if os.path.isfile(archive_tar_fname)
    else 0
  )
  if DEBUG:
    log_print(
      f"DEBUG: archive_job_begin day={day_token} tar_bytes={tar_bytes} members_source={members_source}",
      flush=True,
    )
  return int(tar_bytes)


def _archive_stats_files_body(archive_info: Any) -> Any:
  """
  Internal helper to archive the stats files body.

  Args:
    archive_info (Any): Archive info passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _archive_stats_files_body(None)  # doctest: +SKIP
  """
  archive_fname, stats_files = archive_info
  archive_tar_fname = daily_tar_path_from_compressed(archive_fname)
  day_token = calendar_date_from_daily_tar_path(archive_tar_fname) or "?"
  job_start = time.monotonic()
  job_begin_logged = False
  job_outcome = "fail"
  members_source = "tar_scan"
  tar_bytes = 0
  mapped_n = 0
  to_add_n = 0
  appended_n = 0
  append_inflight_set = False
  append_stats: list[CloneAppendResult] = []

  def _ensure_job_begin_logged(source: Any) -> None:
    """
    Internal helper to ensure the job begin logged.

    Args:
      source (Any): Source passed to this helper.

    Returns:
      None

    Examples:
      >>> _ensure_job_begin_logged(None)  # doctest: +SKIP
    """
    nonlocal job_begin_logged, members_source, tar_bytes
    if not job_begin_logged:
      members_source = source
      tar_bytes = _log_archive_job_begin(archive_tar_fname, source)
      job_begin_logged = True

  try:
    from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
      read_stats_file_head_identity,
    )
    from hpcperfstats.dbload.lib.sync_timedb_archive_maint import (
      collect_gate_identities_for_paths,
    )

    mark_ready = []
    need_probe = []
    for path in stats_files:
      if not stats_file_is_active_segment(path) and (
        _path_ready_via_file_complete_mark(path)
        or _path_ready_via_zero_host_mark(path)
      ):
        mark_ready.append(path)
      else:
        need_probe.append(path)
    gate_skipped = []
    if need_probe:
      head_identity_by_path = {}
      for path in need_probe:
        try:
          host, timestamp_utc = read_stats_file_head_identity(path)
        except Exception:
          continue
        if host is None or timestamp_utc is None:
          continue
        head_identity_by_path[path] = (
          str(host).strip(),
          int(timestamp_utc.timestamp()),
        )
      gate_identities_by_path, _gate_stats = collect_gate_identities_for_paths(
        need_probe,
        head_identity_by_path,
        log_fn=log_print,
      )
      probed_ready, gate_skipped = filter_paths_head_ingested(
        need_probe,
        log_fn=log_print,
        gate_identities_by_path=gate_identities_by_path,
      )
      stats_files = mark_ready + list(probed_ready)
    else:
      stats_files = mark_ready
    ingest_pending_paths = tuple(gate_skipped or ())
    if not stats_files:
      job_outcome = "gate_skip"
      return ArchiveAppendOutcome(
        ok=False,
        gate_skipped=True,
        skipped_paths=tuple(gate_skipped or ()),
        skip_finalize_invalidate=True,
      )
    from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
      daily_tar_restore_in_progress_for_day,
      set_archive_append_inflight,
    )

    if (
      day_token
      and day_token != "?"
      and daily_tar_restore_in_progress_for_day(day_token)
    ):
      job_outcome = "soft_skip"
      log_print(
        f"INFO: archive_job soft_skip day={day_token} reason=daily_tar_restore",
        flush=True,
      )
      return ArchiveAppendOutcome(
        ok=False,
        soft_requeue=True,
        skip_finalize_invalidate=True,
      )
    set_archive_append_inflight(day_token, reason="archive_job")
    append_inflight_set = True
    existing_members = {}
    zst_path, gz_path = compressed_sibling_paths(archive_tar_fname)
    sealed_exists = (
      os.path.isfile(zst_path)
      or os.path.isfile(gz_path)
      or (
        os.path.isfile(archive_fname)
        and bool(detect_compressed_format(archive_fname))
      )
    )

    # Membership before restore: store/sealed can answer to_add without
    # materializing a multi-hundred-GB mutable .tar (noop sealed days).
    store_warm_members = None
    if os.path.exists(archive_tar_fname):
      from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
        _daily_archive_members_cache_key,
        maybe_invalidate_open_tar_store_divergence_for_append_batch,
      )
      from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
        archive_pre_append_member_lookup_context,
        build_archive_members_keys,
        members_cache_is_fully_warm,
      )

      canonical = normalize_daily_compressed_path(archive_fname)
      keys = build_archive_members_keys(
        _daily_archive_members_cache_key(canonical),
      )
      if members_cache_is_fully_warm(keys):
        with archive_pre_append_member_lookup_context():
          store_warm_members = get_existing_archive_members_for_daily_archive(
            canonical,
          )
    open_tar_tvf_ok = False
    if sealed_exists or os.path.exists(archive_tar_fname):
      try:
        existing_members, members_source = (
          _lookup_existing_members_for_archive_append(
            archive_fname,
            archive_tar_fname,
          )
        )
      except RuntimeError as exc:
        # A truncated/unreadable mutable .tar makes the GNU tvf authority scan
        # fail closed. Treat membership as empty and fall through to the
        # repair + sealed-restore block below, which re-resolves membership
        # after recovery and returns False when recovery fails. Raising here
        # would break the archive-pool contract that this body never raises.
        log_print(
          f"WARNING: open tar membership scan failed before append; deferring to repair/sealed restore: {archive_tar_fname} ({exc})",
          flush=True,
        )
        existing_members = {}
        members_source = "tar_scan"
        _ensure_job_begin_logged(members_source)
      else:
        _ensure_job_begin_logged(members_source)
        open_tar_tvf_ok = members_source == "tar_scan" and os.path.exists(
          archive_tar_fname
        )
        # No members from a tar past one 10240-byte record (read-lock timeout
        # under a seal), or from a sealed-only day without a valid sealed map
        # (store/populate {}), is a failed read, not "every file is new".
        unproven = "open_tar" if open_tar_tvf_ok else "sealed"
        if not existing_members and (
          os.path.getsize(archive_tar_fname) > 10240
          if open_tar_tvf_ok
          else members_source != "sealed_map"
        ):
          job_outcome = "soft_skip"
          log_print(
            f"INFO: archive_job soft_skip day={day_token} "
            f"reason={unproven}_members_unavailable",
            flush=True,
          )
          return ArchiveAppendOutcome(
            ok=False,
            soft_requeue=True,
            skip_finalize_invalidate=True,
          )
        if store_warm_members is not None:
          maybe_invalidate_open_tar_store_divergence_for_append_batch(
            archive_fname,
            stats_files,
            store_warm_members,
            existing_members,
          )

    mapped_n = len(stats_files)
    member_names: dict[str, str] = {}
    stats_files_to_tar = filter_files_to_add_to_archive(
      stats_files,
      existing_members,
      debug=DEBUG,
      archive_path=_members_archive(
        members_source, archive_fname, archive_tar_fname
      ),
    )
    to_add_n = len(stats_files_to_tar)
    appended_n = 0
    if not stats_files_to_tar:
      job_outcome = "ok"
      if DEBUG:
        log_print(
          f"DEBUG: archive_job_duty day={day_token} mapped={mapped_n} to_add={to_add_n} appended={appended_n}",
          flush=True,
        )
      return ArchiveAppendOutcome(
        skip_finalize_invalidate=True,
        ingest_pending_paths=ingest_pending_paths,
      )

    # Restore / decompress only when append will mutate the daily tar.
    if not os.path.exists(archive_tar_fname):
      if os.path.isfile(zst_path):
        if not _decompress_sealed_or_log_append_fail(zst_path, "sealed zst"):
          return False
      elif os.path.isfile(gz_path):
        if not _decompress_sealed_or_log_append_fail(gz_path, "sealed gzip"):
          return False
      elif os.path.isfile(archive_fname) and detect_compressed_format(
        archive_fname,
      ):
        if not _decompress_sealed_or_log_append_fail(
          archive_fname,
          "sealed archive",
        ):
          return False
    if not os.path.exists(archive_tar_fname) and sealed_exists:
      log_print(
        f"ERROR: sealed archive present but daily tar missing after decompress; leaving raw stats files in place: {archive_tar_fname}",
        flush=True,
      )
      return False

    # Corrupt/truncated .tar can make Python's tarfile reader return {} while GNU
    # tar still refuses append (exit 2). Recover before append so we never raise
    # without trying restore-from-.gz (same as post-append path). Successful
    # open-tar tvf in this job already proved readability — skip a second tf.
    tar_unreadable = False
    if os.path.isfile(archive_tar_fname) and not open_tar_tvf_ok:
      try:
        tar_unreadable = not verify_tar_archive_readable(archive_tar_fname)
      except TimeoutError:
        log_print(
          f"WARNING: fnctl read lock timeout verifying tar before append; deferring append for {archive_tar_fname}",
          flush=True,
        )
        return False
    if tar_unreadable:
      pre_repair = ensure_open_daily_tar_readable(
        archive_tar_fname,
        caller="append_pre_append",
        yield_phase="append_tar_repair",
        log_fn=log_print,
        zstd_threads=cfg.get_archive_zstd_threads(),
      )
      if pre_repair.transient:
        # A deferral, not a batch failure (bare False burned the per-tar
        # attempts and dead-lettered 256 paths per batch, 01 2026-11-13).
        from hpcperfstats.dbload.lib import (
          sync_timedb_space_pressure as space_pressure,
        )

        job_outcome = "soft_skip"
        log_print(
          f"WARNING: defer append until daily tar readable: {archive_tar_fname}"
          f" reason={pre_repair.transient_reason}",
          flush=True,
        )
        return ArchiveAppendOutcome(
          ok=False,
          soft_requeue=True,
          space_deferred=pre_repair.transient_reason
          == space_pressure.SPACE_DEFER_REASON,
        )
      if not pre_repair.readable:
        log_print(
          f"ERROR: could not restore daily tar before append; leaving raw stats files in place: {archive_fname}",
          flush=True,
        )
        return False
      tar_unreadable = False
      if tar_unreadable and os.path.exists(archive_tar_fname):
        existing_members, members_source = (
          _lookup_existing_members_for_archive_append(
            archive_fname,
            archive_tar_fname,
          )
        )
        _ensure_job_begin_logged(members_source)
        stats_files_to_tar = filter_files_to_add_to_archive(
          stats_files,
          existing_members,
          debug=DEBUG,
          archive_path=_members_archive(
            members_source, archive_fname, archive_tar_fname
          ),
        )
        to_add_n = len(stats_files_to_tar)
        if not stats_files_to_tar:
          job_outcome = "ok"
          if DEBUG:
            log_print(
              f"DEBUG: archive_job_duty day={day_token} mapped={mapped_n} to_add={to_add_n} appended={appended_n}",
              flush=True,
            )
          return ArchiveAppendOutcome(
            skip_finalize_invalidate=True,
            ingest_pending_paths=ingest_pending_paths,
          )
      else:
        existing_members = {}

    if stats_files_to_tar:
      if not _restore_daily_tar_or_log_failure(
        archive_tar_fname, context="before append"
      ):
        return False
      _ensure_job_begin_logged(members_source)
    if stats_files_to_tar and day_skip_blocks_tar_write(archive_tar_fname):
      return False
    before_append_size = (
      os.path.getsize(archive_tar_fname)
      if os.path.isfile(archive_tar_fname)
      else 0
    )
    try:
      member_names.update(
        preserved_copy_names(
          stats_files_to_tar,
          existing_members,
          _members_archive(members_source, archive_fname, archive_tar_fname),
        )
      )
      append_stats.append(
        _append_to_tar(archive_tar_fname, stats_files_to_tar, member_names)
      )
    except (RuntimeError, OSError) as exc:
      log_print(
        format_tar_append_failure_log(archive_tar_fname, exc, retry=False),
        flush=True,
      )
      return append_failure_result(exc)

    if stats_files_to_tar:
      after_append_size = (
        os.path.getsize(archive_tar_fname)
        if os.path.isfile(archive_tar_fname)
        else 0
      )
      if (
        after_append_size <= before_append_size
        and not verify_tar_archive_readable(archive_tar_fname)
      ):
        log_print(
          f"Daily tar failed integrity check after append; recovering from sealed archive or clearing for rebuild: {archive_tar_fname}",
          flush=True,
        )
        post_repair = ensure_open_daily_tar_readable(
          archive_tar_fname,
          caller="append_post_append",
          yield_phase="append_tar_repair",
          log_fn=log_print,
          zstd_threads=cfg.get_archive_zstd_threads(),
        )
        if post_repair.transient or not post_repair.readable:
          log_print(
            f"ERROR: could not restore daily tar from {archive_fname}; leaving raw stats files in place",
            flush=True,
          )
          return False
        if os.path.exists(archive_tar_fname):
          existing_after, members_source = (
            _lookup_existing_members_for_archive_append(
              archive_fname,
              archive_tar_fname,
            )
          )
          _ensure_job_begin_logged(members_source)
        else:
          existing_after = {}
        to_retry = filter_files_to_add_to_archive(
          stats_files_to_tar,
          existing_after,
          debug=DEBUG,
          archive_path=_members_archive(
            members_source, archive_fname, archive_tar_fname
          ),
        )
        if to_retry:
          if not _restore_daily_tar_or_log_failure(
            archive_tar_fname, context="before retry append"
          ):
            return False
          try:
            member_names.update(
              preserved_copy_names(
                to_retry,
                existing_after,
                _members_archive(
                  members_source, archive_fname, archive_tar_fname
                ),
              )
            )
            append_stats.append(
              _append_to_tar(archive_tar_fname, to_retry, member_names)
            )
          except (RuntimeError, OSError) as exc:
            log_print(
              format_tar_append_failure_log(archive_tar_fname, exc, retry=True),
              flush=True,
            )
            return append_failure_result(exc)
          stats_files_to_tar = to_retry
        if not verify_tar_archive_readable(archive_tar_fname):
          log_print(
            f"ERROR: daily tar still unreadable after recovery append; leaving raw stats files in place: {archive_tar_fname}",
            flush=True,
          )
          return False
    if stats_files_to_tar:
      from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
        _daily_archive_members_cache_key,
      )
      from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
        merge_appended_members,
      )

      canonical = normalize_daily_compressed_path(archive_fname)
      cache_key = _daily_archive_members_cache_key(canonical)
      member_map = build_tar_append_member_map(stats_files_to_tar, member_names)
      appended_n = len(member_map)
      saw_dupes = len(member_map) < len(stats_files_to_tar)
      merged = False
      worker_invalidated = False
      try:
        merged = merge_appended_members(
          cache_key,
          member_map,
          saw_duplicates=saw_dupes,
        )
      except Exception as exc:
        log_print(
          f"WARNING: tar_append store merge failed for {canonical}: {exc}; invalidating",
          flush=True,
        )
      if merged:
        merge_daily_archive_members_l1_cache(canonical, member_map)
        update_mutable_tar_authority_after_append(
          archive_tar_fname,
          member_map,
        )
        day_date = calendar_date_from_daily_tar_path(archive_tar_fname)
        if DEBUG:
          log_print(
            f"DEBUG: tar_append store merge day={day_date.isoformat() if day_date is not None else canonical} members={len(member_map)}",
            flush=True,
          )
      else:
        invalidate_after_daily_tar_mutation(
          archive_fname,
          reason="tar_append",
          log_fn=log_print,
        )
        worker_invalidated = True
      from hpcperfstats.dbload.lib.sync_timedb_zero_host_ingest_mark import (
        clear_zero_host_ingest_marks,
      )

      clear_zero_host_ingest_marks(stats_files_to_tar, log_fn=log_print)
      job_outcome = "ok"
      if DEBUG:
        log_print(
          f"DEBUG: archive_job_duty day={day_token} mapped={mapped_n} to_add={to_add_n} appended={appended_n}",
          flush=True,
        )
      return ArchiveAppendOutcome(
        store_merge_ok=merged,
        skip_finalize_invalidate=merged or worker_invalidated,
        ingest_pending_paths=ingest_pending_paths,
        appended=appended_n,
      )
    job_outcome = "ok"
    if DEBUG:
      log_print(
        f"DEBUG: archive_job_duty day={day_token} mapped={mapped_n} to_add={to_add_n} appended={appended_n}",
        flush=True,
      )
    return ArchiveAppendOutcome(
      skip_finalize_invalidate=True,
      ingest_pending_paths=ingest_pending_paths,
    )
  finally:
    if append_inflight_set:
      from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
        clear_archive_append_inflight,
      )

      clear_archive_append_inflight(day_token)
    if job_begin_logged:
      cloned = sum(r.cloned for r in append_stats)
      copied = sum(r.copied for r in append_stats)
      write_s = sum(r.write_s for r in append_stats)
      log_print(
        f"INFO: archive_job_done day={day_token} elapsed_s={time.monotonic() - job_start:.3f} outcome={job_outcome} tar_bytes={tar_bytes} members_source={members_source} mapped={mapped_n} to_add={to_add_n} appended={appended_n} cloned={cloned} copied={copied} write_s={write_s:.3f}",
        flush=True,
      )


def database_startup() -> None:
  """
  Print DB version, database size, and optionally chunk compression stats for.

    host_data.

  Returns:
    None

  Raises:
    Exception: Raised when ``database_startup`` hits a ``Exception`` failure
    path.

  Examples:
    >>> database_startup()  # doctest: +SKIP
  """
  from django.db import connection

  try:
    with connection.cursor() as cur:
      # Single round-trip for version + size
      cur.execute(
        "SELECT version(), pg_size_pretty(pg_database_size(%s));",
        [cfg.get_db_name()],
      )
      row = cur.fetchone()
      if not row:
        log_print("WARN: database_startup: version query returned no row")
      else:
        if DEBUG:
          log_print("Postgresql server version:", row[0])
        log_print("Database Size:", row[1])
      if DEBUG:
        try:
          cur.execute(
            "SELECT chunk_name,before_compression_total_bytes/(1024*1024*1024),after_compression_total_bytes/(1024*1024*1024) FROM chunk_compression_stats('host_data');"
          )
          for x in cur.fetchall():
            with suppress(Exception):
              log_print("{} Size: {:8.1f} {:8.1f}".format(*x))
        except Exception:
          pass
  except (OperationalError, DatabaseError) as exc:
    if is_database_unavailable_error(exc):
      log_and_raise_database_unavailable(
        exc, context="sync_timedb database_startup"
      )
    raise


def parse_sync_timedb_argv(argv: Any) -> Any:
  """
  Parse CLI argv into ``(run_once, startdate, enddate)`` (same rules as.

    ``sync_timedb``).

  Args:
    argv (Any): CLI argument list (``sys.argv``-like).

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Raises:
    SystemExit: Raised when ``parse_sync_timedb_argv`` hits a ``SystemExit``
    failure path.

  Examples:
    >>> parse_sync_timedb_argv(None)  # doctest: +SKIP
  """
  argv_for_dates = list(argv)
  run_once = False
  if len(argv_for_dates) > 1 and argv_for_dates[1] == "once":
    run_once = True
    argv_for_dates = [argv_for_dates[0], *argv_for_dates[2:]]

  if len(argv_for_dates) > 1 and argv_for_dates[1] in (
    "all",
    "backlog",
    "current",
  ):
    raise SystemExit(
      "CLI modes 'all'/'backlog'/'current' are retired; "
      "run with no date args (hot+catchup bands), a YYYY-MM-DD, "
      "or a start/end date range"
    )

  if len(argv_for_dates) <= 1:
    return run_once, None, None

  now_local = datetime.today()
  default_start = datetime.combine(
    now_local.date(), datetime.min.time()
  ) - timedelta(days=days_to_process)
  default_end = now_local
  startdate, enddate = parse_start_end_dates(
    argv_for_dates, default_start, default_end
  )

  if len(argv_for_dates) == 2:
    try:
      single_day = datetime.strptime(argv_for_dates[1], "%Y-%m-%d")
    except ValueError:
      pass
    else:
      startdate = single_day
      enddate = datetime.combine(single_day.date(), datetime.max.time())

  return run_once, startdate, enddate


def run_sync_timedb_jid_ingest(jid: Any) -> Any:
  """
  One-shot ingest-only path for ``--jid`` (no archive / day-close / janitor).

  Returns process exit code **0** on success (including zero matching files) or
  **1** on missing job / empty hosts / fatal ingest failure.

  Args:
    jid (Any): Jid passed to this helper.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> run_sync_timedb_jid_ingest(None)  # doctest: +SKIP
  """
  from collections import deque

  from hpcperfstats.dbload.lib.sync_timedb_jid_scope import (
    JobIngestScopeError,
    resolve_job_ingest_scope,
  )
  from hpcperfstats.dbload.lib.sync_timedb_stats_find import (
    collect_host_scoped_stats_paths,
  )

  global should_archive
  prev_should_archive = should_archive
  should_archive = False
  try:
    try:
      scope = resolve_job_ingest_scope(jid)
    except JobIngestScopeError as exc:
      log_print(f"sync_timedb --jid: {exc}", flush=True)
      return 1

    host_name_ext = cfg.get_host_name_ext().strip()
    if not host_name_ext:
      log_print(
        "ERROR: DEFAULT.host_name_ext must be set; sync_timedb --jid uses "
        "archive subdirectories named with this suffix.",
        flush=True,
      )
      return 1

    archive_dir = cfg.get_archive_dir_path()
    if not archive_dir or not os.path.isdir(archive_dir):
      log_print(
        f"sync_timedb --jid: archive_dir missing or not a directory: {archive_dir}",
        flush=True,
      )
      return 1

    ensure_persistence_contract(
      archive_dir,
      log_fn=log_print,
      allow_reset=True,
    )
    checkpoint_path = os.path.join(archive_dir, SYNC_TIMEDB_CHECKPOINT_BASENAME)

    log_print(
      f"sync_timedb --jid: jid={scope.jid} hosts={len(scope.hosts)} window_start={scope.window_start.isoformat()} window_end={scope.window_end.isoformat()}",
      flush=True,
    )

    paths = collect_host_scoped_stats_paths(
      archive_dir,
      scope.hosts,
      scope.window_start,
      scope.window_end,
      log_fn=log_print,
    )
    checkpoint_paths = load_checkpoint_path_set(checkpoint_path)
    pending = [p for p in paths if os.path.normpath(p) not in checkpoint_paths]
    log_print(
      f"sync_timedb --jid: discovered={len(paths)} pending_after_checkpoint={len(pending)}",
      flush=True,
    )

    if not pending:
      log_print(
        f"sync_timedb --jid: nothing to ingest jid={scope.jid}", flush=True
      )
      return 0

    checkpoint_entries = deque(_load_sync_checkpoint(checkpoint_path))
    processed_files = set(checkpoint_paths)
    processed_files_order = deque(processed_files)
    ok_n = 0
    fail_n = 0
    for index, path in enumerate(pending):
      if shutdown_requested[0]:
        log_print("sync_timedb --jid: shutdown requested", flush=True)
        break
      result = add_stats_file_to_db(path)
      stats_fname, _need_archival, ingest_ok, elapsed_s, outcome_meta = (
        _unpack_ingest_worker_result(result)
      )
      _record_ingest_marks_from_worker_result(result)
      remaining = max(0, len(pending) - index - 1)
      log_print(
        f"sync_timedb --jid: ingest path={stats_fname} ok={int(bool(ingest_ok))} elapsed_s={float(elapsed_s or 0.0):.3f} remaining={remaining} outcome={outcome_meta.get('outcome', '')}",
        flush=True,
      )
      if not ingest_ok:
        fail_n += 1
        continue
      ok_n += 1
      _add_processed_path(
        stats_fname,
        processed_files,
        processed_files_order,
        checkpoint_entries,
        checkpoint_path,
      )
      try:
        _save_sync_checkpoint(checkpoint_path, checkpoint_entries)
      except OSError as exc:
        log_print(
          f"ERROR: sync_timedb --jid checkpoint flush failed path={checkpoint_path}: {exc}",
          flush=True,
        )
        return 1

    log_print(
      f"sync_timedb --jid: done jid={scope.jid} ok={ok_n} fail={fail_n}",
      flush=True,
    )
    return 1 if fail_n and ok_n == 0 else 0
  finally:
    should_archive = prev_should_archive
    try:
      from django.db import close_old_connections, connections

      close_old_connections()
      connections.close_all()
    except Exception:
      pass


def run_sync_timedb_supervisor_from_parsed(
  run_once: Any,
  startdate: Any,
  enddate: Any,
) -> None:
  """
  Run one supervisor session after ``database_startup()`` (CLI or in-process.

    tests).

  Args:
    run_once (Any): Run once passed to this helper.
    startdate (Any): Time value (``datetime``, ISO string, sentinel, or
    ``None``).
    enddate (Any): Time value (``datetime``, ISO string, sentinel, or
    ``None``).

  Returns:
    None

  Examples:
    >>> run_sync_timedb_supervisor_from_parsed(
    ...   True, "2026-01-01", "2026-01-02"
    ... )  # doctest: +SKIP
  """
  _reset_sync_runtime_caches()
  if startdate is None and enddate is None:
    log_print(
      "###Date Range of stats files to ingest: entire archive "
      "(orchestrator hot+catchup bands)####"
    )
  else:
    log_date_range("stats files to ingest", startdate, enddate)

  host_name_ext = cfg.get_host_name_ext().strip()
  if not host_name_ext:
    log_print(
      "ERROR: DEFAULT.host_name_ext must be set; sync_timedb uses archive "
      "subdirectories whose names end with this suffix."
    )
    sys.exit(1)

  directory = cfg.get_archive_dir_path()

  log_print(
    f"Pipeline absolute pools effective_cores={cfg.get_effective_cores()} sync_ingest={cfg.get_sync_ingest_pool_processes()} sync_archive={cfg.get_sync_archive_pool_processes()} metrics={cfg.get_metrics_pool_processes()}",
    flush=True,
  )
  # In-process entry (loaded48 / tests) skips ``main()``; still size Codon
  # workers from the active ingest pool (may be monkeypatched).
  from hpcperfstats.dbload.lib.sync_timedb_codon_bridge import (
    log_codon_parse_startup,
  )

  log_codon_parse_startup()
  with create_sync_timedb_thread_pool(
    max_workers=archive_thread_count,
    thread_role="archive-pool",
    process_title=SYNC_TIMEDB_PROCESS_TITLE,
  ) as archive_pool:
    try:
      run_sync_timedb_queue_orchestrator(
        directory,
        startdate,
        enddate,
        host_name_ext,
        archive_pool,
        run_once=run_once,
        log_fn=log_print,
      )
    except MultiprocessingWorkerExitError as exc:
      hard_exit_pool_worker_error(exc)
  # Codon Popen workers are reaped by process exit / soak finally. Do not
  # shut them down here — under FT, teardown from this thread can spin forever.

  if DEBUG:
    log_print("sync_timedb finished")


def run_ingest_entire_archive_once_for_tests() -> None:
  """
  In-process equivalent of ``python sync_timedb.py once`` (full archive).

  Uses the active Django database (e.g. pytest-django ``test_*``), unlike a
  subprocess which would connect to ``[DEFAULT] dbname`` from ini only. The
  ingest pools are in-process threads, so they share that connection setup.

  Returns:
    None

  Examples:
    >>> run_ingest_entire_archive_once_for_tests()  # doctest: +SKIP
  """
  database_startup()
  run_sync_timedb_supervisor_from_parsed(True, None, None)


if __name__ == "__main__":
  # Use a mutable container so the SIGTERM handler can update state without
  # relying on `nonlocal` (which is only valid for enclosing function scopes).
  sigterm_received = {"value": False}

  def _sigterm_handler(signum: Any, frame: Any) -> None:
    """
    Internal helper to handle sigterm handler.

    Args:
      signum (Any): Signum passed to this helper.
      frame (Any): Frame passed to this helper.

    Returns:
      None

    Raises:
      SystemExit: Raised when ``_sigterm_handler`` hits a ``SystemExit``
      failure path.

    Examples:
      >>> _sigterm_handler(None, None)  # doctest: +SKIP
    """
    sigterm_received["value"] = True
    shutdown_requested[0] = True
    raise SystemExit(143)

  previous_sigterm_handler = signal.getsignal(signal.SIGTERM)
  signal.signal(signal.SIGTERM, _sigterm_handler)
  try:
    set_daemon_process_title(name=SYNC_TIMEDB_PROCESS_TITLE, role="main")
    note_thread_start("main")
    from hpcperfstats.dbload.lib.python_abi_startup_log import (
      log_python_abi_startup,
    )
    from hpcperfstats.dbload.lib.sync_timedb_codon_bridge import (
      log_codon_parse_startup,
    )

    log_python_abi_startup()
    log_codon_parse_startup()
    database_startup()
    from hpcperfstats.dbload.lib.sync_timedb_jid_scope import (
      parse_sync_timedb_jid_cli_arg,
    )

    jid, jid_err = parse_sync_timedb_jid_cli_arg(sys.argv)
    if jid_err is not None:
      log_print(jid_err, flush=True)
      sys.exit(1)
    if jid is not None:
      sys.exit(run_sync_timedb_jid_ingest(jid))
    run_once, startdate, enddate = parse_sync_timedb_argv(sys.argv)
    run_sync_timedb_supervisor_from_parsed(run_once, startdate, enddate)
    if shutdown_requested[0]:
      sys.exit(143)
  except DatabaseUnavailableExit:
    sys.exit(2)
  except MultiprocessingWorkerExitError as exc:
    from hpcperfstats.dbload.lib.multiprocessing_pool_health import (
      hard_exit_pool_worker_error,
    )

    hard_exit_pool_worker_error(exc)
  finally:
    signal.signal(signal.SIGTERM, previous_sigterm_handler)
    # Best-effort cleanup + parent notification when SIGTERM is received.
    if sigterm_received["value"]:
      try:
        close_old_connections()
        connections.close_all()
      except Exception:
        pass
      with suppress(Exception):
        send_sigchld_to_parent()
    signal.signal(signal.SIGTERM, previous_sigterm_handler)

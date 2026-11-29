"""
In-worker memory release, RSS roof check and raw-byte admit budget for
ingest.

Attributes:
  PEAK_CGROUP_PER_RAW_FILE_BYTE: Design peak cgroup bytes per in-flight
    raw ``st_size`` byte (admit budget = tree RSS roof / this; default 1.0).
  _MIB_BYTES: Bytes in one mebibyte (``1024 * 1024``).
  _LIBC: Cached ``ctypes.CDLL("libc.so.6")`` handle for malloc_trim.
"""

from __future__ import annotations

import contextlib
import ctypes
from typing import Any

# Design peak cgroup bytes per in-flight raw ``st_size`` byte. Ingest admit
# budget = tree RSS roof / this. Was 2.5 (thread-era whole-file heap); streaming
# parse + Codon (hpcperfstats02 2026-10-22) showed ~0.2x anon vs raw while
# skip_budget_bytes underfilled the pool — lowered to 1.0 (budget ≈ roof).
# Headroom / file-cache gates remain the shared-cgroup safety net.
# See docs/explanation/pipeline-concurrency.md (In-flight raw-byte admit).
PEAK_CGROUP_PER_RAW_FILE_BYTE = 1.0
_MIB_BYTES = 1024 * 1024

_LIBC: Any | None = None


def _libc_handle() -> Any | None:
  """
  Return a process-cached ``libc.so.6`` handle, or ``None`` if unavailable.

  Returns:
    Any | None: Cached ``ctypes.CDLL`` instance, or ``None``.

  Examples:
    >>> _libc_handle()  # doctest: +SKIP
  """
  global _LIBC
  if _LIBC is not None:
    return _LIBC
  try:
    _LIBC = ctypes.CDLL("libc.so.6")
  except OSError, AttributeError:
    return None
  return _LIBC


def release_spawn_pool_worker_memory() -> None:
  """
  Drop worker-local caches and return heap after any spawn pool task.

  Shared by ingest, archive, sealed-archive CLI, populate, metrics, and
  public expansion-factor pools. Ingest telemetry (task counter + RSS meta)
  is applied separately by ``sync_timedb._release_ingest_worker_memory``.

  Returns:
    None

  Examples:
    >>> release_spawn_pool_worker_memory()  # doctest: +SKIP
  """
  import hpcperfstats.dbload.lib.conf_parser as cfg
  from hpcperfstats.dbload.lib import sync_timedb_host_itimes
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    clear_daily_archive_members_cache,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    clear_worker_stage,
  )

  sync_timedb_host_itimes.reset_host_itimes_caches()
  clear_daily_archive_members_cache()
  if cfg.get_sync_ingest_malloc_trim_after_file():
    release_heap_under_pressure()
  clear_worker_stage()


def release_heap_under_pressure() -> None:
  """
  Run a full ``gc.collect()`` then ``malloc_trim(0)`` in this process.

  Stop-the-world on free-threaded CPython, so the orchestrator calls it only
  once ingest has drained under RSS pressure. Ignores the INI per-file trim
  flag; the per-file path in :func:`release_spawn_pool_worker_memory` still
  honors it.

  Returns:
    None

  Examples:
    >>> release_heap_under_pressure()  # doctest: +SKIP
  """
  import gc

  gc.collect()
  libc = _libc_handle()
  if libc is not None:
    with contextlib.suppress(AttributeError):
      libc.malloc_trim(0)


def compute_ingest_inflight_raw_bytes_budget() -> int:
  """
  Return max sum of in-flight raw ``st_size`` bytes for ingest admit.

  Equals ``tree_rss_limit_bytes / PEAK_CGROUP_PER_RAW_FILE_BYTE``.
  When effective roof MiB is ``0`` (pct 0 or unknown ``memory.max``), return ``0``.

  Returns:
    int: Budget in bytes, or ``0`` when the tree RSS roof is disabled.

  Examples:
    >>> compute_ingest_inflight_raw_bytes_budget()  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib import process_memory as pm

  tree_limit_mib = int(pm.effective_process_tree_rss_limit_mib())
  if tree_limit_mib <= 0:
    return 0
  return int(
    (tree_limit_mib * _MIB_BYTES) / float(PEAK_CGROUP_PER_RAW_FILE_BYTE),
  )


def can_admit_ingest_raw_bytes(
  inflight_bytes: int,
  size: int,
  budget_bytes: int,
) -> bool:
  """
  Return True when a raw file of ``size`` may join in-flight ingest.

  When ``budget_bytes <= 0`` the gate is off. A file larger than the budget
  is admitted only when nothing else is in flight (alone-oversized progress).

  Args:
    inflight_bytes (int): Sum of ``st_size`` already admitted.
    size (int): Candidate file on-disk size in bytes.
    budget_bytes (int): Admit ceiling from
      :func:`compute_ingest_inflight_raw_bytes_budget`.

  Returns:
    bool: True when the candidate may be submitted.

  Examples:
    >>> can_admit_ingest_raw_bytes(0, 10, 100)
    True
    >>> can_admit_ingest_raw_bytes(90, 20, 100)
    False
    >>> can_admit_ingest_raw_bytes(0, 200, 100)
    True
  """
  budget = int(budget_bytes or 0)
  if budget <= 0:
    return True
  cur = max(0, int(inflight_bytes or 0))
  need = max(0, int(size or 0))
  if cur + need <= budget:
    return True
  return bool(cur == 0 and need > budget)


def ingest_rss_over_limit(rss_bytes: int | None, limit_mib: int) -> bool:
  """
  Return True when supervisor RSS has reached the process-tree RSS roof.

  Ingest workers are threads in the supervisor process, so heap growth cannot
  be reclaimed by retiring a worker; crossing the roof holds ingest admit and
  triggers one :func:`release_heap_under_pressure` once ingest has drained.
  Fails open when the roof is disabled (``limit_mib <= 0``) or RSS is
  unreadable.

  Args:
    rss_bytes (int | None): Supervisor resident set size in bytes, or
      ``None``/``0`` when unreadable.
    limit_mib (int): Roof from
      :func:`process_memory.effective_process_tree_rss_limit_mib`; ``0`` means
      disabled.

  Returns:
    bool: True when ``rss_bytes`` is at or above the roof.

  Examples:
    >>> ingest_rss_over_limit(60 * 1024 * 1024, 50)
    True
    >>> ingest_rss_over_limit(60 * 1024 * 1024, 0)
    False
  """
  if int(limit_mib or 0) <= 0:
    return False
  return int(rss_bytes or 0) >= int(limit_mib) * _MIB_BYTES

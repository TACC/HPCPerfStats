"""
Thread roles and day_close stage names of the sync_timedb pipeline.

One source for the role names set at ``set_thread_role`` /
``thread_role=`` / thread-name call sites and for the ordered day_close
stage names logged as ``stage_enter`` / ``stage_exit``. The live smoke
component registry and its drift test compare against these tuples.
Standard library only: no import of another sync_timedb module.

Attributes:
  SYNC_TIMEDB_THREAD_ROLES: Every thread role sync_timedb code sets itself
    (log role ``[sync_timedb:thread:<role>]`` or thread name prefix).
  EXTERNAL_THREAD_ROLES: Roles set by shared libraries the pipeline runs
    (``zstd_cli``, ``print_utils``, ``multiprocessing_pool_health``,
    ``process_title``); those libraries do not import this module.
  DAY_CLOSE_STAGES: day_close stage names in pipeline order.
"""

from __future__ import annotations

SYNC_TIMEDB_THREAD_ROLES: tuple[str, ...] = (
  "main",
  "ingest-coordinator",
  "ingest-pool",
  "ingest-write-pool",
  "append-coordinator",
  "archive-pool",
  "archive-seal",
  "archive-validation",
  "archive-discovery",
  "populate-pool",
  "reconstruct-coordinator",
  "day-close-coordinator",
  "day-close",
  "day-raw-removal",
  "day-raw-removal-verify",
  "sealed-map-rebuild",
  "integrity-sweep",
  "space-release",
  "discover-bg",
  "gz-gate-stream-watch",
  "job-store-persist",
  "sidecar-persist-file_complete_ingest_mark",
  "sidecar-persist-zero_host_ingest_mark",
  "sealed-archive-pool",
)

EXTERNAL_THREAD_ROLES: tuple[str, ...] = (
  "daily-tar-restore-renew",
  "hps-log-drain",
  "idle-pool-recover",
  "worker",
)

DAY_CLOSE_STAGES: tuple[str, ...] = (
  "migrate_legacy_gz",
  "complete_check",
  "disk_remaining_raw",
  "pre_seal_verify",
  "wait_on_ingest",
  "reconcile_merge",
  "dedupe",
  "no_tar_handoff",
  "raw_delete_pre_seal",
  "seal",
  "post_seal_verify",
  "raw_delete",
  "tar_drop",
)

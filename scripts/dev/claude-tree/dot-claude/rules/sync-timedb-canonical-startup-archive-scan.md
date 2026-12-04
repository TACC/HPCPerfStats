---
paths:
  - "hpcperfstats/dbload/lib/sync_timedb_startup_*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_startup_*/**/*.py"
  - "hpcperfstats/dbload/sync_timedb*.py"
---
# sync_timedb canonical startup archive scan

sync_timedb startup runs no archive snapshot; the queue orchestrator boot discover is the only startup archive walk

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

**Production coordinator** is **`run_sync_timedb_queue_orchestrator`** (`sync-timedb-queue-orchestrator-contract.mdc`). Dual CLI ``backlog``/``current``, a janitor startup heavy pass, and a MainThread boot snapshot before ingest do not exist. Empty job-store sidecars ≠ caught up — **reconstruct** from disk + Timescale + marks, then **stream** **`fdfind`/`fd -X` GNU `stat`** into ingest `ZADD` (`sync_timedb_job_discover` / `sync_timedb_job_reconstruct`). **No GNU `find -printf` fallback.**

Boot builds no `build_archive_maintenance_snapshot` and ingest waits on no snapshot. Do **not** rewire production ingest to wait on a startup snapshot, a heavy maintenance pass or `handoff_priority_paths`.

## Boot sequence (`run_sync_timedb_queue_orchestrator`)

Under the exclusive `archive_dir` flock, in order:

1. `ensure_persistence_contract`, job store and members store, `snapshot_dead_end_sidecars`, `restore_restorable_quarantines`.
2. `recover_all_interrupted_appends`, then `sweep_dead_archive_scratch(..., boot=True)`.
3. `steal_dead_owner_leases`, `_reap_stale_inflight`, `rebuild_day_remainders_from_job_store`, `_normalize_queued_ingest_scores`.
4. Ingest pool, ingest write stage, `PopulatePoolController.start()`.
5. Enqueue the incremental-rescan discover identity, then the whole-archive identity (`_BOOT_FULL_DISCOVER_PENDING`), and `_submit_background_discover` onto the one-worker `discover-bg` executor; log `queue_orchestrator boot discover submitted`.
6. Start the coordinator threads; ingest fill begins without waiting for the walk.

## Canonical modules

| Concern | Location |
|---|---|
| Production discover / reconstruct | `sync_timedb_job_discover.py`, `sync_timedb_job_reconstruct.py`, `sync_timedb_queue_orchestrator.py` |
| Day-close remaining-raw map (not a boot step) | `build_remaining_raw_stats_by_daily_gz` → `build_archive_maintenance_snapshot` in `sync_timedb_archive_maint.py` |

## Required behavior

- **Streaming discover:** enqueue ingest jobs as paths arrive; do not wait for full-tree collect before the first `ZADD`.
- **Brownfield reconstruct:** on empty or incomplete job-store sidecars, classify from disk+DB and enqueue incomplete identities only (skip already-complete).
- **Day-close:** filesystem remaining-raw empty **and** `sync_day_close_min_age_hours`; not gated on a startup snapshot.
- **Ingest is not gated** on day_close completion (`TQ-09`).

## Forbidden patterns

- Dual-run of `run_sync_timedb_supervisor_loop` / `ArchiveJanitor` beside the queue orchestrator.
- Treating empty job-store sidecars as “caught up.”
- Restoring oldest-day **chunk gate** / `handoff_priority_paths` as production discover.
- Parallel full-tree boot walks from multiple coordinators, or a boot snapshot build on MainThread.

## Overlap

- Coordinator laws: **`sync-timedb-queue-orchestrator-contract.mdc`**
- Day-close A laws: **`sync-timedb-archive-janitor-contract.mdc`**
- Battery: **`sync-timedb-change-regression-gate.mdc`**

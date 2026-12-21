---
paths:
  - "hpcperfstats/dbload/lib/**"
  - "hpcperfstats/dbload/lib/multiprocessing_pool_health.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*/**/*.py"
  - "hpcperfstats/dbload/sync_timedb*.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
---
# sync_timedb day-close / cold-path contract

Day-close / cold-path worker contracts for sync_timedb (A invariants; B tick coordinator retired)

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Production coordinator is `run_sync_timedb_queue_orchestrator` (`.claude/rules/sync-timedb-queue-orchestrator-contract.md`). The B `ArchiveJanitor` tick / debt / handoff / chunk-gate coordinator is retired - do not restore it, dual-run it, or treat two-queue thread prose as law.

This rule keeps A cold-path worker contracts used by day_close threads and shared archive helpers.

## Hot vs cold (intent)

| Path | Owns | Mechanism today |
| --- | --- | --- |
| Hot | Discover -> ingest -> append -> populate | Orchestrator + thread pools + in-process job/members stores |
| Cold | Seal -> verify -> raw delete -> tar-drop | Orchestrator day_close jobs on threads (`sync_day_close_max_inflight`) |

Legacy `.tar.gz` migration is the day_close stage `migrate_legacy_gz` (`.claude/rules/sync-timedb-lock-and-archive-contract.md`, Day-close cold path), not a janitor tick.

Ingest is never gated on day-close completion. Day-close waits for filesystem remaining-raw empty and a seal-quiet day (`sync_seal_quiet_hours` since the last append and no append work held; under space pressure a day `sync_space_pressure_seal_min_age_days` past its end skips the wait).

## Canonical modules (keep)

| Concern | Location |
| --- | --- |
| Orchestrator / day_close enqueue | `sync_timedb_queue_orchestrator.py` |
| DB-before-archive gate | `sync_timedb_ingest_readiness.py` |
| Open-tar membership authority | `get_mutable_tar_authority_member_map` in `sync_timedb_archive_helpers.py` |
| Yield / defer vs hot path | `sync_timedb_day_close_cooperation.py` |
| Per-day raw removal | `sync_timedb_day_raw_removal.py` -> `DayRawRemovalCoordinator` |
| Single-flight populate | `sync_timedb_archive_members_store.py` / populate-pool threads |
| Append unseal | `ensure_daily_tar_restored_for_append` (`.claude/rules/sync-timedb-lock-and-archive-contract.md`) |

## Required A laws

1. Seal -> verify -> delete -> tar-drop order; shrink guard; fail-closed restore; safe decompress temp + `tar tf` + replace.
2. Open mutable `.tar` is membership authority when present - not a warm members-store map alone (`AR-06`).
3. No append/delete without DB readiness / marks (`.claude/rules/sync-timedb-db-before-archive-contract.md`).
4. Path-level recheck before `os.remove` (the seal quiet period is not enough alone).
5. Hot wins flock: day_close defers/yields via `sync_timedb_day_close_cooperation` when ingest/populate needs the tar (`.claude/rules/sync-timedb-hot-path-janitor-lock-priority.md`).
6. One sealed decompress per day per site during populate (`RD-01`); restore uses exclusive owner-token lease.
7. Anti-workaround: do not invent handoff/chunk-gate products to compensate for missed discover/enqueue - fix the failing stage's completion predicate (`.claude/rules/sync-timedb-queue-orchestrator-contract.md`).

## Retired B (do not restore)

- `run_sync_timedb_supervisor_loop`, `ArchiveJanitor` tick/debt/heap, `handoff_priority_paths`, oldest/youngest chunk gate, dual CLI `backlog`/`current`, proximity heartbeat, janitor candidate-report stall watchdogs as coordinator, post-chunk hygiene scheduler.

## Overlap

- Coordinator laws: `.claude/rules/sync-timedb-queue-orchestrator-contract.md`
- Locks / unseal: `.claude/rules/sync-timedb-lock-and-archive-contract.md`
- Hot-path yield: `.claude/rules/sync-timedb-hot-path-janitor-lock-priority.md`
- Populate I/O: `.claude/rules/sync-timedb-ingest-pool-io-coordination.md`
- Battery: `.claude/rules/sync-timedb-change-regression-gate.md`

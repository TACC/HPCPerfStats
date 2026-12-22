---
paths:
  - "hpcperfstats/dbload/lib/**"
  - "hpcperfstats/dbload/lib/file_locking.py"
  - "hpcperfstats/dbload/lib/multiprocessing_pool_health.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*/**/*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_archive*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_archive_helpers.py"
  - "hpcperfstats/dbload/lib/sync_timedb_archive_members_coord.py"
  - "hpcperfstats/dbload/lib/sync_timedb_archive_members_store.py"
  - "hpcperfstats/dbload/lib/sync_timedb_populate_pool.py"
  - "hpcperfstats/dbload/lib/zstd_cli.py"
  - "hpcperfstats/dbload/sync_timedb*.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
  - "hpcperfstats/tests/test_sync_timedb_archive.py"
  - "hpcperfstats/tests/test_sync_timedb_archive_members_store.py"
---
# sync_timedb hot-path day_close lock priority

Ingest hot path wins over day_close fnctl locks; defer, yield, and daily tar restore exception

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Law: ingest/populate/append is the hot path; day_close seal/dedupe/delete/tar-drop is the cold path. Cold-path work defers before write and cooperatively yields mid-mutation when ingest signals need the same daily tar after a cold-path-first lock - except daily tar restore from sealed (missing or corrupt `.tar`), where restore runs to completion under an exclusive owner-token lease (store compare-and-clear) and populate waits on `daily_tar_restore`. Non-owner clears are forbidden. Day-close is single-flight per tar (orchestrator leases). A day_close worker that loses the restore race defers (`reason=daily_tar_restore`) instead of blocking a slot for the full decompress. Append dispatch must skip restore-blocked calendar days so other days drain; restore ownership stays on the decompress owner.

Operator signature of the dual-write bug: two concurrent `zstd -d -o …/{day}.tar.decomp.tmp` processes (materialize-to-tar). That is not members-store populate - populate uses `zstd -d -c` (stdout pipe) under the populate lock.

## Required patterns

| Mechanism | Module |
| --- | --- |
| `daily_tar_janitor_mutation_should_defer` | `sync_timedb_day_close_cooperation.py`; its caller is the day_close `migrate_legacy_gz` stage (`_day_close_migrate_legacy_gz`, `phase="migrate_legacy_gz"`) |
| `day_close_yield_requested` + `DayCloseYieldError` | `sync_timedb_day_close_cooperation.py`; orchestrator `_run_day_close_job` returns `yielded` and requeues |
| `try_file_write_lock` (context manager, non-blocking; contended -> `TimeoutError`) | `file_locking.py` |
| Sticky yield reclaim backoff (`JanitorDeferTracker`, orchestrator `_DAY_CLOSE_YIELD_BACKOFF`) | `sync_timedb_day_close_cooperation.py` |
| `ingest_tar_hot` occupancy | `sync_timedb_archive_members_store.py` |
| `try_acquire_daily_tar_restore` / owner-token `clear_daily_tar_restore_in_progress` | `sync_timedb_archive_members_coord.py` |
| Restore serialize + `{tar}.decomp` file lock | `zstd_cli.py` `decompress_compressed_to_tar` |
| In-operation yield polls (5s) in dedupe + zstd Popen | `sync_timedb_archive_helpers.py`, `zstd_cli.py` |

## Logs (operator grep)

Only these lines are emitted; grep for them, not for other `defer` / `wait` phrasings:

- `janitor: day_close defer tar=… phase=raw_delete reason=write_lock_contended path=…` (`sync_timedb_day_raw_removal.py`)
- `janitor: day_close defer tar=… phase=migrate_legacy_gz reason=…` (`log_janitor_day_close_defer` from the `migrate_legacy_gz` stage, rate limited per tar to one line per `JANITOR_DEFER_LOG_INTERVAL_S` with `suppressed_n=`, per `.claude/rules/sync-timedb-anti-log-spam.md`; regression `test_janitor_defer_log_is_rate_limited`): reason `daily_tar_restore`, `ingest_tar_hot`, `populate_active`, `inflight_append`, `delete_disqualified` or `write_lock_contended`; every deferred claim logs a `stage_exit … result=yielded` line with the same reason
- `queue_orchestrator day_close stage_exit day=… stage=migrate_legacy_gz result=yielded reason=…`: the defer reasons above, plus `seal_workers_below_2` (with one rate-limited `queue_orchestrator migrate_legacy_gz wait reason=seal_workers_below_2 archive_seal_parallel_workers=N`), `full_discover_pending`, `raw_listing_failed:<EXC>`, `migrate_single_flight`, `seal_slot_busy`, `env:ENOSPC`, `write_lock_contended` (the stage's own tar or gz lock) and the mid-stream poll reasons `ingest_tar_hot` / `populate_active`; none bumps attempts
- `queue_orchestrator day_close stage_exit day=… stage=… result=yielded reason=…` (`_run_day_close_job`): the one line for every yield. `check_day_close_yield_or_continue` and `day_close_yield_requested` log nothing; a hot-path poll raises `DayCloseYieldError` (reason `ingest_tar_hot` or `populate_active`), and the job's handler logs it with the stage it was in. Stage-level reasons: `wait_on_ingest`, `full_discover_pending`, `unarchived_raw`, `unarchived_raw_gate`, `seal_slot_busy`, `env:ENOSPC` (seal space admission refused), `stall_confirmed` (reconcile merge progress stall)
- `queue_orchestrator day_close vacate day=… identity=… outcome=yielded held_s=…`, rate-limited per day (`DAY_CLOSE_CLAIM_VACATE_LOG_INTERVAL_S`, `suppressed_n=`); the claim itself logs nothing
- `queue_orchestrator day_close wait_on_ingest skip_yield day=… reason=phase_done_sealed|append_idle` when the job continues instead of yielding
- `janitor: day_close pre_seal_verify tar_restore begin|done day=…`
- `archive: daily_tar_restore begin day=… reason=… caller=…` and `archive: daily_tar_restore end day=… ok=yes|no reason=…` (`sync_timedb_archive_members_coord.py`; reason `missing_tar` by default) - at most one begin per day until matching owner `end`
- `INFO: archive_job soft_skip day=… reason=daily_tar_restore`
- Classify zstd: `zstd -d -c` = populate (expected multi-day parallelism across days); `zstd -d -o …decomp.tmp` = restore (at most one process site-wide per calendar day)

## Starvation

There is no defer cap: day_close never proceeds while the hot path holds its tar.
Starvation is bounded because day_close runs only for a seal-quiet day (no append or ingest work held, `sync_seal_quiet_hours` since its last append) and every holder it yields to is itself bounded:

- Job entry and `wait_on_ingest` (`_day_close_append_or_hot_active`): yield only for this day's append remainder, `archive_append_inflight`, a populate owner (`archive_members_populate_owner_active_for_day`), or ingest jobs that resolve to the day. A leftover `ingest_tar_hot` or a complete members map is not a holder (H20a, H20d).
- Mid-mutation poll (`check_day_close_yield_or_continue` every `DAY_CLOSE_YIELD_POLL_SECONDS` inside the dedupe rewrite, union rebuild and seal compress): yields on `ingest_tar_hot` or a populate owner. A waiter's `populate_wait` is cleared in its `finally` after the bounded populate wait, and the populate worker clears `populate_enqueue`. There is no sticky yield signal: a poll yields only while one of those holders is live.
- Reclaim backoff: a `yielded` outcome requeues without an attempt bump; `JanitorDeferTracker.record_yield_backoff` holds the identity off for `WRITE_LOCK_BACKOFF_BASE_S` doubling to `WRITE_LOCK_BACKOFF_MAX_S` so claim/vacate cannot busy-wait, and `clear_tar` resets it on `complete`.

Ingest stall defer still treats a complete map as stall-safe via `shows_progress`.
Tests: `test_sync_timedb_day_close_cooperation.py::test_day_close_yield_ends_when_populate_waiter_times_out`, `test_sync_timedb_day_close_cooperation.py::test_janitor_yield_backoff_schedule_and_clear`, `test_sync_timedb_queue_orchestrator.py::test_day_close_stale_ingest_tar_hot_does_not_forever_yield`, `test_sync_timedb_queue_orchestrator.py::test_day_close_kick_set_ingest_tar_hot_does_not_forever_yield`.

## Overlap

- Coordinator: `.claude/rules/sync-timedb-queue-orchestrator-contract.md`
- Cold-path A laws: `.claude/rules/sync-timedb-archive-janitor-contract.md` (day-close workers; B tick retired)
- Populate: `.claude/rules/sync-timedb-ingest-pool-io-coordination.md`
- Locks / unseal: `.claude/rules/sync-timedb-lock-and-archive-contract.md`

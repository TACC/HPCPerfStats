---
paths:
  - "hpcperfstats/dbload/lib/**"
  - "hpcperfstats/dbload/lib/multiprocessing_pool_health.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*/**/*.py"
  - "hpcperfstats/dbload/lib/zstd_cli.py"
  - "hpcperfstats/dbload/sync_timedb*.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
  - "hpcperfstats/tests/test_sync_timedb*.py"
---
# sync_timedb no internal wall timers

Forbid internal sync_timedb wall soft-kills; require progress kinds + idle kill/yield

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Scope: `sync_timedb` ingest/archive/discover/pool paths only. Do not unify with metrics `metrics_run_stall_timeout_s` in this rule.

## Law

1. No internal wall soft-kill of own work - not even as INI-rearmable fallbacks. Forbidden: per-file SIGALRM wall budgets, monotonic deadline soft-kill from size-proportional timeouts, pool imap exit-124 driven by poll-count x timeout_max, `subprocess.run(..., timeout=N)` as the sole guard on long tar/zstd/pax/find work, absolute `populate_max` kill of waiting populate.
2. Progress + idle kill/yield required for long I/O and subprocesses. Semantic progress only:
   - byte/size - tar append, zstd compress/decompress out
   - unit - lines parsed, rows flushed, members sealed, find lines
   - Liveness alone (PID alive) never resets the idle clock
3. No timers, so nothing to suspend - no `SIGALRM`, `setitimer` or `signal.alarm` is armed anywhere in production (pinned by `test_sync_timedb_ingest_file_timeout.py::test_no_timer_or_idle_suspend_helper_exists` and the `_run_ingest_timed` no-`setitimer` tests). The ingest idle check (`sync_ingest_stall_idle_s`) runs at progress checkpoints, not on a clock: `record_ingest_progress(units)` (`sync_timedb_ingest_progress.py`) restarts the window when the counter advanced and raises `idle_stall` when it did not and the window has passed. The stats-file read checkpoint (`_maybe_raise_ingest_read_deadline`) passes bytes read; each DB write batch calls `_note_ingest_write_progress` (progress, never a check). Never touch progress and then check in the same checkpoint: that measures zero idle time and the check can never fire (pinned by `test_sync_timedb_ingest_idle_stall.py`). Because only an advancing checkpoint or a write batch resets the window, a long single write or a wait is never charged as idle, and each wait carries its own bound:
   - flock wait - `file_write_lock` / `file_read_lock_wait` `timeout_seconds` (`READ_WAIT_TIMEOUT_SECONDS`, 60 s); tar populate uses `sync_archive_members_populate_max_seconds` when above 0, else `sync_archive_members_fnctl_read_lock_timeout_seconds`; day_close takes `try_file_write_lock` (non-blocking) and defers.
   - members-store populate wait - `SyncTimedbArchiveMembersStore.wait_for_complete` (`populate_max_seconds`, else `populate_wait_max_seconds`, else 30 s) returns `None`; the caller raises `ArchiveMembersStoreUnavailableError` and the drain requeues through `_requeue_bounded_without_attempt_bump`.
   - restore lease wait - `wait_for_daily_tar_restore_before_populate` polls to a `_populate_max_seconds()` deadline (30 s default) and WARNs; append dispatch soft-requeues a restore-held day.
   - day_close yield - cooperative `yielded` return plus `JanitorDeferTracker` backoff (`WRITE_LOCK_BACKOFF_BASE_S` doubling to `WRITE_LOCK_BACKOFF_MAX_S`), never a blocking wait.
   - subprocesses - `run_subprocess_with_progress` idle kill (law 4).
   - shutdown drain - the restore decompress, its `tar tf` verify and the day_close seal compress read the process shutdown flag once per poll (`stop_requested=shutdown_stop_requested`; the blocking seal through `_run_zstd_until_shutdown`), kill the child's process group and raise `SubprocessStopped`; a flag read, not a timer. Other long children (sealed `zstd -dc | tar tf -`, `zstd -t`, sealed scans, clone-append `dd`, union append, sealed extract) are known drain blockers (`docs/reference/sync-timedb-state-machine.md`, shutdown stop). Test: `test_progress_stop_predicate_kills_process_group`.
   - restore resume checkpoint - one `fdatasync` of the restore partial per `_RESUME_CHECKPOINT_BYTES` or `_RESUME_CHECKPOINT_POLLS` polls, skipped once the shutdown flag is set (a device wait bounded by the bytes written since the previous checkpoint).

   A new wait class states its own bound here; it never adds a timer.
4. Subprocess kill contract - `start_new_session` / process group -> SIGTERM -> grace -> SIGKILL -> reap; never leave exclusive flock held across kill without `finally`. Prefer `run_subprocess_with_progress` in `sync_timedb_progress_io.py`.
5. Pool reclaim - dead worker / packed `idle_stall` / registry no-progress only. Do not restore `stall_abort_polls_for_paths` max_s fallback walls.
6. External timeouts OK - Postgres `statement_timeout`, job-store lease deadline, contention wait budgets, shutdown drain.

## Progress log SOP

Greppable shape:

```text
progress stage=… path=… advancing=true|false idle_s=… last_progress=… metric=bytes|lines|members
```

Cadence (`log_progress_sop` in `sync_timedb_progress_io.py`): per stage and path, `advancing=true` and `advancing=false` are rate-limited on separate clocks. `advancing=true` logs at the stage's first and last line (callers pass `force=True`: `run_subprocess_with_progress` for `zstd_decompress` / `tar_append_copy`, the seal `zstd_compress` loop, the `find_stats` walk) and at most once per `_PROGRESS_ADVANCING_LOG_INTERVAL_S` in between; `advancing=false` logs at most once per `_PROGRESS_LOG_MIN_INTERVAL_S` and is never held back by a recent `advancing=true` line, so a stall shows without waiting for the advancing interval. Thinning is log-only: the idle clock and the idle kill still see every checkpoint. Test: `test_f2_row3_advancing_true_thinned_false_kept` (`test_sync_timedb_no_timers_progress.py`).

## Day-close stage heartbeat (a progress checkpoint, not a timer)

The census `dc_stage=<day>:<stage>:<age_s>:<idle_s>` comes from `sync_timedb_liveness`: a day-close worker enters each stage through `stage_mark` (via `_stage_mark`), stage work loops call `stage_heartbeat` when they advance (seal, dedupe, merge and migrate yield polls; day raw removal verify and delete loops, by day from helper threads), the day_close seal (`seal` stage and post-delete reseal, `_seal_one_daily_tar`) is wrapped by `_seal_stage_heartbeat`, a watcher thread that every `_PROGRESS_LOG_MIN_INTERVAL_S` beats the tar's day only when the temp `.zst` size or the `/proc` `rchar`+`wchar` of the seal thread or a child it started (the equivalence scan's `zstd | tar tvf`, `zstd -t`, `tar tf`, the blocking `_run_zstd_until_shutdown` compress) grew (that compress stays non-cooperative: no yield poll, no progress idle kill, by user decision 2026-12-02, and only the shutdown flag stops it; hpcperfstats02 2026-12-02: `SYNC-STAGE-STUCK-SEAL idle 14426s` for a healthy 2.6 TB seal), and `_run_day_close_job` is wrapped by `clears_day_close_stage`, which calls `stage_clear` in `finally`. `coord_idle_s=` is the same idea per coordinator loop (`coord_beat` first in each loop iteration). The whole job also runs under `_seal_stage_heartbeat` through `_beats_on_job_io`, so a long listing or scan that reads at least `JOB_IO_BEAT_MIN_BYTES` per interval counts as progress. A stage idle for `STAGE_STALL_S` opens its seal slot and day_close place to the next day (`_release_stalled_day_close_slots`). Both are read-only indicators: they arm no timer, kill nothing and make no job yield; the 60 s census only reports the age of the last beat. A new long stage loop calls `stage_heartbeat` where it makes progress, never on a clock. Tests: `test_dc_stage_heartbeat_from_yield_poll_and_raw_removal`, `test_dc_stage_seal_blocking_compress_heartbeats_the_day`, `test_dc_stage_seal_equivalence_scan_heartbeats_the_day`, `test_dc_stage_seal_blocking_compress_never_yields_to_ingest_hot`, `test_dc_stage_cleared_when_the_day_close_job_raises`, `test_health_token_coord_beat_is_first_in_every_coordinator_loop` (`test_sync_timedb_queue_orchestrator.py`).

## Allowed non-blocking timeouts

`async_result.get(timeout=0)`, short join/reap waits, poll intervals - these are not work soft-kill walls.

## Overlap

- `.claude/rules/sync-timedb-queue-orchestrator-contract.md` - idle stall soft-kill; submit-age abandon retired
- `.claude/rules/runtime-resource-and-metrics-safety.md` - rewrite stale SIGALRM / stall-abort wall prose when touching that rule
- `.claude/rules/sync-timedb-change-regression-gate.md` - battery required

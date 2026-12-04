---
paths:
  - "hpcperfstats/dbload/lib/sync_timedb_archive_helpers.py"
  - "hpcperfstats/dbload/lib/sync_timedb_archive_members_coord.py"
  - "hpcperfstats/dbload/lib/sync_timedb_archive_members_store.py"
  - "hpcperfstats/dbload/lib/sync_timedb_populate_pool.py"
  - "hpcperfstats/dbload/lib/sync_timedb_queue_orchestrator.py"
  - "hpcperfstats/dbload/sync_timedb*.py"
  - "hpcperfstats/tests/test_sync_timedb_archive.py"
  - "hpcperfstats/tests/test_sync_timedb_archive_members_store.py"
  - "hpcperfstats/tests/test_sync_timedb_queue_orchestrator.py"
---
# sync_timedb Anti Log Spam

Hot wait/poll/retry/defer INFO must be rate-limited with suppressed_n= (never bare log_print in loops)

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

## Law

INFO/WARN on **hot wait / poll / retry / defer** paths that can fire **per worker** or **per poll** must use **rate-limiting** and append **`suppressed_n=`** when prior emissions were suppressed. **Never** bare `log_print` / `logger.info` inside those loops.

Prefer a **shared in-process limiter** when N threads (ingest-pool / populate waiters / main) share the same calendar day — process-local intervals in each thread still emit ~N lines per window.

Canonical helper: `_rate_limited_day_info_log` (+ day-specific wrappers) in `sync_timedb_archive_members_coord.py`. Claiming a day_close job logs nothing; its one line is the vacate (`queue_orchestrator day_close vacate day= identity= outcome= held_s=`, `held_s` = seconds from claim to vacate), and a cooperative ``yielded`` vacate uses the same helper via `_day_close_log_vacate_if_allowed` in `sync_timedb_queue_orchestrator.py` (`DAY_CLOSE_CLAIM_VACATE_LOG_INTERVAL_S`). Do not restore a per-claim INFO line.

**Deliberate INFO (not spam):** `reconstruct-coordinator` **600s** `queue_orchestrator progress day=` / `status` rollup (`sync_timedb_progress_report.py`) and single-line `archive_job_done` are intentional operator surfaces — do not rate-limit those. Do **not** restore per-batch `Archive/delete gate: skipped`, per-job `handoff_to_ingest … reason=gate_skip`, or undated `queue_orchestrator idle reconstruct work=` INFO (day-line `gate_skip=` / `ingest_handoff=` / `reconstruct_enq=` / `incomplete_seen=` own that visibility). Unbroken multi-minute streams of `day_close vacate … outcome=yielded` with small `held_s=` are a **fail** signature (yield reclaim busy-wait) — after the yield-spin fix expect rate-limited lines + `yielded=` on 600s progress.

**Deliberate once-per lines (not spam):** `queue_orchestrator boot_ready` (once per process, after `boot discover submitted`), `queue_orchestrator thread_start role=` (once per role per process, `sync_timedb_liveness.note_thread_start` under a lock) and the `ACTION_REQUIRED kind=` prefix (`action_required_tag`; it tags the four operator-action lines and keeps their existing rate limits) are INFO by design: the deploy smoke reads them. Do not rate-limit them further, and do not add a second per-thread or per-boot line beside them.

**Write-behind failures:** `ERROR: write-behind write failed name= fail_n= err=` logs at most once per writer per `interval_s` through the shared `_log_once_per_key` (next line carries `suppressed_n=`), and the retry waits `interval_s * 2**min(fail_n, MAX_BACKOFF_EXP)` (`sync_timedb_write_behind.py`); a failing write never retries in a tight loop. Tests: `test_failing_write_retries_at_backoff_cadence_not_spinning`, `test_failing_write_logs_one_error_per_interval_with_suppressed_n` (`test_sync_timedb_write_behind.py`).

## Log-noise keep rule

A line stays at INFO only when a named use needs it: a signature in `tests/sync_smoke/signatures.py`, a tier check, a deliberate INFO surface above, or once-per-boot diagnosis. Otherwise fold it (one summary line per batch, as `day raw removal deleted day= n= bytes= elapsed_s=`), turn it into a census counter (as `populate_deferred_append=`), demote it to DEBUG (as `file_complete_ingest_mark recorded`), or thin it (as progress `advancing=true`, `sync-timedb-no-timers.mdc`). Never remove an ERROR or WARN, and keep `suppressed_n=` on rate-limited lines. Every removed fact stays in a sidecar, a paired line, a census token or a failure line, and its literal goes into `REMOVED_LINES` in `tests/sync_smoke/signatures.py` in the same commit.

## Motivating regression (RC-ER, 2026-07-29)

A bare `log_print` of a populate-wait defer in `wait_for_complete_members` fired on every retry while an append was inflight, so concurrent ingest-pool waiters wrote tens of identical INFO lines per second. Populate waits block in `SyncTimedbArchiveMembersStore.wait_for_complete` (bounded by `populate_max_seconds`, else `populate_wait_max_seconds`, else 30 s) and log nothing per poll; the append-inflight defer logs nothing either and is counted (`_note_append_inflight_defer`) into the census token `populate_deferred_append=` (defers since the previous census line). Do not restore a per-defer INFO line.

## Required tests (same task)

When adding or changing a rate-limited hot-path line, add a test that drives many trips and asserts at most one INFO per interval with `suppressed_n=` on the next one. Existing examples:

- `test_rate_limited_day_info_log_prunes_stale_days` (`test_sync_timedb_archive.py`)
- `test_day_close_claim_vacate_yield_log_rate_limited`, `test_f2_row4_vacate_carries_claim_fields_and_held_s` (`test_sync_timedb_queue_orchestrator.py`)
- `test_pressure_log_rate_limited_with_suppressed_n` (`test_sync_timedb_ingest_rss_pressure.py`)
- `test_stuck_cohort_recycle_rate_limited` (`test_sync_timedb_stuck_cohort_recycle.py`)

## Overlap

- `sync-timedb-ingest-pool-io-coordination.mdc` — populate wait / append-inflight defer contracts; required-test list.
- `duplicate-threshold-helper-mandate.mdc` — three+ copy rate-limit blocks → shared `_rate_limited_day_info_log`.
- `compose-operator-terminal-commands.mdc` — do not ask operators for unfiltered pipeline firehose; rate-limited signatures keep greps usable.

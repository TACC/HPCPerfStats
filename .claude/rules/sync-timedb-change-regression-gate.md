---
paths:
  - "hpcperfstats/dbload/lib/**"
  - "hpcperfstats/dbload/lib/multiprocessing_pool_health.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*/**/*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_archive_dir_lock.py"
  - "hpcperfstats/dbload/lib/sync_timedb_job_discover.py"
  - "hpcperfstats/dbload/lib/sync_timedb_job_queue.py"
  - "hpcperfstats/dbload/lib/sync_timedb_job_reconstruct.py"
  - "hpcperfstats/dbload/lib/sync_timedb_queue_orchestrator.py"
  - "hpcperfstats/dbload/sync_timedb*.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
  - "hpcperfstats/tests/test_sync_timedb*.py"
  - "hpcperfstats/tests/test_sync_timedb*/**/*.py"
  - "hpcperfstats/tests/test_sync_timedb_architecture_contract.py"
  - "hpcperfstats/tests/test_sync_timedb_queue_orchestrator.py"
  - "tests/run_sync_timedb_regression_battery.sh"
---
# sync_timedb Change Regression Gate

Mandatory regression battery and long-horizon stall guards for sync_timedb changes

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Long-horizon ingest stalls (6h+ on backlog catch-up) are not caught by a 15-minute post-deploy smoke. This rule enforces pre-deploy regression and process gates so queue-orchestrator / reconstruct / day_close regressions fail in CI/agent close before production.

## Read before first edit (cross-plan intelligence)

When the task touches ingest stall, day-close, the in-process job store, or archive finalize:

1. Read `sync-timedb-queue-orchestrator-contract.md` and the live plan [sync-timedb-queue-redesign](.plans/sync-timedb-queue-redesign.plan.md) Execution slices (do not re-litigate A vs B).
2. Read [`docs/how-to/operate/verify-sync-timedb.md`](../../docs/how-to/operate/verify-sync-timedb.md) T0/T1/T2 (not T0-only on backlog sites) and the signatures in [`docs/reference/sync-timedb-stall-signatures.md`](../../docs/reference/sync-timedb-stall-signatures.md).

## Mandatory regression battery

Before marking any sync_timedb stall-related task done (and before merge on ingest/archive semantics changes):

```bash
cd HPCPerfStats && tests/run_sync_timedb_regression_battery.sh
```

- Exit code must be 0.
- Log path under `test_runs/day-close-loop-regression-battery-*.log` must appear in the closing chat turn.
- The Stop hook enforces the battery run when `sync_timedb` paths change (`hook_stop.py` -> `sync_timedb_battery_issues`).

Equivalent manual command: day-close plan Phase 1b pytest line in [`tests/run_sync_timedb_regression_battery.sh`](../../tests/run_sync_timedb_regression_battery.sh).

## Architecture + queue orchestrator tests

| Test | Module | Contract |
| --- | --- | --- |
| B-09 predicates (`discovered_incomplete`, `remaining_raw_enqueues`, `seal_quiet`, ...) | `test_sync_timedb_architecture_contract.py` | Incomplete work must enqueue ingest/append/day_close jobs |
| Flock / entry / sliding / day_close tar-drop | `test_sync_timedb_queue_orchestrator.py` | Exclusive `archive_dir` lock; sliding ingest->append; day_close not seal-only |
| Day-close space reclaim (post_seal bool, reseal, phase=done dual, vnd reopen) | `test_sync_timedb_queue_orchestrator.py`, `test_sync_timedb_day_raw_removal.py`, `tests/run_sync_timedb_day_close_soak_workflow.sh` | Oracle = status `open_tar=` / `dual_tar_zst=` decline (not `archive_done` alone); host soak default |
| `test_arch_*` battery | Phase 1b `-k` via `run_sync_timedb_regression_battery.sh` | Must stay green; no weaken/xfail without plan amend |

## Live smoke registry (same task)

The deploy smoke (`tests/run_deploy_smoke.sh`, run by `rebuild_pipeline.sh` / `rebuild_full_site.sh` at T0, T1 and T2) grades the pipeline log against two tables. A sync_timedb change keeps them in step in the same task:

- New, renamed or removed log line, census/status token or stall signature -> a row in `tests/sync_smoke/signatures.py` (`SIGNATURES`, with its doc anchor in `docs/reference/sync-timedb-stall-signatures.md` or `docs/how-to/operate/verify-sync-timedb.md`); a line taken out of the code moves its literal to `REMOVED_LINES`. Drift test: `hpcperfstats/tests/test_sync_smoke_signatures.py` (every literal emitted by a `sync_timedb*` module, every anchor exists, no doc or rule greps a removed line).
- New thread role, job kind, day_close stage or subsystem -> `SYNC_TIMEDB_THREAD_ROLES` / `EXTERNAL_THREAD_ROLES` / `DAY_CLOSE_STAGES` in `hpcperfstats/dbload/lib/sync_timedb_roles.py` and a `Component` in `tests/sync_smoke/components.py` with its progress, stall and incorrect check ids (or an `n/a:` reason). Drift tests: `test_sync_timedb_roles_drift.py` (every role-naming call site uses a listed role; every stage literal is listed) and `test_sync_smoke_components.py` (registry matches the constants and `JOB_KINDS_ALL`; the coverage gate turns an uncovered component into `SYNC-COVERAGE-<component>`, exit 3).
- A new boot role that must run at T0 goes into `REQUIRED_ROLES` (`components.py`).
- The log parser, report writer, baseline and coverage gate are the shared smoke core in `tests/smoke_core/`, also used by the listend and update_metrics smokes (`pipeline-daemon-smoke-signatures.md`); the last-exit and telemetry helpers the sync_timedb wrappers call live in `hpcperfstats/dbload/lib/daemon_last_exit.py` and `daemon_telemetry.py`.

## Runtime stall telemetry (backlog sites)

Ship and keep enabled on catch-up deployments:

- Operator census = `{archive_dir}/.sync_timedb_job_store.json`, `{archive_dir}/.sync_timedb_archive_members/{day}.json`, and `[thread:populate-pool]` titles (`docs/reference/sync-timedb-stall-signatures.md`). Empty sidecars ≠ caught up - reconstruct from disk+DB.
- Do not port janitor candidate reports / `ingest_stall_watchdog` / chunk-gate stalls as coordinator products (B-11).

## Plan authoring (sync_timedb plans)

Per `plan-creation-contract.md`, every live plan touching `sync_timedb` YAML must include todos:

- `run-full-battery` (or `regression-battery-script`) - run Phase 1b battery pre/post fix; log to `test_runs/`
- `operator-stall-verify-doc` (or equivalent) - T1/T2 verify on backlog sites; cite `docs/how-to/operate/verify-sync-timedb.md`

Hooks validate plan disk YAML when a live plan write touches sync_timedb paths (`hook_plan_checks.py` -> `sync_timedb_plan_todo_issues`).

## Write-path connection reset (bulk_create -> single-insert)

After a failed `proc_data` / `host_data` `bulk_create` in `_write_stats_payload_to_db`:

1. Re-raise ingest control-flow (`IngestPerFileTimeoutError` / archive lookup budget) via `_reraise_if_ingest_control_flow` - never convert timeouts into single-insert fallback.
2. Reset the Django/psycopg connection (`rollback` + `close_old_connections`) before `_insert_*_individually`; a mid-command socket otherwise yields `another command is already in progress` on every remaining row.
3. On InterfaceError / desync during a row `save`, reset once, retry that row once, then abort the file write path - do not log N identical desync lines for the rest of the frame.

Regression: `hpcperfstats/tests/test_sync_timedb_ingest_write_lock.py::test_write_stats_payload_resets_connection_after_bulk_create_error` (step 2).
Steps 1 and 3 have no direct test (`_reraise_if_ingest_control_flow` on the write path; one-reset-then-abort in `_insert_rows_individually`).
Post-deploy T0: see `docs/how-to/operate/verify-sync-timedb.md` (Troubleshooting, cascading already in progress inserts).

## Write-path dirty stamp (every host_data write)

Every branch of `_write_stats_payload_to_db` that writes `host_data`, and the `db_skip` start resolve (`_resolve_streaming_ingest_start_impl`, `start_idx == -1`), ends with one `_invalidate_jid_caches` call:

- COPY branch (the Codon path and listend live flushes): `host_spans` merged from `_write_host_copy_payload`, which returns `host -> (min, max)` of the rows `_STAGE_INSERT` inserted (`RETURNING`; conflict rows report nothing).
- DataFrame path and `emit=insert` fallback: the payload's jids (`_jids_from_host_or_proc_payload`).
- `db_skip`: the file's host and head/tail span (`read_stats_file_tail_identity`; user decision 2026-12-22).

Spans resolve to jobs through `cache_utils.jids_for_host_spans` (one `job_data` query per write; `host_list_names_for_fqdn` inverts `_fqdn_hosts_for_job`); `mark_jids_metrics_dirty` keeps its ended, processed and runtime filters. Best effort: a failure logs `WARN: ingest dirty stamp failed` once per `_DIRTY_STAMP_WARN_INTERVAL_S` with `suppressed_n=` and never fails the ingest. A new write branch or early return that writes host rows calls the same helper. Regression: `test_sync_timedb_ingest_dirty_stamp.py`, `test_ingest_dirty_stamp_compose.py`; smoke `METRICS-LATE-ROWS-UNSTAMPED`.

## Throughput / thread-count changes

Changing `sync_ingest_pool_processes` (or recommending a new production ingest width) requires:

1. A scaling artifact under `test_runs/sync_timedb_bench/` from `tests/run_sync_timedb_benchmark_workflow.sh` (rootless Podman per `podman-runtime.md`), or an explicit operator handoff when the Podman/`/data` runtime prerequisite fails closed.
2. Durable-throughput and lock-wait evidence summarized in the commit message (earlier campaign record: `docs/history/sync-timedb-throughput-campaign.md`).
3. Host-safe harness green: `tests/sync_timedb_benchmark` (and the compose benchmark workflow above for free-threaded long studies).

Do not ship an INI-only thread-count change without that evidence trail. A rising census `ingest=` queued slope is not a stop. The retain meter for the queue-shrink campaign is that slope, not `ratio_listend_over_full_ingest`.

Paired A/B retain meter = hypothesis under test: do not default every campaign to files/s. Examples: historical E6/E7 throughput -> files/s (`e6_retain_candidate`, superseded); E6/E7 hold-seconds rescore -> campaign/function `feed_s` / `proc_merge_s`+`build_df_s` via `hold_seconds_retain_candidate` (alias of `e8_retain_hold_seconds`); COPY write path -> `mean_write_s`; E8 delta/collapse -> mid-tier median `delta_s` and `collapse_s` seconds gated separately (`retain_delta_s` AND `retain_collapse_s` - never sum). Flat files/s with a real hold cut is a known false negative (loaded48 insert A/B / 04 overnight).

## Forbidden without plan amend

- One-line supervisor `continue`/`return` stall patches without failing-first test named for the RC
- Weakening or xfail-ing `test_arch_*` to green a stall patch
- Closing sync_timedb work without `test_runs/*battery*` path in chat
- Marking backlog deploy "verified" on T0 smoke alone (15 min)

## Overlap

- `sync-timedb-archive-janitor-contract.md` - two-queue model; cites battery script
- `listend-live-db-ingest-contract.md` - listend reuses `sync_timedb_sample_ingest` + `sync_timedb_ingest_write_stage`; any change to shared sample ingest or the write stage must update listend wiring (`listend_db_ingest.py`) and that contract in the same task
- `every-error-regression-test.md` - failing-first tests for each fixed RC
- `bugfix-and-perf-change-playbook.md` - smallest root-cause patch after battery baseline
- `compose-operator-terminal-commands.md` - operator greps for T1/T2 verify; no `--tail` before grep on pipeline logs
- `plan-completion-gate.md` - close sequence cites battery log in checklist row 4

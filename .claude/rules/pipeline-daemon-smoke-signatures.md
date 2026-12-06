---
paths:
  - "hpcperfstats/listend.py"
  - "hpcperfstats/dbload/lib/listend_db_ingest.py"
  - "hpcperfstats/dbload/lib/daemon_*.py"
  - "hpcperfstats/analysis/metrics/update_metrics.py"
  - "hpcperfstats/analysis/metrics/lib/metrics.py"
  - "hpcperfstats/analysis/metrics/lib/performance_rank_refresher.py"
  - "hpcperfstats/analysis/metrics/lib/prewarm_process_pool.py"
  - "tests/smoke_core/**"
  - "tests/listend_smoke/**"
  - "tests/metrics_smoke/**"
  - "tests/run_daemon_smoke.sh"
  - "tests/check_deploy_smoke.sh"
---
# Pipeline daemon smoke signatures

listend and update_metrics log lines and tokens that the deploy smoke reads are a contract between the daemon and the smoke.
This rule applies when you change a listend or update_metrics log line, census token or thread role, or the smoke code that reads them.
A new rule, not an update: `sync-timedb-change-regression-gate.md` covers sync_timedb paths only, and these log lines had no contract with a reader.

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Law

1. A log line or token that `tests/listend_smoke/signatures.py` or `tests/metrics_smoke/signatures.py` lists changes only together with its signatures row, its doc anchor (`docs/reference/listend-state-machine.md`, `docs/reference/update-metrics-state-machine.md`) and the drift test, in the same commit.
2. A new operator line or census token that a check should read gets a signatures row, a check (`checks.py`), a `components.py` entry and a regression test with a failing case in the same commit (`post-deploy-checks-in-smoke.md`).
3. Thread roles come from `LISTEND_THREAD_ROLES` / `UPDATE_METRICS_THREAD_ROLES`; a new thread role is added there and in the component registry together (drift tests compare them).
4. Terminal states that need an operator use `ACTION_REQUIRED kind=<kind>` from `daemon_telemetry.make_action_required_tag` on the existing line, with the kind added to `LISTEND_ACTION_REQUIRED_KINDS` / `UPDATE_METRICS_ACTION_REQUIRED_KINDS`; never a new per-message line.
5. The shared smoke core (`tests/smoke_core/`) holds the one copy of the log parser, report writer, baseline and coverage gate; a daemon module set never copies them.

## Overlap

- `post-deploy-checks-in-smoke.md` - every post-deploy check goes into the smoke.
- `sync-timedb-change-regression-gate.md` - the sync_timedb registry.
- `process-title-and-pool-labels.md` - role labels.

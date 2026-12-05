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
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
  - "hpcperfstats/tests/test_sync_timedb*.py"
  - "hpcperfstats/tests/test_sync_timedb*/**/*.py"
  - "hpcperfstats/tests/test_sync_timedb_architecture_contract.py"
  - "hpcperfstats/tests/test_sync_timedb_queue_orchestrator.py"
  - "tests/run_sync_timedb_regression_battery.sh"
---
# Test-First Discipline

Enforce test-first discipline for all code changes

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Treat every non-trivial change as test-first work.

Hard requirement: Any work that fixes a discovered defect or failure must also add or extend a regression test per `.claude/rules/every-error-regression-test.md` (that rule takes precedence on "no test, no done").

## Required workflow
- Before changing behavior, add or update the smallest relevant test that captures the intended behavior or reproduces the bug.
- Prefer seeing that test fail first for bug fixes and behavior changes; then implement code changes and make it pass.
- For refactors, lock existing behavior with tests before simplifying/moving code.
- If a true test-first sequence is blocked (for example missing fixture/runtime), document the blocker in the task and add regression coverage immediately after code changes.

## Scope expectations
- Apply this to backend, frontend, API contract, routing, ingestion/metrics, caching, and config/runtime changes.
- Select the narrowest test level that proves correctness first (unit/component); see `.claude/rules/testing-best-practices.md` for the pyramid and pre-merge matrix.
- New modules (Python package files, React components, utils) require a colocated test file in the same task.
- Do not mark work complete without running the relevant tests for touched behavior.

## Integration with implementation workflow

- `.claude/rules/implementation-review-workflow.md` - pre-code planning and post-code self-review; regression coverage and test runs are part of the post-implementation review.

## Integration with existing testing rules
- `.claude/rules/testing-best-practices.md` - canonical pyramid, mock boundaries, drift guards, refactor-for-testability.
- Follow rootless Podman compose-network workflows for non-unit tests per
  `.claude/rules/podman-runtime.md`, `.claude/rules/docker-compose-non-unit-testing.md`, and
  `.claude/rules/full-test-with-db-valkey.md`.
- When web pages/routes change, also follow `.claude/rules/web-pages-e2e-test-maintenance.md` and `.claude/rules/pipeline-endpoint-matrix-drift-guard.md`.
- When ingest/metrics behavior changes, also follow `.claude/rules/pipeline-metrics-e2e-maintenance.md` and `.claude/rules/runtime-resource-and-metrics-safety.md`.
- When test workflows/scope/prereqs change, update `HPCPerfStats/docs/how-to/develop/run-tests.md` (and `docs/reference/test-layout.md` for test file lists) per `.claude/rules/testing-doc-sync.md`.

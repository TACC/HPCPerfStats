---
name: local-compose-db-lifecycle-for-web-tests
description: "Keep local compose DB lifecycle ready for web tests"
---
# Local Compose DB Lifecycle For Web Tests

Keep local compose DB lifecycle ready for web tests

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

When changing compose, config, startup, or migration behavior that affects local
web/DB availability, keep local runtime and data lifecycle consistent for UI tests.

## Trigger conditions
- Changes to `docker-compose.yaml` or `docker-compose.yaml` (+ `.example`).
- Changes to startup/config paths (for example `HPCPERFSTATS_INI`, host allowlists, env wiring).
- Changes that affect migration order or DB readiness checks.

## Required actions

- Before each web E2E test, use **`tests/run_web_e2e_workflow.sh`**. It
  verifies rootless Podman, resets only `hpcperfstats-test`, builds `web`, and
  starts `db`, `valkey`, and `web`.
- Ensure local services are reachable:
  - web at `http://localhost:8000`
  - db at `db:5432` on the compose network
- Ensure DB lifecycle is complete before UI tests:
  - dependencies healthy
  - migrations applied successfully
- Seed minimal demo DB data when UI pages depend on data-backed rendering.
- Prefer the single workflow runner:
  - `tests/run_web_e2e_workflow.sh`
  - or `tests/run_web_e2e_workflow.sh --seed-cmd "<seed command>"` when data recreation is required
- After a workflow starts containers, tear down via
  **`podman_compose_teardown`** unless `--keep-env`; never globally prune.

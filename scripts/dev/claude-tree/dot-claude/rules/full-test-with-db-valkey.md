---
paths:
  - "**/docker-compose*.yaml"
  - "docker-compose*/**/*.yaml"
  - "scripts/lib/podman_runtime.sh"
  - "tests/compose_test_cmd.sh"
  - "tests/podman_*.sh"
  - "tests/podman_*/**/*.sh"
  - "tests/run_*/**/*_workflow.sh"
  - "tests/run_*_workflow.sh"
---
# Full Test Workflow (DB + Valkey)

Run full tests with rootless Podman db and valkey

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

When asked to run "full tests" for this workspace, use the rootless Podman
Compose networked workflow so `db` and `valkey` resolve correctly.

## Required process

1. Verify `podman_runtime_require` accepts the rootless runtime and `/data`
   storage configuration.
2. From `HPCPerfStats/`, let the selected workflow reset only its isolated
   `hpcperfstats-test` project:
   - Prefer **`tests/run_db_pytest_workflow.sh`** or another **`tests/run_*_workflow.sh`** runner rather than ad-hoc compose commands.
3. Rebuild runtime image and start dependencies:
   - use the workflow's `compose_test build web`
   - use the workflow's `compose_test up -d db valkey`
4. Wait for health checks to pass before tests:
   - inspect the project `ps` table and confirm both services are healthy.
5. Recreate/seed any data required by tests before executing pytest.
6. Run the full suite inside the compose network (not host Python):
 - use `tests/run_db_pytest_workflow.sh` for the full Python/browser suite.
 - for web/browser E2E workflow specifically, use: `tests/run_web_e2e_workflow.sh`
7. Always clean up after the test run (pass or fail). Workflow scripts call
   **`podman_compose_teardown`** for the selected project unless `--keep-env`.
   Never run global prune.

## `run_all_compose_workflows.sh` scope

The orchestrator runs DB pytest, Valkey cache, web E2E, pipeline E2E,
update_metrics diagnosis, the 400,000-row stress smoke, security audit, and
Bokeh browser E2E. Keep `docs/how-to/develop/run-tests.md` (Run the complete check) synchronized when this matrix changes.

## Why this is required

- Host-side pytest may fail with `failed to resolve host 'db'` because `db` is a compose-network alias, not a host DNS name.
- Running tests in the `web` service ensures Django DB and Valkey settings match deployment topology.

## Reporting expectations

- Report service startup/health status (when enabled).
- Report test totals and pass/fail status.
- If tests fail, fix root cause and re-run.
- Confirm project-scoped teardown ran unless `--keep-env`; unrelated Podman
  resources and the `hpcperfstats-dev` stack must survive.
- Keep `monitor/` unchanged unless explicitly approved by the user.

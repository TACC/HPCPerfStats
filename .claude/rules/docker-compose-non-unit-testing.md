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
# Podman Compose for Non-Unit Testing

Use Docker Compose workflows for integration, stress, E2E, and DB/Valkey-backed tests.

Host-side `pytest` often cannot resolve `db` / `valkey`, match production DB
settings, or provide Timescale behavior. Use committed rootless Podman workflows
for integration tests; bare host pytest is for explicit unit/mock coverage.

## Test compose overlay

All `tests/run_*_workflow.sh` scripts source `tests/compose_test_cmd.sh`,
which builds a project-scoped `podman-compose --project-name hpcperfstats-test`
command with the base and test-overlay compose files.

The overlay remaps production bind-backed volumes to project-owned named volumes
or checkout-relative test binds. TLS uses the flat test fixture without a
production `.env`. The adapter requires rootless storage, caches, and temporary
paths under `/data`; see `.claude/rules/podman-runtime.md`.

## Default runners (from `HPCPerfStats/` containing `docker-compose.yaml`)

| Goal | Script |
| --- | --- |
| Full Python tree + DB + optional browser E2E | `tests/run_db_pytest_workflow.sh` |
| Live Valkey cache integration | `tests/run_valkey_cache_pytest_workflow.sh` |
| Web HTTP + Playwright E2E | `tests/run_web_e2e_workflow.sh` |
| Massive `host_data` stress (`tests/stress_host_data/`) | `tests/run_stress_host_data_workflow.sh` |

Stress tests are opt-in (`HPCPERFSTATS_STRESS_HOST_DATA=1`); the workflow script sets this inside the `web` container along with `HPCPERFSTATS_COMPOSE_NETWORK=1`.

## When adding or changing non-unit tests

- Prefer a workflow shell script under `tests/run_*_workflow.sh` that sources
  `tests/compose_test_cmd.sh`, uses `compose_test`, waits for health, and
  calls `podman_compose_teardown "${COMPOSE_TEST[@]}"` unless `--keep-env`.
- Cleanup is project-scoped. Never globally prune Podman images, build cache,
  containers, volumes, networks, or system storage.
- Document the script in `docs/how-to/develop/run-tests.md` (Run the compose workflows) and `docs/reference/test-layout.md` (Runners) in the same change.
- Keep `monitor/` read-only per workspace guardrails unless the user explicitly approves edits there.

## Overlap

- Complements `.claude/rules/full-test-with-db-valkey.md` and `.claude/skills/local-compose-db-lifecycle-for-web-tests/SKILL.md`.
- Stress-specific: `.claude/rules/job-plot-artifacts-caching.md` / `.claude/rules/runtime-resource-and-metrics-safety.md` when touching plot persistence or metrics.
- Host Python location: `.claude/rules/workspace-layout-and-python-env.md`.
- Runtime and storage: `.claude/rules/podman-runtime.md`.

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
# Compose Required For Data-Service Changes

Require compose-backed workflows for DB/Valkey/RabbitMQ-affecting changes

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

When a task changes behavior or configuration that touches PostgreSQL/Timescale,
Valkey, RabbitMQ, or compose-network hostnames, validation must run through the
rootless Podman Compose workflows.

## Required behavior

- Do not treat host-only pytest as sufficient for these changes.
- Use committed runners such as `tests/run_db_pytest_workflow.sh`,
  `tests/run_valkey_cache_pytest_workflow.sh`, or
  `tests/run_pipeline_e2e_workflow.sh`.
- Require the rootless, `/data`-backed runtime in `podman-runtime.mdc`; do not
  substitute an alternate or privileged runtime.
- Confirm required services are started and healthy before running tests.
- Keep teardown project-scoped so unrelated resources and the development stack
  survive.

## Trigger examples

- Changes under DB ingest/metrics/archive paths (`dbload`, `analysis/metrics`, SQL/query helpers, migrations).
- Cache behavior changes that rely on live Valkey semantics.
- Queue/consumer/producer changes involving RabbitMQ (`listend`, pipeline E2E, queue health behavior).
- Settings/compose/env updates that change database, Valkey, or RabbitMQ wiring.

## Completion bar

- A task in this scope is not complete until at least one relevant Podman-backed
  workflow has been executed and its result reported.

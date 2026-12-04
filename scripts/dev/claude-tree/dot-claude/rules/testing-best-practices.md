---
paths:
  - ".claude/hooks/**"
  - ".claude/settings.json"
  - "hpcperfstats/site/frontend/**"
  - "hpcperfstats/tests/test_claude_hooks.py"
---
# Testing Best Practices

Canonical testing pyramid, patterns, and pre-merge verification for HPCPerfStats

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match, **Read this file before editing**. Triggered rules are mandatory, not optional.

Canonical testing guidance for backend (pytest), frontend (Vitest/RTL), and E2E (Playwright/compose). Complements `test-first-discipline.mdc`, `every-error-regression-test.mdc`, and layer-specific rules below.

## Test pyramid and layer selection

| Layer | When to use | Runner | Speed |
|-------|-------------|--------|-------|
| **Unit** | Pure functions, mocked I/O, API views with `django_db(databases=[])`; SPA page shells with **jest-axe** (`axeSeriousViolations`) | Host: `scripts/run_tests.py --no-django` or Vitest `npm test -- --run` | Seconds |
| **Integration** | Real Postgres/Valkey/Timescale, ORM, cache semantics | Compose: `tests/run_db_pytest_workflow.sh`, `tests/run_valkey_cache_pytest_workflow.sh` | Minutes |
| **E2E / contract** | Browser UX, nginx allowlist, full ingest pipeline | `tests/run_web_e2e_workflow.sh`, `tests/run_pipeline_e2e_workflow.sh` | Tens of minutes |

**Rule:** Prove correctness at the **narrowest** layer first; escalate only when the layer below cannot exercise the contract.

## Colocation and naming

- **Python (general):** `test_*.py` beside module for small leaf packages, **`hpcperfstats/tests/`** for cross-cutting daemons, or a dedicated **`tests/`** package under the owning tree when the subtree has many modules (see metrics below). **New modules must get a test file in the same task** (colocated or under that tree's `tests/`).
- **`analysis/metrics/`:** all pytest modules live under **`hpcperfstats/analysis/metrics/tests/`** only — do **not** add `test_*.py` beside `update_metrics.py`, under `lib/plot/`, or under `lib/gen/`.
- **Frontend:** `*.test.{ts,tsx}` colocated under `hpcperfstats/site/frontend/src/` (Vitest `include` in `vitest.config.ts`).
- Names describe **behavior + outcome**: `test_archive_gz_members_contained_in_zst_rejects_missing_or_wrong_size`.

## Mock boundaries (backend)

- `@pytest.mark.machine_unit_mock` + guards in `site/lib/machine/tests/conftest.py`: no accidental PG on host.
- `django_db(databases=[])` + LocMem cache: API/view tests without compose (see `test_api_coverage_gaps.py`).
- `HPCPERFSTATS_COMPOSE_NETWORK=1`: real DB tests inside `web` container only.
- Mock **ORM/querysets**, not business logic under test.

## Refactor for testability

Split large monolithic functions into smaller ones **when it materially improves unit testing**, without changing user-visible behavior.

**Refactor when:** mock-heavy view tests; pure logic embedded in request glue; duplicated multi-step logic (see also `duplicate-threshold-helper-mandate.mdc`).

**Do not refactor when:** extraction does not reduce mock surface; behavior is honestly integration-bound (use compose tests).

**How:** lock boundary behavior with tests → extract smallest helper → add focused helper tests → re-run coverage (see `refactor-dedup-priorities.mdc`).

**Frontend:** extract pure helpers/hooks from large pages when RTL would otherwise require excessive API/Bokeh mocking.

## Contract / drift guards

Any cross-layer registry (routes, metric labels, search params, monitor typenames) needs a drift test that fails when source and consumer lists diverge.

Examples: `urlconf_route_catalog.py`, `extended-search-validation.test.ts`, `jobMetricDisplayLabels.test.ts`.

## Frontend testing patterns

- **RTL:** prefer `renderWithProviders` from `test/vitest/test-utils/render-with-providers.tsx` (QueryClient + optional `SessionContext`); mock **Orval-generated hooks** (`@/api/generated/**`) or thin domain hooks (`use-home-options`, `use-job-list`, etc.) instead of mocking `fetch` or `customFetch` (`src/api/fetch-mutator.ts`). Match mock layer to view imports per **`frontend-stack-wiring-contract.mdc`**. Test source lives under `frontend/test/` — see **`frontend-prod-test-build-boundary.mdc`**.
- **Pure utils:** table-driven cases; no DOM when unnecessary.
- **Bokeh:** mock `src/bokehInit.ts` + `window.Bokeh`; use `src/utils/bokeh-embed-defaults.ts` test overrides.
- **a11y:** `jest-axe` serious/critical on primary shells; Playwright for full-page regressions.
- Test **user-visible outcomes**, not implementation details.

## Test quality bar

- Arrange–Act–Assert; one behavioral theme per test.
- Deterministic: freeze time; no live network in unit tests.
- **Shell tests under `set -o pipefail`:** check output with a here-string helper (`grep -q -- "$pat" <<<"$out"`), not `echo "$out" | grep -q`. When `grep -q` exits on its first match, `echo` takes SIGPIPE, `pipefail` turns that into a failure, and the test flakes under load. See `has()` in `monitor/tests/test_canary_counter_check.sh`, 68a54a22.
- **Timing gates:** compare paired, order-alternating replicates and assert on the median of the per-pair ratios. Do not compare one candidate run with one baseline run, or the slowest candidate with the fastest baseline: one scheduler hiccup decides the result. Keep a mutation check that the gate still fails when the candidate is no faster. See `_paired_body_ratios` in `hpcperfstats/tests/test_sync_timedb_delta_collapse_hotpath.py`, 975e4bb6.
- Prefer semantic queries (`getByRole`) in RTL.
- Coverage is a **gap-discovery signal**, not a global CI quota—except **`api.py`** maintains a phased **100% line** goal via `test_api_view_matrix.py`, `test_api_helpers.py`, and related modules. **100% `api.py` line coverage on host mocks does not replace compose-backed tests** for DB semantics, throttles returning **429**, or sacct/filesystem integration.
- When removing a throttled API view, migrate the **view-level** 429 regression to the replacement endpoint (`test_api_security_throttles.py` pattern).

## Pre-merge verification matrix

| Change touches | Minimum run |
|----------------|-------------|
| Pure Python utils / dbload helpers | `python scripts/run_tests.py --no-django` + targeted module |
| Django API / machine models | Host mock tests + `tests/run_db_pytest_workflow.sh` if DB semantics change |
| Ingest / archive / metrics | Compose db pytest + contract tests |
| Web UI / routes | Vitest + `tests/run_web_e2e_workflow.sh` |
| Metrics catalog / monitor types | Unit + pipeline E2E when payloads change |

## Local git hooks (memory)

- **Commit stage:** `python-memory-leak-check` runs
  `scripts/run_commit_memory_leak_check.py` under memray on curated no-Django
  workloads; **hard-fail** on fixed growth/peak/leaked ceilings. Requires
  `[dev]` (memray). Fail closed if memray is missing.
- **Do not** add a second tracemalloc hard-fail commit gate alongside memray.
  Keep **tracemalloc** for optional offline debugging only (`docs/how-to/develop/run-tests.md` → Profile memory).

## Module priority for new tests

1. Operational daemons: `sync_timedb`, `update_metrics`, `listend`
2. User-facing API: `site/lib/machine/api.py` (full line coverage goal)
3. Cross-layer registries: search params, metric labels, routes
4. Frontend job list/detail/search flows
5. Secondary pages and chrome components

## Overlap

- `test-first-discipline.mdc` — test-first workflow
- `frontend-a11y-regression.mdc` — jest-axe and Playwright axe on page shells
- `every-error-regression-test.mdc` — mandatory regression on fixes
- `docker-compose-non-unit-testing.mdc` / `full-test-with-db-valkey.mdc` — compose runners
- `web-pages-full-e2e-completion-gate.mdc` — web-facing completion bar
- `testing-doc-sync.mdc` — keep `docs/reference/test-layout.md` (Test layers, Where tests live, Pre-merge matrix) aligned

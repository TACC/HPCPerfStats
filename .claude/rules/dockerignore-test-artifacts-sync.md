---
paths:
  - "**/.dockerignore"
  - "/.dockerignore"
  - "hpcperfstats/site/frontend/app/bokeh-playwright-smoke/**"
  - "hpcperfstats/site/frontend/next.config.ts"
  - "hpcperfstats/site/frontend/package.json"
  - "hpcperfstats/site/frontend/scripts/copy-next-export.mjs"
  - "hpcperfstats/site/frontend/test/**"
  - "hpcperfstats/site/frontend/tsconfig*.json"
  - "hpcperfstats/site/frontend/tsconfig*/**/*.json"
  - "hpcperfstats/tests/test_dockerfile_jemalloc_cpython.py"
  - "hpcperfstats/tests/test_dockerfile_mkl_source_stack.py"
  - "hpcperfstats/tests/test_dockerfile_python_deps_cache.py"
  - "hpcperfstats/tests/test_dockerignore_test_artifacts.py"
  - "scripts/rebuild_frontend.sh"
  - "services-conf/pipeline_web.Dockerfile"
---
# Dockerignore Build Context Sync

Keep .dockerignore aligned with test and dev-only paths so Docker build context stays lean

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory. Also read it when you change the `services-conf/pipeline_web.Dockerfile` build-context scope or introduce new test-only / dev-only path conventions (see below).

Docker image builds use the git checkout as context (`COPY` in `services-conf/pipeline_web.Dockerfile` with context `./`). Test sources, agent rules, compose manifests, docs, and local scratch must not ship in that context - they inflate uploads, bust layer cache, and are never needed at runtime.

## Canonical exclusions (baseline)

Keep these patterns in `.dockerignore` unless a deliberate runtime contract requires otherwise (none today):

| Pattern class | Examples |
| --- | --- |
| Pytest trees | `**/tests/` (a leading `**/` also matches the root `tests/`) |
| Local run logs | `test_runs/` |
| Pytest entrypoints | `**/conftest.py` (also matches the root `conftest.py`) |
| Shell regression scripts | `scripts/test_*.sh` (not `scripts/rebuild_*.sh`) |
| Frontend Vitest / a11y | `**/__tests__/`, `**/*.test.ts`, `**/*.test.tsx`, `**/test-utils/`, `hpcperfstats/site/frontend/test/` |
| Frontend test-only files | `vitest.config.ts`, `setupTests.ts` under `frontend/test/vitest/`, `axe-test-utils.ts`, playwright smoke assets |
| Agent rules and Claude config | `.claude/`, `CLAUDE*.md`, `CLAUDE*.md.example` |
| Docs (not runtime) | `docs/` |
| External API client | `hpcperfstats-tools/` (host/CLI package; not installed in web/pipeline images) |
| Compose / CI / staging | `docker-compose*.yaml`, `docker-compose*.yaml.example`, `.github/`, `.build/` (with `!.build/pipeline-rebuild-frontend/` + `/**` so `hpcperfstats-pipeline-refresh` COPY works) |
| Local artifacts | `staticfiles/`, `.DS_Store` |

`monitor/` and `node_modules/` remain excluded separately; do not rely on other patterns to cover them.

## Required actions (same task)

When you add or move test-only or dev-only artifacts or change what the Dockerfile copies:

1. Update `.dockerignore` - add or adjust patterns so new paths are excluded.
2. Update the regression guard - extend `hpcperfstats/tests/test_dockerignore_test_artifacts.py`:
   - `_looks_like_test_artifact()` or `_looks_like_non_runtime_dev_artifact()` when introducing a new convention;
   - `test_dockerignore_lists_required_*_patterns()` `required` tuple when adding a baseline pattern operators must keep.
3. Run host pytest on that module before close:

```bash
cd HPCPerfStats && <workspace_root>/.venv/bin/python3 -m pytest \
  hpcperfstats/tests/test_dockerignore_test_artifacts.py -v
```

4. If the failure lists paths under `node_modules/`, fix the detector - those are already excluded by `node_modules/`, not a missing ignore rule.

## When to trigger this rule (beyond `.dockerignore` edits)

Read this file in the same task when you:

- Add a new test directory name outside `tests/` (for example a new `**/__e2e__/` tree).
- Add colocated `test_*.py` outside existing `tests/` packages.
- Add frontend files matching new test suffixes (for example `*.spec.ts` if adopted).
- Add agent rules, docs, or other host-only trees that should not enter `COPY . .`.
- Narrow `pipeline_web.Dockerfile` `COPY` scope and discover non-runtime paths still enter the context.

## Do not exclude

- Runtime Python under `hpcperfstats/` (non-test modules).
- Frontend production sources consumed by `npm run build` / `npm run build:prod` (`src/`, `app/`, `scripts/write-site-identity.mjs`, etc.). Test tree `frontend/test/` is excluded - see `frontend-prod-test-build-boundary.md`.
- Committed OpenAPI at `hpcperfstats/site/openapi/openapi.yaml` (Orval in `frontend-builder`).
- Deploy scripts: `scripts/rebuild_frontend.sh`, `scripts/rebuild_pipeline.sh`, `services-conf/`.
- Root `README.md` (referenced by `pyproject.toml` for `pip install`).
- Root `LICENSE`, `pyproject.toml`, `hpcperfstats.ini*`.
- `.git/` - intentional include for SPA commit bake (`pipeline_web.Dockerfile` `frontend-builder` `COPY .git` + `git rev-parse`). `hpcperfstats-base` must `rm -rf /home/hpcperfstats/.git` immediately after `COPY . .` so the runtime image does not retain history. Keep `.gitignore` dockerignored.

## Overlap

- `testing-best-practices.md` - where tests live; new layouts may require dockerignore sync.
- `every-error-regression-test.md` - guard test failures when patterns drift.
- skill `test-runs-output-directory` - `test_runs/` belongs in dockerignore and stays gitignored locally.
- `frontend-prod-test-build-boundary.md` - prod vs test build commands and static export exclusions
- `docker-compose-settings-example-sync.md` - compose build `target:` is separate from context exclusions.

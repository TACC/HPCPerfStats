---
paths:
  - "hpcperfstats/dbload/lib/**"
  - "hpcperfstats/dbload/lib/multiprocessing_pool_health.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*/**/*.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
---
# Bugfix And Perf Change Playbook

Implementation defaults for traceback fixes and runtime/performance changes

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

When the task is a traceback fix, timeout fix, memory/runtime reduction, or operational reliability issue, follow this implementation playbook.

## Implementation defaults

- Start from the concrete failure signature (traceback line, SQL timeout, or log message) and patch the smallest root-cause path first. Plans must fill Root Cause Analysis in Problem and facts, plus Approach subsections Target File & Line Numbers, Fix compression sequence, Minimally Invasive Fix, and Compression metric block in `docs/plans/PLAN_TEMPLATE.md`: one-sentence RCA; target block (~30 surrounding lines); Expansion Fix mental draft (do not ship); compressed rewrite that nets negative or zero lines; metric block (deletions, mechanism, projected net lines). Prefer the exact 1-5 lines when that patch is already zero-expansion.
- If the failure is not fixed after the first request, deep dive into the code and find the systemic failure. Don't patch the symptoms. Do root cause analysis first.
- Preserve existing user-facing behavior unless the user asks for behavior changes.
- Make resource/concurrency choices configuration-driven (thread count, batch size, retry policy, timeout), not hidden magic constants. If hardcoded fallback defaults are required, keep them centralized and documented.
- Prefer deterministic fallback paths over silent failures (explicit no-data reason, explicit retry boundary, clear error branch).
- Keep code paths composable and testable; avoid adding one-off branches that bypass canonical helpers.

## Verification defaults

- Add or extend targeted regression tests for the specific failure mode.
- For DB/Valkey/networked behavior, validate in compose-network workflows, not host-only assumptions.
- When fix scope changes test commands or runner prerequisites, update `docs/how-to/develop/run-tests.md` in the same task.

## Guardrails

- Do not introduce destructive cleanup behavior (deleting live data, force resets) unless explicitly requested.
- When changing cache/perf behavior, verify invalidation and stale-data boundaries, not just raw speed.

## Overlap

- `.claude/rules/implementation-review-workflow.md` - plan before patching, ask when the failure context is incomplete, self-review after the fix.
- Complements `.claude/rules/runtime-resource-and-metrics-safety.md`, `.claude/rules/docker-compose-non-unit-testing.md`, `.claude/rules/full-test-with-db-valkey.md`, and `.claude/rules/testing-doc-sync.md`.
- See also `.claude/skills/exhaustive-error-path-analysis/SKILL.md` to require searching and analyzing all plausible code paths for a failure signature before finalizing a fix.
- `.claude/rules/surgical-bug-fix-mandate.md` - zero-expansion: compress the root-cause block; chat RCA + compression metrics before the first product-code edit; no unrelated adjacent cleanup.

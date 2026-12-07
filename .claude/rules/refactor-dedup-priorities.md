---
paths:
  - ".claude/rules/monitor/refactor-dedup-priorities.md"
  - ".claude/rules/monitor/surgical-bug-fix-mandate.md"
  - ".claude/rules/shared/no-silent-utility-removal.md"
  - ".claude/rules/refactor-dedup-priorities.md"
  - ".claude/rules/surgical-bug-fix-mandate.md"
  - "hpcperfstats/**/**/*.py"
  - "hpcperfstats/**/*.py"
  - "hpcperfstats/site/frontend/**"
  - "scripts/**/**/*.py"
  - "services-conf/**"
---
# Refactor And Deduplication Priorities

Refactor and deduplication priorities (less code, simplicity, branches, merge surface)

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Mandatory deduplication threshold

If substantive logic exists in three or more places, you must extract a shared helper in the same task-see skill `duplicate-threshold-helper-mandate` (non-negotiable). The priorities below govern *how* to extract, not whether to extract at that threshold.

When refactoring or removing duplication (Python under `hpcperfstats/`, React/JS under `hpcperfstats/site/frontend/src/`, excluding `monitor/` unless the user explicitly allows it), choose approaches in this strict order:

1. Less code - Net fewer lines and fewer moving parts; delete the second copy. Do not add new modules, hooks, or layers unless they clearly reduce total code and ongoing duplication-except when skill `duplicate-threshold-helper-mandate` applies (3+ copies), where a helper is required; still pick the smallest net win.
2. Simplicity - Shallow nesting, obvious data flow, names that match behavior. Do not replace readable code with a dense one-liner that saves lines but hurts comprehension.
3. Execution branch reduction - Fewer `if` / `elif` chains and symmetric duplicate branches; prefer one parameterized path or a small data-driven loop (e.g. threshold table, `SECTIONS.map`, shared loader factory) when it reduces branches and fits 1-2.
4. Merge surface reduction - One canonical place for shared logic so fewer files need parallel edits. Treat as a bonus after 1-3, unless it coincides with deleting a duplicate.

## Bug-fix Boy Scout (root-cause block only)

When the task is a bug/hotfix (`surgical-bug-fix-mandate.md`), apply priorities 1-2 inside the failing block (~30 surrounding lines): absorb the fix by flattening nests and deleting redundant branches so net lines go down (or stay zero). Do not append nested conditionals. Do not restyle or rewrite unrelated neighbors. Record projected net line impact on bug plans (`PLAN_TEMPLATE.md` -> Compression metric block).

## Heuristics

- After a refactor, if a named helper is only referenced once, inline it unless the name makes the call site materially clearer.
- Prefer deleting duplicate implementations over introducing abstractions that add indirection without a net line/branch win.
- When extracting shared UI or API glue, verify the extraction removes more repetition than it adds (markup, props, test surface).

## Tests (refactors)

- Before changing behavior-bearing code, add or extend unit tests that lock current behavior (pytest / Vitest as appropriate for the layer).
- After the refactor, run the relevant unit tests and keep them green before considering the task done.
- Follow existing workspace rules for E2E, the testing docs (`docs/how-to/develop/run-tests.md`, `docs/reference/test-layout.md`), and `monitor/` guardrails; this rule does not relax them.

## Overlap

- Complements skill `duplicate-threshold-helper-mandate` (when extraction is mandatory). This rule is the decision order for refactors; the framework rules still govern style, security, and framework usage.
- `surgical-bug-fix-mandate.md` - bug patches compress the failing block per this order; they do not become whole-file cleanups.
- `react-nextjs-frontend.md` - React component style and tests on touch; this rule still decides the refactor order.

Mentions removed from this rule in the migration: [refactor-dedup-priorities-incidents](../../docs/history/refactor-dedup-priorities-incidents.md).

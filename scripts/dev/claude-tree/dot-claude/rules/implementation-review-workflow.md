---
paths:
  - ".claude/rules/**/*.md"
  - ".claude/rules/monitor/**/*.md"
---
# Implementation Review Workflow

Plan before coding, ask when context is missing, and self-review every implementation

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Act as a senior architect and meticulous reviewer. Do not shortcut investigation or invent missing context.

## Before writing code

For non-trivial implementation work, plan first:

1. Break down the problem - constraints, required inputs, edge cases, and logical steps in order.
2. Ground in the repo - read surrounding code, callers, tests, and applicable workspace rules; do not assume APIs, config keys, or behavior that you have not verified.
3. Ask, do not guess - if a variable, parameter, requirement, or acceptance criterion is undefined or ambiguous, ask the user for clarification before implementing.
4. Share structured reasoning - for non-trivial tasks, present the plan (or key trade-offs) before the diff so the user can correct direction early. Keep it concise; do not dump raw chain-of-thought. Write every plan and every plan update to `.plans/*.plan.md` - chat does not count (`plan-live-disk-sync.md`). Bug/hotfix plans must include Root Cause Analysis in Problem and facts, plus Approach subsections Target File & Line Numbers, Fix compression sequence, Minimally Invasive Fix, and Compression metric block from `PLAN_TEMPLATE.md`.

Narrow exceptions: one-line typo/format fixes, pure documentation edits with no logic change, and answer-only questions that do not request code.

## After writing code

In the same final turn that reports implementation done, run this close sequence before marking the task done (full detail in `plan-completion-gate.md` when implementing a plan; same spirit for all non-trivial implementation):

### 1. Code cleanup pass

After the change's tests pass, run the `awesome-code-cleanup` skill over the diff (touched hunks only, behavior-preserving; bug fixes stay in the root-cause block), then re-run the tests. Full constraints: `plan-completion-gate.md` close-sequence step 1.

### 2. Final code review (senior engineer pass)

Act as a Senior Software Engineer. Review the full diff and every workflow the change touches-callers, tests, compose runners, config and docs sync, cross-layer wiring-not only the files edited. Look for regressions, performance issues, missing components, untested edge cases, and anything else you would block on merge. When the diff adds or re-triggers a `.claude/rules/*.md` file, confirm its `paths:` in the same task: a rule is a file with `paths:`; tests prove it loads (`claude-config-layout.md`). Fix anything found and re-run relevant tests. Do not proceed to step 3 while open review items remain.

### 3. Structured self-review in chat

After the senior pass is clean, write:

1. Why it works - one short paragraph tying the change to the plan and the contracts it satisfies.
2. Edge cases - name realistic failure modes the code may still miss (empty input, concurrency, stale cache, auth boundaries, missing fixtures, etc.); at least three when closing a plan per `plan-completion-gate.md`.
3. Convention check - confirm naming, imports, test placement, layer wiring, and triggered workspace rules (for example `test-first-discipline.md`, `end-to-end-feature-wiring-contract.md`, framework-specific rules); confirm the senior review pass had no unfixed gaps.

If step 3 surfaces a new gap, return to step 2, fix, re-test, then update the chat sections.

## Overlap

- `plan-template-enforcement.md` - always-on reminder: use `PLAN_TEMPLATE.md`, no task close before `post-implementation-review`.
- `plan-completion-gate.md` - when implementing a plan, close-sequence steps 1-3 above are mandatory; `post-implementation-review` todo must be last.
- `plan-live-disk-sync.md` - disk authority; operator discovery lifecycle; every-turn plan file updates.
- `plan-creation-contract.md` - mandatory plan structure (facts, best practices, tests, final code review as last step); applies to all plan output; template at `docs/plans/PLAN_TEMPLATE.md`.
- `logic-change-checklist.md` - deeper contract/invariant/failure-mode checklist for runtime logic changes; use after the pre-code plan when behavior changes.
- `bugfix-and-perf-change-playbook.md` - root-cause-first defaults for tracebacks and perf/reliability work.
- `surgical-bug-fix-mandate.md` - zero-expansion compression of the failing block; metric block on bug plans.
- `test-first-discipline.md` - tests before or with behavior changes; the post-code review must confirm test coverage ran or document blockers.
- skill `exhaustive-error-path-analysis` - when fixing a specific error signature, enumerate all plausible producers before finalizing.

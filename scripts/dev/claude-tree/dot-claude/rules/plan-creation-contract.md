---
paths:
  - ".plans/**"
  - "docs/plans/**"
---
# Plan Creation Contract

Mandatory structure, testing, and completion bar for every implementation plan

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Applies to every plan: pre-code chat plans, `.plans/*.plan.md` (live plan files), `docs/plans/` committed design baselines, monitor Consumer follow-up plan sections, and plan mode output.

Authoring entrypoint: read and match `docs/plans/PLAN_TEMPLATE.md`. `plan-template-enforcement.md` and `plan-completion-gate.md` restate the non-skippable close sequence (senior final code review + structured chat self-review) for all non-trivial code changes; plan YAML + `post-implementation-review` todo when implementing a plan.

## Plan disk authority (chat does not count)

Per `plan-live-disk-sync.md` - mandatory for every plan and every plan iteration:

1. Write the plan to disk at `.plans/<name>.plan.md` on first creation and on every turn that learns facts, receives operator output, changes scope, or completes a step.
2. Chat and TodoWrite do not count as plan updates - only Write / Edit to the live plan file counts.
3. Include `## Plan disk file` in the plan body (live path + last-updated date).
4. When operator commands are needed, maintain `## Operator discovery` with Completed findings (summaries) and Pending commands (one bash block per Compose service); retire commands from Pending when results arrive and record what was asked vs found. INI paths first, filtered service-specific logs - see `compose-operator-terminal-commands.md`. On command failure, update rules per the lessons-learned law in `compose-operator-terminal-commands.md` in the same task.

Hooks enforce operator-discovery command shape (`compose-operator-terminal-commands.md`) and required PLAN_TEMPLATE sections on every write to the live disk file at `.plans/*.plan.md` (`hook_plan_checks.py`, `plan_write_issues`), and deny that write until the plan-authoring rules are loaded (`hook_gate.py`).

## Grounding (no guessing)

- Base every claim on verified facts from the repo (code, tests, logs, committed docs) - not assumptions.
- Read callers, tests, and applicable workspace rules before stating current behavior or scope.
- If a requirement, API, config key, acceptance criterion, or best-practice choice is unclear: ask the user; do not guess or invent context.
- When the operator must run terminal commands to supply facts, use `compose-operator-terminal-commands.md`: one copy/paste block per Compose service, recorded under `## Operator discovery` in the live plan file (`plan-live-disk-sync.md`). Read-only `exec`/`logs` need no redeploy; request them proactively when they improve the plan (`deploy-ini-with-code-no-phase-zero.md`).

## Industry best practices

- Anchor the approach in recognized standards for the relevant expertise (e.g. Django/DRF, PostgreSQL/Timescale, React/a11y, HPC ingest, Docker ops).
- Call out which guidelines inform the plan (name the practice or source briefly, e.g. test pyramid - unit before compose E2E).
- Prefer project rules (`testing-best-practices.md`, framework rules) where they already encode local best practice.

## Required plan steps (in order)

1. Problem and facts - constraints, verified current behavior, affected layers. For bug/hotfix/traceback/timeout/regression plans, include Root Cause Analysis (one sentence explaining exactly why the bug is happening). Greenfield features with no failure signature: N/A plus one sentence of rationale.
2. Approach - ordered steps with trade-offs tied to the best-practice callouts above. When the plan has N distinct changes, write N Approach groups; each group must include Approach subsections Target File & Line Numbers (`[Path/to/file.py] around lines [X to Y]` - the root-cause block, typically ~30 surrounding lines), Fix compression sequence (Expansion Fix mental draft - do not ship; Compression Refactor that absorbs the fix while netting negative or zero lines; Readability & Safety Audit - no code golf), Minimally Invasive Fix (zero-expansion: prefer the exact 1-5 lines when already immune; otherwise ship the compressed rewrite of that block, not nested conditionals), and Compression metric block at the bottom of Approach (redundant deletions, modern-syntax mechanism, projected net line impact). Do not ask for production INI edits or pipeline restart before code (that is a redeploy). Do ask for read-only operator pastes when they improve grounding (`deploy-ini-with-code-no-phase-zero.md`, `compose-operator-terminal-commands.md`).
3. Testing - every behavior change must include at least one regression test and/or unit test at the narrowest layer that proves the contract. Cite existing test modules or name new ones. For fixes, follow `every-error-regression-test.md` and `test-first-discipline.md`.
4. Implementation - what will change (files/layers). When Minimally Invasive Fix is present in Approach, stay inside the Target File & Line Numbers range unless Root Cause Analysis is revised first. Prefer the 1-5 line patch when it is zero-expansion; when Fix compression sequence rewrites the block, ship that rewrite (100% functional parity), not the Expansion Fix draft. Omit for answer-only or doc-only work with no logic change.
5. Rules - enshrine modalities, best practices, contracts, and failure modes that should guide future work:
 - When this plan introduces or clarifies a recurring pattern (layer wiring, config contract, test workflow, safety invariant, domain modality), add or update a focused rule in `.claude/rules/`. Monitor-only patterns belong in `.claude/rules/monitor/` when they do not apply repo-wide.
 - A new or re-scoped domain rule is a file with `paths:`; tests prove it loads (`claude-config-layout.md`). Default to a path-scoped rule; add `paths:` when possible.
 - Prefer updating an existing rule over creating a duplicate; cross-link related rules in an Overlap section.
 - Keep rules narrow and actionable; base content on verified facts from this plan, not assumptions.
 - If nothing merits a new or updated rule, state no rule change needed with one sentence of rationale.
 - If rule scope or wording is unclear, ask the user before writing the rule text.
6. Final code review (mandatory last step) - at implementation close, act as a Senior Software Engineer. Review the full diff and every workflow the change touches (callers, tests, compose runners, config and docs sync, cross-layer wiring-not only files edited). Look for:
   - correctness and behavior regressions
   - performance regressions
   - missing components (tests, docs, registry or drift guards, API client or tools updates, nginx or route sync when applicable)
   - edge cases not covered by tests
   - new or re-triggered domain rules have correct `paths:` in the same task (a rule is a file with `paths:`; tests prove it loads; `claude-config-layout.md`)
   - anything else a senior reviewer would block on merge
   Fix anything found and re-run relevant tests. Do not deliver structured chat self-review or mark todos complete while open review items remain. Execution detail: `plan-completion-gate.md` close-sequence step 2 (after the step 1 code cleanup pass).

## Implement with unlazy (required)

Implement every plan with the `unlazy` skill (operator 2026-12-04).
Before the first implementation edit, write the plan's scope ledger (`.unlazy/<plan-name>/GATES.md`): one gate per acceptance criterion, runnable with `CHECK:` and `EXPECT:` wherever a command can decide it, and a leaf ledger per agent when the work is split.
Do not mark an implementation todo completed, or report the plan done, until `gate-check.mjs` shows every gate met with evidence or an `ABANDON:` handoff the operator accepted.
Retire or delete the scope when the plan closes (`unlazy-scope-lifecycle.md`).

## Plan YAML todos (required shape)

Include these closing todos (order fixed: `code-cleanup` -> `git-hooks-pre-close` -> `post-implementation-review`; agent cannot skip):

```yaml
- id: code-cleanup
  content: "Run the awesome-code-cleanup skill on the plan's diff (touched hunks only, behavior-preserving; bug fixes stay in the root-cause block); re-run the change's tests"
  status: pending
- id: git-hooks-pre-close
  content: "Run all commit-stage and push-stage git hooks green (pre-commit run --all-files; pre-commit run --hook-stage pre-push --all-files); fix failures before close"
  status: pending
- id: post-implementation-review
  content: "Final senior code review (diff + workflow) clean; structured self-review in chat (why it works, edge cases, convention check)"
  status: pending
```

Copy the full todo block from `docs/plans/PLAN_TEMPLATE.md` when authoring new plans. `code-cleanup` runs the `awesome-code-cleanup` skill per `plan-completion-gate.md` close-sequence step 1; the git hooks then run on the cleaned tree.

### Git hooks before plan done (mandatory)

A plan is not done until all local commit-stage and push-stage git hooks have been run and are green on the implementation tree. This is required (not optional soak).

From the git checkout root (`HPCPerfStats/`):

```bash
pre-commit run --all-files
pre-commit run --hook-stage pre-push --all-files
```

(Install hooks first via `./scripts/install-git-hooks.sh` when missing - see `docs/how-to/develop/run-tests.md` -> Run git hooks and static analysis.) Fix every failure in the same task; log results under `test_runs/`. Do not mark `git-hooks-pre-close` or `post-implementation-review` completed, and do not claim the plan complete, while any commit or push hook fails. This does not require creating a git commit or pushing - only running the hook suites.

### sync_timedb / ingest-stall plans (mandatory YAML todos)

When a live plan touches `sync_timedb`, day-close, chunk gate, handoff, or archive-finalize stall signatures, YAML must include:

- `regression-battery-script` or `run-full-battery` - run `tests/run_sync_timedb_regression_battery.sh` pre/post fix; log to `test_runs/`
- `operator-stall-verify-doc` (or `tiered-verify`) - T0/T1/T2 verify per `docs/how-to/operate/verify-sync-timedb.md` on backlog sites (not T0-only)

Hooks enforce these ids on plan disk when the plan's Implementation section or `Target File` lines name sync_timedb paths (`sync-timedb-change-regression-gate.md`, `hook_plan_checks.sync_timedb_plan_todo_issues`).

## Post-implementation review (completion bar section)

Every implementation plan must end with this section (checkboxes for the implementing agent):

```markdown
## Post-implementation review (required before close)

Per `plan-completion-gate.md` close-sequence step 3 and `implementation-review-workflow.md` (after senior final code review is clean):

- [ ] **Why it works** — one paragraph, contracts cited
- [ ] **Edge cases** — ≥3 realistic failure modes named
- [ ] **Convention check** — tests, triggered rules, layer wiring; senior review pass had no unfixed gaps
- [ ] **Code cleanup pass** — `awesome-code-cleanup` skill ran on the diff, tests re-run (`code-cleanup`; `plan-completion-gate.md` close-sequence step 1)
- [ ] **Git hooks** — all commit-stage and push-stage hooks green (`git-hooks-pre-close`; see *Git hooks before plan done*)
- [ ] Regression tests for any fixed/discovered errors (`every-error-regression-test.md`)
- [ ] Test run logged under `test_runs/` when tests executed (skill `test-runs-output-directory`)
- [ ] Runtime logic: `logic-change-checklist.md` satisfied (if applicable)
```

The implementing agent writes the three narrative sections (Why it works, Edge cases, Convention check) in chat when closing the task-not only checking boxes in the plan file. If chat self-review surfaces a new gap, return to final code review, fix, re-test, then update the chat sections.

## Completion bar

A plan - and the work it describes - is not complete until:

- tests are added or extended and executed (or blockers documented per `test-first-discipline.md`),
- the plan's `unlazy` gates are all met with evidence, or each unmet one is an `ABANDON:` handoff the operator accepted,
- the rules step is done (rule added/updated, or explicit no-rule rationale),
- plan YAML todos are synced (`status: completed` per `plan-completion-gate.md` -> *Plan YAML todo sync*),
- the code cleanup pass ran the `awesome-code-cleanup` skill on the plan's diff and the tests were re-run (`code-cleanup`),
- all commit-stage and push-stage git hooks have been run and are green (`git-hooks-pre-close` - required),
- final code review (senior-engineer pass on diff and affected workflows) is done with no unfixed findings,
- `post-implementation-review` todo is completed only after structured chat self-review is delivered,
- conclusions trace to verified facts.

## Narrow exceptions

- Answer-only questions with no implementation.
- Trivial typo or comment-only edits with no behavioral contract change.

## Overlap

- `plan-template-enforcement.md` - always-on enforcement reminder and user-request phrasing ("per PLAN_TEMPLATE.md", "include final code review").
- `plan-completion-gate.md` - agent execution gate: senior final code review then structured chat self-review before close.
- `implementation-review-workflow.md` - pre-code breakdown and post-code self-review; this rule adds mandatory plan structure, test requirement, and review-as-final-step.
- `logic-change-checklist.md` - use during the final review step for runtime logic.
- `testing-best-practices.md`, `test-first-discipline.md`, `every-error-regression-test.md` - test layer selection and mandatory regression coverage.
- `monitor-consumer-side-plan.md` - consumer handoff plans must include testing and final review sections.
- skill `test-runs-output-directory` - committed `docs/plans/` hold design baselines; run artifacts stay under `test_runs/`.
- `deploy-ini-with-code-no-phase-zero.md` - redeploy INI + code together; no Phase 0 operator-only INI steps in plans.
- `plan-live-disk-sync.md` - live plan file on disk is authority; operator discovery findings table; chat does not count.
- `surgical-bug-fix-mandate.md` - zero-expansion bug patches: compress the root-cause block; no unrelated adjacent cleanup; no new abstractions unless 3+ copies.
- `refactor-dedup-priorities.md` - less code first, no golf; bug-plan Compression Refactor follows the same order.

Mentions removed from this rule in the migration: [plan-creation-contract-incidents](../../docs/history/plan-creation-contract-incidents.md).

---
paths:
  - ".plans/**"
  - "docs/plans/**"
---
# Plan Creation Contract

Mandatory structure, testing, and completion bar for every implementation plan

Activation: `alwaysApply: false` - when triggers in `agent-discipline-core.mdc` match, Read this file before editing. Triggered rules are mandatory, not optional.

Applies to every plan: pre-code chat plans, `.cursor/plans/*.plan.md` (live Cursor Plan UI files), `docs/plans/` committed design baselines, monitor Consumer follow-up plan sections, and Cursor Plan mode output.

Authoring entrypoint: read and match `docs/plans/PLAN_TEMPLATE.md`. `plan-template-enforcement.mdc` and `plan-completion-gate.mdc` restate the non-skippable close sequence (senior final code review + structured chat self-review) for all non-trivial code changes; plan YAML + `post-implementation-review` todo when implementing a plan.

## Plan disk authority (chat does not count)

Per `plan-live-disk-sync.mdc` - mandatory for every plan and every plan iteration:

1. Write the plan to disk at `<workspace_root>/.cursor/plans/<name>.plan.md` on first creation and on every turn that learns facts, receives operator output, changes scope, or completes a step.
2. Chat, CreatePlan-only output, and TodoWrite do not count as plan updates - only Write / StrReplace to the live plan file counts. Do not open or edit the Cursor Plan UI for a plan that is not already on disk at `.cursor/plans/<name>.plan.md`.
3. Include `## Plan disk file` in the plan body (live path + last-updated date).
4. When operator commands are needed, maintain `## Operator discovery` with Completed findings (summaries) and Pending commands (one bash block per Compose service); retire commands from Pending when results arrive and record what was asked vs found. INI paths first, filtered service-specific logs - see `compose-operator-terminal-commands.mdc`. On command failure, update rules per `operator-command-lessons-learned.mdc` in the same task.

Hooks enforce disk sync, operator-discovery command shape (`compose-operator-terminal-commands.mdc`), and required PLAN_TEMPLATE sections on the live disk file at `.cursor/plans/*.plan.md` when a plan turn uses `CreatePlan`. `preToolUse` denies `CreatePlan` until plan-authoring rules are Read and blocks other tools until the disk write lands (`cursor-hooks/hpc_hook_lib.py` - disk authority, not CreatePlan tool body).

## Grounding (no guessing)

- Base every claim on verified facts from the repo (code, tests, logs, committed docs) - not assumptions.
- Read callers, tests, and applicable workspace rules before stating current behavior or scope.
- If a requirement, API, config key, acceptance criterion, or best-practice choice is unclear: ask the user; do not guess or invent context.
- When the operator must run terminal commands to supply facts, use `compose-operator-terminal-commands.mdc`: one copy/paste block per Compose service, recorded under `## Operator discovery` in the live plan file (`plan-live-disk-sync.mdc`). Read-only `exec`/`logs` need no redeploy; request them proactively when they improve the plan (`deploy-ini-with-code-no-phase-zero.mdc`).

## Industry best practices

- Anchor the approach in recognized standards for the relevant expertise (e.g. Django/DRF, PostgreSQL/Timescale, React/a11y, HPC ingest, Docker ops).
- Call out which guidelines inform the plan (name the practice or source briefly, e.g. test pyramid - unit before compose E2E).
- Prefer project rules (`testing-best-practices.mdc`, framework cursor rules) where they already encode local best practice.

## Required plan steps (in order)

1. Problem and facts - constraints, verified current behavior, affected layers. For bug/hotfix/traceback/timeout/regression plans, include Root Cause Analysis (one sentence explaining exactly why the bug is happening). Greenfield features with no failure signature: N/A plus one sentence of rationale.
2. Approach - ordered steps with trade-offs tied to the best-practice callouts above. When the plan has N distinct changes, write N Approach groups; each group must include Approach subsections Target File & Line Numbers (`[Path/to/file.py] around lines [X to Y]` - the root-cause block, typically ~30 surrounding lines), Fix compression sequence (Expansion Fix mental draft - do not ship; Compression Refactor that absorbs the fix while netting negative or zero lines; Readability & Safety Audit - no code golf), Minimally Invasive Fix (zero-expansion: prefer the exact 1-5 lines when already immune; otherwise ship the compressed rewrite of that block, not nested conditionals), and Compression metric block at the bottom of Approach (redundant deletions, modern-syntax mechanism, projected net line impact). Do not ask for production INI edits or pipeline restart before code (that is a redeploy). Do ask for read-only operator pastes when they improve grounding (`deploy-ini-with-code-no-phase-zero.mdc`, `compose-operator-terminal-commands.mdc`).
3. Testing - every behavior change must include at least one regression test and/or unit test at the narrowest layer that proves the contract. Cite existing test modules or name new ones. For fixes, follow `every-error-regression-test.mdc` and `test-first-discipline.mdc`.
4. Implementation - what will change (files/layers). When Minimally Invasive Fix is present in Approach, stay inside the Target File & Line Numbers range unless Root Cause Analysis is revised first. Prefer the 1-5 line patch when it is zero-expansion; when Fix compression sequence rewrites the block, ship that rewrite (100% functional parity), not the Expansion Fix draft. Omit for answer-only or doc-only work with no logic change.
5. Cursor rules - enshrine modalities, best practices, contracts, and failure modes that should guide future work:
 - When this plan introduces or clarifies a recurring pattern (layer wiring, config contract, test workflow, safety invariant, domain modality), add or update a focused `.mdc` rule in `hpcperfstats/cursor-rules/` (authoritative; symlinked from `.cursor/rules/`). Monitor-only patterns belong in `monitor/cursor-rules/` when they do not apply repo-wide.
 - Every new or re-scoped domain rule must be registered in the task router in `agent-discipline-core.mdc` in the same task (`agent-discipline-core.mdc` -> *Creating or changing domain rules*). Default `alwaysApply: false`; add `globs:` when possible.
 - Prefer updating an existing rule over creating a duplicate; cross-link related rules in an Overlap section.
 - Keep rules narrow and actionable; base content on verified facts from this plan, not assumptions.
 - If nothing merits a new or updated rule, state no rule change needed with one sentence of rationale.
 - If rule scope or wording is unclear, ask the user before writing the `.mdc` text.
6. Final code review (mandatory last step) - at implementation close, act as a Senior Software Engineer. Review the full diff and every workflow the change touches (callers, tests, compose runners, config and docs sync, cross-layer wiring-not only files edited). Look for:
   - correctness and behavior regressions
   - performance regressions
   - missing components (tests, docs, registry or drift guards, API client or tools updates, nginx or route sync when applicable)
   - edge cases not covered by tests
   - new or re-triggered domain rules wired into both `agent-discipline-core.mdc` (task router) and `cursor-hooks/hook_task_router.py` (`ROUTER_ENTRIES`) in the same task (`agent-discipline-core.mdc` -> *Creating or changing domain rules*)
   - anything else a senior reviewer would block on merge
   Fix anything found and re-run relevant tests. Do not deliver structured chat self-review or mark todos complete while open review items remain. Execution detail: `plan-completion-gate.mdc` close-sequence step 2 (after the step 1 code cleanup pass).

## Implement with unlazy (required)

Implement every plan with the `unlazy` skill (operator 2026-12-04).
Before the first implementation edit, write the plan's scope ledger (`.unlazy/<plan-name>/GATES.md`): one gate per acceptance criterion, runnable with `CHECK:` and `EXPECT:` wherever a command can decide it, and a leaf ledger per agent when the work is split.
Do not mark an implementation todo completed, or report the plan done, until `gate-check.mjs` shows every gate met with evidence or an `ABANDON:` handoff the operator accepted.
Retire or delete the scope when the plan closes (`unlazy-scope-lifecycle.mdc`).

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

Copy the full todo block from `docs/plans/PLAN_TEMPLATE.md` when authoring new plans. `code-cleanup` runs the `awesome-code-cleanup` skill per `plan-completion-gate.mdc` close-sequence step 1; the git hooks then run on the cleaned tree.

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

Hooks enforce these ids on plan disk when `CreatePlan` triggers sync_timedb paths (`sync-timedb-change-regression-gate.mdc`, `hpc_hook_lib.sync_timedb_plan_todo_issues`).

## Post-implementation review (completion bar section)

Every implementation plan must end with this section (checkboxes for the implementing agent):

```markdown
## Post-implementation review (required before close)

Per `plan-completion-gate.mdc` close-sequence step 3 and `implementation-review-workflow.mdc` (after senior final code review is clean):

- [ ] **Why it works** — one paragraph, contracts cited
- [ ] **Edge cases** — ≥3 realistic failure modes named
- [ ] **Convention check** — tests, triggered rules, layer wiring; senior review pass had no unfixed gaps
- [ ] **Code cleanup pass** — `awesome-code-cleanup` skill ran on the diff, tests re-run (`code-cleanup`; `plan-completion-gate.mdc` close-sequence step 1)
- [ ] **Git hooks** — all commit-stage and push-stage hooks green (`git-hooks-pre-close`; see *Git hooks before plan done*)
- [ ] Regression tests for any fixed/discovered errors (`every-error-regression-test.mdc`)
- [ ] Test run logged under `test_runs/` when tests executed (`test-runs-output-directory.mdc`)
- [ ] Runtime logic: `logic-change-checklist.mdc` satisfied (if applicable)
```

The implementing agent writes the three narrative sections (Why it works, Edge cases, Convention check) in chat when closing the task-not only checking boxes in the plan file. If chat self-review surfaces a new gap, return to final code review, fix, re-test, then update the chat sections.

## Completion bar

A plan - and the work it describes - is not complete until:

- tests are added or extended and executed (or blockers documented per `test-first-discipline.mdc`),
- the plan's `unlazy` gates are all met with evidence, or each unmet one is an `ABANDON:` handoff the operator accepted,
- the Cursor rules step is done (rule added/updated, or explicit no-rule rationale),
- plan YAML todos are synced (`status: completed` per `plan-completion-gate.mdc` -> *Plan YAML todo sync*),
- the code cleanup pass ran the `awesome-code-cleanup` skill on the plan's diff and the tests were re-run (`code-cleanup`),
- all commit-stage and push-stage git hooks have been run and are green (`git-hooks-pre-close` - required),
- final code review (senior-engineer pass on diff and affected workflows) is done with no unfixed findings,
- `post-implementation-review` todo is completed only after structured chat self-review is delivered,
- conclusions trace to verified facts.

## Narrow exceptions

- Answer-only questions with no implementation.
- Trivial typo or comment-only edits with no behavioral contract change.

## Overlap

- `plan-template-enforcement.mdc` - always-on enforcement reminder and user-request phrasing ("per PLAN_TEMPLATE.md", "include final code review").
- `plan-completion-gate.mdc` - agent execution gate: senior final code review then structured chat self-review before close.
- `implementation-review-workflow.mdc` - pre-code breakdown and post-code self-review; this rule adds mandatory plan structure, test requirement, and review-as-final-step.
- `logic-change-checklist.mdc` - use during the final review step for runtime logic.
- `testing-best-practices.mdc`, `test-first-discipline.mdc`, `every-error-regression-test.mdc` - test layer selection and mandatory regression coverage.
- `monitor-consumer-side-plan.mdc` - consumer handoff plans must include testing and final review sections.
- `test-runs-output-directory.mdc` - committed `docs/plans/` hold design baselines; run artifacts stay under `test_runs/`.
- `chat-analysis-for-rules.mdc` - on-demand transcript mining for rule ideas; this rule requires enshrining patterns discovered during implementation plans in the same task when clear.
- `deploy-ini-with-code-no-phase-zero.mdc` - redeploy INI + code together; no Phase 0 operator-only INI steps in plans.
- `plan-live-disk-sync.mdc` - live plan file on disk is authority; operator discovery findings table; chat does not count.
- `surgical-bug-fix-mandate.mdc` - zero-expansion bug patches: compress the root-cause block; no unrelated adjacent cleanup; no new abstractions unless 3+ copies.
- `refactor-dedup-priorities.mdc` - less code first, no golf; bug-plan Compression Refactor follows the same order.

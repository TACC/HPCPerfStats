# Plan Completion Gate

Hard gate - no task close without senior final code review and structured post-code self-review (all non-trivial code changes, not only plans)

This rule has no `paths:`, so it loads in every session.

Part of the always-on set in `agent-discipline-core.md` (pre-close checklist items 1-2 and 9). Applies to every non-trivial code change-bugfixes, hotfixes, refactors, and plan-driven work-not only when the user asks to implement a plan. Treat the close sequence as a deliverable, not optional prose after tests pass.

Hard gate: Do not mark the task, plan, or any todo done until:

1. Code cleanup pass (step 1 below) ran the `awesome-code-cleanup` skill over the change's diff and the change's tests were re-run afterwards,
2. Final code review (senior-engineer pass on the diff and affected workflows) finds no unfixed gaps,
3. Structured chat self-review (step 3 below) is written in the same final turn, and
4. When implementing a plan: plan YAML todos synced (`status: completed` for every finished step; see Plan YAML todo sync below); the `code-cleanup` todo is complete; all commit-stage and push-stage git hooks have been run and are green (`git-hooks-pre-close` - required, see `plan-creation-contract.md` -> *Git hooks before plan done*); and the `post-implementation-review` todo is complete.

See `plan-template-enforcement.md` for request phrasing and PLAN_TEMPLATE alignment.

## Blocking close gate (required chat headings)

Before any final message that reports work done, fixed, ready, or complete, the agent must include these sections in order:

1. `## Agent rule dispatch` - Pre-close checklist #5 in `agent-discipline-core.md`: list every triggered `.claude/rules/*.md` file you loaded (ledger epoch) before the first edit, or `N/A` only when edited paths did not trigger domain rules. The Stop hook (`.claude/hooks/hook_stop.py`) detects triggered rules from edited paths (each rule's `paths:`), rejects invalid `N/A`, requires dispatch listing, verifies the rules were loaded for the ledger epoch (always-on rules exempt), and requires >=3 edge-case bullets.
2. `## Final code review (senior engineer pass)` - Senior Software Engineer review of the full diff and every workflow touched; checklist-style findings, including a `Code cleanup pass:` line (close-sequence step 1); fix gaps before close.
3. `## Post-implementation review` with subsections `### Why it works`, `### Edge cases` (>=3 realistic failure modes), `### Convention check`.

Forbidden without all sections above: marking todos completed; phrases like "done", "complete", "ready to ship", "fix is in tree", "task is finished".

User enforcement: if the user replies `Close gate incomplete`, redo the full close sequence without argument.

Hook: the Stop hook (`.claude/hooks/hook_stop.py`) blocks a code-changing turn that ends without the required headings (at most `MAX_STOP_BLOCKS = 3` blocks per session).

Narrow exceptions: answer-only questions with no code; trivial typo/comment-only edits with no behavioral contract.

## Plan YAML todo sync (during implementation)

The plan file frontmatter (for example `.plans/*.plan.md`) is the plan's todo record. Session `TodoWrite` alone does not update it.

When implementing a plan:

1. Canonical ids - read todo `id` values from the plan YAML at task start; use those exact ids in `TodoWrite` (do not invent aliases like `rules-docs-minimal` when the plan says `rules-docs-sync`).
2. On each step complete - when work for a plan todo is done, set that todo's `status: completed` in the plan frontmatter in the same turn (status-only edit).
3. "Do not edit the plan" - when the user forbids plan edits, that means do not change plan prose, scope, or approach; status-only frontmatter updates remain required unless the user explicitly forbids all plan file writes.
4. Before task close - verify no plan todo remains `status: pending` except items the user explicitly deferred; if any are still pending, either finish them or state the deferral in chat-do not claim the plan is complete.

Committed design docs under `docs/plans/` marked read-only by the user: same status-only rule applies only when that file is the active implementation checklist; otherwise sync the `.plans/*.plan.md` file attached to the task (the live plan).

## Close sequence (mandatory order)

Same content as Blocking close gate above, expanded. Run all steps in the same final turn that reports implementation done, before marking todos complete.

### 0. Agent rule dispatch

For each domain rule whose `paths:` match an edited file, confirm you loaded it before editing. In chat, under `## Agent rule dispatch`, list basenames (for example `sync-timedb-archive-janitor-contract.md`) or state `N/A` when the diff touched no rule's `paths:`. The Stop hook (`.claude/hooks/hook_stop.py`) rejects an empty dispatch section and reports `rules or imported docs matched/listed but never loaded by any agent this epoch` when a listed or matched domain rule was not loaded for the ledger epoch.

### 1. Code cleanup pass

After the implementation and its tests pass, and before the git hooks (plan work) and the senior review, run the `awesome-code-cleanup` skill over the change's diff (`Skill` tool, skill `awesome-code-cleanup`). Required for every non-trivial code change, plan-driven or not.

- Scope: only the files and hunks this change touched, not a whole-repo sweep. Files that were already dirty before the change stay out.
- Behavior-preserving only: an edit that changes behavior is a failed pass; revert it.
- Bug fixes: stay inside the root-cause block; the pass must not expand the patch (`surgical-bug-fix-mandate.md` wins over the skill).
- Leave untouched: generated or vendored files and text that tests grep (*Keep* list in `no-dead-code-or-stale-comments.md`).
- Re-test: re-run the change's tests after the cleanup edits.
- Report: a `Code cleanup pass:` line in `## Final code review (senior engineer pass)` naming what was removed or condensed, or `no findings`.

The Narrow exceptions below (answer-only, typo/comment-only) skip this step.

### 2. Final code review (senior engineer pass)

Act as a Senior Software Engineer. Review the full diff and every workflow the change touches-callers, tests, compose runners, config and docs sync, cross-layer wiring-not only the files edited.

Look for:

- correctness and behavior regressions
- performance regressions
- missing components (tests, docs, registry or drift guards, API client or tools updates, nginx or route sync when applicable)
- edge cases not covered by tests
- new or re-triggered domain rules - a rule is a file with `paths:`; tests prove it loads: every `.claude/rules/*.md` you added or whose `paths:` changed needs a test in the same task that its `paths:` match the files it governs; a rule whose `paths:` match nothing never loads (see `claude-config-layout.md` -> *Creating or changing domain rules*)
- anything else a senior reviewer would block on merge

Fix anything found and re-run relevant tests. Do not proceed to step 3 or mark todos complete while open review items remain.

Aligns with `plan-creation-contract.md` step 6 and `docs/plans/PLAN_TEMPLATE.md` -> *Final code review*. When a plan has N distinct changes, that template requires N Approach groups (one Target File / compression / minimally invasive block per change).

### 3. Structured chat self-review

After the senior pass is clean, write these three headings in chat (per `implementation-review-workflow.md`):

1. Why it works - one short paragraph tying the diff to the plan and upstream contracts (API, ingest, config, cache, tests).
2. Edge cases - at least three realistic failure modes still possible (concurrency, stale state, partial ingest, auth, missing fixtures, operator misconfig).
3. Convention check - naming, imports, test placement, docs/`test_runs/` logging, every triggered workspace rule (cite rule names when non-obvious), and confirmation that the senior review pass found no unfixed gaps.

If writing the chat sections surfaces a new gap, return to step 2, fix, re-test, then update the chat sections.

## Plan todos (mandatory closing items)

Every implementation plan YAML must include these closing todos in this order (`code-cleanup` -> `git-hooks-pre-close` -> `post-implementation-review` last):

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

Do not mark `code-cleanup` completed until close-sequence step 1 is done and the tests pass again. Do not mark `git-hooks-pre-close` completed until both hook stages are green. Do not mark `post-implementation-review` completed until close-sequence steps 1-3 above are done and git hooks are green (or a narrow exception below applies).

## Runtime logic changes

When behavior changes, also run `logic-change-checklist.md` mentally and confirm in Convention check: invariants, failure modes, regression tests, and compose/host test tier match the change.

## Test and artifact bar

- Executed tests reported with pass/fail; blockers documented per `test-first-discipline.md`.
- Run artifacts under `test_runs/`, not `docs/`, per `test-runs-output-directory.md`.
- Plan frontmatter: all implementation todos `status: completed` (or explicit deferral documented) before reporting done.
- When implementing a plan: run all commit-stage and push-stage git hooks green before close (`pre-commit run --all-files` and `pre-commit run --hook-stage pre-push --all-files` from `HPCPerfStats/`); log under `test_runs/`.

## Narrow exceptions

- Answer-only questions with no code.
- Trivial typo/comment-only edits with no behavioral contract.

## Overlap

- `plan-template-enforcement.md` - short always-on reminder: PLAN_TEMPLATE shape, request phrasing, no close before `post-implementation-review`.
- `plan-creation-contract.md` - plan authoring structure and `PLAN_TEMPLATE.md`; step 6 *Final code review* is implemented here as close-sequence step 2.
- `implementation-review-workflow.md` - pre-code plan + post-code review content; close-sequence step 3 matches its three chat sections.
- `no-dead-code-or-stale-comments.md` - patterns to avoid while writing; close-sequence step 1 runs the `awesome-code-cleanup` skill to catch what slipped into the diff.
- `every-error-regression-test.md` - fixes require a regression test before close.

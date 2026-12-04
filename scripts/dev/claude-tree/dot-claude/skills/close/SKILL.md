---
name: close
description: Procedure for the close sequence that ends every non-trivial code change (bugfix, refactor, plan work) - code cleanup pass, senior code review, structured self-review, plan todo sync - and the exact headings the Stop hook checks. Use before any final message that reports work done, fixed, ready or complete, when the Stop hook blocks a turn for missing close sections, or when the user replies "Close gate incomplete".
---

# Close sequence (procedure)

This skill adds procedure detail. The laws live in the always-on rules
`.claude/rules/plan-completion-gate.md` and `.claude/rules/agent-discipline-core.md`
(pre-close checklist). When this skill and those rules differ, the rules win.

Narrow exceptions (no close sequence): answer-only questions with no code; trivial typo or
comment-only edits with no behavioral contract. Everything else runs every step below in the
same final turn that reports the work done, before any todo is marked completed.

If the user replies `Close gate incomplete`, redo the full sequence without argument.

## Order

1. Implementation done and its tests pass (regression test for every failure fixed).
2. Code cleanup pass (step A).
3. When implementing a plan: all commit-stage and push-stage git hooks green (step B).
4. Final code review, senior engineer pass (step C). Fix every finding, re-test.
5. Write the final message with the six sections (step D), in order.
6. Plan todo sync (step E) in the same turn.

If writing the sections surfaces a new gap, go back to step 4, fix, re-test, then update
the sections.

## A. Code cleanup pass

Run the `awesome-code-cleanup` skill (`Skill` tool) over this change's diff.

- Scope: only the files and hunks this change touched. Files that were already dirty before
  the change stay out. Not a whole-repo sweep.
- Behavior-preserving only. An edit that changes behavior is a failed pass: revert it.
- Bug fixes stay inside the root-cause block; the pass must not expand the patch
  (`surgical-bug-fix-mandate` wins over the skill).
- Leave untouched: generated or vendored files and text that tests grep (the Keep list in
  `no-dead-code-or-stale-comments`).
- Re-run the change's tests after the cleanup edits.
- Record the result as a `Code cleanup pass:` line in the final code review naming what was
  removed or condensed, or `no findings`.

## B. Git hooks (plan work)

From the checkout root, log under `test_runs/`:

```bash
pre-commit run --all-files
pre-commit run --hook-stage pre-push --all-files
```

Both green before the `git-hooks-pre-close` todo is marked completed.

## C. Final code review (senior engineer pass)

Review the full diff and every workflow the change touches: callers, tests, compose runners,
config and docs sync, cross-layer wiring. Look for correctness and behavior regressions,
performance regressions, missing components (tests, docs, registry or drift guards, API
client or tools updates, nginx or route sync), edge cases not covered by tests, rules whose
`paths:`, symbols or commands the change broke (update the rule in the same commit), and
anything else a senior reviewer would block on merge. Fix what you find and re-run the
relevant tests. Do not move on while review items remain open.

Also confirm `Utility removed: none` (or the approved item) per `no-silent-utility-removal`.

## D. The six sections of the final message

Write them in this order, with these exact headings (the Stop hook matches them):

1. `## Agent rule dispatch` - every rule and skill that applied to the edited paths, as
   `<name>.md` (for example `sync-timedb-persistence-contract.md`, `monitor/<name>.md` for a
   monitor rule), each loaded before the first edit. How to build the list: for each edited
   path, take every `.claude/rules/**/*.md` whose `paths:` glob matches it, plus rules pulled in
   by prompt keywords (bug, stall, timeout, plan, operator commands) and any skill the rules
   require. Write `N/A` with a one-line reason only when no edited path matched any rule. A rule
   listed but not loaded in this session fails the Stop hook.
2. `## Final code review (senior engineer pass)` - checklist-style findings from step C,
   including the `Code cleanup pass:` line from step A and the `Utility removed:` line.
3. `## Post-implementation review` - container heading for the three subsections below.
4. `### Why it works` - one short paragraph tying the diff to the plan and upstream contracts
   (API, ingest, config, cache, tests).
5. `### Edge cases` - at least three realistic failure modes still possible (concurrency, stale
   state, partial ingest, auth, missing fixtures, operator misconfiguration), one bullet each.
6. `### Convention check` - naming, imports, test placement, docs and `test_runs/` logging,
   every triggered rule (cite names when non-obvious), and confirmation that the senior review
   found no unfixed gaps.

Also report executed tests with pass or fail. Before these sections exist, do not mark todos
completed and do not write "done", "complete", "ready to ship", "fix is in tree" or "task is
finished".

## E. Plan todo sync (plan work)

The live plan is `.plans/<name>.plan.md`; its YAML frontmatter todos are the checklist.

- Use the exact todo `id` values from the plan; do not invent aliases.
- Set each finished todo to `status: completed` in the same turn the work finishes
  (status-only edit; allowed even when the user said "do not edit the plan").
- Closing todos, in this order, last: `code-cleanup` (after step A and re-tests),
  `git-hooks-pre-close` (after step B), `post-implementation-review` (after steps A-D).
- Before close, no todo may stay `pending` except items the user deferred; name each
  deferral in the reply.

## When the Stop hook blocks

The block reason names what is missing (a heading, fewer than three edge cases, a listed rule
not loaded, a heredoc or long line in a bash fence). Fix exactly that, keep the rest, and end
the turn again. Do not argue with the hook and do not drop sections to get past it.

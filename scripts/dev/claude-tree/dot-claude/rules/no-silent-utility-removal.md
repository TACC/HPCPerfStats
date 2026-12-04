---
paths:
  - ".claude/rules/no-silent-utility-removal.md"
  - ".claude/rules/refactor-dedup-priorities.md"
  - ".claude/rules/surgical-bug-fix-mandate.md"
  - "hpcperfstats/**/**/*.py"
  - "hpcperfstats/**/*.py"
  - "hpcperfstats/site/frontend/**"
  - "scripts/**/**/*.py"
  - "services-conf/**"
---
# No silent utility removal

LAW - never fix a problem by turning off, bypassing, downgrading or removing working functionality without asking the user first (AskUserQuestion); fix the root cause

**Activation:** `alwaysApply: false` - routed for every bug / stall / crash / fix prompt and every product-code edit (`agent-discipline-core.mdc` task router and Implementation habits, `hook_task_router.py` `surgical_bug_fix`, `hpc_claude_hooks.py` `BUG_RULES`). Triggered rules are mandatory, not optional.

## Law

A fix restores or keeps what the system does. It never makes the system do less to avoid a problem.

Before any change that **removes utility**, stop and ask the user with **AskUserQuestion**. Put in the question:

- the root cause, as far as it is known, and whether it was reproduced;
- the utility that would be lost;
- the root-cause fix you would make instead, and why you think it is not enough.

Do not commit or push such a change until the user answers. A user decision recorded earlier for that exact item (for example in a campaign `DECISIONS.md`) counts as the answer; an answer for a different item does not.

## What counts as removing utility

| Don't (without asking) | Do |
|------------------------|----|
| A guard that sends a component down its disabled / fallback / reference path when a condition is detected (e.g. a Codon bridge reporting `status=disabled` because another runtime is loaded) | Remove the condition: fix the build, loading, packaging or code that creates it |
| Catch-and-fallback to a slower or reference implementation (CPython / NumPy twin, no-cache, serial) on a production path | Make the fast path correct; the twin stays the parity reference, not a crash shield |
| Setting a feature flag, env var or INI default to off; lowering a pool size, limit or timeout to dodge a failure | Find why the full setting fails and fix that |
| Deleting a CLI flag, endpoint, API field, page, plot, metric, option or operator tool someone could use | Keep it; if it really is unused, ask |
| Skipping, `xfail`-ing or deleting a test, or narrowing what it checks, to get green | Fix the code or the test's real defect (race, fixture) |
| Making two features mutually exclusive ("a process may load only one") to avoid a conflict | Make them coexist |
| Silently quarantining or skipping input that used to be processed | Process it, or ask |

Dead-code removal is not exempt: code a person can reach (flag, endpoint, management command, UI) is utility, even with no in-repo caller.

## Not in scope (no question needed)

- Code that is provably unreachable (fixpoint `git grep -w` finds no caller, no entry point, no external surface) and whose removal the user already asked for.
- Replacing a mechanism with one that does the same job at least as well (same inputs, outputs and failure semantics), with tests proving it.
- Fail-closed behaviour a rule already requires (e.g. `update_metrics` refusing to start without its required Codon kernel). Adding a new fail-closed exit needs a question.

## Close

Under `## Final code review (senior engineer pass)`, add one line: `Utility removed: none` or `Utility removed: <item> - approved by user <where>`.

## Overlap

- `surgical-bug-fix-mandate.mdc` - surgical repair of the root-cause block; switching the block off is not a repair.
- `bugfix-and-perf-change-playbook.mdc`, `exhaustive-error-path-analysis.mdc` - find and reproduce the root cause before patching.
- `no-dead-code-or-stale-comments.mdc` - dead-code removal; code a person can reach is utility here.

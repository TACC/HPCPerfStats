# Plan creation contract: dropped mentions

Historical record, 2026-12-04. Not maintained.

Text moved out of the rule `.claude/rules/plan-creation-contract.md` (source: `hpcperfstats/cursor-rules/plan-creation-contract.mdc`) during the Claude-only migration.
The skill it names was deleted with the Cursor tooling (D6); the law it restates (enshrine patterns found during a plan as rules in the same task) stays in the rule's step 5.

## Overlap entry removed

- `chat-analysis-for-rules.mdc` - on-demand transcript mining for rule ideas; this rule requires enshrining patterns discovered during implementation plans in the same task when clear.

## Cursor plumbing replaced

- Hooks once ran only when a plan turn used `CreatePlan` (`cursor-hooks/hpc_hook_lib.py`); the Claude plan-write hook (`hook_plan_checks.py`) checks every write to `.plans/*.plan.md`.
- Rules were dual-registered in the `agent-discipline-core.mdc` task router and `cursor-hooks/hook_task_router.py` (`ROUTER_ENTRIES`); a Claude rule is a file with `paths:`.

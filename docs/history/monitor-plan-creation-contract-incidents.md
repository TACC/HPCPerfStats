# Monitor plan creation contract: removed pointers

Historical record, 2026-12-04. Not maintained.

Dead text moved out of the rule `.claude/rules/monitor/plan-creation-contract.md` (source `monitor/cursor-rules/plan-creation-contract.mdc`) at the move to Claude Code.
The law half of the line stays in the rule's Overlap section; only the pointer to the deleted rule is recorded here.

## Overlap pointer to a deleted rule

- `chat-analysis-for-rules.mdc` - on-demand transcript mining for rule ideas (deleted as Cursor-only, plan decision D6).

## Cursor router registration (replaced)

Step 5 and the final-review checklist required every new or re-scoped domain rule to be registered in the task router in `agent-discipline-core.mdc` and in `cursor-hooks/hook_task_router.py` (`MONITOR_ROUTER_ENTRIES`).
Claude Code has no router: a rule is a file with `paths:`, and tests prove it loads.

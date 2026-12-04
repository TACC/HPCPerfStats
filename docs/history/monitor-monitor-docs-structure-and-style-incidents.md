# Monitor docs structure and style: Cursor router step replaced

Historical record, 2026-12-04. Not maintained.

Cursor-only steps removed from the rule `.claude/rules/monitor/monitor-docs-structure-and-style.md` (source: `monitor/cursor-rules/monitor-docs-structure-and-style.mdc`) during the Claude-only migration.

- Moving a monitor doc once required updating `MONITOR_ROUTER_ENTRIES` in `cursor-hooks/hook_task_router.py`, the matching row in the monitor tree's `agent-discipline-core.mdc`, and every rule `globs:`, then running `.claude/scripts/sync-cursor-rules.py`.
- The pin search covered `monitor/cursor-rules/`, `hpcperfstats/cursor-rules/` and `cursor-hooks/`.

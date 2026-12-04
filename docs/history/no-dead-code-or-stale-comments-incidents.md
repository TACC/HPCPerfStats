# No dead code or stale comments: removed example

Historical record, 2026-12-04. Not maintained.

The Keep list cited `ROUTER_ENTRIES` (the path table in `cursor-hooks/hook_task_router.py`) as an example of a name that rules, docs or tests cite. That table does not exist after the Claude Code cut-over, so the example was removed. The original bullet:

- Names and labels cited by rules, docs or tests (`ROUTER_ENTRIES`, `D34`), public signatures and exports that tests use, framework-mandated params (`*args, **options` on `BaseCommand.handle`).

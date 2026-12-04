# Docs structure and style: removed names

Historical record, 2026-12-04. Not maintained.

Names dropped from the rule `.claude/rules/docs-structure-and-style.md` (source `hpcperfstats/cursor-rules/docs-structure-and-style.mdc`) at the move to Claude Code, because nothing in the code has them after the cut-over.

## Placement

- A `README.md` under `docs/` was treated as the operator README by `is_workspace_root_readme` in `cursor-hooks/hook_task_router.py`. In Claude Code the `**/README.md` entry in the `paths:` of `readme-installation-sync.md` does the same.

## Rule-tree indexes

- The two indexes `hpcperfstats/cursor-rules/RULES_README.md` and `monitor/cursor-rules/RULES_README.md` became one `.claude/rules/README.md`.
- They were maintained with `cursor-rules-maker.mdc` and dual registration.
- Only the character check (`RULE_INDEXES` in `test_core_docs_drift_guard.py`) covered them; the cut-over script removes `RULE_INDEXES`.

## Moving a doc

- Step 3 updated `hook_task_router.py` patterns and `exact_paths`, the matching `agent-discipline-core.mdc` row and every rule `globs:`, then ran `.claude/scripts/sync-cursor-rules.py`.
- In Claude Code only the rule `paths:` lists name paths.

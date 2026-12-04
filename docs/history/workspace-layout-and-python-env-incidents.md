# Workspace layout and Python environment: removed references

Historical record, 2026-12-04. Not maintained.

Text removed from `.claude/rules/workspace-layout-and-python-env.md` in the move to Claude Code because it names files that no longer exist (rules deleted in decision D6, or the old hook tree). The laws themselves stay in the rule.

## Original rule text

- Complements **`django-python-cursor-rules.mdc`** (Python/Django style — venv sentence there defers here for paths).

## Notes

The Backup line of *Cloud backup mirrors* named the mirror by its full path, which contains the IDE name and so cannot stay in a rule. The rule now says not to develop in the backup mirror; the path is host-specific and lives in each user's `CLAUDE.local.md` (placeholder `<BACKUP_MIRROR_PATH>` in `CLAUDE.local.md.example`).

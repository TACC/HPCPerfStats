---
paths:
  - ".claude/rules/**"
  - ".claude/skills/**"
  - ".claude/hooks/**"
  - ".claude/settings.json"
  - "CLAUDE.md"
---

# Claude Config Layout

How rules, skills, hooks and `CLAUDE.md` are laid out, and what to do when you add or change one.

## Creating or changing domain rules

When you add a rule file in `.claude/rules/` (or `.claude/rules/monitor/`), or materially change when an existing rule loads:

1. Default: give the rule `paths:`. A rule without `paths:` loads in every session and needs operator approval; do not add one without removing another always-on rule (see `.claude/rules/README.md`).
2. Write `paths:` as a YAML list of quoted gitignore-style globs relative to the checkout root (`*` does not cross `/`, `**` does) when the trigger paths are stable file patterns. A rule whose trigger is not a file pattern becomes a skill with a one-line index entry in `CLAUDE.md`.
3. Start the body with `# <Title>` and a one-paragraph description of when the rule applies.
4. There is no registration step: the file's `paths:` is the only routing. Do not add path tables to `agent-discipline-core.md`, `CLAUDE.md` or a hook.
5. There is no hooks copy step: `.claude/settings.json` and `.claude/hooks/` are read from the checkout.
6. Update `.claude/rules/README.md` when policy changes (always-on count, hook behavior, `paths:` conventions).
7. Plan authoring only: also update `plan-creation-contract.md` step 5 when the pattern is recurring.
8. Tests prove the rule loads: add or update a test that the rule's `paths:` match the files it governs (frontmatter and glob tests in `hpcperfstats/tests/test_claude_hooks.py`), in the same task.

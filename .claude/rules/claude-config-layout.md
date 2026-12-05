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

## One config directory

The workspace root is the directory that contains both `.venv/` and `HPCPerfStats/`; the checkout root is `HPCPerfStats/`.

- Exactly one `.claude/` directory may exist: the one at the checkout root.
- Do not create a workspace-root `.claude/` or `CLAUDE.md`, and never create `.claude/` under `monitor/` or any other subdirectory.
- If a nested or workspace-root `.claude/` appears, remove it; project configuration is read only from the checkout root.

## Rule changes without silent drift

Container rules (`.claude/rules/*.md`):

- Analyze chats, transcripts, or conversation history for rule candidates only when the user explicitly asks. Do not run this process on any schedule, on Mondays, or without a direct user request.
- Do not create or edit any rule file until the user explicitly approves the specific text and target path.
- Prefer evidence from multiple chats in the chosen scope when claiming a recurring pattern (three is a strong bar; one-off issues are usually not worth a rule).
- For high-impact rules (safety, data loss, destructive commands), require either multiple incidents with material risk, or one severe incident with a clear preventive rule.
- If adding a new rule, include a one-line reason an update was insufficient.
- Prefer safety and correctness over style-only guidance.

Monitor rules (`.claude/rules/monitor/*.md`):

- To find rule candidates, look at recent coding sessions, error patterns, or newly created files, and identify recurring patterns (e.g., naming conventions, file structures, API handling) that lack a rule.
- Propose before writing: draft the rule text and placement (new file vs extend existing); do not write to `.claude/rules/monitor/` until the user approves, unless the user explicitly asked to create or update rules in the current message (then implement that request directly).
- Modify existing rules when outdated or conflicting, again only after approval, except when the user explicitly directed the change in chat.
- Proactively identify rule candidates when a pattern clearly emerges from chats, even if the user does not explicitly ask to "Make a rule".
- Favor rules when the same issue appears at least 3 times or causes rework (failed CI, wrong flag, contract risk).
- Ask for explicit user approval before creating any new rule (waived when the user clearly instructs creation in the current turn).
- Ask for explicit user approval before modifying any existing rule (waived when the user clearly instructs updates in the current turn).
- When the user says "Make a rule", analyze the previous chat context and generate a rule, then ask the user to save it.

Both trees:

- Prefer narrow, single-purpose rules over broad catch-all rules.
- Before creating a new rule, check for overlap with existing rules and extend or refine current rules when possible.
- After proposing a rule from chat patterns, summarize what pattern triggered it and what behavior the rule enforces.

## Rule precedence

- If multiple rules apply, prioritize safety/guardrail rules first, then correctness/testing rules, then style/refactor guidance.
- On a conflict follow the stricter rule; if it is unclear which is stricter, ask the user.

## Rule trees in sync

- Each rule exists once, in git: container rules in `.claude/rules/`, monitor rules in `.claude/rules/monitor/`. There are no copies or links of a rule tree elsewhere; do not create one.
- A new monitor-themed rule goes in `.claude/rules/monitor/` with `paths:` under `monitor/**`.
- After adding a monitor rule, add a one-line cross-link in `.claude/rules/monitor/implementation-workflow-discipline.md` (Related rules table) when agents should consult it during implement/verify.

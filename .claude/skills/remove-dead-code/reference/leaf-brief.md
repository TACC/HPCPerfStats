# Leaf brief template (one agent per unit)

The driver copies this into `test_runs/dead-code-<scope>/BRIEF.md`, fills the placeholders, and
launches each leaf with: its unit id, its paths (`owns-<unit>.txt`), its worktree `W` and this
brief. A cross-unit pass reuses it with an override: apply only the held rows and the user
decisions, and only in the files assigned to that agent.

---

# Dead-code leaf brief - read fully before any edit

You are one leaf of a parallel dead-code campaign on `<checkout>`. Other agents work on other
units at the same time. Stay strictly inside the paths in your `owns-<unit>.txt`.

## Sources of truth

- The plan `<checkout>/.plans/dead-code-<scope>.plan.md`: standing decisions, defaults, your
  unit's row.
- Skill `remove-dead-code` (`.claude/skills/remove-dead-code/SKILL.md`; monitor leaves also
  `.claude/skills/remove-dead-code/reference/monitor.md`): definitions, proof, roots, keep list, classes.
- `CLAUDE.md`, the always-on rules, `no-dead-code-or-stale-comments.md` (monitor:
  `.claude/rules/monitor/monitor-no-dead-code-or-stale-comments.md`), `refactor-dedup-priorities.md`, and
  every rule the edit gate names for your paths. Read it, then retry.
- Edit only with Edit/Write inside your worktree (no `sed -i`, scripts or `cp` for source edits),
  so the rule hook sees every edit.

## Task

Find and remove dead code in your unit by a fixpoint over the whole checkout. Behavior must not
change. Classify every candidate (a)/(b)/(c)/(d). Do not delete (b) or (d) items; report them as
questions.

## Holds

- An edit outside your owned paths: do not make it. Record a held row with the exact edit
  (file:line, old text, new text): another unit's file, a test you do not own, a Makefile or
  allowlist entry, a doc or rule in a path another session is changing.
- Do not edit `docs/python_def_inventory.json` (the driver regenerates it at commit time),
  `scripts/retired/`, generated or vendored files.

## Verify

- Worktree `W` is at the current HEAD; gitignored inputs (`hpcperfstats.ini`, frontend
  `node_modules`, `src/api/generated*`) are symlinked in. Python is `<workspace_root>/.venv/bin/python3`.
- Run your unit's tests and `scripts/run_tests.py --no-django -q <paths>` (serial and `-n 16`,
  never more: other agents share the host) before and after. Monitor C leaves run the
  `.claude/skills/remove-dead-code/reference/monitor.md` runner.
- Do not run compose workflows unless your unit row says so; name them for the driver.
- Logs go to `<scratchpad>/<unit>/` (subagents cannot write under `test_runs/`).

## Hand-off (no commits)

- Do not run `git isolated-commit` or `git stash`.
- When verified, check `git -C <checkout> diff --quiet HEAD -- <paths>`; if it fails, STOP and
  report. Otherwise copy the changed files into `<checkout>` and delete removed files with `rm`.
- Final message: fixpoint passes (names per pass); candidate table
  `name | file:line | kind | proof | git log -S | class | action`; held table; (b)/(d)
  questions; tests before and after; exact changed paths; the close sections; a last line
  exactly `UNIT COMPLETE`.

Work in four passes: implement, expert reread, defect hunt, polish. Stop only when a pass finds
nothing. No deletion after a real fixpoint is a valid result.

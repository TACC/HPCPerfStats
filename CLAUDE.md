# HPCPerfStats: agent instructions

Loaded every session. Laws here and in the always-on rules are mandatory every turn.
"The user" is the person running the session; "the operator" is whoever runs commands on
production hosts (often the same person).

## Layout

`<workspace_root>` is the parent directory of this checkout. Open Claude Code in the checkout.

| What | Where |
| --- | --- |
| Host Python venv | `<workspace_root>/.venv/bin/python3` (`../.venv/bin/python3` from here) |
| Monitor build dependencies | `<workspace_root>/.build/` |
| Always-on rules (no `paths:`) | `.claude/rules/*.md` |
| Path rules (load when a matching file is read) | `.claude/rules/*.md` with `paths:` |
| Monitor rules (`monitor/**`) | `.claude/rules/monitor/*.md` |
| Skills (procedures, catalogs, task rules) | `.claude/skills/<name>/SKILL.md` (real dirs, or links into `.claude/vendor/`) |
| Vendored skill submodules (third-party) | `.claude/vendor/<repo>/` (never under `.claude/skills/`) |
| Hooks and helper scripts | `.claude/hooks/`, `.claude/scripts/`, wired in `.claude/settings.json` |
| Live plans (gitignored) | `.plans/<name>.plan.md` |
| Backlog of planned, unstarted work | `.plans/TODO.md` (`/todo` shows it; `/todo <request>` edits it) |
| Unlazy scopes (gitignored) | `.unlazy/<scope>/`, retired ones in `.unlazy-retired/` |
| Run logs and test artifacts | `test_runs/` (gitignored) |
| Per-developer notes and settings | `CLAUDE.local.md`, `.claude/settings.local.json` (gitignored) |

Edit rules only in `.claude/rules/`; there is one copy of each rule and no generated mirror.
Every `.claude/` directory is a real directory (no symlinks). Exactly one `CLAUDE.md` and one
`.claude/` exist, at the checkout root.

When the documentation and the existing code disagree, follow the existing code, and name each mismatch in the reply.

## Precedence

User-level `~/.claude/CLAUDE.md` and `~/.claude/rules/` count equally with these project rules.
If they conflict, follow the stricter requirement.

## Rules and skills

- Always-on rules load every session and are mandatory every turn.
- Path rules load when Claude reads a matching file. They are binding once they apply. The
  PreToolUse hook denies an edit until every rule whose `paths:` match the file, its `@` doc
  imports and any skill it requires are loaded for your agent (since the last compaction).
  When it denies, Read the files it names, then retry. Subagents load their own rules.
  Bash commands that write a gated file (redirection, `tee`, `sed -i`, `cp`/`mv`, inline
  scripts with literal paths) pass the same gate; edit gated files with Edit or Write.
- Bug, stall, timeout, plan and operator-command prompts, and edits to `.plans/*.plan.md`
  (plan-authoring rules), add rules that the edit gate also requires; the prompt hook names
  them.
- Monitor paths (`monitor/**`) follow `.claude/rules/monitor/`. For a rule name in both trees,
  the monitor copy governs monitor paths; reading the other copy does not count.
- The skills below have no file trigger. Load one (`Skill` tool) when its description fits the
  task; once it applies it is mandatory, not optional.

| Skill | Use when |
| --- | --- |
| `duplicate-threshold-helper-mandate` | LAW: three or more copies of the same logic require a shared helper in the same task. |
| `exhaustive-error-path-analysis` | Exhaustive error-path analysis before fixes. |
| `feature-removal-doc-sweep` | Removing user-visible features requires doc and artifact sweep in the same task. |
| `local-compose-db-lifecycle-for-web-tests` | Keep local compose DB lifecycle ready for web tests. |
| `pipeline-endpoint-required-query-params` | A pipeline endpoint matrix route that needs query parameters must list them in its endpoint spec. |
| `test-runs-output-directory` | Local test run logs and runtime artifacts go under test_runs/ (gitignored). |
| `monitor-test-runs-output-directory` | Monitor copy: local test run logs and runtime artifacts go under test_runs/ (gitignored). |
| `xalt-correctness-checks` | Verify XALT facts against upstream sources. |
| `todo` | Show or update the backlog in `.plans/TODO.md`. |
| `close` | Procedure for the close sequence below (order, section content, cleanup scope, plan todo sync). |
| `awesome-code-cleanup` | Behavior-preserving cleanup of AI-like code noise; close-sequence step 1 on every non-trivial change. |
| `remove-dead-code` | Find and remove dead code (a package, a unit or the whole tree, monitor included) by fixpoint from this repo's roots. |
| `unlazy` | Completion discipline for long, multi-part or parallel work: gates before execution, verified evidence. |
| `operator-commands` | Writing commands for the operator (plans, blocked diagnostics): format laws and per-area reference blocks. |

## Agents

- Use agents for non-overlapping parts of any change, up to 10 at a time.

## Do not end a turn early

- Never end a turn while any step of the current task can still proceed. While background
  jobs or agents run, start the next unblocked step (cleanup on files they do not use, other
  todos, verification, docs); waiting on a notification is not a reason to stop.
- End a turn only when every remaining step is blocked on the user (a decision, an operator
  step, a commit) or on running work, and say which is which.
- Ask, never list: every decision, choice, approval or fact you need from the user goes into
  an AskUserQuestion call in the same turn, never into prose or a `## Waiting on` bullet.
  A `## Waiting on` section lists only commands or deploys the user must run
  (`- you: run <what>`) and work still running (`- running: <what>`).
- For `/unlazy` work the Stop hook (`.claude/hooks/unlazy_stop_gate.py`, wrapping the unlazy
  skill's hook) blocks ending a turn while the session's bound scope has unmet gates or open
  dispatch waves, unless the final message shows the rest is not yours: it ends with a
  question to the user, or has a `## Waiting on` section whose every bullet is
  `- you: <what>` or `- running: <what>` (a `running:` item needs a background task or agent
  that is still running). Do not use it to dodge work you can do. Record a gate only the user
  can clear as an `ABANDON:` handoff with the reason instead of leaving it unmet.
- The same Stop hook also blocks, once per stop and with the same two exceptions, while a
  `.plans/*.plan.md` this session edited still has a frontmatter todo at `pending` or
  `in_progress`, whether or not an unlazy scope is bound.
- When an unlazy scope is finished or stale, retire it to `.unlazy-retired/` or delete it per
  the `unlazy-scope-lifecycle` rule (`node .claude/scripts/unlazy_scopes.mjs` suggests
  keep / retire / delete).

## Close sequence

Every non-trivial code change (bug fix, refactor, plan work) ends with the close sequence in
the same final turn, before any todo is marked done. The laws are in the always-on rules
`plan-completion-gate` and `agent-discipline-core`; the `close` skill has the procedure.
After the main agent or any finished subagent of the session edited a gated path, the Stop
hook requires these six headings in the final message, in this order (a background subagent's
edits count once it has stopped):

1. `## Agent rule dispatch` - every rule that applied to the edited paths, as `<name>.md`,
   each loaded before the first edit; `N/A` with a reason only when no rule matched.
2. `## Final code review (senior engineer pass)` - full diff and every touched workflow,
   findings fixed before close, with a `Code cleanup pass:` line (the `awesome-code-cleanup`
   skill over this change's hunks only, behavior-preserving, tests re-run).
3. `## Post-implementation review`, with the subsections:
4. `### Why it works` - the diff tied to the plan and upstream contracts.
5. `### Edge cases` - at least three realistic failure modes still possible.
6. `### Convention check` - naming, tests, docs, `test_runs/` logging, triggered rules.

If the user replies `Close gate incomplete`, redo the full close sequence without argument.

## Paste safety

Bash and sh fences in a final message must be paste-safe (the Stop hook checks every turn):

- No heredoc. The terminal copy indents every line by 2 spaces, so the terminator never
  matches.
- No line over 68 characters (68 plus the 2-space copy indent); longer lines are hard-wrapped
  on paste.

## Operator commands

- When the user or operator must run commands (for example on a production host as root, or
  in its podman containers), give one large paste block with every command, not several
  small ones. Read-only unless the user says otherwise; keep output bounded.
- Commands for other hosts (production hosts, compute nodes) must not assume the tools of this
  dev host: use base tools (`grep`, not `rg`; no `bc`/`parallel`/`pv`/`mlr`) unless verified
  there. Host-specific tools are listed in `CLAUDE.local.md` (see `CLAUDE.local.md.example`).
- Packages that need root (dnf) go to the user as a paste block; install pip packages
  yourself into `<workspace_root>/.venv`.
- Load the `operator-commands` skill before writing such a block.

## Tests and lint

Run from the checkout root; logs go under `test_runs/`.

- Unit suite without the compose DB: `../.venv/bin/python3 scripts/run_tests.py --no-django`
- Single files: `../.venv/bin/python3 -m pytest -q <files>`
- Hook tests: `../.venv/bin/python3 -m pytest -q hpcperfstats/tests/test_claude_hooks*.py`
- Commit-stage hooks: `../.venv/bin/pre-commit run --all-files`
- Push-stage hooks: `../.venv/bin/pre-commit run --hook-stage pre-push --all-files`
- Monitor build: `monitor/scripts/build_static_bundle.sh`, then `make check` in
  `monitor/.build-static`; `monitor/scripts/run_valgrind_check.sh` and
  `monitor/scripts/run_cpp_linter.sh` (clang-format, clang-tidy and compiledb are in the
  venv). The dependency prefix is `<workspace_root>/.build/`.

## Commits

These override Claude Code defaults.

- Commit on whatever branch is checked out, including `master`. Never create, switch or merge
  branches, and never create worktrees, unless the user asks.
- No attribution of any kind: no `Co-Authored-By`, no "Generated with Claude Code", nothing
  that credits an AI. Commits are attributed to the user only.
- Stage only the files you changed, by explicit path (never `git add -A` or `git add --all`).
  Commit or push only when the user asks. Never use `--no-verify` without asking.
- Commit with `git isolated-commit -m "msg" -- <paths you changed>` (do not `git add` first).
  Why: a plain `git commit` lets pre-commit stash every unstaged change in this shared
  checkout (other sessions', the user's) and restore it afterwards; an edit saved in that
  window can be lost.
- How it works: the helper (`scripts/dev/isolated_commit.py`, linked as `git-isolated-commit`)
  snapshots only the named paths, runs the real commit and hooks in a reusable slot worktree
  `<workspace_root>/.HPCPerfStats-commit-N` (the one sanctioned worktree exception; slots sit
  next to the checkout so `../.venv` and `../.build` resolve), then advances the branch by
  compare-and-swap under the session git lock and refreshes only those paths in the shared
  index. Hook auto-fixes are copied back to the shared file only if it is unchanged since the
  snapshot. If HEAD moved and the paths overlap, it aborts without publishing. `--dry-run`
  runs the hooks without publishing. Ignored local files that hooks need are symlinked into
  slots via `git config --add isolated-commit.link <path>` (for example `hpcperfstats.ini`,
  `hpcperfstats/site/frontend/node_modules`). Push with plain `git push`: `git isolated-push
  install` makes the `pre-push` hook run the push hooks in a slot (redo it after `pre-commit
  install`, which overwrites it).
- The project Bash hook denies a plain `git commit` whenever pre-commit would stash;
  `ISOLATED_COMMIT_BYPASS=1` only when the user asks.

## Git

- `.plans/`, `.unlazy/`, `.unlazy-retired/`, `test_runs/`, `CLAUDE.local.md`,
  `.claude/settings.local.json` and `.claude/state/` are gitignored; never commit them.
- `.claude/` (rules, skills, hooks, `settings.json`) and this file are tracked; change them
  in ordinary reviewed commits like code.

## Agent profile

`HPCPERFSTATS_AGENT_PROFILE` in the `env` of the gitignored `.claude/settings.local.json`
(copy `.claude/settings.local.json.example`) sets what this checkout's agent may edit:
`container` (default when unset) treats `monitor/` as read-only, and a monitor edit needs the
user's confirmation; `monitor` makes every non-monitor edit need the user's authorization;
`dual` allows both, each path under its own rules (container rules outside `monitor/`,
`.claude/rules/monitor/` inside). The PreToolUse hook enforces both directions by asking the
user, naming the profile, in every permission mode.

## Security

- Review changes to `.claude/` (hooks, `settings.json`, skills) before trusting a fresh clone
  or a pulled branch: hooks run code on your machine.
- No secrets, credentials, private hostnames or personal paths in rules, skills, `CLAUDE.md`
  or the `.example` files; the repo is public.
- Permission rules in `settings.json` are not a security boundary; the project Bash hook is
  the real commit check.

## Maintenance

- A code change that breaks a rule's path, symbol or command updates that rule in the same
  commit.
- Run `/doctor` and audit `.claude/` (rule globs, skill sizes, hook wiring) each release.

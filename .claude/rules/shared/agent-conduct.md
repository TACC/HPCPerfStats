# Agent conduct (both stacks)

How every agent in this checkout works with the user, the shared checkout and other agents, whether it works on the container stack or the monitor stack. Container sessions load this rule at start; the `monitor` agent starts without it, so the edit gate makes it Read this file before its first monitor edit.

## Working with the user

- Ask, do not guess: when a requirement, parameter, config key or acceptance criterion is undefined or ambiguous, ask before implementing.
- Ask, never list: every decision, choice, approval or fact you need from the user goes into an AskUserQuestion call in the same turn, never into prose. A subagent that cannot ask returns the question, with what it found, in its report.
- Times in chat are local: give every time in the user's timezone from `CLAUDE.local.md` (`## Local timezone`), converted with `TZ=<ZONE> date`, with the zone abbreviation (`16:24 CST`). Never give UTC alone; add the UTC value in parentheses only where the user must match it against a literal string (a file or directory name, a log line).
- When the documentation and the existing code disagree, follow the existing code and name each mismatch in the reply.
- Do not end a turn, or a subagent report, while a step of the task can still proceed. End only when every remaining step is blocked on the user or on running work, and say which is which.
- User-level `~/.claude/CLAUDE.md` and `~/.claude/rules/` count equally with the project rules; on a conflict follow the stricter requirement.

## Shared checkout

- Other sessions and agents edit this checkout at the same time. Never revert, overwrite or reformat changes you did not make, and never run `git stash`, `git checkout -- <path>` or `git reset` on files someone else is changing.
- Commit or push only when the user asks, and only from the session the user asked. Subagents never commit, push, stash, create or switch branches, or create worktrees.
- No AI attribution anywhere (no `Co-Authored-By`, no "Generated with ..."): work is attributed to the user.
- Gitignored work files stay out of commits: `.plans/`, `.unlazy/`, `.unlazy-retired/`, `test_runs/`, `CLAUDE.local.md`, `.claude/settings.local.json`, `.claude/state/`.

## Agents

- Split a change into non-overlapping parts and run them as agents, up to 10 at a time, when the parts are independent.
- One agent per stack: monitor work (`monitor/**`) runs only in the `monitor` agent (`.claude/agents/monitor.md`) under `.claude/rules/monitor/`; container work runs in a container agent under `.claude/rules/`. Shared rules (this directory) apply to both. The edit gate enforces the split (`workspace-guardrails.md` -> *One agent per stack* for the container side, `.claude/rules/monitor/monitor-workspace-contract.md` for the monitor side).

## Expensive verification

Full verification (the compose workflows, the full `scripts/run_tests.py` suite, a Codon bake) takes hours; run it once per candidate tree.

- Batch first: before the first full run, ask every open user decision and resolve every review finding. An independent review comes before the full run, not after.
- Run the full chain once per candidate tree. After a later fix, re-run only the gates that fix touches.
- Compose workflows on one project run one at a time; `tests/lib/compose_project_lock.sh` makes a second one exit 75.
- Subagents never run full-suite workflows or Codon bakes (`.claude/hooks/hook_heavy_runs.py` denies them); they report what must be run. Targeted compose runs with explicit test files after `--` are allowed.
- One Codon bake, after the last Codon edit.
- A second full run of the same workflow in a session needs a stated reason: `HPCPERFSTATS_RERUN_REASON='<why>'` on the command.

## Host hygiene

- Host Python is only `<workspace_root>/.venv/bin/python3` (`<workspace_root>` is the parent of the checkout). No ad hoc virtualenvs (under `/tmp` or elsewhere), no `pip install --break-system-packages`, no bare `python`.
- Host caches, downloads, tools and temporary files go below `/data/user/$USER`; run logs and test artifacts go under `test_runs/`.
- Develop only in the checkout Claude was started in, never in a cloud backup mirror of it.

## Public repo hygiene

- No secrets, credentials, private hostnames or personal paths in rules, skills, `CLAUDE.md`, agent definitions or `.example` files: the repo is public.
- A change that breaks a rule's path, symbol or command updates that rule in the same change.

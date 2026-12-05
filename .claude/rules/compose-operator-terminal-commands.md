---
paths:
  - "**/README.md"
  - ".claude/rules/compose-operator-terminal-commands.md"
  - ".claude/skills/operator-commands/**"
  - ".plans/**"
  - "README.md"
  - "docs/how-to/develop/diagnose-update-metrics.md"
  - "docs/how-to/develop/run-sync-timedb-benchmarks.md"
  - "docs/how-to/develop/run-tests.md"
  - "docs/how-to/operate/**"
  - "docs/how-to/operate/**/*.md"
  - "docs/plans/**"
  - "docs/reference/compose-services.md"
  - "docs/reference/release-notes.md"
  - "docs/reference/test-layout.md"
  - "docs/tutorials/install-hpcperfstats.md"
---

# Compose Operator Terminal Commands

Operator diagnostics use copy/paste Compose blocks per service. When an operator command fails, record it and fix the `operator-commands` skill reference in the same task, so broken patterns are not repeated.

Read this rule before editing a file that matches its `paths:`. Also read it when a plan or implementation is blocked and you need the operator to run terminal commands to gather facts (logs, DB rows, Valkey keys, queue depth, config inside a service).

A triggered rule is mandatory, not optional.

When a plan, an implementation or a diagnostic step needs more information from a terminal and the agent cannot run it locally, give the operator copy/paste-ready commands that run inside the correct Compose service, not bare host commands that assume `db` / `valkey` / Django settings resolve on the Linux host.

## The operator-commands skill

- Load the `operator-commands` skill (a Skill call or a Read of `.claude/skills/operator-commands/SKILL.md`) before writing any operator block: in a plan, a doc or a chat reply. The Stop hook (`hook_stop.py`) blocks a final message whose shell block runs an operator command or names a fleet host while the skill is not loaded.
- While a plan's `## Operator discovery` is `in progress`, read `.claude/skills/operator-commands/reference/<area>.md` file for each area the block touches in full (no `offset` / `limit`). The edit gate (`hook_gate.py`) denies the plan write until each of those area reference files was read in full.
- The skill holds the corrected command blocks and the anti-patterns by area. Start from a corrected block; do not reuse a shape listed there as an anti-pattern.

## Mandatory format

1. Working directory (prose only): state once in plan or chat prose that the operator runs compose from the checkout containing `docker-compose.yaml` (typically `HPCPerfStats/`). Do not put `cd …` before `podman-compose` in operator paste blocks.

2. No host `cd` before Compose: on this Linux workspace, fenced operator blocks start with `podman-compose -p hpcperfstats …`. Do not substitute another runtime's command form. A `cd` inside an `exec`/`run` shell is fine when the path is inside the container.

3. One block per service: if several commands target the same container (`web`, `db`, `valkey`, `rabbitmq`, `pipeline`, `proxy`), combine them into a single command (chain with `&&`, or wrap in `sh -lc '…'` / `bash -lc '…'`).

4. Copy/paste: each service gets one fenced `bash` block the operator can run as-is. Label the block with the service name and with what output to paste back.

5. Prefer `exec` on a running stack: `podman-compose -p hpcperfstats exec <service> …` when services are already up. Use `run --rm` only for one-off tasks that do not need the full running stack.

6. Do not split: avoid numbered micro-steps like "run A, then run B, then run C" on the same service when they can be one block.

7. Compose entry: `docker-compose.yaml` (from `docker-compose.yaml.example`, gitignored) lists `docker-compose.defaults.yaml` under `include:` and merges site overrides on top. Prefer `podman-compose -p hpcperfstats …` with no extra `-f` (default file discovery). Do not use `-f docker-compose.app.yaml` (obsolete). Ensure `docker-compose.yaml` exists before commands that need the full stack (`cp docker-compose.yaml.example docker-compose.yaml`).

8. Test overlay: workflow scripts use `tests/docker-compose.test-overlay.yaml` (gitignored). The committed template is `tests/docker-compose.test-overlay.yaml.example`; `compose_test_cmd.sh` copies it when missing. Do not commit local overlay edits without backporting the example.

## Paste safety

- Copying a code block out of the Claude Code TUI adds 2 leading spaces to every line, every time. The indent is not the operator's doing.
- Do not put a heredoc in a chat or plan block. The indented terminator is not the terminator, the shell sits at `>`, the operator presses Ctrl-C, and nothing runs. `<<-` does not help (it strips tabs only).
- Keep every pasted line at 68 characters or less. Copy/paste hard-wraps longer lines, so one long `-c "…"` line breaks the paste too. The Stop hook (`.claude/hooks/hook_stop.py`, `shell_block_issues`) rejects a final message whose `bash`/`sh` fence has a heredoc or a line over 68 characters (`PASTE_LINE_MAX`).
- For SQL, use a single-quoted `Q='…'` variable over short lines and `psql -c "$Q"` (see `.claude/skills/operator-commands/reference/db.md`). A double-quoted `Q="…"` built over several short lines also works when the SQL needs shell variables: use `'…'` SQL literals inside it, never `$$` (bash expands it to the PID).
- Incidents: `docs/history/operator-command-incidents.md`.

- Multi-line `python3 -c '…'`: write the program as `;`-separated statements on the first line and put every continuation line inside an open bracket, where Python ignores indentation. No `if 1:` and no indented `if` / `for` block. Test the block as written and with `sed 's/^/  /'` applied (see `.claude/skills/operator-commands/reference/monitor-nodes.md`).
- Spell a line count as `tail -n N`, never `tail -N` (with several files `tail -3 a b` fails: `tail: option used in invalid context -- 3`).
- Do not chain `&&` after a command that can fail or match nothing: an empty `grep` exits 1 and short-circuits the rest. Use `|| true`, `grep -c`, or a separate block.
- Do not nest `docker compose` / `podman-compose` inside `exec`: the images do not carry the host runtime CLI. Keep one host-side `exec` per command; host `logs` stay on the host.

## Resolve paths from INI first

Before operator commands touch archive, accounting, logs, or other on-disk data:

1. Do not hardcode `/hpcperfstats/...`, `/opt/hpcperfstats_data/...`, or site-specific paths unless the operator already pasted the resolved values.

2. First block (pipeline service): read paths from the production INI inside the container through `conf_parser` getters (not raw ConfigParser), then use those variables in all later commands in the plan:

```bash
podman-compose -p hpcperfstats exec pipeline su hpcperfstats -c 'python3 -c "
from hpcperfstats.dbload.lib import conf_parser as cfg
print(\"data_dir\", cfg.get_data_dir_path())
print(\"archive_dir\", cfg.get_archive_dir_path())
print(\"daily_archive_dir\", cfg.get_daily_archive_dir_path())
print(\"acct_path\", cfg.get_accounting_path())
"'
```

3. Substitute the printed values into later `exec`/`grep`/`stat` commands in the same plan (shell variables in the operator paste, or inline after the INI block in Completed findings).

4. Key names and sections: `hpcperfstats-ini-format.md` (`data_dir`, `archive_dir`, `daily_archive_dir`, `acct_path`, etc.).

When the operator already pasted the relevant `[PIPELINE]` / `[DEFAULT]` lines, skip the INI block and use their values.

Operator Python one-liners inside `pipeline` that touch `archive_dir`, `daily_archive_dir`, accounting paths or `sync_timedb` sidecars always use the `hpcperfstats.dbload.lib.conf_parser` getters (the same module the supervisor uses). Do not use raw `ConfigParser().get('PIPELINE', 'archive_dir')`.

| Getter | Use |
| --- | --- |
| `get_archive_dir_path()` | Raw archive tree, checkpoint `.sync_timedb_state.json`, `.sync_timedb_day_raw_removal/` |
| `get_daily_archive_dir_path()` | Daily `.tar` / sealed siblings |
| `get_accounting_path()` | Sacct / accounting file |

Getters honor the `PIPELINE` and legacy `PORTAL` sections and normalization. Bare `ConfigParser` often returns `None` for interpolated keys (e.g. `%(data_dir)s/archive`), which raises `TypeError: join … NoneType` on sidecar paths.

Hardcoded data roots (`/hpcperfstats/…`, `/opt/hpcperfstats_data/…`) in Pending `python3 -c` / `ls` blocks without `conf_parser` getters are an anti-pattern: the plan-write hook (`hook_plan_checks.py`, `service_block_issues`) denies the write to the live plan.

## Service-specific logs (not the raw pipeline firehose)

Pipeline logs are noisy: janitor ticks, unrelated days, imap deferrals and routine ingest lines drown the signal. Do not ask for unfiltered `docker compose logs pipeline` (the full firehose with no `grep`) as the primary diagnostic.

Do not use `docker compose logs … --tail=N` (or the podman-compose equivalent) in operator discovery blocks, plans or chat diagnostics.

Long-running `pipeline` containers accumulate days of `[sync_timedb]` stdout. Compose/Podman `--tail` reads only the last N lines of the retained buffer - often before the stall window - so `grep` returns empty or stale results even when matching lines exist earlier in the log.

| Do | Don't |
| --- | --- |
| Full log + grep: `docker compose -p hpcperfstats logs pipeline 2>&1 \| grep -E 'sig1\|sig2'` | `docker compose logs pipeline --tail=500` (with or without grep) |
| Limit after grep: `… \| grep -E '…' \| tail -40` when operator should paste only recent matches | `--tail` before `grep` |
| Separate service blocks - `pipeline` vs `proxy` vs `web` vs `db`; one hypothesis per labeled block | One giant mixed log paste |
| In-container `grep`/`tail` on a known log file path (after INI/`ls` confirms it exists) | Assume `/home/hpcperfstats/log/sync_timedb.log` exists (often missing - stdout only) |
| State what signal you need in the `#### <service> — …` label | "Paste pipeline logs" |

Corrected and bad log blocks by signal: `.claude/skills/operator-commands/reference/pipeline-logs.md`.

## Service mapping (default)

| Need | Service | Example shell |
| --- | --- | --- |
| Django / pytest / manage.py / app Python | `web` | `docker compose exec web bash -lc '…'` |
| PostgreSQL / Timescale | `db` | `docker compose exec db psql -h localhost -U hpcperfstats -c "…"` |
| Valkey | `valkey` | `podman-compose -p hpcperfstats exec valkey valkey-cli -n 1 …` |
| RabbitMQ | `rabbitmq` | `docker compose exec rabbitmq rabbitmqctl …` |
| Ingest / sync_timedb / pipeline data | `pipeline` | `docker compose exec pipeline su hpcperfstats -c '…'` |
| nginx / proxy logs | `proxy` | `docker compose logs proxy 2>&1 \| grep -E 'error\|warn' \| tail -40` |

Match `docs/reference/compose-services.md` *Common commands* and `readme-installation-sync.md` (`docker compose exec <service>` over hardcoded container names).

## Container introspection tools

The pipeline and web images ship read-only diagnostic tools (`py-spy`, `gdb`, `lsof`, `ps`/`top`/`pgrep`, `strace`, `nc`); the table and their anti-patterns are in `.claude/skills/operator-commands/reference/pipeline-processes.md`.

Rules for those tools:

1. Run on `pipeline` (or `web`) via `docker compose exec … su hpcperfstats -c '…'` unless the target is another service's port (then `nc` from `pipeline` or `web` is fine).

2. Read-only: do not ask operators to `kill -9`, modify processes, or leave `gdb`/`strace` attached indefinitely.

3. Combine with INI-resolved paths and filtered logs, e.g. `py-spy` on the `sync_timedb` supervisor PID after grep confirms a stall signature.

4. Label the block with which signal you need (stack sample, open files, port open, syscall on `open`/`read`).

## Narrow exceptions (host is OK)

- Podman availability/storage: `podman_runtime_require` per `podman-runtime.md`.

- Starting or stopping the stack: `podman-compose -p hpcperfstats up`, `down`, or `logs` without `exec` (see `README.md`).

- Committed workflow scripts: point operators at `tests/run_*_workflow.sh` instead of re-deriving long `compose_test` invocations when a script already encodes the overlay (`docker-compose-non-unit-testing.md`).

## Plans and blocked work

- In live plans (`.plans/*.plan.md`), record operator commands under `## Operator discovery` -> `### Pending commands` with service-labeled blocks and the expected output to return. On results, append `### Completed findings` (asked vs found), remove the spent command block, and update Problem and facts if needed (`plan-live-disk-sync.md`).

- Pending `bash` fences must be fully executable as pasted. Do not put these inside a fence: `#` comments, "Operator: ...", placeholders that require the operator to invent steps, or prose that is not a shell command. Intent and paste-back expectations live only in the `#### service — …` label and in prose outside the fence.

- In committed `docs/plans/` design baselines, use the same Operator discovery shape when the baseline documents operator steps.

- Proactively request read-only pastes during planning when logs, RSS, cgroup stats, file sizes, or DB/Valkey facts would improve root-cause analysis or fix design; no redeploy is required (`deploy-ini-with-code-no-phase-zero.md`).

- Also use commands when blocked mid-implementation or for post-deploy verification after a release redeploy.

- Do not use command blocks to ask for production INI edits or a container restart before code ships: that is a redeploy, not data gathering.

- When facts are missing and would change the plan, do not guess: ask for the paste (`plan-creation-contract.md` -> *Grounding*).

- When a command fails, update the `operator-commands` skill reference in the same task per the lessons-learned law below; do not repeat broken patterns in new plans.

## Lessons learned: when an operator block fails

This law applies when operator discovery commands fail, return empty or wrong output, or the same broken paste pattern appears in several plans.

When an operator reports that a Pending commands block failed (wrong path, wrong user, missing overlay file, grep too broad, empty result, permission denied, etc.):

1. Fix the plan in the same turn: update Operator discovery on disk (`plan-live-disk-sync.md`) and record what failed in Completed findings.

2. Update the `operator-commands` skill in the same task: in the reference file for the area (`.claude/skills/operator-commands/reference/<area>.md`), add or extend:

   - Anti-pattern: what failed and why (one line).

   - Corrected pattern: a copy/paste block that works on this deployment shape.

   - Optional Lessons learned bullet under the relevant section (logs, INI paths, service choice).

3. Do not reuse the failed command verbatim in future plans; cite the corrected skill reference instead.

If the failure reveals a recurring gap (not a one-off typo), also add a one-line cross-link in `deploy-ini-with-code-no-phase-zero.md` or `hpcperfstats-ini-format.md` when INI/path semantics were wrong.

What counts as failed (each dated failure the old rule listed is now an anti-pattern in the skill reference; the incident list is in `docs/history/operator-command-incidents.md`):

- Non-zero exit, `command not found`, wrong container user (`su hpcperfstats` vs root).

- Path does not exist - especially when the command hardcoded `/hpcperfstats/...` instead of INI-resolved paths.

- A leading `cd HPCPerfStats` (or any host `cd`) before `docker compose` in operator paste blocks: forbidden by Mandatory format above; state the cwd in prose only.

- Duplicate command blocks that already failed in an earlier plan for the same site.

Same-task checklist:

| Step | Action |
| --- | --- |
| 1 | Operator paste or error message captured in plan Completed findings |
| 2 | Pending block removed or replaced with corrected block |
| 3 | `operator-commands` skill reference updated (anti-pattern + fix) |
| 4 | New plans use the corrected pattern only |

Narrow exceptions to the lessons-learned law:

- One-off operator typo in the paste (operator ran the wrong block) - fix the plan only; no rule edit required.

- Environment outage (compose down, disk full) - document blocker in plan; no rule change unless the command shape was wrong.

## Overlap

- `podman-runtime.md`: rootless runtime, `/data` storage, project isolation, and conservative cleanup.

- `docker-compose-non-unit-testing.md`: agents run `tests/run_*_workflow.sh`; operators doing the same follow those scripts or the one-block `compose_test` pattern inside them.

- `readme-installation-sync.md`: long-lived operator docs in `README.md` / `docs/how-to/develop/run-tests.md` use the same `docker compose exec` shape.

- `workspace-layout-and-python-env.md`: the host `.venv` is for agent-side unit work, not operator production diagnostics.

- `plan-live-disk-sync.md`: operator discovery findings table; findings and pending updates on disk only; retire pending blocks when results arrive; disk-only plan authority.

- `deploy-ini-with-code-no-phase-zero.md`: read-only operator data gathering anytime; INI change + restart only with a code redeploy; failures often mean paths should have come from INI first.

- The `operator-commands` skill: the catalog of corrected command shapes and anti-patterns (this rule's laws win on conflict); the lessons-learned law above requires writing failures back into its reference files.

- `operator-command-lessons-learned` is merged into this rule (lessons-learned law above): when operator commands fail, write the fix back into the skill reference in the same task.

- `hpcperfstats-ini-format.md`: INI key names and sections for path resolution before `exec`/`grep` on data dirs.

- Hooks: the plan-write hook (`hook_plan_checks.py`, `operator_discovery_issues` / `service_block_issues`) denies a write to `.plans/*.plan.md` when Pending commands break the content anti-patterns (several `####` blocks for one service, host `cd`, `--tail`/`--since` before grep, unfiltered logs, heredoc through exec, hardcoded `/hpcperfstats/` without `conf_parser`, raw ConfigParser for `archive_dir`). When Operator discovery is `in progress` or Pending has bash blocks, the edit gate (`hook_gate.py`) also denies the write until the `operator-commands` reference file for each service area the Pending blocks touch was Read in full (no `limit`/`offset`; a partial Read does not count). Reading this rule alone is not sufficient; the plan disk file must pass those checks.

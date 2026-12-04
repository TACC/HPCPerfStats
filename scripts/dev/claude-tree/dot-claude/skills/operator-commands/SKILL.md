---
name: operator-commands
description: "Write commands the operator runs (plan Operator discovery blocks, blocked diagnostics, post-deploy checks, node and host blocks): the format laws an operator paste block must meet, the procedure for writing one, and corrected command blocks plus anti-patterns by area (db, pipeline logs, pipeline Python, pipeline processes, podman-compose, Valkey/RabbitMQ, monitor nodes, GPU, host). Load before writing any operator block; read the area's reference file in full while a plan's Operator discovery is in progress."
---
# Operator Commands

Use this skill whenever the operator (not the agent) must run commands: on a production
host, in its podman containers, or on a compute node. The laws live in the rule
`.claude/rules/compose-operator-terminal-commands.md`; this skill restates them as a
checklist, gives the writing procedure, and holds the catalog of corrected blocks and
anti-patterns in `reference/`. When this file and the rule disagree, the rule wins.

## Format laws (checklist)

Every operator paste block meets all of these before it goes into a plan, a doc or a reply:

1. Read-only unless the user says otherwise; output is bounded (filters, `| tail -n N`
   after `grep`, `LIMIT`, `timeout`).
2. One fenced `bash` block per service (`web`, `db`, `valkey`, `rabbitmq`, `pipeline`,
   `proxy`, or one host / node), labeled `#### <service> - <what to paste back>`.
3. No host `cd`: compose blocks start with `podman-compose -p hpcperfstats ...`; the
   working directory is stated once in prose.
4. `exec` on the running stack, not `run`, unless the task is a one-off that needs no stack.
5. Paths come from the INI first, through `hpcperfstats.dbload.lib.conf_parser` getters
   inside `pipeline`; no hardcoded `/hpcperfstats/...` or `/opt/hpcperfstats_data/...`
   unless the operator already pasted the resolved value.
6. Service logs are filtered: `logs <service> 2>&1 | grep -E '...'` over the full buffer,
   `tail` only after `grep`, never `--tail` on `compose logs`, never the unfiltered firehose.
7. Paste safety: no heredoc; no line over 68 characters (the Claude Code TUI copy adds a
   2-space indent to every line, and copy/paste hard-wraps long lines). SQL goes in a
   single-quoted `Q='...'` variable over short lines with `psql -c "$Q"`.
8. Fully executable as pasted: no `#` comments, no "Operator: ..." prose, no placeholders
   such as `REPLACE_WITH_*` that the operator must fill in. Intent lives in the label and
   in prose outside the fence.
9. A fallible command does not short-circuit the rest: no `&&` after a command that can
   fail or match nothing (an empty `grep` exits 1); use `|| true`, `grep -c`, or a
   separate block.
10. No nested `docker compose` / `podman-compose` inside `exec`: one host-side `exec` per
   command; host `logs` stay on the host.
11. Multi-line `python3 -c '...'` is `;`-separated statements on the first line with every
   continuation line inside an open bracket: no `if 1:`, no indented `if` / `for` block.
   Test it as written and with `sed 's/^/  /'` applied.
12. `tail -n N`, never `tail -N`.

## Procedure

1. Name the facts you need and the hypothesis each one tests. Ask only for what would
   change the plan or the fix.
2. Pick the area of each block and read `reference/<area>.md` in full (required while a
   plan's `## Operator discovery` is `in progress`; the edit gate checks a full Read of
   every reference file).
3. Start from a corrected block in that reference. Search it for the symbols, getters,
   columns and log strings you are about to use; do not invent a getter, model field,
   module or CLI subcommand that the reference or the code does not show. Grep the code
   (`log_print(`, model fields, `conf_parser` defs) for anything the reference does not
   cover.
4. If the block needs paths, put the INI getter block (`pipeline`) first and reuse its
   printed values.
5. Write one block per service with its label and the expected output. Combine commands
   for the same service into that block.
6. Check the block against the format laws above. Re-wrap any line over 68 characters:
   split shell lines with `\`, SQL into a `Q='...'` variable, Python into short adjacent
   string literals or named intermediates. Many reference blocks predate the
   68-character law and some use `docker compose`; re-wrap them and use
   `podman-compose -p hpcperfstats` when you reuse them.
7. In a plan, put the blocks under `## Operator discovery` -> `### Pending commands` and
   set its status. When results arrive, record them in `### Completed findings` (asked vs
   found) and remove the spent block.

## When a block fails

Follow the lessons-learned law in the rule in the same task: fix the plan, then add the
anti-pattern (what failed and why, one line, with site and date) and the corrected block
to the area's reference file here. Do not reuse the failed shape. A one-off operator typo
or an environment outage needs a plan update only.

## Reference files

| File | Area |
| --- | --- |
| `reference/db.md` | `db` service: psql flags, `Q=` SQL blocks, `host_data` / `job_data` / `metrics_data` query shapes and costs, ORM field names, Timescale functions, PG checkpointer |
| `reference/pipeline-logs.md` | `logs pipeline` greps by signal, retired log lines, the ingest-rate analyzer |
| `reference/pipeline-python.md` | `python3 -c` in `pipeline`: `conf_parser` getters, sync_timedb sidecars, Django bootstrap, source fingerprints, job store, gz migrate |
| `reference/pipeline-processes.md` | In-image introspection tools, process and thread census, py-spy, `comm` and thread titles |
| `reference/podman-compose.md` | podman-compose command shapes and quoting, volumes, Valkey startup, good and bad examples |
| `reference/valkey-rabbitmq.md` | `valkey-cli -n N`, cache-key census, `rabbitmqctl` |
| `reference/monitor-nodes.md` | Root shells on compute nodes: unit and package names, build tools, debug shm, pasted Python and shell shapes, per-thread CPU |
| `reference/gpu.md` | `dcgmi` / `nvidia-smi` / `xpumcli` discovery and GPU poison probes |
| `reference/host.md` | Site host shell: outages, container exit state, host tools, container-to-host paths, device busy, TLS |

Dated incident narrative that used to sit in the rules is in
`docs/history/operator-command-incidents.md` (not maintained).

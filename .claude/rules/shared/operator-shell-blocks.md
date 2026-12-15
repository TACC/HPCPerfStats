# Operator shell blocks (both stacks)

Every `bash` or `sh` block a person is meant to paste (a chat reply, a plan's Operator discovery, a doc, a subagent report the session relays), on any host: the dev host, a production host, a compute node. Container sessions load this rule at start; the `monitor` agent Reads it before its first monitor edit (edit gate). Stack-specific shapes stay in their own rules: compose service blocks in `compose-operator-terminal-commands.md`, node blocks in the `operator-commands` skill (`.claude/skills/operator-commands/reference/monitor-nodes.md`).

## Paste safety

Copying a block out of the Claude Code terminal indents every line by 2 spaces, and a paste hard-wraps long lines. So:

- No heredoc, `<<-` included: the indented terminator never matches, the shell waits at `>`, and nothing runs.
- No line over 68 characters (68 plus the 2-space indent).
- Multi-line `python3 -c '...'`: `;`-separated statements on the first line, every continuation line inside an open bracket; no indented `if` / `for` block. Test the block as written and with `sed 's/^/  /'` applied.

The Stop hook (`.claude/hooks/hook_stop.py`) rejects a final message whose bash/sh fence has a heredoc or a line over 68 characters.

## Waiting on a block

A `## Waiting on` bullet that asks the user to run, paste or apply a command (`- you: run ...`) must have that complete command block printed in the same message. Never point to a block in an earlier message, a plan file or a label ("the round-6 block", "Block 2 from my previous message"): reprint it in full every time.

The Stop hook (`.claude/hooks/hook_stop.py`, `waiting_on_issues`) rejects a final message whose `## Waiting on` has a `- you:` bullet that asks to run, paste or execute something while the message has no shell block, or that points to an earlier or previous message.

## Shape

- Load the `operator-commands` skill before writing a block; start from its corrected block for the area, never from one of its anti-patterns.
- One block per target (host, container, service) with every command for that target; label it with the target and the output to paste back. Do not split one target's commands into numbered micro-steps.
- Fences are fully executable as pasted: no `#` comments, placeholders or prose inside the fence. Intent goes in the label and the prose around it.
- Read-only unless the user says otherwise, with bounded output (`grep ... | tail -n 40`, `head`). No `kill -9`, no debugger left attached, no config edit or restart presented as data gathering.
- Hosts other than the dev host get base tools only (`grep`, not `rg`; no `bc`, `parallel`, `pv`, `mlr`) unless verified there; `CLAUDE.local.md` lists per-host tools.
- Packages that need root (`dnf`) go to the user as a paste block; never assume them installed.

## Shell idioms

- `tail -n N`, never `tail -N`.
- Never chain `&&` after a command that can fail or match nothing (an empty `grep` exits 1): use `|| true`, `grep -c` or a separate line.
- Shell tests under `set -o pipefail` check output with a here-string (`grep -q -- "$pat" <<<"$out"`), not `echo "$out" | grep -q`, which can die of SIGPIPE.

## When a block fails

Record what failed (in the plan when there is one) and, in the same task, add the anti-pattern and the corrected block to the `operator-commands` skill reference for that area. Never reuse a failed block.

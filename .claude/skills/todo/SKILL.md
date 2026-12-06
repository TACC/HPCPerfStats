---
name: todo
description: Show or update the backlog of planned-but-unstarted work in .plans/TODO.md. Use when the user types /todo, asks what is on the backlog, or asks to add, change, link a plan to, or close a backlog item.
argument-hint: "[request about the backlog]"
---

# Backlog (`.plans/TODO.md`)

Read `${CLAUDE_PROJECT_DIR}/.plans/TODO.md` (the backlog of planned work not yet started; the
file is gitignored and lives next to the live plans in `.plans/`).

If no arguments were given: list the Open items as a short table (number, title, status, plan,
session) and stop.

## Session column

Each time you show the Open table, fill a `session` column from the live session list:

1. Call the recall MCP tool `sessions_list` (load it with ToolSearch
   `select:mcp__recall__sessions_list` if needed). It lists the other live sessions in this
   workspace with their state (`working` or `idle`), last activity, task, note and the files they
   edited in the last 30 minutes. It leaves out this session: count this session too, as
   `working`, when it edited one of the item's files.
2. A session is on an item when one of its recently edited files is the item's plan
   (`.plans/<name>.plan.md` from the `Plan:` line) or lies under the item's unlazy scope
   (`.unlazy/<name>/`, named in the status or matching the plan name), or when its task or note
   names that plan, that scope or the item.
3. Write each match as `<first 8 chars of the session id> (working|idle, <last active> ago)`,
   several when several match, and `none` when nothing matches.

A match is a guess from recent edits: a session that has not touched the item's files for 30
minutes does not show, and two items that share a plan can match the same session. If
`sessions_list` is unavailable, write `unknown` in the column and say why below the table.

If arguments were given ($ARGUMENTS): treat them as a request about the backlog, for example
add an item, change a status, link a plan, or move an item to Done. Edit `.plans/TODO.md`
following the "How to use it" section at its top, then show the updated Open table.

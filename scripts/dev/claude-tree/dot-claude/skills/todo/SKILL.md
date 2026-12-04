---
name: todo
description: Show or update the backlog of planned-but-unstarted work in .plans/TODO.md. Use when the user types /todo, asks what is on the backlog, or asks to add, change, link a plan to, or close a backlog item.
argument-hint: "[request about the backlog]"
---

# Backlog (`.plans/TODO.md`)

Read `${CLAUDE_PROJECT_DIR}/.plans/TODO.md` (the backlog of planned work not yet started; the
file is gitignored and lives next to the live plans in `.plans/`).

If no arguments were given: list the Open items as a short table (number, title, status, plan)
and stop.

If arguments were given ($ARGUMENTS): treat them as a request about the backlog, for example
add an item, change a status, link a plan, or move an item to Done. Edit `.plans/TODO.md`
following the "How to use it" section at its top, then show the updated Open table.

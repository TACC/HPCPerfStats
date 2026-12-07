---
paths:
  - "monitor/**"
---
# Plan Live Disk Sync

Live plan file on disk is the only source of truth - chat does not count

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory. Also read it when you create or implement a plan, run operator discovery, or edit `.plans/`.

## Law (non-negotiable)

1. Disk is authority - the live plan at `.plans/<name>.plan.md` in the checkout is the only record of plan state, facts, operator results, and todo progress.
2. Chat does not count - summaries, discoveries, command results, approach changes, or todo completions in agent chat do not advance the plan unless the same turn includes a Write or Edit to the live plan file.
3. TodoWrite does not count - session todos are secondary; sync `status: completed` in the plan frontmatter on disk when a step finishes (`plan-completion-gate.md`).
4. Every iteration - any turn that learns a fact, runs or receives operator output, changes scope, or completes a plan step must update the plan file before the turn ends.

## Plan disk file section (required in every plan)

Every plan body must include `## Plan disk file` near the top with:

- Live path - absolute or workspace-relative path ending in `.plans/<name>.plan.md`
- Last updated - ISO date (YYYY-MM-DD) of the most recent disk edit
- One line stating chat is not authoritative

## Operator discovery phase

When facts are missing and the operator must run commands (host `make check`, RabbitMQ/consumer diagnostics, or full-stack compose per `workspace-guardrails.md`):

1. Add or keep `## Operator discovery` in the plan with Status: `not needed` | `in progress` | `complete`.
2. Pending commands - under `### Pending commands`, group by environment (host monitor build, compose service, etc.); one copy/paste block per target. HPCPerfStats compose blocks are container work: a container agent writes them under its own rules (one agent per stack, `monitor-workspace-contract.md`); the monitor agent names the facts it needs.
3. Completed findings - table: `# | Target | Asked for | Found | Date`.
4. When results arrive - append a Completed findings row, remove spent commands from Pending, update Problem and facts / Approach, set Status to `complete` when nothing pending.
5. New commands - add under Pending commands in the same `## Operator discovery` section.

## Forbidden

- Reporting plan progress in chat without a matching disk edit in that turn.
- Leaving completed operator commands in Pending commands.
- Writing a live plan under `HPCPerfStats/docs/plans/` (template only - live work uses `.plans/`).

## Overlap

- `plan-creation-contract.md` - plan structure, grounding, completion bar.
- `plan-template-enforcement.md` - PLAN_TEMPLATE shape and close gate.
- `plan-completion-gate.md` - frontmatter todo sync on disk when implementing.
- `workspace-guardrails.md` - when operator discovery needs full-stack compose commands.

---
paths:
  - "monitor/**"
---
# Plan Live Disk Sync

Live plan file on disk is the only source of truth — chat and CreatePlan do not count

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match (plan create, plan implement, operator discovery, `.cursor/plans/` edits), **Read this file before editing**. Triggered rules are mandatory, not optional.

## Law (non-negotiable)

1. **Disk is authority** — the live plan at **`<workspace_root>/.cursor/plans/<name>.plan.md`** is the **only** record of plan state, facts, operator results, and todo progress.
2. **Chat does not count** — summaries, discoveries, command results, approach changes, or todo completions **in agent chat** do **not** advance the plan unless the **same turn** includes a **Write** or **StrReplace** to the live plan file.
3. **CreatePlan does not count alone** — Cursor **`CreatePlan`** output must be **mirrored or superseded** by a disk write to **`.cursor/plans/*.plan.md`** in the **same turn** before claiming the plan exists or progressed.
4. **TodoWrite does not count** — session todos and Plan UI YAML are secondary; sync **`status: completed`** in the plan frontmatter on disk when a step finishes (`plan-completion-gate.mdc`).
5. **Every iteration** — any turn that learns a fact, runs or receives operator output, changes scope, or completes a plan step **must** update the plan file **before** the turn ends.

## Plan disk file section (required in every plan)

Every plan body must include **`## Plan disk file`** near the top with:

- **Live path** — absolute or workspace-relative path ending in `.cursor/plans/<name>.plan.md`
- **Last updated** — ISO date (YYYY-MM-DD) of the most recent disk edit
- One line stating chat/CreatePlan are not authoritative

## Operator discovery phase

When facts are missing and the operator must run commands (host `make check`, RabbitMQ/consumer diagnostics, or full-stack compose per **`out-of-monitor-hpcperfstats-rules.mdc`**):

1. Add or keep **`## Operator discovery`** in the plan with **Status:** `not needed` | `in progress` | `complete`.
2. **Pending commands** — under **`### Pending commands`**, group by **environment** (host monitor build, compose service, etc.); **one copy/paste block per target**. For HPCPerfStats compose, follow **`compose-operator-terminal-commands.mdc`** in the hpcperfstats rules tree (one `bash` block per service).
3. **Completed findings** — table: `# | Target | Asked for | Found | Date`.
4. **When results arrive** — append a **Completed findings** row, **remove** spent commands from **Pending**, update **Problem and facts** / **Approach**, set **Status** to `complete` when nothing pending.
5. **New commands** — add under **Pending commands** in the same **`## Operator discovery`** section.

## Forbidden

- Reporting plan progress in chat **without** a matching disk edit in that turn.
- Leaving completed operator commands in **Pending commands**.
- Writing a live plan under **`HPCPerfStats/docs/plans/`** (template only — live work uses **`.cursor/plans/`**).

## Overlap

- **`plan-creation-contract.mdc`** — plan structure, grounding, completion bar.
- **`plan-template-enforcement.mdc`** — PLAN_TEMPLATE shape and close gate.
- **`plan-completion-gate.mdc`** — frontmatter todo sync on disk when implementing.
- **`out-of-monitor-hpcperfstats-rules.mdc`** — when operator discovery needs full-stack compose commands.

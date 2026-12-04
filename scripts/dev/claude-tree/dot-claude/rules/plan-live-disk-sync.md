---
paths:
  - ".plans/**"
  - "docs/plans/**"
---
# Plan Live Disk Sync

Live plan file on disk is the only source of truth — chat and CreatePlan do not count

**Activation:** `alwaysApply: false` — when triggers in `agent-discipline-core.mdc` match (plan create, plan implement, operator discovery, `.cursor/plans/` edits), **Read this file before editing**. Triggered rules are mandatory, not optional.

## Law (non-negotiable)

1. **Disk is authority** — the live plan at **`<workspace_root>/.cursor/plans/<name>.plan.md`** is the **only** record of plan state, facts, operator results, and todo progress.
2. **Chat does not count** — summaries, discoveries, command results, approach changes, or todo completions **in agent chat** do **not** advance the plan unless the **same turn** includes a **Write** or **StrReplace** to the live plan file.
3. **CreatePlan does not count alone** — Cursor **`CreatePlan`** output must be **mirrored or superseded** by a disk write to **`.cursor/plans/*.plan.md`** in the **same turn** before claiming the plan exists or ending the turn. Hooks enforce this: **`check-create-plan-disk-sync.py`** (postToolUse), **`check-block-until-plan-disk.py`** (preToolUse), and **`check-close-gate.py`** (stop — unconditional when CreatePlan ran without a disk write).
4. **Plan UI / edit window is not authoritative** — Do **not** open, author, or edit a plan in the **Cursor Plan UI / plan edit window** unless **`<workspace_root>/.cursor/plans/<name>.plan.md` already exists on disk** from a **Write/StrReplace in the same or a prior turn**. **Disk-first:** Write the full plan file, then use Plan UI only as a read-only mirror of disk state — never CreatePlan-only or UI-first authoring (`plan-template-enforcement.mdc`).
5. **TodoWrite does not count** — session todos and Plan UI YAML are secondary; sync **`status: completed`** in the plan frontmatter on disk when a step finishes (`plan-completion-gate.mdc`).
6. **Every iteration** — any turn that learns a fact, runs or receives operator output, changes scope, or completes a plan step **must** update the plan file **before** the turn ends.

## Plan disk file section (required in every plan)

Every plan body must include **`## Plan disk file`** near the top with:

- **Live path** — absolute or workspace-relative path ending in `.cursor/plans/<name>.plan.md`
- **Last updated** — ISO date (YYYY-MM-DD) of the most recent disk edit
- One line stating chat/CreatePlan are not authoritative

## Operator discovery phase

When facts are missing and the operator must run commands (`compose-operator-terminal-commands.mdc`, `plan-creation-contract.mdc` → *Grounding*):

1. Add or keep **`## Operator discovery`** in the plan with **Status:** `not needed` | `in progress` | `complete`.
2. **Pending commands** — under **`### Pending commands`**, group by Compose **service**; **one copy/paste `bash` block per service** (chain commands on the same container with `&&` or `sh -lc '…'`). Label each block with service name and what output to paste back.
3. **Completed findings** — under **`### Completed findings`**, use a table: `# | Service | Asked for | Found | Date`.
4. **When partial or full results arrive** — in the **same turn**:
   - append a **Completed findings** row (what was asked, what was found),
   - **remove** the corresponding command(s) from **Pending commands** (do not leave stale copy/paste blocks),
   - update **Problem and facts** / **Approach** if the finding changes the plan,
   - set **Status** to `complete` when no pending commands remain.
5. **New commands** — add them under **Pending commands** in the **same** **`## Operator discovery`** section; do not start a new ad-hoc phase in chat.

## What to update on disk (same turn)

| Event | Plan sections to update |
|-------|-------------------------|
| New fact from code/logs/tests | **Problem and facts**, **Invariants / edge cases** |
| Operator paste received | **Operator discovery** (findings + pending), **Problem and facts** |
| Scope or step order change | **Approach**, implementation todos in frontmatter |
| Test/design decision | **Testing**, **Implementation** |
| Step finished | frontmatter todo `status: completed`, **Approach** checkboxes if used |

## Forbidden

- Reporting “updated the plan” or “operator found X” in chat **without** a matching disk edit in that turn.
- **Opening or editing a plan in the Cursor Plan UI / plan edit window** when the live **`.cursor/plans/<name>.plan.md` file does not exist on disk** — write disk first, then open UI if needed.
- **CreatePlan-only or UI-first authoring** — never treat Plan UI or CreatePlan as the first plan artifact; disk file must exist before Plan UI is used for editing.
- Leaving completed operator commands in **Pending commands**.
- Splitting operator discovery across chat threads without merging results into the plan file.
- Writing live plans only under **`docs/plans/`** (committed baselines only — live work uses **`.cursor/plans/`**).

## Overlap

- **`plan-creation-contract.mdc`** — plan structure, grounding, completion bar.
- **`plan-template-enforcement.mdc`** — PLAN_TEMPLATE shape and close gate.
- **`plan-completion-gate.mdc`** — frontmatter todo sync on disk when implementing.
- **`compose-operator-terminal-commands.mdc`** — command block format per service; INI paths first; filtered service-specific logs.
- **`operator-command-lessons-learned.mdc`** — update operator-command rules when pastes fail.
- **`deploy-ini-with-code-no-phase-zero.mdc`** — read-only operator gathering anytime; no pre-code INI redeploy.

## Hooks (enforced)

Cursor **`preToolUse`** / **`stop`** hooks (`cursor-hooks/`):

1. **Deny** `Write`/`StrReplace` to `.cursor/plans/*.plan.md` until plan-authoring `.mdc` files + `PLAN_TEMPLATE.md` are Read this turn (same set as CreatePlan). Mid-turn Reads are proven via the **turn-activity ledger** (`<transcript>.hpc_turn_activity.jsonl`, `fcntl.flock`) unioned with the lagging transcript — agents must not serialize Reads solely to paper over hook races.
2. **Stop always** runs the close-gate (Agent rule dispatch + Final code review + Post-implementation review + Read-before-edit proof) when CreatePlan ran **or** any live plan file was edited (transcript **or** ledger) — no soft-phrasing escape hatch. Stop unions the same ledger for Read proof and CreatePlan↔disk sync.
3. After CreatePlan, pending disk sync is cleared by **any** same-turn live plan Write/StrReplace recorded in the transcript **or** ledger (before or after CreatePlan). A leftover `.cursor/plans/*.plan.md` from a **prior** turn does **not** clear pending.
4. When Operator discovery needs commands (`in progress` or Pending bash blocks), deny plan Write unless `compose-operator-terminal-commands.mdc` and `operator-command-lessons-learned.mdc` were Read **full-file** (no `limit`/`offset`) this turn (transcript **or** ledger).
5. Edit-triggered rule Read checks use **this turn only** (`last_turn_rows` **unioned** with the ledger), not the full transcript / prior turns.

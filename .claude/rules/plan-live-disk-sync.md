---
paths:
  - ".plans/**"
  - "docs/plans/**"
---
# Plan Live Disk Sync

Live plan file on disk is the only source of truth - chat does not count

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory. Also read it when you create or implement a plan or run operator discovery.

## Law (non-negotiable)

1. Disk is authority - the live plan at `.plans/<name>.plan.md` is the only record of plan state, facts, operator results, and todo progress.
2. Chat does not count - summaries, discoveries, command results, approach changes, or todo completions in agent chat do not advance the plan unless the same turn includes a Write or Edit to the live plan file.
3. A plan exists only on disk - a plan drafted anywhere else must be written to `.plans/*.plan.md` in the same turn before claiming the plan exists or ending the turn.
4. Disk-first - Write the full plan file before any other plan authoring; never chat-only authoring (`plan-template-enforcement.md`).
5. TodoWrite does not count - session todos are secondary; sync `status: completed` in the plan frontmatter on disk when a step finishes (`plan-completion-gate.md`).
6. Every iteration - any turn that learns a fact, runs or receives operator output, changes scope, or completes a plan step must update the plan file before the turn ends.

## Plan disk file section (required in every plan)

Every plan body must include `## Plan disk file` near the top with:

- Live path - absolute or workspace-relative path ending in `.plans/<name>.plan.md`
- Last updated - ISO date (YYYY-MM-DD) of the most recent disk edit
- One line stating chat is not authoritative

## Operator discovery phase

When facts are missing and the operator must run commands (`compose-operator-terminal-commands.md`, `plan-creation-contract.md` -> *Grounding*):

1. Add or keep `## Operator discovery` in the plan with Status: `not needed` | `in progress` | `complete`.
2. Pending commands - under `### Pending commands`, group by Compose service; one copy/paste `bash` block per service (chain commands on the same container with `&&` or `sh -lc '…'`). Label each block with service name and what output to paste back.
3. Completed findings - under `### Completed findings`, use a table: `# | Service | Asked for | Found | Date`.
4. When partial or full results arrive - in the same turn:
   - append a Completed findings row (what was asked, what was found),
   - remove the corresponding command(s) from Pending commands (do not leave stale copy/paste blocks),
   - update Problem and facts / Approach if the finding changes the plan,
   - set Status to `complete` when no pending commands remain.
5. New commands - add them under Pending commands in the same `## Operator discovery` section; do not start a new ad-hoc phase in chat.

## What to update on disk (same turn)

| Event | Plan sections to update |
| --- | --- |
| New fact from code/logs/tests | Problem and facts, Invariants / edge cases |
| Operator paste received | Operator discovery (findings + pending), Problem and facts |
| Scope or step order change | Approach, implementation todos in frontmatter |
| Test/design decision | Testing, Implementation |
| Step finished | frontmatter todo `status: completed`, Approach checkboxes if used |

## Forbidden

- Reporting "updated the plan" or "operator found X" in chat without a matching disk edit in that turn.
- Leaving completed operator commands in Pending commands.
- Splitting operator discovery across chat threads without merging results into the plan file.
- Writing live plans only under `docs/plans/` (committed baselines only - live work uses `.plans/`).

## Overlap

- `plan-creation-contract.md` - plan structure, grounding, completion bar.
- `plan-template-enforcement.md` - PLAN_TEMPLATE shape and close gate.
- `plan-completion-gate.md` - frontmatter todo sync on disk when implementing.
- `compose-operator-terminal-commands.md` - command block format per service; INI paths first; filtered service-specific logs.
- The lessons-learned law in `compose-operator-terminal-commands.md` - update operator-command rules when pastes fail.
- `deploy-ini-with-code-no-phase-zero.md` - read-only operator gathering anytime; no pre-code INI redeploy.

## Hooks (enforced)

Claude hooks (`.claude/hooks/hpc_claude_hooks.py` with `hook_gate.py`, `hook_plan_checks.py`, `hook_stop.py`):

1. Deny `Write`/`Edit` to `.plans/*.plan.md` until the plan-authoring rules are loaded for the ledger epoch (`hook_gate.py`), and deny a plan write that lacks a PLAN_TEMPLATE section (`hook_plan_checks.py`, `plan_write_issues`). Loads are proven by the session ledger (`hook_ledger.py`) - agents must not serialize Reads solely to paper over hook races.
2. Stop always runs the close-gate (Agent rule dispatch + Final code review + Post-implementation review + load proof) when any live plan file was edited - no soft-phrasing escape hatch (`hook_stop.py`).
3. A leftover `.plans/*.plan.md` from a prior turn does not count as this turn's plan update.
4. When Operator discovery needs commands (`in progress` or Pending bash blocks), deny the plan write unless the `operator-commands` skill reference file(s) the Pending blocks touch were read in full (no `limit`/`offset`) for the ledger epoch (`hook_gate.py`, `operator_reference_files`).
5. Edit-triggered rule load checks use the current ledger epoch only (`hook_ledger.py`), not earlier epochs.

Mentions removed from this rule in the migration: [plan-live-disk-sync-incidents](../../docs/history/plan-live-disk-sync-incidents.md).

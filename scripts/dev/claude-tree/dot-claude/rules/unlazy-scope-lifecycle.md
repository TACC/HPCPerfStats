---
paths:
  - "**/.unlazy-retired/**"
  - "**/.unlazy/**"
  - ".unlazy-retired/**"
  - ".unlazy/**"
---
# Unlazy Scope Lifecycle

Unlazy scope lifecycle - when an `.unlazy/<scope>/` pipeline is finished, abandoned or stale, retire it to `.unlazy-retired/` or delete it; keep only live scopes under `.unlazy/`

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory. Also read it when you create, close or clean up an unlazy scope (the `unlazy` skill, `/unlazy`, `GATES.md` ledgers), or when the Stop hook names a scope you do not own.

The unlazy Stop hook (`.claude/hooks/unlazy_stop_gate.py` wrapping the skill's `stop-hook.mjs`) reads every scope directory under `<root>/.unlazy/`, where `<root>` is the session cwd (the workspace root or the `HPCPerfStats/` checkout). A session's bound scope (`session` file) blocks the turn while it has unmet gates. When a root holds exactly one scope, the hook applies it to every session whose cwd is that root, bound or not; with several scopes and none bound, the hook prints an "N pipelines ... not blocking" message on every stop. Finished and stale scopes left there are noise at best and a wrong block at worst. `.unlazy/` should hold only live work.

## When a scope is done

At the close of an unlazy task, in the same turn:

1. Every gate is `met` or an `ABANDON:` handoff with a reason (gates only the user can clear). No `unmet` gates left in a scope you are finishing.
2. Decide its fate with the table below, then move or delete it. Do not leave a closed scope in `.unlazy/`.

## Keep, retire or delete

| Scope state | Action |
| --- | --- |
| Bound to a live session, or referenced by a `.plans/*.plan.md` that still has `pending` / `in_progress` todos beyond the scope's abandoned handoffs, or a sibling of such a scope in an active campaign | Keep in `.unlazy/` |
| Every gate `met` or `ABANDON:`, and the plan's open todos are only those abandoned handoffs (user or operator steps the plan already records) | Retire: the handoffs live on in the plan, and a lone scope under a root otherwise prints `HANDOFF REQUIRED` on every stop of every session there |
| Unmet or invalid gates and nobody is working on it (unfinished work someone may resume) | Retire |
| Closed, but a plan or doc links its `GATES.md` / files as evidence, or it holds notes meant for later (`RESUME.md`, findings) | Retire |
| Closed (all met / abandoned), unreferenced; one-off verifier scripts; empty scopes; stale `locks/*.lease` whose `pid` is dead; nested `.unlazy/` debris; empty `.unlazy/` dirs outside the two roots | Delete |

When unsure between retire and delete, retire.

`node .claude/scripts/unlazy_scopes.mjs` lists every scope under both roots with gate counts and a suggested action (advisory; it never moves or deletes). It cannot see campaign siblings, whether a bound session is still alive, or whether a plan's open todos are only abandoned handoffs (it says keep); check those by hand (`sessions_list`, the plan's todo list).

## Retiring

- One directory for both roots: `<workspace_root>/.unlazy-retired/<scope>/` (outside git; the hook never reads it). Keep the scope name, so a plan link `.unlazy/<scope>/GATES.md` maps to `.unlazy-retired/<scope>/GATES.md`.
- On move, drop the runtime files: `session`, `hook-state.json`, any nested `.unlazy/`.
- Add a row to `.unlazy-retired/README.md`: scope, origin root, date, why, gate counts.
- To resume: `mv .unlazy-retired/<scope> <root>/.unlazy/` and bind it again.

## Never

- Never move or delete a scope another live session is bound to, or one whose plan another session is editing; ask the user first (multi-session rules in `CLAUDE.md`).
- Never "clear" a blocking scope by deleting it or abandoning its gates to end a turn; that is dodging the gate (`CLAUDE.md` -> *Do not end a turn early*).
- Do not put gate helper scripts in `HPCPerfStats/scripts/` (`scripts/unlazy*` is gitignored for that reason); keep them in the scope directory so they leave with it.

## Overlap

- `test-runs-output-directory` skill - gate-check logs go under `test_runs/`; delete them with the scope they belong to.
- `plan-live-disk-sync.md` - plans stay the record of what was done; scope ledgers are working state.

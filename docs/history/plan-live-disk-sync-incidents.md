# Plan live disk sync: Cursor hooks replaced

Historical record, 2026-12-04. Not maintained.

Cursor-only enforcement removed from the rule `.claude/rules/plan-live-disk-sync.md` (source: `hpcperfstats/cursor-rules/plan-live-disk-sync.mdc`) during the Claude-only migration.

- `CreatePlan` output had to be mirrored by a disk write to `.cursor/plans/*.plan.md` in the same turn, enforced by `check-create-plan-disk-sync.py` (postToolUse), `check-block-until-plan-disk.py` (preToolUse) and `check-close-gate.py` (stop, unconditional when CreatePlan ran without a disk write).
- The Cursor Plan UI / plan edit window was a read-only mirror of the disk file and could not be opened before the file existed.
- Mid-turn Reads were proven by the turn-activity ledger (`<transcript>.hpc_turn_activity.jsonl`, `fcntl.flock`) unioned with the lagging transcript.
- Operator discovery with Pending commands required a full-file Read of `compose-operator-terminal-commands.mdc` and `operator-command-lessons-learned.mdc`; the Claude gate requires the `operator-commands` skill reference file(s) the Pending blocks touch.

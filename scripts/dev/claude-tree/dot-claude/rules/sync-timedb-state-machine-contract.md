---
paths:
  - "docs/reference/sync-timedb-state-machine.md"
  - "hpcperfstats/dbload/lib/sync_timedb_*.py"
  - "hpcperfstats/dbload/lib/sync_timedb_*/**/*.py"
  - "hpcperfstats/dbload/lib/zstd_cli.py"
  - "hpcperfstats/dbload/sync_timedb.py"
  - "hpcperfstats/dbload/sync_timedb_archive.py"
  - "hpcperfstats/tests/test_sync_timedb_negative_states.py"
  - "hpcperfstats/tests/test_sync_timedb_sealed_member_map.py"
  - "hpcperfstats/tests/test_sync_timedb_state_doc_registry.py"
  - "scripts/sync_timedb_state_inventory.py"
---
# sync_timedb state machine contract

Read docs/reference/sync-timedb-state-machine.md before changing any sync_timedb state, flag, outcome, gate, or destructive path; keep the doc and drift guard in sync

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

Why: the sync_timedb state machine spans five stores (job store, members store
shards, day-removal manifests, dead letters, quarantine) plus sealed member maps. Past
stalls were all the same shape: a negative flag or outcome with no clear, no bounded
retry, or no terminal exit, so a day never closed (the DE-1..DE-32 dead ends). Past
data-loss risks were destructive steps without a proven second copy. Reading one
function does not show these; the doc does.

## Read first (hook-enforced)

Before the first edit to a trigger path, Read `docs/reference/sync-timedb-state-machine.md`
(checkout-relative; the doc itself, not only this rule). The edit gate (`hook_gate.py`)
denies edits until it was loaded for the ledger epoch (the `required-reading` marker at the end
of this rule). Minimum sections for the change you are making:

| Change | Sections |
| --- | --- |
| Any flag, status, phase, outcome, job kind, payload counter | Section 2 Flag catalog, section 3 Gate catalog, section 6 Gate-closure table |
| Requeue / retry / dead-letter / quarantine path | Section 5 Dead-end matrix, section 6, `SYNC_TIMEDB_NEGATIVE_STATE_EXITS` |
| Seal, delete, tar drop, salvage, restore (destructive) | Section 1 Storage model, section 4 Lifecycles, INV-COPY in `sync-timedb-lock-and-archive-contract.md` |
| New sidecar / persisted store | Section 1, `sync-timedb-persistence-contract.md` |

## Change protocol (all mandatory)

1. INV-NEG check - for every negative value you add or newly reach, name in the plan
   or chat (a) where the success path clears it, (b) its bounded retry that does not depend
   on the gated action succeeding, and (c) the terminal exit that lets the day close. No
   requeue without a bound: use `_requeue_bounded_without_attempt_bump` (G1) or a bound
   the section 6 table names.
2. Exit table - new statuses / outcomes / dead-letter kinds get an entry in
   `SYNC_TIMEDB_NEGATIVE_STATE_EXITS` (`sync_timedb_negative_states.py`); do not rely on the
   bounded default for a value you know about.
3. INV-COPY check - before any unlink, rename-over, truncate, or tar drop, the gate must
   prove a second copy (raw file, sealed member proven by the sealed member map, or unchanged
   open tar). Destructive and claim paths use T0/T1 checks only (stat, size, identity,
   map lookup); never stream a large `.zst` per delete or claim (T2 belongs to sweeps).
4. Doc + drift guard in the same task - update the section 2, 3, 5 and 6 rows by hand, then
   regenerate the appendix and run the guard:

   ```bash
   ../.venv/bin/python3 scripts/sync_timedb_state_inventory.py --write-doc
   ../.venv/bin/python3 -m pytest hpcperfstats/tests/test_sync_timedb_state_doc_registry.py -q
   ```

   Never edit between the `<!-- BEGIN GENERATED: dynamic producers -->` markers by hand, and
   never weaken the inventory script or the guard to make it pass.
5. Regression test per exit - each new branch gets a test that drives it to its success
   clear, its bounded-retry exhaustion, and its terminal exit (`every-error-regression-test.md`).
6. Removal - deleting a state, flag, or store deletes its row (unused registry kinds stay in section 8 Unused registry kinds) and removes it from the exit table; restarts must tolerate the
   old value on disk (`sync-timedb-persistence-contract.md`).

## Overlap

- `sync-timedb-queue-orchestrator-contract.md` - INV-NEG row, dead letters, per-day remainder, seal-with-raw rule.
- `sync-timedb-lock-and-archive-contract.md` - INV-COPY and check-cost tiers.
- `sync-timedb-db-before-archive-contract.md` - DB proof before append or raw removal.
- `sync-timedb-persistence-contract.md` - sidecar registry and versioning.
- `sync-timedb-change-regression-gate.md` - regression battery for every sync_timedb change.
- `docs/how-to/operate/verify-sync-timedb.md` - operator-side dead-end verification.

<!-- required-reading: docs/reference/sync-timedb-state-machine.md -->

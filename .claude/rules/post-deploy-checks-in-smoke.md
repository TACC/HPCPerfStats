---
paths:
  - ".plans/*.plan.md"
  - "hpcperfstats/**/*.py"
  - "services-conf/**"
  - "tests/sync_smoke/**"
  - "tests/site_smoke/**"
---

# Post-deploy checks go in the deploy smoke

Any check a change needs after commit, on deploy (log lines to watch, counters that must move, an outcome on a site), goes into the deploy smoke in the same change, or the change states why it cannot.

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Law

1. A plan todo, close message or doc that asks for verification after deploy (T0/T1/T2, "watch for", "confirm on `<HOST>`") adds a smoke check in the same commit:
   - pipeline log or state: a check in `tests/sync_smoke/tiers.py` (`CheckSpec`, a `tests/sync_smoke/components.py` entry, and `tests/sync_smoke/signatures.py` rows for any new line or token), graded at T0/T1/T2 by `tests/run_deploy_smoke.sh`;
   - web, API or SPA: a check in `tests/site_smoke/` (`tests/run_site_smoke.sh`).
2. Each new check has a regression test with a failing case (`hpcperfstats/tests/test_sync_smoke_tiers.py`, or the site smoke tests).
3. If it cannot be a smoke check, write `Smoke: not automatable - <REASON>` beside the manual step. Valid reasons: a one-off fact about one site's data (a named day, a file count) that no generic rule decides; the check needs write access or an operator action; the data is out of the smoke's reach (compute nodes, hosts outside the stack). "The operator can grep" is not a reason.
4. A manual step that a smoke check covers names the check id instead of repeating the grep.

## In plans

The post-deploy todo (`operator-stall-verify-doc`, or another post-deploy verify todo) names its smoke check ids, or carries the `Smoke: not automatable` line.

Example: the seal-slot order change adds `SYNC-STALL-SEAL-SLOT-ORDER` (fails when a newer day seals while an older day waits for a slot); the hpcperfstats02 outcome for one named day stays manual with `Smoke: not automatable - one site's named day`.

## Overlap

- `sync-timedb-change-regression-gate.md` - live smoke registry (signatures, components, roles).
- `docs/how-to/operate/verify-sync-timedb.md`, `docs/how-to/operate/run-deployed-site-smoke.md` - how operators read smoke results.
- `plan-creation-contract.md` - plan todos for sync_timedb post-deploy verify.

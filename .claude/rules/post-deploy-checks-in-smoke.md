---
paths:
  - ".plans/*.plan.md"
  - "hpcperfstats/**/*.py"
  - "services-conf/**"
  - "tests/sync_smoke/**"
  - "tests/site_smoke/**"
  - "tests/smoke_core/**"
  - "tests/listend_smoke/**"
  - "tests/metrics_smoke/**"
  - "tests/run_*smoke*.sh"
  - "tests/check_deploy_smoke.sh"
  - "hpcperfstats/tests/test_*smoke*.py"
  - "hpcperfstats-tools/hpcperfstats_tools/**"
  - "hpcperfstats-tools/pyproject.toml"
---

# Post-deploy checks go in the deploy smoke

Any check a change needs after commit, on deploy (log lines to watch, counters that must move, an outcome on a site), goes into the deploy smoke in the same change, or the change states why it cannot.
The goal: the operator deploys hundreds of changes and reads one smoke report; no change leaves a step to remember and re-check by hand.

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Law

1. A plan todo, close message or doc that asks for verification after deploy (T0/T1/T2, "watch for", "confirm on `<HOST>`") adds a smoke check in the same commit:
   - pipeline log or state: a check in the daemon's module set (`tests/sync_smoke/tiers.py`, `tests/listend_smoke/checks.py`, `tests/metrics_smoke/checks.py`) with its `components.py` entry and `signatures.py` rows for any new line or token, graded at T0/T1/T2 by `tests/run_deploy_smoke.sh`;
   - web, API or SPA: a check in `tests/site_smoke/` (`tests/run_site_smoke.sh`).
2. Each new check has a regression test with a failing case (`hpcperfstats/tests/test_sync_smoke_tiers.py`, `test_listend_smoke_*.py`, `test_metrics_smoke_*.py`, or the site smoke tests).
3. A site-specific outcome (a named day, host, job or file count on one site) becomes the generic check that would catch the same failure on any site and on any day: "2026-10-19's 1507 raw files are deleted on hpcperfstats02" becomes "no seal-quiet day keeps its verified raw from one tier to the next" (`SYNC-INVARIANT-VERIFIED-RAW-STUCK`). If the smoke does not capture the facts the check needs, extend the collector (`tests/sync_smoke/collect_facts.py`, `facts_schema.json`) in the same change.
4. Only when no generic check can decide it, write `Smoke: not automatable - <REASON>` beside the manual step. Valid reasons: the check needs write access or an operator action; the data is out of the smoke's reach (compute nodes, hosts outside the stack). "One site's data", "the operator can grep" and "it is a one-off" are not reasons.
5. A manual step that a smoke check covers is deleted; the plan todo names the check id instead.
6. Every smoke part writes `<part>_t<N>/report.json` in the shared finding schema, with a `doc:` anchor tag per finding and an optional `summary.trend`, so `tests/check_deploy_smoke.sh` (the operator digest) renders it with no per-part code.
7. hpcperfstats-tools CLIs are graded by the deploy smoke `tools` part (`tests/site_smoke/checks/tools.py`, `TOOLS-*`). A change to a CLI updates that part in the same commit:
   - a new CLI (`[project.scripts]` entry), option, output line or exit status a user relies on gets a `TOOLS-*` check, or a `Smoke: not automatable - <REASON>` line in the module docstring (reasons per law 4);
   - a fix updates or adds the check that would have caught the bug, so the smoke fails on the old behavior;
   - a renamed or removed option, output line or exit status updates every `TOOLS-*` check that reads it; no check may pass on behavior the CLI no longer has;
   - each new or changed check gets a failing-case test in `hpcperfstats/tests/test_site_smoke_tools.py` (law 2);
   - the tools part never writes on the server and never puts a key in argv, the environment or a cache file; a check that would need either is not automatable.

## In plans

The post-deploy todo (`operator-stall-verify-doc`, or another post-deploy verify todo) names its smoke check ids, or carries the `Smoke: not automatable` line.

Example: the seal-slot order change adds `SYNC-STALL-SEAL-SLOT-ORDER` (fails when a newer day seals while an older day waits for a slot) and `SYNC-INVARIANT-VERIFIED-RAW-STUCK` (fails when the oldest seal-quiet day keeps its verified raw across tiers while no day-close seal is advancing; warns while one is, since the day waits for that seal's slot), which replaces the hand check of hpcperfstats02 2026-10-19.

## Overlap

- `sync-timedb-change-regression-gate.md` - live smoke registry (signatures, components, roles).
- `docs/how-to/operate/verify-sync-timedb.md`, `docs/how-to/operate/run-deployed-site-smoke.md` - how operators read smoke results.
- `plan-creation-contract.md` - plan todos for sync_timedb post-deploy verify.
- `scripts/rebuild_full_site.sh` and `scripts/rebuild_pipeline.sh` save the replaced pipeline's `pipeline_previous.log` and `previous_last_exit/<daemon>.json` into the deploy dir before T0 (`deploy_smoke_adopt_previous_pipeline`); the digest lists them under `Send Claude next`. A diagnosis of a previous exit that is not clean (`db_unavailable`, `crashed`) starts from those files.

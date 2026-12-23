---
paths:
  - "monitor/measurement/bin/campaign_*.sh"
  - "monitor/measurement/bin/run_overhead_profile.sh"
  - "monitor/measurement/lib/**"
  - "monitor/measurement/tests/test_campaign_*.py"
  - "monitor/measurement/tests/test_visit_end.py"
  - "monitor/measurement/RUNBOOK.md"
  - "monitor/scripts/campaign_pin_gate.sh"
  - "monitor/scripts/campaign_verify_node.sh"
  - "monitor/scripts/rpm_debug_shm_verify.sh"
  - "monitor/docs/how-to/run-correctness-campaign.md"
---
# Monitor operator node testing: no script removes our package; Stampede3 nodes are handed back by hand

Applies to the operator harness that installs `hpcperfstatsd` on a compute node to verify or measure it: the campaign visits (`measurement/bin/campaign_joint_node.sh`, `campaign_node_run.sh`, `campaign_post_node.sh`), the steps they wrap (`scripts/campaign_verify_node.sh`, `scripts/rpm_debug_shm_verify.sh`, `measurement/bin/run_overhead_profile.sh`), the shared helpers in `measurement/lib/`, the dev-host pin gate (`scripts/campaign_pin_gate.sh`), how a pin and a wave reach the operators, and the docs that tell an operator how to run them.

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Law

User decision 2026-12-22 (approval step waived because the user asked for this rule change), verbatim: "change the remove rpm at the end to only be for stampede3, and do it manually in the runbook, don't have it in any scripts. The rest of the clusters should keep hpcperfstats, whatever version is installed".

- No script removes our package, a conf (`/etc/hpcperfstats/`, `/etc/sysconfig/hpcperfstatsd*`) or the daemon's spool (`/var/lib/hpcperfstats/dump`), on any path: pass, fail, STOP, Ctrl-C. No visit records a pre-visit state to restore.
- The one exception (answer "Delete them everywhere"): the broker key copies `~/hps_campaign/broker.conf` and `~/hps_campaign/measure.conf` leave every node at the end of every visit, on every cluster (`drop_campaign_keys`): the joint visit from the verify on, on every exit that does not hand over to a launched overhead run (EXIT trap), and the post-run on every exit after its harness check, after the journal check read `measure.conf`. The Stampede3 RUNBOOK block keeps its `rm -f` line as a backstop.
- The verify's debug RPM erase stays: `campaign_verify_node.sh` erases the debug RPM after passing steps (that replaces the debug build, it does not hand the node back) and keeps it after a failure (`== KEEP debug RPM: ...`).
- Stampede3: the visit installs nothing after the verify (a failed verify keeps the debug RPM for the hand-back), and every path after the verify that does not hand over to the overhead run ends with `HANDBACK_POINTER` (`measurement/lib/visit_end.sh`): `== Stampede3: hand the node back by hand (measurement/RUNBOOK.md, Hand a Stampede3 node back)`. The operator runs that RUNBOOK section by hand (stop the unit, `rpm -e`, every conf, the spool, `rmdir /var/lib/hpcperfstats` when empty, `rpm -q` check); `docs/how-to/run-correctness-campaign.md` carries the same block.
- LS6, Vista and Horizon keep hpcperfstats (follow-up answer the same day: "Release 5.v315 + site conf"): after the verify, pass or fail (answer "Install release anyway": the release RPM replaces a debug RPM a failed verify kept, and the verdict stays FAIL with the correctness reason plus the release result), the verify-only visit builds the release RPM (`campaign_node_run.sh --verify-only`: the full visit's bundle, `make check`, prepare and `rpmbuild` lines, Release `5.v315`, the checkout's site overlay with the prepare's fleet broker guard in force) and `keep_release` installs it with its packaged conf (`PACKAGED_CONF=1`), enables and restarts the unit and waits (`HPCS_RELEASE_WAIT`, default 120 s) for an active unit with its `Config:` line. The full visit's post-run does the same with the RPM the harness ran (the harness leaves its campaign conf installed). The verdict carries `release installed: <NVRA> active`, or `FAIL (release FAIL: <WHY>; <rpm -q>; ...)`, which says whether the node still has a package; a failure removes nothing.
- Off Stampede3, `campaign_node_run.sh --check --verify-only` refuses a checkout whose effective broker is empty or local (`scripts/site_conf.sh fleet-guard`), since the kept release would send nowhere.
- Next visit (answer "In the operator block"): `--check` refuses an installed package that sorts at or above the one it builds, so each node's operator block starts with `rpm -e hpcperfstatsd` and `rm -rf /etc/hpcperfstats /etc/sysconfig/hpcperfstatsd*` as the manual pre-visit step. No script does it.
- Spool (answer "Manual on Stampede3 only"): only the Stampede3 hand-back deletes the spool; the other clusters keep theirs.

## Why

A campaign Release (`5.v315` and the like) sorts above the fleet's Release. Left on a Stampede3 node it blocks the sys admins' package workflow (their next fleet RPM is older to rpm, and a leftover `.rpmsave` or edited conf is not theirs), and a leftover spool would let their next daemon send the visit's debug-run samples to production. On LS6, Vista and Horizon the user wants the node to report to its site on the verified build.

## How

- One place for the end of a visit: `measurement/lib/visit_end.sh` (`HANDBACK_POINTER`, `keep_release`, `release_fail`, `drop_campaign_keys`). Never paste an `rpm -e`, an `rm -rf` of a conf or a spool path into a script.
- The `--verify-only` release step accepts an installed package of exactly the Version-Release it builds (the debug RPM a failed verify kept; `rpm -Uvh --replacepkgs` replaces it); `--check` still refuses it.
- `campaign_node_run.sh` writes the cluster to `~/hps_campaign/cluster` in every mode; `campaign_post_node.sh` reads it (Stampede3 pointer, `keep_release` elsewhere, a STOP line without it).
- The verify-only allocation gate is 3.75 h on Stampede3 and 4.5 h elsewhere: the erase deadline keeps 15 min (Stampede3: the pack) or 60 min (release build budgeted at 30 min from the 7-14 min v31fit builds, install with the Config wait, pack) free.
- Tests: `measurement/tests/test_visit_end.py` (the helper) and the campaign script tests (`test_campaign_joint_node.py`, `test_campaign_post_node.py`, `test_campaign_node_run.py`, `tests/test_campaign_verify_node.py`) lock that no path removes anything, the Stampede3 pointer, the release step and its failure verdicts.

## Before a pin goes to an operator: the pin gate

User decision 2026-12-21, approval step waived because the user asked for this rule: a glued `EXTRA_DIST` entry (61c43fae) passed `make check` and broke `make dist` in the debug RPM prep on every node of a wave.

- No campaign pin (`HPCS_COMMIT`) goes into an operator block before `scripts/campaign_pin_gate.sh --commit <SHA> <CLUSTER>` passed on the dev host on that exact commit, for the cluster the blocks are for. Record its last line `PIN GATE PASS <SHA>` and its log directory (`test_runs/pin_gate/<SHA12>_<CLUSTER>_<UTC>/`) in the plan next to the pin.
- One PASS line covers one commit: a fix during a wave is a new pin and a new gate run. Never hand out a pin whose gate printed `PIN GATE FAIL: <STEP>`.
- What the gate proves, offline and without root, on a `git archive` of the commit: no committed fleet marker; `bash -n`, `shellcheck` and the usage smoke of the campaign scripts; the cluster's prepare with `--debug-build` (`make dist` included); the debug and the release `rpmbuild -ba` with the campaign Release; per RPM the payload files, the Release, the packaged conf that `PACKAGED_CONF=1` extracts with the site overlay, and the capabilities stashes. It leaves no build tree and no `scripts/fleet/*.force` in the checkout.
- Deps come from the pinned tarballs in `<workspace_root>/.build/src-static` (`HPC_BUNDLE_SRC_CACHE` in `build_static_bundle.sh`); a missing tarball fails the gate, never a download.
- The gate builds the dev host's arch. An aarch64 wave (vista, horizon) also names its aarch64 compile (`cross_compile_test.sh`, `monitor-dual-verify-cross-and-static.md`) next to the PASS line.
- Tests: `tests/test_campaign_pin_gate.py`, `tests/test_build_static_bundle_src_cache.sh`. How-to: `docs/how-to/run-correctness-campaign.md` -> *Before handing out a pin*.

## Canary-first waves

- The first node of a wave is the canary; only its block is handed out.
- The other nodes' blocks go out only after the canary passed its prep (debug RPM built and installed) and pass 1: `== prep rc=0` and `== verify rc=0` in its `test_runs/joint/<NODE>/correctness.log`.
- A failure on the canary stops the wave: no other block goes out until a fixed pin passed the gate and a new canary passed its prep and pass 1.

## Killed runs

A SIGKILL (or a lost node) runs no trap, and no step removes anything anyway. On Stampede3 run the RUNBOOK hand-back by hand; on the other clusters the next visit's operator block removes the leftover package first.

## Overlap

- `monitor-overhead-measurement.md` - law 19 keeps the cluster manager from replacing the measured package during a run (build above its Release, abort on a binary change); this rule says what stays on the node when the run is over. Law 9's harness restore covers the state inside a run.
- `monitor-version-and-packaging.md` - `HPCS_RELEASE` / `hpc_release` one-off Releases; never a spec edit.
- `monitor-systemd-service-contract.md` - the unit the RPM installs and `%preun` stops.
- `../shared/operator-shell-blocks.md` - paste-safe hand-back and pre-visit lines.

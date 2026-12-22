---
paths:
  - "monitor/measurement/bin/campaign_*.sh"
  - "monitor/measurement/bin/run_overhead_profile.sh"
  - "monitor/measurement/lib/**"
  - "monitor/measurement/tests/test_campaign_*.py"
  - "monitor/measurement/tests/test_remove_package.py"
  - "monitor/measurement/RUNBOOK.md"
  - "monitor/scripts/campaign_pin_gate.sh"
  - "monitor/scripts/campaign_verify_node.sh"
  - "monitor/scripts/rpm_debug_shm_verify.sh"
  - "monitor/docs/how-to/run-correctness-campaign.md"
---
# Monitor operator node testing: hand the node back without our package

Applies to the operator harness that installs `hpcperfstatsd` on a compute node to verify or measure it: the campaign visits (`measurement/bin/campaign_joint_node.sh`, `campaign_node_run.sh`, `campaign_post_node.sh`), the steps they wrap (`scripts/campaign_verify_node.sh`, `scripts/rpm_debug_shm_verify.sh`, `measurement/bin/run_overhead_profile.sh`), the shared helpers in `measurement/lib/`, the dev-host pin gate (`scripts/campaign_pin_gate.sh`), how a pin and a wave reach the operators, and the docs that tell an operator how to run them.

Read this rule before editing a file that matches its `paths:`; the edit gate denies the edit until the rule is loaded. A triggered rule is mandatory.

## Law

Every operator verification or measurement run on a compute node ends by removing our RPM and every file under `/etc/hpcperfstats/`, on every exit path: pass, fail, STOP and Ctrl-C (user decision 2026-12-21, approval step waived because the user asked for this rule).

- Removal means: stop the unit, `rpm -e hpcperfstatsd`, then delete `/etc/hpcperfstats/` (the conf, `*.rpmsave`, `*.rpmnew`), `/etc/sysconfig/hpcperfstatsd` with its `.rpmsave` / `.rpmnew`, the conf copies a visit keeps under `~/hps_campaign/` (broker keys, harness conf), and the daemon's spool `/var/lib/hpcperfstats/dump` with `/var/lib/hpcperfstats` when that is left empty (user decision 2026-12-22: unsent debug-run samples are dropped, so the next fleet daemon never sends them to production). The unit passes no `-t` and its sandbox writes only below `/var/lib/hpcperfstats`, so that default is the only spool. A symlinked spool loses the link, never its target.
- A failed run removes too; a rerun rebuilds the debug RPM (about 10 min). No visit keeps a debug RPM for a rerun.
- The node is left without our package, conf or unit by design. No step records the node's pre-visit conf or unit state to put back, and no step installs a release RPM only to leave it on the node.
- A STOP before our first install (allocation, lock, `--check`, pin checkout) removes nothing: the node keeps what it had.
- A post-run that refuses because the overhead harness still runs removes nothing: the visit is not over.

## Why

A campaign Release (`5.v315` and the like) sorts above the fleet's Release. Left installed, it blocks the sys admins' package workflow: their next fleet RPM is an older version to rpm, and a leftover `.rpmsave` or edited conf is not theirs. The node must look as if our package had never been installed.

## How

- One helper: `remove_monitor_package` in `measurement/lib/remove_package.sh` (`HPCS_ETC_DIR` / `HPCS_SYSCONFIG` / `HPCS_DUMP_DIR` override the paths for tests). Call it; never paste a second `rpm -e` / `rm` list into a script.
- It prints one last-step line, `== removed hpcperfstatsd and /etc/hpcperfstats (rpm -q: not installed)`, or a STOP line with the recovery command and status 1. A second call in the same shell returns the first result.
- Where the visit ends:
  - `campaign_post_node.sh` (both modes): after the pack and the `scp` line, and from its EXIT trap on every exit after the harness check. The verify-only verdict stays the last line and turns `FAIL (package not removed; ...)` when the removal failed; the full post-run exits with the removal's status.
  - `campaign_joint_node.sh`: from the verify on, an EXIT trap removes on INT / TERM; a full visit whose verify kept the debug RPM, or whose overhead run was not launched, removes before its last STOP line; the verify-only visit always ends in `campaign_post_node.sh --verify-only`, then prints `== verify-only visit: <VERDICT>`. The trap is cleared only where another step owns the removal (the post-run, a launched overhead run).
  - `campaign_verify_node.sh` run by itself (user decision 2026-12-21): from the debug verify on, its last step (pass or fail, an erase deadline included) and its EXIT trap (TERM, Ctrl-C, a kill during the second mode pass after the conf restore) remove; a STOP before the verify (checkout gate, pin, prepare) removes nothing. The joint visit runs it with `HPCS_VISIT_REMOVES=1`: it then erases only the debug RPM on a pass and keeps it on a fail, because the visit removes after its pack and the full visit's overhead run still needs the broker keys.
- The other steps a visit wraps (`rpm_debug_shm_verify.sh`, `run_overhead_profile.sh`) leave the removal to the visit. An operator who runs one by itself ends with the recovery line below.
- Tests: `measurement/tests/test_remove_package.py` (the helper) and the campaign script tests (`test_campaign_joint_node.py`, `test_campaign_post_node.py`, `test_campaign_node_run.py`, `tests/test_campaign_verify_node.py`) lock the removal on every path and that a STOP before the install removes nothing.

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

A SIGKILL (or a lost node) runs no trap. Recover on the node as root (`rpm -e` stops the unit through `%preun`):

```bash
rpm -e hpcperfstatsd
rm -rf /etc/hpcperfstats /etc/sysconfig/hpcperfstatsd*
rm -rf /var/lib/hpcperfstats/dump
rmdir /var/lib/hpcperfstats
```

The operator docs (`docs/how-to/run-correctness-campaign.md`) carry the same line.

## Overlap

- `monitor-overhead-measurement.md` - law 19 keeps the cluster manager from replacing the measured package during a run (build above its Release, abort on a binary change); this rule removes the package when the run is over. Law 9's harness restore covers the state inside a run.
- `monitor-version-and-packaging.md` - `HPCS_RELEASE` / `hpc_release` one-off Releases; never a spec edit.
- `monitor-systemd-service-contract.md` - the unit the RPM installs and `%preun` stops.
- `../shared/operator-shell-blocks.md` - paste-safe recovery lines.

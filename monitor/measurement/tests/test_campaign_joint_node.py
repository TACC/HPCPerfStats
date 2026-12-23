"""measurement/bin/campaign_joint_node.sh on a fake monitor tree with stub commands on PATH.

One joint-campaign visit runs the correctness campaign (DEBUG RPM) and only then the overhead run
(release RPM). These tests lock its gates: allocation for both phases, the one-copy lock, the
debug RPM erased before the release run, the cluster -> verify profile mapping, the verify-only
visit's release step off Stampede3, and that no path removes our package or a conf (user decision
2026-12-22: Stampede3 nodes are handed back by hand, the visit's last line points there).
"""

import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "campaign_joint_node.sh"
HANDBACK = ("== Stampede3: hand the node back by hand "
            "(measurement/RUNBOOK.md, Hand a Stampede3 node back)")
RELEASE = "== release installed: hpcperfstatsd-3.1-5.v315.el9.x86_64 active"

STUBS = {
    "hostname": "echo c492-081",
    "uname": 'echo "${UNAME_M:-x86_64}"',
    "squeue": 'echo "${SQUEUE_LEFT-26:00:00}"',
    "scontrol": ('case "$1" in listpids) printf "PID JOBID STEPID\\n%s\\n" "${PIDS_ROWS:-}";; '
                 'show) echo "JobId=$3 EndTime=${END_TIME:-}";; esac'),
    # rpm -q succeeds while $HOME/installed exists (the verify stub leaves it for a kept debug
    # RPM); rpm -e removes it.
    "rpm": ('echo "rpm $*" >>"$CALLS"; case "$1" in -q) [ -e "$HOME/installed" ] || '
            '{ echo "package hpcperfstatsd is not installed"; exit 1; };; '
            '-e) rm -f "$HOME/installed";; esac'),
    "setsid": 'echo "setsid $*" >>"$CALLS"',
    "systemctl": 'echo "systemctl $*" >>"$CALLS"',
    # A detached checkout of the pin writes HEAD and puts a marker line into the tree's copy of
    # the joint script, so a test sees whether the pinned copy was exec'd.
    "git": ('[ "$1" = -C ] && shift 2; echo "git $*" >>"$CALLS"; case "$1" in '
            'rev-parse) cat "$HEAD_FILE" 2>/dev/null || echo "${GIT_HEAD:-}";; '
            'fetch) exit "${GIT_FETCH_RC:-0}";; '
            'checkout) [ "$3" = --detach ] || exit 0; [ -n "${GIT_CHECKOUT_FAIL:-}" ] && exit 1; '
            '[ -n "${GIT_CHECKOUT_NOOP:-}" ] && exit 0; echo "${4}${GIT_PIN_SUFFIX-deadbeef}" >"$HEAD_FILE"; '
            'sed -i \'2i echo "pinned $*" >>"$CALLS"\' "$JOINT_SCRIPT";; esac'),
}
VERIFY = ('echo "verify $1 mode=${CPU_COUNTER_MODE:-} by=${HPCS_ERASE_DEADLINE:-} '
          'next=${HPCS_NEXT_STEP:-} vo=${HPCS_VERIFY_ONLY:-} pkg=${PACKAGED_CONF:-}" '
          '>>"$CALLS"; mkdir -p "$HPCS_ETC_DIR"; echo "server x" >"$HPCS_ETC_DIR/hpcperfstats.conf"; '
          '[ -z "${DEADLINE:-}" ] || echo "STOP: allocation too short for the pack"; '
          'echo "== checkout ok"; echo "json=/x/correctness_c492-081_a.json"; '
          'echo "PASS     memory_bw        1.000"; '
          '[ -n "${ERASE-1}" ] && echo "== erasing debug RPM"; '
          '[ -n "${ERASE-1}" ] && [ -z "${INSTALLED:-}" ] || touch "$HOME/installed"; '
          '[ -z "${KILL_JOINT:-}" ] || kill -TERM "$PPID"; true')
NODE_RUN = ('a=; v=; for x; do case "$x" in --check) a=1;; --verify-only) v=" verify-only";; '
            '*) c=$x;; esac; done; '
            'if [ -n "$a" ]; then echo "check $c$v rel=${HPCS_RELEASE:-} '
            'gov=${HPCS_GOVERNORS:-} left=${HPCS_ALLOC_LEFT:-}" >>"$CALLS"; '
            '[ -n "${CHECK_FAIL:-}" ] && { echo "STOP: busy node"; exit 1; }; '
            '[ -n "${CHECK_NOOK:-}" ] && exit 0; echo "CHECK OK"; exit 0; fi; '
            'echo "node_run $c$v campaign=${HPCS_CAMPAIGN:-} left=${HPCS_ALLOC_LEFT:-} '
            'rel=${HPCS_RELEASE:-}" >>"$CALLS"; '
            '[ -z "$v" ] || echo "STOP: from the node runner"; '
            '[ -z "$v" ] || echo "${RELEASE_LAST-' + RELEASE + '}"; '
            '[ -z "${NODE_LAST:-}" ] || echo "$NODE_LAST"; exit "${NODE_RC:-0}"')
BASE_TOOLS = ("bash", "awk", "cat", "cut", "date", "dirname", "env", "flock", "grep", "head",
              "install", "mkdir", "rm", "sed", "sleep", "sort", "stat", "tail", "tee", "timeout",
              "touch")
POST = ('echo "post $* fail=${HPCS_VERIFY_FAIL:-} end=${HPCS_VISIT_END:-}" >>"$CALLS"; '
        'echo "As your own user: scp x y/"; '
        'if [ -n "${HPCS_VERIFY_FAIL:-}" ]; then '
        'echo "== verify-only verdict: FAIL (${HPCS_VERIFY_FAIL}; ...)"; exit 1; fi; '
        '[ -z "${POST_VERDICT:-}" ] || echo "== verify-only verdict: $POST_VERDICT"; '
        'exit "${POST_RC:-0}"')


def _exe(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def tree(tmp_path):
    mon = tmp_path / "w" / "monitor"
    (mon / "measurement" / "bin").mkdir(parents=True)
    shutil.copy(str(SCRIPT), str(mon / "measurement" / "bin" / SCRIPT.name))
    (mon / "measurement" / "lib").mkdir()
    shutil.copy(str(SCRIPT.parents[1] / "lib" / "visit_end.sh"),
                str(mon / "measurement" / "lib" / "visit_end.sh"))
    _exe(mon / "scripts" / "campaign_verify_node.sh", VERIFY)
    _exe(mon / "measurement" / "bin" / "campaign_node_run.sh", NODE_RUN)
    _exe(mon / "measurement" / "bin" / "campaign_post_node.sh", POST)
    stubs = tmp_path / "stubs"
    for name, body in STUBS.items():
        _exe(stubs / name, body)
    sysbin = tmp_path / "sysbin"
    sysbin.mkdir()
    for tool in BASE_TOOLS:
        os.symlink(shutil.which(tool), str(sysbin / tool))
    (tmp_path / "scaling_governor").write_text("performance\n")
    return tmp_path, mon


def run(tree, cluster="stampede3", flags=(), **env):
    tmp, mon = tree
    full = {"PATH": "{}:{}".format(tmp / "stubs", tmp / "sysbin"), "HOME": str(tmp),
            "CALLS": str(tmp / "calls"), "HPCS_LOG_DIR": str(tmp / "log"),
            "HPCS_JOINT_CHILD": "1", "HPCS_CPUFREQ": str(tmp / "scaling_governor"),
            "HPCS_PLATFORM_DEVICES": str(tmp / "platform"), "HEAD_FILE": str(tmp / "head"),
            "JOINT_SCRIPT": str(mon / "measurement" / "bin" / SCRIPT.name),
            # The verify stub writes the conf here; no step of the visit may remove it.
            "HPCS_ETC_DIR": str(tmp / "etc_hps")}
    full.update(env)
    args = (["bash", str(mon / "measurement" / "bin" / SCRIPT.name)] + list(flags)
            + ([cluster] if cluster else []))
    res = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         universal_newlines=True, env=full, timeout=60, check=False)
    calls = tmp / "calls"
    return res, calls.read_text() if calls.exists() else ""


def test_usage_error_runs_nothing(tree):
    for cluster in ("", "frontera"):
        res, calls = run(tree, cluster=cluster)
        assert res.returncode == 2
        assert "usage: " in res.stderr and "[--verify-only]" in res.stderr
        assert calls == ""


def test_x86_runs_correctness_in_both_modes_then_execs_the_overhead_run(tree):
    res, calls = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "verify stampede3 mode=full by=" in calls
    assert "node_run stampede3 campaign=v315 left= rel=5.v315\n" in calls
    assert calls.index("check stampede3 rel=5.v315") < calls.index("verify ")
    assert calls.index("verify ") < calls.index("rpm -q hpcperfstatsd") < calls.index("node_run")
    assert "PASS     memory_bw" in res.stdout
    assert (tree[0] / "log" / "correctness.log").exists()


def test_horizon_maps_to_the_gb200_profile_with_the_reduced_pass(tree):
    # aarch64's other mode is reduced (packaged full): Grace runs both modes like x86.
    res, calls = run(tree, cluster="horizon", UNAME_M="aarch64")
    assert "verify gb200 mode=reduced by=" in calls
    assert "node_run horizon campaign=v315" in calls


@pytest.mark.parametrize("arch,left,ok", [("x86_64", "21:59:00", False),
                                          ("x86_64", "22:00:00", True),
                                          ("aarch64", "24:59:00", False),
                                          ("aarch64", "25:00:00", True)])
def test_allocation_must_cover_both_phases(tree, arch, left, ok):
    res, calls = run(tree, UNAME_M=arch, SQUEUE_LEFT=left)
    assert ("verify " in calls) is ok, res.stdout
    # The budget is checked before anything runs, --check included.
    assert ("check " in calls) is ok, res.stdout
    if not ok:
        assert "STOP: need >= " in res.stdout
        assert res.returncode == 1


def test_given_allocation_is_passed_on_reduced_by_the_elapsed_time(tree):
    res, calls = run(tree, HPCS_ALLOC_LEFT="22:00:00")
    left = int(calls.split("node_run")[1].split("left=")[1].split()[0])
    assert 79200 - 5 <= left <= 79200, calls


def _kept(tree, calls):
    """Nothing of ours was removed: no rpm -e or unit stop, and the conf is still there."""
    tmp, _ = tree
    assert "rpm -e" not in calls and "systemctl stop" not in calls, calls
    assert (tmp / "etc_hps" / "hpcperfstats.conf").exists()


def test_kept_debug_rpm_stops_before_the_overhead_run_and_points_at_the_hand_back(tree):
    tmp, _ = tree
    res, calls = run(tree, ERASE="")
    assert "node_run" not in calls
    assert res.returncode == 1
    _kept(tree, calls)
    assert (tmp / "installed").exists()
    assert res.stdout.rstrip().splitlines()[-2:] == [
        "STOP: the debug RPM was not erased; overhead run not started", HANDBACK]


def test_kept_debug_rpm_off_stampede3_ends_with_the_stop_line(tree):
    res, calls = run(tree, cluster="ls6", ERASE="")
    _kept(tree, calls)
    assert res.stdout.rstrip().splitlines()[-1] == (
        "STOP: the debug RPM was not erased; overhead run not started")
    assert "hand the node back" not in res.stdout


def test_a_still_installed_package_stops_before_the_overhead_run(tree):
    res, calls = run(tree, INSTALLED="1")
    assert "STOP: the debug RPM was not erased" in res.stdout
    assert "node_run" not in calls
    _kept(tree, calls)


def test_overhead_run_that_was_not_launched_removes_nothing(tree):
    res, calls = run(tree, NODE_RC="1")
    assert res.returncode == 1
    _kept(tree, calls)
    assert res.stdout.rstrip().splitlines()[-2:] == [
        "STOP: the overhead run was not launched (campaign_node_run.sh rc=1)", HANDBACK]


@pytest.mark.parametrize("flags", [(), ("--verify-only",)])
def test_visit_stopped_during_the_verify_removes_nothing(tree, flags):
    # TERM (or Ctrl-C) during the verify ends the visit; the debug RPM and its conf stay for
    # the operator (the next visit block removes them by hand first).
    tmp, _ = tree
    res, calls = run(tree, flags=flags, SQUEUE_LEFT="26:00:00", KILL_JOINT="1", INSTALLED="1")
    assert res.returncode != 0, res.stdout + res.stderr
    assert "post " not in calls and "node_run" not in calls
    _kept(tree, calls)
    assert (tmp / "installed").exists()


def test_script_removes_nothing():
    text = SCRIPT.read_text()
    for word in ("remove_package", "remove_monitor_package", "HPCS_VISIT_REMOVES", "rpm -e",
                 "rm -rf"):
        assert word not in text


def test_launched_overhead_run_keeps_the_package_for_the_post_run(tree):
    # The detached harness runs on the release RPM; campaign_post_node.sh removes it after.
    tmp, _ = tree
    res, calls = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "rpm -e" not in calls and "systemctl stop" not in calls
    assert (tmp / "etc_hps").exists()


def test_second_copy_is_refused_by_the_lock(tree):
    tmp, mon = tree
    (tmp / "hps_campaign").mkdir()
    lock = tmp / "hps_campaign" / "campaign.lock"
    holder = subprocess.Popen(["flock", str(lock), "sleep", "30"])
    try:
        for _ in range(50):
            probe = subprocess.run(["flock", "-n", str(lock), "true"], check=False)
            if probe.returncode != 0:
                break
        res, calls = run(tree)
    finally:
        holder.kill()
        holder.wait()
    assert "STOP: another campaign script is running on this node" in res.stdout
    assert "verify " not in calls


@pytest.mark.parametrize("env", [{"CHECK_FAIL": "1"}, {"CHECK_NOOK": "1"}])
def test_failed_node_run_check_runs_no_verify(tree, env):
    # The node runner's gates (busy node, governors, broker, Release) run before the debug RPM
    # is built, so a node that cannot take the overhead run is not touched at all: nothing of
    # ours was installed, so nothing is removed either.
    tmp, _ = tree
    (tmp / "etc_hps").mkdir()
    (tmp / "installed").touch()
    res, calls = run(tree, **env)
    assert "STOP: campaign_node_run.sh --check failed" in res.stdout
    assert "verify " not in calls
    assert "node_run" not in calls
    assert "rpm -e" not in calls and "systemctl stop" not in calls
    assert (tmp / "etc_hps").exists() and (tmp / "installed").exists()
    assert res.returncode == 1


def test_given_release_is_kept(tree):
    res, calls = run(tree, HPCS_RELEASE="7.custom")
    assert "check stampede3 rel=7.custom" in calls
    assert "rel=7.custom\n" in calls.split("node_run")[1]


def test_first_launch_detaches_and_prints_a_tail_line(tree):
    # A dropped SSH session must not kill the correctness phase.
    tmp, mon = tree
    res, calls = run(tree, HPCS_JOINT_CHILD="")
    assert res.returncode == 0, res.stdout + res.stderr
    for _ in range(100):
        if (tmp / "calls").exists():
            break
        time.sleep(0.05)
    calls = (tmp / "calls").read_text()
    assert calls.startswith("setsid nohup bash " + str(mon / "measurement" / "bin" / SCRIPT.name)
                            + " stampede3")
    assert "verify " not in calls
    assert "tail -f " + str(tmp / "log" / "joint.log") in res.stdout


@pytest.mark.parametrize("arch,left_h,run_h", [("x86_64", 23, 17), ("aarch64", 26, 20)])
def test_erase_deadline_leaves_the_overhead_run_its_hours(tree, arch, left_h, run_h):
    # The erase must leave the node runner's MIN_HOURS plus 30 min, because it re-reads the
    # allocation minutes later and would stop after the debug RPM is gone; the gate margin
    # above MIN_HOURS is correctness time and must not shrink that.
    res, calls = run(tree, UNAME_M=arch, SQUEUE_LEFT="%d:00:00" % left_h)
    by = int(calls.split("by=")[1].split()[0])
    assert abs(by - (time.time() + (left_h - run_h - 0.5) * 3600)) < 60, calls


def test_erase_hours_match_the_node_runner_min_hours():
    joint = SCRIPT.read_text()
    runner = (SCRIPT.parent / "campaign_node_run.sh").read_text()
    for arch, uname in (("x86_64", "x86_64"), ("aarch64", r"\*")):
        run_h = re.search(r"^\s*%s\) run=(\d+)" % uname, joint, re.M).group(1)
        min_h = re.search(r"^\s*%s\) BACKEND=\w+ MIN_HOURS=(\d+)" % arch, runner, re.M).group(1)
        assert run_h == min_h, arch
    run_v = re.search(r"\|\| \{ run=(\d+) ", joint, re.M).group(1)
    min_v = re.search(r"\|\| MIN_HOURS=(\d+)$", runner, re.M).group(1)
    assert run_v == min_v


@pytest.mark.parametrize("arch,left,ok", [("x86_64", "3:44:00", False),
                                          ("x86_64", "3:45:00", True),
                                          ("aarch64", "3:44:00", False),
                                          ("aarch64", "3:45:00", True)])
def test_stampede3_verify_only_allocation_is_3_75_hours_on_both_arches(tree, arch, left, ok):
    # 3.5 h of correctness (both modes, every node check, the GPU step) and the spool step, plus
    # 15 min for the pack; no release build or install.
    res, calls = run(tree, flags=("--verify-only",), UNAME_M=arch, SQUEUE_LEFT=left)
    assert ("verify " in calls) is ok, res.stdout
    assert ("check " in calls) is ok, res.stdout
    if not ok:
        assert ("STOP: need >= 3.75 h left for correctness, the spool step and the pack"
                in res.stdout)
        assert res.returncode == 1


@pytest.mark.parametrize("cluster,arch", [("ls6", "x86_64"), ("vista", "aarch64"),
                                          ("horizon", "aarch64")])
@pytest.mark.parametrize("left,ok", [("4:29:00", False), ("4:30:00", True)])
def test_verify_only_allocation_off_stampede3_is_4_5_hours(tree, cluster, arch, left, ok):
    # The Stampede3 gate plus 45 min: the release build (7-14 min on the v31fit nodes, 30 min
    # budgeted) and its install with the bounded wait for the unit's Config line.
    res, calls = run(tree, cluster=cluster, flags=("--verify-only",), UNAME_M=arch,
                     SQUEUE_LEFT=left)
    assert ("verify " in calls) is ok, res.stdout
    if not ok:
        assert ("STOP: need >= 4.5 h left for correctness, the spool step, the release build "
                "and install and the pack") in res.stdout
        assert res.returncode == 1


def test_verify_only_correctness_reserve_covers_both_passes_and_the_spool_step():
    """The verify-only gate holds the worst two-pass correctness estimate (v31fit per-class
    timings plus the v315 node-check windows: 170 min) and the spool step's bound at the packaged
    conf (campaign_verify_node.sh runs it on the debug daemon before the erase deadline check),
    plus the slack the erase deadline keeps for the pack (Stampede3) or for the release build,
    install and pack (the other clusters)."""
    joint = SCRIPT.read_text()
    m = re.search(r"\|\| \{ run=0 slack=(\d+) corr=(\d+); \}$", joint, re.M)
    slack, corr = int(m.group(1)), int(m.group(2))
    assert slack >= 600, slack
    r = re.search(r"stampede3 \|\| \{ slack=(\d+) corr=(\d+); \}$", joint, re.M)
    rslack, rcorr = int(r.group(1)), int(r.group(2))
    # 30 min release build budget + 15 min install and Config wait, kept free by the deadline.
    assert rslack - slack >= 45 * 60 and rcorr * 60 - rslack == corr * 60 - slack
    conf = (SCRIPT.parents[2] / "src" / "hpcperfstats.conf").read_text()
    sf = float(re.search(r"^sample_freq\s+(\S+)", conf, re.M).group(1))
    send = float(re.search(r"^send_freq\s+(\S+)", conf, re.M).group(1))
    # spool_drain_check.sh: past the RAM window, the second outage daemon, the drain bound.
    window = 2 * -(-send // sf) + 4
    spool = (window + 2) * sf + 30 + (2 * sf + 30) + (2 * send + 60)
    assert corr * 60 - slack >= 170 * 60 + spool, (corr, slack, spool)


@pytest.mark.parametrize("arch,other", [("x86_64", "full"), ("aarch64", "reduced")])
def test_stampede3_verify_only_runs_both_modes_then_packs_without_a_release_rpm(
        tree, arch, other):
    tmp, _ = tree
    res, calls = run(tree, flags=("--verify-only",), UNAME_M=arch, SQUEUE_LEFT="9:00:00")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "check stampede3 verify-only rel=5.v315" in calls
    assert "verify stampede3 mode=%s by=" % other in calls
    assert " next=pack vo=1 " in calls, calls
    # No release build or install: the node runner only ran its --check.
    assert "node_run" not in calls
    assert calls.index("verify ") < calls.index("rpm -q hpcperfstatsd") < calls.index(
        "post --verify-only fail= end=\n")
    assert "visit=verify" in res.stdout
    assert res.stdout.rstrip().splitlines()[-1] == HANDBACK
    _kept(tree, calls)


@pytest.mark.parametrize("cluster,arch", [("ls6", "x86_64"), ("vista", "aarch64"),
                                          ("horizon", "aarch64")])
def test_verify_only_off_stampede3_installs_the_release_rpm_after_the_debug_erase(
        tree, cluster, arch):
    tmp, _ = tree
    res, calls = run(tree, cluster=cluster, flags=("--verify-only",), UNAME_M=arch,
                     SQUEUE_LEFT="9:00:00", POST_VERDICT="PASS (...)")
    assert res.returncode == 0, res.stdout + res.stderr
    assert " next=release install and pack vo=1 " in calls, calls
    order = ["verify ", "rpm -q hpcperfstatsd", "node_run %s verify-only" % cluster,
             "post --verify-only fail= end=release installed: "
             "hpcperfstatsd-3.1-5.v315.el9.x86_64 active\n"]
    at = [calls.index(line) for line in order]
    assert at == sorted(at), calls
    # The release step's STOP and result lines reach joint.log; its full log is packed.
    assert "STOP: from the node runner" in res.stdout and RELEASE in res.stdout
    assert (tmp / "log" / "release.log").exists()
    assert res.stdout.rstrip().splitlines()[-1] == "== verify-only visit: PASS (...)"
    assert "hand the node back" not in res.stdout
    _kept(tree, calls)


@pytest.mark.parametrize("env, why", [
    ({"RELEASE_LAST": "== release FAIL: rpmbuild failed; package hpcperfstatsd is not installed",
      "NODE_RC": "1"},
     "release FAIL: rpmbuild failed; package hpcperfstatsd is not installed"),
    ({"RELEASE_LAST": "", "NODE_RC": "3"},
     "release step printed no result (exit 3, release.log); package hpcperfstatsd is not "
     "installed")])
def test_verify_only_failed_release_step_fails_the_verdict_and_removes_nothing(tree, env, why):
    res, calls = run(tree, cluster="ls6", flags=("--verify-only",), SQUEUE_LEFT="9:00:00", **env)
    assert "post --verify-only fail=%s end=\n" % why in calls, calls
    assert res.returncode == 1
    assert res.stdout.rstrip().splitlines()[-1] == "== verify-only visit: FAIL (%s; ...)" % why
    _kept(tree, calls)


def test_full_visit_runs_no_spool_step_in_the_verify(tree):
    res, calls = run(tree, SQUEUE_LEFT="26:00:00")
    assert res.returncode == 0, res.stdout + res.stderr
    assert " next=overhead run vo= " in calls, calls


@pytest.mark.parametrize("cluster,slack", [("stampede3", 900), ("ls6", 3600)])
def test_verify_only_erase_deadline_leaves_the_steps_after_the_erase_their_time(
        tree, cluster, slack):
    # The spool step runs before the deadline check, so the deadline guards the erase moment
    # itself: it leaves the pack (and off Stampede3 the release build and install) their time.
    res, calls = run(tree, cluster=cluster, flags=("--verify-only",), SQUEUE_LEFT="9:00:00")
    by = int(calls.split("by=")[1].split()[0])
    assert abs(by - (time.time() + 9 * 3600 - slack)) < 60, calls


@pytest.mark.parametrize("cluster, flags, step", [
    ("stampede3", (), "overhead run"), ("stampede3", ("--verify-only",), "pack"),
    ("ls6", ("--verify-only",), "release install and pack")])
def test_verify_names_the_step_its_erase_deadline_protects(tree, cluster, flags, step):
    # campaign_verify_node.sh names it in its "allocation too short" line.
    res, calls = run(tree, cluster=cluster, flags=flags, SQUEUE_LEFT="26:00:00")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "next=%s vo=" % step in calls, calls


@pytest.mark.parametrize("rc, verdict, last", [
    ("0", "PASS (...)", "PASS (...)"),
    ("1", "FAIL (...)", "FAIL (...)"),
    ("1", "", "FAIL (exit 1, no post-run verdict)")])
def test_verify_only_visit_ends_with_the_post_run_verdict_and_exit(tree, rc, verdict, last):
    res, _ = run(tree, flags=("--verify-only",), SQUEUE_LEFT="9:00:00", POST_RC=rc,
                 POST_VERDICT=verdict)
    assert res.returncode == int(rc), res.stdout + res.stderr
    lines = res.stdout.rstrip().splitlines()
    assert lines[-2:] == ["== verify-only visit: " + last, HANDBACK]


@pytest.mark.parametrize("env, why", [({}, "correctness failed"),
                                       ({"DEADLINE": "1"}, "erase deadline passed")])
def test_verify_only_failed_verify_packs_the_visit_and_ends_with_a_verdict(tree, env, why):
    # The post step packs the reports with the reason; the debug RPM stays for the hand-back.
    res, calls = run(tree, flags=("--verify-only",), SQUEUE_LEFT="9:00:00", ERASE="", **env)
    assert "STOP: the debug RPM was not erased" in res.stdout
    assert "node_run" not in calls
    assert "post --verify-only fail=%s end=\n" % why in calls, calls
    assert "As your own user: scp x y/" in res.stdout
    assert res.returncode == 1
    assert res.stdout.rstrip().splitlines()[-2:] == [
        "== verify-only visit: FAIL (%s; ...)" % why, HANDBACK]
    _kept(tree, calls)


@pytest.mark.parametrize("flags", [(), ("--verify-only",)])
def test_the_visit_records_no_pre_visit_state(tree, flags):
    # No step restores a pre-visit state: the node keeps the release RPM or is handed back
    # by hand.
    tmp, _ = tree
    (tmp / "etc.conf").write_text("server stats.example\npassword secret\n")
    res, _ = run(tree, flags=flags, SQUEUE_LEFT="26:00:00", HPCS_ETC_CONF=str(tmp / "etc.conf"))
    assert res.returncode == 0, res.stdout + res.stderr
    assert not list((tmp / "hps_campaign").glob("pre_visit*"))
    assert "pre-visit" not in res.stdout


@pytest.mark.parametrize("flags", [(), ("--verify-only",)])
def test_the_verify_runs_on_the_debug_rpms_own_conf(tree, flags):
    # The verify puts the debug RPM's packaged conf in place: a leftover campaign conf (the archived name of reduced, sample_freq_slow
    # 600) survived the install as %config(noreplace) on c317-016 / c318-005.
    res, calls = run(tree, flags=flags, SQUEUE_LEFT="26:00:00")
    assert res.returncode == 0, res.stdout + res.stderr
    assert " pkg=1\n" in calls, calls


def test_kept_debug_rpm_in_the_full_visit_prints_no_visit_verdict(tree):
    res, calls = run(tree, SQUEUE_LEFT="26:00:00", ERASE="")
    assert res.returncode == 1
    assert "STOP: the debug RPM was not erased; overhead run not started" in res.stdout
    assert "verify-only visit" not in res.stdout


def test_verify_only_detaches_with_the_flag(tree):
    tmp, mon = tree
    res, calls = run(tree, flags=("--verify-only",), HPCS_JOINT_CHILD="")
    assert res.returncode == 0, res.stdout + res.stderr
    for _ in range(100):
        if (tmp / "calls").exists():
            break
        time.sleep(0.05)
    calls = (tmp / "calls").read_text()
    assert calls.startswith("setsid nohup bash " + str(mon / "measurement" / "bin" / SCRIPT.name)
                            + " --verify-only stampede3")
    assert "tail -f " + str(tmp / "log" / "joint.log") in res.stdout


def test_verify_only_pinned_script_keeps_the_flag(tree):
    res, calls = run(tree, flags=("--verify-only",), SQUEUE_LEFT="9:00:00",
                     HPCS_COMMIT="ee158ac0", GIT_HEAD="1111aaaa")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "pinned --verify-only stampede3" in calls
    assert "post --verify-only" in calls and "node_run" not in calls


def test_node_without_cpufreq_runs_with_governors_none(tree):
    # LS6 c313-031: firmware-managed clock, no scaling_governor (overhead law 12).
    (tree[0] / "scaling_governor").unlink()
    res, calls = run(tree, cluster="ls6")
    assert "NOTE: no cpufreq interface; HPCS_GOVERNORS=none" in res.stdout
    assert "check ls6 rel=5.v315 gov=none" in calls


def test_cpufreq_node_keeps_the_default_governor(tree):
    res, calls = run(tree)
    assert "gov= " in calls.split("check ")[1]


def test_squeue_without_the_job_reads_the_end_time_from_scontrol(tree):
    # Horizon c122-018: squeue -w does not list the job; scontrol knows it from the node.
    end = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 26 * 3600))
    res, calls = run(tree, cluster="horizon", UNAME_M="aarch64", SQUEUE_LEFT="",
                     PIDS_ROWS="123 4567 0", END_TIME=end)
    assert "allocation from scontrol job 4567" in res.stdout + res.stderr
    left = int(calls.split("check horizon")[1].split("left=")[1].split()[0])
    assert abs(left - 26 * 3600) < 60, calls
    assert "node_run horizon" in calls


def test_unbound_coresight_pmu_stops_before_anything_runs(tree):
    # Overhead law 17 (c642-041): the harness refuses such a node only after the debug RPM is
    # erased and the release RPM built, which would waste the visit.
    dev = tree[0] / "platform"
    (dev / "arm-cs-arch-pmu.0" / "driver").mkdir(parents=True)
    (dev / "arm-cs-arch-pmu.1").mkdir()
    res, calls = run(tree, cluster="vista", UNAME_M="aarch64", SQUEUE_LEFT="1-02:00:00")
    assert "STOP: 1 of 2 CoreSight PMU devices have no driver (arm-cs-arch-pmu.1)" in res.stdout
    assert calls == ""
    assert res.returncode == 1


def test_bound_coresight_pmus_pass(tree):
    (tree[0] / "platform" / "arm-cs-arch-pmu.0" / "driver").mkdir(parents=True)
    res, calls = run(tree, cluster="vista", UNAME_M="aarch64", SQUEUE_LEFT="1-02:00:00")
    assert "node_run vista" in calls, res.stdout


def test_unknown_allocation_stops_before_anything_runs(tree):
    res, calls = run(tree, SQUEUE_LEFT="")
    assert "STOP: need >= 22 h" in res.stdout
    assert "set HPCS_ALLOC_LEFT" in res.stdout
    assert calls == ""


def test_commit_pin_is_checked_out_and_the_pinned_script_runs(tree):
    # The node checkout often holds master; the joint script and --check must run from the pin.
    res, calls = run(tree, HPCS_COMMIT="ee158ac0", GIT_HEAD="1111aaaa")
    assert res.returncode == 0, res.stdout + res.stderr
    order = ["git checkout -- src/hpcperfstats.conf hpcperfstats.spec", "git fetch -q origin",
             "git checkout -q --detach ee158ac0", "pinned stampede3", "check stampede3"]
    at = [calls.index(line) for line in order]
    assert at == sorted(at), calls
    assert calls.count("check ") == 1 and calls.count("verify ") == 1, calls
    assert "node_run stampede3" in calls
    assert "== checked out pin ee158ac0deadbeef" in res.stdout
    assert res.stdout.count("== joint ") == 1, res.stdout


def test_head_at_the_pin_runs_without_a_checkout(tree):
    res, calls = run(tree, HPCS_COMMIT="ee158ac0", GIT_HEAD="ee158ac0ffff")
    assert [line for line in calls.splitlines() if line.startswith("git ")] == ["git rev-parse HEAD"]
    assert "pinned" not in calls
    assert "node_run stampede3" in calls, res.stdout


@pytest.mark.parametrize("env", [{"GIT_CHECKOUT_FAIL": "1"}, {"GIT_CHECKOUT_NOOP": "1"},
                                 {"GIT_FETCH_RC": "1"}])
def test_pin_that_cannot_be_checked_out_stops_before_anything_runs(tree, env):
    res, calls = run(tree, HPCS_COMMIT="ee158ac0", GIT_HEAD="1111aaaa", **env)
    assert "STOP: cannot check out HPCS_COMMIT ee158ac0" in res.stdout
    assert res.returncode == 1
    for word in ("check ", "verify ", "pinned"):
        assert word not in calls, calls


def test_full_sha_pin_is_accepted(tree):
    # HEAD equal to a 40-character pin matches; only a different HEAD stops.
    sha = "ee158ac0" + "0" * 32
    res, calls = run(tree, HPCS_COMMIT=sha, GIT_HEAD="1111aaaa", GIT_PIN_SUFFIX="")
    assert "== checked out pin " + sha + "\n" in res.stdout, res.stdout + res.stderr
    assert "node_run stampede3" in calls, res.stdout


def test_no_commit_pin_runs_no_git(tree):
    res, calls = run(tree)
    assert "git " not in calls
    assert "node_run stampede3" in calls, res.stdout


def test_script_is_executable_and_parses():
    assert os.access(str(SCRIPT), os.X_OK)
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


@pytest.mark.parametrize("env, why", [({}, "correctness failed"),
                                       ({"DEADLINE": "1"}, "erase deadline passed")])
def test_verify_only_failed_correctness_off_stampede3_still_installs_the_release(tree, env, why):
    # User decision 2026-12-22 ("Install release anyway"): the release RPM replaces the kept
    # debug RPM; the verdict stays FAIL with the correctness reason and adds the release result.
    res, calls = run(tree, cluster="ls6", flags=("--verify-only",), SQUEUE_LEFT="9:00:00",
                     ERASE="", **env)
    assert "STOP: the debug RPM was not erased" in res.stdout
    assert calls.index("node_run ls6 verify-only") < calls.index("post --verify-only"), calls
    assert ("post --verify-only fail=%s end=release installed: "
            "hpcperfstatsd-3.1-5.v315.el9.x86_64 active\n" % why) in calls, calls
    assert res.returncode == 1
    assert "hand the node back" not in res.stdout
    _kept(tree, calls)


def test_verify_only_failed_correctness_and_failed_release_name_both(tree):
    res, calls = run(tree, cluster="ls6", flags=("--verify-only",), SQUEUE_LEFT="9:00:00",
                     ERASE="", NODE_RC="1",
                     RELEASE_LAST="== release FAIL: rpmbuild failed; hpcperfstatsd-3.1-5.v315")
    assert ("post --verify-only fail=correctness failed; release FAIL: rpmbuild failed; "
            "hpcperfstatsd-3.1-5.v315 end=\n") in calls, calls
    assert res.returncode == 1


def test_stampede3_failed_correctness_keeps_the_debug_rpm_and_runs_no_release_step(tree):
    tmp, _ = tree
    res, calls = run(tree, flags=("--verify-only",), SQUEUE_LEFT="9:00:00", ERASE="")
    assert "node_run" not in calls
    assert (tmp / "installed").exists()
    assert res.stdout.rstrip().splitlines()[-1] == HANDBACK


def _keys(tree):
    """The broker key copies a visit keeps: broker.conf (--check) and measure.conf (harness)."""
    camp = tree[0] / "hps_campaign"
    camp.mkdir(exist_ok=True)
    for name in ("broker.conf", "measure.conf"):
        (camp / name).write_text("password secret\n")
    return [camp / "broker.conf", camp / "measure.conf"]


@pytest.mark.parametrize("cluster", ["stampede3", "ls6"])
@pytest.mark.parametrize("erase", ["1", ""])
def test_verify_only_visit_end_drops_the_broker_key_copies(tree, cluster, erase):
    # User decision 2026-12-22 ("Delete them everywhere"): the credential copies leave every
    # node at the end of the visit; the package and its confs stay.
    keys = _keys(tree)
    res, calls = run(tree, cluster=cluster, flags=("--verify-only",), SQUEUE_LEFT="9:00:00",
                     ERASE=erase)
    assert not any(k.exists() for k in keys), res.stdout
    _kept(tree, calls)


@pytest.mark.parametrize("env", [{"ERASE": ""}, {"NODE_RC": "1"}])
def test_full_visit_stop_after_the_verify_drops_the_broker_key_copies(tree, env):
    keys = _keys(tree)
    res, calls = run(tree, **env)
    assert res.returncode == 1
    assert not any(k.exists() for k in keys), res.stdout
    _kept(tree, calls)


def test_launched_overhead_run_keeps_the_broker_key_copies_for_the_harness(tree):
    keys = _keys(tree)
    res, _ = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    assert all(k.exists() for k in keys)


@pytest.mark.parametrize("flags", [(), ("--verify-only",)])
def test_visit_stopped_during_the_verify_drops_the_broker_key_copies(tree, flags):
    keys = _keys(tree)
    res, calls = run(tree, flags=flags, SQUEUE_LEFT="26:00:00", KILL_JOINT="1", INSTALLED="1")
    assert res.returncode != 0
    assert not any(k.exists() for k in keys), res.stdout
    _kept(tree, calls)


def test_stop_before_the_verify_keeps_the_broker_key_copies(tree):
    keys = _keys(tree)
    res, _ = run(tree, CHECK_FAIL="1")
    assert res.returncode == 1
    assert all(k.exists() for k in keys)

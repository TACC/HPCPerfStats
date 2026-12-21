"""measurement/bin/campaign_joint_node.sh on a fake monitor tree with stub commands on PATH.

One joint-campaign visit runs the correctness campaign (DEBUG RPM) and only then the overhead run
(release RPM). These tests lock its gates: allocation for both phases, the one-copy lock, the
debug RPM erased before the release run, and the cluster -> verify profile mapping.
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

STUBS = {
    "hostname": "echo c492-081",
    "uname": 'echo "${UNAME_M:-x86_64}"',
    "squeue": 'echo "${SQUEUE_LEFT-26:00:00}"',
    "scontrol": ('case "$1" in listpids) printf "PID JOBID STEPID\\n%s\\n" "${PIDS_ROWS:-}";; '
                 'show) echo "JobId=$3 EndTime=${END_TIME:-}";; esac'),
    "rpm": 'echo "rpm $*" >>"$CALLS"; exit "${RPM_Q_RC:-1}"',
    "setsid": 'echo "setsid $*" >>"$CALLS"',
    "systemctl": ('case "$*" in "is-active -q hpcperfstats") [ -n "${UNIT_ACTIVE:-}" ];; '
                  '"is-enabled -q hpcperfstats") [ -n "${UNIT_ENABLED:-}" ];; *) true;; esac'),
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
          'next=${HPCS_NEXT_STEP:-} vo=${HPCS_VERIFY_ONLY:-} pkg=${PACKAGED_CONF:-} '
          'pre=$(cat "$HOME/hps_campaign/pre_visit_unit" 2>/dev/null)" >>"$CALLS"; '
          '[ -z "${DEADLINE:-}" ] || echo "STOP: allocation too short for the release install"; '
          'echo "== checkout ok"; echo "json=/x/correctness_c492-081_a.json"; '
          'echo "PASS     memory_bw        1.000"; '
          '[ -n "${ERASE-1}" ] && echo "== erasing debug RPM"; true')
NODE_RUN = ('a=; v=; for x; do case "$x" in --check) a=1;; --verify-only) v=" verify-only";; '
            '*) c=$x;; esac; done; '
            'if [ -n "$a" ]; then echo "check $c$v rel=${HPCS_RELEASE:-} '
            'gov=${HPCS_GOVERNORS:-} left=${HPCS_ALLOC_LEFT:-}" >>"$CALLS"; '
            '[ -n "${CHECK_FAIL:-}" ] && { echo "STOP: busy node"; exit 1; }; '
            '[ -n "${CHECK_NOOK:-}" ] && exit 0; echo "CHECK OK"; exit 0; fi; '
            'echo "node_run $c$v campaign=${HPCS_CAMPAIGN:-} left=${HPCS_ALLOC_LEFT:-} '
            'rel=${HPCS_RELEASE:-}" >>"$CALLS"; '
            '[ -z "${NODE_LAST:-}" ] || echo "$NODE_LAST"; exit "${NODE_RC:-0}"')
BASE_TOOLS = ("bash", "awk", "cat", "cut", "date", "dirname", "env", "flock", "grep", "head",
              "install", "mkdir", "rm", "sed", "sleep", "sort", "stat", "tail")
POST = ('echo "post $* fail=${HPCS_VERIFY_FAIL:-}" >>"$CALLS"; echo "As your own user: scp x y/"; '
        'echo "== verify-only verdict: FAIL (${HPCS_VERIFY_FAIL:-}; ...)"; exit 1')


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
    shutil.copy(str(SCRIPT.parents[1] / "lib" / "pre_visit.sh"),
                str(mon / "measurement" / "lib" / "pre_visit.sh"))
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
            "JOINT_SCRIPT": str(mon / "measurement" / "bin" / SCRIPT.name)}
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


def test_kept_debug_rpm_stops_before_the_overhead_run(tree):
    res, calls = run(tree, ERASE="")
    assert "STOP: the debug RPM was not erased" in res.stdout
    assert "node_run" not in calls
    assert res.returncode == 1


def test_a_still_installed_package_stops_before_the_overhead_run(tree):
    res, calls = run(tree, RPM_Q_RC="0")
    assert "STOP: the debug RPM was not erased" in res.stdout
    assert "node_run" not in calls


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
    # is built, so a node that cannot take the overhead run is not touched at all.
    res, calls = run(tree, **env)
    assert "STOP: campaign_node_run.sh --check failed" in res.stdout
    assert "verify " not in calls
    assert "node_run" not in calls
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
    # allocation minutes later and would stop with the node left packageless; the gate margin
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


@pytest.mark.parametrize("arch,left,ok", [("x86_64", "4:29:00", False),
                                          ("x86_64", "4:30:00", True),
                                          ("aarch64", "4:29:00", False),
                                          ("aarch64", "4:30:00", True)])
def test_verify_only_allocation_is_4_5_hours_on_both_arches(tree, arch, left, ok):
    # 3.5 h of correctness (both modes, every node check, the GPU step) and the spool step, plus
    # the node runner's verify-only minimum of 1 h (release build, install, pack).
    res, calls = run(tree, flags=("--verify-only",), UNAME_M=arch, SQUEUE_LEFT=left)
    assert ("verify " in calls) is ok, res.stdout
    assert ("check " in calls) is ok, res.stdout
    if not ok:
        assert ("STOP: need >= 4.5 h left for correctness, the spool step, the release install "
                "and the pack") in res.stdout
        assert res.returncode == 1


def test_verify_only_correctness_reserve_covers_both_passes_and_the_spool_step():
    """The verify-only reserve above the node runner's minimum holds the worst two-pass
    correctness estimate (v31fit per-class timings plus the v315 node-check windows: 170 min)
    and the spool step's bound at the packaged conf (campaign_verify_node.sh runs it on the debug
    daemon before the erase; the erase deadline leaves only the node runner's minimum)."""
    joint = SCRIPT.read_text()
    corr = int(re.search(r"\|\| \{ run=1 slack=0 corr=(\d+); \}$", joint, re.M).group(1))
    conf = (SCRIPT.parents[2] / "src" / "hpcperfstats.conf").read_text()
    sf = float(re.search(r"^sample_freq\s+(\S+)", conf, re.M).group(1))
    send = float(re.search(r"^send_freq\s+(\S+)", conf, re.M).group(1))
    # spool_drain_check.sh: past the RAM window, the second outage daemon, the drain bound.
    window = 2 * -(-send // sf) + 4
    spool = (window + 2) * sf + 30 + (2 * sf + 30) + (2 * send + 60)
    assert corr * 60 >= 170 * 60 + spool, (corr, spool)


@pytest.mark.parametrize("arch,other", [("x86_64", "full"), ("aarch64", "reduced")])
def test_verify_only_runs_both_modes_with_the_spool_step_then_the_release_install(tree, arch,
                                                                                    other):
    res, calls = run(tree, flags=("--verify-only",), UNAME_M=arch, SQUEUE_LEFT="9:00:00")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "check stampede3 verify-only rel=5.v315" in calls
    assert "verify stampede3 mode=%s by=" % other in calls
    assert " next=release install vo=1 " in calls, calls
    assert "node_run stampede3 verify-only campaign=v315 left= rel=5.v315\n" in calls
    assert calls.index("verify ") < calls.index("rpm -q hpcperfstatsd") < calls.index("node_run")
    assert "visit=verify" in res.stdout
    assert "== release install " in res.stdout


def test_full_visit_runs_no_spool_step_in_the_verify(tree):
    res, calls = run(tree, SQUEUE_LEFT="26:00:00")
    assert res.returncode == 0, res.stdout + res.stderr
    assert " next=overhead run vo= " in calls, calls


def test_verify_only_erase_deadline_leaves_the_release_install_its_hour(tree):
    # The spool step runs before the deadline check, so the deadline guards the erase moment
    # itself: it leaves the node runner's verify-only minimum and no extra slack.
    res, calls = run(tree, flags=("--verify-only",), SQUEUE_LEFT="9:00:00")
    by = int(calls.split("by=")[1].split()[0])
    assert abs(by - (time.time() + (9 - 1) * 3600)) < 60, calls


@pytest.mark.parametrize("flags, step", [((), "overhead run"),
                                         (("--verify-only",), "release install")])
def test_verify_names_the_step_its_erase_deadline_protects(tree, flags, step):
    # campaign_verify_node.sh names it in its "allocation too short" line.
    res, calls = run(tree, flags=flags, SQUEUE_LEFT="26:00:00")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "next=%s vo=" % step in calls, calls


@pytest.mark.parametrize("rc", ["0", "1"])
def test_verify_only_visit_ends_with_the_node_runner_verdict_and_exit(tree, rc):
    last = "== verify-only visit: %s" % ("PASS (...)" if rc == "0" else "FAIL (...)")
    res, _ = run(tree, flags=("--verify-only",), SQUEUE_LEFT="9:00:00", NODE_RC=rc,
                 NODE_LAST=last)
    assert res.returncode == int(rc), res.stdout + res.stderr
    assert res.stdout.rstrip().splitlines()[-1] == last


@pytest.mark.parametrize("env, why", [({}, "correctness failed"),
                                       ({"DEADLINE": "1"}, "erase deadline passed")])
def test_verify_only_kept_debug_rpm_packs_the_visit_and_ends_with_a_verdict(tree, env, why):
    # The debug RPM stays for the rerun; the post step still packs the reports with the reason.
    res, calls = run(tree, flags=("--verify-only",), SQUEUE_LEFT="9:00:00", ERASE="", **env)
    assert "STOP: the debug RPM was not erased; release install not started" in res.stdout
    assert "node_run" not in calls
    assert "post --verify-only fail=%s, debug RPM kept\n" % why in calls, calls
    assert "As your own user: scp x y/" in res.stdout
    assert res.returncode == 1
    assert res.stdout.rstrip().splitlines()[-1] == (
        "== verify-only visit: FAIL (debug RPM kept, release install not run)")


@pytest.mark.parametrize("env, state", [({}, "disable stop"),
                                        ({"UNIT_ACTIVE": "1", "UNIT_ENABLED": "1"},
                                         "enable restart")])
def test_verify_only_records_the_pre_visit_unit_state_and_conf_before_the_verify(tree, env,
                                                                                 state):
    tmp, _ = tree
    (tmp / "etc.conf").write_text("server stats.example\npassword secret\n")
    res, calls = run(tree, flags=("--verify-only",), SQUEUE_LEFT="9:00:00",
                     HPCS_ETC_CONF=str(tmp / "etc.conf"), **env)
    assert res.returncode == 0, res.stdout + res.stderr
    # The verify (which installs the debug RPM) already sees the record.
    assert " pre=%s\n" % state in calls, calls
    saved = tmp / "hps_campaign" / "pre_visit.conf"
    assert saved.read_text() == "server stats.example\npassword secret\n"
    assert oct(saved.stat().st_mode & 0o777) == "0o600"
    assert "== pre-visit unit %s, conf saved" % state in res.stdout


def test_verify_only_without_a_site_conf_records_no_pre_visit_conf(tree):
    tmp, _ = tree
    (tmp / "hps_campaign").mkdir()
    (tmp / "hps_campaign" / "pre_visit.conf").write_text("stale\n")
    res, calls = run(tree, flags=("--verify-only",), SQUEUE_LEFT="9:00:00",
                     HPCS_ETC_CONF=str(tmp / "missing.conf"))
    assert res.returncode == 0, res.stdout + res.stderr
    assert not (tmp / "hps_campaign" / "pre_visit.conf").exists()
    assert "== pre-visit unit disable stop, no conf" in res.stdout


def test_verify_only_rerun_keeps_the_record_of_the_visit_that_installed_the_debug_rpm(tree):
    # After a failed visit the debug RPM is still installed, so the unit state now is not the
    # pre-visit one.
    tmp, _ = tree
    (tmp / "hps_campaign").mkdir()
    (tmp / "hps_campaign" / "pre_visit_unit").write_text("enable restart\n")
    res, calls = run(tree, flags=("--verify-only",), SQUEUE_LEFT="9:00:00")
    assert res.returncode == 0, res.stdout + res.stderr
    assert " pre=enable restart\n" in calls, calls
    assert "== pre-visit unit enable restart kept from the visit" in res.stdout


def test_full_visit_records_the_pre_visit_state_before_the_verify(tree):
    # The harness records the unit state after the debug RPM erase; the post-run restores this
    # record after the harness and the post-run steps.
    tmp, _ = tree
    (tmp / "etc.conf").write_text("server stats.example\n")
    res, calls = run(tree, SQUEUE_LEFT="26:00:00", HPCS_ETC_CONF=str(tmp / "etc.conf"),
                     UNIT_ACTIVE="1", UNIT_ENABLED="1")
    assert res.returncode == 0, res.stdout + res.stderr
    assert " pre=enable restart\n" in calls, calls
    assert (tmp / "hps_campaign" / "pre_visit.conf").read_text() == "server stats.example\n"
    assert "== pre-visit unit enable restart, conf saved" in res.stdout


@pytest.mark.parametrize("flags", [(), ("--verify-only",)])
def test_the_verify_runs_on_the_debug_rpms_own_conf(tree, flags):
    # The visit restores the pre-visit conf at its end, so the verify may put the debug RPM's
    # packaged conf in place: a leftover campaign conf (the archived name of reduced,
    # sample_freq_slow 600) survived the install as %config(noreplace) on c317-016 / c318-005.
    res, calls = run(tree, flags=flags, SQUEUE_LEFT="26:00:00")
    assert res.returncode == 0, res.stdout + res.stderr
    assert " pkg=1 " in calls, calls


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
    assert "node_run stampede3 verify-only" in calls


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
    # erased and the release RPM built, which would leave the node without our package.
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

"""measurement/bin/campaign_joint_node.sh on a fake monitor tree with stub commands on PATH.

One joint-campaign visit runs the correctness campaign (DEBUG RPM) and only then the overhead run
(release RPM). These tests lock its gates: allocation for both phases, the one-copy lock, the
debug RPM erased before the release run, and the cluster -> verify profile mapping.
"""

import os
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
    "squeue": 'echo "${SQUEUE_LEFT:-23:00:00}"',
    "rpm": 'echo "rpm $*" >>"$CALLS"; exit "${RPM_Q_RC:-1}"',
    "setsid": 'echo "setsid $*" >>"$CALLS"',
}
VERIFY = ('echo "verify $1 mode=${CPU_COUNTER_MODE:-} by=${HPCS_ERASE_DEADLINE:-}" >>"$CALLS"; '
          'echo "== checkout ok"; echo "json=/x/correctness_c492-081_a.json"; '
          'echo "PASS     memory_bw        1.000"; '
          '[ -n "${ERASE-1}" ] && echo "== erasing debug RPM"; true')
NODE_RUN = ('if [ "$1" = --check ]; then echo "check $2 rel=${HPCS_RELEASE:-}" >>"$CALLS"; '
            '[ -n "${CHECK_FAIL:-}" ] && { echo "STOP: busy node"; exit 1; }; '
            '[ -n "${CHECK_NOOK:-}" ] && exit 0; echo "CHECK OK"; exit 0; fi; '
            'echo "node_run $1 campaign=${HPCS_CAMPAIGN:-} left=${HPCS_ALLOC_LEFT:-} '
            'rel=${HPCS_RELEASE:-}" >>"$CALLS"')
BASE_TOOLS = ("bash", "awk", "cat", "cut", "date", "dirname", "env", "flock", "grep", "head",
              "mkdir", "sleep", "tail")


def _exe(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def tree(tmp_path):
    mon = tmp_path / "w" / "monitor"
    (mon / "measurement" / "bin").mkdir(parents=True)
    shutil.copy(str(SCRIPT), str(mon / "measurement" / "bin" / SCRIPT.name))
    _exe(mon / "scripts" / "campaign_verify_node.sh", VERIFY)
    _exe(mon / "measurement" / "bin" / "campaign_node_run.sh", NODE_RUN)
    stubs = tmp_path / "stubs"
    for name, body in STUBS.items():
        _exe(stubs / name, body)
    sysbin = tmp_path / "sysbin"
    sysbin.mkdir()
    for tool in BASE_TOOLS:
        os.symlink(shutil.which(tool), str(sysbin / tool))
    return tmp_path, mon


def run(tree, cluster="stampede3", **env):
    tmp, mon = tree
    full = {"PATH": "{}:{}".format(tmp / "stubs", tmp / "sysbin"), "HOME": str(tmp),
            "CALLS": str(tmp / "calls"), "HPCS_LOG_DIR": str(tmp / "log"),
            "HPCS_JOINT_CHILD": "1"}
    full.update(env)
    args = ["bash", str(mon / "measurement" / "bin" / SCRIPT.name)] + ([cluster] if cluster else [])
    res = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         universal_newlines=True, env=full, timeout=60, check=False)
    calls = tmp / "calls"
    return res, calls.read_text() if calls.exists() else ""


def test_usage_error_runs_nothing(tree):
    for cluster in ("", "frontera"):
        res, calls = run(tree, cluster=cluster)
        assert res.returncode == 2
        assert "usage:" in res.stderr
        assert calls == ""


def test_x86_runs_correctness_in_both_modes_then_execs_the_overhead_run(tree):
    res, calls = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "verify stampede3 mode=full by=" in calls
    assert "node_run stampede3 campaign=v31fit left= rel=2.v31fit\n" in calls
    assert calls.index("check stampede3 rel=2.v31fit") < calls.index("verify ")
    assert calls.index("verify ") < calls.index("rpm -q hpcperfstatsd") < calls.index("node_run")
    assert "PASS     memory_bw" in res.stdout
    assert (tree[0] / "log" / "correctness.log").exists()


def test_horizon_maps_to_the_gb200_profile_without_the_full_pass(tree):
    res, calls = run(tree, cluster="horizon", UNAME_M="aarch64")
    assert "verify gb200 mode= by=" in calls
    assert "node_run horizon campaign=v31fit" in calls


@pytest.mark.parametrize("arch,left,ok", [("x86_64", "17:59:00", False),
                                          ("x86_64", "18:00:00", True),
                                          ("aarch64", "20:59:00", False),
                                          ("aarch64", "1-00:00:00", True)])
def test_allocation_must_cover_both_phases(tree, arch, left, ok):
    res, calls = run(tree, UNAME_M=arch, SQUEUE_LEFT=left)
    assert ("verify " in calls) is ok, res.stdout
    if not ok:
        assert "STOP: need >= " in res.stdout
        assert res.returncode == 1


def test_given_allocation_is_passed_on_reduced_by_the_elapsed_time(tree):
    res, calls = run(tree, HPCS_ALLOC_LEFT="20:00:00")
    left = int(calls.split("left=")[1].split()[0])
    assert 72000 - 5 <= left <= 72000, calls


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
    res, calls = run(tree, HPCS_RELEASE="2.v31fit2")
    assert "check stampede3 rel=2.v31fit2" in calls
    assert "rel=2.v31fit2\n" in calls.split("node_run")[1]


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


def test_erase_deadline_leaves_the_overhead_run_its_hours(tree):
    # 23 h left on x86: the debug RPM may be erased only while >= 16 h remain.
    res, calls = run(tree)
    by = int(calls.split("by=")[1].split()[0])
    assert abs(by - (time.time() + 7 * 3600)) < 60, calls


def test_script_is_executable_and_parses():
    assert os.access(str(SCRIPT), os.X_OK)
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

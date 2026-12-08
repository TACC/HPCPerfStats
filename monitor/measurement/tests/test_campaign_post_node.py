"""measurement/bin/campaign_post_node.sh on a fake checkout with stub commands on PATH.

After a joint-campaign overhead run the script runs the counter rotation check and packs the
visit (run directory, rotation txt, joint logs, this visit's correctness reports) into one
archive the user copies. These tests lock the harness guard, the daemon stop / start around the
check, --daemon-rows on both arches when the check script offers it, and the archive contents.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "campaign_post_node.sh"
HOST = "c460-220"

STUBS = {
    "hostname": "echo " + HOST,
    "uname": 'echo "${UNAME_M:-x86_64}"',
    "pgrep": 'exit "${PGREP_RC:-1}"',
    "rpm": "echo hpcperfstatsd-3.1-9.el9.x86_64",
    "journalctl": ('echo "journalctl $*" >>"$CALLS.j"; '
                   'echo "x hpcperfstatsd: cpu_counter_mode=full requested=auto mux_ms=10"; '
                   'echo "x hpcperfstatsd: unrelated line"; '
                   'echo "x hpcperfstatsd: WARN 4 general counters per CPU, row needs 6"; '
                   'echo "x hpcperfstatsd: x86_core_perf: PMU counters shared on 2 of 48 CPUs '
                   '(running 24% of solo over 10 collects); possible holders: perf (412 perf fds)"; '
                   'echo "x hpcperfstatsd: x86_core_perf: PMU counters free again (all CPUs '
                   'at or above 90% of solo for 600 s); FLOP keys publish again"'),
    "systemctl": ('echo "systemctl $*" >>"$CALLS"; '
                  '[ "$1" = is-active ] && echo "${UNIT_STATE:-active}"; true'),
}
CHECK = ('echo "check $*" >>"$CALLS"; d=$(dirname "$0")/../results; '
         'echo rows >"$d/counter_rotation_' + HOST + '_20261206T1200Z.txt"')
CHECK_ROWS = CHECK + "  # accepts --daemon-rows"
BASE_TOOLS = ("bash", "cat", "chmod", "cut", "date", "dirname", "du", "find", "grep", "head",
              "ls", "sort", "tail", "tar", "zstd")

pytestmark = pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd not installed")


def _exe(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def tree(tmp_path):
    top = tmp_path / "w"
    mon = top / "monitor"
    (mon / "measurement" / "bin").mkdir(parents=True)
    shutil.copy(str(SCRIPT), str(mon / "measurement" / "bin" / SCRIPT.name))
    _exe(mon / "measurement" / "bin" / "counter_rotation_check.sh", CHECK_ROWS)
    run = mon / "measurement" / "results" / ("v31fit_" + HOST + "_20261205T0400Z")
    (run / "raw").mkdir(parents=True)
    (run / "profile.json").write_text("{}\n")
    (top / "test_runs" / "joint" / HOST).mkdir(parents=True)
    (top / "test_runs" / "joint" / HOST / "correctness.log").write_text("ok\n")
    ov = top / "test_runs" / "overhead"
    ov.mkdir(parents=True)
    for name in ("v31fit_" + HOST + ".log", HOST + "_31_bundle.log", HOST + "_31_rpmbuild.log",
                 "v31fit_c999-001.log"):
        (ov / name).write_text("log\n")
    rep = top / "test_runs" / "monitor"
    (rep / "cpu_counter_mode_full").mkdir(parents=True)
    old = rep / ("correctness_" + HOST + "_old.json")
    old.write_text("{}\n")
    os.utime(str(old), (1_000_000_000, 1_000_000_000))
    tmpd = tmp_path / "tmp"
    (tmpd / ("hps-cc-" + HOST)).mkdir(parents=True)
    start = tmpd / ("hps-cc-" + HOST) / "start"
    start.touch()
    os.utime(str(start), (1_500_000_000, 1_500_000_000))
    (rep / ("correctness_" + HOST + "_reduced.json")).write_text("{}\n")
    (rep / "cpu_counter_mode_full" / ("correctness_" + HOST + "_full.json")).write_text("{}\n")
    (rep / "correctness_c999-001_other.json").write_text("{}\n")
    stubs = tmp_path / "stubs"
    for name, body in STUBS.items():
        _exe(stubs / name, body)
    sysbin = tmp_path / "sysbin"
    sysbin.mkdir()
    for tool in BASE_TOOLS:
        os.symlink(shutil.which(tool), str(sysbin / tool))
    return tmp_path, mon


def run(tree, **env):
    tmp, mon = tree
    full = {"PATH": "{}:{}".format(tmp / "stubs", tmp / "sysbin"), "HOME": str(tmp),
            "CALLS": str(tmp / "calls"), "HPCS_TMP": str(tmp / "tmp")}
    full.update(env)
    res = subprocess.run(["bash", str(mon / "measurement" / "bin" / SCRIPT.name)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         universal_newlines=True, env=full, timeout=60, check=False)
    calls = tmp / "calls"
    return res, calls.read_text() if calls.exists() else ""


def members(tree):
    tmp, _ = tree
    out = subprocess.run(["tar", "-I", "zstd", "-tf", str(tmp / "tmp" / ("v31fit_" + HOST
                                                                           + ".tar.zst"))],
                         stdout=subprocess.PIPE, universal_newlines=True, check=True).stdout
    return out.split()


def test_pmu_mode_journal_lines_of_the_check_window_are_packed(tree):
    # R12 (counter-mode hardware verify) reads the mode and low-counter lines the daemon logged
    # while the rotation check ran its rows; they travel with the rotation txt.
    res, _ = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    tmp, _ = tree
    assert "journalctl -u hpcperfstats --since @" in (tmp / "calls.j").read_text()
    got = (tmp / "tmp" / ("hps-cc-" + HOST) / "pmu_mode_journal.txt").read_text()
    assert "cpu_counter_mode=full requested=auto" in got
    assert "general counters per CPU" in got
    assert "unrelated" not in got


def test_pmu_contention_warn_and_info_are_packed(tree):
    # The contention WARN (possible holders) and the INFO on leaving it go with the mode lines.
    res, _ = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    tmp, _ = tree
    got = (tmp / "tmp" / ("hps-cc-" + HOST) / "pmu_mode_journal.txt").read_text()
    assert "PMU counters shared on 2 of 48 CPUs" in got
    assert "PMU counters free again" in got
    assert "== counter-mode journal lines: 4 " in res.stdout
    assert "hps-cc-" + HOST + "/pmu_mode_journal.txt" in members(tree)


def test_overhead_launch_and_build_logs_are_packed(tree):
    # joint.log holds only the harness's first 90 s; its own log and the release build logs
    # explain a failed or short run.
    res, _ = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    got = members(tree)
    for name in ("v31fit_" + HOST + ".log", HOST + "_31_bundle.log", HOST + "_31_rpmbuild.log"):
        assert "test_runs/overhead/" + name in got
    assert "test_runs/overhead/v31fit_c999-001.log" not in got


def test_refuses_while_the_harness_runs(tree):
    res, calls = run(tree, PGREP_RC="0")
    assert "STOP: the overhead harness is still running" in res.stdout
    assert res.returncode == 1
    assert calls == ""


def test_x86_check_uses_daemon_rows_between_stop_and_start(tree):
    res, calls = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    lines = calls.splitlines()
    assert lines == ["systemctl is-active hpcperfstats", "systemctl stop hpcperfstats",
                     "check --daemon-rows", "systemctl start hpcperfstats"]
    assert "== rotation check rc=0 --daemon-rows" in res.stdout


def test_grace_check_uses_daemon_rows(tree):
    # The Grace daemon rows (reduced, full, auto) run on aarch64 too.
    res, calls = run(tree, UNAME_M="aarch64")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "check --daemon-rows\n" in calls
    assert "== rotation check rc=0 --daemon-rows" in res.stdout


def test_check_without_daemon_rows_runs_plain(tree):
    tmp, mon = tree
    _exe(mon / "measurement" / "bin" / "counter_rotation_check.sh", CHECK)
    res, calls = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "check \n" in calls


def test_inactive_daemon_is_not_started(tree):
    res, calls = run(tree, UNIT_STATE="inactive")
    assert "systemctl stop" not in calls
    assert "systemctl start" not in calls


def test_archive_holds_the_visit_and_only_this_visit(tree):
    tmp, _ = tree
    res, _ = run(tree, HPCS_SCP_DEST="devhost:/paper/v31fit")
    names = members(tree)
    run_dir = "monitor/measurement/results/v31fit_" + HOST + "_20261205T0400Z/"
    assert run_dir in names
    assert run_dir + "profile.json" in names
    assert ("monitor/measurement/results/counter_rotation_" + HOST + "_20261206T1200Z.txt"
            in names)
    assert "test_runs/joint/" + HOST + "/correctness.log" in names
    assert "test_runs/monitor/correctness_" + HOST + "_reduced.json" in names
    assert ("test_runs/monitor/cpu_counter_mode_full/correctness_" + HOST + "_full.json"
            in names)
    assert not any("_old.json" in m or "c999-001" in m for m in names)
    out = tmp / "tmp" / ("v31fit_" + HOST + ".tar.zst")
    assert stat.S_IMODE(out.stat().st_mode) == 0o644
    assert res.stdout.rstrip().endswith(
        "As your own user: scp {} devhost:/paper/v31fit/".format(out))


def test_a_newer_run_of_another_campaign_is_not_packed(tree):
    tmp, mon = tree
    other = mon / "measurement" / "results" / ("v31_" + HOST + "_20261207T0400Z")
    other.mkdir()
    os.utime(str(other), (2_000_000_000, 2_000_000_000))
    res, _ = run(tree)
    assert "run=v31fit_" + HOST + "_20261205T0400Z" in res.stdout
    assert not any("v31_" + HOST in m for m in members(tree))


def test_node_local_verify_logs_are_packed(tree):
    tmp, _ = tree
    (tmp / "tmp" / ("hps-cc-" + HOST) / "verify.log").write_text("rc=0\n")
    run(tree)
    assert "hps-cc-" + HOST + "/verify.log" in members(tree)


def test_missing_run_directory_stops(tree):
    tmp, mon = tree
    shutil.rmtree(str(mon / "measurement" / "results" / ("v31fit_" + HOST + "_20261205T0400Z")))
    res, calls = run(tree)
    assert "STOP: no run directory" in res.stdout
    assert calls == ""


def test_script_is_executable_and_parses():
    assert os.access(str(SCRIPT), os.X_OK)
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

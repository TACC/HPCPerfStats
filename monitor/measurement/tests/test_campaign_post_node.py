"""measurement/bin/campaign_post_node.sh on a fake checkout with stub commands on PATH.

After a joint-campaign overhead run the script runs the counter rotation check and packs the
visit (run directory, rotation txt, joint logs, this visit's correctness reports) into one
archive the user copies. These tests lock the harness guard, the daemon stop / start around the
check, --daemon-rows on both arches when the check script offers it, and the archive contents.
"""

import calendar
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "campaign_post_node.sh"
PRE_VISIT_LIB = Path(__file__).resolve().parents[1] / "lib" / "pre_visit.sh"
HOST = "c460-220"

STUBS = {
    "hostname": "echo " + HOST,
    "uname": 'echo "${UNAME_M:-x86_64}"',
    "pgrep": 'exit "${PGREP_RC:-1}"',
    "rpm": "echo hpcperfstatsd-3.1-9.el9.x86_64",
    # With FAKE_JOURNAL ("<epoch> <line>" rows) it prints the rows inside --since / --until.
    "journalctl": ('echo "journalctl $*" >>"$CALLS.j"; if [ -n "${FAKE_JOURNAL:-}" ]; then '
                   's=0; u=9999999999; while [ $# -gt 0 ]; do case "$1" in --since) s=${2#@};; '
                   '--until) u=${2#@};; esac; shift; done; '
                   'awk -v s="$s" -v u="$u" \'$1 >= s && $1 <= u\' "$FAKE_JOURNAL"; exit 0; fi; '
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
SPOOL = ('echo "spool" >>"$CALLS"; echo "conf restored"; '
         '[ -z "${KILL_POST:-}" ] || kill -TERM "$PPID"; '
         'echo "${SPOOL_VERDICT:-PASS spool_drain: segments=2 drained in 0.4 s}"; '
         'exit "${SPOOL_RC:-0}"')
JOURNAL_PY = ('echo "$*" >>"$CALLS.py"; '
              'echo "journal_check: ${JC_VERDICT:-PASS (class icx by host c460-220, mode reduced, '
              'all runs)}"; exit "${JC_RC:-0}"')
BASE_TOOLS = ("awk", "bash", "cat", "chmod", "cut", "date", "dirname", "du", "find", "grep", "head",
              "install", "ls", "mkdir", "rm", "sort", "tail", "tar", "zstd")

# The harness's window_start for the fixture run directory (v315_<host>_20261205T0400Z): five
# minutes after the directory stamp, past the RPM install the harness does first.
STAMP = calendar.timegm((2026, 12, 5, 4, 0, 0))
HARNESS_START = STAMP + 300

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
    (mon / "measurement" / "lib").mkdir(parents=True)
    shutil.copy(str(PRE_VISIT_LIB), str(mon / "measurement" / "lib" / PRE_VISIT_LIB.name))
    _exe(mon / "measurement" / "bin" / "counter_rotation_check.sh", CHECK_ROWS)
    _exe(mon / "measurement" / "bin" / "spool_drain_check.sh", SPOOL)
    _exe(mon / "scripts" / "lib" / "journal_check.py", "")
    _exe(tmp_path / "hps_campaign" / "py" / "python3", JOURNAL_PY)
    (tmp_path / "hps_campaign" / "measure.conf").write_text("cpu_counter_mode reduced\n")
    run = mon / "measurement" / "results" / ("v315_" + HOST + "_20261205T0400Z")
    (run / "raw").mkdir(parents=True)
    (run / "profile.json").write_text("{}\n")
    (run / "window_start").write_text("%d\n" % HARNESS_START)
    (top / "test_runs" / "joint" / HOST).mkdir(parents=True)
    (top / "test_runs" / "joint" / HOST / "correctness.log").write_text("ok\n")
    ov = top / "test_runs" / "overhead"
    ov.mkdir(parents=True)
    for name in ("v315_" + HOST + ".log", HOST + "_31_bundle.log", HOST + "_31_rpmbuild.log",
                 "v315_c999-001.log"):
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


def run(tree, flags=(), **env):
    tmp, mon = tree
    full = {"PATH": "{}:{}".format(tmp / "stubs", tmp / "sysbin"), "HOME": str(tmp),
            "CALLS": str(tmp / "calls"), "HPCS_TMP": str(tmp / "tmp")}
    full.update(env)
    res = subprocess.run(["bash", str(mon / "measurement" / "bin" / SCRIPT.name)] + list(flags),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         universal_newlines=True, env=full, timeout=60, check=False)
    calls = tmp / "calls"
    return res, calls.read_text() if calls.exists() else ""


def members(tree, name="v315_" + HOST + ".tar.zst"):
    tmp, _ = tree
    out = subprocess.run(["tar", "-I", "zstd", "-tf", str(tmp / "tmp" / name)],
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
    for name in ("v315_" + HOST + ".log", HOST + "_31_bundle.log", HOST + "_31_rpmbuild.log"):
        assert "test_runs/overhead/" + name in got
    assert "test_runs/overhead/v315_c999-001.log" not in got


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
                     "check --daemon-rows", "systemctl start hpcperfstats", "spool"]
    assert "== rotation check rc=0 --daemon-rows" in res.stdout


def test_spool_drain_runs_after_the_daemon_is_back_and_is_packed(tree):
    # Spool-first on the node: after the rotation rows, with the unit back in its state.
    tmp, _ = tree
    res, calls = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    assert calls.index("systemctl start") < calls.index("spool")
    assert "== spool drain rc=0 PASS spool_drain: segments=2 drained in 0.4 s" in res.stdout
    got = (tmp / "tmp" / ("hps-cc-" + HOST) / "spool_drain.txt").read_text()
    assert "conf restored" in got
    assert "hps-cc-" + HOST + "/spool_drain.txt" in members(tree)


def test_failed_spool_drain_is_reported_and_the_visit_still_packs(tree):
    res, _ = run(tree, SPOOL_RC="1", SPOOL_VERDICT="FAIL spool_drain: 2 segment(s) left")
    assert "== spool drain rc=1 FAIL spool_drain: 2 segment(s) left" in res.stdout
    assert "hps-cc-" + HOST + "/spool_drain.txt" in members(tree)


def test_spool_check_0_skips_the_spool_step(tree):
    res, calls = run(tree, SPOOL_CHECK="0")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "spool" not in calls.split()
    assert "== spool drain skipped (SPOOL_CHECK=0)" in res.stdout


def test_release_journal_check_reads_the_overhead_run_window_and_is_packed(tree):
    # The 20 h release journal from the harness's window_start to the rotation check, judged
    # against the harness conf (Config line, begin verdicts, forbidden lines, opa_mad_fail).
    tmp, mon = tree
    res, _ = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    jcalls = (tmp / "calls.j").read_text()
    assert "journalctl -u hpcperfstats --since @%d --until @" % HARNESS_START in jcalls
    cc = tmp / "tmp" / ("hps-cc-" + HOST)
    py = (tmp / "calls.py").read_text().split()
    assert py[:2] == [str(mon / "scripts" / "lib" / "journal_check.py"), "--all-runs"]
    assert py[py.index("--journal") + 1] == str(cc / "release_journal.txt")
    assert py[py.index("--conf") + 1] == str(tmp / "hps_campaign" / "measure.conf")
    assert "--class" not in py
    assert "unrelated line" in (cc / "release_journal.txt").read_text()
    assert "== journal check rc=0 journal_check: PASS" in res.stdout
    assert "PASS" in (cc / "journal_check.txt").read_text()
    got = members(tree)
    assert "hps-cc-" + HOST + "/journal_check.txt" in got
    assert "hps-cc-" + HOST + "/release_journal.txt" in got


def test_release_journal_check_takes_the_campaign_class_and_a_failure_still_packs(tree):
    tmp, _ = tree
    res, _ = run(tree, HPCS_CLASS="ls6-h100", JC_RC="1",
                 JC_VERDICT="FAIL (class ls6-h100 by given, mode reduced, all runs)")
    py = (tmp / "calls.py").read_text().split()
    assert py[py.index("--class") + 1] == "ls6-h100"
    assert "== journal check rc=1 journal_check: FAIL" in res.stdout
    assert "hps-cc-" + HOST + "/journal_check.txt" in members(tree)


def test_release_journal_check_without_the_harness_conf_is_not_run(tree):
    tmp, _ = tree
    (tmp / "hps_campaign" / "measure.conf").unlink()
    res, _ = run(tree)
    assert not (tmp / "calls.py").exists()
    assert "== journal check rc=2 journal_check: NOT_RUN: no " in res.stdout


def test_journal_check_0_skips_the_journal_step(tree):
    tmp, _ = tree
    res, _ = run(tree, JOURNAL_CHECK="0")
    assert res.returncode == 0, res.stdout + res.stderr
    assert not (tmp / "calls.py").exists()
    assert "== journal check skipped (JOURNAL_CHECK=0)" in res.stdout


# Release journal lines as the 3.1 daemon and systemd print them (scripts/lib/journal_check.py).
START_LINE = "systemd[1]: Started hpcperfstats.service - Job-level Monitoring Service."
CONFIG_LINE = ("hpcperfstatsd: Config: server=b port=5672 sample_freq=30.0s send_freq=300.0s "
               "buffer=0 (6.00h) enable_slow_tier=1 sample_freq_slow=600.0s "
               "cpu_counter_mode=%s pmu_contention=10/0.90/600s; probe nvidia=no amd=no "
               "intel=no ib=yes opa=no")
CORE_LINE = ("hpcperfstatsd: x86_core_perf: cpu_counter_mode=reduced (requested reduced, "
             "interval 1 ms, default 1 ms), 8 general slots needed, 8 counters, "
             "nmi_watchdog=1: rotated 3")
HOURLY_LINE = ("hpcperfstatsd: hourly status: buffered=0/20 processed=120 sent=120 "
               "ib_mad_fail_delta=0 opa_mad_fail_delta=0 spool_dropped=0 spool_bad=0")


@pytest.fixture
def real_jc(tree):
    """The tree with the checkout's scripts/ (the real journal_check.py) and a python3 that runs
    it, so a test judges a fake release journal the way the node does."""
    tmp, mon = tree
    shutil.rmtree(str(mon / "scripts"))
    os.symlink(str(SCRIPT.parents[2] / "scripts"), str(mon / "scripts"))
    _exe(tmp / "hps_campaign" / "py" / "python3", 'exec "{}" "$@"'.format(sys.executable))
    return tree


def _journal(tmp, rows):
    path = tmp / "journal.txt"
    path.write_text("".join("%d %s\n" % (t, line) for t, line in rows))
    return str(path)


def _harness_run_rows():
    """The campaign daemon the harness starts after its window_start: Config, core begin
    verdict, one hourly status line."""
    t = HARNESS_START + 100
    return [(t, START_LINE), (t, CONFIG_LINE % "reduced"), (t + 1, CORE_LINE),
            (t + 3600, HOURLY_LINE)]


def test_post_install_daemon_before_the_harness_start_is_outside_the_journal_window(real_jc):
    # rpm -Uvh's %post starts the unit with the packaged conf (cpu_counter_mode auto on x86)
    # after the run directory exists and before the harness installs its conf; that daemon run
    # is not part of the overhead run and must not fail the release journal check.
    tmp, _ = real_jc
    rows = [(STAMP + 20, START_LINE), (STAMP + 20, CONFIG_LINE % "auto")] + _harness_run_rows()
    res, _ = run(real_jc, FAKE_JOURNAL=_journal(tmp, rows), HPCS_CLASS="spr")
    assert "== journal check rc=0 journal_check: PASS" in res.stdout, res.stdout + res.stderr
    got = (tmp / "tmp" / ("hps-cc-" + HOST) / "release_journal.txt").read_text()
    assert "cpu_counter_mode=auto" not in got and "cpu_counter_mode=reduced" in got


def test_auto_config_line_inside_the_journal_window_fails(real_jc):
    tmp, _ = real_jc
    late = HARNESS_START + 4000
    rows = _harness_run_rows() + [(late, START_LINE), (late, CONFIG_LINE % "auto")]
    res, _ = run(real_jc, FAKE_JOURNAL=_journal(tmp, rows), HPCS_CLASS="spr")
    assert "== journal check rc=1 journal_check: FAIL" in res.stdout, res.stdout + res.stderr
    got = (tmp / "tmp" / ("hps-cc-" + HOST) / "journal_check.txt").read_text()
    assert "FAIL journal_check Config line cpu_counter_mode=auto, conf says reduced" in got


def test_release_journal_check_without_the_harness_window_start_is_not_run(tree):
    tmp, mon = tree
    (mon / "measurement" / "results" / ("v315_" + HOST + "_20261205T0400Z")
     / "window_start").unlink()
    res, _ = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    assert not (tmp / "calls.py").exists()
    assert "== journal check rc=2 journal_check: NOT_RUN: no " in res.stdout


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
    run_dir = "monitor/measurement/results/v315_" + HOST + "_20261205T0400Z/"
    assert run_dir in names
    assert run_dir + "profile.json" in names
    assert ("monitor/measurement/results/counter_rotation_" + HOST + "_20261206T1200Z.txt"
            in names)
    assert "test_runs/joint/" + HOST + "/correctness.log" in names
    assert "test_runs/monitor/correctness_" + HOST + "_reduced.json" in names
    assert ("test_runs/monitor/cpu_counter_mode_full/correctness_" + HOST + "_full.json"
            in names)
    assert not any("_old.json" in m or "c999-001" in m for m in names)
    out = tmp / "tmp" / ("v315_" + HOST + ".tar.zst")
    assert stat.S_IMODE(out.stat().st_mode) == 0o644
    assert res.stdout.rstrip().endswith(
        "As your own user: scp {} devhost:/paper/v31fit/".format(out))


def test_default_campaign_is_v315_and_copies_to_its_paper_data_dir(tree):
    tmp, _ = tree
    res, _ = run(tree)
    assert res.returncode == 0, res.stdout + res.stderr
    out = tmp / "tmp" / ("v315_" + HOST + ".tar.zst")
    assert out.exists()
    assert res.stdout.rstrip().endswith(
        "As your own user: scp {} <DEV_HOST>:<WORKSPACE_ROOT>/paper_data/campaign_v315/"
        .format(out))


def test_a_newer_run_of_another_campaign_is_not_packed(tree):
    tmp, mon = tree
    other = mon / "measurement" / "results" / ("v31_" + HOST + "_20261207T0400Z")
    other.mkdir()
    os.utime(str(other), (2_000_000_000, 2_000_000_000))
    res, _ = run(tree)
    assert "run=v315_" + HOST + "_20261205T0400Z" in res.stdout
    assert not any("v31_" + HOST in m for m in members(tree))


def test_node_local_verify_logs_are_packed(tree):
    tmp, _ = tree
    (tmp / "tmp" / ("hps-cc-" + HOST) / "verify.log").write_text("rc=0\n")
    run(tree)
    assert "hps-cc-" + HOST + "/verify.log" in members(tree)


def test_missing_run_directory_stops(tree):
    tmp, mon = tree
    shutil.rmtree(str(mon / "measurement" / "results" / ("v315_" + HOST + "_20261205T0400Z")))
    res, calls = run(tree)
    assert "STOP: no run directory" in res.stdout
    assert calls == ""


def test_script_is_executable_and_parses():
    assert os.access(str(SCRIPT), os.X_OK)
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


VERIFY_ARCHIVE = "v315_" + HOST + "_verify.tar.zst"


def _verify_files(tree, correctness="0", spool="0", passes="pass 1 38 min, pass 2 41 min"):
    """The node-local files campaign_verify_node.sh writes in a verification-only visit (a value
    of None leaves the file out)."""
    tmp, _ = tree
    cc = tmp / "tmp" / ("hps-cc-" + HOST)
    for name, value in (("correctness.rc", correctness), ("spool_drain.rc", spool),
                        ("passes", passes)):
        path = cc / name
        if value is None:
            path.unlink() if path.exists() else None
        else:
            path.write_text(value + "\n")
    (cc / "spool_drain.txt").write_text("PASS spool_drain: segments=2 drained in 0.4 s\n")


def _verify_run_dir(tree):
    _, mon = tree
    dirs = sorted((mon / "measurement" / "results").glob("v315_verify_" + HOST + "_*"))
    assert len(dirs) == 1, dirs
    return dirs[0]


@pytest.fixture
def vtree(tree):
    """The tree after a verification-only visit: no overhead run directory, the spool step's
    files from the correctness phase, no rotation report, no harness launch log of this visit."""
    _, mon = tree
    shutil.rmtree(str(mon / "measurement" / "results" / ("v315_" + HOST + "_20261205T0400Z")))
    _verify_files(tree)
    return tree


def test_verify_only_judges_correctness_and_the_spool_step_and_packs_the_verify_archive(vtree):
    tmp, mon = vtree
    res, calls = run(vtree, flags=("--verify-only",),
                     HPCS_UNIT_STATE="enable restart (pre-visit record)")
    assert res.returncode == 0, res.stdout + res.stderr
    # The spool step ran before the debug RPM erase; the post-run touches neither the unit nor
    # the journal and runs no check.
    assert calls == "", calls
    assert not (tmp / "calls.py").exists()
    assert not (tmp / "calls.j").exists()
    verdict = ("PASS (correctness PASS rc=0 (pass 1 38 min, pass 2 41 min), "
               "spool drain PASS rc=0)")
    run_dir = _verify_run_dir(vtree)
    assert (run_dir / "verdict").read_text() == (
        verdict + "\nend-state unit: enable restart (pre-visit record)\n")
    got = members(vtree, VERIFY_ARCHIVE)
    rel = "monitor/measurement/results/" + run_dir.name + "/"
    for name in (rel, rel + "verdict",
                 "test_runs/joint/" + HOST + "/correctness.log",
                 "test_runs/overhead/" + HOST + "_31_bundle.log",
                 "test_runs/overhead/" + HOST + "_31_rpmbuild.log",
                 "test_runs/monitor/correctness_" + HOST + "_reduced.json",
                 "test_runs/monitor/cpu_counter_mode_full/correctness_" + HOST + "_full.json",
                 "hps-cc-" + HOST + "/correctness.rc",
                 "hps-cc-" + HOST + "/passes",
                 "hps-cc-" + HOST + "/spool_drain.rc",
                 "hps-cc-" + HOST + "/spool_drain.txt"):
        assert name in got, name
    # An earlier overhead launch log of the campaign is not part of this visit.
    assert "test_runs/overhead/v315_" + HOST + ".log" not in got
    assert not any("pmu_mode_journal" in m or "counter_rotation" in m for m in got)
    out = tmp / "tmp" / VERIFY_ARCHIVE
    assert stat.S_IMODE(out.stat().st_mode) == 0o644
    assert res.stdout.rstrip().splitlines()[-2:] == [
        "As your own user: scp {} <DEV_HOST>:<WORKSPACE_ROOT>/paper_data/campaign_v315/"
        .format(out),
        "== verify-only verdict: " + verdict]


@pytest.mark.parametrize("files, steps", [
    ({"correctness": "1", "passes": "pass 1 52 min"},
     "correctness FAIL rc=1 (pass 1 52 min), spool drain PASS rc=0"),
    ({"spool": "1", "passes": None}, "correctness PASS rc=0, spool drain FAIL rc=1"),
    ({"correctness": "1", "spool": "77", "passes": None},
     "correctness FAIL rc=1, spool drain NOT_RUN rc=77")])
def test_verify_only_failed_step_exits_1_after_packing(vtree, files, steps):
    _verify_files(vtree, **files)
    res, _ = run(vtree, flags=("--verify-only",))
    assert res.returncode == 1, res.stdout + res.stderr
    lines = res.stdout.rstrip().splitlines()
    assert lines[-2].startswith("As your own user: scp ")
    assert lines[-1] == "== verify-only verdict: FAIL (%s)" % steps
    run_dir = _verify_run_dir(vtree)
    assert (run_dir / "verdict").read_text() == "FAIL (%s)\n" % steps
    assert ("monitor/measurement/results/" + run_dir.name + "/verdict"
            in members(vtree, VERIFY_ARCHIVE))


@pytest.mark.parametrize("files, why, verdict", [
    ({"correctness": "1", "spool": None, "passes": "pass 1 52 min"},
     "correctness failed, debug RPM kept",
     "FAIL (correctness failed, debug RPM kept; correctness FAIL rc=1 (pass 1 52 min), "
     "spool drain NOT_RUN (no rc))"),
    ({}, "erase deadline passed, debug RPM kept",
     "FAIL (erase deadline passed, debug RPM kept; correctness PASS rc=0 "
     "(pass 1 38 min, pass 2 41 min), spool drain PASS rc=0)")])
def test_verify_only_kept_debug_rpm_packs_the_reports_and_fails_with_the_reason(vtree, files,
                                                                                why, verdict):
    _verify_files(vtree, **files)
    res, calls = run(vtree, flags=("--verify-only",), HPCS_VERIFY_FAIL=why)
    assert res.returncode == 1, res.stdout + res.stderr
    assert calls == "", calls
    lines = res.stdout.rstrip().splitlines()
    assert lines[-2].startswith("As your own user: scp ")
    assert lines[-1] == "== verify-only verdict: " + verdict
    assert (_verify_run_dir(vtree) / "verdict").read_text() == verdict + "\n"
    got = members(vtree, VERIFY_ARCHIVE)
    for name in ("test_runs/monitor/correctness_" + HOST + "_reduced.json",
                 "test_runs/monitor/cpu_counter_mode_full/correctness_" + HOST + "_full.json",
                 "test_runs/joint/" + HOST + "/correctness.log",
                 "hps-cc-" + HOST + "/correctness.rc"):
        assert name in got, name


@pytest.mark.parametrize("files, verdict", [
    ({"spool": "77", "passes": None},
     "NOT_RUN (correctness PASS rc=0, spool drain NOT_RUN rc=77)"),
    ({"spool": "skipped", "passes": None},
     "NOT_RUN (correctness PASS rc=0, spool drain skipped)"),
    ({"correctness": None, "spool": None, "passes": None},
     "NOT_RUN (correctness NOT_RUN (no rc), spool drain NOT_RUN (no rc))")])
def test_verify_only_not_run_steps_exit_0_and_are_named(vtree, files, verdict):
    _verify_files(vtree, **files)
    res, _ = run(vtree, flags=("--verify-only",))
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.rstrip().splitlines()[-1] == "== verify-only verdict: " + verdict


def test_verify_only_makes_its_own_run_directory_and_ignores_an_older_one(vtree):
    # A run directory of an earlier visit must never receive this visit's verdict.
    _, mon = vtree
    old = mon / "measurement" / "results" / ("v315_verify_" + HOST + "_20261101T0000Z")
    old.mkdir()
    (old / "verdict").write_text("PASS (old)\n")
    res, _ = run(vtree, flags=("--verify-only",))
    assert res.returncode == 0, res.stdout + res.stderr
    assert (old / "verdict").read_text() == "PASS (old)\n"
    new = [d for d in (mon / "measurement" / "results").glob("v315_verify_" + HOST + "_*")
           if d != old]
    assert len(new) == 1 and (new[0] / "verdict").exists(), new
    assert "run=" + new[0].name in res.stdout


def test_full_post_run_exit_is_the_archive_not_the_step_verdicts(tree):
    res, _ = run(tree, JC_RC="1", SPOOL_RC="1")
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.rstrip().splitlines()[-1].startswith("As your own user: scp ")
    assert "verdict" not in res.stdout


def test_full_post_run_does_not_pick_a_verify_run_directory(tree):
    tmp, mon = tree
    newer = mon / "measurement" / "results" / ("v315_verify_" + HOST + "_20261218T1500Z")
    newer.mkdir()
    os.utime(str(newer), (2_000_000_000, 2_000_000_000))
    res, _ = run(tree)
    assert "run=v315_" + HOST + "_20261205T0400Z" in res.stdout


PRE_CONF = "server prod.example\nqueue s3\nuser u\npassword pre\n"


def _pre_visit(tree, unit="enable restart", conf=PRE_CONF):
    tmp, _ = tree
    (tmp / "hps_campaign" / "pre_visit_unit").write_text(unit + "\n")
    if conf is not None:
        (tmp / "hps_campaign" / "pre_visit.conf").write_text(conf)
    etc = tmp / "etc.conf"
    etc.write_text("campaign conf\n")
    return etc


def test_full_post_run_restores_the_pre_visit_conf_and_unit_before_packing(tree):
    # The harness restored the state it found after the debug RPM erase (no conf, disabled,
    # stopped); the node gets back what it had before the visit, after every post-run step.
    tmp, _ = tree
    etc = _pre_visit(tree)
    res, calls = run(tree, HPCS_ETC_CONF=str(etc))
    assert res.returncode == 0, res.stdout + res.stderr
    lines = calls.splitlines()
    assert lines[-2:] == ["systemctl enable hpcperfstats", "systemctl restart hpcperfstats"], calls
    assert lines.index("spool") < lines.index("systemctl enable hpcperfstats")
    assert etc.read_text() == PRE_CONF
    assert not (tmp / "hps_campaign" / "pre_visit_unit").exists()
    assert not (tmp / "hps_campaign" / "pre_visit.conf").exists()
    out = res.stdout
    assert "== end state: unit restart / enabled, site conf restored (pre-visit record)" in out
    assert out.index("== end state:") < out.index("== archive ")
    assert out.rstrip().splitlines()[-1].startswith("As your own user: scp ")
    assert "pre" not in "".join(m for m in members(tree) if "pre_visit" in m)


def test_full_post_run_without_a_pre_visit_record_leaves_the_harness_end_state(tree):
    tmp, _ = tree
    res, calls = run(tree, HPCS_ETC_CONF=str(tmp / "etc.conf"))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "systemctl enable" not in calls and "systemctl disable" not in calls
    assert "== end state: as the harness left it (no pre-visit record)" in res.stdout


def test_full_post_run_record_without_a_conf_keeps_the_conf(tree):
    tmp, _ = tree
    etc = _pre_visit(tree, unit="disable stop", conf=None)
    res, calls = run(tree, HPCS_ETC_CONF=str(etc))
    assert res.returncode == 0, res.stdout + res.stderr
    assert calls.splitlines()[-2:] == ["systemctl disable hpcperfstats",
                                       "systemctl stop hpcperfstats"], calls
    assert etc.read_text() == "campaign conf\n"
    assert "== end state: unit stop / disabled, conf kept (pre-visit record)" in res.stdout


def test_full_post_run_killed_mid_step_still_restores_the_pre_visit_state(tree):
    # Overhead law 9: restore on every exit path once the post-run has started changing things.
    tmp, _ = tree
    etc = _pre_visit(tree)
    res, calls = run(tree, HPCS_ETC_CONF=str(etc), KILL_POST="1")
    assert res.returncode == 143, res.stdout + res.stderr
    assert calls.splitlines()[-2:] == ["systemctl enable hpcperfstats",
                                       "systemctl restart hpcperfstats"], calls
    assert etc.read_text() == PRE_CONF


def test_full_post_run_refusing_a_running_harness_keeps_the_record(tree):
    tmp, _ = tree
    etc = _pre_visit(tree)
    res, calls = run(tree, HPCS_ETC_CONF=str(etc), PGREP_RC="0")
    assert res.returncode == 1
    assert calls == ""
    assert (tmp / "hps_campaign" / "pre_visit_unit").exists()
    assert etc.read_text() == "campaign conf\n"


def test_verify_only_post_run_leaves_the_restore_to_the_node_runner(vtree):
    tmp, _ = vtree
    etc = _pre_visit(vtree)
    res, calls = run(vtree, flags=("--verify-only",), HPCS_ETC_CONF=str(etc))
    assert res.returncode == 0, res.stdout + res.stderr
    assert calls == "", calls
    assert (tmp / "hps_campaign" / "pre_visit_unit").exists()

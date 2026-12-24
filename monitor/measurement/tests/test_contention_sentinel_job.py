"""measurement/bin/contention_sentinel_job.sh: the Slurm job behind the PMU_CONTENDED sentinel check.

User decision 2026-12-23: after an LS6 x86 verify-only visit leaves the release RPM running with
effective cpu_counter_mode reduced, a job runs as the operator's own user on that node: an
all-CPU load (phase A), the load plus a foreign perf stat holder (phase B, the window in which the
daemon's FLOP keys publish -13 PMU_CONTENDED), then the load alone (phase C). The daemon must cover
the whole job. These tests drive the script with stub rpm / systemctl / journalctl / perf / sleep
commands, a stub canary_gemm_load.sh and fake paranoid and conf files.
"""

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

MON = Path(__file__).resolve().parents[2]
SCRIPT = MON / "measurement" / "bin" / "contention_sentinel_job.sh"
NVRA = "hpcperfstatsd-3.1-5.v315.el8.x86_64"
BANNER = ("x86_core_perf: cpu_counter_mode={} (requested auto, interval 4 ms, default 4 ms), "
          "8 general slots needed, 6 counters, nmi_watchdog=0: rotated 2")
HELD_CSV = ("# started on Wed Dec 23 10:05:00 2026\n\n"
            "1234567,,branches:u,300000000,50.00,,\n"
            "2345,,branch-misses:u,300000000,49.50,,\n"
            "<not supported>,,iTLB-loads:u,0,100.00,,\n")
# Short test cadence: the gate enters after 3 x 1 s and clears after 5 s.
CONFIG = ("Config: server=site.example port=5672 sample_freq={}s send_freq=4.0s buffer=5760 "
          "(48.00h) enable_slow_tier=1 sample_freq_slow=600.0s cpu_counter_mode=auto "
          "pmu_contention={}/0.90/{}s; probe nvidia=no amd=no intel=no ib=yes opa=no")
TEST_CONFIG = CONFIG.format("1.0", 3, 5)
# Phases long enough for the packaged cadence the script assumes without a Config line.
PACKAGED_PHASES = ("--phase-b", "400", "--phase-c", "700")
FREE_CSV ="1234567,,branches:u,300000000,100.00,,\n2345,,branch-misses:u,300000000,100.00,,\n"

STUBS = {
    "rpm": ('echo "rpm $*" >>"$CALLS"; [ -n "${NO_PKG:-}" ] && '
            '{ echo "package hpcperfstatsd is not installed"; exit 1; }; echo "' + NVRA + '"'),
    # The second show (end of job) reports INV_END when set: a daemon restarted inside the job.
    "systemctl": ('echo "systemctl $*" >>"$CALLS"; n=$(cat "$HOME/shows" 2>/dev/null || echo 0); '
                  'n=$((n + 1)); echo "$n" >"$HOME/shows"; inv="${INV:-abc123}"; '
                  '[ "$n" -gt 1 ] && [ -n "${INV_END:-}" ] && inv="$INV_END"; '
                  'echo "ActiveState=${UNIT_STATE:-active}"; echo "InvocationID=$inv"; '
                  'echo "ActiveEnterTimestamp=Wed 2026-12-23 09:00:00 UTC"'),
    "journalctl": ('echo "journalctl $*" >>"$CALLS"; '
                   'if [ -n "${JOURNAL_DENIED:-}" ]; then echo "No journal files were opened" >&2; '
                   'else echo "$CONFIG"; echo "x86_core_perf: begin"; echo "$BANNER"; fi'),
    # Writes PERF_CSV to the -o file; exits PERF_RC.
    "perf": ('echo "perf $*" >>"$CALLS"; o=""; while [ $# -gt 0 ]; do '
             '[ "$1" = -o ] && o="$2"; shift; done; printf "%s" "$PERF_CSV" >"$o"; exit "${PERF_RC:-0}"'),
    "sleep": 'echo "sleep $*" >>"$CALLS"; [ -z "${REAL_SLEEP:-}" ] || exec /bin/sleep "$@"',
}

CANARY = ('#!/bin/bash\necho "canary $*" >>"$CALLS"\ncmd=$1; shift; pfx=""\n'
          'while [ $# -gt 0 ]; do [ "$1" = --prefix ] && pfx="$2"; shift; done\n'
          'case "$cmd" in\n'
          'install) [ -n "${GEMM_FAIL:-}" ] && { echo "dp build failed" >&2; exit 2; }; echo built;;\n'
          'start) mkdir -p "$pfx"; /bin/sleep 300 & echo $! >"$pfx/gemm_load.pid"; echo started;;\n'
          'stop) kill "$(cat "$pfx/gemm_load.pid")"; echo stopped;;\n'
          'esac\n')


def _exe(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body if body.startswith("#!") else "#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def node(tmp_path):
    """Stub commands, a fake monitor dir with a stub canary loader, paranoid and conf files."""
    for name, body in STUBS.items():
        _exe(tmp_path / "stubs" / name, body)
    mon = tmp_path / "mon"
    _exe(mon / "scripts" / "canary_gemm_load.sh", CANARY)
    (tmp_path / "paranoid").write_text("2\n")
    return tmp_path


def run(node, *args, **env):
    full = {"PATH": "{}:/usr/bin:/bin".format(node / "stubs"), "HOME": str(node),
            "CALLS": str(node / "calls"), "BANNER": BANNER.format("reduced"),
            "CONFIG": TEST_CONFIG, "PERF_CSV": HELD_CSV, "SLURM_JOB_ID": "4242",
            "HPCS_PARANOID_FILE": str(node / "paranoid"),
            "HPCPERFSTATS_CONF": str(node / "etc" / "hpcperfstats.conf")}
    full.update(env)
    full = {k: v for k, v in full.items() if v is not None}
    cmd = ["bash", str(SCRIPT), "--monitor-dir", str(node / "mon"), "--out", str(node / "out"),
           "--phase-a", "11", "--phase-b", "22", "--phase-c", "33"] + list(args)
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         universal_newlines=True, env=full, timeout=60, check=False)
    calls = node / "calls"
    return res, calls.read_text() if calls.exists() else ""


def summary(node):
    return dict(line.split("=", 1) for line in
                (node / "out" / "sentinel_summary.txt").read_text().splitlines() if "=" in line)


def conf(node, text):
    (node / "etc").mkdir(exist_ok=True)
    (node / "etc" / "hpcperfstats.conf").write_text(text)


@pytest.mark.parametrize("env, stop", [
    ({"NO_PKG": "1"}, "STOP: hpcperfstatsd is not installed"),
    ({"UNIT_STATE": "inactive"}, "STOP: hpcperfstats is inactive"),
    ({"BANNER": BANNER.format("full")}, "STOP: effective cpu_counter_mode is full"),
    ({"SLURM_JOB_ID": None}, "STOP: not inside a Slurm job"),
])
def test_refuses_before_any_load(node, env, stop):
    res, calls = run(node, **env)
    assert res.returncode == 2, res.stdout
    assert stop in res.stdout
    assert "canary" not in calls and "perf " not in calls


def test_journal_banner_is_the_mode_evidence(node):
    res, _ = run(node)
    assert res.returncode == 0, res.stdout
    assert summary(node)["mode"] == "reduced (journal: " + BANNER.format("reduced") + ")"


def test_unreadable_journal_falls_back_to_a_readable_conf_saying_reduced(node):
    conf(node, "server site.example\ncpu_counter_mode reduced\n")
    res, _ = run(node, *PACKAGED_PHASES, JOURNAL_DENIED="1")
    assert res.returncode == 0, res.stdout
    assert summary(node)["mode"].startswith("reduced (conf: cpu_counter_mode reduced; journal not")


@pytest.mark.parametrize("text", [None, "cpu_counter_mode auto\n", "server site.example\n"])
def test_conf_auto_or_unreadable_refuses_unless_assumed(node, text):
    if text is not None:
        conf(node, text)
    res, calls = run(node, *PACKAGED_PHASES, JOURNAL_DENIED="1")
    assert res.returncode == 2, res.stdout
    assert "STOP: cannot verify effective cpu_counter_mode reduced" in res.stdout
    assert "canary" not in calls
    res, _ = run(node, "--assume-reduced", *PACKAGED_PHASES, JOURNAL_DENIED="1")
    assert res.returncode == 0, res.stdout
    assert summary(node)["mode"].startswith("reduced (assumed: --assume-reduced;")


def test_conf_full_refuses_even_when_assumed(node):
    conf(node, "cpu_counter_mode full\n")
    res, _ = run(node, "--assume-reduced", *PACKAGED_PHASES, JOURNAL_DENIED="1")
    assert res.returncode == 2
    assert "STOP: effective cpu_counter_mode is full" in res.stdout


@pytest.mark.parametrize("args, stop", [
    (("--phase-b", "4"), "STOP: phase B 4 s is shorter than 5 s"),
    (("--phase-c", "6"), "STOP: phase C 6 s is shorter than 7 s"),
])
def test_phases_too_short_for_the_daemons_contention_cadence_refuse(node, args, stop):
    res, calls = run(node, *args)
    assert res.returncode == 2, res.stdout
    assert stop in res.stdout
    assert "canary" not in calls


def test_cadence_comes_from_the_config_line_and_sets_the_after_job_time(node):
    res, _ = run(node, "--phase-b", "5", "--phase-c", "7")
    assert res.returncode == 0, res.stdout
    s = summary(node)
    assert s["cadence"] == ("sample_freq 1 s, send_freq 4 s, pmu_contention 3/0.90/5s "
                            "(journal Config line)")
    assert re.match(r"^keep hpcperfstats running until \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ "
                    r"\(job end \+ send_freq \+ sample_freq\)$", s["after_job"])


def test_site_cadence_from_the_journal_can_demand_longer_phases(node):
    res, _ = run(node, CONFIG=CONFIG.format("600.0", 10, 600))
    assert res.returncode == 2
    assert "STOP: phase B 22 s is shorter than 7200 s" in res.stdout


def test_unreadable_journal_checks_the_packaged_cadence(node):
    conf(node, "cpu_counter_mode reduced\n")
    res, _ = run(node, JOURNAL_DENIED="1")
    assert res.returncode == 2
    assert "STOP: phase B 22 s is shorter than 360 s" in res.stdout
    res, _ = run(node, *PACKAGED_PHASES, JOURNAL_DENIED="1")
    assert res.returncode == 0, res.stdout
    assert summary(node)["cadence"].endswith("(packaged defaults: no journal Config line)")


def test_phases_run_in_order_with_their_durations(node):
    res, calls = run(node)
    assert res.returncode == 0, res.stdout
    seq = [ln for ln in calls.splitlines() if ln.startswith(("sleep ", "perf ", "canary start",
                                                             "canary stop"))]
    assert seq[0].startswith("canary start") and seq[-1].startswith("canary stop")
    assert seq[1] == "sleep 11"
    assert seq[2].startswith("perf stat") and seq[2].endswith("-- sleep 22")
    assert seq[3] == "sleep 33"
    s = summary(node)
    stamps = [s[k] for k in ("job_start_utc", "phase_a_start_utc", "phase_b_start_utc",
                             "phase_c_start_utc", "load_stop_utc", "job_end_utc")]
    assert all(re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", t) for t in stamps)
    assert stamps == sorted(stamps)
    assert "== phase A start" in res.stdout and "== phase C start" in res.stdout


def test_load_runs_on_every_cpu_by_default(node):
    _, calls = run(node)
    start = next(ln for ln in calls.splitlines() if ln.startswith("canary start"))
    assert "--threads {} ".format(len(os.sched_getaffinity(0))) in start + " "
    assert "--seconds 0" in start


@pytest.mark.parametrize("paranoid, mode, flag", [("2", "task", "-p"), ("1", "task", "-p"),
                                                  ("0", "system", "-a"), ("-1", "system", "-a")])
def test_holder_mode_follows_perf_event_paranoid(node, paranoid, mode, flag):
    (node / "paranoid").write_text(paranoid + "\n")
    res, calls = run(node)
    assert res.returncode == 0, res.stdout
    perf = next(ln for ln in calls.splitlines() if ln.startswith("perf stat"))
    assert " {} ".format(flag) in perf
    events = perf.split(" -e ")[1].split()[0].split(",")
    assert len(events) > 8
    assert all(e.endswith(":u") for e in events) == (mode == "task")
    if mode == "task":
        pid = (node / "out" / "gemm" / "gemm_load.pid").read_text().strip()
        assert " -p {} ".format(pid) in perf
    s = summary(node)
    assert s["holder"].startswith(mode)
    assert "kernel.perf_event_paranoid={}".format(paranoid) in s["holder"]


@pytest.mark.parametrize("paranoid, args", [("3", ()), ("1", ("--holder", "system")),
                                            ("", ())])
def test_holder_the_kernel_would_refuse_stops_before_any_load(node, paranoid, args):
    (node / "paranoid").write_text(paranoid)
    res, calls = run(node, *args)
    assert res.returncode == 2, res.stdout
    assert "STOP: holder" in res.stdout
    assert "canary" not in calls


def test_summary_is_printed_and_written(node):
    res, _ = run(node)
    s = summary(node)
    assert s["slurm_job_id"] == "4242"
    assert s["host"] == os.uname()[1].split(".")[0]
    assert s["package"] == NVRA
    assert s["daemon"] == "hpcperfstats invocation abc123 active since Wed 2026-12-23 09:00:00 UTC"
    assert s["daemon_covered"] == "yes"
    assert s["load"].startswith("gemm dp")
    assert s["holder_counters"] == "2 counted, 2 below 100% running (min 49.50%), 1 not counted"
    assert s["holder_held"] == "yes"
    assert s["verdict"] == "PASS"
    text = (node / "out" / "sentinel_summary.txt").read_text()
    assert text.strip() in res.stdout


def test_holder_that_never_multiplexed_fails_after_all_phases(node):
    res, calls = run(node, PERF_CSV=FREE_CSV)
    assert res.returncode == 1, res.stdout
    assert "sleep 33" in calls and "canary stop" in calls
    s = summary(node)
    assert s["holder_held"].startswith("no (")
    assert s["verdict"].startswith("FAIL")


def test_perf_error_fails(node):
    res, _ = run(node, PERF_RC="1", PERF_CSV="")
    assert res.returncode == 1
    assert "holder perf stat rc=1" in summary(node)["verdict"]


def test_daemon_restarted_inside_the_job_fails(node):
    res, _ = run(node, INV_END="def456")
    assert res.returncode == 1
    s = summary(node)
    assert s["daemon_covered"].startswith("no (")
    assert "daemon" in s["verdict"]


def test_gemm_build_failure_uses_the_busy_loop_and_says_so(node):
    res, calls = run(node, "--threads", "2", GEMM_FAIL="1")
    assert res.returncode == 0, res.stdout
    assert "canary start" not in calls
    assert summary(node)["load"].startswith("busy-loop threads=2 (gemm build failed")
    perf = next(ln for ln in calls.splitlines() if ln.startswith("perf stat"))
    assert re.search(r" -p \d+,\d+ ", perf)


def test_sigterm_inside_a_phase_stops_the_load(node):
    env = {"PATH": "{}:/usr/bin:/bin".format(node / "stubs"), "HOME": str(node),
           "CALLS": str(node / "calls"), "BANNER": BANNER.format("reduced"), "PERF_CSV": HELD_CSV,
           "CONFIG": TEST_CONFIG, "SLURM_JOB_ID": "4242",
           "HPCS_PARANOID_FILE": str(node / "paranoid"), "REAL_SLEEP": "1"}
    proc = subprocess.Popen(["bash", str(SCRIPT), "--monitor-dir", str(node / "mon"), "--out",
                             str(node / "out"), "--phase-a", "60"], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, universal_newlines=True, env=env)
    for line in proc.stdout:
        if line.startswith("== phase A start"):
            break
    pid = int((node / "out" / "gemm" / "gemm_load.pid").read_text())
    proc.terminate()
    assert proc.wait(timeout=20) == 143
    assert "canary stop" in (node / "calls").read_text()
    with pytest.raises(ProcessLookupError):
        for _ in range(50):
            os.kill(pid, 0)
            subprocess.run(["/bin/sleep", "0.1"], check=True)


def test_print_sbatch_covers_the_phases_plus_margin(node):
    res = subprocess.run(["bash", str(SCRIPT), "--print-sbatch", "-w", "c999-001",
                          "--phase-b", "300"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         universal_newlines=True, timeout=30, check=False)
    assert res.returncode == 0, res.stdout
    line = res.stdout.strip().splitlines()[-1]
    assert line.startswith("sbatch ")
    assert " -w c999-001 " in line and " -N 1 " in line and " --exclusive " in line
    assert " -t 00:40:00 " in line
    assert line.endswith("{} --monitor-dir {} --phase-a 600 --phase-b 300 --phase-c 900".format(
        SCRIPT, MON))


def test_print_sbatch_passes_the_job_options_on():
    res = subprocess.run(["bash", str(SCRIPT), "--print-sbatch", "-w", "n1", "-p", "normal",
                          "-A", "proj", "--holder", "task", "--assume-reduced", "--threads", "4",
                          "--holder-events", "branches,cache-misses"], stdout=subprocess.PIPE,
                         universal_newlines=True, timeout=30, check=True)
    line = res.stdout.strip()
    assert " -p normal -A proj -w n1 " in line
    assert line.endswith("--phase-c 900 --holder task --assume-reduced --threads 4 "
                         "--holder-events branches,cache-misses")


def test_print_sbatch_without_a_node_refuses():
    res = subprocess.run(["bash", str(SCRIPT), "--print-sbatch"], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)
    assert res.returncode == 2
    assert "needs -w NODE" in res.stdout


def test_script_is_executable_shellcheck_clean_and_parses():
    assert os.access(str(SCRIPT), os.X_OK)
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
    usage = subprocess.run(["bash", str(SCRIPT), "--help"], stdout=subprocess.PIPE,
                           universal_newlines=True, check=True).stdout
    assert usage.startswith("Slurm job") and usage.rstrip().endswith("inside the job).")
    if shutil.which("shellcheck"):
        subprocess.run(["shellcheck", str(SCRIPT)], check=True)

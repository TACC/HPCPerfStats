"""bin/counter_rotation_check.sh: picks the cpu_counter_mode fit / full event sets for the CPU
class, refuses to run beside the daemon (the counterfactual for the c573-002 counter rotation
numbers, 2026-11-24), and with --daemon-rows runs the daemon per mode, restoring the conf, the
mux interval and the unit state on every exit path."""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "counter_rotation_check.sh"

CPUINFO = {
    "milan": "vendor_id\t: AuthenticAMD\ncpu family\t: 25\nmodel\t\t: 1\n",
    "turin": "vendor_id\t: AuthenticAMD\ncpu family\t: 26\nmodel\t\t: 2\n",
    "skx": "vendor_id\t: GenuineIntel\ncpu family\t: 6\nmodel\t\t: 85\n",
    "grace": "processor\t: 0\nCPU implementer\t: 0x41\nCPU part\t: 0xd4f\n",
    "other": "vendor_id\t: HygonGenuine\ncpu family\t: 24\n",
}
STAT = "cpu  100 0 50 10000 0 7 3 0 0 0\nintr 123456 0 0\n"


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    mon = tmp_path / "monitor" / "measurement" / "bin"
    mon.mkdir(parents=True)
    (mon / SCRIPT.name).write_text(SCRIPT.read_text())
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    _exe(stubs / "hostname", "echo c492-081")
    _exe(stubs / "pgrep", 'case "$*" in *hpcperfstatsd*) [ -n "${DAEMON:-}" ];; *) exit 1;; esac')
    _exe(stubs / "sleep", "true")
    # perf stat -a -x, -e EVENTS -o FILE -- ...: record the events, write one CSV row each.
    _exe(stubs / "perf", 'ev=""; out=""; while [ $# -gt 0 ]; do case "$1" in -e) ev="$2"; shift 2;; '
         '-o) out="$2"; shift 2;; --) break;; *) shift;; esac; done; echo "$ev" >> "$PERF_LOG"; '
         'IFS=, read -r -a a <<<"$ev"; for e in "${a[@]}"; do echo "100,,$e,1000,50.00,," >> "$out"; '
         'done')
    # systemctl: log every call; is-active from UNIT_ACTIVE; restart fails when RESTART_FAIL is
    # set, and snapshots the conf and mux the daemon would see.
    _exe(stubs / "systemctl", 'echo "$*" >> "$SYSTEMCTL_LOG"; case "$1" in '
         'is-active) echo "${UNIT_ACTIVE:-inactive}"; [ "${UNIT_ACTIVE:-}" = active ];; '
         'restart) [ -z "${RESTART_FAIL:-}" ] || exit 1; '
         '{ grep cpu_counter_mode "$HPCS_DAEMON_CONF"; cat "$HPCS_MUX"; } | tr "\\n" " " '
         '>> "$SYSTEMCTL_LOG"; echo >> "$SYSTEMCTL_LOG";; esac; exit 0')
    _exe(stubs / "journalctl", "echo 'x86_core_perf: cpu_counter_mode=fit (requested fit, interval 1 ms, "
         "default 1 ms), 6 general slots needed, 8 counters, nmi_watchdog=1: fits'")
    _exe(stubs / "bpftool", 'echo "pid 1  fd 3: prog_id 7  tracepoint  sched_switch"')
    (tmp_path / "stat").write_text(STAT)
    (tmp_path / "hpcperfstats.conf").write_text("server h\ncpu_counter_mode auto\nsample_freq 30\n")
    (tmp_path / "mux").write_text("1\n")
    return tmp_path


def _run(tree: Path, cpu: str, *args: str, **env: str) -> subprocess.CompletedProcess:
    (tree / "cpuinfo").write_text(CPUINFO[cpu])
    full = {"PATH": f"{tree / 'stubs'}:/usr/bin:/bin", "HPCS_CPUINFO": str(tree / "cpuinfo"),
            "HPCS_PROC_STAT": str(tree / "stat"), "HPCS_CHECK_SECONDS": "1",
            "PERF_LOG": str(tree / "perf.log"), "SYSTEMCTL_LOG": str(tree / "systemctl.log"),
            "HPCS_DAEMON_CONF": str(tree / "hpcperfstats.conf"), "HPCS_MUX": str(tree / "mux"),
            "HPCS_DAEMON_SETTLE": "0", **env}
    return subprocess.run(["bash", str(tree / "monitor" / "measurement" / "bin" / SCRIPT.name), *args],
                          capture_output=True, text=True, env=full, timeout=60, check=False)


INTEL_FIT = "instructions,cycles,ref-cycles,r03c7,r04c7,r18c7,r60c7,r80c7"
INTEL_FULL = "instructions,cycles,ref-cycles,r01c7,r02c7,r04c7,r08c7,r10c7,r20c7,r40c7,r80c7"


@pytest.mark.parametrize("cpu, rows, fit, second", [
    ("milan", ("fit", "full"), "cycles,instructions,rff03", "cycles,instructions,rff03"),
    ("turin", ("fit", "full"), "cycles,instructions,r0f03", "cycles,instructions,r0f03,raf03,r8f03"),
    ("skx", ("fit", "full"), INTEL_FIT, INTEL_FULL),
    ("grace", ("fit", "monitor"), "cycles,r08,r801c,r8018,r8014,r80c1,r80c0",
     "cycles,r08,r801c,r8018,r8014,r80c1,r80c0,r80e3,r80e7"),
])
def test_event_sets_follow_the_cpu_class(tree: Path, cpu: str, rows: tuple, fit: str, second: str) -> None:
    res = _run(tree, cpu)
    assert res.returncode == 0, res.stdout + res.stderr
    assert (tree / "perf.log").read_text().splitlines() == [fit, second]
    for label in ("none",) + rows:
        assert f"\n{label} " in "\n" + res.stdout
    assert "nmi_watchdog=" in res.stdout and "perf_event_mux_interval_ms=1" in res.stdout
    assert "possible counter holders" in res.stdout
    assert "eBPF perf attachments" in res.stdout and "prog_id 7" in res.stdout
    saved = list((tree / "monitor" / "measurement" / "results").glob("counter_rotation_*.txt"))
    assert len(saved) == 1 and f"{rows[1]} " in saved[0].read_text()
    # each run lists only its own events (the output file is emptied before every perf run)
    block = res.stdout.split(f"\n{rows[1]} ")[1]
    assert block.count("running") == len(second.split(","))
    assert not (tree / "systemctl.log").exists() or "restart" not in (tree / "systemctl.log").read_text()


def test_out_dir_takes_the_report(tree: Path) -> None:
    res = _run(tree, "skx", "--out", str(tree / "elsewhere"))
    assert res.returncode == 0, res.stdout + res.stderr
    assert len(list((tree / "elsewhere").glob("counter_rotation_c492-081_*.txt"))) == 1
    assert not (tree / "monitor" / "measurement" / "results").exists()


def test_daemon_rows_run_each_mode_and_restore(tree: Path) -> None:
    conf = (tree / "hpcperfstats.conf").read_text()
    res = _run(tree, "skx", "--daemon-rows", HPCS_RAISED_MUX_MS="10")
    assert res.returncode == 0, res.stdout + res.stderr
    for label in ("daemon-fit", "daemon-full", "daemon-auto"):
        assert f"\n{label} " in "\n" + res.stdout, res.stdout
    assert "daemon-fit log: x86_core_perf: cpu_counter_mode=fit (requested fit" in res.stdout
    calls = (tree / "systemctl.log").read_text().splitlines()
    # the daemon saw one mode line per row, auto with the raised mux interval
    assert [c for c in calls if c.startswith("cpu_counter_mode")] == [
        "cpu_counter_mode fit 1 ", "cpu_counter_mode full 1 ", "cpu_counter_mode auto 10 "]
    assert calls[-1] == "stop hpcperfstats"  # it was inactive before
    assert (tree / "hpcperfstats.conf").read_text() == conf
    assert (tree / "mux").read_text().strip() == "1"


def test_daemon_rows_restore_after_a_failed_restart(tree: Path) -> None:
    conf = (tree / "hpcperfstats.conf").read_text()
    res = _run(tree, "milan", "--daemon-rows", RESTART_FAIL="1", UNIT_ACTIVE="active")
    assert res.returncode != 0
    assert "daemon-fit FAIL: systemctl restart" in res.stdout
    assert (tree / "hpcperfstats.conf").read_text() == conf
    assert (tree / "mux").read_text().strip() == "1"
    assert (tree / "systemctl.log").read_text().splitlines()[-1] == "restart hpcperfstats"


def test_daemon_rows_restore_on_sigterm(tree: Path) -> None:
    conf = (tree / "hpcperfstats.conf").read_text()
    # the daemon "settle" sleep kills the script, as an operator's Ctrl-C or a job kill would
    _exe(tree / "stubs" / "sleep", 'if [ "$1" = 7 ]; then kill -TERM "$PPID"; fi; true')
    res = _run(tree, "skx", "--daemon-rows", HPCS_DAEMON_SETTLE="7")
    assert res.returncode == 143, res.stdout + res.stderr
    assert "daemon-full" not in res.stdout
    assert (tree / "hpcperfstats.conf").read_text() == conf
    assert (tree / "systemctl.log").read_text().splitlines()[-1] == "stop hpcperfstats"


def test_daemon_rows_need_x86(tree: Path) -> None:
    res = _run(tree, "grace", "--daemon-rows")
    assert res.returncode == 1 and "--daemon-rows needs an x86 CPU" in res.stdout
    assert not (tree / "perf.log").exists()


def test_unknown_option_exits_2(tree: Path) -> None:
    res = _run(tree, "skx", "--bogus")
    assert res.returncode == 2 and "unknown option" in res.stdout


def test_refuses_while_the_daemon_runs(tree: Path) -> None:
    res = _run(tree, "milan", DAEMON="1")
    assert res.returncode == 1 and "STOP: hpcperfstatsd" in res.stdout
    assert not (tree / "perf.log").exists()


def test_unknown_cpu_class_stops(tree: Path) -> None:
    res = _run(tree, "other")
    assert res.returncode == 1 and "STOP: no event sets" in res.stdout


def test_script_is_executable_and_parses() -> None:
    assert SCRIPT.stat().st_mode & stat.S_IXUSR
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

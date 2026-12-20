"""bin/counter_rotation_check.sh: picks the cpu_counter_mode reduced / full event sets for the CPU
class (Grace: the 7-event fit7 row, the daemon's reduced set and the monitor's set), reads the mux
interval of the CPU's own core PMU (x86 cpu, Grace armv8_pmuv3_*), refuses to run beside the
daemon (the counterfactual for the c573-002 counter rotation numbers, 2026-11-24), and with
--daemon-rows runs the daemon per mode on both arches, restoring the conf, the mux interval and
the unit state on every exit path."""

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
         '{ grep cpu_counter_mode "$HPCS_DAEMON_CONF"; cat "$HPCS_PMU_DEVICES"/*/perf_event_mux_interval_ms; } '
         '| tr "\\n" " " '
         '>> "$SYSTEMCTL_LOG"; echo >> "$SYSTEMCTL_LOG";; esac; exit 0')
    _exe(stubs / "journalctl", "echo 'x86_core_perf: cpu_counter_mode=reduced (requested reduced, "
         "interval 1 ms, default 1 ms), 6 general slots needed, 8 counters, nmi_watchdog=1: fits'")
    _exe(stubs / "bpftool", 'echo "pid 1  fd 3: prog_id 7  tracepoint  sched_switch"')
    (tmp_path / "stat").write_text(STAT)
    (tmp_path / "hpcperfstats.conf").write_text("server h\ncpu_counter_mode auto\nsample_freq 30\n")
    return tmp_path


def _mux(tree: Path, cpu: str) -> Path:
    """The fake perf_event_mux_interval_ms of the CPU's core PMU (Grace: armv8_pmuv3_0)."""
    return tree / "devices" / ("armv8_pmuv3_0" if cpu == "grace" else "cpu") / "perf_event_mux_interval_ms"


def _run(tree: Path, cpu: str, *args: str, **env: str) -> subprocess.CompletedProcess:
    (tree / "cpuinfo").write_text(CPUINFO[cpu])
    _mux(tree, cpu).parent.mkdir(parents=True, exist_ok=True)
    if not _mux(tree, cpu).exists():
        _mux(tree, cpu).write_text("1\n")
    full = {"PATH": f"{tree / 'stubs'}:/usr/bin:/bin", "HPCS_CPUINFO": str(tree / "cpuinfo"),
            "HPCS_PROC_STAT": str(tree / "stat"), "HPCS_CHECK_SECONDS": "1",
            "PERF_LOG": str(tree / "perf.log"), "SYSTEMCTL_LOG": str(tree / "systemctl.log"),
            "HPCS_DAEMON_CONF": str(tree / "hpcperfstats.conf"), "HPCS_PMU_DEVICES": str(tree / "devices"),
            "HPCS_DAEMON_SETTLE": "0", **env}
    return subprocess.run(["bash", str(tree / "monitor" / "measurement" / "bin" / SCRIPT.name), *args],
                          capture_output=True, text=True, env=full, timeout=60, check=False)


# Every event the daemon opens in the mode (x86_core_perf.c resolve: keyed events plus the mode's
# FLOP-total members; arm_core_perf.c opens its whole set in both modes); the daemon self-rotates
# what does not fit, the perf stat row shows the kernel rotating the same set.
INTEL_FULL = "instructions,cycles,ref-cycles,r01c7,r02c7,r04c7,r08c7,r10c7,r20c7,r40c7,r80c7"
INTEL_REDUCED = INTEL_FULL + ",r03c7,r18c7,r60c7"
MILAN = "cycles,instructions,r00c0,rff03"
TURIN = "cycles,instructions,r00c0,r0f03,raf03,r8f03"


GRACE_FIT7 = "cycles,r08,r801c,r8018,r8014,r80c1,r80c0"
GRACE_MONITOR = GRACE_FIT7 + ",r80e3,r80e7"


@pytest.mark.parametrize("cpu, rows, sets", [
    ("milan", ("reduced", "full"), (MILAN, MILAN)),
    ("turin", ("reduced", "full"), (TURIN, TURIN)),
    ("skx", ("reduced", "full"), (INTEL_REDUCED, INTEL_FULL)),
    ("grace", ("fit7", "reduced", "monitor"), (GRACE_FIT7, GRACE_MONITOR, GRACE_MONITOR)),
])
def test_event_sets_follow_the_cpu_class(tree: Path, cpu: str, rows: tuple, sets: tuple) -> None:
    res = _run(tree, cpu)
    assert res.returncode == 0, res.stdout + res.stderr
    assert (tree / "perf.log").read_text().splitlines() == list(sets)
    for label in ("none",) + rows:
        assert f"\n{label} " in "\n" + res.stdout
    # the mux interval comes from the CPU's own core PMU (armv8_pmuv3_0 on Grace)
    assert "nmi_watchdog=" in res.stdout and "perf_event_mux_interval_ms=1" in res.stdout
    assert "possible counter holders" in res.stdout
    assert "eBPF perf attachments" in res.stdout and "prog_id 7" in res.stdout
    saved = list((tree / "monitor" / "measurement" / "results").glob("counter_rotation_*.txt"))
    assert len(saved) == 1 and f"{rows[-1]} " in saved[0].read_text()
    # each run lists only its own events (the output file is emptied before every perf run)
    for label, events in zip(rows, sets):
        after = res.stdout.split(f"\n{label} ")[1].split("\n")[1:]
        running = [ln for ln in after[:len(events.split(",")) + 1] if ln.startswith(" ")]
        assert len(running) == len(events.split(",")), (label, running)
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
    for label in ("daemon-reduced", "daemon-full", "daemon-auto"):
        assert f"\n{label} " in "\n" + res.stdout, res.stdout
    assert "daemon-reduced log: x86_core_perf: cpu_counter_mode=reduced (requested reduced" in res.stdout
    calls = (tree / "systemctl.log").read_text().splitlines()
    # the daemon saw one mode line per row, auto with the raised mux interval
    assert [c for c in calls if c.startswith("cpu_counter_mode")] == [
        "cpu_counter_mode reduced 1 ", "cpu_counter_mode full 1 ", "cpu_counter_mode auto 10 "]
    assert calls[-1] == "stop hpcperfstats"  # it was inactive before
    assert (tree / "hpcperfstats.conf").read_text() == conf
    assert _mux(tree, "skx").read_text().strip() == "1"


def test_daemon_rows_print_the_core_and_uncore_rotation_verdicts(tree: Path) -> None:
    """Each daemon row prints the core verdict line and every AMD uncore begin line, so the
    report records the rotation group counts the daemon chose."""
    _exe(tree / "stubs" / "journalctl", "printf '%s\\n' 'x86_core_perf: cpu_counter_mode=reduced "
         "(requested reduced, interval 1 ms, default 1 ms), 5 general slots needed, 5 counters, "
         "nmi_watchdog=1: fits' 'amd_x86_uncore_df_milan: 8 row(s), 8 counter fd(s) open via direct "
         "perf; amd_df 8 events per CPU, 4 counters, mode reduced: rotated 2' 'other line'")
    res = _run(tree, "milan", "--daemon-rows")
    assert res.returncode == 0, res.stdout + res.stderr
    for mode in ("reduced", "full", "auto"):
        assert (f"daemon-{mode} uncore: amd_x86_uncore_df_milan: 8 row(s), 8 counter fd(s) open via "
                "direct perf; amd_df 8 events per CPU, 4 counters, mode reduced: rotated 2") in res.stdout
    assert "uncore: other line" not in res.stdout


def test_daemon_rows_restore_after_a_failed_restart(tree: Path) -> None:
    conf = (tree / "hpcperfstats.conf").read_text()
    res = _run(tree, "milan", "--daemon-rows", RESTART_FAIL="1", UNIT_ACTIVE="active")
    assert res.returncode != 0
    assert "daemon-reduced FAIL: systemctl restart" in res.stdout
    assert (tree / "hpcperfstats.conf").read_text() == conf
    assert _mux(tree, "milan").read_text().strip() == "1"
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


def test_daemon_rows_on_grace_raise_the_armv8_pmu_interval_and_restore(tree: Path) -> None:
    conf = (tree / "hpcperfstats.conf").read_text()
    _exe(tree / "stubs" / "journalctl", "echo 'arm_core_perf: cpu_counter_mode=reduced (requested "
         "reduced, interval 1 ms, default 1 ms), 3 general events (3 always on, 0 rotated), "
         "6 counters: fits'")
    res = _run(tree, "grace", "--daemon-rows", HPCS_RAISED_MUX_MS="10", UNIT_ACTIVE="active")
    assert res.returncode == 0, res.stdout + res.stderr
    for label in ("daemon-reduced", "daemon-full", "daemon-auto"):
        assert f"\n{label} " in "\n" + res.stdout, res.stdout
    assert "daemon-reduced log: arm_core_perf: cpu_counter_mode=reduced" in res.stdout
    calls = (tree / "systemctl.log").read_text().splitlines()
    # the last restart is the restore: the original conf line and interval are back first
    assert [c for c in calls if c.startswith("cpu_counter_mode")] == [
        "cpu_counter_mode reduced 1 ", "cpu_counter_mode full 1 ", "cpu_counter_mode auto 10 ",
        "cpu_counter_mode auto 1 "]
    assert calls[-2] == "restart hpcperfstats"  # it was active before
    assert (tree / "hpcperfstats.conf").read_text() == conf
    assert _mux(tree, "grace").read_text().strip() == "1"


def test_daemon_rows_on_grace_restore_after_a_failed_restart(tree: Path) -> None:
    conf = (tree / "hpcperfstats.conf").read_text()
    res = _run(tree, "grace", "--daemon-rows", RESTART_FAIL="1")
    assert res.returncode != 0
    assert "daemon-reduced FAIL: systemctl restart" in res.stdout
    assert (tree / "hpcperfstats.conf").read_text() == conf
    assert _mux(tree, "grace").read_text().strip() == "1"
    assert (tree / "systemctl.log").read_text().splitlines()[-1] == "stop hpcperfstats"


CORE = ("x86_core_perf: cpu_counter_mode={eff} (requested {req}, interval {iv} ms, default 4 ms), "
        "{need} general slots needed, 8 counters, nmi_watchdog=1: {verdict}")
DF = "amd_x86_uncore_df_milan: 8 row(s), 8 counter fd(s) open via direct perf; {note}"


def _journal_per_mode(tree: Path, lines: dict) -> None:
    """journalctl prints the lines of the mode the conf holds (the daemon row being measured)."""
    jdir = tree / "journal"
    jdir.mkdir(exist_ok=True)
    for mode, text in lines.items():
        (jdir / mode).write_text("\n".join(text) + "\n")
    _exe(tree / "stubs" / "journalctl", 'cat "' + str(jdir) + '/$(awk \'$1 == "cpu_counter_mode" '
         '{print $2}\' "$HPCS_DAEMON_CONF")"')


def _core(mode: str, verdict: str, iv: int = 4, eff: str = "", need: int = 6) -> str:
    return CORE.format(eff=eff or mode, req=mode, iv=iv, need=need, verdict=verdict)


def test_daemon_row_verdicts_pass_when_they_match_the_rotation_table(tree: Path) -> None:
    """Self-rotated reduced and full at the default interval, auto at the raised interval opened
    for the kernel; Milan's DF rotates in reduced and opens where the site raised amd_df."""
    _journal_per_mode(tree, {
        "reduced": [_core("reduced", "rotated 2"),
                    DF.format(note="amd_df 8 events per CPU, 4 counters, mode reduced: rotated 2")],
        "full": [_core("full", "rotated 3"),
                 DF.format(note="amd_df 8 events per CPU, 4 counters, mode full, amd_df interval "
                                "4 ms, default 4 ms: rotated 2")],
        "auto": [_core("auto", "opened", iv=10, eff="full"),
                 DF.format(note="amd_df 8 events per CPU, 4 counters, mode auto, amd_df interval "
                                "10 ms, default 4 ms: opened")],
    })
    res = _run(tree, "milan", "--daemon-rows", HPCS_RAISED_MUX_MS="10")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "daemon-reduced verdict: core rotated 2 OK (expect fits or rotated G)" in res.stdout
    assert "daemon-full verdict: core rotated 3 OK (expect fits or rotated G)" in res.stdout
    assert "daemon-auto verdict: core opened OK (expect fits or opened)" in res.stdout
    assert "daemon-auto verdict: amd_df opened OK (expect opened)" in res.stdout
    assert "daemon-full verdict: amd_df rotated 2 OK (expect rotated G)" in res.stdout
    assert "daemon rows verdict: OK" in res.stdout


@pytest.mark.parametrize("mode, line, why", [
    ("auto", _core("auto", "rotated 2", iv=10, eff="full"), "core rotated 2 MISMATCH (expect fits or opened)"),
    ("reduced", _core("reduced", "opened"), "core opened MISMATCH (expect fits or rotated G)"),
    ("full", _core("full", "opened"), "core opened MISMATCH (expect fits or rotated G)"),
    ("full", _core("full", "rotated 1"), "core rotated 1 MISMATCH (expect fits or rotated G)"),
    ("reduced", _core("reduced", "fits", need=9).replace("8 counters", "4 counters"),
     "core fits MISMATCH (expect rotated G)"),
    ("auto", DF.format(note="amd_df 8 events per CPU, 4 counters, mode auto, amd_df interval 10 ms, "
                            "default 4 ms: rotated 2"), "amd_df rotated 2 MISMATCH (expect opened)"),
    ("reduced", DF.format(note="amd_umc<N> 8 events per CPU, 4 counters: fits"),
     "amd_umc<N> fits MISMATCH (expect rotated G)"),
])
def test_daemon_row_verdict_mismatch_fails(tree: Path, mode: str, line: str, why: str) -> None:
    good = {"reduced": [_core("reduced", "rotated 2")], "full": [_core("full", "rotated 2")],
            "auto": [_core("auto", "opened", iv=10, eff="full")]}
    good[mode] = good[mode] + [line] if "events per CPU" in line else [line]
    _journal_per_mode(tree, good)
    res = _run(tree, "milan", "--daemon-rows", HPCS_RAISED_MUX_MS="10")
    assert res.returncode == 1, res.stdout + res.stderr
    assert f"daemon-{mode} verdict: {why}" in res.stdout
    assert "daemon rows verdict: MISMATCH (1)" in res.stdout
    assert (tree / "hpcperfstats.conf").read_text().count("cpu_counter_mode auto") == 1


def test_daemon_row_without_a_core_verdict_line_fails(tree: Path) -> None:
    _journal_per_mode(tree, {"reduced": ["nothing here"], "full": [_core("full", "rotated 2")],
                             "auto": [_core("auto", "opened", iv=10, eff="full")]})
    res = _run(tree, "skx", "--daemon-rows", HPCS_RAISED_MUX_MS="10")
    assert res.returncode == 1
    assert "daemon-reduced verdict: core missing MISMATCH (no cpu_counter_mode line)" in res.stdout


def test_grace_daemon_row_verdicts_read_the_arm_line(tree: Path) -> None:
    arm = ("arm_core_perf: cpu_counter_mode={m} (requested {m}, interval {iv} ms, default 4 ms), "
           "9 general events ({on} always on, {rot} rotated), 6 counters: {v}")
    _journal_per_mode(tree, {
        "reduced": [arm.format(m="reduced", iv=4, on=3, rot=0, v="fits")],
        "full": [arm.format(m="full", iv=4, on=3, rot=6, v="rotated 2")],
        "auto": [arm.format(m="auto", iv=10, on=9, rot=0, v="opened")],
    })
    res = _run(tree, "grace", "--daemon-rows", HPCS_RAISED_MUX_MS="10")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "daemon-reduced verdict: core fits OK" in res.stdout
    assert "daemon-full verdict: core rotated 2 OK" in res.stdout
    assert "daemon-auto verdict: core opened OK" in res.stdout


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

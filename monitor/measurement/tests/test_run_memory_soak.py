"""bin/run_memory_soak.sh: --help, argument checks, the pass/fail evaluator over synthetic
samples.tsv logs, and one short run with stub systemd-run and daemon."""

from __future__ import annotations

import os
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "run_memory_soak.sh"
HEADER = "# epoch rss_anon_kib memory_current_bytes events_high events_max oom_kill spool_files spool_bytes"
START = 1_800_000_000
MIB = 1024 * 1024


def _run(*args: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True,
                          timeout=60, **kw)


def _write_run(d: Path, rows: list[tuple], meta: dict[str, str] | None = None,
               noise: bool = True) -> Path:
    """rows: (offset_s, rss_kib, mem_current, high, max[, shm_rows, shm_sentinel_rows,
    shm_codes]). Non-numeric lines are interleaved."""
    d.mkdir(parents=True, exist_ok=True)
    lines = [HEADER]
    if noise:
        lines.append("nohup: ignoring input")
    for i, (off, rss, mc, high, mx, *shm) in enumerate(rows):
        lines.append(" ".join(str(x) for x in (START + off, rss, mc, high, mx, 0, i, i * 65536,
                                               *shm)))
        if noise and i == len(rows) // 2:
            lines.append("# 1800003600 logger note 99999999")
    (d / "samples.tsv").write_text("\n".join(lines) + "\n")
    m = {"start_epoch": str(START), "rss_max_kib": "8192", "cap_applied": "yes",
         "end_reason": "completed"}
    m.update(meta or {})
    (d / "run.meta").write_text("".join(f"{k}={v}\n" for k, v in m.items() if v is not None))
    return d


def _flat(hours: float = 2.0, step: int = 10, rss: int = 4000, mc: int = 6 * MIB,
          high: int = 0, mx: int = 0) -> list[tuple]:
    return [(t, rss, mc, high, mx) for t in range(0, int(hours * 3600) + 1, step)]


def _verdict(d: Path) -> list[str]:
    return (d / "verdict.txt").read_text().splitlines()


def _line(d: Path, name: str) -> str:
    return next(x for x in _verdict(d) if x.startswith(name + " "))


def test_help_names_cap_and_criteria():
    r = _run("--help")
    assert r.returncode == 0
    for s in ("MemoryAccounting=yes", "MemoryHigh=256M", "MemoryMax=512M", "SOAK_PASS",
              "SOAK_FAIL", "--evaluate", "--dd-load", "--rss-max-kib", "Broker return",
              "--mem-current-max-mib", "--conf-line", "--sighup-every", "--shm-type",
              "sighups_sent", "shm_recovered", "shm_fault_fired", "dcgm_v2_starts",
              "dcgm_attach_failures", "A100", "--shm-type nvidia_gpu",
              "debug_fault_inject dcgm_fetch@60+30"):
        assert s in r.stdout


def test_help_broker_return_says_the_spool_drains_first():
    # Spool-first (monitor 3.1-5): ring_buffer_resend_limited sends the disk spool before the RAM
    # ring, and the cursor is unlinked once the spool is empty.
    out = " ".join(_run("--help").stdout.split())
    assert "the spool drains first, oldest segment first" in out
    assert "then the RAM window" in out
    assert "spool_drain_check.sh" in out
    assert "RAM window is sent first" not in out
    assert "only spool.cursor" not in out


_RUN = ("--binary", "/bin/true", "--rss-max-kib", "1")


@pytest.mark.parametrize("args, msg", [
    ((), "--binary is required"),
    (("--binary", "/bin/true"), "--rss-max-kib is required"),
    (_RUN + ("--duration", "5x"), "bad --duration"),
    (_RUN + ("--interval", "0"), "--interval must be"),
    (("--out",), "--out needs a value"),
    (("--nope",), "unknown argument"),
    (_RUN + ("--mem-current-max-mib", "0"), "--mem-current-max-mib must be a positive integer"),
    (_RUN + ("--mem-current-max-mib", "6x"), "--mem-current-max-mib must be a positive integer"),
    (_RUN + ("--sighup-every", "0"), "--sighup-every must be a positive integer"),
    (_RUN + ("--sighup-every", "1m"), "--sighup-every must be a positive integer"),
    (_RUN + ("--shm-type", "nvidia gpu"), "--shm-type must be a type name"),
    (_RUN + ("--shm-type", "../x"), "--shm-type must be a type name"),
    (_RUN + ("--conf-line", "a\nb"), "--conf-line must be one line"),
    (_RUN + ("--conf-line",), "--conf-line needs a value"),
])
def test_usage_errors_exit_2(args, msg):
    r = _run(*args)
    assert r.returncode == 2
    assert msg in r.stderr


def test_evaluate_flat_run_passes(tmp_path):
    d = _write_run(tmp_path / "run", _flat())
    r = _run("--evaluate", str(d))
    assert r.returncode == 0, r.stdout
    v = _verdict(d)
    assert v[0] == "SOAK_PASS"
    assert not [x for x in v[1:] if x.endswith(" FAIL")]
    assert _line(d, "rss_anon_slope_mib_per_h").startswith("rss_anon_slope_mib_per_h 0.0000")
    # 721 numeric rows; the header, nohup and "#" lines are not samples.
    assert v[1].startswith("samples 721 after_baseline 661 ")


def test_baseline_excludes_warmup_growth(tmp_path):
    rows = [(t, 700 + t * 5 if t < 600 else 3700, 6 * MIB, 0, 0) for t in range(0, 7201, 10)]
    d = _write_run(tmp_path / "run", rows)
    assert _run("--evaluate", str(d)).returncode == 0
    assert _run("--evaluate", str(d), "--baseline", "0").returncode == 1
    assert _line(d, "rss_anon_slope_mib_per_h").endswith(" FAIL")


@pytest.mark.parametrize("name, rows, meta", [
    # 0.2 MiB/h of RssAnon growth after the baseline.
    ("rss_anon_slope_mib_per_h",
     [(t, 4000 + int(t / 3600 * 0.2 * 1024), 6 * MIB, 0, 0) for t in range(0, 7201, 10)], None),
    ("rss_anon_max_kib", _flat(rss=9000), None),
    ("memory_current_max_bytes", _flat(mc=64 * MIB), None),
    ("memory_events_high", _flat()[:-1] + [(7200, 4000, 6 * MIB, 1, 0)], None),
    ("memory_events_max", _flat()[:-1] + [(7200, 4000, 6 * MIB, 0, 2)], None),
    ("daemon_end", _flat(), {"end_reason": "daemon_exited"}),
    ("memory_cap_applied", _flat(), {"cap_applied": "no"}),
    ("rss_anon_slope_mib_per_h", _flat(hours=0.15), None),
])
def test_evaluate_each_criterion_fails(tmp_path, name, rows, meta):
    d = _write_run(tmp_path / "run", rows, meta)
    r = _run("--evaluate", str(d))
    assert r.returncode == 1
    assert _verdict(d)[0] == "SOAK_FAIL"
    assert _line(d, name).endswith(" FAIL")


def test_cgroup_v1_columns(tmp_path):
    rows = [(t, 4000, 6 * MIB, "NA", 0) for t in range(0, 7201, 10)]
    d = _write_run(tmp_path / "v1", rows)
    assert _run("--evaluate", str(d)).returncode == 0
    assert "memory_events_high n/a (no memory.events, cgroup v1)" in _verdict(d)

    rows = [(t, 4000, "NA", "NA", "NA") for t in range(0, 7201, 10)]
    d = _write_run(tmp_path / "none", rows)
    assert _run("--evaluate", str(d)).returncode == 1
    assert _line(d, "memory_current_max_bytes") == "memory_current_max_bytes NOT_MEASURED FAIL"


def test_rss_bound_from_cli_overrides_meta_and_is_required(tmp_path):
    d = _write_run(tmp_path / "run", _flat(rss=5000))
    assert _run("--evaluate", str(d), "--rss-max-kib", "4096").returncode == 1
    assert _line(d, "rss_anon_max_kib") == "rss_anon_max_kib 5000 (limit <= 4096) FAIL"
    d = _write_run(tmp_path / "nometa", _flat(), {"rss_max_kib": None})
    r = _run("--evaluate", str(d))
    assert r.returncode == 1 and "no RssAnon bound" in r.stderr


def test_mem_current_bound_default_cli_and_meta(tmp_path):
    rows = _flat(mc=100 * MIB)
    d = _write_run(tmp_path / "default", rows)
    assert _run("--evaluate", str(d)).returncode == 1
    assert _line(d, "memory_current_max_bytes") == \
        f"memory_current_max_bytes {100 * MIB} (limit < {64 * MIB}) FAIL"
    assert _run("--evaluate", str(d), "--mem-current-max-mib", "128").returncode == 0
    assert _line(d, "memory_current_max_bytes").endswith(f"(limit < {128 * MIB}) PASS")
    d = _write_run(tmp_path / "meta", rows, {"mem_current_max_mib": "128"})
    assert _run("--evaluate", str(d)).returncode == 0
    # The CLI bound wins over run.meta.
    assert _run("--evaluate", str(d), "--mem-current-max-mib", "96").returncode == 1


def test_sighups_sent_criterion(tmp_path):
    d = _write_run(tmp_path / "ok", _flat(), {"sighup_every_s": "40", "sighups_sent": "3"})
    assert _run("--evaluate", str(d)).returncode == 0
    assert _line(d, "sighups_sent") == "sighups_sent 3 (limit >= 1) PASS"
    d = _write_run(tmp_path / "none", _flat(), {"sighup_every_s": "40", "sighups_sent": "0"})
    assert _run("--evaluate", str(d)).returncode == 1
    assert _line(d, "sighups_sent") == "sighups_sent 0 (limit >= 1) FAIL"
    d = _write_run(tmp_path / "lost", _flat(), {"sighup_every_s": "40"})
    assert _run("--evaluate", str(d)).returncode == 1
    assert _line(d, "sighups_sent") == "sighups_sent NOT_MEASURED FAIL"
    # Without --sighup-every there is no reload criterion.
    d = _write_run(tmp_path / "off", _flat())
    assert _run("--evaluate", str(d)).returncode == 0
    assert not [x for x in _verdict(d) if x.startswith("sighups_sent")]


def _shm_rows(windows: set[int], last_rows: int = 2, last_sent: int = 0) -> list[tuple]:
    """Flat run with nvidia_gpu shm columns; intervals in WINDOWS show sentinel rows."""
    rows = []
    flat = _flat()
    for i, r in enumerate(flat):
        if i == len(flat) - 1:
            shm = (last_rows, last_sent, "-7" if last_sent else "-")
        elif i in windows:
            shm = (2, 2, "-3,-7")
        else:
            shm = (2, 0, "-")
        rows.append(r + shm)
    return rows


FAULT = {"shm_type": "nvidia_gpu", "fault_inject": "yes"}


def test_shm_fault_fired_and_recovered_passes(tmp_path):
    rows = _shm_rows({100, 101, 400})
    rows[200] = rows[200][:5] + (2, 1, "-9")
    d = _write_run(tmp_path / "run", rows, FAULT)
    r = _run("--evaluate", str(d))
    assert r.returncode == 0, r.stdout
    assert _line(d, "shm_recovered") == \
        "shm_recovered nvidia_gpu last interval rows 2 sentinel_rows 0 PASS"
    assert _line(d, "shm_fault_fired") == \
        "shm_fault_fired nvidia_gpu intervals_with_sentinel_rows 4 of 721 codes -3,-7,-9 " \
        "(limit >= 1) PASS"


@pytest.mark.parametrize("name, rows, meta", [
    ("shm_recovered", _shm_rows({100}, last_sent=1), FAULT),
    ("shm_recovered", _shm_rows({100}, last_rows=0), FAULT),
    ("shm_fault_fired", _shm_rows(set()), FAULT),
    ("shm_recovered", [r[:5] + ("NA", "NA", "NA") for r in _flat()], FAULT),
    # A run logged without --shm-type has no shm columns.
    ("shm_recovered", _flat(), FAULT),
])
def test_shm_criteria_fail(tmp_path, name, rows, meta):
    d = _write_run(tmp_path / "run", rows, meta)
    assert _run("--evaluate", str(d)).returncode == 1
    assert _line(d, name).endswith(" FAIL")


def test_shm_not_measured_and_no_fault_inject(tmp_path):
    d = _write_run(tmp_path / "na", [r[:5] + ("NA", "NA", "NA") for r in _flat()], FAULT)
    _run("--evaluate", str(d))
    assert _line(d, "shm_recovered") == \
        "shm_recovered nvidia_gpu NOT_MEASURED (no DEBUG /dev/shm fast mirror) FAIL"
    # Without debug_fault_inject the sentinel count is reported, not judged.
    d = _write_run(tmp_path / "nofault", _shm_rows({5}),
                   {"shm_type": "nvidia_gpu", "fault_inject": "no"})
    assert _run("--evaluate", str(d)).returncode == 0
    assert "shm_sentinel_intervals nvidia_gpu 1 of 721 codes -3,-7 (no fault injection)" \
        in _verdict(d)
    assert not [x for x in _verdict(d) if x.startswith("shm_fault_fired")]
    # --shm-type on the command line enables the criteria for a run logged with the columns.
    d = _write_run(tmp_path / "cli", _shm_rows(set(), last_sent=1))
    assert _run("--evaluate", str(d)).returncode == 0
    assert _run("--evaluate", str(d), "--shm-type", "nvidia_gpu").returncode == 1


V2 = "DCGM embedded engine started (v2, 12 unused modules denied)"
ATTACH = "ERROR: DCGM attach failed (embedded or 127.0.0.1 hostengine): Error\n"


def _with_log(d: Path, starts: int, failures: int = 0, other: str = "") -> Path:
    (d / "daemon.log").write_text(other + f"info: {V2}\n" * starts + ATTACH * failures)
    return d


def _clean_shm_run(d: Path, meta: dict[str, str] | None = None) -> Path:
    m = {"shm_type": "nvidia_gpu", "fault_inject": "no", "sighup_every_s": "40",
         "sighups_sent": "3"}
    m.update(meta or {})
    return _write_run(d, _shm_rows(set()), m)


def test_dcgm_log_criteria_pass(tmp_path):
    d = _with_log(_clean_shm_run(tmp_path / "run"), 1)
    assert _run("--evaluate", str(d)).returncode == 0
    assert _line(d, "dcgm_v2_starts") == "dcgm_v2_starts 1 (limit 1) PASS"
    assert _line(d, "dcgm_attach_failures") == "dcgm_attach_failures 0 (limit 0) PASS"


@pytest.mark.parametrize("starts, failures, name", [
    # Regression: a reload that restarts the embedded engine leaks ~200 KiB inside libdcgm.
    (4, 0, "dcgm_v2_starts"),
    (1, 1, "dcgm_attach_failures"),
    (0, 2, "dcgm_v2_starts"),
])
def test_dcgm_log_criteria_fail(tmp_path, starts, failures, name):
    d = _with_log(_clean_shm_run(tmp_path / "run"), starts, failures)
    assert _run("--evaluate", str(d)).returncode == 1
    assert _line(d, name).endswith(" FAIL")


def test_dcgm_log_na_without_dcgm_lines_or_log(tmp_path):
    d = _with_log(_clean_shm_run(tmp_path / "run"), 0, 0, other="Enabled types: cpu mem\n")
    assert _run("--evaluate", str(d)).returncode == 0
    assert "dcgm_v2_starts n/a (no DCGM start or attach lines in daemon.log)" in _verdict(d)
    assert not [x for x in _verdict(d) if x.startswith("dcgm_attach_failures")]
    d = _clean_shm_run(tmp_path / "nolog")
    assert _run("--evaluate", str(d)).returncode == 0
    assert not [x for x in _verdict(d) if x.startswith("dcgm_")]
    # Without --sighup-every the daemon's own start is the one.
    d = _with_log(_clean_shm_run(tmp_path / "noreload", {"sighup_every_s": None,
                                                         "sighups_sent": None}), 1)
    assert _run("--evaluate", str(d)).returncode == 0
    assert _line(d, "dcgm_v2_starts") == "dcgm_v2_starts 1 (limit 1) PASS"


def _exe(path: Path, body: str) -> Path:
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _refused_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_short_run_with_stub_scope(tmp_path):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    # systemd-run --scope execs the command in place; record the scope arguments.
    _exe(stubs / "systemd-run", 'echo "$*" > "$SCOPE_LOG"; while [ "$1" != -- ]; do shift; done; '
         'shift; exec "$@"')
    # Background jobs start with SIGINT ignored, which bash cannot trap; like hpcperfstatsd,
    # the stub installs a handler with sigaction.
    daemon = tmp_path / "hpcperfstatsd"
    daemon.write_text(f"#!{sys.executable}\nimport signal, sys, time\nprint(' '.join(sys.argv[1:]), "
                      "flush=True)\nsignal.signal(signal.SIGINT, lambda *_: sys.exit(0))\n"
                      "time.sleep(300)\n")
    daemon.chmod(0o755)
    out = tmp_path / "out"
    env = dict(os.environ, PATH=f"{stubs}:{os.environ['PATH']}",
               SCOPE_LOG=str(tmp_path / "scope.log"))
    port = _refused_port()
    r = _run("--binary", str(daemon), "--rss-max-kib", "65536", "--duration", "4s",
             "--interval", "1", "--baseline", "0", "--broker-port", str(port),
             "--out", str(out), env=env)
    scope = (tmp_path / "scope.log").read_text()
    for s in ("--scope", "MemoryAccounting=yes", "MemoryHigh=256M", "MemoryMax=512M"):
        assert s in scope
    assert ("--user" in scope) == (os.getuid() != 0)
    conf = (out / "soak.conf").read_text()
    assert f"port {port}\n" in conf and "sample_freq 2\n" in conf
    assert f"-c {out}/soak.conf -t {out}/dump" in (out / "daemon.log").read_text()
    meta = (out / "run.meta").read_text()
    assert "end_reason=completed" in meta
    samples = [x for x in (out / "samples.tsv").read_text().splitlines() if x[:1].isdigit()]
    assert len(samples) >= 2 and all(len(x.split()) == 8 for x in samples)
    # The stub runs in this test's own cgroup, so the cap is not applied and the run fails.
    assert "cap_applied=no" in meta
    assert r.returncode == 1 and _verdict(out)[0] == "SOAK_FAIL"
    assert not (out / ".stop").exists()


def test_open_broker_port_is_refused(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        r = _run("--binary", "/bin/true", "--rss-max-kib", "1", "--broker-port",
                 str(s.getsockname()[1]), "--out", str(tmp_path / "o"))
    assert r.returncode == 1 and "accepts connections" in r.stderr


STUB_DAEMON = """\
import os, signal, sys, time
print(' '.join(sys.argv[1:]), flush=True)
shm = os.environ['HPCPERFSTATS_DEBUG_SHM_DIR']
hups = os.environ['HUP_LOG']
V2 = 'DCGM embedded engine started (v2, 12 unused modules denied)'
def hup(*_):
    with open(hups, 'a') as f:
        f.write('hup\\n')
signal.signal(signal.SIGHUP, hup)
signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
print(V2, flush=True)
os.makedirs(shm, mode=0o700, exist_ok=True)
while 'NO_SHM' in os.environ:
    time.sleep(0.2)
while True:
    with open(shm + '/fast.tmp', 'w') as f:
        f.write('1800000000.000000 - host\\nnvidia_gpu 0 @fast 10 -3\\n'
                'nvidia_gpu 1 @fast -9 -3\\nhost_mem mem @fast -3 -3\\n')
    os.rename(shm + '/fast.tmp', shm + '/fast')
    time.sleep(0.2)
"""


def test_short_run_with_reloads_conf_lines_and_shm(tmp_path):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    _exe(stubs / "systemd-run", 'while [ "$1" != -- ]; do shift; done; shift; exec "$@"')
    daemon = tmp_path / "hpcperfstatsd"
    daemon.write_text(f"#!{sys.executable}\n{STUB_DAEMON}")
    daemon.chmod(0o755)
    out = tmp_path / "out"
    hup_log = tmp_path / "hups"
    env = dict(os.environ, PATH=f"{stubs}:{os.environ['PATH']}", HUP_LOG=str(hup_log))
    r = _run("--binary", str(daemon), "--rss-max-kib", "65536", "--duration", "6s",
             "--interval", "1", "--baseline", "0", "--broker-port", str(_refused_port()),
             "--sighup-every", "1", "--shm-type", "nvidia_gpu", "--mem-current-max-mib", "4096",
             "--conf-line", "debug_fault_inject dcgm_fetch@60+30",
             "--conf-line", "disable_types ib", "--out", str(out), env=env)
    conf = (out / "soak.conf").read_text()
    assert conf.endswith("debug_fault_inject dcgm_fetch@60+30\ndisable_types ib\n")
    meta = (out / "run.meta").read_text().splitlines()
    sent = int(next(x for x in meta if x.startswith("sighups_sent="))[13:])
    # The loop waits SEC before the first reload and sends none in the last SEC.
    assert sent >= 2
    assert sent == len(hup_log.read_text().splitlines())
    assert len((out / "sighups.log").read_text().splitlines()) == sent
    for s in ("sighup_every_s=1", "shm_type=nvidia_gpu", "fault_inject=yes",
              "mem_current_max_mib=4096", "end_reason=completed",
              "conf_line=debug_fault_inject dcgm_fetch@60+30", "conf_line=disable_types ib"):
        assert s in meta
    shm_dir = next(x for x in meta if x.startswith("shm_dir="))[8:]
    assert shm_dir.startswith("/dev/shm/hpcperfstats-soak-")
    assert not os.path.exists(shm_dir)
    assert (out / "shm_final" / "fast").is_file()
    samples = [x.split() for x in (out / "samples.tsv").read_text().splitlines()
               if x[:1].isdigit()]
    assert len(samples) >= 2 and all(len(x) == 11 for x in samples)
    # host_mem rows are another type; one of the two nvidia_gpu rows is all sentinels.
    assert samples[-1][8:] == ["2", "1", "-3,-9"]
    v = _verdict(out)
    assert _line(out, "sighups_sent") == f"sighups_sent {sent} (limit >= 1) PASS"
    assert _line(out, "dcgm_v2_starts") == "dcgm_v2_starts 1 (limit 1) PASS"
    assert _line(out, "dcgm_attach_failures").endswith(" PASS")
    assert _line(out, "shm_fault_fired").endswith(" PASS")
    # The stub never recovers, and runs outside a capped cgroup.
    assert _line(out, "shm_recovered").endswith(" FAIL")
    assert r.returncode == 1 and v[0] == "SOAK_FAIL"
    assert not (out / ".stop").exists()


def test_shm_columns_na_without_mirror(tmp_path):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    _exe(stubs / "systemd-run", 'while [ "$1" != -- ]; do shift; done; shift; exec "$@"')
    daemon = tmp_path / "hpcperfstatsd"
    daemon.write_text(f"#!{sys.executable}\n{STUB_DAEMON}")
    daemon.chmod(0o755)
    out = tmp_path / "out"
    env = dict(os.environ, PATH=f"{stubs}:{os.environ['PATH']}", HUP_LOG=str(tmp_path / "h"),
               NO_SHM="1")
    _run("--binary", str(daemon), "--rss-max-kib", "65536", "--duration", "5s",
         "--interval", "1", "--baseline", "0", "--broker-port", str(_refused_port()),
         "--shm-type", "nvidia_gpu", "--out", str(out), env=env)
    lines = (out / "samples.tsv").read_text().splitlines()
    assert lines[0].endswith(" spool_bytes shm_rows shm_sentinel_rows shm_codes")
    samples = [x.split() for x in lines if x[:1].isdigit()]
    assert samples and all(x[8:] == ["NA", "NA", "NA"] for x in samples)
    assert _line(out, "shm_recovered") == \
        "shm_recovered nvidia_gpu NOT_MEASURED (no DEBUG /dev/shm fast mirror) FAIL"
    meta = (out / "run.meta").read_text()
    assert "fault_inject=no" in meta and "sighups_sent" not in meta

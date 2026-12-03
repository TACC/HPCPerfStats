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
    """rows: (offset_s, rss_kib, mem_current, high, max). Non-numeric lines are interleaved."""
    d.mkdir(parents=True, exist_ok=True)
    lines = [HEADER]
    if noise:
        lines.append("nohup: ignoring input")
    for i, (off, rss, mc, high, mx) in enumerate(rows):
        lines.append(f"{START + off} {rss} {mc} {high} {mx} 0 {i} {i * 65536}")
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
              "SOAK_FAIL", "--evaluate", "--dd-load", "--rss-max-kib", "Broker return"):
        assert s in r.stdout


@pytest.mark.parametrize("args, msg", [
    ((), "--binary is required"),
    (("--binary", "/bin/true"), "--rss-max-kib is required"),
    (("--binary", "/bin/true", "--rss-max-kib", "1", "--duration", "5x"), "bad --duration"),
    (("--binary", "/bin/true", "--rss-max-kib", "1", "--interval", "0"), "--interval must be"),
    (("--out",), "--out needs a value"),
    (("--nope",), "unknown argument"),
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

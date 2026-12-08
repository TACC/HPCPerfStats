"""bin/compare_runs.py: per-leg parity catalog across overhead-profile runs (campaign 2026-11-09)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from lib import run_compare

ROOT = Path(__file__).resolve().parents[1]
CONF = ("server stats.{site}.tacc.utexas.edu\nqueue {site}\nport 5672\nuser REDACTED\n"
        "password REDACTED\nbuffer_hours {buf}\nsample_freq 30\nsample_freq_slow 600\n"
        "send_freq 300\nenable_slow_tier 1\n")


def _run(tmp: Path, name: str, site: str, leg_seconds: int = 1800, buf: int = 6,
         fit: list | None = None, shared: bool = False, groups=("arm_cpu", "filesystem"),
         version: str = "3.1", powerd: str = "inactive", governors=("performance",),
         cpufreq: str | None = "performance", mode: str | None = None,
         slug: str | None = "s") -> Path:
    raw = tmp / name / "raw"
    raw.mkdir(parents=True)
    legs = [{"kind": k, "leg_id": f"b1-{k}-"} for k in ("OFF", "NONE", "ALL")]
    legs += [{"kind": "SOLO", "leg_id": f"b1-SOLO-{g}"} for g in groups]
    (raw / "run.json").write_text(json.dumps({
        "schedule": {"leg_seconds": leg_seconds, "settle_seconds": 60, "fwq_seconds": 300,
                     "blocks": 3, "governors": list(governors), "off_legs": True,
                     "fit_steps": fit or [], "groups": list(groups), "variants": [],
                     "legs": legs},
        "flags": {}}))
    (raw / "provenance.json").write_text(json.dumps({
        "host": {"short": name, "kernel": "k", "os_release": 'PRETTY_NAME="Rocky Linux 9.7"\n',
                 "nproc_online": 144, "numa_nodes": 2, "mem_total_kib": 2 ** 28, "gpus": [],
                 "pmu_sharers": {"nvidia-powerd": powerd}, "cpufreq_governor": cpufreq},
        "build": {"conf_redacted": CONF.format(site=site, buf=buf)
                  + (f"cpu_counter_mode {mode}\n" if mode else ""),
                  "rpm_qip": {"stdout": f"Name        : hpcperfstatsd\nVersion     : {version}\n"
                                        "Release     : 1.el9\n"},
                  "build_capabilities": None if slug is None else {
                      "capability_slug": slug, "configure": {"shared_node_multi_jid": shared}},
                  "git": {"commit": "dabedea0fc986cb5", "dirty": False}}}))
    return tmp / name


def test_identical_settings_compare_despite_build_site_and_collectors(tmp_path):
    runs = [run_compare.load_run(_run(tmp_path, "c122-018", "horizon", shared=True,
                                      groups=("arm_cpu", "dcgm_gpu", "filesystem"))),
            run_compare.load_run(_run(tmp_path, "i618-141", "vista"))]
    result = run_compare.compare(runs)
    assert result["ok"], [r for r in result["must"] if not r["same"]]
    intended = {r["key"]: r["values"] for r in result["intended"]}
    assert intended["build.shared_node_multi_jid"] == [True, False]
    assert intended["groups"] == ["arm_cpu,dcgm_gpu,filesystem", "arm_cpu,filesystem"]
    assert not any(r["key"] in ("conf.server", "conf.queue") for r in result["must"])


def test_campaign_20261109_differences_are_caught(tmp_path):
    runs = [run_compare.load_run(_run(tmp_path, "c122-018", "horizon", leg_seconds=1200, buf=48,
                                      fit=[{"step": "shorten_legs", "leg_seconds": 1200}])),
            run_compare.load_run(_run(tmp_path, "i618-141", "vista"))]
    result = run_compare.compare(runs)
    diff = {r["key"] for r in result["must"] if not r["same"]}
    assert not result["ok"]
    assert diff == {"schedule.leg_seconds", "conf.buffer_hours", "fit_steps"}
    md = run_compare.to_markdown(result)
    assert "NOT COMPARABLE" in md and "| schedule.leg_seconds | **DIFF** | 1200 | 1800 |" in md


def test_fit_steps_alone_fail_even_when_everything_else_matches(tmp_path):
    fit = [{"step": "drop_second_all"}]
    runs = [run_compare.load_run(_run(tmp_path, "a", "vista", fit=fit)),
            run_compare.load_run(_run(tmp_path, "b", "vista", fit=fit))]
    result = run_compare.compare(runs)
    assert not result["ok"]
    assert [r["key"] for r in result["must"] if not r["same"]] == ["fit_steps"]


def test_cli_exit_codes_and_out_file(tmp_path):
    a, b = _run(tmp_path, "a", "vista"), _run(tmp_path, "b", "vista", buf=48)
    out = tmp_path / "cmp.md"
    cli = [sys.executable, str(ROOT / "bin" / "compare_runs.py")]
    res = subprocess.run(cli + [str(a), str(b), "--out", str(out)], capture_output=True, text=True)
    assert res.returncode == 1 and "conf.buffer_hours" in out.read_text()
    res = subprocess.run(cli + [str(a), str(tmp_path)], capture_output=True, text=True)
    assert res.returncode == 2 and "not a run directory" in res.stderr


def test_parse_conf_drops_comments_and_keeps_last_value():
    conf = run_compare.parse_conf("# c\nsample_freq 60\n\nsample_freq 30\nflag\n")
    assert conf == {"sample_freq": "30", "flag": ""}


def test_mixed_monitor_versions_are_not_comparable(tmp_path):
    """Nov 9-10 ran 3.0 (LIKWID, double-collect timer); 3.1 reruns must not be mixed in."""
    runs = [run_compare.load_run(_run(tmp_path, "a", "vista", version="3.0")),
            run_compare.load_run(_run(tmp_path, "b", "vista", version="3.1"))]
    result = run_compare.compare(runs)
    assert [r["key"] for r in result["must"] if not r["same"]] == ["build.version"]


def test_pmu_sharers_are_an_intended_difference(tmp_path):
    runs = [run_compare.load_run(_run(tmp_path, "c122-018", "horizon", powerd="active")),
            run_compare.load_run(_run(tmp_path, "i618-141", "vista"))]
    result = run_compare.compare(runs)
    assert result["ok"]
    intended = {r["key"]: r["values"] for r in result["intended"]}
    assert intended["host.pmu_sharers"] == ["nvidia-powerd=active", "nvidia-powerd=inactive"]


def test_governor_none_on_a_node_without_cpufreq_is_hardware_not_a_mismatch(tmp_path):
    """LS6 c313-031 has no cpufreq (firmware clock): run with --governors none, kept in."""
    runs = [run_compare.load_run(_run(tmp_path, "c573-002", "stampede3")),
            run_compare.load_run(_run(tmp_path, "c313-031", "ls6", governors=(),
                                      cpufreq=None))]
    result = run_compare.compare(runs)
    assert result["ok"], [r for r in result["must"] if not r["same"]]
    gov = next(r for r in result["must"] if r["key"] == "schedule.governors")
    assert gov["values"] == [["performance"], "none (no cpufreq)"]
    intended = {r["key"]: r["values"] for r in result["intended"]}
    assert intended["host.cpufreq"] == ["performance", None]


def test_governor_none_where_cpufreq_exists_is_still_a_mismatch(tmp_path):
    runs = [run_compare.load_run(_run(tmp_path, "c573-002", "stampede3")),
            run_compare.load_run(_run(tmp_path, "c317-016", "ls6", governors=()))]
    result = run_compare.compare(runs)
    assert not result["ok"]
    gov = next(r for r in result["must"] if r["key"] == "schedule.governors")
    assert gov["same"] is False and gov["values"] == [["performance"], []]


def test_different_governors_on_cpufreq_nodes_still_mismatch(tmp_path):
    runs = [run_compare.load_run(_run(tmp_path, "a", "x")),
            run_compare.load_run(_run(tmp_path, "b", "y", governors=("ondemand",)))]
    assert not run_compare.compare(runs)["ok"]


def test_other_perf_holders_nmi_watchdog_and_mux_interval_are_listed(tmp_path):
    d = _run(tmp_path, "c492-081", "stampede3")
    prov = json.loads((d / "raw" / "provenance.json").read_text())
    prov["host"].update({"perf_event_holders": {"hpcperfstatsd": 96, "perf": 48},
                         "nmi_watchdog": "1", "perf_event_mux_interval_ms": "4"})
    (d / "raw" / "provenance.json").write_text(json.dumps(prov))
    e = _run(tmp_path, "c460-220", "stampede3")
    prov = json.loads((e / "raw" / "provenance.json").read_text())
    prov["host"].update({"perf_event_holders": {"hpcperfstatsd": 80}, "nmi_watchdog": "0",
                         "perf_event_mux_interval_ms": "1"})
    (e / "raw" / "provenance.json").write_text(json.dumps(prov))
    old = _run(tmp_path, "c573-002", "stampede3")
    result = run_compare.compare([run_compare.load_run(x) for x in (d, e, old)])
    intended = {r["key"]: r["values"] for r in result["intended"]}
    assert intended["host.other_perf_holders"] == ["perf=48", "none", None]
    assert intended["host.nmi_watchdog"] == ["1", "0", None]
    assert intended["host.perf_event_mux_interval_ms"] == ["4", "1", None]
    assert result["ok"]


X86 = "x86_64-ver3.1-hw-ib-x86perf-sent3-slowtier1"
GRACE = "aarch64-ver3.1-hw-ib-nvgpu-arm-sent3-slowtier1"


def test_cpu_counter_mode_must_match_within_an_arch(tmp_path):
    runs = [run_compare.load_run(_run(tmp_path, "c492-081", "stampede3", mode="reduced", slug=X86)),
            run_compare.load_run(_run(tmp_path, "c313-031", "ls6", mode="full", slug=X86))]
    result = run_compare.compare(runs)
    assert not result["ok"]
    assert [r["key"] for r in result["must"] if not r["same"]] == ["conf.cpu_counter_mode"]
    assert not any(r["key"].startswith("conf.cpu_counter_mode") for r in result["intended"])


def test_cpu_counter_mode_is_intended_across_arches(tmp_path):
    """Campaign conf: x86 runs the reduced set, Grace the full set (one value per arch)."""
    runs = [run_compare.load_run(_run(tmp_path, "c492-081", "stampede3", mode="reduced", slug=X86)),
            run_compare.load_run(_run(tmp_path, "c313-031", "ls6", mode="reduced", slug=X86)),
            run_compare.load_run(_run(tmp_path, "c642-041", "vista", mode="full", slug=GRACE))]
    result = run_compare.compare(runs)
    assert result["ok"], [r for r in result["must"] if not r["same"]]
    intended = {r["key"]: r["values"] for r in result["intended"]}
    assert intended["conf.cpu_counter_mode across arches"] == ["reduced", "reduced", "full"]
    md = run_compare.to_markdown(result)
    assert "| conf.cpu_counter_mode | same | reduced | reduced | full |" in md
    # a second value inside one arch still fails, and any other conf key still must match
    runs[1] = run_compare.load_run(_run(tmp_path, "c313-032", "ls6", mode="full", slug=X86))
    assert [r["key"] for r in run_compare.compare(runs)["must"] if not r["same"]] == [
        "conf.cpu_counter_mode"]
    runs[1] = run_compare.load_run(_run(tmp_path, "c313-033", "ls6", mode="reduced", slug=X86,
                                        buf=48))
    assert [r["key"] for r in run_compare.compare(runs)["must"] if not r["same"]] == [
        "conf.buffer_hours"]


def test_cpu_counter_mode_stays_must_match_without_capabilities(tmp_path):
    """A run with no build capabilities has no known arch: the row stays must-match (fail closed)."""
    runs = [run_compare.load_run(_run(tmp_path, "old", "vista", mode="full", slug=None)),
            run_compare.load_run(_run(tmp_path, "c492-081", "stampede3", mode="reduced", slug=X86))]
    result = run_compare.compare(runs)
    assert not result["ok"]
    assert [r["key"] for r in result["must"] if not r["same"]] == ["conf.cpu_counter_mode"]
    assert not any(r["key"].startswith("conf.cpu_counter_mode") for r in result["intended"])

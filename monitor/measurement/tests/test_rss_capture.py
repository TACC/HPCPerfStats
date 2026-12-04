"""Daemon memory is reported alongside CPU seconds: heap (RssAnon), peak, growth per leg and
across the run, per-group RSS change and helper-process RSS.

A slow leak (81 GB RSS seen on one compute node, 2026-12) is invisible in a leg mean; the growth
slope and the first-to-last ALL leg change make it show in a campaign profile.
"""

from __future__ import annotations

import json
from pathlib import Path

from lib import collector_matrix, leg_summary, procsample, profile_report

CLK = leg_summary.CLK_TCK
STAT_FIELDS = ["99", "(nv-hostengine)", "S"] + ["0"] * 10 + ["321", "45"] + ["0"] * 40
STATUS = ("Name:\tx\nVmHWM:\t    9000 kB\nVmRSS:\t    8192 kB\nRssAnon:\t    6144 kB\n"
          "RssFile:\t    2048 kB\nRssShmem:\t       0 kB\nThreads:\t1\n")


def test_sample_process_records_rss_anon_and_file(tmp_path: Path) -> None:
    pdir = tmp_path / "99"
    (pdir / "task").mkdir(parents=True)
    (pdir / "fd").mkdir()
    (pdir / "stat").write_text(" ".join(STAT_FIELDS) + "\n")
    (pdir / "status").write_text(STATUS)
    s = procsample.sample_process(99, tmp_path)
    assert (s["rss_kib"], s["rss_anon_kib"], s["rss_file_kib"]) == (8192, 6144, 2048)


def test_helper_sample_carries_rss(tmp_path: Path) -> None:
    (tmp_path / "99").mkdir()
    (tmp_path / "99" / "stat").write_text(" ".join(STAT_FIELDS) + "\n")
    (tmp_path / "99" / "status").write_text(STATUS)
    assert procsample.sample_cpu_ticks(99, tmp_path) == {
        "pid": 99, "utime": 321, "stime": 45, "rss_kib": 8192}


def _write_leg(leg_dir: Path, *, kib_per_s: float = 0.0, restart_at: int | None = None,
               seconds: int = 120, anon: bool = True, helper_rss_kib: int | None = 2048) -> None:
    """ALL leg sampled once a second; daemon RSS 1024 KiB + kib_per_s * t (reset at a restart)."""
    leg_dir.mkdir(parents=True)
    rows = []
    for i in range(seconds):
        pid, t0 = (7, 0) if restart_at is None or i < restart_at else (8, restart_at)
        rss = int(1024 + kib_per_s * (i - t0))
        proc = {"pid": pid, "starttime": pid, "run_ns": i * 10_000_000, "utime": i, "stime": 0,
                "rss_kib": rss, "num_threads": 1,
                "threads": {str(pid): {"comm": "hpcperfstatsd", "run_ns": i * 10_000_000}}}
        if anon:
            proc["rss_anon_kib"] = rss - 512
        node = {"online_cpus": 128, "interrupts": {},
                "cpu": {"user": int(i * 0.01 * CLK), "system": 0, "idle": i * 128 * CLK}}
        helpers = {}
        if helper_rss_kib is not None:
            helpers["nv-hostengine"] = {"pid": 4242, "utime": 0, "stime": 0,
                                        "rss_kib": helper_rss_kib}
        rows.append(json.dumps({"t": i, "wall": 1000.0 + i, "proc": proc, "node": node,
                                "tcp": None, "helpers": helpers}))
    (leg_dir / "samples.jsonl").write_text("\n".join(rows) + "\n")
    meta = {"leg_id": leg_dir.name, "kind": "ALL", "block": 1, "status": "ok",
            "phases": {"settle_end": 1000.0, "quiet_end": 1000.0 + seconds},
            "intended_types": ["host_cpu"], "verified_types": ["host_cpu"], "missing_types": []}
    (leg_dir / "meta.json").write_text(json.dumps(meta))


def test_rss_slope_is_growth_per_hour(tmp_path: Path) -> None:
    _write_leg(tmp_path / "b1-ALL-first", kib_per_s=10.0)
    p = leg_summary.summarize_leg(tmp_path / "b1-ALL-first")["process"]
    assert abs(p["rss_slope_mib_per_h"] - 10.0 * 3600 / 1024) < 0.5
    assert abs(p["rss_anon_mib"] - (p["rss_mib"] - 0.5)) < 1e-6


def test_rss_slope_ignores_a_restart(tmp_path: Path) -> None:
    """A new PID starts small again; pooling within PID segments keeps that drop out of the slope."""
    _write_leg(tmp_path / "b1-ALL-first", kib_per_s=10.0, restart_at=60)
    p = leg_summary.summarize_leg(tmp_path / "b1-ALL-first")["process"]
    assert abs(p["rss_slope_mib_per_h"] - 10.0 * 3600 / 1024) < 0.5


def test_flat_rss_and_short_window(tmp_path: Path) -> None:
    _write_leg(tmp_path / "b1-ALL-first")
    assert abs(leg_summary.summarize_leg(tmp_path / "b1-ALL-first")["process"]
               ["rss_slope_mib_per_h"]) < 1e-9
    _write_leg(tmp_path / "b1-ALL-second", kib_per_s=10.0, seconds=40)
    assert leg_summary.summarize_leg(tmp_path / "b1-ALL-second")["process"][
        "rss_slope_mib_per_h"] is None


def test_old_raw_without_anon_or_helper_rss(tmp_path: Path) -> None:
    _write_leg(tmp_path / "b1-ALL-first", anon=False, helper_rss_kib=None)
    s = leg_summary.summarize_leg(tmp_path / "b1-ALL-first")
    assert s["process"]["rss_anon_mib"] is None
    assert s["node"]["helper_rss_mib"] == {}


def test_helper_rss_is_reported(tmp_path: Path) -> None:
    _write_leg(tmp_path / "b1-ALL-first", helper_rss_kib=3072)
    assert leg_summary.summarize_leg(tmp_path / "b1-ALL-first")["node"]["helper_rss_mib"] == {
        "nv-hostengine": 3.0}


def _leg(kind: str, block: int, *, group: str | None = None, tag: str = "", rss: float = 4.0,
         helper: float = 0.0) -> dict:
    proc = None
    if kind != "OFF":
        proc = {"cpu_core_s_per_h": {"mean": 2.0, "lo": 1.9, "hi": 2.1, "n": 100},
                "rss_mib": rss, "rss_peak_mib": rss + 1.0, "rss_anon_mib": rss - 1.0,
                "rss_slope_mib_per_h": 0.25, "uss_mib": rss - 2.0}
    return {"leg_id": f"b{block}-{kind}-{group or tag}", "kind": kind, "block": block,
            "group": group, "status": "ok", "verified_types": ["host_cpu"] if group else [],
            "missing_types": [], "process": proc,
            "node": {"busy_cores": {"mean": 0.01, "lo": 0.0, "hi": 0.02},
                     "helper_rss_mib": {"nv-hostengine": helper} if helper else {}}}


def test_headline_rss_rows_and_run_growth() -> None:
    legs = [_leg("ALL", 1, tag="first", rss=4.0), _leg("ALL", 1, tag="second", rss=4.5),
            _leg("ALL", 2, tag="first", rss=5.0), _leg("ALL", 2, tag="second", rss=6.0)]
    m = profile_report._metrics(legs, {}, [])
    assert m["daemon_rss_peak_mib"]["value"] == 7.0
    assert m["daemon_rss_anon_mib"]["value"] == 3.875
    assert m["daemon_rss_slope_mib_per_h"]["value"] == 0.25
    assert m["daemon_rss_run_growth_mib"]["value"] == 2.0
    assert m["helper_rss_mib"]["status"] == profile_report.NOT_MEASURED
    assert {"daemon_rss_peak_mib", "daemon_rss_slope_mib_per_h"} <= set(profile_report.CSV_KEYS)


def test_group_rss_delta_and_report_column() -> None:
    legs = []
    for b in (1, 2):
        legs += [_leg("OFF", b), _leg("NONE", b, rss=4.0),
                 _leg("SOLO", b, group="dcgm_gpu", rss=150.0, helper=60.0),
                 _leg("ALL", b, tag="first", rss=150.0, helper=60.0)]
    m = collector_matrix.build_matrix(legs, {"dcgm_gpu": ["host_cpu"]}, ["host_cpu"])
    row = m["rows"][0]
    assert row["rss_mib_delta"] == 146.0
    assert row["helper_rss_mib_delta"] == 60.0
    text = "\n".join(profile_report._set_lines(
        {"governor": None, "metrics": {k: profile_report.not_measured("x")
                                       for k, *_ in profile_report.HEADLINE_METRICS},
         "collector_matrix": m, "baseline_drift": {}}))
    assert "RSS Δ MiB" in text and "Helper RSS Δ MiB" in text

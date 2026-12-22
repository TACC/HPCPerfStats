"""bin/summarize_profile.py reads the raw tree and writes only profile.json, report.md and
profile_row.csv next to it.

It used to rewrite raw/legs/<leg>/summary.json for every leg with meta.json, so a rebuild over an
archive copy changed that copy (2026-12-22: the paper_data raw trees of six v31 hosts lost the
summary.json files the nodes wrote in November).
"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from lib import leg_summary, profile_report
from tests.test_rss_capture import _write_leg

SUMMARIZE = Path(__file__).resolve().parents[1] / "bin" / "summarize_profile.py"
# The node's own summary.json (orchestrator.summarize_leg) stays as the node wrote it.
NODE_SUMMARY = '{"written by": "the node"}\n'


def _raw_tree(run_dir: Path) -> None:
    """Two legs with meta.json and one leg from an older harness that left only summary.json."""
    legs = run_dir / "raw" / "legs"
    _write_leg(legs / "b1-ALL-first", kib_per_s=10.0)
    _write_leg(legs / "b1-ALL-second", kib_per_s=2.0, restart_at=60)
    old = legs / "b2-ALL-old"
    _write_leg(old, kib_per_s=1.0)
    summary = leg_summary.summarize_leg(old)
    for name in ("meta.json", "samples.jsonl"):
        (old / name).unlink()
    (old / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (legs / "b1-ALL-first" / "summary.json").write_text(NODE_SUMMARY)


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


def _set_writable(root: Path, writable: bool) -> None:
    w = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    for p in [root, *root.rglob("*")]:
        mode = p.stat().st_mode
        p.chmod(mode | stat.S_IWUSR if writable else mode & ~w)


def test_summarizer_leaves_a_read_only_raw_tree_untouched(tmp_path: Path) -> None:
    ro, rw = tmp_path / "ro", tmp_path / "rw"
    _raw_tree(ro)
    shutil.copytree(ro, rw)
    before = _snapshot(ro / "raw")
    _set_writable(ro / "raw", False)
    try:
        run = subprocess.run([sys.executable, str(SUMMARIZE), str(ro)], capture_output=True,
                             text=True, timeout=120, check=False)
        after = _snapshot(ro / "raw")
    finally:
        _set_writable(ro / "raw", True)
    assert run.returncode == 0, run.stderr
    assert after == before
    profile_report.write_outputs(rw)
    for name in ("profile.json", "report.md", "profile_row.csv"):
        # profile.json names its run_dir; everything else is byte-identical.
        got = (rw / name).read_text().replace(str(rw), str(ro))
        assert (ro / name).read_text() == got, name


def test_profile_keeps_the_legacy_summary_only_leg(tmp_path: Path) -> None:
    _raw_tree(tmp_path)
    legs = profile_report._load_legs(tmp_path)
    assert [leg["leg_id"] for leg in legs] == ["b1-ALL-first", "b1-ALL-second", "b2-ALL-old"]
    assert (tmp_path / "raw" / "legs" / "b1-ALL-first" / "summary.json").read_text() == NODE_SUMMARY

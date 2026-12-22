"""Leg power is chained over the 1 s energy samples, not taken from the first and last one.

An SPR package zone's max_energy_range_uj is 262143328849 uJ (262 kJ), which a 350 W package
wraps about every 750 s, so an 1800 s leg wraps it twice or more. Diffing only the leg's first
and last sample undoes one wrap at most (Stampede3 c512-122 2026-12-22, same oracle in the
counter-accuracy energy window: ratio 2.6693).
"""

from __future__ import annotations

import json
from pathlib import Path

from lib import leg_summary

SPR_MAX_UJ = 262_143_328_849
WATTS = 350


def _write_leg(leg_dir: Path, seconds: int, step: int = 1) -> None:
    leg_dir.mkdir(parents=True)
    rows = []
    start = SPR_MAX_UJ - 1_000_000_000
    for i in range(0, seconds + 1, step):
        uj = (start + WATTS * 1_000_000 * i) % (SPR_MAX_UJ + 1)
        node = {"online_cpus": 4, "interrupts": {}, "cpu": {"user": 0, "system": 0, "idle": i}}
        energy = {"source": "powercap", "zones": {
            "intel-rapl:0/package-0": {"energy_uj": uj, "max_uj": SPR_MAX_UJ}}}
        rows.append(json.dumps({"t": i, "wall": 1000.0 + i, "proc": None, "node": node,
                                "energy": energy, "tcp": None, "helpers": {}}))
    (leg_dir / "samples.jsonl").write_text("\n".join(rows) + "\n")
    meta = {"leg_id": leg_dir.name, "kind": "ALL", "block": 1, "status": "ok",
            "phases": {"settle_end": 1000.0, "quiet_end": 1000.0 + seconds},
            "intended_types": [], "verified_types": [], "missing_types": []}
    (leg_dir / "meta.json").write_text(json.dumps(meta))


def test_zone_wrapping_twice_in_a_leg_keeps_its_power(tmp_path: Path) -> None:
    _write_leg(tmp_path / "b1-ALL-first", 1800)
    energy = leg_summary.summarize_leg(tmp_path / "b1-ALL-first")["node"]["energy"]
    assert abs(energy["zones_w"]["intel-rapl:0/package-0"] - WATTS) < 0.01, energy
    assert abs(energy["total_w"] - WATTS) < 0.01, energy


def test_samples_too_sparse_to_rule_out_a_second_wrap_report_no_power(tmp_path: Path) -> None:
    """Samples 600 s apart could each hide two wraps of a 1000 W zone: no power, with why."""
    _write_leg(tmp_path / "b1-ALL-first", 1800, step=600)
    energy = leg_summary.summarize_leg(tmp_path / "b1-ALL-first")["node"]["energy"]
    assert energy["total_w"] is None, energy
    assert "wrap more than once" in energy["problem"], energy

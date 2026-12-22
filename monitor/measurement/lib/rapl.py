"""Package/DRAM energy from powercap (Intel and AMD RAPL) or hwmon energy*_input (aarch64)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

# Zone power above which one step between two energy samples could hold a second wrap of
# max_energy_range_uj (above any package or DRAM zone shipped).
MAX_ZONE_W = 1000


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _read_str(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def read_energy(powercap_root: Path | str = "/sys/class/powercap",
                hwmon_root: Path | str = "/sys/class/hwmon") -> dict[str, Any]:
    """Snapshot every readable energy counter (µJ); ``source`` None when nothing is readable."""
    zones: dict[str, dict[str, Any]] = {}
    pc = Path(powercap_root)
    if pc.is_dir():
        for zdir in sorted(pc.iterdir()):
            if not zdir.name.startswith(("intel-rapl", "amd-rapl")):
                continue
            energy = _read_int(zdir / "energy_uj")
            if energy is None:
                continue
            label = _read_str(zdir / "name") or zdir.name
            zones[f"{zdir.name}/{label}"] = {
                "energy_uj": energy, "max_uj": _read_int(zdir / "max_energy_range_uj")}
    if zones:
        return {"source": "powercap", "zones": zones}
    hw = Path(hwmon_root)
    if hw.is_dir():
        for hdir in sorted(hw.iterdir()):
            for efile in sorted(hdir.glob("energy*_input")):
                energy = _read_int(efile)
                if energy is None:
                    continue
                stem = efile.name[: -len("_input")]
                label = _read_str(hdir / f"{stem}_label") or stem
                zones[f"{hdir.name}/{label}"] = {"energy_uj": energy, "max_uj": None}
    return {"source": "hwmon" if zones else None, "zones": zones}


def energy_chain_j(samples: list[tuple[float, dict[str, Any] | None]]
                   ) -> tuple[dict[str, float] | None, str | None]:
    """(joules per zone, None) over ``(wall, read_energy())`` samples in time order: each step
    unwraps at most one wrap of ``max_energy_range_uj`` (range max + 1), so a long leg sampled
    every second keeps every wrap. (None, problem) when a step is long enough for a zone at
    MAX_ZONE_W to wrap twice. A zone without a range that goes backwards (reset) is left out."""
    chains: dict[str, list[tuple[float, dict[str, Any]]]] = {}
    for wall, energy in samples:
        for name, zone in ((energy or {}).get("zones") or {}).items():
            chains.setdefault(name, []).append((wall, zone))
    out: dict[str, float] = {}
    for name, chain in chains.items():
        total = 0
        for (t0, z0), (t1, z1) in zip(chain, chain[1:]):
            delta, span = z1["energy_uj"] - z0["energy_uj"], (z1.get("max_uj") or 0) + 1
            if span > 1:
                if (t1 - t0) * MAX_ZONE_W * 1e6 > span:
                    return None, (f"{name} samples {t1 - t0:.0f} s apart: at {MAX_ZONE_W} W the "
                                  f"zone can wrap more than once in its {span} uJ range")
                delta %= span
            elif delta < 0:
                break
            total += delta
        else:
            if len(chain) > 1:
                out[name] = total / 1e6
    return out, None

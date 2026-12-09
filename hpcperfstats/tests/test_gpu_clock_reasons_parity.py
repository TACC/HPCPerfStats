"""The Python DCGM clock reason table equals the SPA table it mirrors."""

from __future__ import annotations

import re
from pathlib import Path

from hpcperfstats.lib import gpu_clock_reasons as gcr

_TS = (
  Path(__file__).resolve().parents[1]
  / "site"
  / "frontend"
  / "src"
  / "utils"
  / "gpuClockThrottleReasons.ts"
)


def _ts_source() -> str:
  return _TS.read_text(encoding="utf-8")


def test_clock_reason_flags_match_spa_table():
  rows = re.findall(
    r'\{\s*bit:\s*(0x[0-9a-fA-F]+),\s*label:\s*"([^"]+)"\s*\}', _ts_source()
  )
  assert rows, "no flag rows parsed from gpuClockThrottleReasons.ts"
  ts_table = tuple((int(bit, 16), label) for bit, label in rows)
  assert ts_table == gcr.DCGM_CLOCK_THROTTLE_REASON_FLAGS


def test_blank_threshold_matches_spa_constant():
  match = re.search(r"const DCGM_FP64_BLANK = (\d+);", _ts_source())
  assert match is not None
  assert float(match.group(1)) == gcr.CLOCK_REASON_BLANK_THRESHOLD


def test_decode_matches_spa_semantics():
  assert gcr.decode_clock_reasons(None) == []
  assert gcr.decode_clock_reasons(0) == []
  assert gcr.decode_clock_reasons(float("nan")) == []
  assert gcr.decode_clock_reasons(gcr.CLOCK_REASON_BLANK_THRESHOLD) == []
  assert gcr.decode_clock_reasons(0x200) == []
  assert gcr.decode_clock_reasons(133.9) == [
    "GPU idle",
    "SW power cap",
    "HW power brake",
  ]


def test_throttle_share_metrics_are_the_five_actionable_flags():
  bits = [bit for bit, _name in gcr.THROTTLE_SHARE_METRICS]
  assert bits == [
    gcr.SW_POWER_CAP,
    gcr.HW_SLOWDOWN,
    gcr.SW_THERMAL,
    gcr.HW_THERMAL,
    gcr.HW_POWER_BRAKE,
  ]
  assert gcr.GPU_IDLE not in bits
  assert gcr.KNOWN_REASON_BITS == 0x1FF

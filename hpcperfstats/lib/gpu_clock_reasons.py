"""
DCGM GPU clock event (throttle) reason flags, the Python twin of the SPA table.

The SPA decodes ``max_gpu_clock_event_reasons`` on Job Detail with
``DCGM_CLOCK_THROTTLE_REASON_FLAGS`` in
``hpcperfstats/site/frontend/src/utils/gpuClockThrottleReasons.ts``; server
code (the Power Usage and Efficiency page, the per-flag time-share metrics)
uses this table. ``test_gpu_clock_reasons_parity.py`` parses the TS file and
fails when the bits, labels or the blank threshold drift apart.

Attributes:
  GPU_IDLE: DCGM bit for "GPU idle" (masked out of the OR metric: idle is
    not a throttle).
  APPLICATION_CLOCKS: DCGM bit for "Application clocks setting".
  SW_POWER_CAP: DCGM bit for "SW power cap".
  HW_SLOWDOWN: DCGM bit for "HW slowdown (temp/power/Pstate)".
  SYNC_BOOST: DCGM bit for "Sync boost".
  SW_THERMAL: DCGM bit for "SW thermal slowdown".
  HW_THERMAL: DCGM bit for "HW thermal slowdown".
  HW_POWER_BRAKE: DCGM bit for "HW power brake".
  DISPLAY_CLOCKS: DCGM bit for "Display clocks setting".
  DCGM_CLOCK_THROTTLE_REASON_FLAGS: Ordered ``(bit, label)`` pairs, the same
    order and text as the SPA table.
  KNOWN_REASON_BITS: OR of every bit in the table.
  CLOCK_REASON_BLANK_THRESHOLD: Masks at or above this value are DCGM blanks
    (missing telemetry), never decoded; equals ``DCGM_FP64_BLANK``.
  THROTTLE_SHARE_METRICS: The five actionable flags that get a per-job time
    share metric, as ``(bit, metric_name)`` pairs.
"""

from __future__ import annotations

import math
from typing import Any

from hpcperfstats.lib.dcgm_blank import DCGM_FP64_BLANK

GPU_IDLE = 0x1
APPLICATION_CLOCKS = 0x2
SW_POWER_CAP = 0x4
HW_SLOWDOWN = 0x8
SYNC_BOOST = 0x10
SW_THERMAL = 0x20
HW_THERMAL = 0x40
HW_POWER_BRAKE = 0x80
DISPLAY_CLOCKS = 0x100

DCGM_CLOCK_THROTTLE_REASON_FLAGS: tuple[tuple[int, str], ...] = (
  (GPU_IDLE, "GPU idle"),
  (APPLICATION_CLOCKS, "Application clocks setting"),
  (SW_POWER_CAP, "SW power cap"),
  (HW_SLOWDOWN, "HW slowdown (temp/power/Pstate)"),
  (SYNC_BOOST, "Sync boost"),
  (SW_THERMAL, "SW thermal slowdown"),
  (HW_THERMAL, "HW thermal slowdown"),
  (HW_POWER_BRAKE, "HW power brake"),
  (DISPLAY_CLOCKS, "Display clocks setting"),
)

KNOWN_REASON_BITS = sum(bit for bit, _label in DCGM_CLOCK_THROTTLE_REASON_FLAGS)

CLOCK_REASON_BLANK_THRESHOLD = DCGM_FP64_BLANK

THROTTLE_SHARE_METRICS: tuple[tuple[int, str], ...] = (
  (SW_POWER_CAP, "gpu_thr_sw_power_cap_pct"),
  (HW_SLOWDOWN, "gpu_thr_hw_slowdown_pct"),
  (SW_THERMAL, "gpu_thr_sw_thermal_pct"),
  (HW_THERMAL, "gpu_thr_hw_thermal_pct"),
  (HW_POWER_BRAKE, "gpu_thr_hw_power_brake_pct"),
)


def clock_reason_mask(value: Any) -> int | None:
  """
  Return the integer reason mask of a stored value, or None when unusable.

  Mirrors the guards of ``formatGpuClockThrottleReasons``: a missing,
  non-finite or DCGM-blank value has no mask, and the float is truncated
  toward zero and read as an unsigned 32-bit mask.

  Args:
    value (Any): Stored mask (int, float, numeric string or None).

  Returns:
    int | None: The 32-bit mask, or None for missing / blank values.

  Examples:
    >>> clock_reason_mask(68.0)
    68
    >>> clock_reason_mask(CLOCK_REASON_BLANK_THRESHOLD) is None
    True
  """
  if value is None:
    return None
  try:
    number = float(value)
  except TypeError, ValueError:
    return None
  if not math.isfinite(number) or number >= CLOCK_REASON_BLANK_THRESHOLD:
    return None
  return int(number) & 0xFFFFFFFF


def decode_clock_reasons(value: Any) -> list[str]:
  """
  Labels of every known flag set in a reason mask, in table order.

  Same output as ``formatGpuClockThrottleReasons`` split on ``", "``:
  blanks, zero and unknown-only masks give an empty list.

  Args:
    value (Any): Stored mask (int, float, numeric string or None).

  Returns:
    list[str]: Flag labels.

  Examples:
    >>> decode_clock_reasons(0x44)
    ['SW power cap', 'HW thermal slowdown']
    >>> decode_clock_reasons(0x200)
    []
  """
  mask = clock_reason_mask(value)
  if not mask:
    return []
  return [
    label for bit, label in DCGM_CLOCK_THROTTLE_REASON_FLAGS if mask & bit
  ]

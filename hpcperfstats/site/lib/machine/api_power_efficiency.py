"""
Staff-only ``GET /api/power_efficiency/``: energy, efficiency and machine use.

Backs the "Power Usage and Efficiency of Computation" page. One request
returns one section (``summary``, ``energy_efficiency``, ``machine_use``,
``precision`` or ``indicators``) for a window of ``days`` (clamped like
``job_monitor``) split into calendar buckets of ``settings.TIME_ZONE``
(day, ISO week starting Monday, or calendar month; ``auto`` picks day up to
``AUTO_DAY_MAX_DAYS`` days, else week). Buckets are clipped to the window and
a clipped bucket is marked ``partial``.

Every aggregate runs in PostgreSQL over ``job_data``, ``metrics_data`` and
``host_sentinel_summary``; this module never reads the raw telemetry table
(``host-data-read-boundary.md``). A job's node-hours, energy and counters are
prorated over the buckets its ``[start_time, end_time]`` overlaps
(uniform-power assumption); a job with no positive runtime counts in the job
total of the bucket holding its end time and adds no prorated amount. Means
are weighted: CPU / GPU GFLOP per Wh by each job's own CPU / GPU energy
(``cpu_energy_wh`` / ``gpu_energy_wh``, so the fleet ratio is total GFLOP
over total device energy), node GFLOP per Wh, pipe and instruction mixes
and throttle time shares by node energy, node-hour weighted for node power
and CPU allocation use, GPU-hour weighted for per-GPU utilization. A metric missing
from ``metrics_data`` (for example one the pipeline does not compute yet)
gives a null series, never an error.

Results are cached with ``cached_orm`` per (section, resolved bucket, days)
for ``get_site_content_cache_timeout()``; the view has no page cache.

Attributes:
  SECTIONS: Allowed ``section`` values.
  BUCKET_CHOICES: Allowed ``bucket`` values.
  DEFAULT_DAYS: Window when ``days`` is missing or invalid.
  MAX_DAYS: Largest window.
  AUTO_DAY_MAX_DAYS: Largest window ``auto`` resolves to day buckets.
  TOP_JOBS_LIMIT: Rows in the indicators top-energy job table.
  CACHE_KEY_PREFIX: ``cached_orm`` key prefix.
  THROTTLE_FLAG_BITS: DCGM reason bits counted on the page (every known
    bit except GPU idle).
  _METRICS: Pivot alias to ``(metrics_data.metric, required type or None)``.
  _SECTION_ALIASES: Metric aliases each section pivots.
  _E: SQL weight of a job-bucket row in energy (Wh).
  _CPU_E: SQL weight of a job-bucket row in CPU-term energy (Wh).
  _GPU_E: SQL weight of a job-bucket row in GPU-term energy (Wh).
  _NH: SQL weight of a job-bucket row in node-hours.
  _OVH: SQL weight of a job-bucket row in job hours.
  _BASE_CTE: Buckets, window jobs and job-bucket overlap rows.
  _FIELDS: Per-section series ``(key, label, units)`` shown in tables.
  _ROW_SQL: Per-section aggregate column SQL by output field.
  _EFFICIENCY_ALIASES: Metric aliases of ``energy_efficiency``.
  _PRECISION_ALIASES: Metric aliases of ``precision``.
  _INDICATOR_ALIASES: Metric aliases of ``indicators``.
  _ENERGY_SQL: Prorated energy in kWh.
  _COVERAGE_SQL: Percent of node-hours from jobs with an energy value.
  _CPU_USE_SQL: Node-hour weighted ``avg_cpuusage / ncores`` percent.
  _GPU_UTIL_SQL: GPU-hour weighted per-GPU utilization (``avg_gpuutil``
    summed over the job's GPUs, divided by ``detail_gpu_count``).
  _COMMON_SQL: Job count and prorated node-hours of every section.
  _PRORATION_NOTE: Page note on overlap proration.
  _SECTION_BUILDERS: Section name to its body builder.
  logger: Module logger (query failures).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from bokeh.embed import json_item
from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, throttle_classes
from rest_framework.response import Response

from hpcperfstats.analysis.metrics.lib.plot import power_efficiency_plot as pep
from hpcperfstats.lib import monitor_sentinel
from hpcperfstats.lib.gpu_clock_reasons import (
  CLOCK_REASON_BLANK_THRESHOLD,
  DCGM_CLOCK_THROTTLE_REASON_FLAGS,
  GPU_IDLE,
  KNOWN_REASON_BITS,
  THROTTLE_SHARE_METRICS,
  decode_clock_reasons,
)

from .api import _require_staff
from .cache_utils import (
  cached_orm,
  get_site_content_cache_timeout,
  make_cache_key,
)
from .openapi_schema import POWER_EFFICIENCY_SCHEMA
from .throttles import ExpensiveReadThrottle

logger = logging.getLogger(__name__)

SECTIONS = (
  "summary",
  "energy_efficiency",
  "machine_use",
  "precision",
  "indicators",
)
BUCKET_CHOICES = ("auto", "day", "week", "month")
DEFAULT_DAYS = 30
MAX_DAYS = 365
AUTO_DAY_MAX_DAYS = 60
TOP_JOBS_LIMIT = 50
CACHE_KEY_PREFIX = "POWER_EFFICIENCY"
THROTTLE_FLAG_BITS = KNOWN_REASON_BITS & ~GPU_IDLE

_METRICS: dict[str, tuple[str, str | None]] = {
  "wh": ("job_cpu_gpu_watt_hours", None),
  "npw": ("avg_node_power_est_w", None),
  "cpuusage": ("avg_cpuusage", None),
  "gpuutil": ("avg_gpuutil", None),
  "gpucount": ("detail_gpu_count", None),
  "gpuactive": ("detail_gpu_active", None),
  "cpu_gflop_per_wh": ("cpu_gflop_per_wh", None),
  "gpu_gflop_per_wh": ("gpu_gflop_per_wh", None),
  "node_gflop_per_wh": ("node_gflop_per_wh", None),
  "cpu_energy_wh": ("cpu_energy_wh", None),
  "gpu_energy_wh": ("gpu_energy_wh", None),
  "cpu_flop_peak_pct": ("cpu_flop_peak_pct", None),
  "cpu_fp64_instr": ("avg_fp64_instr", None),
  "cpu_fp32_instr": ("avg_fp32_instr", None),
  "cpu_fp16_instr": ("avg_fp16_instr", None),
  "cpu_int8_ops": ("avg_arm_int8_ops", None),
  "cpu_int16_ops": ("avg_arm_int16_ops", None),
  "gpu_fp64_active": ("avg_fp64_active", None),
  "gpu_fp32_active": ("avg_fp32_active", None),
  "gpu_fp16_active": ("avg_fp16_active", None),
  "gpu_tensor_active": ("avg_tensor_active", None),
  "gpu_tensor_hmma_active": ("avg_tensor_hmma_active", None),
  "gpu_tensor_imma_active": ("avg_tensor_imma_active", None),
  "gpu_tensor_dmma_active": ("avg_tensor_dmma_active", None),
  "gpu_integer_active": ("avg_integer_active", None),
  "reasons_or": ("gpu_clock_reasons_or", None),
  "reasons_max": ("max_gpu_clock_event_reasons", "nvidia_gpu"),
  "gpu_pcie_replays": ("gpu_pcie_replays", None),
  **{name: (name, None) for _bit, name in THROTTLE_SHARE_METRICS},
}

_EFFICIENCY_ALIASES = (
  "wh",
  "npw",
  "cpuusage",
  "gpuutil",
  "gpucount",
  "cpu_gflop_per_wh",
  "gpu_gflop_per_wh",
  "node_gflop_per_wh",
  "cpu_energy_wh",
  "gpu_energy_wh",
  "cpu_flop_peak_pct",
  "gpu_fp64_active",
)
_PRECISION_ALIASES = (
  "wh",
  "cpu_fp64_instr",
  "cpu_fp32_instr",
  "cpu_fp16_instr",
  "cpu_int8_ops",
  "cpu_int16_ops",
  "gpu_fp64_active",
  "gpu_fp32_active",
  "gpu_fp16_active",
  "gpu_tensor_active",
  "gpu_tensor_hmma_active",
  "gpu_tensor_imma_active",
  "gpu_tensor_dmma_active",
  "gpu_integer_active",
)
_INDICATOR_ALIASES = (
  "wh",
  "gpucount",
  "reasons_or",
  "reasons_max",
  "gpu_pcie_replays",
  *(name for _bit, name in THROTTLE_SHARE_METRICS),
)
_SECTION_ALIASES: dict[str, tuple[str, ...]] = {
  "summary": ("wh", "npw", "cpuusage", "gpuutil", "gpucount", "gpuactive"),
  "energy_efficiency": _EFFICIENCY_ALIASES,
  "machine_use": ("wh",),
  "precision": _PRECISION_ALIASES,
  "indicators": _INDICATOR_ALIASES,
}

_E = "jm.frac * jm.wh"
_CPU_E = "jm.frac * jm.cpu_energy_wh"
_GPU_E = "jm.frac * jm.gpu_energy_wh"
_NH = "jm.frac * jm.node_hrs"
_OVH = "jm.frac * jm.rt_s / 3600.0"

# A job overlaps a bucket when its run interval intersects it; a job with no
# positive runtime belongs to the bucket holding its end time with frac 0.
# Buckets are sorted and do not overlap, so ``width_bucket`` over the bucket
# starts (count of starts <= t) bounds the ordinals a job can touch: from
# one before the bucket holding its earlier bound to the one holding its
# end. Each job expands over that range only (rows = overlaps + at most 2),
# and the exact overlap test then keeps the real pairs.
_BASE_CTE = """
b AS (
  SELECT bstart, bend, ord
  FROM unnest(%(bs)s::timestamptz[], %(be)s::timestamptz[])
    WITH ORDINALITY AS t(bstart, bend, ord)
),
j AS (
  SELECT jid, username, start_time, end_time, nhosts, ncores, host_list,
    COALESCE(node_hrs, 0)::float8 AS node_hrs,
    EXTRACT(EPOCH FROM (end_time - start_time))::float8 AS rt_s
  FROM job_data
  WHERE end_time > %(ws)s AND start_time <= %(we)s
),
jb AS (
  SELECT b.ord, j.jid, j.node_hrs, j.ncores, j.rt_s, j.host_list,
    CASE WHEN j.rt_s > 0 THEN
      EXTRACT(EPOCH FROM (LEAST(j.end_time, b.bend)
        - GREATEST(j.start_time, b.bstart)))::float8 / j.rt_s
    ELSE 0.0 END AS frac
  FROM j
  CROSS JOIN LATERAL generate_series(
    GREATEST(width_bucket(LEAST(j.start_time, j.end_time),
      %(bs)s::timestamptz[]) - 1, 1),
    width_bucket(j.end_time, %(bs)s::timestamptz[])
  ) AS g(ord)
  JOIN b ON b.ord = g.ord
  WHERE CASE WHEN j.rt_s > 0
    THEN j.start_time < b.bend AND j.end_time > b.bstart
    ELSE j.end_time > b.bstart AND j.end_time <= b.bend END
)
"""

_FIELDS: dict[str, tuple[tuple[str, str, str], ...]] = {
  "energy_efficiency": (
    ("energy_kwh", "Energy", "kWh"),
    ("energy_coverage_pct", "Node-hours with energy data", "%"),
    ("mean_node_power_w", "Mean node power", "W"),
    ("cpu_energy_kwh", "CPU energy", "kWh"),
    ("gpu_energy_kwh", "GPU energy", "kWh"),
    ("cpu_gflop_per_wh", "CPU GFLOP per Wh", "GFLOP/Wh"),
    ("gpu_gflop_per_wh", "GPU GFLOP per Wh (estimated)", "GFLOP/Wh"),
    (
      "node_gflop_per_wh",
      "Node GFLOP per Wh (CPU + estimated GPU)",
      "GFLOP/Wh",
    ),
    ("cpu_allocation_use_pct", "CPU allocation use", "%"),
    ("gpu_util_pct", "GPU utilization per GPU", "%"),
    ("gpu_fp64_active", "GPU FP64 pipe active", "%"),
    (
      "cpu_flop_peak_pct",
      "CPU FLOP rate (all precisions) as % of FP64 peak",
      "%",
    ),
  ),
  "machine_use": (
    ("distinct_hosts", "Distinct hosts seen", "hosts"),
    ("capacity_node_hours", "Capacity (lower bound)", "node-hours"),
    ("machine_use_pct", "Machine use", "%"),
    ("energy_kwh", "Energy", "kWh"),
    ("energy_per_node_hour_wh", "Energy per used node-hour", "Wh"),
  ),
  "precision": (
    ("cpu_fp64_instr", "CPU FP64 instructions", "Ginstr/s"),
    ("cpu_fp32_instr", "CPU FP32 instructions", "Ginstr/s"),
    ("cpu_fp16_instr", "CPU FP16 instructions", "Ginstr/s"),
    ("cpu_int8_ops", "CPU INT8 operations", "Ginstr/s"),
    ("cpu_int16_ops", "CPU INT16 operations", "Ginstr/s"),
    ("gpu_fp64_active", "GPU FP64 pipe", "%"),
    ("gpu_fp32_active", "GPU FP32 pipe", "%"),
    ("gpu_fp16_active", "GPU FP16 pipe", "%"),
    ("gpu_tensor_active", "GPU tensor pipe", "%"),
    ("gpu_tensor_hmma_active", "GPU tensor HMMA", "%"),
    ("gpu_tensor_imma_active", "GPU tensor IMMA", "%"),
    ("gpu_tensor_dmma_active", "GPU tensor DMMA", "%"),
    ("gpu_integer_active", "GPU integer pipe", "%"),
  ),
  "indicators": (
    ("gpu_jobs", "GPU jobs", "jobs"),
    ("throttled_jobs", "Jobs with a clock event reason", "jobs"),
    ("gpu_thr_sw_power_cap_pct", "SW power cap time share", "%"),
    ("gpu_thr_hw_slowdown_pct", "HW slowdown time share", "%"),
    ("gpu_thr_sw_thermal_pct", "SW thermal slowdown time share", "%"),
    ("gpu_thr_hw_thermal_pct", "HW thermal slowdown time share", "%"),
    ("gpu_thr_hw_power_brake_pct", "HW power brake time share", "%"),
    ("gpu_pcie_replays", "GPU PCIe replays", "count"),
  ),
}


def _wavg(weight: str, value: str, extra: str = "TRUE") -> str:
  """
  SQL for the ``weight``-weighted mean of ``value`` over rows with both.

  Args:
    weight (str): SQL weight expression.
    value (str): SQL value expression.
    extra (str): Extra SQL condition rows must meet.

  Returns:
    str: Aggregate SQL (NULL when no row qualifies).

  Examples:
    >>> "NULLIF" in _wavg("jm.w", "jm.x")
    True
  """
  cond = f"({value}) IS NOT NULL AND ({weight}) > 0 AND {extra}"
  return (
    f"SUM(({weight}) * ({value})) FILTER (WHERE {cond})"
    f" / NULLIF(SUM({weight}) FILTER (WHERE {cond}), 0)"
  )


_ENERGY_SQL = "SUM(" + _E + ") / 1000.0"
_COVERAGE_SQL = (
  "100.0 * SUM(" + _NH + ") FILTER (WHERE jm.wh IS NOT NULL)"
  " / NULLIF(SUM(" + _NH + "), 0)"
)
_CPU_USE_SQL = _wavg(_NH, "100.0 * jm.cpuusage / jm.ncores", "jm.ncores > 0")
_GPU_UTIL_SQL = (
  "SUM(" + _OVH + " * jm.gpuutil)"
  " FILTER (WHERE jm.gpuutil IS NOT NULL AND jm.gpucount > 0)"
  " / NULLIF(SUM(" + _OVH + " * jm.gpucount)"
  " FILTER (WHERE jm.gpuutil IS NOT NULL AND jm.gpucount > 0), 0)"
)
_COMMON_SQL = {
  "jobs": "COUNT(*)",
  "node_hours": "COALESCE(SUM(" + _NH + "), 0)",
}

_ROW_SQL: dict[str, dict[str, str]] = {
  "summary": {
    **_COMMON_SQL,
    "energy_kwh": _ENERGY_SQL,
    "energy_coverage_pct": _COVERAGE_SQL,
    "mean_node_power_w": _wavg(_NH, "jm.npw"),
    "cpu_allocation_use_pct": _CPU_USE_SQL,
    "gpu_util_pct": _GPU_UTIL_SQL,
    "gpu_active_pct": (
      "100.0 * SUM(" + _OVH + " * jm.gpuactive)"
      " FILTER (WHERE jm.gpuactive IS NOT NULL AND jm.gpucount > 0)"
      " / NULLIF(SUM(" + _OVH + " * jm.gpucount)"
      " FILTER (WHERE jm.gpuactive IS NOT NULL AND jm.gpucount > 0), 0)"
    ),
  },
  "energy_efficiency": {
    **_COMMON_SQL,
    "energy_kwh": _ENERGY_SQL,
    "energy_coverage_pct": _COVERAGE_SQL,
    "mean_node_power_w": _wavg(_NH, "jm.npw"),
    "cpu_energy_kwh": "SUM(" + _CPU_E + ") / 1000.0",
    "gpu_energy_kwh": "SUM(" + _GPU_E + ") / 1000.0",
    "cpu_gflop_per_wh": _wavg(_CPU_E, "jm.cpu_gflop_per_wh"),
    "gpu_gflop_per_wh": _wavg(_GPU_E, "jm.gpu_gflop_per_wh"),
    "node_gflop_per_wh": _wavg(_E, "jm.node_gflop_per_wh"),
    "cpu_allocation_use_pct": _CPU_USE_SQL,
    "gpu_util_pct": _GPU_UTIL_SQL,
    "gpu_fp64_active": _wavg(_E, "jm.gpu_fp64_active"),
    "cpu_flop_peak_pct": _wavg(_E, "jm.cpu_flop_peak_pct"),
  },
  "machine_use": {
    **_COMMON_SQL,
    "energy_kwh": _ENERGY_SQL,
    "energy_per_node_hour_wh": (
      "SUM(" + _E + ") / NULLIF(SUM(" + _NH + ")"
      " FILTER (WHERE jm.wh IS NOT NULL), 0)"
    ),
  },
  "precision": {
    **_COMMON_SQL,
    "energy_kwh": _ENERGY_SQL,
    **{
      alias: _wavg(_E, f"jm.{alias}")
      for alias in _PRECISION_ALIASES
      if alias != "wh"
    },
  },
  "indicators": {
    **_COMMON_SQL,
    "energy_kwh": _ENERGY_SQL,
    "gpu_jobs": (
      "COUNT(*) FILTER (WHERE jm.gpucount > 0 OR jm.src IS NOT NULL)"
    ),
    "throttled_jobs": "COUNT(*) FILTER (WHERE jm.mask > 0)",
    "or_source_jobs": "COUNT(*) FILTER (WHERE jm.src = 'or')",
    "fallback_source_jobs": "COUNT(*) FILTER (WHERE jm.src = 'max')",
    **{name: _wavg(_E, f"jm.{name}") for _bit, name in THROTTLE_SHARE_METRICS},
    "gpu_pcie_replays": "SUM(jm.frac * jm.gpu_pcie_replays)",
  },
}


@dataclass(frozen=True)
class Bucket:
  """
  One calendar bucket of the window, clipped to the window bounds.

  Attributes:
    nominal_start (datetime): Calendar start in the site time zone.
    start (datetime): Clipped start (window start for the first bucket).
    end (datetime): Clipped end (window end for the last bucket).
    label (str): Display label (``2026-12-01``, ``2026-W49``, ``2026-12``).
    partial (bool): True when clipping shortened the bucket.

  Examples:
    >>> tz = ZoneInfo("UTC")
    >>> Bucket(
    ...   datetime(2026, 1, 1, tzinfo=tz),
    ...   datetime(2026, 1, 1, tzinfo=tz),
    ...   datetime(2026, 1, 2, tzinfo=tz),
    ...   "2026-01-01",
    ...   False,
    ... ).hours
    24.0
  """

  nominal_start: datetime
  start: datetime
  end: datetime
  label: str
  partial: bool

  @property
  def hours(self) -> float:
    """
    Clipped bucket length in elapsed hours (a DST day is 23 or 25).

    Aware datetimes sharing one tzinfo subtract as wall clocks, so the
    length comes from POSIX timestamps.

    Returns:
      float: Hours between ``start`` and ``end``.

    Examples:
      >>> tz = ZoneInfo("UTC")
      >>> Bucket(
      ...   datetime(2026, 1, 1, tzinfo=tz),
      ...   datetime(2026, 1, 1, 6, tzinfo=tz),
      ...   datetime(2026, 1, 2, tzinfo=tz),
      ...   "x",
      ...   True,
      ... ).hours
      18.0
    """
    return (self.end.timestamp() - self.start.timestamp()) / 3600.0


def clamp_days(raw: Any) -> int:
  """
  Parse ``days`` like ``job_monitor``: default on bad input, clamp to range.

  Args:
    raw (Any): Query value (string, None or anything else).

  Returns:
    int: Days in ``[1, MAX_DAYS]``.

  Examples:
    >>> clamp_days("9999"), clamp_days("bad"), clamp_days("0")
    (365, 30, 1)
  """
  try:
    days = int(raw or DEFAULT_DAYS)
  except TypeError, ValueError:
    days = DEFAULT_DAYS
  return max(1, min(days, MAX_DAYS))


def resolve_bucket(requested: str, days: int) -> str:
  """
  Resolve ``auto`` to day (``days <= AUTO_DAY_MAX_DAYS``) or week.

  Args:
    requested (str): One of ``BUCKET_CHOICES``.
    days (int): Window length in days.

  Returns:
    str: ``day``, ``week`` or ``month``.

  Examples:
    >>> resolve_bucket("auto", 60), resolve_bucket("auto", 61)
    ('day', 'week')
    >>> resolve_bucket("month", 7)
    'month'
  """
  if requested != "auto":
    return requested
  return "day" if days <= AUTO_DAY_MAX_DAYS else "week"


def _bucket_floor(day: date, bucket: str) -> date:
  """
  First calendar day of the bucket holding ``day``.

  Args:
    day (date): Local calendar day.
    bucket (str): ``day``, ``week`` (ISO, Monday) or ``month``.

  Returns:
    date: Bucket start day.

  Examples:
    >>> _bucket_floor(date(2026, 12, 10), "week")
    datetime.date(2026, 12, 7)
  """
  if bucket == "week":
    return day - timedelta(days=day.weekday())
  if bucket == "month":
    return day.replace(day=1)
  return day


def _bucket_next(day: date, bucket: str) -> date:
  """
  First calendar day of the bucket after the one starting on ``day``.

  Args:
    day (date): Bucket start day.
    bucket (str): ``day``, ``week`` or ``month``.

  Returns:
    date: Next bucket start day.

  Examples:
    >>> _bucket_next(date(2026, 12, 1), "month")
    datetime.date(2027, 1, 1)
  """
  if bucket == "week":
    return day + timedelta(days=7)
  if bucket == "month":
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)
  return day + timedelta(days=1)


def _bucket_label(day: date, bucket: str) -> str:
  """
  Display label of the bucket starting on ``day``.

  Args:
    day (date): Bucket start day.
    bucket (str): ``day``, ``week`` or ``month``.

  Returns:
    str: Label.

  Examples:
    >>> _bucket_label(date(2026, 12, 7), "week")
    '2026-W50'
  """
  if bucket == "week":
    iso = day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"
  if bucket == "month":
    return day.strftime("%Y-%m")
  return day.isoformat()


def build_buckets(
  window_start: datetime, window_end: datetime, bucket: str, tz: ZoneInfo
) -> list[Bucket]:
  """
  Calendar buckets of ``tz`` covering ``[window_start, window_end)``.

  Bucket bounds are local midnights, so a DST day is 23 or 25 hours long;
  a midnight that a DST jump skips becomes the first local time after it.
  The first and last buckets are clipped to the window and marked partial
  when clipping shortened them.

  Args:
    window_start (datetime): Aware window start.
    window_end (datetime): Aware window end.
    bucket (str): ``day``, ``week`` or ``month``.
    tz (ZoneInfo): Site time zone.

  Returns:
    list[Bucket]: Buckets in time order.

  Examples:
    >>> tz = ZoneInfo("UTC")
    >>> [
    ...   b.label
    ...   for b in build_buckets(
    ...     datetime(2026, 12, 1, 12, tzinfo=tz),
    ...     datetime(2026, 12, 3, 6, tzinfo=tz),
    ...     "day",
    ...     tz,
    ...   )
    ... ]
    ['2026-12-01', '2026-12-02', '2026-12-03']
  """
  out: list[Bucket] = []
  day = _bucket_floor(window_start.astimezone(tz).date(), bucket)
  while True:
    # The UTC round trip turns a midnight that a DST jump skips into the
    # real local time after the jump (01:00), never a nonexistent 00:00.
    nominal_start = (
      datetime.combine(day, time(0), tzinfo=tz).astimezone(UTC).astimezone(tz)
    )
    if nominal_start >= window_end:
      break
    next_day = _bucket_next(day, bucket)
    nominal_end = (
      datetime.combine(next_day, time(0), tzinfo=tz)
      .astimezone(UTC)
      .astimezone(tz)
    )
    start = max(nominal_start, window_start)
    end = min(nominal_end, window_end)
    out.append(
      Bucket(
        nominal_start=nominal_start,
        start=start,
        end=end,
        label=_bucket_label(day, bucket),
        partial=start != nominal_start or end != nominal_end,
      )
    )
    day = next_day
  return out


def _round(value: Any, digits: int = 4) -> float | None:
  """
  Round a numeric aggregate for the wire, keeping None.

  Args:
    value (Any): SQL result (float, Decimal, int or None).
    digits (int): Decimal places.

  Returns:
    float | None: Rounded float or None.

  Examples:
    >>> _round(1.234567), _round(None)
    (1.2346, None)
  """
  return None if value is None else round(float(value), digits)


def _kwh(wh: float | None) -> float | None:
  """
  Watt-hours to rounded kilowatt-hours, keeping None.

  Args:
    wh (float | None): Energy in Wh.

  Returns:
    float | None: Energy in kWh, or None.

  Examples:
    >>> _kwh(1500.0), _kwh(None)
    (1.5, None)
  """
  return None if wh is None else _round(wh / 1000.0)


def _metric_pivot_sql(aliases: tuple[str, ...]) -> tuple[str, dict[str, Any]]:
  """
  SQL CTE ``m`` with one column per alias, one row per window job.

  Args:
    aliases (tuple[str, ...]): Keys of ``_METRICS``.

  Returns:
    tuple[str, dict[str, Any]]: CTE text and its query parameters.

  Examples:
    >>> sql, params = _metric_pivot_sql(("wh",))
    >>> params["m_wh"]
    'job_cpu_gpu_watt_hours'
  """
  params: dict[str, Any] = {}
  cols = []
  for alias in aliases:
    metric, typ = _METRICS[alias]
    params[f"m_{alias}"] = metric
    cond = f"md.metric = %(m_{alias})s"
    if typ is not None:
      params[f"t_{alias}"] = typ
      cond += f" AND md.type = %(t_{alias})s"
    cols.append(f"MAX(md.value) FILTER (WHERE {cond}) AS {alias}")
  params["metric_names"] = sorted({_METRICS[a][0] for a in aliases})
  sql = (
    "m AS (SELECT md.jid AS mjid, "
    + ", ".join(cols)
    + " FROM metrics_data md WHERE md.jid IN (SELECT jid FROM j)"
    " AND md.metric = ANY(%(metric_names)s) AND md.value IS NOT NULL"
    " GROUP BY md.jid)"
  )
  return sql, params


def _throttle_mask_sql(alias: str, max_src: str) -> str:
  """
  SQL ``src`` and ``mask`` select columns of a job's throttle mask.

  The OR metric (``reasons_or``) wins; a job without it falls back to the
  NVIDIA ``max_gpu_clock_event_reasons`` value (``reasons_max``). Values
  below 0 or at or above ``%(blank)s`` (``CLOCK_REASON_BLANK_THRESHOLD``)
  are no data; the mask keeps only ``%(bits)s`` (``THROTTLE_FLAG_BITS``,
  GPU idle left out).

  Args:
    alias (str): Table alias carrying ``reasons_or`` and ``reasons_max``.
    max_src (str): ``src`` label of the fallback (``max`` per bucket,
      ``max_fallback`` in the top-jobs table).

  Returns:
    str: Two comma-separated select expressions, ``src`` and ``mask``.

  Examples:
    >>> _throttle_mask_sql("m", "max").endswith(" END AS mask")
    True
  """
  ok_or = f"{alias}.reasons_or >= 0 AND {alias}.reasons_or < %(blank)s"
  ok_max = f"{alias}.reasons_max >= 0 AND {alias}.reasons_max < %(blank)s"
  return (
    f"CASE WHEN {ok_or} THEN 'or' WHEN {ok_max} THEN '{max_src}' END AS src,"
    f" CASE WHEN {ok_or} THEN trunc({alias}.reasons_or)::bigint & %(bits)s"
    f" WHEN {ok_max} THEN trunc({alias}.reasons_max)::bigint & %(bits)s"
    " END AS mask"
  )


def _indicator_cte() -> str:
  """
  SQL CTE text adding the throttle mask source and mask to ``jm`` rows.

  Columns come from :func:`_throttle_mask_sql` (fallback label ``max``).

  Returns:
    str: CTE text named ``jx``.

  Examples:
    >>> _indicator_cte().startswith("jx AS")
    True
  """
  return f"jx AS (SELECT jm0.*, {_throttle_mask_sql('jm0', 'max')} FROM jm0)"


def _query(sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
  """
  Run a parameterized query and return rows as dicts.

  Args:
    sql (str): SQL with ``%(name)s`` placeholders.
    params (dict[str, Any]): Parameters.

  Returns:
    list[dict[str, Any]]: Rows keyed by column name.

  Examples:
    >>> _query("SELECT 1 AS x", {})  # doctest: +SKIP
    [{'x': 1}]
  """
  with connection.cursor() as cursor:
    cursor.execute(sql, params)
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _bucket_params(
  buckets: list[Bucket], window_start: datetime, window_end: datetime
) -> dict[str, Any]:
  """
  Query parameters shared by every section query.

  Args:
    buckets (list[Bucket]): Window buckets.
    window_start (datetime): Window start.
    window_end (datetime): Window end.

  Returns:
    dict[str, Any]: ``bs``, ``be``, ``ws``, ``we``, ``blank`` and ``bits``.

  Examples:
    >>> tz = ZoneInfo("UTC")
    >>> ws, we = (
    ...   datetime(2026, 1, 1, tzinfo=tz),
    ...   datetime(2026, 1, 2, tzinfo=tz),
    ... )
    >>> _bucket_params(build_buckets(ws, we, "day", tz), ws, we)["bits"]
    510
  """
  return {
    "bs": [b.start for b in buckets],
    "be": [b.end for b in buckets],
    "ws": window_start,
    "we": window_end,
    "blank": CLOCK_REASON_BLANK_THRESHOLD,
    "bits": THROTTLE_FLAG_BITS,
  }


def _with_clause(section: str) -> tuple[str, dict[str, Any]]:
  """
  ``WITH`` clause through ``jm`` (job-bucket rows with pivoted metrics).

  For ``indicators`` the clause also defines ``jx`` and ``jm`` carries the
  throttle mask columns.

  Args:
    section (str): Section name.

  Returns:
    tuple[str, dict[str, Any]]: SQL prefix and metric parameters.

  Examples:
    >>> sql, _p = _with_clause("machine_use")
    >>> sql.startswith("WITH")
    True
  """
  pivot, params = _metric_pivot_sql(_SECTION_ALIASES[section])
  joined = "SELECT jb.*, m.* FROM jb LEFT JOIN m ON m.mjid = jb.jid"
  if section == "indicators":
    tail = f"jm0 AS ({joined}), {_indicator_cte()}, jm AS (SELECT * FROM jx)"
  else:
    tail = f"jm AS ({joined})"
  return f"WITH {_BASE_CTE}, {pivot}, {tail} ", params


def _aggregate_rows(
  section: str, params: dict[str, Any]
) -> dict[int, dict[str, Any]]:
  """
  Per-bucket aggregates of a section, keyed by 1-based bucket ordinal.

  Args:
    section (str): Section name (key of ``_ROW_SQL``).
    params (dict[str, Any]): Bucket parameters.

  Returns:
    dict[int, dict[str, Any]]: Aggregates per bucket that has jobs.

  Examples:
    >>> _aggregate_rows("summary", {})  # doctest: +SKIP
    {1: {'jobs': 3, ...}}
  """
  with_sql, metric_params = _with_clause(section)
  cols = ", ".join(
    f"{sql} AS {name}" for name, sql in _ROW_SQL[section].items()
  )
  rows = _query(
    with_sql + f"SELECT jm.ord, {cols} FROM jm GROUP BY jm.ord",
    {**params, **metric_params},
  )
  return {int(r.pop("ord")): r for r in rows}


def _distinct_hosts(params: dict[str, Any]) -> dict[int, int]:
  """
  Distinct hosts with a running job per bucket (short and FQDN forms once).

  Args:
    params (dict[str, Any]): Bucket parameters.

  Returns:
    dict[int, int]: Host count per bucket ordinal (a bucket without a
    running job is absent); ordinal 0 holds the count over the whole window.

  Examples:
    >>> _distinct_hosts({})  # doctest: +SKIP
    {0: 984, 1: 295}
  """
  host = "split_part(lower(h), '.', 1)"
  rows = _query(
    f"WITH {_BASE_CTE} SELECT COALESCE(jb.ord, 0) AS ord,"
    f" COUNT(DISTINCT {host}) AS hosts"
    " FROM jb CROSS JOIN LATERAL unnest(jb.host_list) AS h"
    " WHERE jb.frac > 0 GROUP BY ROLLUP (jb.ord)",
    params,
  )
  return {int(r["ord"]): int(r["hosts"]) for r in rows}


def _series(section: str, rows: list[dict[str, Any]]) -> list[dict[str, str]]:
  """
  Table series of a section that hold at least one value.

  Args:
    section (str): Section name (key of ``_FIELDS``).
    rows (list[dict[str, Any]]): Wire rows.

  Returns:
    list[dict[str, str]]: ``{key, label, units}`` per present series.

  Examples:
    >>> _series("precision", [{"cpu_fp64_instr": 1.0}])[0]["key"]
    'cpu_fp64_instr'
  """
  return [
    {"key": key, "label": label, "units": units}
    for key, label, units in _FIELDS[section]
    if any(r.get(key) is not None for r in rows)
  ]


def _missing_note(section: str, rows: list[dict[str, Any]]) -> list[str]:
  """
  A note naming the section's series with no value in the window.

  Args:
    section (str): Section name.
    rows (list[dict[str, Any]]): Wire rows.

  Returns:
    list[str]: Zero or one note.

  Examples:
    >>> _missing_note("machine_use", [])[0].startswith("No data")
    True
  """
  present = {s["key"] for s in _series(section, rows)}
  missing = [label for key, label, _u in _FIELDS[section] if key not in present]
  if not missing:
    return []
  return [
    "No data in this window (metric not computed for these jobs yet, or "
    "not measured on this system): " + ", ".join(missing) + "."
  ]


def _base_row(bucket: Bucket, agg: dict[str, Any]) -> dict[str, Any]:
  """
  Bucket identity fields plus job count and node-hours.

  Args:
    bucket (Bucket): The bucket.
    agg (dict[str, Any]): Its aggregates (empty when no job overlaps it).

  Returns:
    dict[str, Any]: Wire row prefix.

  Examples:
    >>> tz = ZoneInfo("UTC")
    >>> b = build_buckets(
    ...   datetime(2026, 1, 1, tzinfo=tz),
    ...   datetime(2026, 1, 2, tzinfo=tz),
    ...   "day",
    ...   tz,
    ... )[0]
    >>> _base_row(b, {})["jobs"]
    0
  """
  return {
    "bucket_start": bucket.nominal_start.isoformat(),
    "bucket_end": bucket.end.astimezone(
      bucket.nominal_start.tzinfo
    ).isoformat(),
    "label": bucket.label,
    "partial": bucket.partial,
    "hours": _round(bucket.hours),
    "jobs": int(agg.get("jobs") or 0),
    "node_hours": _round(agg.get("node_hours") or 0.0),
  }


def _value_rows(
  section: str, buckets: list[Bucket], aggs: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
  """
  Wire rows of a section: bucket fields plus every rounded aggregate.

  Args:
    section (str): Section name.
    buckets (list[Bucket]): Window buckets.
    aggs (dict[int, dict[str, Any]]): Aggregates by bucket ordinal.

  Returns:
    list[dict[str, Any]]: One row per bucket (empty buckets included).

  Examples:
    >>> _value_rows("precision", [], {})
    []
  """
  out = []
  for ordinal, bucket in enumerate(buckets, start=1):
    agg = aggs.get(ordinal, {})
    row = _base_row(bucket, agg)
    for name, sql in _ROW_SQL[section].items():
      if name in row:
        continue
      value = agg.get(name)
      # Counts are 0, never null, in a bucket no job overlaps.
      row[name] = int(value or 0) if sql.startswith("COUNT(") else _round(value)
    out.append(row)
  return out


def _cap_percent(value: float | None) -> float | None:
  """
  Cap a per-GPU utilization mean at 100 (devices without util rows).

  Args:
    value (float | None): Percent or None.

  Returns:
    float | None: ``min(value, 100)`` or None.

  Examples:
    >>> _cap_percent(104.2), _cap_percent(None)
    (100.0, None)
  """
  return None if value is None else min(float(value), 100.0)


def _plot(model: Any) -> dict[str, Any] | None:
  """
  Bokeh ``json_item`` of a model, or None without a model.

  Args:
    model (Any): Bokeh model or None.

  Returns:
    dict[str, Any] | None: Embed payload.

  Examples:
    >>> _plot(None) is None
    True
  """
  return None if model is None else json_item(model)


_PRORATION_NOTE = (
  "Node-hours, energy and counters of a job are split over the buckets its "
  "run overlaps, in proportion to the overlap (uniform power assumed)."
)


def _summary(ctx: dict[str, Any]) -> dict[str, Any]:
  """
  Window totals (one pseudo-bucket spanning the whole window).

  Args:
    ctx (dict[str, Any]): Window context from ``_compute``.

  Returns:
    dict[str, Any]: ``{"totals": ...}``.

  Examples:
    >>> _summary({})  # doctest: +SKIP
  """
  params = _bucket_params(
    [Bucket(ctx["ws"], ctx["ws"], ctx["we"], "window", False)],
    ctx["ws"],
    ctx["we"],
  )
  agg = _aggregate_rows("summary", params).get(1, {})
  hosts = _distinct_hosts(params)
  return {
    "totals": {
      "jobs": int(agg.get("jobs") or 0),
      "node_hours": _round(agg.get("node_hours") or 0.0),
      "energy_kwh": _round(agg.get("energy_kwh")),
      "energy_coverage_pct": _round(agg.get("energy_coverage_pct")),
      "mean_node_power_w": _round(agg.get("mean_node_power_w")),
      "cpu_allocation_use_pct": _round(agg.get("cpu_allocation_use_pct")),
      "gpu_util_pct": _round(_cap_percent(agg.get("gpu_util_pct"))),
      "gpu_active_pct": _round(agg.get("gpu_active_pct")),
      "distinct_hosts": hosts.get(0, 0),
    }
  }


def _energy_efficiency(ctx: dict[str, Any]) -> dict[str, Any]:
  """
  Per-bucket energy, power, FLOP per Wh, allocation use and GPU use.

  Args:
    ctx (dict[str, Any]): Window context from ``_compute``.

  Returns:
    dict[str, Any]: ``rows``, ``series``, ``plot`` and ``notes``.

  Examples:
    >>> _energy_efficiency({})  # doctest: +SKIP
  """
  section = "energy_efficiency"
  rows = _value_rows(
    section, ctx["buckets"], _aggregate_rows(section, ctx["params"])
  )
  for row in rows:
    row["gpu_util_pct"] = _cap_percent(row["gpu_util_pct"])
  notes = [
    _PRORATION_NOTE,
    "GPU GFLOP per Wh is estimated from GPU pipe duty cycles, not counted.",
    "CPU and GPU GFLOP per Wh are total GFLOP over total CPU or GPU energy "
    "(each job weighted by its own CPU or GPU energy); node GFLOP per Wh is "
    "weighted by node energy.",
    "CPU and GPU GFLOP per Wh leave out jobs on nodes that report one "
    "combined CPU+GPU module power (GH200); node GFLOP per Wh (CPU plus "
    "estimated GPU GFLOP over the whole node energy) includes them.",
    "GPU utilization is per GPU: summed device utilization over the job's "
    "GPU count, weighted by GPU-hours.",
    *_missing_note(section, rows),
  ]
  return {
    "rows": rows,
    "series": _series(section, rows),
    "plot": _plot(pep.energy_efficiency_figure(rows)),
    "notes": notes,
  }


def _machine_use(ctx: dict[str, Any]) -> dict[str, Any]:
  """
  Per-bucket distinct hosts, lower-bound capacity and machine use.

  Machine use is allocated node-hours over (distinct hosts x bucket hours),
  capped at 100; ``over_capacity`` marks buckets whose raw ratio exceeded
  100 (shared-node jobs each count their node-hours).

  Args:
    ctx (dict[str, Any]): Window context from ``_compute``.

  Returns:
    dict[str, Any]: ``rows``, ``series``, ``plot`` and ``notes``.

  Examples:
    >>> _machine_use({})  # doctest: +SKIP
  """
  section = "machine_use"
  aggs = _aggregate_rows(section, ctx["params"])
  hosts = _distinct_hosts(ctx["params"])
  rows = _value_rows(section, ctx["buckets"], aggs)
  for ordinal, (row, bucket) in enumerate(
    zip(rows, ctx["buckets"], strict=True), start=1
  ):
    n_hosts = hosts.get(ordinal, 0)
    capacity = n_hosts * bucket.hours
    raw = 100.0 * row["node_hours"] / capacity if capacity > 0 else None
    row["distinct_hosts"] = n_hosts
    row["capacity_node_hours"] = _round(capacity)
    row["machine_use_raw_pct"] = _round(raw)
    row["machine_use_pct"] = _round(None if raw is None else min(raw, 100.0))
    row["over_capacity"] = raw is not None and raw > 100.0
  notes = [
    "Capacity counts the distinct hosts that ran a job in the bucket "
    "(short and fully qualified names count once). Idle nodes are not "
    "seen, so capacity is a lower bound and machine use an upper bound.",
    _PRORATION_NOTE,
  ]
  if any(r["over_capacity"] for r in rows):
    notes.append(
      "Buckets marked over capacity had shared-node jobs whose node-hours "
      "add up to more than the hosts' hours; machine use is capped at 100%."
    )
  return {
    "rows": rows,
    "series": _series(section, rows),
    "plot": _plot(pep.machine_use_figure(rows)),
    "notes": notes + _missing_note(section, rows),
  }


def _precision(ctx: dict[str, Any]) -> dict[str, Any]:
  """
  Per-bucket energy-weighted CPU instruction and GPU pipe mix.

  Args:
    ctx (dict[str, Any]): Window context from ``_compute``.

  Returns:
    dict[str, Any]: ``rows``, ``series``, ``plot`` and ``notes``.

  Examples:
    >>> _precision({})  # doctest: +SKIP
  """
  section = "precision"
  rows = _value_rows(
    section, ctx["buckets"], _aggregate_rows(section, ctx["params"])
  )
  notes = [
    "Each value is the energy-weighted mean of the per-job metric; the "
    "chart shows each series' share of the bucket's summed activity.",
    "Each series averages only the jobs that report that metric, so the "
    "series in one bucket can come from different jobs (a CPU-only job "
    "adds to the CPU instruction series, not to the GPU pipe series).",
    *_missing_note(section, rows),
  ]
  return {
    "rows": rows,
    "series": _series(section, rows),
    "plot": _plot(pep.precision_mix_figure(rows)),
    "notes": notes,
  }


def _flag_rows(
  ctx: dict[str, Any], with_sql: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
  """
  Jobs and energy per bucket and decoded DCGM clock event reason.

  Args:
    ctx (dict[str, Any]): Window context from ``_compute``.
    with_sql (str): Indicators ``WITH`` clause.
    params (dict[str, Any]): Query parameters.

  Returns:
    list[dict[str, Any]]: Rows for flags with at least one job.

  Examples:
    >>> _flag_rows({}, "", {})  # doctest: +SKIP
  """
  flags = [
    (b, label)
    for b, label in DCGM_CLOCK_THROTTLE_REASON_FLAGS
    if b & THROTTLE_FLAG_BITS
  ]
  found = _query(
    with_sql + "SELECT jm.ord, f.bit, COUNT(*) AS jobs,"
    f" {_ENERGY_SQL} AS energy_kwh,"
    " COUNT(*) FILTER (WHERE jm.src = 'max') AS fallback_jobs"
    " FROM jm CROSS JOIN unnest(%(flag_bits)s::bigint[]) AS f(bit)"
    " WHERE (jm.mask & f.bit) <> 0 GROUP BY jm.ord, f.bit"
    " ORDER BY jm.ord, f.bit",
    {**params, "flag_bits": [b for b, _l in flags]},
  )
  labels = dict(flags)
  out = []
  for r in found:
    bucket = ctx["buckets"][int(r["ord"]) - 1]
    out.append(
      {
        "bucket_start": bucket.nominal_start.isoformat(),
        "label": bucket.label,
        "flag": int(r["bit"]),
        "flag_label": labels[int(r["bit"])],
        "jobs": int(r["jobs"]),
        "energy_kwh": _round(r["energy_kwh"]),
        "fallback_jobs": int(r["fallback_jobs"]),
      }
    )
  return out


def _top_jobs(with_sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
  """
  The ``TOP_JOBS_LIMIT`` window jobs with the most energy (whole job).

  Args:
    with_sql (str): Indicators ``WITH`` clause.
    params (dict[str, Any]): Query parameters (needs the efficiency metric
      parameters too).

  Returns:
    list[dict[str, Any]]: Job rows, most energy first.

  Examples:
    >>> _top_jobs("", {})  # doctest: +SKIP
  """
  extra = (
    "npw",
    "cpuusage",
    "gpuutil",
    "cpu_gflop_per_wh",
    "gpu_gflop_per_wh",
    "node_gflop_per_wh",
    "cpu_energy_wh",
    "gpu_energy_wh",
  )
  pivot, pivot_params = _metric_pivot_sql(
    tuple(dict.fromkeys((*_INDICATOR_ALIASES, *extra)))
  )
  rows = _query(
    f"WITH {_BASE_CTE}, {pivot} SELECT j.jid, j.username, j.start_time,"
    " j.end_time, j.nhosts, j.ncores, j.node_hrs, m.*,"
    f" {_throttle_mask_sql('m', 'max_fallback')}"
    " FROM j JOIN m ON m.mjid = j.jid WHERE m.wh IS NOT NULL"
    " ORDER BY m.wh DESC, j.jid LIMIT %(top_n)s",
    {**params, **pivot_params, "top_n": TOP_JOBS_LIMIT},
  )
  out = []
  for r in rows:
    ncores = r["ncores"] or 0
    gpucount = r["gpucount"] or 0
    out.append(
      {
        "jid": r["jid"],
        "username": r["username"],
        "start_time": r["start_time"].isoformat(),
        "end_time": r["end_time"].isoformat(),
        "nhosts": r["nhosts"],
        "node_hours": _round(r["node_hrs"]),
        "energy_kwh": _round(r["wh"] / 1000.0),
        "cpu_energy_kwh": _kwh(r["cpu_energy_wh"]),
        "gpu_energy_kwh": _kwh(r["gpu_energy_wh"]),
        "mean_node_power_w": _round(r["npw"]),
        "cpu_allocation_use_pct": _round(
          100.0 * r["cpuusage"] / ncores
          if r["cpuusage"] is not None and ncores > 0
          else None
        ),
        "gpu_util_pct": _round(
          _cap_percent(r["gpuutil"] / gpucount)
          if r["gpuutil"] is not None and gpucount > 0
          else None
        ),
        "cpu_gflop_per_wh": _round(r["cpu_gflop_per_wh"]),
        "gpu_gflop_per_wh": _round(r["gpu_gflop_per_wh"]),
        "node_gflop_per_wh": _round(r["node_gflop_per_wh"]),
        "throttle_mask": None if r["mask"] is None else int(r["mask"]),
        "throttle_flags": decode_clock_reasons(r["mask"]),
        "throttle_source": r["src"],
      }
    )
  return out


def _sentinels(params: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
  """
  Monitor read-failure runs per (type, code) overlapping the window.

  Args:
    params (dict[str, Any]): Query parameters with ``ws`` / ``we``.

  Returns:
    tuple[list[dict[str, Any]], int]: Rows (most runs first) and the count
    of distinct reporting hosts.

  Examples:
    >>> _sentinels({})  # doctest: +SKIP
  """
  window = "start_time < %(we)s AND end_time > %(ws)s"
  rows = _query(
    "SELECT type, code, COUNT(*) AS runs,"
    " COUNT(DISTINCT split_part(lower(host), '.', 1)) AS hosts,"
    " MIN(start_time) AS first_start, MAX(end_time) AS last_end"
    f" FROM host_sentinel_summary WHERE {window}"
    " GROUP BY type, code ORDER BY runs DESC, type, code",
    params,
  )
  total = _query(
    "SELECT COUNT(DISTINCT split_part(lower(host), '.', 1)) AS hosts"
    f" FROM host_sentinel_summary WHERE {window}",
    params,
  )
  out = []
  for r in rows:
    entry = monitor_sentinel.lookup(int(r["code"]))
    out.append(
      {
        "type": r["type"],
        "code": int(r["code"]),
        "code_name": entry.slug,
        "description": entry.description,
        "runs": int(r["runs"]),
        "hosts": int(r["hosts"]),
        "first_start": r["first_start"].isoformat(),
        "last_end": r["last_end"].isoformat(),
      }
    )
  return out, int(total[0]["hosts"]) if total else 0


def _indicators(ctx: dict[str, Any]) -> dict[str, Any]:
  """
  GPU clock event reasons, throttle time shares, PCIe replays, read-failure
  runs and the top-energy jobs.

  Args:
    ctx (dict[str, Any]): Window context from ``_compute``.

  Returns:
    dict[str, Any]: ``rows``, ``series``, ``plot``, ``notes``,
    ``flag_rows``, ``sentinel_rows``, ``sentinel_host_count`` and
    ``top_jobs``.

  Examples:
    >>> _indicators({})  # doctest: +SKIP
  """
  section = "indicators"
  with_sql, metric_params = _with_clause(section)
  params = {**ctx["params"], **metric_params}
  rows = _value_rows(
    section, ctx["buckets"], _aggregate_rows(section, ctx["params"])
  )
  flag_rows = _flag_rows(ctx, with_sql, params)
  sentinel_rows, sentinel_hosts = _sentinels(ctx["params"])
  notes = [
    "Clock event reasons are the DCGM flags Job Detail decodes, NVIDIA GPUs "
    "only; GPU idle is not counted. A job counts once per flag it ever set.",
    "Time shares are energy-weighted means of the share of GPU samples with "
    "the flag set.",
  ]
  fallback = sum(r["fallback_source_jobs"] or 0 for r in rows)
  if fallback:
    notes.append(
      f"{fallback} job-bucket rows have no OR-ed reason mask yet (not "
      "recomputed); their flags come from max_gpu_clock_event_reasons, "
      "which can miss flags that were never set in the same sample as the "
      "largest one."
    )
  notes.append(
    f"Read-failure runs come from {sentinel_hosts} reporting host(s): only "
    "hosts on a monitor build that emits value sentinels appear."
  )
  notes.extend(_missing_note(section, rows))
  return {
    "rows": rows,
    "series": _series(section, rows),
    "plot": _plot(
      pep.indicator_figure([b.label for b in ctx["buckets"]], flag_rows)
    ),
    "notes": notes,
    "flag_rows": flag_rows,
    "sentinel_rows": sentinel_rows,
    "sentinel_host_count": sentinel_hosts,
    "top_jobs": _top_jobs(with_sql, params),
  }


_SECTION_BUILDERS = {
  "summary": _summary,
  "energy_efficiency": _energy_efficiency,
  "machine_use": _machine_use,
  "precision": _precision,
  "indicators": _indicators,
}


def compute_power_efficiency_section(
  section: str, bucket_requested: str, days: int, now: datetime
) -> dict[str, Any]:
  """
  Build one section's response body (uncached).

  Args:
    section (str): One of ``SECTIONS``.
    bucket_requested (str): One of ``BUCKET_CHOICES``.
    days (int): Clamped window length.
    now (datetime): Aware window end.

  Returns:
    dict[str, Any]: Envelope plus the section's fields.

  Examples:
    >>> compute_power_efficiency_section(  # doctest: +SKIP
    ...   "summary", "auto", 7, timezone.now()
    ... )["bucket"]
    'day'
  """
  tz = ZoneInfo(settings.TIME_ZONE)
  bucket = resolve_bucket(bucket_requested, days)
  window_start = now - timedelta(days=days)
  buckets = build_buckets(window_start, now, bucket, tz)
  ctx = {
    "ws": window_start,
    "we": now,
    "buckets": buckets,
    "params": _bucket_params(buckets, window_start, now),
  }
  return {
    "section": section,
    "days": days,
    "bucket": bucket,
    "bucket_requested": bucket_requested,
    "window_start": window_start.astimezone(tz).isoformat(),
    "window_end": now.astimezone(tz).isoformat(),
    "timezone": settings.TIME_ZONE,
    **_SECTION_BUILDERS[section](ctx),
  }


def invalidate_power_efficiency_cache() -> None:
  """
  Delete every cached section response of ``GET /api/power_efficiency/``.

  Builds each key the view can store (every section, every bucket the view
  resolves, every clamped ``days``) with ``make_cache_key`` and deletes them
  in one ``delete_many``.

  Returns:
    None

  Examples:
    >>> invalidate_power_efficiency_cache()  # doctest: +SKIP
  """
  keys = {
    make_cache_key(CACHE_KEY_PREFIX, section, resolve_bucket(bucket, d), d)
    for section in SECTIONS
    for bucket in BUCKET_CHOICES
    for d in range(1, MAX_DAYS + 1)
  }
  cache.delete_many(sorted(keys))


@POWER_EFFICIENCY_SCHEMA
@api_view(["GET"])
@throttle_classes([ExpensiveReadThrottle])
def power_efficiency(request: Any) -> Any:
  """
  Staff-only page data: one section of the power and efficiency rollup.

  Query: ``section`` (required, one of ``SECTIONS``), ``bucket`` (default
  ``auto``), ``days`` (default ``DEFAULT_DAYS``, clamped to
  ``[1, MAX_DAYS]``). 401 anonymous, 403 non-staff, 400 for an unknown
  section or bucket (the body lists the allowed values), 503 when the
  database query fails.

  Args:
    request (Any): DRF request.

  Returns:
    Any: DRF ``Response``.

  Examples:
    >>> power_efficiency(None)  # doctest: +SKIP
  """
  err = _require_staff(request)
  if err is not None:
    return err
  section = (request.GET.get("section") or "").strip()
  bucket_requested = (request.GET.get("bucket") or "auto").strip()
  if section not in SECTIONS:
    return Response(
      {"error": "Invalid section", "allowed": list(SECTIONS)},
      status=status.HTTP_400_BAD_REQUEST,
    )
  if bucket_requested not in BUCKET_CHOICES:
    return Response(
      {"error": "Invalid bucket", "allowed": list(BUCKET_CHOICES)},
      status=status.HTTP_400_BAD_REQUEST,
    )
  days = clamp_days(request.GET.get("days"))
  now = timezone.now()
  key = make_cache_key(
    CACHE_KEY_PREFIX,
    section,
    resolve_bucket(bucket_requested, days),
    days,
  )
  try:
    body = cached_orm(
      key,
      get_site_content_cache_timeout(),
      lambda: compute_power_efficiency_section(
        section, bucket_requested, days, now
      ),
    )
  except DatabaseError:
    logger.exception(
      "power_efficiency section=%s bucket=%s days=%s query failed",
      section,
      bucket_requested,
      days,
    )
    return Response(
      {"error": "Section query failed; retry", "section": section},
      status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )
  return Response({**body, "bucket_requested": bucket_requested})

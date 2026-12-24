"""
Forecasts of the archive filesystem: time to data loss, sealed-archive growth.

Time to data loss: samples are lost once the broker blocks publishers (free
space below its ``disk_free_limit``, the ``broker_limit`` tier) for longer
than the node spools last. While free space falls the estimate is the time to
the broker limit at the measured rate plus the node spool time; below the
limit it is the spool time left, unless free space rises fast enough to pass
the limit first. Free space that holds or rises above the limit has no
estimate.

Node spool time: the smallest value the nodes report, which listend writes to
``LISTEND_SPOOL_SIDECAR``; without a fresh report ``NODE_SPOOL_DEFAULT_S``,
counted down from the time free space first fell below the broker limit.

Sealed archives are never removed, so they fill the filesystem in time:
``sealed_full_days`` is the space above the pressure line that sealed days do
not hold yet, divided by the mean sealed size of the newest days.

``forecast_token`` runs with the space ledger, logs one ERROR line per
``ALERT_LOG_INTERVAL_S`` while an alert holds, and writes
``SPACE_ALERT_SIDECAR``, which the Admin Monitor page reads.

Attributes:
  NODE_SPOOL_DEFAULT_S: Spool time assumed for nodes that report none.
  LOSS_ALERT_S: Alert when the estimated time to data loss is below this.
  SEALED_ALERT_DAYS: Alert when sealed days fill the filesystem within this
    many days.
  SEALED_GROWTH_DAYS: Newest sealed days averaged for the growth rate.
  SEALED_MIN_DAYS: No sealed forecast with fewer sealed days.
  FREE_SAMPLE_KEEP_S: Free-space samples older than this are dropped.
  FREE_SAMPLE_MIN_SPAN_S: No rate until the samples span this long.
  ALERT_LOG_INTERVAL_S: At most one ERROR line per alert kind in this time.
  ALERT_STALE_S: A sidecar older than this no longer describes the site.
  SPOOL_REPORT_FRESH_S: A listend spool report older than this is ignored.
  LISTEND_SPOOL_SIDECAR: Basename of listend's spool report in
    ``archive_dir``.
  SPACE_ALERT_SIDECAR: Basename of the forecast sidecar in ``archive_dir``.
  SIDECAR_VERSION: Version of both sidecar payloads.
  ARCHIVE_SPACE_ALERT_KINDS: ``ACTION_REQUIRED kind=`` values.
  action_required_tag: ``ACTION_REQUIRED kind=<kind> `` prefix.
  _SEALED_NAME_RE: Sealed daily archive names.
  _LOCK: Guards the module state.
  _FREE_SAMPLES: ``(monotonic time, free bytes)`` samples.
  _LAST_ALERT_LOG: Alert kind -> monotonic time of its last ERROR line.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import statistics
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any

from hpcperfstats.dbload.lib import archive_space_budget as budget
from hpcperfstats.dbload.lib.daemon_telemetry import make_action_required_tag
from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.sync_timedb_persistence import _save_json_atomic

NODE_SPOOL_DEFAULT_S = 48 * 3600.0
LOSS_ALERT_S = 24 * 3600.0
SEALED_ALERT_DAYS = 30.0
SEALED_GROWTH_DAYS = 14
SEALED_MIN_DAYS = 3
FREE_SAMPLE_KEEP_S = 2 * 3600.0
FREE_SAMPLE_MIN_SPAN_S = 900.0
ALERT_LOG_INTERVAL_S = 3600.0
ALERT_STALE_S = 2 * 3600.0
SPOOL_REPORT_FRESH_S = 600.0
LISTEND_SPOOL_SIDECAR = ".listend_spool_headroom.json"
SPACE_ALERT_SIDECAR = ".sync_timedb_space_alert.json"
SIDECAR_VERSION = 1
ARCHIVE_SPACE_ALERT_KINDS = ("archive_data_loss_near", "sealed_archive_full")
action_required_tag = make_action_required_tag(ARCHIVE_SPACE_ALERT_KINDS)
_SEALED_NAME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\.tar\.(?:zst|gz)")
_LOCK = threading.Lock()
_FREE_SAMPLES: deque[tuple[float, int]] = deque()
_LAST_ALERT_LOG: dict[str, float] = {}


@dataclass(frozen=True)
class Forecast:
  """
  One forecast of the archive filesystem.

  Attributes:
    at: Unix time it was computed.
    free_bytes: Free bytes.
    free_rate: Change of free space in bytes per second (negative while it
      falls), or None until measured.
    reclaim_per_h: Bytes freed per hour: the measured inflow plus the change
      of free space, or None until both are measured.
    node_spool_s: Node spool time the loss estimate uses.
    node_spool_reported: Whether nodes reported that time.
    blocked_since: Unix time free space fell below the broker limit, or
      None above it.
    loss_s: Estimated seconds until samples are lost, or None when free
      space is not heading there.
    sealed_full_days: Days until sealed days fill the filesystem, or None
      with fewer than ``SEALED_MIN_DAYS`` sealed days.
    alerts: ``ARCHIVE_SPACE_ALERT_KINDS`` that hold.
  """

  at: float
  free_bytes: int
  free_rate: float | None
  reclaim_per_h: float | None
  node_spool_s: float
  node_spool_reported: bool
  blocked_since: float | None
  loss_s: float | None
  sealed_full_days: float | None
  alerts: tuple[str, ...]


def read_sidecar(
  archive_dir: str, name: str, max_age_s: float, now: float
) -> dict[str, Any] | None:
  """
  Return a sidecar payload, or None when it is absent, broken or old.

  Args:
    archive_dir (str): Raw archive directory.
    name (str): Sidecar basename.
    max_age_s (float): Oldest accepted ``at``.
    now (float): Unix time.

  Returns:
    dict[str, Any] | None: The payload.

  Examples:
    >>> read_sidecar("/nonexistent", "x.json", 1.0, 0.0) is None
    True
  """
  try:
    with open(os.path.join(archive_dir, name), encoding="utf-8") as fh:
      doc = json.load(fh)
    if doc["version"] != SIDECAR_VERSION or now - doc["at"] > max_age_s:
      return None
  except OSError, ValueError, TypeError, KeyError:
    return None
  return doc


def write_sidecar(archive_dir: str, name: str, payload: dict[str, Any]) -> None:
  """
  Write a sidecar (temp and rename); a failed write is ignored.

  The next pass writes again, and a reader drops a sidecar by its age.

  Args:
    archive_dir (str): Raw archive directory.
    name (str): Sidecar basename.
    payload (dict[str, Any]): Fields; ``at`` (unix time) is required.

  Returns:
    None

  Examples:
    >>> write_sidecar("/nonexistent", "x.json", {"at": 0.0})
  """
  if not os.path.isdir(archive_dir):
    return
  with contextlib.suppress(OSError):
    _save_json_atomic(
      os.path.join(archive_dir, name), {"version": SIDECAR_VERSION, **payload}
    )


def _free_rate(free: int, mono: float) -> float | None:
  """
  Record one free-space sample and return the rate over the kept samples.

  Args:
    free (int): Free bytes now.
    mono (float): Monotonic time.

  Returns:
    float | None: Bytes per second between the oldest and newest sample, or
    None until they span ``FREE_SAMPLE_MIN_SPAN_S``.

  Examples:
    >>> reset_for_tests()
    >>> _free_rate(100, 0.0) is None
    True
    >>> _free_rate(100 - 1800, 1800.0)
    -1.0
  """
  with _LOCK:
    _FREE_SAMPLES.append((mono, free))
    while mono - _FREE_SAMPLES[0][0] > FREE_SAMPLE_KEEP_S:
      _FREE_SAMPLES.popleft()
    start, first = _FREE_SAMPLES[0]
  span = mono - start
  return (free - first) / span if span >= FREE_SAMPLE_MIN_SPAN_S else None


def loss_estimate_s(
  free: int, broker_limit: int, rate: float | None, spool_s: float
) -> float | None:
  """
  Return the seconds until samples are lost, or None when not heading there.

  Args:
    free (int): Free bytes.
    broker_limit (int): Free bytes below which the broker blocks nodes.
    rate (float | None): Change of free space in bytes per second.
    spool_s (float): Seconds the node spools last once nodes are blocked.

  Returns:
    float | None: Seconds.

  Examples:
    >>> loss_estimate_s(1000, 100, -1.0, 50.0)
    950.0
    >>> loss_estimate_s(1000, 100, 1.0, 50.0) is None
    True
    >>> loss_estimate_s(90, 100, 1.0, 50.0) is None
    True
    >>> loss_estimate_s(90, 100, 0.1, 50.0)
    50.0
  """
  rate = rate or 0.0
  if free > broker_limit:
    return (free - broker_limit) / -rate + spool_s if rate < 0 else None
  if rate > 0 and (broker_limit - free) / rate < spool_s:
    return None
  return max(0.0, spool_s)


def sealed_full_days(
  daily_dir: str, size: int, pressure_line: int
) -> float | None:
  """
  Return the days until sealed days fill the filesystem to its pressure line.

  Args:
    daily_dir (str): Daily archive directory.
    size (int): Filesystem size in bytes.
    pressure_line (int): Free bytes below which growth freezes.

  Returns:
    float | None: Days, or None with fewer than ``SEALED_MIN_DAYS`` sealed
    days or an unreadable directory.

  Examples:
    >>> sealed_full_days("/nonexistent", 10, 1) is None
    True
  """
  by_day: dict[str, int] = {}
  try:
    with os.scandir(daily_dir) as entries:
      for entry in entries:
        match = _SEALED_NAME_RE.fullmatch(entry.name)
        if match:
          with contextlib.suppress(FileNotFoundError):
            day = match.group(1)
            by_day[day] = by_day.get(day, 0) + entry.stat().st_size
  except OSError:
    return None
  newest = [by_day[day] for day in sorted(by_day)[-SEALED_GROWTH_DAYS:]]
  if len(newest) < SEALED_MIN_DAYS or not any(newest):
    return None
  room = size - pressure_line - sum(by_day.values())
  return max(0.0, room / statistics.fmean(newest))


def _node_spool(
  archive_dir: str, blocked_since: float | None, now: float
) -> tuple[float, bool]:
  """
  Return the node spool time left and whether nodes reported it.

  Args:
    archive_dir (str): Raw archive directory.
    blocked_since (float | None): Unix time the broker limit was crossed.
    now (float): Unix time.

  Returns:
    tuple[float, bool]: Seconds, and True for a fresh report.

  Examples:
    >>> _node_spool("/nonexistent", None, 0.0)
    (172800.0, False)
    >>> _node_spool("/nonexistent", 100.0, 3700.0)
    (169200.0, False)
  """
  doc = read_sidecar(
    archive_dir, LISTEND_SPOOL_SIDECAR, SPOOL_REPORT_FRESH_S, now
  )
  if doc is not None and doc.get("left_min_s") is not None:
    return max(0.0, float(doc["left_min_s"]) - (now - doc["at"])), True
  waited = 0.0 if blocked_since is None else now - blocked_since
  return max(0.0, NODE_SPOOL_DEFAULT_S - waited), False


def compute_forecast(
  daily_dir: str,
  archive_dir: str,
  *,
  now: float | None = None,
  mono: float | None = None,
) -> Forecast | None:
  """
  Compute one forecast and record its free-space sample.

  Args:
    daily_dir (str): Daily archive directory.
    archive_dir (str): Raw archive directory (sidecars).
    now (float | None): Unix time (injectable for tests).
    mono (float | None): Monotonic time (injectable for tests).

  Returns:
    Forecast | None: None when the filesystem cannot be measured.

  Examples:
    >>> compute_forecast("/nonexistent/x", "/nonexistent") is None
    True
  """
  now = time.time() if now is None else now
  mono = time.monotonic() if mono is None else mono
  tiers = budget.tiers(daily_dir)
  free = budget.free_bytes(daily_dir)
  if tiers is None or free is None:
    return None
  rate = _free_rate(free, mono)
  blocked_since = None
  if free <= tiers.broker_limit:
    last = read_sidecar(archive_dir, SPACE_ALERT_SIDECAR, float("inf"), now)
    blocked_since = (last or {}).get("blocked_since") or now
  spool_s, reported = _node_spool(archive_dir, blocked_since, now)
  loss = loss_estimate_s(free, tiers.broker_limit, rate, spool_s)
  full = sealed_full_days(daily_dir, tiers.size, tiers.pressure_line)
  reclaim = None
  if rate is not None and tiers.inflow_per_day is not None:
    reclaim = max(0.0, tiers.inflow_per_day / 24 + rate * 3600)
  holds = (
    loss is not None and loss < LOSS_ALERT_S,
    full is not None and full < SEALED_ALERT_DAYS,
  )
  return Forecast(
    at=now,
    free_bytes=free,
    free_rate=rate,
    reclaim_per_h=reclaim,
    node_spool_s=spool_s,
    node_spool_reported=reported,
    blocked_since=blocked_since,
    loss_s=loss,
    sealed_full_days=full,
    alerts=tuple(
      kind
      for kind, hold in zip(ARCHIVE_SPACE_ALERT_KINDS, holds, strict=True)
      if hold
    ),
  )


def _tokens(fc: Forecast) -> str:
  """
  Format a forecast as census tokens.

  Args:
    fc (Forecast): The forecast.

  Returns:
    str: `` loss_eta_h= node_spool_h= reclaim_per_h= sealed_full_days=``
    (``-`` for a value that is None).

  Examples:
    >>> _tokens(Forecast(0, 0, None, None, 7200, False, None, None, 9.6, ()))
    ' loss_eta_h=- node_spool_h=2.0 reclaim_per_h=- sealed_full_days=9'
  """
  loss = "-" if fc.loss_s is None else f"{fc.loss_s / 3600:.1f}"
  reclaim = (
    "-"
    if fc.reclaim_per_h is None
    else budget.format_bytes(round(fc.reclaim_per_h))
  )
  full = "-" if fc.sealed_full_days is None else str(int(fc.sealed_full_days))
  return (
    f" loss_eta_h={loss} node_spool_h={fc.node_spool_s / 3600:.1f}"
    f" reclaim_per_h={reclaim} sealed_full_days={full}"
  )


def forecast_token(
  daily_dir: str,
  archive_dir: str,
  *,
  now: float | None = None,
  mono: float | None = None,
  log_fn: Any = log_print,
) -> str:
  """
  Compute, publish and format the forecast for the census line.

  Args:
    daily_dir (str): Daily archive directory.
    archive_dir (str): Raw archive directory (sidecars).
    now (float | None): Unix time (injectable for tests).
    mono (float | None): Monotonic time (injectable for tests).
    log_fn (Any): ``log_print``-compatible callable.

  Returns:
    str: Census tokens (``_tokens``), or ``""`` when the filesystem cannot
    be measured.

  Examples:
    >>> forecast_token("/nonexistent/x", "/nonexistent")
    ''
  """
  mono = time.monotonic() if mono is None else mono
  fc = compute_forecast(daily_dir, archive_dir, now=now, mono=mono)
  if fc is None:
    return ""
  write_sidecar(archive_dir, SPACE_ALERT_SIDECAR, asdict(fc))
  tokens = _tokens(fc)
  for kind in fc.alerts:
    with _LOCK:
      last = _LAST_ALERT_LOG.get(kind)
      if last is not None and mono - last < ALERT_LOG_INTERVAL_S:
        continue
      _LAST_ALERT_LOG[kind] = mono
    log_fn(
      f"ERROR: {action_required_tag(kind)}archive space alert"
      f" free={budget.format_bytes(fc.free_bytes)}{tokens}",
      flush=True,
    )
  return tokens


def read_alert(
  archive_dir: str, *, now: float | None = None
) -> dict[str, Any] | None:
  """
  Return the last published forecast for a reader in another process.

  Args:
    archive_dir (str): Raw archive directory.
    now (float | None): Unix time (injectable for tests).

  Returns:
    dict[str, Any] | None: ``Forecast`` fields, or None when no forecast
    was published within ``ALERT_STALE_S``.

  Examples:
    >>> read_alert("/nonexistent") is None
    True
  """
  now = time.time() if now is None else now
  return read_sidecar(archive_dir, SPACE_ALERT_SIDECAR, ALERT_STALE_S, now)


def loss_alert_active(archive_dir: str, *, now: float | None = None) -> bool:
  """
  Return True while the last forecast says samples are about to be lost.

  Args:
    archive_dir (str): Raw archive directory.
    now (float | None): Unix time (injectable for tests).

  Returns:
    bool: Whether a fresh forecast holds ``archive_data_loss_near``.

  Examples:
    >>> loss_alert_active("/nonexistent")
    False
  """
  alert = read_alert(archive_dir, now=now) or {}
  return ARCHIVE_SPACE_ALERT_KINDS[0] in (alert.get("alerts") or ())


def reset_for_tests() -> None:
  """
  Clear the free-space samples and the alert log clock.

  Returns:
    None

  Examples:
    >>> reset_for_tests()
  """
  with _LOCK:
    _FREE_SAMPLES.clear()
    _LAST_ALERT_LOG.clear()

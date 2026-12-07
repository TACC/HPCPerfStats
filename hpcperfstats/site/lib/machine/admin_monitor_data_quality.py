"""
Staff Admin Monitor ``section=data_quality``: four data-quality checks.

- Q1 ingest freshness: minutes since the newest ``host_data`` sample.
- Q2 metrics completeness: share of jobs that ended in a recent window
  (old enough for ``update_metrics`` to have run) with persisted metrics
  (``metrics_version`` set), counting only jobs ``update_metrics`` lists
  (runtime at least ``METRICS_MIN_RUNTIME_S``, or unknown).
- Q3 job volume: jobs that ended on the last complete site-local day, as a
  percent of the median for the same weekday over the previous weeks.
- Q4 accounting freshness: hours since the newest ``job_data.end_time``.

Every query is a bounded, index-backed probe (``LIMIT 1`` backward scans on
the ``host_data`` time index and the ``job_data.end_time`` index, or
``end_time`` range counts) run under ``SET LOCAL statement_timeout``. The
direct ``host_data`` read is the staff monitor exception of
``.claude/rules/host-data-read-boundary.md``; ``admin_monitor`` gates it behind
``_require_staff``. Results are cached for ``DATA_QUALITY_CACHE_SECONDS``.
A failed query marks only its own check ``unknown``.

Attributes:
  DATA_QUALITY_CACHE_SECONDS: Django cache TTL for the computed payload.
  KEY_ADMIN_DATA_QUALITY: Django cache key for the computed payload.
  Q1_FAIL_MINUTES: Q1 fail threshold (minutes since newest sample).
  Q1_FUTURE_SKEW: Newest accepted sample time past ``now`` (clock skew).
  Q1_LOOKBACK: Oldest ``host_data`` time Q1 probes; older means no data.
  Q1_WARN_MINUTES: Q1 warn threshold (minutes since newest sample).
  Q2_FAIL_PCT: Q2 fail threshold (percent of jobs with metrics, below).
  Q2_WARN_PCT: Q2 warn threshold (percent of jobs with metrics, below).
  Q2_WINDOW_END: Youngest job end age counted by Q2 (metrics grace).
  Q2_WINDOW_START: Oldest job end age counted by Q2.
  Q3_BASELINE_WEEKS: Prior same-weekday days in the Q3 median.
  Q3_FAIL_PCT: Q3 fail threshold (percent of the weekday median, below).
  Q3_WARN_PCT: Q3 warn threshold (percent of the weekday median, below).
  Q4_FAIL_HOURS: Q4 fail threshold (hours since newest job end).
  Q4_WARN_HOURS: Q4 warn threshold (hours since newest job end).
  STATEMENT_TIMEOUT_MS: Per-query PostgreSQL statement_timeout.
  logger: Module logger for failed checks.
"""

from __future__ import annotations

import contextlib
import logging
import statistics
from collections.abc import Callable, Sequence
from datetime import datetime, time, timedelta
from typing import Any

from django.core.cache import cache
from django.db import connection, transaction
from django.utils import timezone

from .admin_monitor_telemetry_health import _is_statement_timeout
from .cache_utils import METRICS_MIN_RUNTIME_S

logger = logging.getLogger(__name__)

KEY_ADMIN_DATA_QUALITY = "admin_monitor_data_quality"
DATA_QUALITY_CACHE_SECONDS = 300
STATEMENT_TIMEOUT_MS = 10_000

Q1_WARN_MINUTES = 15
Q1_FAIL_MINUTES = 120
Q1_LOOKBACK = timedelta(days=7)
Q1_FUTURE_SKEW = timedelta(minutes=5)

Q2_WARN_PCT = 95
Q2_FAIL_PCT = 80
Q2_WINDOW_START = timedelta(hours=26)
Q2_WINDOW_END = timedelta(hours=2)

Q3_BASELINE_WEEKS = 8
Q3_WARN_PCT = 50
Q3_FAIL_PCT = 20

Q4_WARN_HOURS = 6
Q4_FAIL_HOURS = 26


def classify(
  value: float | None,
  warn: float,
  fail: float,
  *,
  higher_is_worse: bool,
) -> str:
  """
  Map a measured value to ``ok`` / ``warn`` / ``fail`` / ``unknown``.

  A threshold is breached when the value reaches it in the bad direction.

  Args:
    value (float | None): Measured value, or None when unmeasurable.
    warn (float): Warn threshold.
    fail (float): Fail threshold.
    higher_is_worse (bool): True for ages (Q1, Q4), False for shares
      (Q2, Q3).

  Returns:
    str: Check status.

  Examples:
    >>> classify(20, 15, 120, higher_is_worse=True)
    'warn'
    >>> classify(99.0, 95, 80, higher_is_worse=False)
    'ok'
    >>> classify(None, 1, 2, higher_is_worse=True)
    'unknown'
  """
  if value is None:
    return "unknown"
  sign = 1 if higher_is_worse else -1
  if sign * value >= sign * fail:
    return "fail"
  if sign * value >= sign * warn:
    return "warn"
  return "ok"


def _check(
  check_id: str,
  value: float | None,
  unit: str,
  warn: float,
  fail: float,
  *,
  higher_is_worse: bool,
  detail: str,
  status: str | None = None,
) -> dict[str, Any]:
  """
  Build one check dict in the ``data_quality`` wire shape.

  Args:
    check_id (str): ``Q1`` .. ``Q4``.
    value (float | None): Measured value (rounded to one decimal).
    unit (str): Unit of ``value`` and the thresholds.
    warn (float): Warn threshold.
    fail (float): Fail threshold.
    higher_is_worse (bool): Threshold direction (see ``classify``).
    detail (str): Human-readable context for operators.
    status (str | None): Explicit status overriding ``classify``.

  Returns:
    dict[str, Any]: ``id``, ``value``, ``unit``, ``warn``, ``fail``,
      ``status`` and ``detail``.

  Examples:
    >>> _check(
    ...   "Q1", 3.04, "minutes", 15, 120, higher_is_worse=True, detail="d"
    ... )["value"]
    3.0
  """
  rounded = None if value is None else round(float(value), 1)
  return {
    "id": check_id,
    "value": rounded,
    "unit": unit,
    "warn": warn,
    "fail": fail,
    "status": status
    or classify(rounded, warn, fail, higher_is_worse=higher_is_worse),
    "detail": detail,
  }


def q1_ingest_freshness(now: datetime, newest: datetime | None) -> dict:
  """
  Q1: minutes since the newest ``host_data`` sample.

  Args:
    now (datetime): Evaluation time (aware).
    newest (datetime | None): Newest sample time inside the probe window,
      or None when the window holds no sample.

  Returns:
    dict: Q1 check; ``fail`` with a null value when no recent sample exists.

  Examples:
    >>> from datetime import UTC
    >>> t = datetime(2026, 1, 1, tzinfo=UTC)
    >>> q1_ingest_freshness(t, t - timedelta(minutes=5))["status"]
    'ok'
  """
  if newest is None:
    return _check(
      "Q1",
      None,
      "minutes",
      Q1_WARN_MINUTES,
      Q1_FAIL_MINUTES,
      higher_is_worse=True,
      detail=f"no host_data in the last {Q1_LOOKBACK.days} days",
      status="fail",
    )
  minutes = max(0.0, (now - newest).total_seconds() / 60)
  return _check(
    "Q1",
    minutes,
    "minutes",
    Q1_WARN_MINUTES,
    Q1_FAIL_MINUTES,
    higher_is_worse=True,
    detail=f"newest host_data sample at {newest.isoformat()}",
  )


def q2_metrics_completeness(total: int, with_metrics: int) -> dict:
  """
  Q2: percent of recently ended jobs with persisted metrics.

  Args:
    total (int): Jobs that ended inside the Q2 window.
    with_metrics (int): Of those, jobs with ``metrics_version`` set.

  Returns:
    dict: Q2 check; ``unknown`` when no job ended in the window.

  Examples:
    >>> q2_metrics_completeness(10, 10)["value"]
    100.0
  """
  hours = (
    int(Q2_WINDOW_START.total_seconds() // 3600),
    int(Q2_WINDOW_END.total_seconds() // 3600),
  )
  return _check(
    "Q2",
    100.0 * with_metrics / total if total else None,
    "%",
    Q2_WARN_PCT,
    Q2_FAIL_PCT,
    higher_is_worse=False,
    detail=(
      f"{with_metrics} of {total} jobs that ended {hours[0]}h to {hours[1]}h "
      "ago have metrics (lower is worse)"
    ),
  )


def q3_volume_vs_baseline(target: int, baseline: Sequence[int]) -> dict:
  """
  Q3: last complete day's job count as a percent of the weekday median.

  Args:
    target (int): Jobs that ended on the last complete site-local day.
    baseline (Sequence[int]): Counts for the same weekday in prior weeks.

  Returns:
    dict: Q3 check; ``unknown`` when the baseline median is zero.

  Examples:
    >>> q3_volume_vs_baseline(30, [100, 100, 100])["status"]
    'warn'
  """
  median = statistics.median(baseline) if baseline else 0
  return _check(
    "Q3",
    100.0 * target / median if median else None,
    "%",
    Q3_WARN_PCT,
    Q3_FAIL_PCT,
    higher_is_worse=False,
    detail=(
      f"{target} jobs ended on the last complete day; same-weekday median "
      f"over {len(baseline)} weeks is {median:g} (lower is worse)"
    ),
  )


def q4_accounting_freshness(now: datetime, newest: datetime | None) -> dict:
  """
  Q4: hours since the newest accounting job end time.

  Args:
    now (datetime): Evaluation time (aware).
    newest (datetime | None): Newest ``job_data.end_time`` not after
      ``now``, or None when the table has none.

  Returns:
    dict: Q4 check; ``fail`` with a null value when no job exists.

  Examples:
    >>> from datetime import UTC
    >>> t = datetime(2026, 1, 1, tzinfo=UTC)
    >>> q4_accounting_freshness(t, t - timedelta(hours=1))["value"]
    1.0
  """
  if newest is None:
    return _check(
      "Q4",
      None,
      "hours",
      Q4_WARN_HOURS,
      Q4_FAIL_HOURS,
      higher_is_worse=True,
      detail="no job_data rows",
      status="fail",
    )
  return _check(
    "Q4",
    (now - newest).total_seconds() / 3600,
    "hours",
    Q4_WARN_HOURS,
    Q4_FAIL_HOURS,
    higher_is_worse=True,
    detail=f"newest job end time {newest.isoformat()}",
  )


def q3_day_windows(now: datetime) -> list[tuple[datetime, datetime]]:
  """
  Return ``[lo, hi)`` bounds of the Q3 target day and its baseline days.

  The target is the last complete day in the site ``TIME_ZONE``; the
  baseline is the same weekday in each of the ``Q3_BASELINE_WEEKS`` prior
  weeks. Bounds are local midnights, so DST days keep their real length.

  Args:
    now (datetime): Evaluation time (aware).

  Returns:
    list[tuple[datetime, datetime]]: Target day first, then baseline days
      from the most recent back.

  Examples:
    >>> from datetime import UTC
    >>> len(q3_day_windows(datetime(2026, 1, 8, tzinfo=UTC)))  # doctest: +SKIP
    9
  """
  tz = timezone.get_current_timezone()
  target = timezone.localtime(now, tz).date() - timedelta(days=1)
  windows = []
  for week in range(Q3_BASELINE_WEEKS + 1):
    day = target - timedelta(weeks=week)
    windows.append(
      (
        datetime.combine(day, time.min, tzinfo=tz),
        datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz),
      )
    )
  return windows


def _query(sql: str, params: list[Any]) -> list[tuple]:
  """
  Run one read under a transaction-local statement timeout.

  Args:
    sql (str): Parameterized SQL (constant text, no user input).
    params (list[Any]): Query parameters.

  Returns:
    list[tuple]: All result rows.

  Examples:
    >>> _query("SELECT 1", [])  # doctest: +SKIP
    [(1,)]
  """
  with transaction.atomic(using=connection.alias), connection.cursor() as cur:
    cur.execute("SET LOCAL statement_timeout = %s", [STATEMENT_TIMEOUT_MS])
    cur.execute("SET LOCAL max_parallel_workers_per_gather = 0")
    cur.execute(sql, params)
    return list(cur.fetchall())


def fetch_newest_host_data_time(now: datetime) -> datetime | None:
  """
  Return the newest ``host_data.time`` within ``Q1_LOOKBACK`` of ``now``.

  Args:
    now (datetime): Evaluation time (aware).

  Returns:
    datetime | None: Newest sample time, or None when the window is empty.

  Examples:
    >>> fetch_newest_host_data_time(timezone.now())  # doctest: +SKIP
  """
  rows = _query(
    "SELECT time FROM host_data WHERE time >= %s AND time <= %s "
    "ORDER BY time DESC LIMIT 1",
    [now - Q1_LOOKBACK, now + Q1_FUTURE_SKEW],
  )
  return rows[0][0] if rows else None


def fetch_metrics_completeness(now: datetime) -> tuple[int, int]:
  """
  Count jobs that ended in the Q2 window, and those with metrics.

  Jobs shorter than ``METRICS_MIN_RUNTIME_S`` are left out because
  update_metrics never lists them; NULL runtime counts, as in the listing.

  Args:
    now (datetime): Evaluation time (aware).

  Returns:
    tuple[int, int]: ``(total, with_metrics)``.

  Examples:
    >>> fetch_metrics_completeness(timezone.now())  # doctest: +SKIP
    (430, 412)
  """
  rows = _query(
    "SELECT count(*), count(metrics_version) FROM job_data "
    "WHERE end_time >= %s AND end_time < %s "
    "AND (runtime IS NULL OR runtime >= %s)",
    [now - Q2_WINDOW_START, now - Q2_WINDOW_END, METRICS_MIN_RUNTIME_S],
  )
  total, with_metrics = rows[0] if rows else (0, 0)
  return int(total or 0), int(with_metrics or 0)


def fetch_window_counts(
  windows: Sequence[tuple[datetime, datetime]],
) -> list[int]:
  """
  Count jobs by ``end_time`` in each ``[lo, hi)`` window (one statement).

  Args:
    windows (Sequence[tuple[datetime, datetime]]): Day bounds.

  Returns:
    list[int]: Job count per window, in input order.

  Examples:
    >>> fetch_window_counts(q3_day_windows(timezone.now()))  # doctest: +SKIP
  """
  rows = _query(
    "SELECT b.idx, (SELECT count(*) FROM job_data j "
    "WHERE j.end_time >= b.lo AND j.end_time < b.hi) "
    "FROM unnest(%s::timestamptz[], %s::timestamptz[]) "
    "WITH ORDINALITY AS b(lo, hi, idx) ORDER BY b.idx",
    [[lo for lo, _hi in windows], [hi for _lo, hi in windows]],
  )
  return [int(count or 0) for _idx, count in rows]


def fetch_newest_job_end_time(now: datetime) -> datetime | None:
  """
  Return the newest ``job_data.end_time`` not after ``now``.

  Args:
    now (datetime): Evaluation time (aware).

  Returns:
    datetime | None: Newest end time, or None for an empty table.

  Examples:
    >>> fetch_newest_job_end_time(timezone.now())  # doctest: +SKIP
  """
  rows = _query(
    "SELECT end_time FROM job_data WHERE end_time <= %s "
    "ORDER BY end_time DESC LIMIT 1",
    [now],
  )
  return rows[0][0] if rows else None


def _unknown(check_id: str, detail: str) -> dict[str, Any]:
  """
  Return a check that could not be measured.

  Args:
    check_id (str): ``Q1`` .. ``Q4``.
    detail (str): Reason shown to operators (no exception text).

  Returns:
    dict[str, Any]: Check with a null value and status ``unknown``.

  Examples:
    >>> _unknown("Q2", "query failed")["status"]
    'unknown'
  """
  units = {"Q1": "minutes", "Q2": "%", "Q3": "%", "Q4": "hours"}
  thresholds = {
    "Q1": (Q1_WARN_MINUTES, Q1_FAIL_MINUTES),
    "Q2": (Q2_WARN_PCT, Q2_FAIL_PCT),
    "Q3": (Q3_WARN_PCT, Q3_FAIL_PCT),
    "Q4": (Q4_WARN_HOURS, Q4_FAIL_HOURS),
  }
  warn, fail = thresholds[check_id]
  return _check(
    check_id,
    None,
    units[check_id],
    warn,
    fail,
    higher_is_worse=True,
    detail=detail,
    status="unknown",
  )


def _measure(check_id: str, build: Callable[[], dict]) -> dict[str, Any]:
  """
  Run one check's queries and evaluation, isolating its failure.

  Args:
    check_id (str): ``Q1`` .. ``Q4``.
    build (Callable[[], dict]): Fetches data and returns the check dict.

  Returns:
    dict[str, Any]: The check, or an ``unknown`` check on any exception.

  Examples:
    >>> _measure("Q4", lambda: 1 / 0)["detail"]
    'query failed'
  """
  try:
    return build()
  except Exception as exc:
    timed_out = _is_statement_timeout(exc)
    logger.warning(
      "admin_monitor data_quality %s failed: %s",
      check_id,
      exc,
      exc_info=not timed_out,
    )
    return _unknown(
      check_id, "query timed out" if timed_out else "query failed"
    )


def compute_data_quality(
  *, force_refresh: bool = False, now: datetime | None = None
) -> dict[str, Any]:
  """
  Compute (or read from cache) the ``data_quality`` section payload.

  Args:
    force_refresh (bool): Skip the cached payload (``refresh=1``).
    now (datetime | None): Evaluation time; defaults to ``timezone.now()``.

  Returns:
    dict[str, Any]: ``{"checks": [Q1, Q2, Q3, Q4], "computed_at": iso}``.

  Examples:
    >>> compute_data_quality(force_refresh=True)  # doctest: +SKIP
    {'checks': [...], 'computed_at': '2026-11-30T12:00:00+00:00'}
  """
  if not force_refresh:
    with contextlib.suppress(Exception):
      cached = cache.get(KEY_ADMIN_DATA_QUALITY)
      if isinstance(cached, dict):
        return cached
  now = now or timezone.now()
  if connection.vendor != "postgresql":
    checks = [
      _unknown(q, "requires PostgreSQL") for q in ("Q1", "Q2", "Q3", "Q4")
    ]
  else:

    def _q3() -> dict:
      """
      Fetch the Q3 day counts and evaluate them.

      Returns:
        dict: Q3 check.

      Examples:
        >>> _q3()  # doctest: +SKIP
      """
      target, *baseline = fetch_window_counts(q3_day_windows(now))
      return q3_volume_vs_baseline(target, baseline)

    checks = [
      _measure(
        "Q1",
        lambda: q1_ingest_freshness(now, fetch_newest_host_data_time(now)),
      ),
      _measure(
        "Q2",
        lambda: q2_metrics_completeness(*fetch_metrics_completeness(now)),
      ),
      _measure("Q3", _q3),
      _measure(
        "Q4",
        lambda: q4_accounting_freshness(now, fetch_newest_job_end_time(now)),
      ),
    ]
  payload = {"checks": checks, "computed_at": now.isoformat()}
  with contextlib.suppress(Exception):
    cache.set(
      KEY_ADMIN_DATA_QUALITY, payload, timeout=DATA_QUALITY_CACHE_SECONDS
    )
  return payload

"""
Set-based PostgreSQL helpers for metrics / update_metrics offload paths.

Attributes:
  LIVE_DISTINCT_STATEMENT_TIMEOUT_MS: Local statement_timeout (ms) for live
    distinct freshen probes.
  FIRST_LAST_BISECT_MAX_STEPS: Most steps one bisection loop of
    ``first_last_scoped_times`` may take before the job fails. Algorithmic,
    not a timeout or retry knob: each step at least halves the interval,
    so microsecond precision over any datetime span takes at most about 64
    steps; a loop past this bound is not converging (a probe answered
    outside the bounds it was sent).
  FIRST_LAST_BOUND_LOG_INTERVAL_S: Shortest gap between two
    ``metrics first_last bisection bound`` lines; the ones held back are
    counted as ``suppressed_n=`` on the next.
  _FIRST_LAST_BOUND_LOG: Process-wide throttle of that line.
  _COUNTER_VALUE_COLS: ``host_data`` columns safe to interpolate into SQL.
"""

from __future__ import annotations

from typing import Any, NoReturn

from hpcperfstats.analysis.metrics.lib.phase_profile import (
  phase as _profile_phase,
)
from hpcperfstats.dbload.lib.daemon_telemetry import LogThrottle
from hpcperfstats.dbload.lib.print_utils import log_print

# Short budget for optional live-distinct freshen (not portal default ~120s).
LIVE_DISTINCT_STATEMENT_TIMEOUT_MS = 15000
FIRST_LAST_BISECT_MAX_STEPS = 256
FIRST_LAST_BOUND_LOG_INTERVAL_S = 300.0
_FIRST_LAST_BOUND_LOG = LogThrottle(FIRST_LAST_BOUND_LOG_INTERVAL_S)


def in_window_per_host_min_max_rows(
  hosts: list[str],
  time_filter: dict[str, Any],
) -> list[dict[str, Any]]:
  """
  Per-host first / last sample time in ``[t0, t1]`` via index probes.

  Two ``ORDER BY time LIMIT 1`` lookups per host on ``(host, time)`` over
  ``unnest(hosts)``, so the cost no longer scales with rows in the window
  (a ``GROUP BY host`` MIN/MAX read every row: 5-14 s per 16 hosts x 1 h on
  network storage). Hosts without samples come back with ``None`` bounds.

  Args:
    hosts (list[str]): Hostnames (non-empty).
    time_filter (dict[str, Any]): Django-style ``time__gte`` / ``time__lte`` keys.

  Returns:
    list[dict[str, Any]]: Rows with ``host``, ``mn``, ``mx`` keys.

  Examples:
    >>> in_window_per_host_min_max_rows([], {})  # doctest: +SKIP
    []
  """
  if not hosts:
    return []
  t0 = time_filter.get("time__gte")
  t1 = time_filter.get("time__lte")
  t_lt = time_filter.get("time__lt")
  if t0 is None or (t1 is None and t_lt is None):
    return []
  from django.db import connection

  upper_op, upper_param = ("<", t_lt) if t1 is None else ("<=", t1)
  probe = (
    "SELECT d.time FROM host_data d WHERE d.host = h.host"
    f" AND d.time >= %s AND d.time {upper_op} %s ORDER BY d.time {{}} LIMIT 1"
  )
  sql = (
    f"SELECT h.host, ({probe.format('ASC')}) AS mn,"
    f" ({probe.format('DESC')}) AS mx FROM unnest(%s::text[]) AS h(host)"
  )
  with _profile_phase("db_fetch"), connection.cursor() as cursor:
    cursor.execute(sql, [t0, upper_param, t0, upper_param, list(hosts)])
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, row, strict=True)) for row in cursor.fetchall()]


def _scope_sql(
  jid: str | None, exclusive_hosts: Any = ()
) -> tuple[str, list[Any]]:
  """
  Job-scope filter on alias ``d`` that cannot use the jid / dev indexes.

  ``job_host_data_scope_sql_params`` in its ``COALESCE`` form, so the
  planner must walk ``(host, time)`` in time order. With the plain
  predicate, hs04 picked the jid / ``j:`` indexes for a 64-host job (all of
  its rows, then host filter and sort) and the per-host ``ORDER BY time
  LIMIT 1`` probe timed out.

  Args:
    jid (str | None): Job id, or ``None`` / empty for host-wide reads.
    exclusive_hosts (Any): Hosts the job holds alone (untagged rows count).

  Returns:
    tuple[str, list[Any]]: ``(sql, params)``; ``("TRUE", [])`` without jid.

  Examples:
    >>> _scope_sql(None)
    ('TRUE', [])
    >>> _scope_sql("7")[1]
    ['7', '7']
  """
  if not jid:
    return "TRUE", []
  from hpcperfstats.analysis.metrics.lib.job_host_data_scope import (
    job_host_data_scope_sql_params,
  )

  return job_host_data_scope_sql_params(
    jid, table_alias="d", exclusive_hosts=exclusive_hosts
  )


def _utc_midpoint(start: Any, end: Any) -> Any:
  """
  Real-time midpoint of an aware window, as a UTC datetime.

  Job windows arrive in the site zone from ``jid_table``, and on two
  datetimes of one ZoneInfo both ``end - start`` and ``+ timedelta`` are
  wall-time arithmetic, so a local-zone midpoint lands up to an hour off
  across a DST change.

  Args:
    start (Any): Aware window start.
    end (Any): Aware window end.

  Returns:
    Any: UTC datetime halfway between them.

  Examples:
    >>> from datetime import datetime
    >>> from zoneinfo import ZoneInfo
    >>> chi = ZoneInfo("America/Chicago")
    >>> _utc_midpoint(
    ...   datetime(2026, 11, 1, 0, 30, tzinfo=chi),
    ...   datetime(2026, 11, 1, 2, 30, tzinfo=chi),
    ... ).isoformat()
    '2026-11-01T07:00:00+00:00'
  """
  from datetime import UTC

  start, end = start.astimezone(UTC), end.astimezone(UTC)
  return start + (end - start) / 2


def _bisection_bound_exceeded(
  jid: str, host: str, window: tuple[Any, Any], loop: str, state: tuple
) -> NoReturn:
  """
  Log one rate-limited WARN for a non-converging bisection and fail the job.

  Raises ``RuntimeError`` (never a Django DB error, which
  ``run_with_db_retry`` would retry in place), so ``_unwrap`` takes the
  compute-failure path and no bounds are returned.

  Args:
    jid (str): Job id.
    host (str): Hostname.
    window (tuple[Any, Any]): Job window ``(start, end)``.
    loop (str): ``first`` or ``last``.
    state (tuple): ``(lo, hi, t, own)`` at the bound: the interval and the
      last sample time with its ownership.

  Returns:
    NoReturn: Always raises.

  Raises:
    RuntimeError: Always, naming ``FIRST_LAST_BISECT_MAX_STEPS``.

  Examples:
    >>> _bisection_bound_exceeded(  # doctest: +ELLIPSIS
    ...   "7", "h", (0, 1), "first", (0, 1, 0, True)
    ... )
    Traceback (most recent call last):
    ...
    RuntimeError: first_last_scoped_times first bisection exceeded ...
  """
  lo, hi, t, own = state
  held = _FIRST_LAST_BOUND_LOG.take()
  if held is not None:
    log_print(
      f"WARN metrics first_last bisection bound jid={jid} host={host}"
      f" loop={loop} steps={FIRST_LAST_BISECT_MAX_STEPS}"
      f" start={window[0]} end={window[1]} lo={lo} hi={hi} t={t}"
      f" own={own} suppressed_n={held}",
      flush=True,
    )
  raise RuntimeError(
    f"first_last_scoped_times {loop} bisection exceeded"
    f" FIRST_LAST_BISECT_MAX_STEPS={FIRST_LAST_BISECT_MAX_STEPS} steps"
    f" jid={jid} host={host}"
  )


def first_last_scoped_times(
  hosts: list[str],
  start: Any,
  end: Any,
  jid: str | None = None,
  exclusive_hosts: Any = (),
) -> dict[str, tuple[Any, Any]]:
  """
  First / last (job-scoped) sample time per host via ``(host, time)`` probes.

  Host-wide (no ``jid``) is ``in_window_per_host_min_max_rows``. With a job,
  a scoped ``ORDER BY time LIMIT 1`` walk reads every unowned row between
  the window edge and the job's rows (hs04 job 71526: c117-002 untagged for
  the last 1 h 48 min of the window, 681k rows, statement timeout). Instead
  each host's midpoint sample anchors a bisection on each side: one step
  finds the nearest sample in a half interval on ``(host, time)`` and checks
  only that sample's rows against the job scope. Job rows on a host are one
  contiguous run of samples, so ~35 steps per side reach microsecond
  precision. Hosts not owned at their midpoint sample (the
  ``hosts_owning_mid_sample`` test) map to ``(None, None)``.

  Args:
    hosts (list[str]): Hostnames.
    start (Any): Window start (inclusive).
    end (Any): Window end (inclusive).
    jid (str | None): Job id; ``None`` probes host-wide.
    exclusive_hosts (Any): Hosts the job holds alone; their untagged
      samples count as owned, so bounds reach the window edges.

  Returns:
    dict[str, tuple[Any, Any]]: Host to ``(first, last)``.

  Raises:
    RuntimeError: A bisection loop reached ``FIRST_LAST_BISECT_MAX_STEPS``
      (``_bisection_bound_exceeded``); the job takes the compute-failure
      path.

  Examples:
    >>> first_last_scoped_times([], None, None)
    {}
  """
  if not hosts or start is None or end is None:
    return {}
  if not jid:
    rows = in_window_per_host_min_max_rows(
      list(hosts), {"time__gte": start, "time__lte": end}
    )
    return {r["host"]: (r["mn"], r["mx"]) for r in rows}
  from datetime import UTC, timedelta

  from django.db import connection

  # Bisect in UTC: zone-local arithmetic put a midpoint an hour past ``hi``
  # across a DST fall-back, so loop 1 never converged (hpcperfstats04
  # 2026-12-21; ``_utc_midpoint``).
  start, end = start.astimezone(UTC), end.astimezone(UTC)
  excl = set(exclusive_hosts or ())
  scope, scope_params = _scope_sql(jid, [h for h in hosts if h in excl])
  # Nearest sample in a half-open interval plus whether it has a job row;
  # the scope only filters rows of that one sample (``d.time = s.t``). The
  # constant interval is repeated on ``d`` so TimescaleDB excludes chunks at
  # plan time: a runtime ``d.time = s.t`` alone plans and locks every chunk
  # (hs04 2026-11-02: ~25 probes blocked together and timed out at once).
  step = (
    "SELECT s.t, (SELECT 1 FROM host_data d WHERE d.host = %s AND d.time {0}"
    " %s AND d.time {1} %s AND d.time = s.t AND " + scope + " LIMIT 1)"
    " FROM (SELECT d2.time AS t FROM host_data d2 WHERE d2.host = %s"
    " AND d2.time {0} %s AND d2.time {1} %s ORDER BY d2.time {2} LIMIT 1) s"
  )
  earliest_in = step.format(">=", "<", "ASC")  # [a, b)
  latest_in = step.format(">", "<=", "DESC")  # (a, b]
  tick = timedelta(microseconds=1)
  out: dict[str, tuple[Any, Any]] = {}
  with _profile_phase("db_fetch"), connection.cursor() as cursor:
    for host in hosts:

      def _sample(sql: str, a: Any, b: Any, host: str = host) -> tuple:
        """
        Nearest sample time between ``a`` and ``b`` and whether it is owned.

        Args:
          sql (str): ``earliest_in`` (``[a, b)``) or ``latest_in``
            (``(a, b]``).
          a (Any): Lower bound.
          b (Any): Upper bound.
          host (str): Hostname (bound per loop iteration).

        Returns:
          tuple: ``(time or None, owned)``.

        Examples:
          >>> _sample(earliest_in, start, end)  # doctest: +SKIP
          (datetime.datetime(2026, 10, 27, 15, 14), True)
        """
        cursor.execute(sql, [host, a, b, *scope_params, host, a, b])
        row = cursor.fetchone()
        return (None, False) if row is None else (row[0], row[1] is not None)

      mid = start + (end - start) / 2
      anchor, owned = _sample(earliest_in, mid, end + tick)
      if not owned:
        out[host] = (None, None)
        continue
      lo, hi = start - tick, anchor  # first owned sample is in (lo, hi]
      t = own = None
      for steps in range(FIRST_LAST_BISECT_MAX_STEPS + 1):
        if hi - lo <= tick:
          break
        if steps == FIRST_LAST_BISECT_MAX_STEPS:
          _bisection_bound_exceeded(
            jid, host, (start, end), "first", (lo, hi, t, own)
          )
        mid = lo + (hi - lo) / 2
        t, own = _sample(latest_in, lo, mid)
        lo, hi = (lo, t) if own else (mid, hi)
      first, lo, hi = hi, anchor, end + tick  # last owned is in [lo, hi)
      for steps in range(FIRST_LAST_BISECT_MAX_STEPS + 1):
        if hi - lo <= tick:
          break
        if steps == FIRST_LAST_BISECT_MAX_STEPS:
          _bisection_bound_exceeded(
            jid, host, (start, end), "last", (lo, hi, t, own)
          )
        mid = lo + (hi - lo) / 2
        t, own = _sample(earliest_in, mid, hi)
        lo, hi = (t, hi) if own else (lo, mid)
      out[host] = (first, lo)
  return out


def hosts_owning_mid_sample(
  hosts: list[str],
  start: Any,
  end: Any,
  jid: str,
  exclusive_hosts: Any = (),
) -> set[str]:
  """
  Hosts whose first sample at or after the window midpoint has a job row.

  One ``(host, time)`` probe per host finds that sample; only its rows are
  checked against the job scope. A host the job runs on carries job rows at
  every sample, so the midpoint decides ownership in one sample's worth of
  rows. A "first owned row" probe instead reads the host's whole window
  when the job owns nothing there (accounting hosts without job rows: job
  71526 on hpcperfstats04 timed out on 5 of 16 hosts).

  Args:
    hosts (list[str]): Hostnames.
    start (Any): Window start.
    end (Any): Window end.
    jid (str): Job id.
    exclusive_hosts (Any): Hosts the job holds alone (an untagged midpoint
      sample is owned there: allocated-but-idle hosts belong to the job).

  Returns:
    set[str]: Hosts with a job-owned row at their midpoint sample.

  Examples:
    >>> hosts_owning_mid_sample([], None, None, "1")
    set()
  """
  if not hosts or start is None or end is None or not jid:
    return set()
  from django.db import connection

  excl = set(exclusive_hosts or ())
  scope, scope_params = _scope_sql(jid, [h for h in hosts if h in excl])
  mid = _utc_midpoint(start, end)
  # Scalar subquery in the SELECT list, never ``WHERE EXISTS``: hs04 v3
  # flattened EXISTS into a hash semi-join over every job-scoped row of
  # host_data (all chunks, all hosts) and it timed out. A target-list
  # subquery stays a per-host SubPlan with the midpoint probe as InitPlan.
  # ``d`` repeats the constant window for plan-time chunk exclusion (see
  # ``first_last_scoped_times``).
  sql = (
    "SELECT h.host, (SELECT 1 FROM host_data d WHERE d.host = h.host"
    " AND d.time >= %s AND d.time <= %s"
    " AND d.time = (SELECT d2.time FROM host_data d2 WHERE d2.host = h.host"
    " AND d2.time >= %s AND d2.time <= %s ORDER BY d2.time LIMIT 1)"
    f" AND {scope} LIMIT 1) FROM unnest(%s::text[]) AS h(host)"
  )
  with _profile_phase("db_fetch"), connection.cursor() as cursor:
    cursor.execute(sql, [mid, end, mid, end, *scope_params, list(hosts)])
    return {row[0] for row in cursor.fetchall() if row[1] is not None}


def schema_rows_near_bounds(
  host: str,
  first: Any,
  last: Any,
  slice_s: int,
  jid: str | None = None,
  exclusive_hosts: Any = (),
) -> list[tuple[Any, Any, Any]]:
  """
  Distinct ``(type, event, unit)`` from the first ``slice_s`` and last sample.

  The monitor forces a full collect (every fast and slow key) on schema and
  job-boundary payloads, so the job's first and last samples carry the whole
  schema; reading only those slices bounds the cost by ``slice_s`` instead of
  the job length.

  Args:
    host (str): Hostname.
    first (Any): First scoped sample time.
    last (Any): Last scoped sample time.
    slice_s (int): Seconds read after ``first``.
    jid (str | None): Job id; ``None`` reads host-wide.
    exclusive_hosts (Any): Hosts the job holds alone (untagged rows count).

  Returns:
    list[tuple[Any, Any, Any]]: Distinct schema triples.

  Examples:
    >>> schema_rows_near_bounds("h", None, None, 600)
    []
  """
  if first is None or last is None:
    return []
  from datetime import timedelta

  from django.db import connection

  scope, scope_params = _scope_sql(
    jid, [host] if host in set(exclusive_hosts or ()) else ()
  )
  # UNION of two plain time predicates, never ``(range) OR time = x``: chunk
  # exclusion cannot use an OR of time predicates, so hs04 planned that form
  # against every host_data chunk (112 s planning, 0.2 s execution) and hit
  # the statement timeout. UNION also removes duplicate triples.
  head = (
    "SELECT d.type, d.event, d.unit FROM host_data d WHERE d.host = %s AND "
  )
  sql = (
    f"{head}d.time >= %s AND d.time <= %s AND {scope}"
    f" UNION {head}d.time = %s AND {scope}"
  )
  hi = min(last, first + timedelta(seconds=max(1, int(slice_s))))
  with _profile_phase("db_fetch"), connection.cursor() as cursor:
    cursor.execute(
      sql, [host, first, hi, *scope_params, host, last, *scope_params]
    )
    return [tuple(row) for row in cursor.fetchall()]


def rows_per_sample_estimate(hosts: list[str], start: Any, end: Any) -> int:
  """
  Max rows in one mid-window sample across ``hosts`` (index probes only).

  Replaces the exact window ``COUNT(*)`` behind the large-job sampling
  heuristic: one ``(host, time)`` probe finds each host's first sample at or
  after the window midpoint, then counts that sample's rows.

  Args:
    hosts (list[str]): Hostnames (callers pass one bounded batch).
    start (Any): Window start.
    end (Any): Window end.

  Returns:
    int: Rows per host-sample (0 when nothing is found).

  Examples:
    >>> rows_per_sample_estimate([], None, None)
    0
  """
  if not hosts or start is None or end is None:
    return 0
  from django.db import connection

  mid = _utc_midpoint(start, end)
  sql = (
    "SELECT COALESCE(MAX((SELECT COUNT(*) FROM host_data d"
    " WHERE d.host = h.host AND d.time >= %s AND d.time <= %s"
    " AND d.time = (SELECT d2.time FROM host_data d2"
    " WHERE d2.host = h.host AND d2.time >= %s AND d2.time <= %s"
    " ORDER BY d2.time LIMIT 1))), 0) FROM unnest(%s::text[]) AS h(host)"
  )
  with _profile_phase("db_fetch"), connection.cursor() as cursor:
    cursor.execute(sql, [mid, end, mid, end, list(hosts)])
    row = cursor.fetchone()
  return int(row[0] or 0) if row else 0


def jid_scoped_distinct_host_time_count(
  jid: str,
  start: Any,
  end: Any,
  hosts: list[str] | None = None,
) -> int:
  """
  Live distinct sample count for one job window via ``jid_scoped_distinct_host_time_count`` (#8).

  Runs under ``SET LOCAL statement_timeout`` of
  ``LIVE_DISTINCT_STATEMENT_TIMEOUT_MS`` so soft-fail cancels quickly.

  Args:
    jid (str): Job id.
    start (Any): Window start (timestamptz).
    end (Any): Window end (timestamptz).
    hosts (list[str] | None): Optional ``job_data.host_list``; ``None`` keeps
      unscoped 0038 semantics (``p_hosts`` DEFAULT NULL).

  Returns:
    int: Sum of per-host ``COUNT(DISTINCT time)``.

  Examples:
    >>> jid_scoped_distinct_host_time_count("", None, None)  # doctest: +SKIP
    0
  """
  from django.db import connection, transaction

  if (
    connection.vendor != "postgresql" or not jid or start is None or end is None
  ):
    return 0
  host_list = list(hosts) if hosts else None
  sql = "SELECT jid_scoped_distinct_host_time_count(%s, %s, %s, %s::text[])"
  with transaction.atomic(), connection.cursor() as cursor:
    cursor.execute(
      "SET LOCAL statement_timeout = %s",
      [LIVE_DISTINCT_STATEMENT_TIMEOUT_MS],
    )
    cursor.execute(sql, [str(jid), start, end, host_list])
    row = cursor.fetchone()
  if not row or row[0] is None:
    return 0
  return int(row[0])

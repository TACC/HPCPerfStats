"""Read-only DB truth: whitelisted SQL templates over the image's Django DB.

``open_truth`` turns the Django ``connection`` (settings
``site_smoke.smoke_settings``) into a read-only session, proves that a write
fails, and stores a ``TruthDB`` on the run context. ``TruthDB`` executes only
the named, parameterized templates in ``TEMPLATES``, records every query it
runs (into the caller's ``db_queries`` list and its own log), maps a
statement timeout to ``TruthError(timeout=True)`` and re-applies plus
re-verifies the read-only session whenever Django reconnected.

Every template reads ``job_data`` through its primary key or the
``end_time`` / ``username`` indexes, ``host_data`` through the
``(host, time)`` index or a bounded newest-first scan, and the artifact
tables through their ``jid`` / ``period_key`` indexes.

Attributes:
  STATEMENT_TIMEOUT_MS (int): Session ``statement_timeout`` in ms.
  READ_ONLY_SQLSTATE (str): SQLSTATE of a write in a read-only transaction.
  TIMEOUT_SQLSTATE (str): SQLSTATE of a statement cancelled by the timeout.
  PROBE_SQL (str): Write that must fail once the session is read-only.
  RECORDED_ROWS_MAX (int): Result rows copied into each query record.
  FAILED_STATES (tuple[str, ...]): Job states sampled as "failed" jobs.
  _LOCAL_DAYS (str): SQL predicate: ``end_time`` within the site-local days
    ``lo`` .. ``hi`` (inclusive), index friendly.
  _PLACEHOLDER (re.Pattern[str]): Named ``%(name)s`` placeholder.
  TEMPLATES (dict[str, str]): Whitelisted SQL by template name.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterable
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from site_smoke.finding import HarnessError

if TYPE_CHECKING:
  from site_smoke.config import RunContext

STATEMENT_TIMEOUT_MS = 30000
READ_ONLY_SQLSTATE = "25006"
TIMEOUT_SQLSTATE = "57014"
PROBE_SQL = "CREATE TEMP TABLE site_smoke_write_probe (x integer)"
RECORDED_ROWS_MAX = 20
FAILED_STATES = ("FAILED", "OUT_OF_MEMORY", "TIMEOUT", "NODE_FAIL")
_LOCAL_DAYS = (
  "end_time >= (%(lo)s::date)::timestamp AT TIME ZONE %(tz)s "
  "AND end_time < (%(hi)s::date + 1)::timestamp AT TIME ZONE %(tz)s"
)
_PLACEHOLDER = re.compile(r"%\((\w+)\)s")

TEMPLATES: dict[str, str] = {
  "S_DAY_COUNTS": (
    "SELECT (end_time AT TIME ZONE %(tz)s)::date AS day, count(*) AS n "
    "FROM job_data GROUP BY 1 ORDER BY 1"
  ),
  "S_RECENT_DAY_COUNTS": (
    "SELECT (end_time AT TIME ZONE %(tz)s)::date AS day, count(*) AS n "
    "FROM job_data WHERE end_time >= now() - make_interval(days => %(days)s) "
    "GROUP BY 1 ORDER BY 1"
  ),
  "S_OLDEST_DAY": (
    "SELECT (min(end_time) AT TIME ZONE %(tz)s)::date AS day FROM job_data"
  ),
  "S_DAY_PAGE": (
    f"SELECT jid FROM job_data WHERE {_LOCAL_DAYS} "
    "ORDER BY end_time DESC, jid LIMIT %(limit)s"
  ),
  "S_DAY_SPECIAL_JOBS": (
    "SELECT "
    f"(SELECT jid FROM job_data WHERE {_LOCAL_DAYS} AND nhosts > 1 "
    "ORDER BY jid LIMIT 1) AS multi_node, "
    f"(SELECT jid FROM job_data WHERE {_LOCAL_DAYS} "
    "AND host_data_schema_json ?| %(gpu_types)s ORDER BY jid LIMIT 1) AS gpu, "
    f"(SELECT jid FROM job_data WHERE {_LOCAL_DAYS} "
    "AND state = ANY(%(failed_states)s) ORDER BY jid LIMIT 1) AS failed"
  ),
  "T1_RANGE_COUNT": f"SELECT count(*) AS n FROM job_data WHERE {_LOCAL_DAYS}",
  "T1_RANGE_DAY_COUNTS": (
    "SELECT (end_time AT TIME ZONE %(tz)s)::date AS day, count(*) AS n "
    f"FROM job_data WHERE {_LOCAL_DAYS} GROUP BY 1 ORDER BY 1"
  ),
  "T2_YEARS": (
    "SELECT DISTINCT date_part('year', end_time AT TIME ZONE %(tz)s)::int "
    "AS year FROM job_data ORDER BY 1 DESC"
  ),
  "T3_JOB_ROWS": (
    "SELECT jid, username, account, queue, state, nhosts, host_list, "
    "start_time, end_time, metrics_distinct_time_count, "
    "CASE WHEN jsonb_typeof(host_data_schema_json) = 'object' THEN "
    "ARRAY(SELECT jsonb_object_keys(host_data_schema_json) ORDER BY 1) "
    "END AS schema_types "
    "FROM job_data WHERE jid = ANY(%(jids)s) ORDER BY jid"
  ),
  "T4_NEWEST_HOST_DATA": (
    "SELECT time, host FROM host_data "
    "WHERE time > now() - make_interval(days => 7) "
    "ORDER BY time DESC LIMIT 1"
  ),
  "C9_USER_WINDOW_COUNT": (
    "SELECT count(*) AS n FROM job_data "
    "WHERE username = %(username)s AND end_time >= %(since)s"
  ),
  "DD_JOB_DATA": (
    "SELECT jid, nhosts, cardinality(host_list) AS host_list_len, "
    "host_list, metrics_distinct_time_count, state, end_time "
    "FROM job_data WHERE jid = %(jid)s"
  ),
  "DD_METRICS_DATA": (
    "SELECT m.type, m.metric, m.value, m.no_data_reason FROM metrics_data m "
    "WHERE m.jid = %(jid)s ORDER BY m.type, m.metric LIMIT 200"
  ),
  "DD_JOB_DETAIL_ARTIFACT": (
    "SELECT artifact_kind, artifact_scope, artifact_schema, "
    "input_fingerprint, updated_at FROM job_detail_artifact "
    "WHERE jid = %(jid)s ORDER BY artifact_kind, artifact_scope LIMIT 200"
  ),
  "DD_JOB_PLOT_ARTIFACT": (
    "SELECT plot_kind, layout, artifact_schema, input_fingerprint, "
    "updated_at FROM job_plot_artifact WHERE jid = %(jid)s "
    "ORDER BY plot_kind, layout LIMIT 50"
  ),
  "DD_HOST_NEWEST": (
    "SELECT time, type, event, dev, value FROM host_data "
    "WHERE host = %(host)s AND time >= %(lo)s AND time <= %(hi)s "
    "ORDER BY time DESC LIMIT 5"
  ),
  "DD_USER_COUNT": (
    "SELECT count(*) AS n FROM job_data WHERE username = %(value)s"
  ),
  "DD_ACCOUNT_COUNT": (
    "SELECT count(*) AS n FROM job_data WHERE account = %(value)s"
  ),
  "DD_QUEUE_COUNT": "SELECT count(*) AS n FROM job_data WHERE queue = %(value)s",
  "DD_PUB_PERIOD": (
    "SELECT scope, period_key, rebuild_required, updated_at "
    "FROM public_metrics_artifact WHERE period_key = %(period_key)s "
    "ORDER BY scope LIMIT 10"
  ),
  "ACCESS_OUTSIDE_JID": (
    "SELECT jid FROM job_data WHERE username <> %(username)s "
    "AND COALESCE(account, '') <> ALL (ARRAY("
    "SELECT DISTINCT account FROM job_data WHERE username = %(username)s "
    "AND account IS NOT NULL AND account <> '')) "
    "ORDER BY end_time DESC LIMIT 1"
  ),
  "Q1_INGEST_FRESHNESS": (
    "SELECT now() AS now, (SELECT time FROM host_data "
    "WHERE time >= now() - make_interval(days => %(lookback_days)s) "
    "AND time <= now() + make_interval(mins => %(skew_minutes)s) "
    "ORDER BY time DESC LIMIT 1) AS newest"
  ),
  "Q2_METRICS_COMPLETENESS": (
    "SELECT count(*) AS total, count(metrics_version) AS with_metrics "
    "FROM job_data "
    "WHERE end_time >= now() - make_interval(hours => %(start_hours)s) "
    "AND end_time < now() - make_interval(hours => %(end_hours)s)"
  ),
  "Q3_WEEKDAY_COUNTS": (
    "SELECT w.k AS week, "
    "(now() AT TIME ZONE %(tz)s)::date - 1 - 7 * w.k AS day, "
    "count(j.jid) AS n "
    "FROM generate_series(0, %(weeks)s) AS w(k) LEFT JOIN job_data j "
    "ON j.end_time >= ((now() AT TIME ZONE %(tz)s)::date - 1 - 7 * w.k)"
    "::timestamp AT TIME ZONE %(tz)s "
    "AND j.end_time < ((now() AT TIME ZONE %(tz)s)::date - 7 * w.k)"
    "::timestamp AT TIME ZONE %(tz)s "
    "GROUP BY w.k ORDER BY w.k"
  ),
  "PERF_RANK_COVERAGE": (
    "SELECT count(*) AS total, count(performance_sort_rank) AS ranked, "
    "min(end_time) FILTER (WHERE performance_sort_rank IS NULL) "
    "AS oldest_unranked FROM job_data "
    "WHERE end_time >= now() - make_interval(hours => %(start_hours)s) "
    "AND end_time < now() - make_interval(hours => %(end_hours)s)"
  ),
  "Q4_ACCOUNTING_FRESHNESS": (
    "SELECT now() AS now, (SELECT end_time FROM job_data "
    "WHERE end_time <= now() ORDER BY end_time DESC LIMIT 1) AS newest"
  ),
}


class TruthError(Exception):
  """A truth query failed (timeout or lost connection); the check is skipped.

  Subclasses ``Exception``; checks turn it into a ``skipped`` finding.

  Attributes:
    template (str): Template name that failed.
    timeout (bool): True when ``statement_timeout`` cancelled the query.
  """

  def __init__(self, template: str, message: str, *, timeout: bool) -> None:
    """Store the failing template and whether it was a timeout.

    Args:
      template (str): Template name.
      message (str): Database error text.
      timeout (bool): Statement timeout (SQLSTATE ``TIMEOUT_SQLSTATE``).

    Returns:
      None

    Examples:
      >>> TruthError("T2_YEARS", "canceled", timeout=True).timeout
      True
    """
    super().__init__(f"{template}: {message}")
    self.template = template
    self.timeout = timeout


def sqlstate(exc: BaseException) -> str | None:
  """Return the SQLSTATE of a database error or of its wrapped cause.

  Django wraps driver errors (``django.db.utils.*``) and keeps the psycopg
  error as ``__cause__``; psycopg 3 exposes ``sqlstate``, psycopg 2
  ``pgcode``.

  Args:
    exc (BaseException): Raised error.

  Returns:
    str | None: Five-character SQLSTATE, or None when unknown.

  Examples:
    >>> class E(Exception):
    ...   sqlstate = "25006"
    >>> sqlstate(RuntimeError("x"))
    >>> try:
    ...   raise RuntimeError("wrapped") from E()
    ... except RuntimeError as err:
    ...   sqlstate(err)
    '25006'
  """
  seen = 0
  current: BaseException | None = exc
  while current is not None and seen < 5:
    code = getattr(current, "sqlstate", None) or getattr(
      current, "pgcode", None
    )
    if code:
      return str(code)
    current = current.__cause__
    seen += 1
  return None


def template_params(name: str) -> frozenset[str]:
  """Return the placeholder names a whitelisted template needs.

  Args:
    name (str): Key of ``TEMPLATES``.

  Returns:
    frozenset[str]: Placeholder names.

  Raises:
    KeyError: For a name that is not whitelisted.

  Examples:
    >>> sorted(template_params("C9_USER_WINDOW_COUNT"))
    ['since', 'username']
  """
  return frozenset(_PLACEHOLDER.findall(TEMPLATES[name]))


def _jsonable_param(value: Any) -> Any:
  """Convert one query parameter for the JSON report.

  Args:
    value (Any): Parameter value (str, int, date, datetime, list, ...).

  Returns:
    Any: ISO string for dates and datetimes, list for sequences, else the
    value or its ``str``.

  Examples:
    >>> _jsonable_param(date(2026, 11, 30))
    '2026-11-30'
    >>> _jsonable_param(("a", 1))
    ['a', 1]
  """
  if isinstance(value, (date, datetime)):
    return value.isoformat()
  if isinstance(value, (list, tuple)):
    return [_jsonable_param(v) for v in value]
  if value is None or isinstance(value, (str, int, float, bool)):
    return value
  return str(value)


class TruthDB:
  """Executor of the whitelisted truth templates on one read-only connection.

  Attributes:
    connection (Any): Django ``DatabaseWrapper`` (``django.db.connection``
      in the container; a dedicated wrapper in compose tests).
    tz (str): Site ``TIME_ZONE``; every day boundary uses it.
    executed (list[dict]): Record of every query run (or attempted).
    _raw (Any): Driver connection the read-only session was verified on;
      a different object means Django reconnected.
  """

  def __init__(self, connection: Any, tz: str) -> None:
    """Bind the connection and site time zone; no query runs yet.

    Args:
      connection (Any): Django ``DatabaseWrapper``.
      tz (str): Site ``TIME_ZONE`` name.

    Returns:
      None

    Examples:
      >>> TruthDB(None, "UTC").tz
      'UTC'
    """
    self.connection = connection
    self.tz = tz
    self.executed: list[dict] = []
    self._raw: Any = None

  def ensure_read_only(self) -> None:
    """(Re)apply and verify the read-only session when the link is new.

    Runs ``SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY`` and
    ``SET statement_timeout``, then requires ``transaction_read_only`` to
    be ``on`` and ``PROBE_SQL`` to fail with ``READ_ONLY_SQLSTATE``. Skipped
    while the verified driver connection is still the current one.

    Returns:
      None

    Raises:
      HarnessError: ``TRUTH-DB-UNREACHABLE`` when no connection can be
        made, ``TRUTH-DB-WRITABLE`` when the session is not read-only or
        the probe write succeeds.

    Examples:
      >>> TruthDB(connection, "UTC").ensure_read_only()  # doctest: +SKIP
    """
    from django.db import DatabaseError

    try:
      self.connection.ensure_connection()
    except DatabaseError as exc:
      raise HarnessError(
        "TRUTH-DB-UNREACHABLE", f"cannot connect to the DB: {exc}"
      ) from exc
    raw = self.connection.connection
    if raw is not None and raw is self._raw:
      return
    with self.connection.cursor() as cur:
      cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
      cur.execute(f"SET statement_timeout = {STATEMENT_TIMEOUT_MS}")
      cur.execute("SHOW transaction_read_only")
      row = cur.fetchone()
      if not row or str(row[0]).lower() != "on":
        self.connection.close()
        raise HarnessError(
          "TRUTH-DB-WRITABLE", "transaction_read_only is not on"
        )
      try:
        cur.execute(PROBE_SQL)
      except DatabaseError as exc:
        if sqlstate(exc) != READ_ONLY_SQLSTATE:
          self.connection.close()
          raise HarnessError(
            "TRUTH-DB-WRITABLE",
            f"probe write failed for another reason ({sqlstate(exc)}): {exc}",
          ) from exc
      else:
        self.connection.close()
        raise HarnessError(
          "TRUTH-DB-WRITABLE", "probe CREATE TEMP TABLE succeeded"
        )
    self._raw = self.connection.connection

  def query(
    self, name: str, params: dict[str, Any], record: list[dict] | None = None
  ) -> list[dict]:
    """Run one whitelisted template and return its rows as dicts.

    Args:
      name (str): Key of ``TEMPLATES``.
      params (dict[str, Any]): Exactly the template's placeholders.
      record (list[dict] | None): The finding's ``db_queries`` list; the
        query record is appended there as well as to ``executed``.

    Returns:
      list[dict]: Rows keyed by column name.

    Raises:
      KeyError: For a template name that is not whitelisted.
      ValueError: When ``params`` do not match the placeholders.
      TruthError: On a statement timeout or another database error.
      HarnessError: From ``ensure_read_only`` after a reconnect.

    Examples:
      >>> TruthDB(connection, "UTC").query(
      ...   "DD_USER_COUNT", {"value": "alice"}
      ... )  # doctest: +SKIP
      [{'n': 12}]
    """
    from django.db import DatabaseError

    if name not in TEMPLATES:
      raise KeyError(f"SQL template {name!r} is not whitelisted")
    sql = TEMPLATES[name]
    wanted = template_params(name)
    if set(params) != wanted:
      raise ValueError(
        f"{name}: params {sorted(params)} do not match {sorted(wanted)}"
      )
    entry: dict[str, Any] = {
      "template": name,
      "sql": sql,
      "params": {k: _jsonable_param(v) for k, v in params.items()},
    }
    self.executed.append(entry)
    if record is not None:
      record.append(entry)
    self.ensure_read_only()
    started = time.perf_counter()
    try:
      with self.connection.cursor() as cur:
        cur.execute(sql, params)
        columns = [col[0] for col in cur.description or ()]
        rows = [
          dict(zip(columns, values, strict=True)) for values in cur.fetchall()
        ]
    except DatabaseError as exc:
      timed_out = sqlstate(exc) == TIMEOUT_SQLSTATE
      entry["error"] = "timeout" if timed_out else str(exc)
      entry["ms"] = round((time.perf_counter() - started) * 1000, 1)
      raise TruthError(name, str(exc), timeout=timed_out) from exc
    entry["ms"] = round((time.perf_counter() - started) * 1000, 1)
    entry["row_count"] = len(rows)
    entry["rows"] = [
      {k: _jsonable_param(v) for k, v in row.items()}
      for row in rows[:RECORDED_ROWS_MAX]
    ]
    return rows

  def _days(self, lo: date, hi: date) -> dict[str, Any]:
    """Return the ``_LOCAL_DAYS`` parameters for site-local days lo..hi.

    Args:
      lo (date): First day (inclusive).
      hi (date): Last day (inclusive).

    Returns:
      dict[str, Any]: ``{"lo", "hi", "tz"}``.

    Examples:
      >>> TruthDB(None, "UTC")._days(date(2026, 1, 1), date(2026, 1, 31))
      {'lo': '2026-01-01', 'hi': '2026-01-31', 'tz': 'UTC'}
    """
    return {"lo": lo.isoformat(), "hi": hi.isoformat(), "tz": self.tz}

  def day_counts(self, record: list[dict] | None = None) -> list[tuple]:
    """Return ``(day, count)`` for every site-local day with jobs (T1, T2).

    Args:
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      list[tuple]: ``(date, int)`` sorted by day.

    Examples:
      >>> truth.day_counts()  # doctest: +SKIP
      [(datetime.date(2026, 11, 29), 412)]
    """
    rows = self.query("S_DAY_COUNTS", {"tz": self.tz}, record)
    return [(row["day"], int(row["n"])) for row in rows]

  def recent_day_counts(
    self, days: int, record: list[dict] | None = None
  ) -> list[tuple]:
    """Return ``(day, count)`` for the last ``days`` days plus the oldest day.

    Both queries are bounded by the ``end_time`` index (a range scan and a
    ``min``), so a smoke-tier run never scans the whole table. The
    oldest day is prepended with count 0 when it is older than the window:
    it stays pickable as "oldest" but never wins "busiest".

    Args:
      days (int): Window length in days, ending now.
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      list[tuple]: ``(date, int)`` sorted by day.

    Examples:
      >>> truth.recent_day_counts(35)  # doctest: +SKIP
      [(datetime.date(2024, 3, 1), 0), (datetime.date(2026, 11, 29), 412)]
    """
    params = {"tz": self.tz, "days": int(days)}
    counts = [
      (row["day"], int(row["n"]))
      for row in self.query("S_RECENT_DAY_COUNTS", params, record)
    ]
    oldest = self.query("S_OLDEST_DAY", {"tz": self.tz}, record)
    first = oldest[0]["day"] if oldest else None
    if first is not None and (not counts or first < counts[0][0]):
      counts.insert(0, (first, 0))
    return counts

  def range_count(
    self, lo: date, hi: date, record: list[dict] | None = None
  ) -> int:
    """Count jobs that ended on site-local days lo..hi (T1).

    Args:
      lo (date): First day.
      hi (date): Last day (inclusive).
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      int: Job count.

    Examples:
      >>> truth.range_count(
      ...   date(2026, 1, 1), date(2026, 1, 1)
      ... )  # doctest: +SKIP
      412
    """
    rows = self.query("T1_RANGE_COUNT", self._days(lo, hi), record)
    return int(rows[0]["n"]) if rows else 0

  def range_day_counts(
    self, lo: date, hi: date, record: list[dict] | None = None
  ) -> dict[str, int]:
    """Return per-day job counts for site-local days lo..hi (T1, C3).

    Args:
      lo (date): First day.
      hi (date): Last day (inclusive).
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      dict[str, int]: ``YYYY-MM-DD`` to count, days with jobs only.

    Examples:
      >>> truth.range_day_counts(
      ...   date(2026, 1, 1), date(2026, 1, 31)
      ... )  # doctest: +SKIP
      {'2026-01-02': 9}
    """
    rows = self.query("T1_RANGE_DAY_COUNTS", self._days(lo, hi), record)
    return {row["day"].isoformat(): int(row["n"]) for row in rows}

  def years(self, record: list[dict] | None = None) -> list[int]:
    """Return the distinct site-local years with jobs, newest first (T2).

    Args:
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      list[int]: Years.

    Examples:
      >>> truth.years()  # doctest: +SKIP
      [2026, 2025]
    """
    rows = self.query("T2_YEARS", {"tz": self.tz}, record)
    return [int(row["year"]) for row in rows]

  def day_page_jids(
    self, day: date, limit: int, record: list[dict] | None = None
  ) -> list[str]:
    """Return the newest ``limit`` jids that ended on ``day`` (page order).

    Args:
      day (date): Site-local day.
      limit (int): Row cap (the API page size).
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      list[str]: Jids ordered like the API default (``-end_time``).

    Examples:
      >>> truth.day_page_jids(date(2026, 1, 2), 100)  # doctest: +SKIP
      ['1002', '1001']
    """
    params = {**self._days(day, day), "limit": int(limit)}
    return [row["jid"] for row in self.query("S_DAY_PAGE", params, record)]

  def day_special_jobs(
    self,
    day: date,
    gpu_types: Iterable[str],
    record: list[dict] | None = None,
  ) -> dict[str, str | None]:
    """Return one multi-node, GPU and failed jid that ended on ``day``.

    Args:
      day (date): Site-local day.
      gpu_types (Iterable[str]): ``host_data`` GPU type names.
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      dict[str, str | None]: ``{"multi-node", "gpu", "failed"}`` to a jid
      or None when the day has no such job.

    Examples:
      >>> truth.day_special_jobs(
      ...   date(2026, 1, 2), ["nvidia_gpu"]
      ... )  # doctest: +SKIP
      {'multi-node': '1001', 'gpu': None, 'failed': '1003'}
    """
    params = {
      **self._days(day, day),
      "gpu_types": sorted(gpu_types),
      "failed_states": list(FAILED_STATES),
    }
    rows = self.query("S_DAY_SPECIAL_JOBS", params, record)
    row = rows[0] if rows else {}
    return {
      "multi-node": row.get("multi_node"),
      "gpu": row.get("gpu"),
      "failed": row.get("failed"),
    }

  def job_rows(
    self, jids: Iterable[str], record: list[dict] | None = None
  ) -> dict[str, dict]:
    """Return the ``job_data`` rows of sampled jids by primary key (T3).

    Args:
      jids (Iterable[str]): Job ids.
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      dict[str, dict]: Jid to row (``schema_types`` is the sorted key list
      of ``host_data_schema_json`` or None).

    Examples:
      >>> truth.job_rows(["1001"])["1001"]["nhosts"]  # doctest: +SKIP
      2
    """
    wanted = sorted(set(jids))
    if not wanted:
      return {}
    rows = self.query("T3_JOB_ROWS", {"jids": wanted}, record)
    return {row["jid"]: row for row in rows}

  def newest_host_data(self, record: list[dict] | None = None) -> dict | None:
    """Return the newest ``host_data`` time and host of the last 7 days (T4).

    Args:
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      dict | None: ``{"time", "host"}`` or None when there is none.

    Examples:
      >>> truth.newest_host_data()  # doctest: +SKIP
      {'time': datetime.datetime(...), 'host': 'c1.example'}
    """
    rows = self.query("T4_NEWEST_HOST_DATA", {}, record)
    return rows[0] if rows else None

  def user_window_count(
    self, username: str, since: datetime, record: list[dict] | None = None
  ) -> int:
    """Count a user's jobs that ended at or after ``since`` (C9).

    Args:
      username (str): Job user.
      since (datetime): Aware window start.
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      int: Job count.

    Examples:
      >>> truth.user_window_count("alice", since)  # doctest: +SKIP
      31
    """
    rows = self.query(
      "C9_USER_WINDOW_COUNT", {"username": username, "since": since}, record
    )
    return int(rows[0]["n"]) if rows else 0

  def jid_outside_accounts(
    self, username: str, record: list[dict] | None = None
  ) -> str | None:
    """Return a jid a non-staff ``username`` must not see (newest first).

    Non-staff users see their own jobs and jobs in any account they have
    used (``api._apply_non_staff_job_visibility``); the returned job has
    another user and an account outside that set.

    Args:
      username (str): Non-staff identity's username.
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      str | None: Jid, or None when every job is visible (or no username).

    Raises:
      TruthError: On a timeout or database error.

    Examples:
      >>> truth.jid_outside_accounts("alice")  # doctest: +SKIP
      '2911034'
    """
    if not username:
      return None
    rows = self.query("ACCESS_OUTSIDE_JID", {"username": username}, record)
    return rows[0]["jid"] if rows else None

  def drill_jid(self, jid: str, record: list[dict]) -> None:
    """Record the per-jid drill-down queries (job, metrics, artifacts).

    Args:
      jid (str): Job id.
      record (list[dict]): ``db_queries`` list receiving the results.

    Returns:
      None

    Raises:
      TruthError: On a timeout or database error.

    Examples:
      >>> truth.drill_jid("1001", queries)  # doctest: +SKIP
    """
    for name in (
      "DD_JOB_DATA",
      "DD_METRICS_DATA",
      "DD_JOB_DETAIL_ARTIFACT",
      "DD_JOB_PLOT_ARTIFACT",
    ):
      self.query(name, {"jid": jid}, record)

  def drill_day(
    self, day: date, api_jids: Iterable[str], limit: int, record: list[dict]
  ) -> dict[str, list[str]]:
    """Diff the DB's newest jids of ``day`` against the API page's jids.

    Args:
      day (date): Site-local day.
      api_jids (Iterable[str]): Jids on the API page.
      limit (int): Page size compared.
      record (list[dict]): ``db_queries`` list; the diff is stored on the
        query record under ``diff``.

    Returns:
      dict[str, list[str]]: ``{"only_db": [...], "only_api": [...]}``.

    Raises:
      TruthError: On a timeout or database error.

    Examples:
      >>> truth.drill_day(
      ...   date(2026, 1, 2), ["1"], 100, queries
      ... )  # doctest: +SKIP
      {'only_db': ['2'], 'only_api': []}
    """
    db_jids = set(self.day_page_jids(day, limit, record))
    api_set = set(api_jids)
    diff = {
      "only_db": sorted(db_jids - api_set),
      "only_api": sorted(api_set - db_jids),
    }
    record[-1]["diff"] = diff
    return diff

  def drill_host(
    self, host: str, lo: datetime, hi: datetime, record: list[dict]
  ) -> list[dict]:
    """Return the newest 5 samples of ``host`` in ``[lo, hi]``.

    Args:
      host (str): ``host_data`` FQDN.
      lo (datetime): Window start.
      hi (datetime): Window end.
      record (list[dict]): ``db_queries`` list to append to.

    Returns:
      list[dict]: Up to 5 rows (``time``, ``type``, ``event``, ``dev``,
      ``value``).

    Raises:
      TruthError: On a timeout or database error.

    Examples:
      >>> truth.drill_host("c1.example", lo, hi, queries)  # doctest: +SKIP
      []
    """
    return self.query(
      "DD_HOST_NEWEST", {"host": host, "lo": lo, "hi": hi}, record
    )

  def drill_facet(self, facet: str, value: str, record: list[dict]) -> int:
    """Count all jobs of one user, account or queue.

    Args:
      facet (str): ``user``, ``account`` or ``queue``.
      value (str): Facet value.
      record (list[dict]): ``db_queries`` list to append to.

    Returns:
      int: Job count.

    Raises:
      ValueError: For an unknown facet.
      TruthError: On a timeout or database error.

    Examples:
      >>> truth.drill_facet("queue", "normal", queries)  # doctest: +SKIP
      120034
    """
    names = {
      "user": "DD_USER_COUNT",
      "account": "DD_ACCOUNT_COUNT",
      "queue": "DD_QUEUE_COUNT",
    }
    if facet not in names:
      raise ValueError(f"unknown facet {facet!r}")
    rows = self.query(names[facet], {"value": value}, record)
    return int(rows[0]["n"]) if rows else 0

  def drill_pub_period(self, period_key: str, record: list[dict]) -> list[dict]:
    """Return ``public_metrics_artifact`` readiness rows of one period.

    Args:
      period_key (str): ``YYYY-MM`` or ``YYYY``.
      record (list[dict]): ``db_queries`` list to append to.

    Returns:
      list[dict]: ``scope``, ``period_key``, ``rebuild_required``,
      ``updated_at`` rows.

    Raises:
      TruthError: On a timeout or database error.

    Examples:
      >>> truth.drill_pub_period("2026-01", queries)  # doctest: +SKIP
      []
    """
    return self.query("DD_PUB_PERIOD", {"period_key": period_key}, record)


def _ensure_django() -> None:
  """Configure Django with the smoke settings when the app registry is cold.

  Returns:
    None

  Examples:
    >>> _ensure_django()  # doctest: +SKIP
  """
  from django.apps import apps

  if apps.ready:
    return
  import django

  os.environ.setdefault("DJANGO_SETTINGS_MODULE", "site_smoke.smoke_settings")
  django.setup()


def open_truth(ctx: RunContext, connection: Any = None) -> None:
  """Open the read-only DB truth session and store it as ``ctx.truth``.

  Args:
    ctx (RunContext): Run context.
    connection (Any): Django ``DatabaseWrapper``; ``django.db.connection``
      when None.

  Returns:
    None

  Raises:
    HarnessError: ``TRUTH-DB-SETTINGS`` when the connection's libpq
      options do not make new connections read-only,
      ``TRUTH-DB-UNREACHABLE`` / ``TRUTH-DB-WRITABLE`` from
      ``TruthDB.ensure_read_only``.

  Examples:
    >>> open_truth(ctx)  # doctest: +SKIP
  """
  _ensure_django()
  from django.conf import settings

  if connection is None:
    from django.db import connection as default_connection

    connection = default_connection
  options = str(
    (connection.settings_dict.get("OPTIONS") or {}).get("options") or ""
  )
  if "default_transaction_read_only=on" not in options:
    raise HarnessError(
      "TRUTH-DB-SETTINGS",
      "DATABASES OPTIONS lack default_transaction_read_only=on; run with "
      "DJANGO_SETTINGS_MODULE=site_smoke.smoke_settings",
    )
  truth = TruthDB(connection, str(settings.TIME_ZONE))
  truth.ensure_read_only()
  ctx.truth = truth
  ctx.log(f"DB truth open (read-only, site TZ {truth.tz})")

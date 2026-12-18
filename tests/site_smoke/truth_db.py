"""Read-only DB truth: whitelisted SQL templates over the image's Django DB.

``open_truth`` turns the Django ``connection`` (settings
``site_smoke.smoke_settings``) into a read-only session, proves that a write
fails, and stores a ``TruthDB`` on the run context. ``TruthDB`` executes only
the named, parameterized templates in ``TEMPLATES``; the read-only session
itself (setup, write probe, ``statement_timeout``, re-verify after a
reconnect, query records in the caller's ``db_queries`` list and its own
log, ``TruthError(timeout=True)`` on a statement timeout) is the shared
``smoke_core.readonly_db.ReadOnlySession``.

Every template reads ``job_data`` through its primary key or the
``end_time`` / ``username`` indexes, ``host_data`` through the
``(host, time)`` index or a bounded newest-first scan, and the artifact
tables through their ``jid`` / ``period_key`` indexes. ``host_data`` time
bounds are bound literal timestamps, never ``now() - interval``: Timescale
excludes chunks at plan time only for constants.

Attributes:
  STATEMENT_TIMEOUT_MS (int): Session ``statement_timeout`` in ms.
  FAILED_STATES (tuple[str, ...]): Job states sampled as "failed" jobs.
  TYPED_SCAN_ROWS (int): Jobs with samples of a day (oldest end first)
    whose ``host_data_schema_json`` the typed-job pick reads at most.
  _DAY_LO (str): SQL instant: site-local midnight starting day ``lo``.
  _DAY_HI (str): SQL instant: site-local midnight ending day ``hi``.
  _LOCAL_DAYS (str): SQL predicate: ``end_time`` within the site-local days
    ``lo`` .. ``hi`` (inclusive), index friendly.
  _PLACEHOLDER (re.Pattern[str]): Named ``%(name)s`` placeholder.
  TEMPLATES (dict[str, str]): Whitelisted SQL by template name.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from smoke_core.readonly_db import QueryError, ReadOnlyError, ReadOnlySession

from site_smoke.finding import HarnessError

if TYPE_CHECKING:
  from site_smoke.config import RunContext

STATEMENT_TIMEOUT_MS = 30000
FAILED_STATES = ("FAILED", "OUT_OF_MEMORY", "TIMEOUT", "NODE_FAIL")
TYPED_SCAN_ROWS = 200
_DAY_LO = "(%(lo)s::date)::timestamp AT TIME ZONE %(tz)s"
_DAY_HI = "(%(hi)s::date + 1)::timestamp AT TIME ZONE %(tz)s"
_LOCAL_DAYS = f"end_time >= {_DAY_LO} AND end_time < {_DAY_HI}"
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
    "ORDER BY end_time, jid LIMIT 1) AS multi_node, "
    f"(SELECT jid FROM job_data WHERE {_LOCAL_DAYS} "
    "AND host_data_schema_json ?| %(gpu_types)s "
    "ORDER BY end_time, jid LIMIT 1) AS gpu, "
    f"(SELECT jid FROM job_data WHERE {_LOCAL_DAYS} "
    "AND state = ANY(%(failed_states)s) "
    "ORDER BY end_time, jid LIMIT 1) AS failed, "
    f"(SELECT jid FROM job_data WHERE {_LOCAL_DAYS} "
    "AND metrics_version IS NOT NULL AND metrics_distinct_time_count > 0 "
    "ORDER BY end_time, jid LIMIT 1) AS with_metrics"
  ),
  "S_DAY_TYPED_JOB": (
    "SELECT jid FROM (SELECT jid, end_time, host_data_schema_json "
    f"FROM job_data WHERE {_LOCAL_DAYS} AND metrics_distinct_time_count > 0 "
    "ORDER BY end_time, jid LIMIT %(scan)s) AS scanned "
    "WHERE jsonb_typeof(host_data_schema_json) = 'object' "
    "AND host_data_schema_json <> '{}'::jsonb ORDER BY end_time, jid LIMIT 1"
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
    "SELECT time, host FROM host_data WHERE time > %(lo)s "
    "AND time <= now() ORDER BY time DESC LIMIT 1"
  ),
  "C15_POWER_DAY_BUCKET": (
    "SELECT count(*) AS jobs, COALESCE(sum(COALESCE(node_hrs, 0) * "
    "CASE WHEN end_time > start_time THEN EXTRACT(EPOCH FROM "
    f"LEAST(end_time, {_DAY_HI}) - GREATEST(start_time, {_DAY_LO}))::float8 "
    "/ EXTRACT(EPOCH FROM end_time - start_time)::float8 ELSE 0 END), 0) "
    f"AS node_hours FROM job_data WHERE end_time > {_DAY_LO} "
    "AND end_time <= %(cap)s AND CASE WHEN end_time > start_time "
    f"THEN start_time < {_DAY_HI} ELSE end_time <= {_DAY_HI} END"
  ),
  "C9_USER_WINDOW_COUNT": (
    "SELECT count(*) AS n FROM job_data "
    "WHERE username = %(username)s AND end_time >= %(since)s"
    " AND end_time <= %(until)s"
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
  "TOOLS_VISIBLE_JOBS": (
    "SELECT jid FROM job_data WHERE end_time >= %(since)s "
    "AND end_time <= now() AND metrics_version IS NOT NULL "
    "AND metrics_distinct_time_count > 0 "
    "AND (username = %(username)s OR account = ANY (ARRAY("
    "SELECT DISTINCT account FROM job_data WHERE username = %(username)s "
    "AND account IS NOT NULL AND account <> ''))) "
    "AND (NOT %(gpu)s OR host_data_schema_json ?| %(gpu_types)s) "
    "ORDER BY end_time DESC, jid LIMIT %(limit)s"
  ),
  "Q1_INGEST_FRESHNESS": (
    "SELECT now() AS now, (SELECT time FROM host_data "
    "WHERE time >= %(lo)s AND time <= %(hi)s "
    "ORDER BY time DESC LIMIT 1) AS newest"
  ),
  "Q2_METRICS_COMPLETENESS": (
    "SELECT count(*) AS total, count(metrics_version) AS with_metrics "
    "FROM job_data "
    "WHERE end_time >= now() - make_interval(hours => %(start_hours)s) "
    "AND end_time < now() - make_interval(hours => %(end_hours)s) "
    "AND (runtime IS NULL OR runtime >= %(min_runtime)s)"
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


class TruthError(QueryError):
  """A truth query failed (timeout or lost connection); the check is skipped.

  Subclasses ``smoke_core.readonly_db.QueryError`` (``label``, ``timeout``);
  ``TruthDB`` raises this type so checks catch it and turn it into a
  ``skipped`` finding.

  Examples:
    >>> TruthError("T2_YEARS", "canceled", timeout=True).timeout
    True
  """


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
    ['since', 'until', 'username']
  """
  return frozenset(_PLACEHOLDER.findall(TEMPLATES[name]))


class TruthDB(ReadOnlySession):
  """Executor of the whitelisted truth templates on one read-only connection.

  Subclasses ``smoke_core.readonly_db.ReadOnlySession``, which makes and
  proves the session read-only (again after any reconnect), bounds every
  query by ``statement_timeout`` and records it in ``executed``; this class
  adds the template whitelist, the site time zone and the ``TRUTH-DB-*``
  harness errors.

  Attributes:
    query_error (type[TruthError]): Raised by ``run`` on a failed query.
    tz (str): Site ``TIME_ZONE``; every day boundary uses it.
  """

  query_error = TruthError

  def __init__(self, connection: Any, tz: str) -> None:
    """Bind the connection and site time zone; no query runs yet.

    Args:
      connection (Any): Django ``DatabaseWrapper`` (``django.db.connection``
        in the container; a dedicated wrapper in compose tests).
      tz (str): Site ``TIME_ZONE`` name.

    Returns:
      None

    Examples:
      >>> TruthDB(None, "UTC").tz
      'UTC'
    """
    super().__init__(connection, STATEMENT_TIMEOUT_MS)
    self.tz = tz

  def ensure_read_only(self) -> None:
    """(Re)apply and verify the read-only session when the link is new.

    Overrides ``ReadOnlySession.ensure_read_only`` (session setup, flag
    check, failing probe write) and turns its ``ReadOnlyError`` into the
    blocking harness error of the same kind.

    Returns:
      None

    Raises:
      HarnessError: ``TRUTH-DB-UNREACHABLE`` when no connection can be
        made, ``TRUTH-DB-WRITABLE`` when the session is not read-only or
        the probe write succeeds.

    Examples:
      >>> TruthDB(connection, "UTC").ensure_read_only()  # doctest: +SKIP
    """
    try:
      super().ensure_read_only()
    except ReadOnlyError as exc:
      raise HarnessError(f"TRUTH-DB-{exc.kind.upper()}", str(exc)) from exc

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
    if name not in TEMPLATES:
      raise KeyError(f"SQL template {name!r} is not whitelisted")
    wanted = template_params(name)
    if set(params) != wanted:
      raise ValueError(
        f"{name}: params {sorted(params)} do not match {sorted(wanted)}"
      )
    return self.run(name, TEMPLATES[name], params, record)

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
    """Return one multi-node, GPU, failed and with-metrics jid of ``day``.

    The with-metrics job is one update_metrics persisted with samples
    (narrow columns only: reading ``host_data_schema_json`` for every job
    of a day timed out); its schema types come from ``job_rows``.

    Args:
      day (date): Site-local day.
      gpu_types (Iterable[str]): ``host_data`` GPU type names.
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      dict[str, str | None]: ``{"multi-node", "gpu", "failed",
      "with-metrics"}`` to a jid or None when the day has no such job.

    Examples:
      >>> truth.day_special_jobs(date(2026, 1, 2), ["nvidia_gpu"])[
      ...   "with-metrics"
      ... ]  # doctest: +SKIP
      '1001'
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
      "with-metrics": row.get("with_metrics"),
    }

  def day_typed_job(
    self, day: date, record: list[dict] | None = None
  ) -> str | None:
    """Return a jid of ``day`` whose ``host_data_schema_json`` names a type.

    Reads the schema of at most ``TYPED_SCAN_ROWS`` jobs with samples, in
    ``end_time`` index order, so a day whose jobs have no schema stays a
    bounded scan (detoasting the whole day's schemas timed out).

    Args:
      day (date): Site-local day.
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      str | None: The jid, or None when no scanned job has a schema type.

    Examples:
      >>> truth.day_typed_job(date(2026, 1, 2))  # doctest: +SKIP
      '1002'
    """
    params = {**self._days(day, day), "scan": TYPED_SCAN_ROWS}
    rows = self.query("S_DAY_TYPED_JOB", params, record)
    return rows[0]["jid"] if rows else None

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
    since = datetime.now(UTC) - timedelta(days=7)
    rows = self.query("T4_NEWEST_HOST_DATA", {"lo": since}, record)
    return rows[0] if rows else None

  def user_window_count(
    self,
    username: str,
    since: datetime,
    until: datetime,
    record: list[dict] | None = None,
  ) -> int:
    """Count a user's jobs that ended within ``[since, until]`` (C9).

    Args:
      username (str): Job user.
      since (datetime): Aware window start.
      until (datetime): Aware window end (the API's ``end_time``, so jobs
        that ended after the API computed or cached its answer are left out).
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      int: Job count.

    Examples:
      >>> truth.user_window_count("alice", since, until)  # doctest: +SKIP
      31
    """
    rows = self.query(
      "C9_USER_WINDOW_COUNT",
      {"username": username, "since": since, "until": until},
      record,
    )
    return int(rows[0]["n"]) if rows else 0

  def power_day_bucket(
    self, day: date, cap: datetime, record: list[dict] | None = None
  ) -> dict[str, Any]:
    """Return the job count and prorated node-hours of one site-local day.

    A job counts when its run overlaps the day (a job with no positive
    runtime when it ended within the day) and it ended at or before
    ``cap``; its ``node_hrs`` is weighted by the share of its runtime that
    falls within the day (C15). Only jobs that ended after the day began
    are read, through the ``end_time`` index.

    Args:
      day (date): Site-local day.
      cap (datetime): Latest ``end_time`` counted (the API window end, so
        jobs ingested after the API computed its answer are left out).
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      dict[str, Any]: ``{"jobs": int, "node_hours": float}``.

    Examples:
      >>> truth.power_day_bucket(date(2026, 12, 2), cap)  # doctest: +SKIP
      {'jobs': 412, 'node_hours': 1873.25}
    """
    params = {**self._days(day, day), "cap": cap}
    rows = self.query("C15_POWER_DAY_BUCKET", params, record)
    row = rows[0] if rows else {}
    return {
      "jobs": int(row.get("jobs") or 0),
      "node_hours": float(row.get("node_hours") or 0.0),
    }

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

  def visible_metrics_jobs(
    self,
    username: str,
    since: datetime,
    gpu_types: Iterable[str] | None,
    limit: int,
    record: list[dict] | None = None,
  ) -> list[str]:
    """Return recent jobs with metrics that ``username`` may read.

    Non-staff users see their own jobs and jobs in any account they have
    used (``api._apply_non_staff_job_visibility``), the same set
    ``ACCESS_OUTSIDE_JID`` excludes.

    Args:
      username (str): Non-staff identity's username.
      since (datetime): Oldest job end time.
      gpu_types (Iterable[str] | None): GPU ``host_data`` types the job's
        schema must name, or None for any job with metrics.
      limit (int): Most jids returned.
      record (list[dict] | None): ``db_queries`` list to append to.

    Returns:
      list[str]: Jids, newest end time first (empty without a username).

    Raises:
      TruthError: On a timeout or database error.

    Examples:
      >>> truth.visible_metrics_jobs("alice", since, None, 3)  # doctest: +SKIP
      ['1002']
    """
    if not username:
      return []
    params = {
      "username": username,
      "since": since,
      "gpu": gpu_types is not None,
      "gpu_types": sorted(gpu_types or ()),
      "limit": int(limit),
    }
    rows = self.query("TOOLS_VISIBLE_JOBS", params, record)
    return [str(row["jid"]) for row in rows]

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

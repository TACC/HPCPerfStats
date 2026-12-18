"""Verified read-only Django DB session for the deploy smokes.

``ReadOnlySession`` wraps one Django ``DatabaseWrapper`` and refuses to run
a query until it has made the session read-only itself and proved it: it
runs ``SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY`` (the session
default ``default_transaction_read_only``, so it does not rely on settings
``OPTIONS``) and ``SET statement_timeout``, then requires
``SHOW transaction_read_only`` to be ``on`` and ``PROBE_SQL`` to fail with
``READ_ONLY_SQLSTATE``. A new driver connection (Django reconnected) is set
up and verified again before the next query. Every query is recorded (label,
SQL, params, elapsed ms, row count, leading rows or the error) for the
report.

Users: ``site_smoke.truth_db`` (imports it as ``smoke_core.readonly_db``)
and the listend and update_metrics facts collectors (concatenated, below).

Concatenation contract: the facts collector runs in the pipeline container
as ``facts_bundle <part> | podman exec -i -u hpcperfstats <pipeline>
python3 -I -`` (``tests/lib/deploy_smoke_common.sh`` streams
``collector_base.py``, this module, then the collector), so nothing is
written into the container. To keep that one program valid this module imports only the
standard library at top level (Django lazily, inside functions), has no
relative or test-package imports, no top-level side effects beyond
definitions, no ``if __name__`` block, and no ``from __future__`` import
(that import is legal only as the first statement of a file, so neither
this module nor a collector may carry one; annotations are evaluated
lazily on Python 3.14). A collector defines no name this module defines
and calls ``django.setup()`` before its first query. The session must run
in autocommit (outside ``atomic``): the read-only default applies to the
next transaction, so an open transaction reports ``off`` and is refused.

Attributes:
  READ_ONLY_SQLSTATE (str): SQLSTATE of a write in a read-only transaction.
  TIMEOUT_SQLSTATE (str): SQLSTATE of a statement cancelled by the timeout.
  PROBE_SQL (str): Write that must fail once the session is read-only.
  RECORDED_ROWS_MAX (int): Result rows copied into each query record.
"""

import time
from datetime import date, datetime
from typing import Any, NoReturn

READ_ONLY_SQLSTATE = "25006"
TIMEOUT_SQLSTATE = "57014"
PROBE_SQL = "CREATE TEMP TABLE smoke_readonly_write_probe (x integer)"
RECORDED_ROWS_MAX = 20


class ReadOnlyError(Exception):
  """The session could not be made and proved read-only; no query may run.

  Subclasses ``Exception``; callers map ``kind`` to their own failure
  (the site smoke raises ``TRUTH-DB-<KIND>`` harness errors).

  Attributes:
    kind (str): ``unreachable`` (no connection) or ``writable`` (the
      read-only flag is off or the probe write did not fail as read-only).
  """

  def __init__(self, kind: str, message: str) -> None:
    """Store the failure kind and pass the message to ``Exception``.

    Args:
      kind (str): ``unreachable`` or ``writable``.
      message (str): Human explanation.

    Returns:
      None

    Examples:
      >>> ReadOnlyError("writable", "probe succeeded").kind
      'writable'
    """
    super().__init__(message)
    self.kind = kind


class QueryError(Exception):
  """A read-only query failed (timeout or another database error).

  Subclasses ``Exception``; the message is ``"<label>: <database error>"``.

  Attributes:
    label (str): Query label (template name) that failed.
    timeout (bool): True when ``statement_timeout`` cancelled the query.
  """

  def __init__(self, label: str, message: str, *, timeout: bool) -> None:
    """Store the failing label and whether it was a timeout.

    Args:
      label (str): Query label.
      message (str): Database error text.
      timeout (bool): Statement timeout (SQLSTATE ``TIMEOUT_SQLSTATE``).

    Returns:
      None

    Examples:
      >>> str(QueryError("T2_YEARS", "canceled", timeout=True))
      'T2_YEARS: canceled'
    """
    super().__init__(f"{label}: {message}")
    self.label = label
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


def jsonable(value: Any) -> Any:
  """Convert one query parameter or result value for the JSON report.

  Args:
    value (Any): Value (str, int, date, datetime, list, ...).

  Returns:
    Any: ISO string for dates and datetimes, list for sequences, else the
    value or its ``str``.

  Examples:
    >>> jsonable(date(2026, 11, 30))
    '2026-11-30'
    >>> jsonable(("a", 1))
    ['a', 1]
  """
  if isinstance(value, (date, datetime)):
    return value.isoformat()
  if isinstance(value, (list, tuple)):
    return [jsonable(v) for v in value]
  if value is None or isinstance(value, (str, int, float, bool)):
    return value
  return str(value)


class ReadOnlySession:
  """One Django connection, made read-only and verified before every query.

  Subclasses may set ``query_error`` to a ``QueryError`` subclass so that
  their callers catch their own type.

  Attributes:
    query_error (type[QueryError]): Exception class ``run`` raises.
    connection (Any): Django ``DatabaseWrapper``.
    statement_timeout_ms (int): Session ``statement_timeout`` in ms (> 0).
    executed (list[dict]): Record of every query run (or attempted).
    _raw (Any): Driver connection the read-only session was verified on;
      a different object means Django reconnected.
  """

  query_error: type[QueryError] = QueryError

  def __init__(self, connection: Any, statement_timeout_ms: int) -> None:
    """Bind the connection and timeout; no SQL runs yet.

    Args:
      connection (Any): Django ``DatabaseWrapper``.
      statement_timeout_ms (int): Per-statement limit in ms; must be > 0
        (0 would disable the bound).

    Returns:
      None

    Raises:
      ValueError: When ``statement_timeout_ms`` is not a positive int.

    Examples:
      >>> ReadOnlySession(None, 30000).statement_timeout_ms
      30000
    """
    if isinstance(statement_timeout_ms, bool) or not (
      isinstance(statement_timeout_ms, int) and statement_timeout_ms > 0
    ):
      raise ValueError(
        f"statement_timeout_ms must be a positive int: {statement_timeout_ms!r}"
      )
    self.connection = connection
    self.statement_timeout_ms = statement_timeout_ms
    self.executed: list[dict] = []
    self._raw: Any = None

  def _refuse(
    self, message: str, cause: BaseException | None = None
  ) -> NoReturn:
    """Close the connection and raise a ``writable`` ``ReadOnlyError``.

    Args:
      message (str): Why the session is not proved read-only.
      cause (BaseException | None): Database error to chain, if any.

    Returns:
      NoReturn: Never returns.

    Raises:
      ReadOnlyError: Always, with kind ``writable``.

    Examples:
      >>> session._refuse("probe succeeded")  # doctest: +SKIP
    """
    self.connection.close()
    raise ReadOnlyError("writable", message) from cause

  def ensure_read_only(self) -> None:
    """(Re)apply and verify the read-only session when the link is new.

    Runs ``SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY`` and
    ``SET statement_timeout``, then requires
    ``transaction_read_only`` to be ``on`` and ``PROBE_SQL`` to fail with
    ``READ_ONLY_SQLSTATE``. Skipped while the verified driver connection is
    still the current one. On failure the connection is closed and stays
    unverified, so the next call starts over.

    Returns:
      None

    Raises:
      ReadOnlyError: ``unreachable`` when no connection can be made,
        ``writable`` when the session is not read-only or the probe write
        does not fail with the read-only SQLSTATE.

    Examples:
      >>> ReadOnlySession(
      ...   connection, 30000
      ... ).ensure_read_only()  # doctest: +SKIP
    """
    from django.db import DatabaseError

    try:
      self.connection.ensure_connection()
    except DatabaseError as exc:
      raise ReadOnlyError(
        "unreachable", f"cannot connect to the DB: {exc}"
      ) from exc
    raw = self.connection.connection
    if raw is not None and raw is self._raw:
      return
    self._raw = None
    with self.connection.cursor() as cur:
      cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
      cur.execute(f"SET statement_timeout = {self.statement_timeout_ms}")
      cur.execute("SHOW transaction_read_only")
      row = cur.fetchone()
      if not row or str(row[0]).lower() != "on":
        self._refuse("transaction_read_only is not on")
      try:
        cur.execute(PROBE_SQL)
      except DatabaseError as exc:
        if sqlstate(exc) != READ_ONLY_SQLSTATE:
          self._refuse(
            f"probe write failed for another reason ({sqlstate(exc)}): {exc}",
            exc,
          )
      else:
        self._refuse("probe CREATE TEMP TABLE succeeded")
    self._raw = self.connection.connection

  def run(
    self,
    label: str,
    sql: str,
    params: dict[str, Any],
    record: list[dict] | None = None,
  ) -> list[dict]:
    """Run one query on the verified session and return rows as dicts.

    The record (label, SQL, params, then ms and row count or error) is
    appended to ``executed`` and to ``record`` before the read-only check,
    so a refused or failed query is still reported.

    Args:
      label (str): Name of the query in the report (template name).
      sql (str): Parameterized SQL (``%(name)s`` placeholders).
      params (dict[str, Any]): Query parameters.
      record (list[dict] | None): Caller's list that also receives the
        query record.

    Returns:
      list[dict]: Rows keyed by column name.

    Raises:
      ReadOnlyError: From ``ensure_read_only`` (new or unproved link).
      QueryError: ``query_error`` on a statement timeout or another
        database error.

    Examples:
      >>> session.run("N_JOBS", "SELECT 1 AS n", {})  # doctest: +SKIP
      [{'n': 1}]
    """
    from django.db import DatabaseError

    entry: dict[str, Any] = {
      "template": label,
      "sql": sql,
      "params": {k: jsonable(v) for k, v in params.items()},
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
      raise self.query_error(label, str(exc), timeout=timed_out) from exc
    entry["ms"] = round((time.perf_counter() - started) * 1000, 1)
    entry["row_count"] = len(rows)
    entry["rows"] = [
      {k: jsonable(v) for k, v in row.items()}
      for row in rows[:RECORDED_ROWS_MAX]
    ]
    return rows

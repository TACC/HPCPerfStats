"""Shared read-only DB session for the deploy smokes (``smoke_core``).

Host unit tests with a scripted Django-like connection: the session is set
up and proved read-only before any query, a write probe that succeeds or
fails for another reason refuses the session, a reconnect re-verifies,
``statement_timeout`` comes from the parameter, every query is recorded,
and the module source concatenated ahead of a collector runs under
``python3 -I -`` (the pipeline transport).
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from datetime import date

import pytest
from django.db import DatabaseError

from hpcperfstats.tests import site_smoke_import

# isort: off
# smoke_core resolves only after site_smoke_import put tests/ on sys.path.
from smoke_core import readonly_db
from smoke_core.readonly_db import (
  PROBE_SQL,
  READ_ONLY_SQLSTATE,
  RECORDED_ROWS_MAX,
  TIMEOUT_SQLSTATE,
  QueryError,
  ReadOnlyError,
  ReadOnlySession,
)
# isort: on

MODULE_PATH = site_smoke_import.HARNESS_PARENT / "smoke_core" / "readonly_db.py"
SETUP = [
  "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY",
  "SET statement_timeout = 1234",
  "SHOW transaction_read_only",
  PROBE_SQL,
]


class _Code(Exception):
  """Driver error carrying a SQLSTATE like psycopg's."""

  def __init__(self, code: str) -> None:
    super().__init__(code)
    self.sqlstate = code


def _db_error(code: str) -> DatabaseError:
  """Return a Django DatabaseError wrapping a driver error with ``code``."""
  err = DatabaseError(f"sqlstate {code}")
  err.__cause__ = _Code(code)
  return err


class _Cursor:
  """Scripted DB-API cursor used as a context manager."""

  def __init__(self, conn: _Conn) -> None:
    self.conn = conn
    self.description = None
    self._rows: list[tuple] = []

  def __enter__(self) -> _Cursor:
    return self

  def __exit__(self, *exc: object) -> None:
    return None

  def execute(self, sql: str, params: object = None) -> None:
    self.conn.executed.append((sql, params))
    if sql == PROBE_SQL:
      if self.conn.probe_error is not None:
        raise self.conn.probe_error
      return
    if sql == "SHOW transaction_read_only":
      self._rows = [(self.conn.read_only,)]
      return
    if sql.startswith("SET "):
      return
    if self.conn.query_error is not None:
      raise self.conn.query_error
    self.description = [("n",)]
    self._rows = list(self.conn.rows)

  def fetchone(self) -> tuple | None:
    return self._rows[0] if self._rows else None

  def fetchall(self) -> list[tuple]:
    return list(self._rows)


class _Conn:
  """Fake Django DatabaseWrapper whose raw link changes on reconnect."""

  def __init__(self) -> None:
    self.executed: list[tuple] = []
    self.connection: object | None = None
    self.probe_error: Exception | None = _db_error(READ_ONLY_SQLSTATE)
    self.query_error: Exception | None = None
    self.read_only = "on"
    self.unreachable = False
    self.rows: list[tuple] = [(7,)]
    self.closed = 0

  def ensure_connection(self) -> None:
    if self.unreachable:
      raise DatabaseError("could not connect")
    if self.connection is None:
      self.connection = object()

  def cursor(self) -> _Cursor:
    return _Cursor(self)

  def close(self) -> None:
    self.closed += 1
    self.connection = None


def _setup_sql(conn: _Conn) -> list[str]:
  """Return the session statements the fake saw, in order."""
  return [
    sql
    for sql, _ in conn.executed
    if sql.startswith(("SET ", "SHOW ")) or sql == PROBE_SQL
  ]


def _queries(conn: _Conn) -> list[str]:
  """Return the non-session statements (real queries) the fake saw."""
  return [
    sql for sql in (s for s, _ in conn.executed) if sql.startswith("SELECT")
  ]


def test_read_only_established_once_per_link_with_timeout_param() -> None:
  """Setup, timeout from the parameter, flag check and probe run once."""
  conn = _Conn()
  session = ReadOnlySession(conn, 1234)
  session.ensure_read_only()
  session.ensure_read_only()
  assert _setup_sql(conn) == SETUP
  assert session._raw is conn.connection


@pytest.mark.parametrize("bad", [0, -1, True, "30000", 1.5, None])
def test_statement_timeout_must_be_positive_int(bad: object) -> None:
  """A missing or zero timeout would leave queries unbounded: refused."""
  with pytest.raises(ValueError, match="statement_timeout_ms"):
    ReadOnlySession(_Conn(), bad)  # type: ignore[arg-type]


def test_probe_write_that_succeeds_refuses_and_runs_no_query() -> None:
  """A writable session raises ReadOnlyError(writable) and closes the link."""
  conn = _Conn()
  conn.probe_error = None
  session = ReadOnlySession(conn, 1234)
  with pytest.raises(ReadOnlyError, match="probe CREATE TEMP TABLE") as info:
    session.run("N", "SELECT 1 AS n", {})
  assert info.value.kind == "writable"
  assert conn.closed == 1
  assert _queries(conn) == []
  assert session._raw is None
  assert session.executed[0]["template"] == "N"
  assert "ms" not in session.executed[0]


def test_probe_failing_for_another_reason_refuses() -> None:
  """Only the read-only SQLSTATE proves the session is read-only."""
  conn = _Conn()
  conn.probe_error = _db_error("42501")
  with pytest.raises(ReadOnlyError, match="another reason") as info:
    ReadOnlySession(conn, 1234).ensure_read_only()
  assert info.value.kind == "writable"
  assert isinstance(info.value.__cause__, DatabaseError)
  assert conn.closed == 1


def test_read_only_flag_off_refuses_before_probe() -> None:
  """transaction_read_only must be on (e.g. inside an open transaction)."""
  conn = _Conn()
  conn.read_only = "off"
  with pytest.raises(ReadOnlyError, match="transaction_read_only") as info:
    ReadOnlySession(conn, 1234).ensure_read_only()
  assert info.value.kind == "writable"
  assert PROBE_SQL not in _setup_sql(conn)


def test_unreachable_db_is_unreachable_kind() -> None:
  """A failed connect is ReadOnlyError(unreachable)."""
  conn = _Conn()
  conn.unreachable = True
  with pytest.raises(ReadOnlyError, match="cannot connect") as info:
    ReadOnlySession(conn, 1234).ensure_read_only()
  assert info.value.kind == "unreachable"


def test_reconnect_rechecks_read_only() -> None:
  """A new driver connection gets the full setup and probe again."""
  conn = _Conn()
  session = ReadOnlySession(conn, 1234)
  session.run("N", "SELECT 1 AS n", {})
  first = session._raw
  conn.close()
  session.run("N", "SELECT 1 AS n", {})
  assert _setup_sql(conn) == SETUP + SETUP
  assert session._raw is not first


def test_reconnect_to_writable_session_refuses_query() -> None:
  """If the reconnected session accepts the probe write, no query runs."""
  conn = _Conn()
  session = ReadOnlySession(conn, 1234)
  session.run("N", "SELECT 1 AS n", {})
  conn.close()
  conn.probe_error = None
  with pytest.raises(ReadOnlyError):
    session.run("N", "SELECT 1 AS n", {})
  assert len(_queries(conn)) == 1


def test_query_recorded_with_sql_params_elapsed_and_capped_rows() -> None:
  """The record carries label, SQL, JSON params, ms, row count, rows."""
  conn = _Conn()
  conn.rows = [(i,) for i in range(RECORDED_ROWS_MAX + 5)]
  session = ReadOnlySession(conn, 1234)
  record: list[dict] = []
  sql = "SELECT n FROM t WHERE day = %(day)s"
  rows = session.run("DAY", sql, {"day": date(2026, 12, 1)}, record)
  assert len(rows) == RECORDED_ROWS_MAX + 5
  assert conn.executed[-1] == (sql, {"day": date(2026, 12, 1)})
  entry = record[0]
  assert entry["template"] == "DAY"
  assert entry["sql"] == sql
  assert entry["params"] == {"day": "2026-12-01"}
  assert entry["ms"] >= 0
  assert entry["row_count"] == RECORDED_ROWS_MAX + 5
  assert len(entry["rows"]) == RECORDED_ROWS_MAX
  assert session.executed == record


def test_statement_timeout_maps_to_query_error_timeout() -> None:
  """SQLSTATE 57014 is QueryError(timeout=True), recorded as timeout."""
  conn = _Conn()
  conn.query_error = _db_error(TIMEOUT_SQLSTATE)
  session = ReadOnlySession(conn, 1234)
  with pytest.raises(QueryError) as info:
    session.run("SLOW", "SELECT 1 AS n", {})
  assert info.value.timeout is True
  assert info.value.label == "SLOW"
  assert session.executed[0]["error"] == "timeout"
  assert "ms" in session.executed[0]


def test_other_db_error_uses_subclass_query_error() -> None:
  """``query_error`` picks the raised type; non-timeout errors keep text."""

  class _Mine(QueryError):
    pass

  class _Session(ReadOnlySession):
    query_error = _Mine

  conn = _Conn()
  conn.query_error = _db_error("08006")
  session = _Session(conn, 1234)
  with pytest.raises(_Mine) as info:
    session.run("X", "SELECT 1 AS n", {})
  assert info.value.timeout is False
  assert session.executed[0]["error"] == "sqlstate 08006"


def test_module_is_concatenation_safe() -> None:
  """Stdlib-only top-level imports, no __future__, relative or __main__."""
  tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
  for node in tree.body:
    if isinstance(node, ast.ImportFrom):
      assert node.level == 0
      assert node.module != "__future__"
      top = (node.module or "").split(".")[0]
    elif isinstance(node, ast.Import):
      top = node.names[0].name.split(".")[0]
    elif isinstance(node, ast.If):
      raise AssertionError("top-level if block (e.g. __name__ guard)")
    else:
      assert isinstance(
        node, (ast.Expr, ast.Assign, ast.FunctionDef, ast.ClassDef)
      ), ast.dump(node)[:80]
      continue
    assert top in sys.stdlib_module_names, top


COLLECTOR = """
import json as _json
from django.db import DatabaseError as _DbError


class _Err(Exception):
  sqlstate = READ_ONLY_SQLSTATE


class _Cur:
  description = None

  def __init__(self, log):
    self.log = log
    self.rows = []

  def __enter__(self):
    return self

  def __exit__(self, *exc):
    return None

  def execute(self, sql, params=None):
    self.log.append(sql)
    if sql == PROBE_SQL:
      raise _DbError("read-only") from _Err()
    if sql.startswith("SHOW"):
      self.rows = [("on",)]
    elif sql.startswith("SELECT"):
      self.description = [("n",)]
      self.rows = [(3,)]

  def fetchone(self):
    return self.rows[0]

  def fetchall(self):
    return self.rows


class _Conn:
  connection = None

  def __init__(self):
    self.log = []

  def ensure_connection(self):
    self.connection = self.connection or object()

  def cursor(self):
    return _Cur(self.log)

  def close(self):
    self.connection = None


_conn = _Conn()
_session = ReadOnlySession(_conn, 5000)
_rows = _session.run("N", "SELECT 3 AS n", {})
print(_json.dumps({"rows": _rows, "log": _conn.log, "ms": "ms" in _session.executed[0]}))
"""


def test_concatenated_bundle_runs_under_isolated_stdin(tmp_path) -> None:
  """Module text + a collector piped to ``python3 -I -`` runs one program."""
  bundle = MODULE_PATH.read_text(encoding="utf-8") + "\n" + COLLECTOR
  proc = subprocess.run(
    [sys.executable, "-I", "-"],
    input=bundle,
    capture_output=True,
    text=True,
    cwd=tmp_path,
    timeout=60,
    check=False,
  )
  assert proc.returncode == 0, proc.stderr
  out = json.loads(proc.stdout.strip().splitlines()[-1])
  assert out["rows"] == [{"n": 3}]
  assert out["log"][:2] == [
    "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY",
    "SET statement_timeout = 5000",
  ]
  assert out["log"][-1] == "SELECT 3 AS n"
  assert out["ms"] is True


def test_jsonable_and_sqlstate_are_shared() -> None:
  """The report helpers live in the shared module (truth_db uses them)."""
  assert readonly_db.jsonable((date(2026, 1, 2), 1)) == ["2026-01-02", 1]
  assert readonly_db.sqlstate(_db_error("25006")) == "25006"

"""Fault-layer classification and the whitelisted, read-only DB truth executor."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from django.db import DatabaseError

from hpcperfstats.tests import site_smoke_import

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import truth_db
from site_smoke.client import SmokeResponse
from site_smoke.fault_layer import (
  UNOBSERVED,
  ApiError,
  CacheState,
  cache_state_from_response,
  classify,
)
from site_smoke.finding import FAULT_LAYERS, HarnessError
from site_smoke.truth_db import TEMPLATES, TruthDB, TruthError
from smoke_core import readonly_db
# isort: on


def _resp(headers: dict, cache: str | None = None) -> SmokeResponse:
  """Build a 200 response with the given headers and cache verdict."""
  return SmokeResponse(
    200, headers, "{}", "https://h/x", 1.0, None, False, cache
  )


@pytest.mark.parametrize(
  ("db", "api", "page", "cache", "want"),
  [
    (3, ApiError(500), UNOBSERVED, None, "api_error"),
    (UNOBSERVED, 3, UNOBSERVED, None, "unknown"),
    (3, UNOBSERVED, UNOBSERVED, None, "unknown"),
    (3, 2, UNOBSERVED, None, "api"),
    (3, 2, UNOBSERVED, CacheState(False), "api"),
    (3, 2, UNOBSERVED, CacheState(True), "api_stale_cache"),
    (3, 3, 2, None, "frontend"),
    (0, 0, 0, None, "data"),
    (0, 0, UNOBSERVED, None, "data"),
  ],
)
def test_classify_returns_every_fault_layer(db, api, page, cache, want) -> None:
  """Each observation row maps to its exact fault_layer name."""
  got = classify(db, api, page, cache)
  assert got == want
  assert got in FAULT_LAYERS


def test_classify_covers_all_fault_layers() -> None:
  """Every FAULT_LAYERS value is reachable through classify."""
  reached = {
    classify(1, ApiError(503)),
    classify(UNOBSERVED, 1),
    classify(1, 2),
    classify(1, 2, cache_state=CacheState(True)),
    classify(1, 1, 2),
    classify(1, 1, 1),
  }
  assert reached == set(FAULT_LAYERS)


def test_cached_entry_stored_after_db_change_is_api_not_stale() -> None:
  """A cache entry provably newer than the DB state blames the API."""
  t = datetime(2026, 11, 30, 12, tzinfo=UTC)
  newer = CacheState(True, stored_at=t, db_changed_at=t - timedelta(hours=1))
  older = CacheState(True, stored_at=t - timedelta(hours=2), db_changed_at=t)
  assert classify(3, 2, cache_state=newer) == "api"
  assert classify(3, 2, cache_state=older) == "api_stale_cache"


def test_cache_state_server_timing_hit_and_miss() -> None:
  """Server-Timing decides when present, on any route."""
  assert cache_state_from_response(
    _resp({}, "hit"), cached_route=False
  ).from_cache
  miss = _resp({"Vary": "Cookie"}, "miss")
  assert not cache_state_from_response(miss, cached_route=True).from_cache


def test_cache_state_vary_without_identity_only_on_cached_routes() -> None:
  """Cached routes whose Vary lacks the identity header count as cache."""
  no_identity = _resp({"Vary": "Accept, Cookie"})
  fixed = _resp({"Vary": "Cookie, X-Hpc-Cache-Identity"})
  assert cache_state_from_response(no_identity, cached_route=True).from_cache
  assert not cache_state_from_response(
    no_identity, cached_route=False
  ).from_cache
  assert not cache_state_from_response(fixed, cached_route=True).from_cache
  assert not cache_state_from_response(_resp({}), cached_route=True).from_cache


def test_cache_state_stored_at_from_expires_and_max_age() -> None:
  """The entry store time is Expires minus max-age."""
  resp = _resp(
    {
      "Expires": "Mon, 30 Nov 2026 12:10:00 GMT",
      "Cache-Control": "max-age=600",
    },
    "hit",
  )
  state = cache_state_from_response(resp, cached_route=True)
  assert state.stored_at == datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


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
    if sql == readonly_db.PROBE_SQL:
      if self.conn.probe_error is not None:
        raise self.conn.probe_error
      return
    if sql.startswith("SHOW transaction_read_only"):
      self._rows = [(self.conn.read_only,)]
      return
    if sql.startswith("SET "):
      return
    if self.conn.query_error is not None:
      raise self.conn.query_error
    self.description = [("n",)]
    self._rows = [(7,)]

  def fetchone(self) -> tuple | None:
    return self._rows[0] if self._rows else None

  def fetchall(self) -> list[tuple]:
    return list(self._rows)


class _Conn:
  """Fake Django DatabaseWrapper whose raw link changes on reconnect."""

  def __init__(self) -> None:
    self.executed: list[tuple] = []
    self.connection: object | None = None
    self.probe_error: Exception | None = _db_error(
      readonly_db.READ_ONLY_SQLSTATE
    )
    self.query_error: Exception | None = None
    self.read_only = "on"
    self.unreachable = False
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
  """Return the read-only session statements the fake saw, in order."""
  return [
    sql
    for sql, _ in conn.executed
    if sql.startswith(("SET ", "SHOW ")) or sql == readonly_db.PROBE_SQL
  ]


def test_query_runs_only_whitelisted_templates() -> None:
  """An unknown template name raises before any SQL reaches the DB."""
  conn = _Conn()
  truth = TruthDB(conn, "UTC")
  with pytest.raises(KeyError, match="not whitelisted"):
    truth.query("SELECT 1", {})
  assert conn.executed == []


def test_query_rejects_params_that_do_not_match_placeholders() -> None:
  """Missing or extra parameters are refused (no ad-hoc SQL values)."""
  truth = TruthDB(_Conn(), "UTC")
  with pytest.raises(ValueError, match="do not match"):
    truth.query("DD_USER_COUNT", {"value": "a", "extra": 1})
  with pytest.raises(ValueError, match="do not match"):
    truth.query("DD_USER_COUNT", {})


def test_query_executes_template_text_and_records_it() -> None:
  """The exact template text runs with its params and lands in db_queries."""
  conn = _Conn()
  truth = TruthDB(conn, "UTC")
  record: list[dict] = []
  rows = truth.query("DD_USER_COUNT", {"value": "alice"}, record)
  assert rows == [{"n": 7}]
  assert conn.executed[-1] == (TEMPLATES["DD_USER_COUNT"], {"value": "alice"})
  assert record[0]["template"] == "DD_USER_COUNT"
  assert record[0]["params"] == {"value": "alice"}
  assert record[0]["row_count"] == 1
  assert truth.executed == record


def test_every_template_is_one_parameterized_select() -> None:
  """Templates are single SELECT statements with named placeholders only."""
  for name, sql in TEMPLATES.items():
    assert sql.lstrip().upper().startswith("SELECT"), name
    assert ";" not in sql, name
    assert "%s" not in sql, name


def test_query_timeout_maps_to_truth_error_timeout() -> None:
  """SQLSTATE 57014 becomes TruthError(timeout=True), recorded as timeout."""
  conn = _Conn()
  conn.query_error = _db_error(readonly_db.TIMEOUT_SQLSTATE)
  truth = TruthDB(conn, "UTC")
  record: list[dict] = []
  with pytest.raises(TruthError) as info:
    truth.query("T2_YEARS", {"tz": "UTC"}, record)
  assert info.value.timeout is True
  assert record[0]["error"] == "timeout"


def test_query_other_db_error_is_truth_error_not_timeout() -> None:
  """Other database errors are TruthError(timeout=False)."""
  conn = _Conn()
  conn.query_error = _db_error("08006")
  with pytest.raises(TruthError) as info:
    TruthDB(conn, "UTC").query("T2_YEARS", {"tz": "UTC"})
  assert info.value.timeout is False


def test_ensure_read_only_sets_session_and_requires_probe_failure() -> None:
  """Setup runs SET READ ONLY + timeout, checks the flag, probes once."""
  conn = _Conn()
  truth = TruthDB(conn, "UTC")
  truth.ensure_read_only()
  truth.ensure_read_only()
  assert _setup_sql(conn) == [
    "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY",
    f"SET statement_timeout = {truth_db.STATEMENT_TIMEOUT_MS}",
    "SHOW transaction_read_only",
    readonly_db.PROBE_SQL,
  ]


def test_probe_write_that_succeeds_is_a_harness_error() -> None:
  """A writable session stops the run (exit 3) and drops the connection."""
  conn = _Conn()
  conn.probe_error = None
  with pytest.raises(HarnessError) as info:
    TruthDB(conn, "UTC").ensure_read_only()
  assert info.value.finding_id == "TRUTH-DB-WRITABLE"
  assert conn.closed == 1


def test_probe_failing_for_another_reason_is_a_harness_error() -> None:
  """Only the read-only SQLSTATE proves the session is read-only."""
  conn = _Conn()
  conn.probe_error = _db_error("42501")
  with pytest.raises(HarnessError, match="another reason"):
    TruthDB(conn, "UTC").ensure_read_only()


def test_read_only_flag_off_is_a_harness_error() -> None:
  """transaction_read_only must report on."""
  conn = _Conn()
  conn.read_only = "off"
  with pytest.raises(HarnessError, match="transaction_read_only"):
    TruthDB(conn, "UTC").ensure_read_only()


def test_unreachable_db_is_a_harness_error() -> None:
  """A failed connect is TRUTH-DB-UNREACHABLE (exit 3)."""
  conn = _Conn()
  conn.unreachable = True
  with pytest.raises(HarnessError) as info:
    TruthDB(conn, "UTC").ensure_read_only()
  assert info.value.finding_id == "TRUTH-DB-UNREACHABLE"


def test_reconnect_reapplies_and_reverifies_read_only() -> None:
  """A new driver connection gets the session setup and probe again."""
  conn = _Conn()
  truth = TruthDB(conn, "UTC")
  truth.query("DD_USER_COUNT", {"value": "a"})
  conn.close()
  truth.query("DD_USER_COUNT", {"value": "a"})
  assert _setup_sql(conn).count(readonly_db.PROBE_SQL) == 2


def test_reconnect_to_a_writable_session_is_a_harness_error() -> None:
  """If the reconnected session accepts the probe write, the run stops."""
  conn = _Conn()
  truth = TruthDB(conn, "UTC")
  truth.ensure_read_only()
  conn.close()
  conn.probe_error = None
  with pytest.raises(HarnessError, match="TRUTH-DB-WRITABLE"):
    truth.query("DD_USER_COUNT", {"value": "a"})


def test_open_truth_requires_read_only_libpq_options(tmp_path) -> None:
  """Without default_transaction_read_only in OPTIONS the run stops."""
  conn = _Conn()
  conn.settings_dict = {"OPTIONS": {"options": "-c statement_timeout=1"}}
  ctx = site_smoke_import.make_ctx(tmp_path)
  with pytest.raises(HarnessError) as info:
    truth_db.open_truth(ctx, conn)
  assert info.value.finding_id == "TRUTH-DB-SETTINGS"
  assert ctx.truth is None


def test_open_truth_sets_ctx_truth_with_site_tz(tmp_path, settings) -> None:
  """A verified read-only session is stored on the context."""
  settings.TIME_ZONE = "America/Chicago"
  conn = _Conn()
  conn.settings_dict = {
    "OPTIONS": {"options": "-c default_transaction_read_only=on"}
  }
  ctx = site_smoke_import.make_ctx(tmp_path)
  truth_db.open_truth(ctx, conn)
  assert isinstance(ctx.truth, TruthDB)
  assert ctx.truth.tz == "America/Chicago"
  assert readonly_db.PROBE_SQL in _setup_sql(conn)

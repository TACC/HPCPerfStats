"""Unit tests for database-unavailability detection (pipeline exit semantics)."""

import pytest
from django.db.utils import OperationalError

from hpcperfstats.analysis.metrics.lib.db_retry import run_with_db_retry
from hpcperfstats.dbload.lib.db_unavailable import (
  DatabaseUnavailableExit,
  is_database_unavailable_error,
  is_query_bounded_failure_error,
  reraise_database_unavailable_chain,
)


@pytest.mark.parametrize(
  "message",
  [
    'connection failed: connection to server at "10.89.0.4", port 5432 failed: '
    "FATAL:  the database system is not yet accepting connections",
    "could not connect to server: Connection refused",
    'connection to server at "db" (172.18.0.2), port 5432 failed: Connection refused',
  ],
)
def test_is_database_unavailable_error_positive(message):
  assert is_database_unavailable_error(OperationalError(message))


def test_is_database_unavailable_error_statement_timeout_negative():
  assert not is_database_unavailable_error(
    OperationalError("canceling statement due to statement timeout")
  )


def test_is_query_bounded_failure_error_statement_timeout():
  assert is_query_bounded_failure_error(
    OperationalError("canceling statement due to statement timeout")
  )


def test_is_query_bounded_failure_error_connection_refused_negative():
  assert not is_query_bounded_failure_error(
    OperationalError("could not connect to server: Connection refused")
  )


def test_run_with_db_retry_exits_without_retry_on_unavailable():
  calls = {"n": 0}

  def _boom():
    calls["n"] += 1
    raise OperationalError(
      "connection failed: FATAL:  the database system is not yet accepting connections"
    )

  with pytest.raises(DatabaseUnavailableExit):
    run_with_db_retry(_boom, attempts=2)
  assert calls["n"] == 1


def test_reraise_database_unavailable_chain_nested():
  root = OperationalError("wrapper")
  root.__cause__ = OperationalError(
    "connection failed: FATAL:  the database system is shutting down"
  )
  with pytest.raises(DatabaseUnavailableExit):
    reraise_database_unavailable_chain(root, context="test")


_CLOSED = (
  "server closed the connection unexpectedly\n"
  "\tThis probably means the server terminated abnormally"
)


def _run_in_terminated_pool(task, monkeypatch):
  """Run ``task`` on a pool that ``terminate`` abandons while it queries."""
  import threading

  from hpcperfstats.dbload.lib import db_unavailable as du
  from hpcperfstats.dbload.lib.sync_timedb_session_executor import (
    SyncTimedbThreadPool,
  )

  lines: list[str] = []
  monkeypatch.setattr(du, "log_print", lambda m, *a, **k: lines.append(m))
  started, terminated = threading.Event(), threading.Event()

  def _fake_query():
    started.set()
    terminated.wait(5)
    raise OperationalError(_CLOSED)

  pool = SyncTimedbThreadPool(max_workers=1, thread_role="metrics-pool")
  result = pool.apply_async(task, (_fake_query,))
  assert started.wait(5)
  pool.terminate()
  terminated.set()
  outcome = result._future.exception(timeout=5)
  return lines, outcome


def test_run_with_db_retry_in_abandoned_task_logs_not_exiting(monkeypatch):
  """reset_pool_hard -> terminate shuts a running task's libpq socket.

  The abandoned thread then sees "server closed the connection
  unexpectedly"; nothing exits, so the line must say so (the smoke greps
  this exact prefix) while the task is still stopped.
  """
  lines, outcome = _run_in_terminated_pool(
    lambda q: run_with_db_retry(q, attempts=2), monkeypatch
  )
  assert isinstance(outcome, DatabaseUnavailableExit)
  (line,) = lines
  assert line.startswith(
    "run_with_db_retry: abandoned task after pool reset, not exiting: "
  )
  assert "database unavailable, exiting" not in line


def test_run_with_db_retry_on_live_thread_keeps_unavailable_line(monkeypatch):
  """Real unavailability outside an abandoned task keeps the exit line."""
  from hpcperfstats.dbload.lib import db_unavailable as du

  lines: list[str] = []
  monkeypatch.setattr(du, "log_print", lambda m, *a, **k: lines.append(m))

  def _closed():
    raise OperationalError(_CLOSED)

  with pytest.raises(DatabaseUnavailableExit):
    run_with_db_retry(_closed, attempts=2)
  (line,) = lines
  assert line.startswith("run_with_db_retry: database unavailable, exiting: ")

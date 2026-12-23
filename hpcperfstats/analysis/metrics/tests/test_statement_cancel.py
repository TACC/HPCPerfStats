"""update_metrics shutdown cancels metrics workers' in-flight reads.

hpcperfstats04 2026-12-22: supervisord SIGTERMed update_metrics; the drain
(``Metrics.close_pool`` -> executor join) waited on one ``metrics-pool``
worker blocked in a psycopg COPY read (``copy_fetch.run_copy_to_bytes``)
behind a loaded Postgres until ``stopwaitsecs`` ran out and the process was
SIGKILLed (``previous_exit=drain_killed``). The census shutdown poll now
sends a Postgres cancel to every compute statement in flight; the cancelled
job is a shutdown stop, not a failure, and the drain exits cleanly.
"""

from __future__ import annotations

import contextlib
import threading
import time
from types import SimpleNamespace

import pytest
from django.db.utils import OperationalError
from psycopg import pq

from hpcperfstats.analysis.metrics import update_metrics as um
from hpcperfstats.analysis.metrics.lib import (
  db_retry,
  metrics,
  statement_cancel as sc,
)
from hpcperfstats.dbload.lib import shutdown_utils

USER_CANCEL = "canceling statement due to user request"


class _FakeCopyConn:
  """psycopg-like connection whose COPY read blocks until cancel_safe()."""

  def __init__(self, active: bool = True) -> None:
    status = (
      pq.TransactionStatus.ACTIVE if active else pq.TransactionStatus.IDLE
    )
    self.pgconn = SimpleNamespace(transaction_status=status)
    self.cancelled = threading.Event()
    self.cancel_calls = 0

  def cancel_safe(self, timeout: float = 30.0) -> None:
    self.cancel_calls += 1
    self.cancelled.set()

  def copy_read(self) -> None:
    """Stand-in for psycopg ``_copy.read`` waiting on a loaded server."""
    if not self.cancelled.wait(timeout=30):
      raise AssertionError("COPY read was never cancelled")
    raise OperationalError(USER_CANCEL)


class _Connections:
  """``django.db.connections`` stand-in handing out one fake connection."""

  def __init__(self, conn: _FakeCopyConn) -> None:
    self._conn = conn

  def __getitem__(self, alias: str) -> SimpleNamespace:
    return SimpleNamespace(connection=self._conn)


class _CopyMetrics:
  """``Metrics`` stand-in whose compute blocks in the fake COPY read."""

  def __init__(self, conn: _FakeCopyConn) -> None:
    self.conn = conn
    self.calls = 0
    self.started = threading.Event()

  def compute_metrics(self, job: object) -> None:
    self.calls += 1
    self.started.set()
    self.conn.copy_read()


@pytest.fixture
def shutdown(monkeypatch):
  """Shared SIGTERM flag, restored after the test."""
  flag = [False]
  monkeypatch.setattr(shutdown_utils, "shutdown_requested", flag)
  monkeypatch.setattr(um, "shutdown_requested", flag)
  return flag


@pytest.fixture
def lines(monkeypatch):
  out: list[str] = []
  monkeypatch.setattr(um, "log_print", lambda m, *a, **k: out.append(str(m)))
  monkeypatch.setattr(metrics, "log_print", lambda *a, **k: None)
  return out


def test_sigterm_cancels_blocked_copy_and_close_pool_returns(
  monkeypatch, shutdown, lines
):
  """The incident: a worker blocked in a COPY read. With the shutdown flag
  set, the census poll cancels it, the job ends as ``shutdown_cancelled``
  (not ``worker_db_error``, not retried) and ``close_pool`` returns well
  inside supervisord's ``stopwaitsecs``."""
  conn = _FakeCopyConn()
  monkeypatch.setattr(sc, "connections", _Connections(conn))
  monkeypatch.setattr(
    metrics,
    "_pg_session_statement_timeout_for_metrics_worker",
    contextlib.nullcontext,
  )
  monkeypatch.setattr(db_retry, "close_old_connections", lambda: None)
  monkeypatch.setattr(um, "SHUTDOWN_POLL_S", 0.02)
  manager = metrics.Metrics()
  monkeypatch.setattr(manager, "_worker_thread_count", lambda: 2)
  fake = _CopyMetrics(conn)
  job = SimpleNamespace(jid="4242")
  result = manager.ensure_pool().apply_async(metrics._unwrap, ((fake, job),))
  assert fake.started.wait(timeout=5), result.get(timeout=1)
  recorded: list[int] = []
  census = um._ProcessCensus(
    interval_s=3600, on_drain_cancelled=recorded.append
  )
  shutdown[0] = True
  census.start()
  try:
    t0 = time.monotonic()
    manager.close_pool()
    elapsed = time.monotonic() - t0
  finally:
    census.stop()
  assert elapsed < 5.0
  outcome = result.get(timeout=1)
  assert outcome["status"] == "shutdown_cancelled"
  assert fake.calls == 1
  assert conn.cancel_calls == 1
  assert recorded == [1]
  cancel_lines = [m for m in lines if m.startswith("metrics drain cancel ")]
  assert cancel_lines == [
    "metrics drain cancel statements n=1 total=1 after_s=0"
  ]


def test_cancel_skips_idle_and_unregistered_connections(monkeypatch):
  """Only a registered thread with a statement in flight is cancelled: an
  idle backend is skipped, and once the compute block exits (persist runs
  after it) the thread is no longer registered."""
  idle = _FakeCopyConn(active=False)
  monkeypatch.setattr(sc, "connections", _Connections(idle))
  with sc.cancellable_statements():
    assert sc.cancel_registered_statements() == 0
  persist = _FakeCopyConn()
  monkeypatch.setattr(sc, "connections", _Connections(persist))
  with sc.cancellable_statements():
    pass
  assert sc.cancel_registered_statements() == 0
  assert persist.cancel_calls == 0 and idle.cancel_calls == 0
  assert sc._REGISTERED == {}


def test_user_cancel_is_a_shutdown_stop_only_during_shutdown(shutdown):
  """Without the shutdown flag (an operator ``pg_cancel_backend``) the
  error stays a DB error; a statement timeout is never a shutdown stop."""
  cancel = OperationalError(USER_CANCEL)
  timeout = OperationalError("canceling statement due to statement timeout")
  assert not sc.is_shutdown_statement_cancel(cancel)
  shutdown[0] = True
  assert sc.is_shutdown_statement_cancel(cancel)
  assert not sc.is_shutdown_statement_cancel(timeout)


def test_db_retry_does_not_rerun_a_shutdown_cancel(shutdown):
  """``_unwrap``'s ``run_with_db_retry(attempts=2)`` re-ran the compute (a
  second COPY) after the cancel; a shutdown cancel raises at once."""
  shutdown[0] = True
  calls = []

  def boom() -> None:
    calls.append(1)
    raise OperationalError(USER_CANCEL)

  with pytest.raises(OperationalError):
    db_retry.run_with_db_retry(boom, attempts=2)
  assert calls == [1]


def test_shutdown_cancelled_job_is_not_a_failure(monkeypatch):
  """No failure memory entry, so no backoff and no first-failure line."""
  monkeypatch.setattr(um, "_JOB_FAILURE_MEMORY", {})
  um._note_job_outcome(
    {"jid": "4242", "ok": False, "failure_kind": "shutdown_cancelled"}
  )
  assert um._JOB_FAILURE_MEMORY == {}
  assert "shutdown_cancelled" not in um._WORKER_FAILURE_KINDS


@pytest.mark.django_db(transaction=True)
def test_cancel_interrupts_a_real_postgres_statement_from_another_thread(
  shutdown,
):
  """PostgreSQL proof: the census thread's cancel reaches a worker
  thread's own Django backend mid-statement, the statement raises at once
  and the error is classified as a shutdown stop."""
  from django.db import connection, connections

  if connection.vendor != "postgresql":
    pytest.skip("Postgres cancel requests need PostgreSQL")
  errors: list[BaseException] = []
  connected = threading.Event()

  def worker() -> None:
    try:
      with sc.cancellable_statements(), connections["default"].cursor() as cur:
        cur.execute("SELECT 1")
        connected.set()
        cur.execute("SELECT pg_sleep(60)")
    except Exception as exc:
      errors.append(exc)
    finally:
      connections.close_all()

  thread = threading.Thread(target=worker)
  thread.start()
  assert connected.wait(timeout=30)
  shutdown[0] = True
  sent, deadline = 0, time.monotonic() + 10
  while not sent and time.monotonic() < deadline:
    sent = sc.cancel_registered_statements()
    time.sleep(0.05)
  t0 = time.monotonic()
  thread.join(timeout=10)
  assert not thread.is_alive()
  assert time.monotonic() - t0 < 10
  assert sent == 1
  (exc,) = errors
  assert isinstance(exc, OperationalError), repr(exc)
  assert sc.is_shutdown_statement_cancel(exc), str(exc)


def test_drain_cancel_line_is_rate_limited_and_reports_every_cancel(
  monkeypatch, lines
):
  """One line per DRAIN_CANCEL_LOG_INTERVAL_S however often the census
  polls; cancels made in between are counted on the next line (n=), and
  the record callback sees the running total each time it grows."""
  sent = iter([2, 1, 0, 3, 0])
  monkeypatch.setattr(um, "cancel_registered_statements", lambda: next(sent))
  recorded: list[int] = []
  census = um._ProcessCensus(
    interval_s=3600, on_drain_cancelled=recorded.append
  )
  step = um.DRAIN_CANCEL_LOG_INTERVAL_S
  for now in (0.0, 1.0, 2.0, step + 0.5, step + 1.0):
    census._on_shutdown_poll(now)
  got = [m for m in lines if m.startswith("metrics drain cancel ")]
  assert got == [
    "metrics drain cancel statements n=2 total=2 after_s=0",
    f"metrics drain cancel statements n=4 total=6 after_s={int(step + 0.5)}",
  ]
  assert recorded == [2, 3, 6]

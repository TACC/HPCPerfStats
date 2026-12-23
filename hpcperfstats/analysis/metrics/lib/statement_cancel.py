"""
Cancel metrics workers' in-flight compute statements when update_metrics stops.

A metrics-pool thread registers its Django backend for the duration of a
job's compute (``metrics._unwrap``: the COPY fetch, bound bisection and every
other read). After SIGTERM the census thread calls
``cancel_registered_statements`` on each shutdown poll, which sends a
Postgres cancel request for every registered backend that has a statement
in flight, so the drain does not wait for a slow server. The persist runs
after the compute block, unregistered, so a commit is never cancelled. The
cancelled statement raises ``canceling statement due to user request`` in
its worker, and ``is_shutdown_statement_cancel`` makes that a shutdown stop
(``shutdown_cancelled``), not a job failure.

Attributes:
  SHUTDOWN_CANCEL_MARKER: Lower-cased Postgres message of a cancel request.
  STATEMENT_CANCEL_TIMEOUT_S: Bound of one cancel request to the server.
  _LOCK: Guards ``_REGISTERED``; held across a cancel pass so a thread
    leaving its compute block waits until no cancel can still target it.
  _REGISTERED: Thread ident -> Django ``DatabaseWrapper`` of every thread
    inside ``cancellable_statements``.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from typing import Any

from django.db import connections
from psycopg import pq

from hpcperfstats.dbload.lib import shutdown_utils

SHUTDOWN_CANCEL_MARKER = "canceling statement due to user request"
STATEMENT_CANCEL_TIMEOUT_S = 5.0
_LOCK = threading.Lock()
_REGISTERED: dict[int, Any] = {}


@contextlib.contextmanager
def cancellable_statements(alias: str = "default") -> Iterator[None]:
  """
  Let ``cancel_registered_statements`` cancel this thread's statements.

  Args:
    alias (str): Django database alias whose thread-local backend is
      registered.

  Yields:
    None: While the calling thread is registered.

  Examples:
    >>> with cancellable_statements():
    ...   threading.get_ident() in _REGISTERED
    True
  """
  ident = threading.get_ident()
  with _LOCK:
    _REGISTERED[ident] = connections[alias]
  try:
    yield
  finally:
    with _LOCK:
      _REGISTERED.pop(ident, None)


def cancel_registered_statements() -> int:
  """
  Send a Postgres cancel for each registered backend with a statement running.

  A backend whose libpq status is not ``ACTIVE`` (idle, not connected, not
  PostgreSQL) is skipped. psycopg ``cancel_safe`` is safe to call from
  another thread and waits at most ``STATEMENT_CANCEL_TIMEOUT_S``; a failed
  request is skipped and retried by the next shutdown poll.

  Returns:
    int: Cancel requests sent.

  Examples:
    >>> cancel_registered_statements()
    0
  """
  sent = 0
  with _LOCK:
    for wrapper in _REGISTERED.values():
      raw = getattr(wrapper, "connection", None)
      try:
        if raw.pgconn.transaction_status != pq.TransactionStatus.ACTIVE:
          continue
        raw.cancel_safe(timeout=STATEMENT_CANCEL_TIMEOUT_S)
      except Exception:
        continue
      sent += 1
  return sent


def is_shutdown_statement_cancel(exc: BaseException) -> bool:
  """
  Return True when ``exc`` is a cancel request received during shutdown.

  Outside shutdown a user-request cancel (an operator's
  ``pg_cancel_backend``) stays an ordinary DB error.

  Args:
    exc (BaseException): Exception raised by a database call.

  Returns:
    bool: True when the shutdown flag is set and ``exc`` carries
      ``SHUTDOWN_CANCEL_MARKER``.

  Examples:
    >>> is_shutdown_statement_cancel(RuntimeError(SHUTDOWN_CANCEL_MARKER))
    False
  """
  return bool(shutdown_utils.shutdown_requested[0]) and (
    SHUTDOWN_CANCEL_MARKER in str(exc).lower()
  )

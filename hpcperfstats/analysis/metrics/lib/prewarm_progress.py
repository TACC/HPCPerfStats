"""
Progress heartbeats from a prewarm worker process to its parent.

``prewarm_process_pool.PrewarmWorker.run`` kills a worker only after
``metrics_run_stall_timeout_s`` seconds without progress, so a large job
that keeps fetching COPY chunks and building artifacts is never killed for
its total run time. The worker installs its pipe here at start
(``install``); the hooks on the job path (each COPY chunk in
``copy_fetch.fetch_job_frame``, each ``phase_profile.phase`` entry) call
``report_prewarm_progress``, which sends a short stage label to the parent
at most once per ``PROGRESS_MIN_INTERVAL_S``.

Outside a prewarm worker (metrics threads, in-thread prewarm with
``metrics_prewarm_processes=0``, web, tests) no pipe is installed and a
report is one global read. The module is stdlib only so the hot-path
modules can import it without Django.

Attributes:
  PROGRESS_MIN_INTERVAL_S: Smallest gap between two progress messages.
  _CONN: This worker's pipe end to the parent, or None.
  _LOCK: Serialises sends on the pipe (result and progress).
  _LAST_SENT: ``time.monotonic()`` of the last progress message.
"""

from __future__ import annotations

import contextlib
import threading
import time
from typing import Any

PROGRESS_MIN_INTERVAL_S = 1.0

_CONN: Any = None
_LOCK = threading.Lock()
_LAST_SENT = float("-inf")


def install(conn: Any) -> None:
  """
  Route progress reports to ``conn`` (the worker's end of its pipe).

  Args:
    conn (Any): ``multiprocessing`` connection, or None to turn reports
      off.

  Returns:
    None

  Examples:
    >>> install(None)
  """
  global _CONN, _LAST_SENT
  with _LOCK:
    _CONN, _LAST_SENT = conn, float("-inf")


def send_to_parent(message: Any) -> None:
  """
  Send one message to the parent under the pipe lock (job results).

  Args:
    message (Any): Picklable message.

  Returns:
    None

  Raises:
    OSError: The pipe is closed (the parent killed this worker).

  Examples:
    >>> send_to_parent({"ok": True})  # doctest: +SKIP
  """
  with _LOCK:
    _CONN.send(message)


def report_prewarm_progress(stage: str, count: int | None = None) -> None:
  """
  Tell the parent this worker made progress; no-op outside a worker.

  Rate-limited to one message per ``PROGRESS_MIN_INTERVAL_S``; a report
  inside the interval is dropped (the next one carries the newer stage).
  A closed pipe is ignored here: the job's result send reports it.

  Args:
    stage (str): Progress point (``copy_chunk``, a phase name).
    count (int | None): Units done in this stage (COPY chunks), if any.

  Returns:
    None

  Examples:
    >>> report_prewarm_progress("copy_chunk", 3)
  """
  global _LAST_SENT
  if _CONN is None:
    return
  now = time.monotonic()
  if now - _LAST_SENT < PROGRESS_MIN_INTERVAL_S:
    return
  with _LOCK:
    if _CONN is None or now - _LAST_SENT < PROGRESS_MIN_INTERVAL_S:
      return
    _LAST_SENT = now
    with contextlib.suppress(OSError):
      _CONN.send(stage if count is None else f"{stage}:{count}")

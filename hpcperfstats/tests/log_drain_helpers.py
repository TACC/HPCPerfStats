"""Test helper: wait for the async ``log_print`` drain thread to write."""

from __future__ import annotations

import io
import threading

from hpcperfstats.dbload.lib import print_utils


def flush_log_print_queue(timeout_s: float = 30.0) -> None:
  """
  Block until the async log drain queue has flushed prior lines.

  Appends a barrier event so in-flight writes that already left the queue
  are still observed before return (empty-queue alone races the writer).

  Args:
    timeout_s (float): Maximum seconds to wait for the queue to drain.
  """
  done = threading.Event()
  print_utils._ensure_log_drain_thread()
  with print_utils._log_drain_cond:
    # Null stream: barrier only; drain loop still sets ``done``.
    print_utils._log_drain_queue.append((io.StringIO(), "", False, done))
    print_utils._log_drain_cond.notify()
  done.wait(timeout=float(timeout_s))

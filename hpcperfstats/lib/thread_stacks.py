"""
Folded stack samples of live threads, logged one line per distinct stack.

Each caller picks the threads and the line prefix.

Attributes:
  STALL_STACK_DEPTH: Innermost frames a stack sample logs per thread.
  STALL_STACK_THREAD_NAMES: Thread names listed per folded stack line.
"""

from __future__ import annotations

import os
import sys
import threading
import traceback
from collections.abc import Callable

from hpcperfstats.dbload.lib.print_utils import log_print

STALL_STACK_DEPTH = 12
STALL_STACK_THREAD_NAMES = 4


def log_thread_stacks(
  head: str, context: str, select: Callable[[threading.Thread], bool]
) -> None:
  """
  Log the current stack of each selected thread, identical stacks folded.

  One ``<head> <context> n= threads= stack=`` line per distinct stack:
  ``n=`` threads share it, up to ``STALL_STACK_THREAD_NAMES`` of their
  names, and its innermost ``STALL_STACK_DEPTH`` frames as
  ``file:line:function``, innermost first; the most shared stack first.
  Read-only and never raises: any error logs one
  ``WARNING <head> failed:`` line instead.

  Args:
    head (str): Line prefix, for example ``metrics drain stack``.
    context (str): ``key=value`` tokens logged after ``head``.
    select (Callable[[threading.Thread], bool]): True for each live thread
      whose stack is sampled.

  Returns:
    None

  Examples:
    >>> log_thread_stacks("metrics drain stack", "after_s=60", lambda t: 0)
  """
  try:
    frames = sys._current_frames()
    names_by_stack: dict[str, list[str]] = {}
    for thread in threading.enumerate():
      frame = frames.get(thread.ident)
      if frame is None or not select(thread):
        continue
      summary = traceback.StackSummary.extract(
        traceback.walk_stack(frame),
        limit=STALL_STACK_DEPTH,
        lookup_lines=False,
      )
      stack = " < ".join(
        f"{os.path.basename(f.filename)}:{f.lineno}:{f.name}" for f in summary
      )
      names_by_stack.setdefault(stack, []).append(thread.name)
    for stack, names in sorted(
      names_by_stack.items(), key=lambda item: -len(item[1])
    ):
      names.sort()
      shown = ",".join(names[:STALL_STACK_THREAD_NAMES])
      more = ",..." if len(names) > STALL_STACK_THREAD_NAMES else ""
      log_print(
        f"{head} {context} n={len(names)} threads={shown}{more} stack={stack}",
        flush=True,
      )
  except Exception as exc:
    log_print(f"WARNING {head} failed: {type(exc).__name__}: {exc}", flush=True)

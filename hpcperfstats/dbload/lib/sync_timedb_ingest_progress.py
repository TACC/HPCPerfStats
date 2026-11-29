"""
Ingest worker progress heartbeat and idle-stall helpers.

There is no timer: the stall is evaluated at progress checkpoints. A
checkpoint whose progress counter advanced records progress; a checkpoint
whose counter did not advance raises ``IngestPerFileTimeoutError`` with
``stage=idle_stall`` once ``sync_ingest_stall_idle_s`` has passed since the
last recorded progress, for coordinator soft-requeue. Only forward progress
(the read counter advancing, or a write batch) resets the window, so a wait
or a long write is never charged as idle.

Attributes:
  _ingest_idle_stall_s: ContextVar idle window for the active task.
  _ingest_last_progress_mono: ContextVar monotonic time of the last progress.
  _ingest_progress_path: ContextVar path label for idle-stall errors.
  _ingest_progress_units: ContextVar highest progress counter seen by
    :func:`record_ingest_progress` for the active task.
"""

from __future__ import annotations

import contextvars
import time
from typing import Any

import hpcperfstats.dbload.lib.conf_parser as cfg

_ingest_last_progress_mono: contextvars.ContextVar[float | None] = (
  contextvars.ContextVar("ingest_last_progress_mono", default=None)
)
_ingest_idle_stall_s: contextvars.ContextVar[float | None] = (
  contextvars.ContextVar(
    "ingest_idle_stall_s",
    default=None,
  )
)
_ingest_progress_path: contextvars.ContextVar[str | None] = (
  contextvars.ContextVar(
    "ingest_progress_path",
    default=None,
  )
)
_ingest_progress_units: contextvars.ContextVar[int | None] = (
  contextvars.ContextVar(
    "ingest_progress_units",
    default=None,
  )
)


def _now() -> float:
  """
  Return the monotonic clock reading used for idle-stall accounting.

  Returns:
    float: ``time.monotonic()`` seconds.

  Examples:
    >>> _now() >= 0.0
    True
  """
  return time.monotonic()


def begin_ingest_progress(
  stats_file: str,
  *,
  idle_s: float | None = None,
  clock: Any | None = None,
) -> tuple[Any, Any, Any, Any]:
  """
  Start a progress window for one ingest worker task.

  Args:
    stats_file (str): Absolute closed raw stats path for idle-stall errors.
    idle_s (float | None): Idle window seconds; ``None`` reads INI.
    clock (Any | None): Monotonic clock callable; ``None`` uses
      :func:`_now`.

  Returns:
    tuple[Any, Any, Any, Any]: ContextVar reset tokens
    ``(progress, idle, path, units)``.

  Examples:
    >>> toks = begin_ingest_progress("/x", idle_s=0.0)
    >>> end_ingest_progress(toks)
  """
  if idle_s is None:
    idle_s = float(cfg.get_sync_ingest_stall_idle_s())
  idle_s = max(0.0, float(idle_s))
  now = float(clock() if clock is not None else _now())
  t_progress = _ingest_last_progress_mono.set(now)
  t_idle = _ingest_idle_stall_s.set(idle_s if idle_s > 0.0 else None)
  t_path = _ingest_progress_path.set(str(stats_file))
  t_units = _ingest_progress_units.set(None)
  return t_progress, t_idle, t_path, t_units


def end_ingest_progress(tokens: tuple[Any, Any, Any, Any] | None) -> None:
  """
  Reset progress ContextVars after ``begin_ingest_progress``.

  Args:
    tokens (tuple[Any, Any, Any, Any] | None): Tokens from
      ``begin_ingest_progress``.

  Returns:
    None

  Examples:
    >>> end_ingest_progress(None)
  """
  if not tokens:
    return
  t_progress, t_idle, t_path, t_units = tokens
  _ingest_last_progress_mono.reset(t_progress)
  _ingest_idle_stall_s.reset(t_idle)
  _ingest_progress_path.reset(t_path)
  _ingest_progress_units.reset(t_units)


def touch_ingest_progress(*, clock: Any | None = None) -> None:
  """
  Record forward progress and restart the idle-stall window.

  Call only when work advanced (a write batch, or task start); a checkpoint
  that may not have advanced uses :func:`record_ingest_progress`.

  Args:
    clock (Any | None): Monotonic clock callable; ``None`` uses
      :func:`_now`.

  Returns:
    None

  Examples:
    >>> touch_ingest_progress()
  """
  if (
    _ingest_idle_stall_s.get() is None
    and _ingest_last_progress_mono.get() is None
  ):
    return
  _ingest_last_progress_mono.set(
    float(clock() if clock is not None else _now())
  )


def record_ingest_progress(
  units: int,
  *,
  stats_file: str | None = None,
  stage: str = "idle_stall",
) -> None:
  """
  Progress checkpoint: record progress when ``units`` advanced, else check.

  ``units`` is a per-task counter that only grows while work advances (bytes
  read). A higher value than the last checkpoint restarts the idle window; an
  equal or lower value means this checkpoint made no progress, so the time
  since the last progress is checked against ``sync_ingest_stall_idle_s``.

  Args:
    units (int): Current value of the task's progress counter.
    stats_file (str | None): Path label; defaults to the begun progress path.
    stage (str): Stage token packed into the timeout (default ``idle_stall``).

  Returns:
    None

  Raises:
    IngestPerFileTimeoutError: When the counter did not advance and the idle
      window has passed since the last progress.

  Examples:
    >>> record_ingest_progress(1)
  """
  if _ingest_idle_stall_s.get() is None:
    return
  current = int(units or 0)
  previous = _ingest_progress_units.get()
  if previous is None or current > previous:
    _ingest_progress_units.set(current)
    _ingest_last_progress_mono.set(_now())
    return
  raise_if_ingest_idle_stalled(stats_file, stage)


def raise_if_ingest_idle_stalled(
  stats_file: str | None = None,
  stage: str = "idle_stall",
  *,
  clock: Any | None = None,
) -> None:
  """
  Raise a rich timeout when no progress occurred for the idle window.

  Args:
    stats_file (str | None): Path label; defaults to the begun progress path.
    stage (str): Stage token packed into the timeout (default ``idle_stall``).
    clock (Any | None): Monotonic clock callable; ``None`` uses
      :func:`_now`.

  Returns:
    None

  Raises:
    IngestPerFileTimeoutError: When idle stall is exceeded.

  Examples:
    >>> raise_if_ingest_idle_stalled("/x")
  """
  idle_s = _ingest_idle_stall_s.get()
  if idle_s is None or float(idle_s) <= 0.0:
    return
  last = _ingest_last_progress_mono.get()
  if last is None:
    return
  now = float(clock() if clock is not None else _now())
  elapsed_idle = now - float(last)
  if elapsed_idle < float(idle_s):
    return
  path = str(stats_file or _ingest_progress_path.get() or "")
  from hpcperfstats.dbload.sync_timedb import IngestPerFileTimeoutError

  raise IngestPerFileTimeoutError(path, stage or "idle_stall", elapsed_idle)

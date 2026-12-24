"""
Liveness indicators of the sync_timedb queue orchestrator.

Signals the live smoke reads from the log without touching production
(``thread_start`` and the census clock tokens are in ``daemon_telemetry``):

* ``coord_idle_s=ingest:<s>,append:<s>,day_close:<s>`` on the census: seconds
  since each coordinator loop last iterated (``coord_beat``).
* ``dc_stage=<day>:<stage>:<age_s>:<idle_s>`` on the census: the oldest
  running day_close stage. ``stage_mark`` records the stage a day-close
  worker entered, stage work loops call ``stage_heartbeat`` (also from
  helper threads, by day), and ``stage_clear`` drops the worker's entry when
  its job ends.

Every structure is guarded by its own lock: the pipeline runs free-threaded.

Attributes:
  COORDINATORS: ``coord_idle_s`` keys in census order.
  STAGE_STALL_S: A stage with no heartbeat for this long is stalled.
  _COORD_LOCK: Guards ``_COORD_BEAT``.
  _COORD_BEAT: Coordinator key -> monotonic time of its last loop iteration.
  _STAGE_LOCK: Guards ``_STAGES``.
  _STAGES: Day-close worker thread ident -> ``[day, stage, entered_mono,
    beat_mono]``.
"""

from __future__ import annotations

import functools
import threading
import time
from collections.abc import Callable
from typing import Any

from hpcperfstats.dbload.lib.sync_timedb_roles import DAY_CLOSE_STAGES

COORDINATORS = ("ingest", "append", "day_close")
STAGE_STALL_S = 1800.0

_COORD_LOCK = threading.Lock()
_COORD_BEAT: dict[str, float] = {}
_STAGE_LOCK = threading.Lock()
_STAGES: dict[int, list] = {}


def coord_beat(name: str) -> None:
  """
  Record one loop iteration of coordinator ``name``.

  Args:
    name (str): One of ``COORDINATORS``.

  Returns:
    None

  Examples:
    >>> coord_beat("ingest")
    >>> coord_idle_token(now=_COORD_BEAT["ingest"]).split(",")[0]
    'coord_idle_s=ingest:0'
  """
  now = time.monotonic()
  with _COORD_LOCK:
    _COORD_BEAT[name] = now


def coord_idle_token(now: float | None = None) -> str:
  """
  Return ``coord_idle_s=ingest:<s>,append:<s>,day_close:<s>``.

  A coordinator that has not iterated yet shows ``-``.

  Args:
    now (float | None): Monotonic now (tests inject).

  Returns:
    str: The census token.

  Examples:
    >>> coord_idle_token().split("=")[0]
    'coord_idle_s'
  """
  t = time.monotonic() if now is None else float(now)
  with _COORD_LOCK:
    beats = dict(_COORD_BEAT)
  parts = []
  for name in COORDINATORS:
    beat = beats.get(name)
    parts.append(f"{name}:{'-' if beat is None else int(max(0.0, t - beat))}")
  return "coord_idle_s=" + ",".join(parts)


def stage_mark(day: str, stage: str) -> None:
  """
  Record that this day-close worker entered ``stage`` for ``day``.

  Args:
    day (str): ``YYYY-MM-DD``.
    stage (str): A ``DAY_CLOSE_STAGES`` entry.

  Returns:
    None

  Raises:
    ValueError: When ``stage`` is not in ``DAY_CLOSE_STAGES``.

  Examples:
    >>> stage_mark("2026-01-02", "seal")
    >>> dc_stage_token().startswith("dc_stage=2026-01-02:seal:")
    True
    >>> stage_clear()
    >>> stage_mark("2026-01-02", "not_a_stage")
    Traceback (most recent call last):
    ...
    ValueError: unknown day_close stage: 'not_a_stage'
  """
  if stage not in DAY_CLOSE_STAGES:
    raise ValueError(f"unknown day_close stage: {stage!r}")
  now = time.monotonic()
  with _STAGE_LOCK:
    _STAGES[threading.get_ident()] = [str(day), stage, now, now]


def stage_heartbeat(day: str | None = None) -> None:
  """
  Mark progress of this worker's running stage, or of ``day``'s stage.

  Stage work loops call it; a loop on a helper thread (seal, verify pool)
  passes the day so the day-close worker's entry is found.

  Args:
    day (str | None): ``YYYY-MM-DD`` of the stage, or None for this thread's.

  Returns:
    None

  Examples:
    >>> stage_heartbeat("2099-01-01")
  """
  now = time.monotonic()
  ident = threading.get_ident()
  with _STAGE_LOCK:
    for key, entry in _STAGES.items():
      if key == ident or (day is not None and entry[0] == day):
        entry[3] = now


def stalled_stages(now: float | None = None) -> list[tuple[int, str, str, int]]:
  """
  Return the running day_close stages with no heartbeat for STAGE_STALL_S.

  Args:
    now (float | None): Monotonic now (tests inject).

  Returns:
    list[tuple[int, str, str, int]]: ``(worker thread ident, day, stage,
    idle seconds)`` per stalled stage.

  Examples:
    >>> stalled_stages()
    []
  """
  t = time.monotonic() if now is None else float(now)
  with _STAGE_LOCK:
    entries = [(ident, *entry) for ident, entry in _STAGES.items()]
  return [
    (ident, day, stage, int(t - beat))
    for ident, day, stage, _entered, beat in entries
    if t - beat >= STAGE_STALL_S
  ]


def stage_clear() -> None:
  """
  Drop this worker's running stage (its day_close job ended).

  Returns:
    None

  Examples:
    >>> stage_clear()
    >>> dc_stage_token()
    'dc_stage=-'
  """
  with _STAGE_LOCK:
    _STAGES.pop(threading.get_ident(), None)


def clears_day_close_stage(
  fn: Callable[..., Any],
) -> Callable[..., Any]:
  """
  Wrap a day_close job so its worker's stage entry is dropped on any exit.

  Args:
    fn (Callable[..., Any]): The day_close job function.

  Returns:
    Callable[..., Any]: ``fn`` with ``stage_clear`` in a ``finally``.

  Examples:
    >>> @clears_day_close_stage
    ... def job():
    ...   stage_mark("2026-01-02", "seal")
    ...   return "complete"
    >>> job(), dc_stage_token()
    ('complete', 'dc_stage=-')
  """

  @functools.wraps(fn)
  def _job(*args: Any, **kwargs: Any) -> Any:
    """
    Run the day_close job, then drop this worker's stage entry.

    Args:
      *args (Any): Positional arguments of the wrapped job.
      **kwargs (Any): Keyword arguments of the wrapped job.

    Returns:
      Any: The job's return value.

    Examples:
      >>> clears_day_close_stage(lambda: 1)()
      1
    """
    try:
      return fn(*args, **kwargs)
    finally:
      stage_clear()

  return _job


def dc_stage_token(now: float | None = None) -> str:
  """
  Return ``dc_stage=<day>:<stage>:<age_s>:<idle_s>`` for the oldest stage.

  ``age_s`` counts from the stage mark, ``idle_s`` from its last heartbeat;
  ``dc_stage=-`` when no day-close stage runs.

  Args:
    now (float | None): Monotonic now (tests inject).

  Returns:
    str: The census token.

  Examples:
    >>> dc_stage_token()
    'dc_stage=-'
  """
  t = time.monotonic() if now is None else float(now)
  with _STAGE_LOCK:
    entries = [list(e) for e in _STAGES.values()]
  if not entries:
    return "dc_stage=-"
  day, stage, entered, beat = min(entries, key=lambda e: e[2])
  age = int(max(0.0, t - entered))
  idle = int(max(0.0, t - beat))
  return f"dc_stage={day}:{stage}:{age}:{idle}"

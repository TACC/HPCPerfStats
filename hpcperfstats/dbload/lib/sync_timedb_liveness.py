"""
Liveness indicators of the sync_timedb queue orchestrator.

Signals the live smoke reads from the log without touching production:

* ``queue_orchestrator thread_start role=<role>``: one INFO line the first
  time a thread of each role starts in this process (``note_thread_start``).
  Every sync_timedb thread entry sets its role through ``set_thread_role``.
* ``coord_idle_s=ingest:<s>,append:<s>,day_close:<s>`` on the census: seconds
  since each coordinator loop last iterated (``coord_beat``).
* ``dc_stage=<day>:<stage>:<age_s>:<idle_s>`` on the census: the oldest
  running day_close stage. ``stage_mark`` records the stage a day-close
  worker entered, stage work loops call ``stage_heartbeat`` (also from
  helper threads, by day), and ``stage_clear`` drops the worker's entry when
  its job ends.
* ``uptime_s=`` and ``census_gap_s=`` (seconds since the previous census
  line) from ``census_clock_tokens``.

Every structure is guarded by its own lock: the pipeline runs free-threaded.

Attributes:
  SYNC_TIMEDB_SCRIPT: Script name whose process and threads log
    ``thread_start``.
  COORDINATORS: ``coord_idle_s`` keys in census order.
  _PROCESS_START_MONO: Monotonic time this module was imported (boot).
  _THREAD_START_LOCK: Guards ``_STARTED_ROLES``.
  _STARTED_ROLES: Roles that already logged ``thread_start``.
  _COORD_LOCK: Guards ``_COORD_BEAT``.
  _COORD_BEAT: Coordinator key -> monotonic time of its last loop iteration.
  _STAGE_LOCK: Guards ``_STAGES``.
  _STAGES: Day-close worker thread ident -> ``[day, stage, entered_mono,
    beat_mono]``.
  _CENSUS_LOCK: Guards ``_LAST_CENSUS_MONO``.
  _LAST_CENSUS_MONO: Monotonic time of the previous census line, or None.
"""

from __future__ import annotations

import functools
import threading
import time
from collections.abc import Callable
from typing import Any

from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.process_title import (
  resolve_script_process_title_name,
  set_daemon_thread_title,
)
from hpcperfstats.dbload.lib.sync_timedb_roles import DAY_CLOSE_STAGES

SYNC_TIMEDB_SCRIPT = "sync_timedb.py"
COORDINATORS = ("ingest", "append", "day_close")

_PROCESS_START_MONO = time.monotonic()
_THREAD_START_LOCK = threading.Lock()
_STARTED_ROLES: set[str] = set()
_COORD_LOCK = threading.Lock()
_COORD_BEAT: dict[str, float] = {}
_STAGE_LOCK = threading.Lock()
_STAGES: dict[int, list] = {}
_CENSUS_LOCK = threading.Lock()
_LAST_CENSUS_MONO: float | None = None


def note_thread_start(role: str) -> None:
  """
  Log ``queue_orchestrator thread_start role=<role>`` once per process.

  Only a process whose script resolves to ``sync_timedb.py`` logs; other
  importers (tests, doctests, ``sync_timedb_archive.py``) stay silent.

  Args:
    role (str): Thread role (``SYNC_TIMEDB_THREAD_ROLES`` entry).

  Returns:
    None

  Examples:
    >>> _STARTED_ROLES.add("doctest-role")
    >>> note_thread_start("doctest-role")
  """
  if resolve_script_process_title_name() != SYNC_TIMEDB_SCRIPT:
    return
  with _THREAD_START_LOCK:
    if role in _STARTED_ROLES:
      return
    _STARTED_ROLES.add(role)
  log_print(f"queue_orchestrator thread_start role={role}", flush=True)


def set_thread_role(
  role: str,
  *,
  title: str = "",
  script_name: str | None = SYNC_TIMEDB_SCRIPT,
) -> None:
  """
  Title the current thread with its role and note the role's first start.

  Shared pools also run in ``listend.py`` and ``update_metrics.py``; only a
  ``sync_timedb.py`` thread of the ``sync_timedb.py`` process logs
  ``thread_start``.

  Args:
    role (str): Thread role (``SYNC_TIMEDB_THREAD_ROLES`` entry).
    title (str): Thread title used when no script name resolves.
    script_name (str | None): Script name for the title; None resolves it.

  Returns:
    None

  Examples:
    >>> t = threading.Thread(
    ...   target=set_thread_role,
    ...   args=("metrics-pool",),
    ...   kwargs={"script_name": "update_metrics.py"},
    ... )
    >>> t.start()
    >>> t.join()
    >>> "metrics-pool" in _STARTED_ROLES
    False
  """
  set_daemon_thread_title(title, script_name=script_name, role=role)
  if script_name == SYNC_TIMEDB_SCRIPT:
    note_thread_start(role)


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


def census_clock_tokens(now: float | None = None) -> str:
  """
  Return ``uptime_s=<int> census_gap_s=<float>|-`` and start the next gap.

  Call once per census line: the gap is the time since the previous call.

  Args:
    now (float | None): Monotonic now (tests inject).

  Returns:
    str: Both tokens, space separated.

  Examples:
    >>> census_clock_tokens().startswith("uptime_s=")
    True
  """
  global _LAST_CENSUS_MONO
  t = time.monotonic() if now is None else float(now)
  with _CENSUS_LOCK:
    last, _LAST_CENSUS_MONO = _LAST_CENSUS_MONO, t
  gap = "-" if last is None else f"{max(0.0, t - last):.1f}"
  return f"uptime_s={int(max(0.0, t - _PROCESS_START_MONO))} census_gap_s={gap}"

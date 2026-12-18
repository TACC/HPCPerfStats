"""
Liveness telemetry shared by the pipeline daemons.

Signals the deploy smoke reads from a daemon's log without touching
production:

* ``<prefix> thread_start role=<role>``: one INFO line the first time a
  thread of each role family starts in this process (``note_thread_start``;
  an indexed role such as ``archive-3`` logs as ``archive-N``). Only a
  process whose script has a ``THREAD_START_LINES`` entry logs it.
* ``uptime_s=`` and ``census_gap_s=`` (seconds since the previous census
  line) from ``census_clock_tokens``.
* ``build= abi= gil=`` on each daemon's boot_ready line
  (``runtime_identity_tokens``).
* ``ACTION_REQUIRED kind=<kind>``: the prefix on an existing operator line
  for a terminal state the daemon cannot resolve on its own
  (``make_action_required_tag``).
* ``suppressed_n=``: lines a rate-limited log line held back since it last
  went through (``LogThrottle``).

Every structure is guarded by its own lock: the pipeline runs free-threaded.

Attributes:
  SYNC_TIMEDB_SCRIPT: Script name of the sync_timedb daemon; the default
    script of ``set_thread_role`` (the shared pools are sync_timedb's).
  LISTEND_SCRIPT: Script name of the listend daemon.
  UPDATE_METRICS_SCRIPT: Script name of the update_metrics daemon.
  THREAD_START_LINES: Script name -> ``thread_start`` line prefix; scripts
    without an entry log no ``thread_start`` line.
  _PROCESS_START_MONO: Monotonic time the process started
    (``_process_start_mono``).
  _THREAD_START_LOCK: Guards ``_STARTED_ROLES``.
  _STARTED_ROLES: Roles that already logged ``thread_start``.
  _CENSUS_LOCK: Guards ``_LAST_CENSUS_MONO``.
  _LAST_CENSUS_MONO: Monotonic time of the previous census line, or None.
  LogThrottle: One log line per interval, counting the held-back ones.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable, Iterable

from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.process_title import (
  resolve_script_process_title_name,
  set_daemon_thread_title,
)

SYNC_TIMEDB_SCRIPT = "sync_timedb.py"
LISTEND_SCRIPT = "listend.py"
UPDATE_METRICS_SCRIPT = "update_metrics.py"
THREAD_START_LINES = {
  SYNC_TIMEDB_SCRIPT: "queue_orchestrator thread_start role=",
  LISTEND_SCRIPT: "listend thread_start role=",
  UPDATE_METRICS_SCRIPT: "update_metrics thread_start role=",
}


def _process_start_mono(stat_path: str = "/proc/self/stat") -> float:
  """
  Return the monotonic time this process started, so uptime counts boot.

  The start is ``starttime`` (field 22 of ``/proc/self/stat``, clock ticks
  since system boot) against ``CLOCK_BOOTTIME``; when either cannot be read
  the start is now.

  Args:
    stat_path (str): Process stat file (tests inject).

  Returns:
    float: ``time.monotonic()`` minus the process age in seconds.

  Examples:
    >>> _process_start_mono("/no/such/stat") <= time.monotonic()
    True
  """
  now = time.monotonic()
  try:
    with open(stat_path, encoding="ascii") as fh:
      fields = fh.read().rsplit(")", 1)[1].split()
    started_s = int(fields[19]) / os.sysconf("SC_CLK_TCK")
    age = time.clock_gettime(time.CLOCK_BOOTTIME) - started_s
  except OSError, ValueError, IndexError, AttributeError:
    return now
  return now - max(0.0, age)


_PROCESS_START_MONO = _process_start_mono()
_THREAD_START_LOCK = threading.Lock()
_STARTED_ROLES: set[str] = set()
_CENSUS_LOCK = threading.Lock()
_LAST_CENSUS_MONO: float | None = None


def role_family(role: str) -> str:
  """
  Return the family of a thread role: a ``-<index>`` suffix becomes ``-N``.

  Args:
    role (str): Thread role, such as ``amqp-consumer-3`` or ``idle-monitor``.

  Returns:
    str: The role with a trailing ``-<digits>`` replaced by ``-N``.

  Examples:
    >>> role_family("archive-12")
    'archive-N'
    >>> role_family("ingest-write-pool")
    'ingest-write-pool'
  """
  head, sep, tail = role.rpartition("-")
  return f"{head}-N" if sep and tail.isdigit() else role


def note_thread_start(role: str) -> None:
  """
  Log ``<prefix> thread_start role=<family>`` once per process and family.

  Only a process whose script resolves to a ``THREAD_START_LINES`` key logs;
  other importers (tests, doctests, operator CLIs) stay silent.

  Args:
    role (str): Thread role of the calling daemon's role constants.

  Returns:
    None

  Examples:
    >>> _STARTED_ROLES.add("doctest-role")
    >>> note_thread_start("doctest-role")
  """
  line = THREAD_START_LINES.get(resolve_script_process_title_name())
  if line is None:
    return
  role = role_family(role)
  with _THREAD_START_LOCK:
    if role in _STARTED_ROLES:
      return
    _STARTED_ROLES.add(role)
  log_print(f"{line}{role}", flush=True)


def set_thread_role(
  role: str,
  *,
  title: str = "",
  script_name: str | None = SYNC_TIMEDB_SCRIPT,
) -> None:
  """
  Title the current thread with its role and note the role's first start.

  Shared pools run in several daemons; a thread logs ``thread_start`` only
  when its script has a ``THREAD_START_LINES`` entry and is the script of
  the running process (``note_thread_start``).

  Args:
    role (str): Thread role of the calling daemon's role constants.
    title (str): Thread title used when no script name resolves.
    script_name (str | None): Script name for the title; None resolves it.

  Returns:
    None

  Examples:
    >>> t = threading.Thread(
    ...   target=set_thread_role,
    ...   args=("metrics-pool",),
    ...   kwargs={"script_name": UPDATE_METRICS_SCRIPT},
    ... )
    >>> t.start()
    >>> t.join()
    >>> "metrics-pool" in _STARTED_ROLES  # the doctest runner is not it
    False
  """
  set_daemon_thread_title(title, script_name=script_name, role=role)
  if script_name == resolve_script_process_title_name():
    note_thread_start(role)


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


def runtime_identity_tokens() -> str:
  """
  Return the ``build= abi= gil=`` tokens of a daemon's boot_ready line.

  Returns:
    str: Image commit (``unknown`` when unrecorded), CPython ABI tag
      (``cp314t`` on the free-threaded build) and ``gil=0|1`` (``-`` when
      the runtime cannot tell).

  Examples:
    >>> runtime_identity_tokens().split()[1].startswith("abi=cp3")
    True
  """
  from hpcperfstats.dbload.lib import python_abi_startup_log
  from hpcperfstats.site import build_identity

  build = (
    build_identity.read_build_identity(build_identity.BUILD_IDENTITY_PATH)[
      "commit"
    ]
    or "unknown"
  )
  gil = python_abi_startup_log.gil_enabled_runtime()
  return (
    f"build={build} "
    f"abi=cp{sys.version_info.major}{sys.version_info.minor}{sys.abiflags} "
    f"gil={'-' if gil is None else int(gil)}"
  )


class LogThrottle:
  """Let one log line through per interval and count the ones held back.

  ``take`` holds a lock because the threads of one daemon share a throttle
  (listend's AMQP consumers, its live DB parse threads).

  Attributes:
    interval_s: Shortest gap between two lines that go through.
    last_monotonic: When the last line went through, or None.
    suppressed: Lines held back since then.
    lock: Guard for ``last_monotonic`` and ``suppressed``.
  """

  def __init__(self, interval_s: float) -> None:
    """
    Store an empty throttle; its first ``take`` goes through.

    Args:
      interval_s (float): Shortest gap between two lines that go through.

    Returns:
      None

    Examples:
      >>> LogThrottle(30.0).suppressed
      0
    """
    self.interval_s = float(interval_s)
    self.last_monotonic: float | None = None
    self.suppressed = 0
    self.lock = threading.Lock()

  def take(self) -> int | None:
    """
    Decide whether the caller logs its line now.

    Returns:
      int | None: Lines held back since the last one that went through
      (the caller logs it as ``suppressed_n=``), or None when this line is
      held back too.

    Examples:
      >>> t = LogThrottle(60.0)
      >>> t.take(), t.take(), t.suppressed
      (0, None, 1)
    """
    now = time.monotonic()
    with self.lock:
      last = self.last_monotonic
      if last is not None and now - last < self.interval_s:
        self.suppressed += 1
        return None
      held, self.suppressed, self.last_monotonic = self.suppressed, 0, now
      return held


def make_action_required_tag(kinds: Iterable[str]) -> Callable[[str], str]:
  """
  Return a function that prefixes an operator line for one daemon's kinds.

  Prefixed lines are the terminal states a daemon cannot resolve on its
  own; the tag lets operators and the deploy smoke find them with one grep.
  The prefix goes in front of the existing message, which keeps its text
  and rate limit.

  Args:
    kinds (Iterable[str]): The daemon's allowed ``kind`` values.

  Returns:
    Callable[[str], str]: ``tag(kind)`` returning
      ``ACTION_REQUIRED kind=<kind> `` (trailing space included); it raises
      ``ValueError`` for a kind outside ``kinds``.

  Examples:
    >>> tag = make_action_required_tag(("disk_full",))
    >>> tag("disk_full")
    'ACTION_REQUIRED kind=disk_full '
    >>> tag("other")
    Traceback (most recent call last):
    ...
    ValueError: unknown ACTION_REQUIRED kind: 'other'
  """
  allowed = frozenset(kinds)

  def _tag(kind: str) -> str:
    """
    Return ``ACTION_REQUIRED kind=<kind> `` for an allowed kind.

    Args:
      kind (str): One of the kinds the tag was made for.

    Returns:
      str: The prefix, trailing space included.

    Raises:
      ValueError: When ``kind`` is not an allowed kind.

    Examples:
      >>> make_action_required_tag(("x",))("x")
      'ACTION_REQUIRED kind=x '
    """
    if kind not in allowed:
      raise ValueError(f"unknown ACTION_REQUIRED kind: {kind!r}")
    return f"ACTION_REQUIRED kind={kind} "

  return _tag

"""
Progress + idle kill helpers for long sync_timedb I/O and subprocesses.

Semantic progress (byte/unit) resets the idle clock. Process liveness alone
never resets idle. Long subprocesses use Popen + poll with process-group
TERM then SIGKILL on idle stall (no absolute wall timeout).

A long subprocess also stops when its caller's stop predicate turns true
(the process shutdown flag, read once per poll; never a timer): the child's
process group is killed and ``SubprocessStopped`` is raised.

Attributes:
  ProgressIdleError: Raised when idle-no-progress kill fires on a subprocess.
  SubprocessStopped: Raised when a stop predicate (shutdown) ends a child.
  _progress_log_last_mono: Rate-limit map for SOP progress lines, keyed by
    stage, path and advancing state.
  _PROGRESS_LOG_MIN_INTERVAL_S: Minimum seconds between ``advancing=false``
    SOP lines per stage and path.
  _PROGRESS_ADVANCING_LOG_INTERVAL_S: Minimum seconds between
    ``advancing=true`` SOP lines per stage and path; callers force the
    first and last line of a stage.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import time
from collections.abc import Callable
from typing import Any

from hpcperfstats.dbload.lib import conf_parser as cfg, shutdown_utils
from hpcperfstats.dbload.lib.print_utils import log_print

_progress_log_last_mono: dict[str, float] = {}
_PROGRESS_LOG_MIN_INTERVAL_S = 30.0
_PROGRESS_ADVANCING_LOG_INTERVAL_S = 300.0


class ProgressIdleError(RuntimeError):
  """
  Raised when a long subprocess makes no semantic progress for the idle window.

  Attributes:
    stage: Stall stage token (default ``idle_stall``).
    idle_s: Idle seconds observed before kill.
    path: Optional path label for operators.
  """

  def __init__(
    self,
    message: str,
    *,
    stage: str = "idle_stall",
    idle_s: float | None = None,
    path: str | None = None,
  ) -> None:
    """
    Build a progress-idle error with operator metadata.

    Args:
      message (str): Human-readable error text.
      stage (str): Stage token packed for soft-requeue paths.
      idle_s (float | None): Idle seconds before kill.
      path (str | None): Path label for logs.

    Returns:
      None

    Examples:
      >>> ProgressIdleError("x", idle_s=1.0)  # doctest: +SKIP
    """
    super().__init__(message)
    self.stage = stage
    self.idle_s = idle_s
    self.path = path


class SubprocessStopped(Exception):
  """
  Raised when a stop predicate (process shutdown) ended a long subprocess.

  Deliberately not a ``RuntimeError``, ``OSError`` or ``ProgressIdleError``:
  the failure handlers on the restore and seal chains catch those and delete
  their partial output or count a failure, while a stopped child is neither
  a failure nor a stall. Callers requeue the work with no attempt bump.

  Attributes:
    stage: Stage token of the stopped child (``zstd_decompress`` ...).
    path: Path label for operators.
    reason: Always ``shutdown``; day close logs it as the yield reason.
  """

  reason = "shutdown"

  def __init__(self, stage: str, path: str) -> None:
    """
    Build the stop error with its stage and path labels.

    Args:
      stage (str): Stage token of the stopped child.
      path (str): Path label for logs.

    Returns:
      None

    Examples:
      >>> str(SubprocessStopped("zstd_decompress", "/d/x.tmp"))
      'subprocess stopped stage=zstd_decompress path=/d/x.tmp reason=shutdown'
    """
    super().__init__(
      f"subprocess stopped stage={stage} path={path} reason={self.reason}"
    )
    self.stage = stage
    self.path = path


def shutdown_stop_requested() -> bool:
  """
  Return True once the process shutdown flag is set (a stop predicate).

  ``request_shutdown`` (orchestrator) and the supervisor SIGTERM handler set
  ``shutdown_utils.shutdown_requested[0]``; reading it is a flag check, not
  a timer.

  Returns:
    bool: True while the process is shutting down.

  Examples:
    >>> shutdown_stop_requested() in (True, False)
    True
  """
  return bool(shutdown_utils.shutdown_requested[0])


def proc_io_read_bytes(pid: int) -> int:
  """
  Return the bytes a process has read so far (``/proc/<pid>/io`` ``rchar``).

  Args:
    pid (int): Child process id.

  Returns:
    int: ``rchar``, or 0 when ``/proc`` cannot be read (non-Linux, child
    gone), so a reader with no counter never shows progress.

  Examples:
    >>> proc_io_read_bytes(-1)
    0
  """
  try:
    with open(f"/proc/{int(pid)}/io", encoding="ascii") as fh:
      for line in fh:
        if line.startswith("rchar:"):
          return int(line.split(":", 1)[1])
  except OSError, ValueError:
    pass
  return 0


def stop_process_group_and_raise(
  proc: subprocess.Popen, stage: str, path: str
) -> None:
  """
  Kill a stopped child's process group, log once and raise the stop error.

  Args:
    proc (subprocess.Popen): Child started with ``start_new_session=True``.
    stage (str): Stage token for the log line and the error.
    path (str): Path label for the log line and the error.

  Returns:
    None

  Raises:
    SubprocessStopped: Always, after the group is killed and reaped.

  Examples:
    >>> stop_process_group_and_raise(None, "s", "/p")  # doctest: +SKIP
  """
  _kill_process_group(proc)
  log_print(
    f"subprocess stopped stage={stage} path={path} reason=shutdown",
    flush=True,
  )
  raise SubprocessStopped(stage, path)


def log_progress_sop(
  *,
  stage: str,
  path: str,
  advancing: bool,
  idle_s: float,
  last_progress: float | None,
  metric: str,
  force: bool = False,
  clock: Any = time.monotonic,
) -> None:
  """
  Emit one greppable progress SOP line (rate-limited unless ``force``).

  ``advancing=true`` lines are limited to one per
  ``_PROGRESS_ADVANCING_LOG_INTERVAL_S`` and ``advancing=false`` lines to one
  per ``_PROGRESS_LOG_MIN_INTERVAL_S``, each on its own clock, so a stall
  shows within ``_PROGRESS_LOG_MIN_INTERVAL_S`` however recently the stage
  advanced. Callers pass ``force`` on a stage's first and last line.

  Args:
    stage (str): Work stage token (e.g. ``tar_append``).
    path (str): Path or day label.
    advancing (bool): Whether semantic progress occurred in the last poll.
    idle_s (float): Seconds since last semantic progress.
    last_progress (float | None): Monotonic last-progress timestamp.
    metric (str): ``bytes``, ``lines``, or ``members``.
    force (bool): Bypass rate limit (stage start and end).
    clock (Any): Monotonic clock (injectable for tests).

  Returns:
    None

  Examples:
    >>> log_progress_sop(
    ...   stage="tar_append",
    ...   path="/x",
    ...   advancing=True,
    ...   idle_s=0.0,
    ...   last_progress=1.0,
    ...   metric="bytes",
    ...   force=True,
    ... )  # doctest: +SKIP
  """
  key = f"{stage}:{path}:{advancing}"
  interval = (
    _PROGRESS_ADVANCING_LOG_INTERVAL_S
    if advancing
    else _PROGRESS_LOG_MIN_INTERVAL_S
  )
  now = float(clock())
  if not force:
    last = _progress_log_last_mono.get(key)
    if last is not None and (now - last) < interval:
      return
  _progress_log_last_mono[key] = now
  last_s = f"{float(last_progress):.3f}" if last_progress is not None else "-"
  log_print(
    f"progress stage={stage} path={path} advancing={'true' if advancing else 'false'} idle_s={float(idle_s):.1f} last_progress={last_s} metric={metric}",
    flush=True,
  )


def _kill_process_group(proc: subprocess.Popen) -> None:
  """
  TERM then SIGKILL a child process group; best-effort reap.

  Args:
    proc (subprocess.Popen): Child started with ``start_new_session=True``.

  Returns:
    None

  Examples:
    >>> _kill_process_group(None)  # doctest: +SKIP
  """
  if proc.poll() is not None:
    return
  pid = int(proc.pid)
  try:
    os.killpg(pid, signal.SIGTERM)
  except ProcessLookupError, PermissionError, OSError:
    with contextlib.suppress(ProcessLookupError, OSError):
      proc.terminate()
  deadline = time.monotonic() + 5.0
  while proc.poll() is None and time.monotonic() < deadline:
    time.sleep(0.05)
  if proc.poll() is None:
    try:
      os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError, PermissionError, OSError:
      with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()
  with contextlib.suppress(Exception):
    proc.wait(timeout=5.0)


def run_subprocess_with_progress(
  args: list[str],
  *,
  progress_path: str | None = None,
  stage: str = "subprocess",
  metric: str = "bytes",
  idle_s: float | None = None,
  poll_s: float = 1.0,
  progress_fn: Callable[[], int | float] | None = None,
  progress_pid_fn: Callable[[int], int | float] | None = None,
  on_progress: Callable[[int], None] | None = None,
  stop_requested: Callable[[], bool] | None = None,
  clock: Any = time.monotonic,
  **popen_kwargs: Any,
) -> subprocess.CompletedProcess:
  """
  Run a long subprocess with semantic progress + idle kill (no wall timeout).

  Progress is measured by ``progress_pid_fn(child pid)`` when given, else
  ``progress_fn`` (default: size of ``progress_path``). Child PID aliveness
  alone does not reset the idle clock. ``stop_requested`` is read before the
  child starts and once per poll; when it returns True the child's process
  group is killed and ``SubprocessStopped`` is raised.

  Args:
    args (list[str]): Argv for ``Popen``.
    progress_path (str | None): File whose size growth counts as progress.
    stage (str): SOP stage token.
    metric (str): SOP metric token (``bytes`` / ``lines`` / ``members``).
    idle_s (float | None): Idle window; ``None`` uses ``sync_ingest_stall_idle_s``.
    poll_s (float): Poll interval seconds.
    progress_fn (Callable | None): Returns a monotonic progress counter.
    progress_pid_fn (Callable | None): Returns a monotonic progress counter
      for the child pid (for example ``proc_io_read_bytes``).
    on_progress (Callable | None): Called once per poll with the measured
      counter while the child still runs (not after it exits).
    stop_requested (Callable | None): Stop predicate (for example
      ``shutdown_stop_requested``); None never stops.
    clock (Any): Monotonic clock (injectable for tests).
    **popen_kwargs (Any): Extra kwargs for ``Popen`` (stdout/stderr defaults).

  Returns:
    subprocess.CompletedProcess: Result after successful exit.

  Raises:
    ProgressIdleError: When no semantic progress for ``idle_s``.
    SubprocessStopped: When ``stop_requested`` returned True.
    FileNotFoundError: When the executable is missing.
    Exception: Propagates unexpected child/control-flow failures.

  Examples:
    >>> run_subprocess_with_progress(["true"], idle_s=0.0)  # doctest: +SKIP
  """
  if idle_s is None:
    idle_s = float(cfg.get_sync_ingest_stall_idle_s())
  idle_s = max(0.0, float(idle_s))
  poll_s = max(0.05, float(poll_s))

  def _default_progress() -> int:
    """
    Measure progress from ``progress_path`` size (0 when missing).

    Returns:
      int: File size in bytes, or 0.

    Examples:
      >>> _default_progress()  # doctest: +SKIP
    """
    if not progress_path:
      return 0
    try:
      return int(os.path.getsize(progress_path))
    except OSError:
      return 0

  path_label = str(progress_path or (args[0] if args else "subprocess"))
  if stop_requested is not None and stop_requested():
    raise SubprocessStopped(stage, path_label)
  kwargs = dict(popen_kwargs)
  kwargs.setdefault("stdout", subprocess.PIPE)
  kwargs.setdefault("stderr", subprocess.PIPE)
  kwargs.setdefault("text", True)
  kwargs["start_new_session"] = True
  proc = subprocess.Popen(args, **kwargs)
  measure = (
    (lambda: progress_pid_fn(proc.pid))
    if progress_pid_fn is not None
    else (progress_fn or _default_progress)
  )
  last_metric = float(measure())
  last_progress_mono = float(clock())
  first = True
  try:
    while True:
      rc = proc.poll()
      now = float(clock())
      cur = float(measure())
      advancing = cur > last_metric
      if advancing:
        last_metric = cur
        last_progress_mono = now
      idle_elapsed = now - last_progress_mono
      log_progress_sop(
        stage=stage,
        path=path_label,
        advancing=advancing,
        idle_s=idle_elapsed,
        last_progress=last_progress_mono,
        metric=metric,
        force=first or rc is not None,
        clock=clock,
      )
      first = False
      if rc is None and on_progress is not None:
        on_progress(int(cur))
      if rc is not None:
        stdout, stderr = proc.communicate()
        return subprocess.CompletedProcess(
          args=list(args),
          returncode=int(rc),
          stdout=stdout,
          stderr=stderr,
        )
      if stop_requested is not None and stop_requested():
        stop_process_group_and_raise(proc, stage, path_label)
      if idle_s > 0.0 and idle_elapsed >= idle_s:
        _kill_process_group(proc)
        raise ProgressIdleError(
          f"subprocess idle stall stage={stage} path={path_label} idle_s={idle_elapsed:.1f}",
          stage="idle_stall",
          idle_s=idle_elapsed,
          path=path_label,
        )
      time.sleep(poll_s)
  except BaseException:
    if proc.poll() is None:
      _kill_process_group(proc)
    raise

"""
Last-exit record of the sync_timedb queue orchestrator.

``{archive_dir}/.sync_timedb_last_exit.json`` tells the next boot (and the
deploy smoke) how the previous orchestrator process ended, without anyone
signalling production. Only ``run_sync_timedb_queue_orchestrator`` writes it,
inside its exclusive ``archive_dir`` flock: ``state=running`` when the flock
is held, ``state=stopping`` when the main loop first sees the shutdown flag
(before the drain), and ``state=exited`` with the exit code and reason when
the orchestrator returns or raises. ``--jid`` runs and exits before the flock
never touch it.

The file is not a registered persistence sidecar: it carries its own
``schema_version`` and every reader validates it, so a persistence contract
reset leaves it alone. Writes go to a temp file and ``os.replace``; a failed
write logs one WARN per process and never blocks or changes the exit.

Attributes:
  _LAST_EXIT_STEM: Record file name without its ``.json`` suffix.
  LAST_EXIT_FILENAME: Record file name inside ``archive_dir``.
  LAST_EXIT_SCHEMA_VERSION: ``schema_version`` this module writes and reads.
  LAST_EXIT_STATES: Valid ``state`` values.
  LAST_EXIT_REASONS: Valid ``reason`` values of an ``exited`` record.
  EXIT_CODE_SHUTDOWN: Exit code of a SIGTERM stop (``128 + 15``).
  EXIT_CODE_DB_UNAVAILABLE: Exit code of ``DatabaseUnavailableExit``.
  EXIT_CODE_ERROR: Exit code of any other exception.
  _BOOT_ID_PATH: Kernel per-boot UUID file.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

from hpcperfstats.dbload.lib.db_unavailable import DatabaseUnavailableExit
from hpcperfstats.dbload.lib.print_utils import log_print

_LAST_EXIT_STEM = ".sync_timedb_last_exit"
LAST_EXIT_FILENAME = f"{_LAST_EXIT_STEM}.json"
LAST_EXIT_SCHEMA_VERSION = 1
LAST_EXIT_STATES = ("running", "stopping", "exited")
LAST_EXIT_REASONS = (
  "shutdown",
  "boot_interrupted",
  "db_unavailable",
  "error",
  "run_once",
)
EXIT_CODE_SHUTDOWN = 143
EXIT_CODE_DB_UNAVAILABLE = 2
EXIT_CODE_ERROR = 1
_BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"


def last_exit_path(archive_dir: str) -> str:
  """
  Return the last-exit record path for one ``archive_dir``.

  Args:
    archive_dir (str): Archive data directory root.

  Returns:
    str: ``{archive_dir}/.sync_timedb_last_exit.json``.

  Examples:
    >>> last_exit_path("/hpcperfstats/archive")
    '/hpcperfstats/archive/.sync_timedb_last_exit.json'
  """
  return os.path.join(str(archive_dir), LAST_EXIT_FILENAME)


def _valid_record(raw: Any) -> bool:
  """
  Return True when ``raw`` has the schema version and a known state.

  Args:
    raw (Any): Decoded JSON value of the record file.

  Returns:
    bool: True for a dict with ``schema_version`` 1 and a valid ``state``.

  Examples:
    >>> _valid_record({"schema_version": 1, "state": "running"})
    True
    >>> _valid_record({"schema_version": 2, "state": "running"})
    False
  """
  return (
    isinstance(raw, dict)
    and raw.get("schema_version") == LAST_EXIT_SCHEMA_VERSION
    and raw.get("state") in LAST_EXIT_STATES
  )


def read_last_exit(archive_dir: str) -> dict[str, Any] | None:
  """
  Read and validate the last-exit record; never raises.

  Args:
    archive_dir (str): Archive data directory root.

  Returns:
    dict[str, Any] | None: The record, or None when the file is missing,
      unreadable, not JSON, or fails validation.

  Examples:
    >>> read_last_exit("/no/such/archive") is None
    True
  """
  try:
    with open(last_exit_path(archive_dir), encoding="utf-8") as fh:
      raw = json.load(fh)
  except OSError, ValueError:
    return None
  return raw if _valid_record(raw) else None


def write_last_exit(archive_dir: str, record: dict[str, Any]) -> None:
  """
  Write the record atomically (temp file in the same dir, then replace).

  Args:
    archive_dir (str): Archive data directory root.
    record (dict[str, Any]): JSON-serializable record.

  Returns:
    None

  Raises:
    OSError: When the temp file cannot be written or renamed.
    Exception: Any other failure (e.g. a record that is not JSON
      serializable), re-raised after the temp file is removed.

  Examples:
    >>> import tempfile
    >>> d = tempfile.mkdtemp()
    >>> write_last_exit(d, {"schema_version": 1, "state": "running"})
    >>> read_last_exit(d)["state"]
    'running'
  """
  # Literal suffixes at each call let the gz-unlink static guard prove these
  # targets are never a daily .tar.gz.
  base = os.path.join(str(archive_dir), _LAST_EXIT_STEM)
  pid = os.getpid()
  try:
    with open(f"{base}.{pid}.tmp", "w", encoding="utf-8") as fh:
      json.dump(record, fh, sort_keys=True)
      fh.flush()
      os.fsync(fh.fileno())
    os.replace(f"{base}.{pid}.tmp", f"{base}.json")
  except BaseException:
    with contextlib.suppress(OSError):
      os.unlink(f"{base}.{pid}.tmp")
    raise


def classify_previous(
  record: dict[str, Any] | None,
) -> tuple[str, int | None, str | None, float | None]:
  """
  Grade how the previous orchestrator process ended.

  ``exited`` is ``clean`` with its code and reason, ``stopping`` with no
  ``exited`` after it is ``drain_killed`` (the stop budget ran out), a
  ``running`` record is ``crashed`` (killed with no shutdown flag, e.g. OOM),
  and no valid record is ``none``.

  Args:
    record (dict[str, Any] | None): Record from ``read_last_exit``.

  Returns:
    tuple[str, int | None, str | None, float | None]: ``(previous_exit,
      exit_code, exit_reason, drain_s)``; the last three are None unless
      ``previous_exit`` is ``clean`` and the record holds valid values.

  Examples:
    >>> classify_previous(None)
    ('none', None, None, None)
    >>> classify_previous({"schema_version": 1, "state": "running"})
    ('crashed', None, None, None)
    >>> classify_previous(
    ...   {
    ...     "schema_version": 1,
    ...     "state": "exited",
    ...     "code": 143,
    ...     "reason": "shutdown",
    ...     "drain_s": 4.2,
    ...   }
    ... )
    ('clean', 143, 'shutdown', 4.2)
  """
  if not _valid_record(record):
    return ("none", None, None, None)
  state = record["state"]
  if state == "running":
    return ("crashed", None, None, None)
  if state == "stopping":
    return ("drain_killed", None, None, None)
  code = record.get("code")
  reason = record.get("reason")
  drain_s = record.get("drain_s")
  return (
    "clean",
    code if isinstance(code, int) and not isinstance(code, bool) else None,
    reason if reason in LAST_EXIT_REASONS else None,
    float(drain_s)
    if isinstance(drain_s, int | float) and not isinstance(drain_s, bool)
    else None,
  )


def format_previous_exit_tokens(
  previous: tuple[str, int | None, str | None, float | None],
) -> str:
  """
  Render ``classify_previous`` output as boot_ready log tokens.

  Args:
    previous (tuple[str, int | None, str | None, float | None]):
      ``(previous_exit, exit_code, exit_reason, drain_s)``.

  Returns:
    str: ``previous_exit= exit_code= exit_reason= drain_s=``; unknown
      values print as ``-``.

  Examples:
    >>> format_previous_exit_tokens(("clean", 143, "shutdown", 4.2))
    'previous_exit=clean exit_code=143 exit_reason=shutdown drain_s=4.200'
    >>> format_previous_exit_tokens(("none", None, None, None))
    'previous_exit=none exit_code=- exit_reason=- drain_s=-'
  """
  kind, code, reason, drain_s = previous
  return (
    f"previous_exit={kind} "
    f"exit_code={'-' if code is None else code} "
    f"exit_reason={reason or '-'} "
    f"drain_s={'-' if drain_s is None else f'{drain_s:.3f}'}"
  )


def exit_code_for(
  exc: BaseException | None,
  *,
  handlers_installed: bool,
  shutdown_requested: bool,
) -> tuple[int, str]:
  """
  Map how the orchestrator ended to the process exit code and reason.

  Mirrors ``sync_timedb.py``'s ``__main__``: a return exits 143 when the
  shutdown flag is set, else 0 (run once); ``DatabaseUnavailableExit`` exits
  2; the boot SIGTERM handler's ``SystemExit(143)`` before the cooperative
  handlers are installed is ``boot_interrupted``; anything else exits 1.

  Args:
    exc (BaseException | None): Exception leaving the orchestrator, or None
      on a normal return.
    handlers_installed (bool): Whether the flag-only cooperative SIGTERM
      handlers were installed when ``exc`` was raised.
    shutdown_requested (bool): Cooperative shutdown flag at exit.

  Returns:
    tuple[int, str]: ``(code, reason)``; reason is one of
      ``LAST_EXIT_REASONS``.

  Examples:
    >>> exit_code_for(None, handlers_installed=True, shutdown_requested=True)
    (143, 'shutdown')
    >>> exit_code_for(
    ...   SystemExit(143), handlers_installed=False, shutdown_requested=True
    ... )
    (143, 'boot_interrupted')
    >>> exit_code_for(
    ...   ValueError("x"), handlers_installed=True, shutdown_requested=False
    ... )
    (1, 'error')
  """
  if exc is None:
    if shutdown_requested:
      return (EXIT_CODE_SHUTDOWN, "shutdown")
    return (0, "run_once")
  if isinstance(exc, DatabaseUnavailableExit):
    return (EXIT_CODE_DB_UNAVAILABLE, "db_unavailable")
  if isinstance(exc, SystemExit) and exc.code == EXIT_CODE_SHUTDOWN:
    return (
      EXIT_CODE_SHUTDOWN,
      "shutdown" if handlers_installed else "boot_interrupted",
    )
  return (EXIT_CODE_ERROR, "error")


def _read_boot_id() -> str | None:
  """
  Return the kernel boot UUID, or None when it cannot be read.

  Returns:
    str | None: Contents of ``/proc/sys/kernel/random/boot_id`` stripped.

  Examples:
    >>> value = _read_boot_id()
    >>> value is None or isinstance(value, str)
    True
  """
  try:
    with open(_BOOT_ID_PATH, encoding="utf-8") as fh:
      return fh.read().strip() or None
  except OSError:
    return None


class LastExitRecorder:
  """
  Owns one orchestrator process's last-exit record and its writes.

  Attributes:
    archive_dir: Archive data directory root that holds the record.
    previous: ``classify_previous`` of the record found at ``begin``.
    handlers_installed: Set True by the orchestrator once the cooperative
      shutdown handlers replace the boot SIGTERM handler.
    _log_fn: Logger for the failed-write WARN.
    _record: Current record, rewritten whole on each state change.
    _stopping_mono: ``time.monotonic()`` when stopping was recorded.
    _warned: True once a failed write has logged its WARN.
  """

  def __init__(
    self,
    archive_dir: str,
    *,
    log_fn: Callable[..., None] | None = None,
  ) -> None:
    """
    Create a recorder; nothing is read or written until ``begin``.

    Args:
      archive_dir (str): Archive data directory root.
      log_fn (Callable[..., None] | None): Optional logger; ``log_print``
        when None.

    Returns:
      None

    Examples:
      >>> LastExitRecorder("/tmp/archive").previous
      ('none', None, None, None)
    """
    self.archive_dir = str(archive_dir)
    self.previous: tuple[str, int | None, str | None, float | None] = (
      "none",
      None,
      None,
      None,
    )
    self.handlers_installed = False
    self._log_fn = log_fn or log_print
    self._record: dict[str, Any] = {}
    self._stopping_mono: float | None = None
    self._warned = False

  def begin(self) -> None:
    """
    Grade the previous record, then write ``state=running`` for this process.

    Returns:
      None

    Examples:
      >>> import tempfile
      >>> rec = LastExitRecorder(tempfile.mkdtemp())
      >>> rec.begin()
      >>> rec.previous[0], read_last_exit(rec.archive_dir)["state"]
      ('none', 'running')
    """
    self.previous = classify_previous(read_last_exit(self.archive_dir))
    self._record = {
      "schema_version": LAST_EXIT_SCHEMA_VERSION,
      "state": "running",
      "process_id": uuid.uuid4().hex,
      "pid": os.getpid(),
      "boot_id": _read_boot_id(),
      "started_at": time.time(),
      "stopping_at": None,
      "signal": None,
      "code": None,
      "reason": None,
      "drain_s": None,
      "exited_at": None,
    }
    self._write()

  @property
  def process_id(self) -> str:
    """
    Return this process's ``process_id`` (empty before ``begin``).

    Returns:
      str: uuid4 hex written in the record.

    Examples:
      >>> LastExitRecorder("/tmp/archive").process_id
      ''
    """
    return str(self._record.get("process_id") or "")

  def mark_stopping(self, signal_name: str | None) -> None:
    """
    Write ``state=stopping`` once, when the main loop first sees shutdown.

    Args:
      signal_name (str | None): Signal that set the flag (``SIGTERM``), or
        None when the flag was set without a signal.

    Returns:
      None

    Examples:
      >>> import tempfile
      >>> rec = LastExitRecorder(tempfile.mkdtemp())
      >>> rec.begin()
      >>> rec.mark_stopping("SIGTERM")
      >>> read_last_exit(rec.archive_dir)["signal"]
      'SIGTERM'
    """
    if self._stopping_mono is not None or not self._record:
      return
    self._stopping_mono = time.monotonic()
    self._record.update(
      state="stopping",
      stopping_at=time.time(),
      signal=signal_name,
    )
    self._write()

  def mark_exited(self, code: int, reason: str) -> None:
    """
    Write ``state=exited`` with the exit code, reason and drain time.

    Args:
      code (int): Process exit code (143, 2, 1 or 0).
      reason (str): One of ``LAST_EXIT_REASONS``.

    Returns:
      None

    Examples:
      >>> import tempfile
      >>> rec = LastExitRecorder(tempfile.mkdtemp())
      >>> rec.begin()
      >>> rec.mark_exited(0, "run_once")
      >>> classify_previous(read_last_exit(rec.archive_dir))[:3]
      ('clean', 0, 'run_once')
    """
    if not self._record:
      return
    drain_s = None
    if self._stopping_mono is not None:
      drain_s = round(time.monotonic() - self._stopping_mono, 3)
    self._record.update(
      state="exited",
      code=int(code),
      reason=reason,
      drain_s=drain_s,
      exited_at=time.time(),
    )
    self._write()

  def _write(self) -> None:
    """
    Write the current record; a failure logs one WARN per process.

    Returns:
      None

    Examples:
      >>> LastExitRecorder("/no/such/dir", log_fn=print)._write()
      WARN: queue_orchestrator last_exit write failed path=/no/such/dir/.sync_timedb_last_exit.json state=- err=FileNotFoundError
    """
    try:
      write_last_exit(self.archive_dir, self._record)
    except Exception as exc:
      if self._warned:
        return
      self._warned = True
      self._log_fn(
        "WARN: queue_orchestrator last_exit write failed "
        f"path={last_exit_path(self.archive_dir)} "
        f"state={self._record.get('state', '-')} err={type(exc).__name__}",
        flush=True,
      )


@contextlib.contextmanager
def track_last_exit(
  archive_dir: str,
  *,
  shutdown_requested_fn: Callable[[], bool],
  log_fn: Callable[..., None] | None = None,
) -> Iterator[LastExitRecorder]:
  """
  Record ``running`` on entry and ``exited`` on any exit of the body.

  Enter it right after the ``archive_dir`` flock is acquired and before the
  flock is released, so only the flock holder writes the record. Exceptions
  (``BaseException`` included) are recorded and re-raised unchanged.

  Args:
    archive_dir (str): Archive data directory root.
    shutdown_requested_fn (Callable[[], bool]): Cooperative shutdown flag
      reader, consulted on a normal return.
    log_fn (Callable[..., None] | None): Optional logger.

  Yields:
    LastExitRecorder: The recorder (``previous`` holds the graded record of
      the previous process).

  Raises:
    Exception: Whatever the body raised (``BaseException`` included),
      re-raised unchanged after the ``exited`` record is written.

  Examples:
    >>> import tempfile
    >>> d = tempfile.mkdtemp()
    >>> with track_last_exit(d, shutdown_requested_fn=lambda: True) as rec:
    ...   rec.handlers_installed = True
    >>> classify_previous(read_last_exit(d))[:3]
    ('clean', 143, 'shutdown')
  """
  recorder = LastExitRecorder(archive_dir, log_fn=log_fn)
  recorder.begin()
  try:
    yield recorder
  except BaseException as exc:
    recorder.mark_exited(
      *exit_code_for(
        exc,
        handlers_installed=recorder.handlers_installed,
        shutdown_requested=shutdown_requested_fn(),
      )
    )
    raise
  recorder.mark_exited(
    *exit_code_for(
      None,
      handlers_installed=recorder.handlers_installed,
      shutdown_requested=shutdown_requested_fn(),
    )
  )

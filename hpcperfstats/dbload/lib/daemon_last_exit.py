"""
Last-exit record of a pipeline daemon.

``{archive_dir}/.<daemon>_last_exit.json`` tells the next boot (and the
deploy smoke) how the previous daemon process ended, without anyone
signalling production: ``state=running`` at boot, ``state=stopping`` when the
daemon first sees its shutdown flag (before the drain), and ``state=exited``
with the exit code, reason and exception type when it returns or raises.

One writer per ``archive_dir``: the recorder takes a non-blocking flock on
``{archive_dir}/.<daemon>_last_exit.lock`` at ``begin``. When another process
holds it (a second instance of the daemon), this process writes nothing and
logs one WARN. The kernel drops the flock when the holder dies, so a killed
daemon never blocks the next boot; the lock file itself stays.

The record is not a registered persistence sidecar: it carries its own
``schema_version`` and every reader validates it. Writes go to a temp file
and ``os.replace``; a failed write logs one WARN per process and never
blocks or changes the exit.

Attributes:
  LAST_EXIT_SCHEMA_VERSION: ``schema_version`` this module writes.
  READABLE_SCHEMA_VERSIONS: ``schema_version`` values readers accept
    (version 1 records have no ``error_type``, version 2 no
    ``stall_reason``, version 3 no ``stall_detail``).
  STALL_DETAIL_MAX_MESSAGE_CHARS: Characters of ``str(exc)`` kept in a
    ``stall_detail``.
  STALL_DETAIL_MAX_CHARS: Bound of a ``stall_detail`` read back from a
    record (class name, ``:`` and the message).
  LAST_EXIT_STATES: Valid ``state`` values.
  _BOOT_ID_PATH: Kernel per-boot UUID file.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import fcntl
import json
import os
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

from hpcperfstats.dbload.lib.print_utils import log_print

LAST_EXIT_SCHEMA_VERSION = 4
READABLE_SCHEMA_VERSIONS = (1, 2, 3, 4)
STALL_DETAIL_MAX_MESSAGE_CHARS = 200
STALL_DETAIL_MAX_CHARS = STALL_DETAIL_MAX_MESSAGE_CHARS + 120
LAST_EXIT_STATES = ("running", "stopping", "exited")
_BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"


def _valid_record(raw: Any) -> bool:
  """
  Return True when ``raw`` has a readable schema version and a known state.

  Args:
    raw (Any): Decoded JSON value of the record file.

  Returns:
    bool: True for a dict with a readable ``schema_version`` and a valid
      ``state``.

  Examples:
    >>> _valid_record({"schema_version": 2, "state": "running"})
    True
    >>> _valid_record({"schema_version": 5, "state": "running"})
    False
  """
  return (
    isinstance(raw, dict)
    and raw.get("schema_version") in READABLE_SCHEMA_VERSIONS
    and raw.get("state") in LAST_EXIT_STATES
  )


def _single_token(text: str) -> str:
  """
  Join the whitespace-separated words of ``text`` with underscores.

  A boot_ready token value may not hold whitespace (the smoke reads
  ``key=\\S*``), so newlines, tabs and spaces all become ``_``.

  Args:
    text (str): Free text.

  Returns:
    str: ``text`` as one whitespace-free token (empty for blank text).

  Examples:
    >>> _single_token("  a b\\n\\tc ")
    'a_b_c'
  """
  return "_".join(text.split())


def stall_detail_from_exception(exc: BaseException) -> str:
  """
  Describe the exception that set a stall reason, bounded and one token.

  Args:
    exc (BaseException): The caught exception.

  Returns:
    str: ``<ClassName>:<first STALL_DETAIL_MAX_MESSAGE_CHARS characters of
      str(exc)>`` with whitespace runs turned into ``_``, or the class name
      alone when the message is blank.

  Examples:
    >>> stall_detail_from_exception(RuntimeError("bad\\n  page"))
    'RuntimeError:bad_page'
    >>> stall_detail_from_exception(KeyError())
    'KeyError'
  """
  message = _single_token(str(exc)[:STALL_DETAIL_MAX_MESSAGE_CHARS])
  name = type(exc).__name__
  return f"{name}:{message}" if message else name


@dataclasses.dataclass(frozen=True)
class LastExitSidecar:
  """
  One daemon's last-exit record: file names, log prefix and exit reasons.

  Attributes:
    daemon: Daemon name in the file names (``sync_timedb``, ``listend``).
    log_prefix: First word of the daemon's WARN lines
      (``queue_orchestrator`` for sync_timedb).
    reasons: Valid ``reason`` values of an ``exited`` record; any other
      reason grades as unknown.
  """

  daemon: str
  log_prefix: str
  reasons: tuple[str, ...]

  @property
  def stem(self) -> str:
    """
    Return the record file name without its suffix.

    Returns:
      str: ``.<daemon>_last_exit``.

    Examples:
      >>> LastExitSidecar("listend", "listend", ()).stem
      '.listend_last_exit'
    """
    return f".{self.daemon}_last_exit"

  def path(self, archive_dir: str) -> str:
    """
    Return the record path for one ``archive_dir``.

    Args:
      archive_dir (str): Archive data directory root.

    Returns:
      str: ``{archive_dir}/.<daemon>_last_exit.json``.

    Examples:
      >>> LastExitSidecar("listend", "listend", ()).path("/a")
      '/a/.listend_last_exit.json'
    """
    return os.path.join(str(archive_dir), f"{self.stem}.json")

  def lock_path(self, archive_dir: str) -> str:
    """
    Return the single-writer lock path for one ``archive_dir``.

    Args:
      archive_dir (str): Archive data directory root.

    Returns:
      str: ``{archive_dir}/.<daemon>_last_exit.lock``.

    Examples:
      >>> LastExitSidecar("listend", "listend", ()).lock_path("/a")
      '/a/.listend_last_exit.lock'
    """
    return os.path.join(str(archive_dir), f"{self.stem}.lock")

  def read(self, archive_dir: str) -> dict[str, Any] | None:
    """
    Read and validate the record; never raises.

    Args:
      archive_dir (str): Archive data directory root.

    Returns:
      dict[str, Any] | None: The record, or None when the file is missing,
        unreadable, not JSON, or fails validation.

    Examples:
      >>> LastExitSidecar("x", "x", ()).read("/no/such/archive") is None
      True
    """
    try:
      with open(self.path(archive_dir), encoding="utf-8") as fh:
        raw = json.load(fh)
    except OSError, ValueError:
      return None
    return raw if _valid_record(raw) else None

  def write(self, archive_dir: str, record: dict[str, Any]) -> None:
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
      >>> side = LastExitSidecar("x", "x", ())
      >>> side.write(d, {"schema_version": 2, "state": "running"})
      >>> side.read(d)["state"]
      'running'
    """
    # Literal suffixes at each call let the gz-unlink static guard prove these
    # targets are never a daily .tar.gz.
    base = os.path.join(str(archive_dir), self.stem)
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

  def classify(
    self, record: dict[str, Any] | None
  ) -> tuple[str, int | None, str | None, float | None]:
    """
    Grade how the previous daemon process ended.

    ``exited`` is ``clean`` with its code and reason, ``stopping`` with no
    ``exited`` after it is ``drain_killed`` (the stop budget ran out), a
    ``running`` record is ``crashed`` (killed with no shutdown flag, e.g.
    OOM), and no valid record is ``none``.

    Args:
      record (dict[str, Any] | None): Record from ``read``.

    Returns:
      tuple[str, int | None, str | None, float | None]: ``(previous_exit,
        exit_code, exit_reason, drain_s)``; the last three are None unless
        ``previous_exit`` is ``clean`` and the record holds valid values.

    Examples:
      >>> side = LastExitSidecar("x", "x", ("shutdown",))
      >>> side.classify(None)
      ('none', None, None, None)
      >>> side.classify({"schema_version": 2, "state": "running"})
      ('crashed', None, None, None)
      >>> side.classify(
      ...   {
      ...     "schema_version": 2,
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
      reason if reason in self.reasons else None,
      float(drain_s)
      if isinstance(drain_s, int | float) and not isinstance(drain_s, bool)
      else None,
    )


def format_previous_exit_tokens(
  previous: tuple[str, int | None, str | None, float | None],
) -> str:
  """
  Render ``LastExitSidecar.classify`` output as boot_ready log tokens.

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
  Owns one daemon process's last-exit record and its writes.

  Attributes:
    archive_dir: Archive data directory root that holds the record.
    sidecar: The daemon's record description.
    previous: ``sidecar.classify`` of the record found at ``begin``.
    previous_stall_reason: ``stall_reason`` of that record when it is a
      clean exit, else None.
    previous_stall_detail: ``stall_detail`` of that record when it is a
      clean exit (whitespace-free, at most ``STALL_DETAIL_MAX_CHARS``),
      else None; records before schema version 4 have none.
    previous_drain_cancelled: ``drain_cancelled`` of that record when it is
      a clean or ``drain_killed`` exit, else None (also for records written
      before the key existed).
    handlers_installed: Set True by the daemon once its cooperative
      shutdown handlers are installed (sync_timedb grades a SIGTERM before
      that as ``boot_interrupted``).
    _log_fn: Logger for the WARN lines.
    _record: Current record, rewritten whole on each state change; empty
      while this process does not own the record.
    _stopping_mono: ``time.monotonic()`` when stopping was recorded.
    _warned: True once a failed write has logged its WARN.
    _lock_fd: Open descriptor holding the single-writer flock, or None.
  """

  def __init__(
    self,
    archive_dir: str,
    sidecar: LastExitSidecar,
    *,
    log_fn: Callable[..., None] | None = None,
  ) -> None:
    """
    Create a recorder; nothing is read, locked or written until ``begin``.

    Args:
      archive_dir (str): Archive data directory root.
      sidecar (LastExitSidecar): The daemon's record description.
      log_fn (Callable[..., None] | None): Optional logger; ``log_print``
        when None.

    Returns:
      None

    Examples:
      >>> side = LastExitSidecar("x", "x", ())
      >>> LastExitRecorder("/tmp/archive", side).previous
      ('none', None, None, None)
    """
    self.archive_dir = str(archive_dir)
    self.sidecar = sidecar
    self.previous: tuple[str, int | None, str | None, float | None] = (
      "none",
      None,
      None,
      None,
    )
    self.previous_stall_reason: str | None = None
    self.previous_stall_detail: str | None = None
    self.previous_drain_cancelled: int | None = None
    self.handlers_installed = False
    self._log_fn = log_fn or log_print
    self._record: dict[str, Any] = {}
    self._stopping_mono: float | None = None
    self._warned = False
    self._lock_fd: int | None = None

  def _lock_busy(self) -> bool:
    """
    Take the single-writer flock; return True when another process holds it.

    A lock file that cannot be opened (missing ``archive_dir``) is not
    busy: the writes then fail and log their own WARN.

    Returns:
      bool: True when the flock is held by another open file.

    Examples:
      >>> import tempfile
      >>> side = LastExitSidecar("x", "x", ())
      >>> LastExitRecorder(tempfile.mkdtemp(), side)._lock_busy()
      False
    """
    try:
      fd = os.open(
        self.sidecar.lock_path(self.archive_dir),
        os.O_RDWR | os.O_CREAT | os.O_CLOEXEC,
        0o644,
      )
    except OSError:
      return False
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
      os.close(fd)
      return exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN)
    self._lock_fd = fd
    return False

  def begin(self) -> None:
    """
    Take the writer lock, grade the previous record, then write ``running``.

    When another process holds the writer lock, log one WARN and record
    nothing for this process.

    Returns:
      None

    Examples:
      >>> import tempfile
      >>> side = LastExitSidecar("x", "x", ())
      >>> rec = LastExitRecorder(tempfile.mkdtemp(), side)
      >>> rec.begin()
      >>> rec.previous[0], side.read(rec.archive_dir)["state"]
      ('none', 'running')
      >>> rec.close()
    """
    if self._lock_busy():
      self._log_fn(
        f"WARN: {self.sidecar.log_prefix} last_exit lock busy "
        f"path={self.sidecar.lock_path(self.archive_dir)} "
        "action=not_recording",
        flush=True,
      )
      return
    raw = self.sidecar.read(self.archive_dir)
    self.previous = self.sidecar.classify(raw)
    clean = raw if self.previous[0] == "clean" else {}
    stall = clean.get("stall_reason")
    self.previous_stall_reason = stall if isinstance(stall, str) else None
    detail = clean.get("stall_detail")
    if isinstance(detail, str):
      detail = _single_token(detail)[:STALL_DETAIL_MAX_CHARS]
    self.previous_stall_detail = detail or None
    cancelled = (raw or {}).get("drain_cancelled")
    self.previous_drain_cancelled = (
      cancelled
      if self.previous[0] in ("clean", "drain_killed")
      and isinstance(cancelled, int)
      and not isinstance(cancelled, bool)
      else None
    )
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
      "error_type": None,
      "stall_reason": None,
      "stall_detail": None,
      "drain_s": None,
      "drain_cancelled": None,
      "exited_at": None,
    }
    self._write()

  @property
  def process_id(self) -> str:
    """
    Return this process's ``process_id`` (empty when it records nothing).

    Returns:
      str: uuid4 hex written in the record.

    Examples:
      >>> side = LastExitSidecar("x", "x", ())
      >>> LastExitRecorder("/tmp/archive", side).process_id
      ''
    """
    return str(self._record.get("process_id") or "")

  def mark_stopping(self, signal_name: str | None) -> None:
    """
    Write ``state=stopping`` once, when the daemon first sees shutdown.

    Args:
      signal_name (str | None): Signal that set the flag (``SIGTERM``), or
        None when the flag was set without a signal.

    Returns:
      None

    Examples:
      >>> import tempfile
      >>> side = LastExitSidecar("x", "x", ())
      >>> rec = LastExitRecorder(tempfile.mkdtemp(), side)
      >>> rec.begin()
      >>> rec.mark_stopping("SIGTERM")
      >>> side.read(rec.archive_dir)["signal"]
      'SIGTERM'
      >>> rec.close()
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

  def note_drain_cancelled(self, total: int) -> None:
    """
    Record how many in-flight statements the shutdown drain cancelled.

    Kept through ``mark_exited``, so the next boot reports it for a clean
    exit and for a ``drain_killed`` one (the record still says
    ``stopping``).

    Args:
      total (int): Statements cancelled since the drain began.

    Returns:
      None

    Examples:
      >>> import tempfile
      >>> side = LastExitSidecar("x", "x", ())
      >>> rec = LastExitRecorder(tempfile.mkdtemp(), side)
      >>> rec.begin()
      >>> rec.note_drain_cancelled(3)
      >>> side.read(rec.archive_dir)["drain_cancelled"]
      3
      >>> rec.close()
    """
    if not self._record:
      return
    self._record["drain_cancelled"] = int(total)
    self._write()

  def mark_exited(
    self,
    code: int,
    reason: str,
    *,
    error_type: str | None = None,
    stall_reason: str | None = None,
    stall_detail: str | None = None,
  ) -> None:
    """
    Write ``state=exited`` with the exit code, reason and drain time.

    Args:
      code (int): Process exit code.
      reason (str): One of the sidecar's ``reasons``.
      error_type (str | None): Exception class name when an exception
        ended the process, else None.
      stall_reason (str | None): Why a stall watchdog ended the process,
        else None.
      stall_detail (str | None): ``stall_detail_from_exception`` of the
        exception that set ``stall_reason``, else None.

    Returns:
      None

    Examples:
      >>> import tempfile
      >>> side = LastExitSidecar("x", "x", ("run_once",))
      >>> rec = LastExitRecorder(tempfile.mkdtemp(), side)
      >>> rec.begin()
      >>> rec.mark_exited(0, "run_once")
      >>> side.classify(side.read(rec.archive_dir))[:3]
      ('clean', 0, 'run_once')
      >>> rec.close()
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
      error_type=error_type,
      stall_reason=stall_reason,
      stall_detail=stall_detail,
      drain_s=drain_s,
      exited_at=time.time(),
    )
    self._write()

  def close(self) -> None:
    """
    Release the single-writer flock (process exit releases it too).

    Returns:
      None

    Examples:
      >>> side = LastExitSidecar("x", "x", ())
      >>> LastExitRecorder("/tmp/archive", side).close()
    """
    if self._lock_fd is not None:
      os.close(self._lock_fd)
      self._lock_fd = None

  def _write(self) -> None:
    """
    Write the current record; a failure logs one WARN per process.

    Returns:
      None

    Examples:
      >>> side = LastExitSidecar("sync_timedb", "queue_orchestrator", ())
      >>> LastExitRecorder("/no/such/dir", side, log_fn=print)._write()
      WARN: queue_orchestrator last_exit write failed path=/no/such/dir/.sync_timedb_last_exit.json state=- err=FileNotFoundError
    """
    try:
      self.sidecar.write(self.archive_dir, self._record)
    except Exception as exc:
      if self._warned:
        return
      self._warned = True
      self._log_fn(
        f"WARN: {self.sidecar.log_prefix} last_exit write failed "
        f"path={self.sidecar.path(self.archive_dir)} "
        f"state={self._record.get('state', '-')} err={type(exc).__name__}",
        flush=True,
      )


@contextlib.contextmanager
def track_last_exit(
  archive_dir: str,
  sidecar: LastExitSidecar,
  *,
  exit_code_fn: Callable[
    [BaseException | None, LastExitRecorder], tuple[int, str]
  ],
  log_fn: Callable[..., None] | None = None,
) -> Iterator[LastExitRecorder]:
  """
  Record ``running`` on entry and ``exited`` on any exit of the body.

  Exceptions (``BaseException`` included) are recorded with their class name
  (except ``SystemExit``, which is a requested exit) and their
  ``stall_reason`` / ``stall_detail`` attributes when they carry them, and
  re-raised unchanged. The writer lock is released on the way out.

  Args:
    archive_dir (str): Archive data directory root.
    sidecar (LastExitSidecar): The daemon's record description.
    exit_code_fn (Callable[[BaseException | None, LastExitRecorder],
      tuple[int, str]]): Maps the exception leaving the body (None on a
      normal return) and the recorder to ``(code, reason)``.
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
    >>> side = LastExitSidecar("x", "x", ("shutdown",))
    >>> with track_last_exit(
    ...   d, side, exit_code_fn=lambda exc, rec: (143, "shutdown")
    ... ):
    ...   pass
    >>> side.classify(side.read(d))[:3]
    ('clean', 143, 'shutdown')
  """
  recorder = LastExitRecorder(archive_dir, sidecar, log_fn=log_fn)
  recorder.begin()
  try:
    yield recorder
  except BaseException as exc:
    recorder.mark_exited(
      *exit_code_fn(exc, recorder),
      error_type=None if isinstance(exc, SystemExit) else type(exc).__name__,
      stall_reason=getattr(exc, "stall_reason", None),
      stall_detail=getattr(exc, "stall_detail", None),
    )
    raise
  else:
    recorder.mark_exited(*exit_code_fn(None, recorder))
  finally:
    recorder.close()

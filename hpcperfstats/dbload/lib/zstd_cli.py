"""
Run zstd for daily archive compress/decompress (native .zst and --format=gzip).

Attributes:
  _GZIP_FORMAT: zstd argv that selects legacy gzip input.
  _RESTORE_CACHE_TRIM_MAX_BYTES_PER_TICK: Most restore-output bytes one
    progress poll starts write-back of, and most it drops from the page
    cache.
  _SYNC_FILE_RANGE_WRITE: ``sync_file_range`` flag that starts write-back
    of dirty pages without waiting for it (``<linux/fs.h>``).
  _SEAL_SHUTDOWN_POLL_S: Seconds between shutdown-flag reads while the
    blocking seal compress runs (a poll interval, not a timeout).
  _LIBC: One-entry cache of the libc handle ``_libc`` loads (None when
    unavailable).
  RESUME_SIDECAR_VERSION: Version of the restore resume sidecar
    (``<tmp>.resume.json`` beside a ``.decomp.tmp``); any other version is
    not a resume point.
  _RESUME_CHECKPOINT_BYTES: Output bytes between two restore resume
    checkpoints.
  _RESUME_CHECKPOINT_POLLS: Progress polls (one a second) after which a
    checkpoint runs although fewer than ``_RESUME_CHECKPOINT_BYTES`` arrived.
  _RESUME_PIPELINE: bash script of a resumed restore: ``zstd -dc`` of the
    source into ``dd``, which discards the durable prefix and appends the
    rest to the partial; ``pipefail`` keeps either child's failure.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import io
import json
import mmap
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from hpcperfstats.dbload.lib.archive_compress import (
  DAILY_ARCHIVE_GZ_SUFFIX,
  DAILY_ARCHIVE_ZST_SUFFIX,
  detect_compressed_format,
)
from hpcperfstats.dbload.lib.file_locking import (
  file_write_lock,
  try_file_write_lock,
)
from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.sync_timedb_negative_states import is_space_error
from hpcperfstats.dbload.lib.sync_timedb_tar_clone_append import (
  recover_interrupted_append,
)

_GZIP_FORMAT = ("--format=gzip",)
_RESTORE_CACHE_TRIM_MAX_BYTES_PER_TICK = 4 << 30
_SYNC_FILE_RANGE_WRITE = 2
_SEAL_SHUTDOWN_POLL_S = 1.0
RESUME_SIDECAR_VERSION = 1
_RESUME_CHECKPOINT_BYTES = 64 << 30
_RESUME_CHECKPOINT_POLLS = 600
_RESUME_PIPELINE = (
  'set -o pipefail; "$1" -dc "$2" -q -- "$3" | '
  'dd iflag=skip_bytes,fullblock skip="$4" bs=1M '
  'oflag=append conv=notrunc status=none of="$5"'
)
_LIBC: list[Any] = []


def _page_cache_hints_enabled() -> bool:
  """
  Internal helper to handle page cache hints enabled.

  Returns:
    bool: True or False for this check.

  Examples:
    >>> _page_cache_hints_enabled()  # doctest: +SKIP
  """
  if sys.platform != "linux":
    return False
  if not hasattr(os, "posix_fadvise"):
    return False
  from hpcperfstats.dbload.lib import conf_parser as cfg_mod

  return cfg_mod.get_sync_pipeline_drop_page_cache()


def _advise_path(path: str, advice: int) -> None:
  """
  Internal helper to handle advise path.

  Args:
    path (str): String for path.
    advice (int): Integer value for advice.

  Returns:
    None

  Examples:
    >>> _advise_path("x", 0)  # doctest: +SKIP
  """
  if not path or not _page_cache_hints_enabled():
    return
  try:
    fd = os.open(path, os.O_RDONLY)
  except OSError:
    return
  try:
    os.posix_fadvise(fd, 0, 0, advice)
  except OSError, AttributeError:
    pass
  finally:
    os.close(fd)


def _advise_sequential_read(path: str) -> None:
  """
  Internal helper to handle advise sequential read.

  Args:
    path (str): String for path.

  Returns:
    None

  Examples:
    >>> _advise_sequential_read("x")  # doctest: +SKIP
  """
  _advise_path(path, os.POSIX_FADV_SEQUENTIAL)


def _advise_drop_cache(path: str) -> None:
  """
  Internal helper to handle advise drop cache.

  Args:
    path (str): String for path.

  Returns:
    None

  Examples:
    >>> _advise_drop_cache("x")  # doctest: +SKIP
  """
  _advise_path(path, os.POSIX_FADV_DONTNEED)


def drop_page_cache_for_paths(*paths: str) -> None:
  """
  Drop Linux page cache for file paths after one-shot or streaming I/O.

  Args:
    *paths (str): Filesystem paths to advise ``POSIX_FADV_DONTNEED``.

  Returns:
    None

  Examples:
    >>> drop_page_cache_for_paths()  # doctest: +SKIP
  """
  if not _page_cache_hints_enabled():
    return
  seen: set[str] = set()
  for path in paths:
    if not path or path in seen:
      continue
    seen.add(path)
    _advise_drop_cache(path)


def advise_sequential_read_for_paths(*paths: str) -> None:
  """
  Hint sequential read access before large file scans.

  Args:
    *paths (str): Filesystem paths to advise ``POSIX_FADV_SEQUENTIAL``.

  Returns:
    None

  Examples:
    >>> advise_sequential_read_for_paths()  # doctest: +SKIP
  """
  if not _page_cache_hints_enabled():
    return
  seen: set[str] = set()
  for path in paths:
    if not path or path in seen:
      continue
    seen.add(path)
    _advise_sequential_read(path)


def drop_page_cache_for_fd(fd: Any, offset: int, length: int) -> None:
  """
  Drop page cache for a byte range on an open file descriptor.

  Args:
    fd (Any): Open file object or integer fileno.
    offset (int): Start offset for ``posix_fadvise``.
    length (int): Length in bytes (0 no-op).

  Returns:
    None

  Examples:
    >>> drop_page_cache_for_fd(0, 0, 0)  # doctest: +SKIP
  """
  if not _page_cache_hints_enabled() or length <= 0:
    return
  try:
    fileno = int(fd) if isinstance(fd, int) else int(fd.fileno())
    os.posix_fadvise(fileno, int(offset), int(length), os.POSIX_FADV_DONTNEED)
  except OSError, AttributeError, TypeError, ValueError:
    pass


def _libc() -> Any:
  """
  Return libc with the ``mmap`` / ``mincore`` / ``sync_file_range`` types set.

  Python's ``os`` has no ``sync_file_range`` and its ``mmap`` exposes no
  ``mincore``, so the restore trim calls libc through ctypes. Loaded once.

  Returns:
    Any: The ``ctypes.CDLL`` handle, or None off Linux or when libc lacks a
    symbol (the trim then starts no write-back and drops nothing).

  Examples:
    >>> _libc() is None or hasattr(_libc(), "mincore")
    True
  """
  if not _LIBC:
    lib = None
    if sys.platform == "linux":
      try:
        lib = ctypes.CDLL(None, use_errno=True)
        lib.mmap.argtypes = [
          ctypes.c_void_p,
          ctypes.c_size_t,
          ctypes.c_int,
          ctypes.c_int,
          ctypes.c_int,
          ctypes.c_long,
        ]
        lib.mmap.restype = ctypes.c_void_p
        lib.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        lib.munmap.restype = ctypes.c_int
        lib.mincore.argtypes = [
          ctypes.c_void_p,
          ctypes.c_size_t,
          ctypes.POINTER(ctypes.c_ubyte),
        ]
        lib.mincore.restype = ctypes.c_int
        lib.sync_file_range.argtypes = [
          ctypes.c_int,
          ctypes.c_int64,
          ctypes.c_int64,
          ctypes.c_uint,
        ]
        lib.sync_file_range.restype = ctypes.c_int
      except OSError, AttributeError:
        lib = None
    _LIBC.append(lib)
  return _LIBC[0]


def _start_writeback(fd: int, offset: int, length: int) -> bool:
  """
  Start write-back of a file range (``SYNC_FILE_RANGE_WRITE``).

  Does not wait for completion; may block on queue admission when the
  device's request queue is full.

  Args:
    fd (int): Open descriptor (read-only is enough).
    offset (int): First byte of the range.
    length (int): Range length in bytes.

  Returns:
    bool: True when write-back of the range was started.

  Examples:
    >>> _start_writeback(-1, 0, 4096)
    False
  """
  lib = _libc()
  if lib is None or length <= 0:
    return False
  return lib.sync_file_range(fd, offset, length, _SYNC_FILE_RANGE_WRITE) == 0


def _first_resident_offset(fd: int, start: int, end: int) -> int:
  """
  Return the offset of the first page of ``[start, end)`` still in memory.

  ``mincore`` on a read-only shared mapping of the range (mapping faults in
  nothing). On Linux 5.14 ``mincore`` reports residency only (bit 0; the
  other bits are reserved), so a dirty or under-write-back page cannot be
  told from a clean cached one: every resident page counts as possibly
  dirty. ``start`` and ``end`` are page multiples within the file.

  Args:
    fd (int): Open descriptor of the file.
    start (int): Page-aligned window start.
    end (int): Page-aligned window end.

  Returns:
    int: The first resident page's offset, ``end`` when none is resident,
    or ``start`` when the probe fails (nothing is proven gone).

  Examples:
    >>> _first_resident_offset(-1, 0, 4096)
    0
  """
  lib = _libc()
  length = end - start
  if lib is None or length <= 0:
    return start
  addr = lib.mmap(None, length, mmap.PROT_READ, mmap.MAP_SHARED, fd, start)
  if addr is None or addr == ctypes.c_void_p(-1).value:
    return start
  try:
    vec = (ctypes.c_ubyte * (length // mmap.PAGESIZE))()
    if lib.mincore(addr, length, vec) != 0:
      return start
    resident = next((i for i, b in enumerate(vec) if b & 1), None)
  finally:
    lib.munmap(addr, length)
  return end if resident is None else start + resident * mmap.PAGESIZE


class _RestoreOutputCacheTrim:
  """
  Drop a restore output's written-back pages while zstd still writes it.

  A multi-TB ``zstd -d -o`` otherwise leaves its output in the pipeline
  cgroup's page cache as dirty and cached pages, which the ingest admission
  gates count against ``memory.max``. Each call (one per progress poll):

  1. ``POSIX_FADV_DONTNEED`` over the window ``[_dropped, _started)`` (bytes
     whose write-back an earlier call started), at most
     ``_RESTORE_CACHE_TRIM_MAX_BYTES_PER_TICK``; DONTNEED drops clean pages
     only and leaves dirty and under-write-back pages cached;
  2. ``_dropped`` advances to the first page ``mincore`` still finds
     resident, never past it, so a page that may still be dirty stays in the
     window and the next call issues DONTNEED over it again;
  3. ``sync_file_range(SYNC_FILE_RANGE_WRITE)`` starts write-back of the
     bytes written since the last call (at most the same bound, never past
     ``size``); it does not wait for completion and may block on queue
     admission.

  No ``fdatasync``: the trim never waits for the device. A no-op off Linux
  and with ``sync_pipeline_drop_page_cache=no``.

  Attributes:
    path: Restore output path (``<day>.tar.decomp.tmp``).
    _enabled: Page cache hints were on when the trim was built.
    _fd: Read-only descriptor, opened on the first call that trims.
    _started: Bytes from offset 0 whose write-back was started.
    _dropped: Page-aligned bytes from offset 0 proven no longer cached.
  """

  def __init__(self, path: str, start: int = 0) -> None:
    """
    Remember the output path; the file need not exist yet.

    Args:
      path (str): Restore output path.
      start (int): Offset the restore writes from (a resumed restore's
        durable prefix, which an earlier run already wrote back).

    Returns:
      None

    Examples:
      >>> _RestoreOutputCacheTrim("/nonexistent/day.tar.decomp.tmp").path
      '/nonexistent/day.tar.decomp.tmp'
    """
    self.path = path
    self._enabled = _page_cache_hints_enabled()
    self._fd: int | None = None
    self._started = int(start)
    self._dropped = self._started - self._started % mmap.PAGESIZE

  def __call__(self, size: int) -> None:
    """
    Drop the written-back window, then start write-back of the new bytes.

    Args:
      size (int): Output size measured by this progress poll.

    Returns:
      None

    Examples:
      >>> _RestoreOutputCacheTrim("/nonexistent/x.tmp")(4096)
    """
    if not self._enabled:
      return
    bound = _RESTORE_CACHE_TRIM_MAX_BYTES_PER_TICK
    window_end = min(self._started, self._dropped + bound)
    window_end -= window_end % mmap.PAGESIZE
    new_end = min(int(size), self._started + bound)
    if window_end <= self._dropped and new_end <= self._started:
      return
    try:
      if self._fd is None:
        self._fd = os.open(self.path, os.O_RDONLY)
    except OSError:
      return
    if window_end > self._dropped:
      drop_page_cache_for_fd(
        self._fd, self._dropped, window_end - self._dropped
      )
      self._dropped = _first_resident_offset(
        self._fd, self._dropped, window_end
      )
    if new_end > self._started and _start_writeback(
      self._fd, self._started, new_end - self._started
    ):
      self._started = new_end

  def close(self) -> None:
    """
    Close the descriptor opened by a trim, if any.

    Returns:
      None

    Examples:
      >>> _RestoreOutputCacheTrim("/nonexistent/x.tmp").close()
    """
    if self._fd is not None:
      with contextlib.suppress(OSError):
        os.close(self._fd)
      self._fd = None


def resume_sidecar_path(tmp_path: str) -> str:
  """
  Return the resume sidecar path of a restore temp.

  Args:
    tmp_path (str): Restore temp (``<day>.tar.decomp.tmp``).

  Returns:
    str: ``<day>.tar.decomp.resume.json``.

  Examples:
    >>> resume_sidecar_path("/d/2026-01-02.tar.decomp.tmp")
    '/d/2026-01-02.tar.decomp.resume.json'
  """
  return f"{tmp_path.removesuffix('.tmp')}.resume.json"


def _file_identity(path: str) -> dict[str, int]:
  """
  Return the identity a resume sidecar records for the sealed source.

  Args:
    path (str): Sealed ``.tar.zst`` path.

  Returns:
    dict[str, int]: ``size``, ``mtime_ns`` and ``ino`` of the file.

  Raises:
    OSError: The file cannot be stat'ed.

  Examples:
    >>> sorted(_file_identity("/"))
    ['ino', 'mtime_ns', 'size']
  """
  st = os.stat(path)
  return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino}


def resume_offset(tmp_path: str, compressed_path: str) -> int:
  """
  Return the durable offset a restore into ``tmp_path`` can resume from.

  A resume point needs a sidecar of ``RESUME_SIDECAR_VERSION`` that names
  the current identity of a ``.tar.zst`` source and the partial's inode,
  and a partial at least ``durable_offset`` bytes long. A ``.tar.gz``
  source never resumes (it restarts from zero).

  Args:
    tmp_path (str): Restore temp (``<day>.tar.decomp.tmp``).
    compressed_path (str): Sealed source the restore reads.

  Returns:
    int: The durable offset, or 0 when there is no valid resume point.

  Examples:
    >>> resume_offset("/nonexistent/x.tar.decomp.tmp", "/nonexistent/x.zst")
    0
  """
  try:
    with open(resume_sidecar_path(tmp_path), encoding="utf-8") as fd:
      doc = json.load(fd)
    offset = int(doc["durable_offset"])
    partial = os.stat(tmp_path)
    valid = (
      doc.get("version") == RESUME_SIDECAR_VERSION
      and detect_compressed_format(compressed_path) == "zst"
      and doc.get("zst") == _file_identity(compressed_path)
      and doc.get("partial_ino") == partial.st_ino
      and 0 < offset <= partial.st_size
    )
  except OSError, ValueError, KeyError, TypeError, AttributeError:
    return 0
  return offset if valid else 0


def discard_restore_partial(tmp_path: str) -> None:
  """
  Remove a restore temp and its resume sidecar (both are temps).

  Args:
    tmp_path (str): Restore temp (``<day>.tar.decomp.tmp``).

  Returns:
    None

  Examples:
    >>> discard_restore_partial("/nonexistent/2026-01-02.tar.decomp.tmp")
  """
  for path in (tmp_path, resume_sidecar_path(tmp_path)):
    with contextlib.suppress(OSError):
      os.remove(path)


def _write_resume_sidecar(path: str, doc: dict[str, Any]) -> None:
  """
  Write a resume sidecar durably: temp, fsync, rename, directory fsync.

  Args:
    path (str): Sidecar path.
    doc (dict[str, Any]): Sidecar document.

  Returns:
    None

  Raises:
    OSError: A write, fsync or rename failed.

  Examples:
    >>> _write_resume_sidecar("/nonexistent/x.resume.json", {})
    Traceback (most recent call last):
        ...
    FileNotFoundError: [Errno 2] No such file or directory: \
'/nonexistent/x.resume.json.tmp'
  """
  tmp = f"{path}.tmp"
  with open(tmp, "w", encoding="utf-8") as fd:
    json.dump(doc, fd, sort_keys=True)
    fd.flush()
    os.fsync(fd.fileno())
  os.replace(tmp, path)
  dir_fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
  try:
    os.fsync(dir_fd)
  finally:
    os.close(dir_fd)


class _ResumeCheckpoint:
  """
  Record a durable resume point of a running ``.tar.zst`` restore.

  Called once per progress poll with the partial's size. When at least
  ``_RESUME_CHECKPOINT_BYTES`` arrived since the last checkpoint, or
  ``_RESUME_CHECKPOINT_POLLS`` polls passed with any new bytes, and the
  shutdown flag is clear, it ``fdatasync``s the partial and then writes the
  sidecar naming the size measured before that ``fdatasync``, so every byte
  below ``durable_offset`` is on disk when the sidecar names it. Once
  draining no checkpoint runs; the last durable offset stands. A failed
  checkpoint logs one WARN and waits for the next interval.

  Attributes:
    tmp_path: Restore temp being written.
    sidecar: Its resume sidecar path.
    _source: Identity of the sealed source the sidecar records.
    _durable: Last offset a sidecar names (the resume start at first).
    _polls: Polls since the last checkpoint.
  """

  def __init__(self, tmp_path: str, compressed_path: str, start: int) -> None:
    """
    Remember the partial, its source identity and the durable start.

    Args:
      tmp_path (str): Restore temp being written.
      compressed_path (str): Sealed ``.tar.zst`` source.
      start (int): Durable offset already recorded (0 for a fresh restore).

    Returns:
      None

    Raises:
      OSError: The source cannot be stat'ed.

    Examples:
      >>> _ResumeCheckpoint("/d/x.tar.decomp.tmp", "/", 0).sidecar
      '/d/x.tar.decomp.resume.json'
    """
    self.tmp_path = tmp_path
    self.sidecar = resume_sidecar_path(tmp_path)
    self._source = _file_identity(compressed_path)
    self._durable = int(start)
    self._polls = 0

  def __call__(self, size: int) -> None:
    """
    Checkpoint the partial when the byte or poll interval has passed.

    Args:
      size (int): Partial size measured by this progress poll.

    Returns:
      None

    Examples:
      >>> _ResumeCheckpoint("/nonexistent/x.tmp", "/", 0)(0)
    """
    from hpcperfstats.dbload.lib.sync_timedb_progress_io import (
      shutdown_stop_requested,
    )

    self._polls += 1
    due = (
      size - self._durable >= _RESUME_CHECKPOINT_BYTES
      or self._polls >= _RESUME_CHECKPOINT_POLLS
    )
    if size <= self._durable or not due or shutdown_stop_requested():
      return
    self._polls = 0
    try:
      fd = os.open(self.tmp_path, os.O_RDONLY)
      try:
        st = os.fstat(fd)
        os.fdatasync(fd)
      finally:
        os.close(fd)
      _write_resume_sidecar(
        self.sidecar,
        {
          "version": RESUME_SIDECAR_VERSION,
          "zst": self._source,
          "partial_ino": st.st_ino,
          "durable_offset": st.st_size,
        },
      )
    except OSError as exc:
      log_print(
        f"WARN: restore resume checkpoint failed path={self.tmp_path} "
        f"err={exc!r}",
        flush=True,
      )
      return
    self._durable = st.st_size


def _pipeline_zstd_write_bytes(pid: int) -> int:
  """
  Return the bytes the resume pipeline's ``zstd`` has written so far.

  ``pid`` is the ``bash`` running ``_RESUME_PIPELINE``; its ``zstd`` child
  writes every decompressed byte, the skipped prefix included, so the skip
  phase counts as progress.

  Args:
    pid (int): Pid of the pipeline's ``bash``.

  Returns:
    int: ``wchar`` of the ``zstd`` child, or 0 when it is not running.

  Examples:
    >>> _pipeline_zstd_write_bytes(-1)
    0
  """
  try:
    with open(f"/proc/{pid}/task/{pid}/children", encoding="ascii") as fd:
      children = fd.read().split()
    for child in children:
      with open(f"/proc/{child}/comm", encoding="ascii") as fd:
        if fd.read().strip() != "zstd":
          continue
      with open(f"/proc/{child}/io", encoding="ascii") as fd:
        for line in fd:
          if line.startswith("wchar:"):
            return int(line.split()[1])
  except OSError, ValueError:
    pass
  return 0


def _release_thread_db_connections() -> None:
  """
  Close this thread's Django backends before a long non-DB restore.

  The append job decompresses inside its DB task, so the backend its
  readiness gate opened would stay idle for the whole restore; Django
  reconnects on the next query. A backend inside an ``atomic`` block stays
  open: closing it would mark the caller's transaction for rollback.
  Nothing to close when Django settings are not configured.

  Returns:
    None

  Examples:
    >>> _release_thread_db_connections()  # doctest: +SKIP
  """
  from django.conf import settings

  if not settings.configured:
    return
  from django.db import connections

  for conn in connections.all(initialized_only=True):
    if not conn.in_atomic_block:
      with contextlib.suppress(Exception):
        conn.close()


def zstd_executable() -> str:
  """
  Zstd executable.

  Returns:
    str: str produced by this call.

  Examples:
    >>> zstd_executable()  # doctest: +SKIP
  """
  return shutil.which("zstd") or "/usr/bin/zstd"


def zstd_gzip_supported() -> bool:
  """
  True when the zstd binary reports gzip in supported formats.

  Returns:
    bool: True or False for this check.

  Examples:
    >>> zstd_gzip_supported()  # doctest: +SKIP
  """
  try:
    result = subprocess.run(
      [zstd_executable(), "-vV"],
      capture_output=True,
      text=True,
      check=False,
    )
  except OSError, subprocess.SubprocessError:
    return False
  combined = (result.stdout or "") + (result.stderr or "")
  return "gzip" in combined.lower()


def _thread_args(thread_count: int) -> list[str]:
  """
  Internal helper to handle thread args.

  Args:
    thread_count (int): Integer value for thread count.

  Returns:
    list[str]: list[str] produced by this call.

  Examples:
    >>> _thread_args(0)  # doctest: +SKIP
  """
  if int(thread_count) == 0:
    return ["-T0"]
  return [f"-T{max(1, int(thread_count))}"]


def _tar_list_executable() -> str:
  """
  Internal helper to handle tar list executable.

  Returns:
    str: str produced by this call.

  Examples:
    >>> _tar_list_executable()  # doctest: +SKIP
  """
  return shutil.which("tar") or "/bin/tar"


def _gnu_tvf_pipeline_rc(tar_rc: int, decomp_rc: int | None) -> int:
  """
  Fold ``decompress -c | tar t[v]f -`` exit codes into one pipeline code.

  ``0`` is a clean listing, ``1`` a stream that tar or the decompressor
  judged bad, and a negative code (the signal) an inconclusive check: a
  signalled child (OOM SIGKILL, the reap kill) never judged the stream. A
  decompressor SIGPIPE follows from tar closing the pipe: after tar failed
  it is that failure (``1``); after tar exited clean it is ``0``, because
  GNU tar exits 0 only once it parsed the end-of-archive marker, so the
  bytes zstd was still writing lay past it (a tail no tar reader lists; a
  second archive there is caught by the expected-member compare). A
  decompressor never reaped counts as killed.

  Args:
    tar_rc (int): ``tar`` return code.
    decomp_rc (int | None): Decompressor return code (None: not reaped).

  Returns:
    int: ``0``, ``1`` or the negative signal code.

  Examples:
    >>> _gnu_tvf_pipeline_rc(0, 0), _gnu_tvf_pipeline_rc(2, 0)
    (0, 1)
    >>> _gnu_tvf_pipeline_rc(0, -13), _gnu_tvf_pipeline_rc(2, -13)
    (0, 1)
  """
  decomp = -signal.SIGKILL if decomp_rc is None else decomp_rc
  if tar_rc < 0:
    return tar_rc
  if decomp < 0 and decomp != -signal.SIGPIPE:
    return decomp
  return 0 if tar_rc == 0 and decomp in (0, -signal.SIGPIPE) else 1


def _decompress_tar_pipe_rc(
  decompress_cmd: list[str],
  tar_bin: str,
  *,
  input_path: str | None = None,
) -> int:
  """
  Full list scan: ``decompress -c | tar tf -`` folded by
  ``_gnu_tvf_pipeline_rc`` (a decompressor SIGPIPE after a clean tar is a
  complete read: the bytes past the end-of-archive marker are unread).

  Args:
    decompress_cmd (list[str]): Sequence for decompress cmd.
    tar_bin (str): String for tar bin.
    input_path (str | None): One of ``str``, ``None``.

  Returns:
    int: ``0`` readable, ``1`` a stream judged bad, negative (the signal) an
    inconclusive check.

  Raises:
    Exception: Raised when ``_decompress_tar_pipe_rc`` hits a ``Exception``
    failure path.

  Examples:
    >>> _decompress_tar_pipe_rc([], "x", None)  # doctest: +SKIP
  """
  if input_path:
    _advise_sequential_read(input_path)
  p_decomp = subprocess.Popen(
    decompress_cmd,
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL,
  )
  try:
    p_tar = subprocess.Popen(
      [tar_bin, "tf", "-"],
      stdin=p_decomp.stdout,
      stdout=subprocess.DEVNULL,
      stderr=subprocess.DEVNULL,
      text=True,
    )
  except Exception:
    p_decomp.kill()
    with contextlib.suppress(OSError, subprocess.SubprocessError):
      p_decomp.wait(timeout=30)
    raise
  if p_decomp.stdout is not None:
    p_decomp.stdout.close()
  p_tar.communicate()
  rc = _gnu_tvf_pipeline_rc(p_tar.returncode, p_decomp.wait())
  if input_path and rc == 0:
    _advise_drop_cache(input_path)
  return rc


def zstd_compressed_archive_pipe_readable(
  compressed_path: str,
  thread_count: int,
) -> bool:
  """
  Return True when ``zstd -d -c | tar tf -`` succeeds for a sealed daily
  archive.

  Args:
    compressed_path (str): String for compressed path.
    thread_count (int): Integer value for thread count.

  Returns:
    bool: True or False for this check.

  Examples:
    >>> zstd_compressed_archive_pipe_readable("x", 0)  # doctest: +SKIP
  """
  return zstd_compressed_archive_pipe_rc(compressed_path, thread_count) == 0


def zstd_compressed_archive_pipe_rc(
  compressed_path: str,
  thread_count: int,
) -> int:
  """
  Run ``zstd -d -c | tar tf -`` over a sealed daily archive.

  A negative code (a signalled child) never judged the stream, so readers
  that must tell corrupt from transient (DE-29) use this, not the bool.

  Args:
    compressed_path (str): Sealed ``.tar.zst`` or legacy ``.tar.gz`` path.
    thread_count (int): zstd ``-T`` thread count.

  Returns:
    int: ``0`` readable, ``1`` unreadable (also: missing file or no reader),
    negative (the signal) inconclusive.

  Examples:
    >>> zstd_compressed_archive_pipe_rc("/nonexistent.tar.zst", 1)
    1
  """
  if not os.path.isfile(compressed_path):
    return 1
  tar_bin = _tar_list_executable()
  if compressed_path.endswith(DAILY_ARCHIVE_ZST_SUFFIX) and shutil.which(
    "zstd"
  ):
    cmd = [
      zstd_executable(),
      "-d",
      "-c",
      *_thread_args(thread_count),
      "-q",
      compressed_path,
    ]
    return _decompress_tar_pipe_rc(
      cmd,
      tar_bin,
      input_path=compressed_path,
    )
  if (
    compressed_path.endswith(DAILY_ARCHIVE_GZ_SUFFIX) and zstd_gzip_supported()
  ):
    cmd = [
      zstd_executable(),
      "-d",
      *_GZIP_FORMAT,
      "-c",
      *_thread_args(thread_count),
      "-q",
      compressed_path,
    ]
    return _decompress_tar_pipe_rc(
      cmd,
      tar_bin,
      input_path=compressed_path,
    )
  return 1


def _run_zstd(
  cmd: list[str],
  **kwargs: Any,
) -> Any:
  """
  Internal helper to run the zstd.

  Args:
    cmd (list[str]): Sequence for cmd.
    **kwargs (Any): Extra keyword arguments forwarded to the wrapped API; keys
    and value types match that callee's signature.

  Returns:
    Any: Value produced by this call (type depends on inputs).

  Examples:
    >>> _run_zstd(["zstd", "--version"], check=False)  # doctest: +SKIP
  """
  return subprocess.run(
    cmd,
    **kwargs,
  )


def _run_zstd_until_shutdown(cmd: list[str]) -> subprocess.CompletedProcess:
  """
  Run a blocking zstd that only the process shutdown flag can stop.

  The day_close seal compress (``_seal_one_daily_tar``) never yields to
  ingest and is never idle-killed, but it must not hold drain at shutdown.
  zstd runs in its own process group, and every ``_SEAL_SHUTDOWN_POLL_S``
  the wait reads the shutdown flag (a poll, not a timer). On shutdown the group is killed (TERM, grace, KILL, reap) and
  ``SubprocessStopped`` is raised; the caller removes its temp output.
  stderr goes to an unlinked temp file, so no pipe can fill.

  Args:
    cmd (list[str]): zstd argv.

  Returns:
    subprocess.CompletedProcess: Exit code and decoded stderr.

  Raises:
    SubprocessStopped: Shutdown was requested before or while zstd ran.
    Exception: Anything else that interrupts the wait, after zstd's process
      group is killed.

  Examples:
    >>> _run_zstd_until_shutdown(["true"]).returncode
    0
  """
  from hpcperfstats.dbload.lib.sync_timedb_progress_io import (
    SubprocessStopped,
    _kill_process_group,
    shutdown_stop_requested,
    stop_process_group_and_raise,
  )

  out_path = cmd[cmd.index("-o") + 1] if "-o" in cmd else cmd[-1]
  if shutdown_stop_requested():
    raise SubprocessStopped("zstd_compress", out_path)
  with tempfile.TemporaryFile() as err:
    proc = subprocess.Popen(
      cmd,
      stdout=subprocess.DEVNULL,
      stderr=err,
      start_new_session=True,
    )
    try:
      while proc.poll() is None:
        if shutdown_stop_requested():
          stop_process_group_and_raise(proc, "zstd_compress", out_path)
        with contextlib.suppress(subprocess.TimeoutExpired):
          proc.wait(timeout=_SEAL_SHUTDOWN_POLL_S)
    except BaseException:
      _kill_process_group(proc)
      raise
    err.seek(0)
    stderr = err.read().decode("utf-8", errors="replace")
  return subprocess.CompletedProcess(cmd, proc.returncode, None, stderr)


def _popen_zstd(
  cmd: list[str],
  **kwargs: Any,
) -> subprocess.Popen:
  """
  Internal helper to handle popen zstd.

  Args:
    cmd (list[str]): Sequence for cmd.
    **kwargs (Any): Extra keyword arguments forwarded to the wrapped API; keys
    and value types match that callee's signature.

  Returns:
    subprocess.Popen: subprocess.Popen produced by this call.

  Examples:
    >>> _popen_zstd(["zstd", "--version"])  # doctest: +SKIP
  """
  return subprocess.Popen(
    cmd,
    **kwargs,
  )


def _verify_uncompressed_tar_readable(tar_path: str) -> bool:
  """
  Return True when GNU ``tar tf`` reads the restored tar to its end.

  Uses ``tar tf`` RC only (stdout/stderr to DEVNULL) so giant listings are
  never retained in the supervisor heap. The listing runs through
  ``run_subprocess_with_progress``: bytes the child reads (``rchar``) are
  its progress, so a stuck read is idle-killed (a failed verify), and the
  process shutdown flag stops it (``SubprocessStopped`` propagates; a stop
  is not a verify failure).

  Args:
    tar_path (str): Restored tar (the ``.decomp.tmp``) to list.

  Returns:
    bool: True when ``tar tf`` exited 0.

  Raises:
    SubprocessStopped: Shutdown stopped the listing.

  Examples:
    >>> _verify_uncompressed_tar_readable("x")  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_progress_io import (
    ProgressIdleError,
    proc_io_read_bytes,
    run_subprocess_with_progress,
    shutdown_stop_requested,
  )

  tar_bin = _tar_list_executable()
  _advise_sequential_read(tar_path)
  try:
    result = run_subprocess_with_progress(
      [tar_bin, "tf", tar_path],
      progress_path=tar_path,
      stage="tar_verify",
      metric="bytes",
      progress_pid_fn=proc_io_read_bytes,
      stop_requested=shutdown_stop_requested,
      stdout=subprocess.DEVNULL,
      stderr=subprocess.DEVNULL,
    )
    ok = result.returncode == 0
  except OSError, subprocess.SubprocessError, ProgressIdleError:
    ok = False
  if ok:
    _advise_drop_cache(tar_path)
  return ok


def _decompress_to_path(
  compressed_path: str,
  output_path: str,
  thread_count: int,
  resume_offset: int = 0,
) -> None:
  """
  Decompress a sealed daily archive into ``output_path``.

  A ``.tar.zst`` restore checkpoints a durable resume point
  (``_ResumeCheckpoint``). With ``resume_offset`` the partial is cut to that
  offset and ``_RESUME_PIPELINE`` re-decompresses from the start, discards
  the first ``resume_offset`` bytes and appends the rest; progress is the
  ``zstd`` child's written bytes, so the skip phase is not idle.

  Args:
    compressed_path (str): Sealed ``.tar.zst`` or ``.tar.gz`` source.
    output_path (str): Restore temp to write (``<day>.tar.decomp.tmp``).
    thread_count (int): zstd ``-T`` value.
    resume_offset (int): Durable prefix of ``output_path`` to keep (a
      ``.tar.zst`` source only); 0 writes the whole output.

  Returns:
    None

  Raises:
    ValueError: Raised when ``_decompress_to_path`` hits a ``ValueError``
    failure path.
    ProgressIdleError: zstd wrote no output bytes for the idle window.
    SubprocessStopped: Shutdown stopped zstd; the partial output stays.
    subprocess.CalledProcessError: Raised when ``_decompress_to_path`` hits a
    ``subprocess.CalledProcessError`` failure path.

  Examples:
    >>> _decompress_to_path("x", "x", 0)  # doctest: +SKIP
  """
  fmt = detect_compressed_format(compressed_path)
  _advise_sequential_read(compressed_path)
  cmd = [
    zstd_executable(),
    "-d",
    "-f",
    *_thread_args(thread_count),
    "-q",
    "-o",
    output_path,
  ]
  if fmt == "zst":
    cmd.append(compressed_path)
  elif fmt == "gz":
    cmd.extend(_GZIP_FORMAT)
    cmd.append(compressed_path)
  else:
    raise ValueError(
      f"unsupported compressed archive format: {compressed_path}"
    )
  from hpcperfstats.dbload.lib.sync_timedb_progress_io import (
    run_subprocess_with_progress,
    shutdown_stop_requested,
  )

  checkpoint = (
    _ResumeCheckpoint(output_path, compressed_path, resume_offset)
    if fmt == "zst"
    else None
  )
  progress_pid_fn = None
  if resume_offset:
    os.truncate(output_path, resume_offset)
    cmd = [
      "bash",
      "-c",
      _RESUME_PIPELINE,
      "restore-resume",
      zstd_executable(),
      *_thread_args(thread_count),
      compressed_path,
      str(resume_offset),
      output_path,
    ]
    progress_pid_fn = _pipeline_zstd_write_bytes
    log_print(
      f"archive: restore resume path={output_path} offset={resume_offset}",
      flush=True,
    )

  def _on_poll(_progress: int) -> None:
    """
    Trim the output's page cache and checkpoint it, once per poll.

    Args:
      _progress (int): The runner's progress counter (unused: both hooks
        need the output's size).

    Returns:
      None

    Examples:
      >>> _on_poll(0)  # doctest: +SKIP
    """
    try:
      size = os.path.getsize(output_path)
    except OSError:
      return
    trim(size)
    if checkpoint is not None:
      checkpoint(size)

  # DE-45: no idle Postgres backend and no growing output page cache while
  # the restore runs. DE-8: output-byte progress + idle kill (process group
  # SIGTERM, grace, SIGKILL, reap) so a hung restore cannot hold the restore
  # token forever; the shutdown flag stops it the same way (drain).
  _release_thread_db_connections()
  trim = _RestoreOutputCacheTrim(output_path, resume_offset)
  with contextlib.closing(trim):
    result = run_subprocess_with_progress(
      cmd,
      progress_path=output_path,
      stage="zstd_decompress",
      metric="bytes",
      progress_pid_fn=progress_pid_fn,
      on_progress=_on_poll,
      stop_requested=shutdown_stop_requested,
      stdout=subprocess.DEVNULL,
      stderr=subprocess.PIPE,
      text=True,
    )
  if result.returncode != 0:
    raise subprocess.CalledProcessError(
      result.returncode,
      cmd,
      output=None,
      stderr=result.stderr,
    )
  drop_page_cache_for_paths(compressed_path)


def _tar_dest_is_nonempty(tar_path: str) -> bool:
  """
  Return True when ``tar_path`` is an existing nonempty regular file.

  Empty files (including ``mkstemp`` dests) are treated as absent so restore
  and migrate do not skip decompress.

  Args:
    tar_path (str): Filesystem path of the intended sibling ``.tar``.

  Returns:
    bool: True when the path is a regular file with size greater than zero.

  Examples:
    >>> _tar_dest_is_nonempty("")
    False
  """
  try:
    return (
      bool(tar_path)
      and os.path.isfile(tar_path)
      and os.path.getsize(
        tar_path,
      )
      > 0
    )
  except OSError:
    return False


def decompress_compressed_to_tar(
  compressed_path: str,
  tar_path: str,
  thread_count: int,
  *,
  restore_reason: str = "missing_tar",
  restore_caller: str = "decompress_compressed_to_tar",
  wait_for_other_owner: bool = True,
  zstd_threads: int | None = None,
  num_threads: int | None = None,
  already_locked: bool = False,
) -> bool:
  """
  Decompress to a verified sibling ``.tar``; the compressed source stays.

  A restore never removes the ``.tar.zst`` / ``.tar.gz`` it read: the reseal
  replaces a zst with ``os.replace`` and a gz goes only through the gz unlink
  gate (``unlink_legacy_gz_verified``) after the reseal is verified.

  Exclusive ownership: in-process members-store ``daily_tar_restore`` lease
  when the store is installed; otherwise ``{tar}.decomp`` file write lock.
  Losers never touch
  ``.decomp.tmp`` or spawn a second ``zstd -o``. When ``wait_for_other_owner``
  is False (day-close pre_seal), losers return False immediately so the worker
  can defer and free its pool slot.

  ``thread_count`` is the canonical public parameter name. ``zstd_threads`` and
  ``num_threads`` are accepted as deprecated keyword aliases only.

  Shutdown (the process shutdown flag) stops the decompress or its ``tar tf``
  verify, or refuses to start one: ``SubprocessStopped`` propagates and the
  partial ``<tar>.decomp.tmp`` stays on disk (a stop is not a failure, so
  none of the delete-on-failure paths runs).

  Args:
    compressed_path (str): String for compressed path.
    tar_path (str): String for tar path.
    thread_count (int): Integer value for thread count.
    restore_reason (str): String for restore reason.
    restore_caller (str): String for restore caller.
    wait_for_other_owner (bool): Boolean flag for wait for other owner.
    zstd_threads (int | None): Deprecated alias for ``thread_count``.
    num_threads (int | None): Deprecated alias for ``thread_count``.
    already_locked (bool): Skip the inner ``file_write_lock`` on replace when
      the caller already holds the tar write lock.

  Returns:
    bool: True or False for this check.

  Raises:
    SubprocessStopped: Shutdown stopped or refused the restore.
    OSError: The filesystem filled up during the restore (ENOSPC).

  Examples:
    >>> decompress_compressed_to_tar(0)  # doctest: +SKIP
  """
  if zstd_threads is not None:
    thread_count = zstd_threads
  elif num_threads is not None:
    thread_count = num_threads
  if not compressed_path or not os.path.isfile(compressed_path):
    return False
  if _tar_dest_is_nonempty(tar_path):
    return True
  from hpcperfstats.dbload.lib import conf_parser as cfg
  from hpcperfstats.dbload.lib.sync_timedb_progress_io import (
    SubprocessStopped,
    shutdown_stop_requested,
  )

  # A restore started while draining would first delete the partial that a
  # stopped restore kept.
  if shutdown_stop_requested():
    raise SubprocessStopped("zstd_decompress", tar_path)
  from hpcperfstats.dbload.lib.archive_space_budget import tag_restored_tar
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    calendar_date_from_daily_tar_path,
    invalidate_after_daily_tar_mutation,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    clear_daily_tar_restore_in_progress,
    renew_daily_tar_restore_lease,
    try_acquire_daily_tar_restore,
    wait_for_daily_tar_restore_before_populate,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    get_process_archive_members_store,
  )

  day = calendar_date_from_daily_tar_path(tar_path or "")
  day_token = day.isoformat() if day is not None else ""
  lease_value = ""
  use_store_lease = False
  if day_token and get_process_archive_members_store() is not None:
    lease_value = try_acquire_daily_tar_restore(
      day_token,
      reason=restore_reason,
      caller=restore_caller,
    )
    if lease_value:
      use_store_lease = True
    elif not wait_for_other_owner:
      return False
    else:
      wait_for_daily_tar_restore_before_populate(tar_path, log_fn=log_print)
      return _tar_dest_is_nonempty(tar_path)

  renew_stop = threading.Event()
  renew_thread = None

  def _renew_loop() -> None:
    """
    Internal helper to handle renew loop.

    Returns:
      None

    Examples:
      >>> _renew_loop()  # doctest: +SKIP
    """
    while not renew_stop.wait(60.0):
      if lease_value and day_token:
        renew_daily_tar_restore_lease(day_token, lease_value)

  def _run_owned_restore() -> bool:
    """
    Internal helper to run the owned restore.

    Returns:
      bool: True or False for this check.

    Raises:
      OSError: The filesystem filled up; the partial is removed.

    Examples:
      >>> _run_owned_restore()  # doctest: +SKIP
    """
    nonlocal renew_thread
    if _tar_dest_is_nonempty(tar_path):
      return True
    if lease_value and day_token:
      renew_thread = threading.Thread(
        target=_renew_loop,
        name="daily-tar-restore-renew",
        daemon=True,
      )
      renew_thread.start()
    # A partial a stopped or killed restore kept resumes when its sidecar
    # still matches the source; any other partial is discarded. A stop
    # (SubprocessStopped) propagates and keeps the pair; every failure
    # below discards it, since its bytes are suspect.
    tmp_path = f"{tar_path}.decomp.tmp"
    offset = resume_offset(tmp_path, compressed_path)
    if not offset:
      discard_restore_partial(tmp_path)
    # Restored tars hold unshared bytes; the space budget caps and ledgers
    # them by this marker, written before the restore so a later write that
    # fails at low disk cannot leave the tar untagged.
    if not tag_restored_tar(tar_path, compressed_path, intent=True):
      log_print(
        f"WARN: restore refused tar={tar_path} reason=restored_marker_write",
        flush=True,
      )
      return False
    try:
      _decompress_to_path(compressed_path, tmp_path, thread_count, offset)
    except (
      OSError,
      subprocess.CalledProcessError,
      ValueError,
      RuntimeError,
    ) as exc:
      discard_restore_partial(tmp_path)
      if is_space_error(exc):
        raise OSError(
          errno.ENOSPC, os.strerror(errno.ENOSPC), tmp_path
        ) from exc
      return False
    if not _verify_uncompressed_tar_readable(tmp_path):
      discard_restore_partial(tmp_path)
      return False
    # Sealed membership maps are untrusted; drop pre-identity L1/store before
    # replace so warm sealed+tar=None keys cannot skip post-restore populate.
    invalidate_after_daily_tar_mutation(
      compressed_path,
      reason="tar_restore_pre",
      log_fn=log_print,
    )
    try:
      # A leftover append journal describes the tar being replaced; recover
      # (or drop it as stale) under the lock so it never outlives that tar.
      if already_locked:
        recover_interrupted_append(tar_path, log_fn=log_print)
        os.replace(tmp_path, tar_path)
      else:
        with file_write_lock(tar_path):
          recover_interrupted_append(tar_path, log_fn=log_print)
          os.replace(tmp_path, tar_path)
    except OSError, TimeoutError:
      discard_restore_partial(tmp_path)
      return False
    discard_restore_partial(tmp_path)
    # The intent marker already tags the tar; the inode makes it exact.
    tag_restored_tar(tar_path, compressed_path)
    drop_page_cache_for_paths(compressed_path, tar_path)
    invalidate_after_daily_tar_mutation(
      tar_path,
      reason="tar_restore",
      log_fn=log_print,
    )
    return True

  try:
    if use_store_lease:
      return _run_owned_restore()
    decomp_lock_target = f"{tar_path}.decomp"
    lease_s = max(60.0, float(cfg.get_sync_daily_tar_restore_lease_seconds()))
    if wait_for_other_owner:
      try:
        with file_write_lock(decomp_lock_target, timeout_seconds=lease_s):
          return _run_owned_restore()
      except TimeoutError:
        return False
    try:
      with try_file_write_lock(decomp_lock_target):
        return _run_owned_restore()
    except TimeoutError:
      return False
  finally:
    renew_stop.set()
    if renew_thread is not None and renew_thread.is_alive():
      renew_thread.join(timeout=1.0)
    if day_token and lease_value:
      clear_daily_tar_restore_in_progress(
        day_token,
        token=lease_value,
        ok=os.path.isfile(tar_path),
        reason=restore_reason,
      )


def zstd_test(
  zst_path: str,
  thread_count: int,
) -> subprocess.CompletedProcess:
  """
  Zstd test.

  Args:
    zst_path (str): String for zst path.
    thread_count (int): Integer value for thread count.

  Returns:
    subprocess.CompletedProcess: subprocess.CompletedProcess produced by this
    call.

  Raises:
    subprocess.CalledProcessError: Raised when ``zstd_test`` hits a
    ``subprocess.CalledProcessError`` failure path.

  Examples:
    >>> zstd_test("x.tar.zst", 0)  # doctest: +SKIP
  """
  _advise_sequential_read(zst_path)
  cmd = [
    zstd_executable(),
    "-t",
    *_thread_args(thread_count),
    "-q",
    zst_path,
  ]
  result = _run_zstd(
    cmd,
    capture_output=True,
    text=True,
    check=False,
  )
  if result.returncode != 0:
    raise subprocess.CalledProcessError(
      result.returncode,
      result.args,
      stderr=result.stderr,
    )
  _advise_drop_cache(zst_path)
  return result


def drain_subprocess_pipes(
  proc: Any,
  timeout_s: float = 1.0,
) -> tuple[bytes, bytes]:
  """
  Read stdout and stderr so a cooperative poll loop cannot deadlock.

  Uses ``os.read`` on real pipe fds and ``read()`` on file-like mocks
  (unit tests). Reader threads are daemons so a wedged peer cannot hang
  the caller past ``timeout_s``.

  Args:
    proc (Any): Subprocess or mock with ``stdout`` / ``stderr`` streams.
    timeout_s (float): Join budget for the reader threads.

  Returns:
    tuple[bytes, bytes]: ``(stdout_bytes, stderr_bytes)`` drained so far.

  Examples:
    >>> import io
    >>> from types import SimpleNamespace
    >>> out, err = drain_subprocess_pipes(
    ...   SimpleNamespace(stdout=io.BytesIO(b"a"), stderr=io.BytesIO(b"b")),
    ...   timeout_s=0.5,
    ... )
    >>> out == b"a" and err == b"b"
    True
  """
  stdout_chunks: list[bytes] = []
  stderr_chunks: list[bytes] = []

  def _read_stream(stream: Any, bucket: list[bytes]) -> None:
    """
    Drain one pipe or file-like into ``bucket``.

    Args:
      stream (Any): ``stdout``/``stderr`` handle or mock.
      bucket (list[bytes]): Destination chunks.

    Returns:
      None

    Examples:
      >>> _read_stream(None, [])
    """
    if stream is None:
      return
    try:
      fileno = getattr(stream, "fileno", None)
      fd = None
      if callable(fileno):
        try:
          fd = int(fileno())
        except TypeError, ValueError, OSError, io.UnsupportedOperation:
          fd = None
      if fd is not None:
        import select

        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while True:
          remaining = deadline - time.monotonic()
          if remaining <= 0:
            break
          ready, _, _ = select.select([fd], [], [], min(0.05, remaining))
          if not ready:
            continue
          chunk = os.read(fd, 65536)
          if not chunk:
            break
          bucket.append(chunk)
        return
      data = stream.read()
      if data:
        bucket.append(
          data if isinstance(data, (bytes, bytearray)) else bytes(data)
        )
    except Exception:
      return

  readers = [
    threading.Thread(
      target=_read_stream,
      args=(getattr(proc, "stdout", None), stdout_chunks),
      daemon=True,
    ),
    threading.Thread(
      target=_read_stream,
      args=(getattr(proc, "stderr", None), stderr_chunks),
      daemon=True,
    ),
  ]
  for thread in readers:
    thread.start()
  join_s = max(0.01, float(timeout_s))
  for thread in readers:
    thread.join(timeout=join_s)
  return b"".join(stdout_chunks), b"".join(stderr_chunks)


def zstd_compress_tar_to_file(
  tar_path: str,
  zst_path: str,
  thread_count: int,
  compress_level: int,
  *,
  tgz_archive_dir: str = "",
  yield_phase: str = "seal",
) -> None:
  """
  Compress ``tar_path`` to ``zst_path`` (caller manages temp/replace).

  When ``tgz_archive_dir`` is set, polls for ingest hot signals every 5s during
  the zstd subprocess and raises ``DayCloseYieldError`` cooperatively.
  Without it (the day_close seal) the compress neither yields nor idle-kills;
  only the process shutdown flag stops it (``_run_zstd_until_shutdown``).

  Args:
    tar_path (str): String for tar path.
    zst_path (str): String for zst path.
    thread_count (int): Integer value for thread count.
    compress_level (int): Integer value for compress level.
    tgz_archive_dir (str): String for tgz archive dir.
    yield_phase (str): String for yield phase.

  Returns:
    None

  Raises:
    Exception: Raised when ``zstd_compress_tar_to_file`` hits a ``Exception``
    failure path.
    ProgressIdleError: When zstd output size is idle for the stall window.
    SubprocessStopped: Shutdown stopped the blocking compress.
    subprocess.CalledProcessError: Raised when ``zstd_compress_tar_to_file``
    hits a ``subprocess.CalledProcessError`` failure path.

  Examples:
    >>> zstd_compress_tar_to_file("x", "x", 0, 0, "x", "x")  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
    check_day_close_yield_or_continue,
  )

  try:
    tar_bytes = os.path.getsize(tar_path)
  except OSError:
    tar_bytes = 0
  _advise_sequential_read(tar_path)
  cmd = [
    zstd_executable(),
    *_thread_args(thread_count),
    f"-{int(compress_level)}",
    "-q",
    "-o",
    zst_path,
    f"--size-hint={int(tar_bytes)}",
    tar_path,
  ]
  if tgz_archive_dir:
    import hpcperfstats.dbload.lib.conf_parser as cfg
    from hpcperfstats.dbload.lib.sync_timedb_progress_io import (
      ProgressIdleError,
      _kill_process_group,
      log_progress_sop,
    )

    proc = _popen_zstd(
      cmd,
      stdout=subprocess.PIPE,
      stderr=subprocess.PIPE,
      start_new_session=True,
    )
    last_poll = time.monotonic()
    try:
      last_size = (
        int(os.path.getsize(zst_path)) if os.path.isfile(zst_path) else 0
      )
    except OSError:
      last_size = 0
    last_progress = time.monotonic()
    idle_s = float(cfg.get_sync_ingest_stall_idle_s())
    stdout_acc = bytearray()
    stderr_acc = bytearray()
    first = True
    try:
      while proc.poll() is None:
        out_chunk, err_chunk = drain_subprocess_pipes(proc, timeout_s=0.05)
        stdout_acc.extend(out_chunk)
        stderr_acc.extend(err_chunk)
        try:
          cur = (
            int(os.path.getsize(zst_path)) if os.path.isfile(zst_path) else 0
          )
        except OSError:
          cur = last_size
        now = time.monotonic()
        advancing = cur > last_size
        if advancing:
          last_size = cur
          last_progress = now
        log_progress_sop(
          stage="zstd_compress",
          path=zst_path,
          advancing=advancing,
          idle_s=now - last_progress,
          last_progress=last_progress,
          metric="bytes",
          force=first,
        )
        first = False
        if idle_s > 0.0 and (now - last_progress) >= idle_s:
          _kill_process_group(proc)
          raise ProgressIdleError(
            f"zstd compress idle stall path={zst_path} idle_s={now - last_progress:.1f}",
            idle_s=now - last_progress,
            path=zst_path,
          )
        try:
          last_poll, _ = check_day_close_yield_or_continue(
            tar_path,
            last_poll_monotonic=last_poll,
            tgz_archive_dir=tgz_archive_dir,
            phase=yield_phase,
          )
        except DayCloseYieldError:
          _kill_process_group(proc)
          drain_subprocess_pipes(proc, timeout_s=0.5)
          try:
            # DL-8: only a temp output may be removed; a live sealed
            # ``YYYY-MM-DD.tar.zst`` passed by mistake must survive the yield.
            if os.path.isfile(zst_path) and not zst_path.endswith(".tar.zst"):
              os.remove(zst_path)
          except OSError:
            pass
          raise
        time.sleep(0.25)
      out_chunk, err_chunk = drain_subprocess_pipes(proc, timeout_s=1.0)
      stdout_acc.extend(out_chunk)
      stderr_acc.extend(err_chunk)
      now = time.monotonic()
      with contextlib.suppress(OSError):
        if os.path.getsize(zst_path) > last_size:
          last_progress = now
      log_progress_sop(
        stage="zstd_compress",
        path=zst_path,
        advancing=last_progress == now,
        idle_s=now - last_progress,
        last_progress=last_progress,
        metric="bytes",
        force=True,
      )
      if proc.returncode != 0:
        stderr = bytes(stderr_acc)
        raise subprocess.CalledProcessError(
          proc.returncode,
          cmd,
          stderr=stderr.decode("utf-8", errors="replace"),
        )
    finally:
      if proc.stderr is not None:
        proc.stderr.close()
      if proc.stdout is not None:
        proc.stdout.close()
  else:
    # The day_close seal (``_seal_one_daily_tar``) and one-shot callers never
    # yield to ingest and are never idle-killed; only shutdown stops them.
    result = _run_zstd_until_shutdown(cmd)
    if result.returncode != 0:
      raise subprocess.CalledProcessError(
        result.returncode,
        result.args,
        stderr=result.stderr,
      )
  drop_page_cache_for_paths(tar_path, zst_path)

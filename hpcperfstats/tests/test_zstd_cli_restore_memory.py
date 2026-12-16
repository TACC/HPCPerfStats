"""Regression: restore verify/decompress memory contracts (OOM Sep 26)."""

from __future__ import annotations

import inspect
import mmap
import subprocess
import time
from unittest.mock import MagicMock

import pytest

from hpcperfstats.dbload.lib import zstd_cli as z


def test_verify_uncompressed_tar_readable_uses_devnull_not_capture():
  """tar tf verify must not capture the full listing into memory."""
  src = inspect.getsource(z._verify_uncompressed_tar_readable)
  assert "capture_output" not in src
  assert "DEVNULL" in src


def test_decompress_to_path_does_not_dontneed_output_before_verify(
  monkeypatch, tmp_path
):
  """No whole-file DONTNEED of the decompress output after zstd exits.

  Added with the Sep 26 restore memory cuts to keep the output warm for the
  ``tar tf`` verify. The DE-45 in-flight trim (``_RestoreOutputCacheTrim``)
  is separate: it drops only pages ``mincore`` proves gone after their
  write-back started (never a page that may be dirty), and the range written
  during the last poll stays cached. GNU tar lists a regular file by seeking
  from header to header, so a dropped range costs header reads, not a
  re-read of the member data.
  """
  compressed = tmp_path / "day.tar.zst"
  compressed.write_bytes(b"fake-zst")
  output = tmp_path / "day.tar.decomp.tmp"
  dropped: list[str] = []

  def _fake_run(cmd, **kwargs):
    del cmd, kwargs
    output.write_bytes(b"tar-bytes")
    return MagicMock(returncode=0, stdout="", stderr="")

  monkeypatch.setattr(z, "detect_compressed_format", lambda _p: "zst")
  monkeypatch.setattr(z, "zstd_executable", lambda: "zstd")
  monkeypatch.setattr(z, "_thread_args", lambda _n: [])
  monkeypatch.setattr(z, "_advise_sequential_read", lambda _p: None)
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_progress_io"
    ".run_subprocess_with_progress",
    _fake_run,
  )
  monkeypatch.setattr(
    z,
    "drop_page_cache_for_paths",
    lambda *paths: dropped.extend(str(p) for p in paths),
  )

  z._decompress_to_path(str(compressed), str(output), 1)
  assert str(compressed) in dropped
  assert str(output) not in dropped


def _patch_verify_runner(monkeypatch, run_fn):
  """Stub the verify's tar helpers and route the stop-aware runner."""
  monkeypatch.setattr(z, "_tar_list_executable", lambda: "tar")
  monkeypatch.setattr(z, "_advise_sequential_read", lambda _p: None)
  monkeypatch.setattr(z, "_advise_drop_cache", lambda _p: None)
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_progress_io"
    ".run_subprocess_with_progress",
    run_fn,
  )


def test_verify_runs_tar_tf_with_devnull(monkeypatch, tmp_path):
  """The ``tar tf`` verify passes DEVNULL stdout/stderr (no listing kept)."""
  tar_path = tmp_path / "day.tar"
  tar_path.write_bytes(b"x")
  seen = {}

  def _fake_run(cmd, **kwargs):
    seen["cmd"] = cmd
    seen["kwargs"] = kwargs
    return MagicMock(returncode=0)

  _patch_verify_runner(monkeypatch, _fake_run)
  assert z._verify_uncompressed_tar_readable(str(tar_path)) is True
  assert seen["cmd"] == ["tar", "tf", str(tar_path)]
  assert seen["kwargs"].get("stdout") is subprocess.DEVNULL
  assert seen["kwargs"].get("stderr") is subprocess.DEVNULL
  assert "capture_output" not in seen["kwargs"]


def test_verify_tar_tf_runs_through_stop_aware_runner(monkeypatch, tmp_path):
  """The verify can be stopped by shutdown and idle-killed when stuck.

  hpcperfstats02 2026-12-14: drain could not stop a restore, and its
  ``tar tf`` verify ran under a bare ``subprocess.run``. The verify runs
  through ``run_subprocess_with_progress`` with the shutdown stop predicate
  and the child's read bytes as progress; a stop propagates (it is not a
  failed verify, which would delete the partial), an idle kill is a failed
  verify.
  """
  from hpcperfstats.dbload.lib import sync_timedb_progress_io as pio

  tar_path = tmp_path / "day.tar.decomp.tmp"
  tar_path.write_bytes(b"x")
  seen: dict = {}

  def _stopped(cmd, **kwargs):
    seen.update(kwargs)
    raise pio.SubprocessStopped("tar_verify", cmd[-1])

  _patch_verify_runner(monkeypatch, _stopped)
  with pytest.raises(pio.SubprocessStopped):
    z._verify_uncompressed_tar_readable(str(tar_path))
  assert seen["stop_requested"] is pio.shutdown_stop_requested
  assert seen["progress_pid_fn"] is pio.proc_io_read_bytes

  def _idle(cmd, **kwargs):
    raise pio.ProgressIdleError("idle", idle_s=1.0, path=cmd[-1])

  _patch_verify_runner(monkeypatch, _idle)
  assert z._verify_uncompressed_tar_readable(str(tar_path)) is False


def _patch_fake_decompress(monkeypatch, tmp_path, run_fn):
  """Stub zstd argv helpers and route ``run_subprocess_with_progress``."""
  compressed = tmp_path / "2026-11-07.tar.zst"
  compressed.write_bytes(b"fake-zst")
  monkeypatch.setattr(z, "detect_compressed_format", lambda _p: "zst")
  monkeypatch.setattr(z, "zstd_executable", lambda: "zstd")
  monkeypatch.setattr(z, "_thread_args", lambda _n: [])
  monkeypatch.setattr(z, "_advise_sequential_read", lambda _p: None)
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_progress_io"
    ".run_subprocess_with_progress",
    run_fn,
  )
  return compressed


def test_decompress_releases_db_connections_before_zstd_starts(
  monkeypatch, tmp_path
):
  """DE-45: the restore holds no idle Postgres backend while zstd runs.

  The append job enters the decompress inside its DB task (the readiness
  gate opened a connection); a multi-hour restore must close this thread's
  backends before zstd starts. Django reconnects on the next query. A
  backend inside an ``atomic`` block stays open (closing it would roll the
  caller's transaction back).
  """
  from django.db import connections

  events: list[str] = []
  idle = MagicMock(in_atomic_block=False)
  idle.close.side_effect = lambda: events.append("close idle")
  in_txn = MagicMock(in_atomic_block=True)
  in_txn.close.side_effect = lambda: events.append("close in_txn")
  monkeypatch.setattr(connections, "all", lambda **_kw: [idle, in_txn])

  def _fake_run(cmd, **kwargs):
    del cmd, kwargs
    events.append("zstd")
    return MagicMock(returncode=0, stdout="", stderr="")

  compressed = _patch_fake_decompress(monkeypatch, tmp_path, _fake_run)
  output = tmp_path / "2026-11-07.tar.decomp.tmp"
  z._decompress_to_path(str(compressed), str(output), 1)
  assert events == ["close idle", "zstd"]


def test_decompress_passes_output_cache_trim_hook(monkeypatch, tmp_path):
  """DE-45: the zstd progress loop trims the restore output's page cache."""
  seen: dict = {}

  def _fake_run(cmd, **kwargs):
    del cmd
    seen.update(kwargs)
    return MagicMock(returncode=0, stdout="", stderr="")

  trims: list = []

  class _RecordingTrim(z._RestoreOutputCacheTrim):
    def __call__(self, size: int) -> None:
      trims.append((self.path, size))

  monkeypatch.setattr(z, "_RestoreOutputCacheTrim", _RecordingTrim)
  compressed = _patch_fake_decompress(monkeypatch, tmp_path, _fake_run)
  output = tmp_path / "2026-11-07.tar.decomp.tmp"
  z._decompress_to_path(str(compressed), str(output), 1)
  output.write_bytes(b"x" * 8192)
  seen["on_progress"](0)
  assert trims == [(str(output), 8192)], "each poll trims at the output size"


PAGE = mmap.PAGESIZE


def _record_writeback_calls(monkeypatch, *, enabled: bool, resident=None):
  """Record write-back starts, DONTNEEDs and probes; never ``fdatasync``.

  ``resident`` is a set of page offsets the ``mincore`` probe still finds
  cached (pages that may be dirty); every other page probes as gone.
  """
  calls: list = []
  resident = set() if resident is None else resident
  monkeypatch.setattr(z, "_page_cache_hints_enabled", lambda: enabled)

  def _no_fdatasync(fd):
    raise AssertionError("the restore trim must not fdatasync")

  def _probe(fd, start, end):
    calls.append(("probe", start, end))
    return min([p for p in resident if start <= p < end] or [end])

  monkeypatch.setattr(z.os, "fdatasync", _no_fdatasync)
  monkeypatch.setattr(
    z,
    "_start_writeback",
    lambda fd, off, n: calls.append(("start", off, n)) or True,
  )
  monkeypatch.setattr(
    z.os,
    "posix_fadvise",
    lambda fd, off, n, adv: calls.append(("drop", off, n, adv)),
  )
  monkeypatch.setattr(z, "_first_resident_offset", _probe)
  return calls


def test_cache_trim_starts_writeback_then_drops_written_back_range(
  monkeypatch, tmp_path
):
  """DE-45: start write-back of new bytes; drop them on a later tick.

  hpcperfstats02 2026-12-14: the per-tick whole-file ``fdatasync`` of a
  restore output waited on a 100%-busy device with 27.7 GiB dirty in the
  cgroup (a shutdown hang candidate). Each tick starts write-back
  (``SYNC_FILE_RANGE_WRITE``, no wait) of the bytes written since the last
  tick and DONTNEEDs only bytes whose write-back an earlier tick started.
  """
  out = tmp_path / "day.tar.decomp.tmp"
  out.write_bytes(b"\0" * (4 * PAGE))
  calls = _record_writeback_calls(monkeypatch, enabled=True)
  dontneed = z.os.POSIX_FADV_DONTNEED
  trim = z._RestoreOutputCacheTrim(str(out))
  try:
    trim(2 * PAGE)
    assert calls == [("start", 0, 2 * PAGE)]
    calls.clear()
    trim(2 * PAGE)
    assert calls == [("drop", 0, 2 * PAGE, dontneed), ("probe", 0, 2 * PAGE)]
    calls.clear()
    trim(2 * PAGE)
    assert calls == []
    trim(4 * PAGE)
    assert calls == [("start", 2 * PAGE, 2 * PAGE)]
    calls.clear()
    trim(4 * PAGE)
    assert calls == [
      ("drop", 2 * PAGE, 2 * PAGE, dontneed),
      ("probe", 2 * PAGE, 4 * PAGE),
    ]
    assert trim._dropped == 4 * PAGE
  finally:
    trim.close()


def test_cache_trim_never_advances_past_dirty_range(monkeypatch, tmp_path):
  """DE-45: a page that may still be dirty stays in the window.

  DONTNEED skips dirty and under-write-back pages, so the dropped pointer
  stops at the first page ``mincore`` still finds resident and the next
  tick issues DONTNEED over it again; once it is gone the pointer moves on.
  """
  out = tmp_path / "day.tar.decomp.tmp"
  out.write_bytes(b"\0" * (4 * PAGE))
  resident = {PAGE}
  calls = _record_writeback_calls(monkeypatch, enabled=True, resident=resident)
  dontneed = z.os.POSIX_FADV_DONTNEED
  trim = z._RestoreOutputCacheTrim(str(out))
  try:
    trim(4 * PAGE)
    trim(4 * PAGE)
    assert trim._dropped == PAGE
    calls.clear()
    trim(4 * PAGE)
    assert calls[0] == ("drop", PAGE, 3 * PAGE, dontneed)
    assert trim._dropped == PAGE
    resident.clear()
    trim(4 * PAGE)
    assert trim._dropped == 4 * PAGE
  finally:
    trim.close()


def test_cache_trim_bounded_per_tick_and_never_past_current_size(
  monkeypatch, tmp_path
):
  """DE-45: a tick starts and drops at most the bound, never past ``size``."""
  out = tmp_path / "day.tar.decomp.tmp"
  out.write_bytes(b"\0" * (5 * PAGE))
  calls = _record_writeback_calls(monkeypatch, enabled=True)
  monkeypatch.setattr(z, "_RESTORE_CACHE_TRIM_MAX_BYTES_PER_TICK", 3 * PAGE)
  trim = z._RestoreOutputCacheTrim(str(out))
  try:
    for _ in range(4):
      trim(5 * PAGE)
  finally:
    trim.close()
  starts = [c[1:3] for c in calls if c[0] == "start"]
  drops = [c[1:3] for c in calls if c[0] == "drop"]
  assert starts == [(0, 3 * PAGE), (3 * PAGE, 2 * PAGE)]
  assert drops == [(0, 3 * PAGE), (3 * PAGE, 2 * PAGE)]
  assert all(off + n <= 5 * PAGE for off, n in starts + drops)


def test_cache_trim_is_a_noop_when_page_cache_hints_disabled(
  monkeypatch, tmp_path
):
  """DE-45: ``sync_pipeline_drop_page_cache=no`` (or non-Linux) does nothing."""
  out = tmp_path / "day.tar.decomp.tmp"
  out.write_bytes(b"\0" * 8192)
  calls = _record_writeback_calls(monkeypatch, enabled=False)
  opened: list = []
  real_open = z.os.open
  monkeypatch.setattr(
    z.os, "open", lambda *a, **k: opened.append(a) or real_open(*a, **k)
  )
  trim = z._RestoreOutputCacheTrim(str(out))
  trim(8192)
  trim.close()
  assert calls == []
  assert opened == []


def test_progress_hook_called_once_per_poll_only_while_child_runs(monkeypatch):
  """DE-45: ``on_progress`` sees each poll's size while the child runs."""
  from hpcperfstats.dbload.lib import sync_timedb_progress_io as pio

  polls = iter([None, None, None, 0])
  sizes = iter([0, 100, 250, 400, 400])

  class _Proc:
    pid = 1

    def poll(self):
      return next(polls)

    def communicate(self):
      return "", ""

  monkeypatch.setattr(pio.subprocess, "Popen", lambda *a, **k: _Proc())
  monkeypatch.setattr(pio.time, "sleep", lambda _s: None)
  monkeypatch.setattr(pio, "log_progress_sop", lambda **_k: None)
  seen: list[int] = []
  result = pio.run_subprocess_with_progress(
    ["zstd"],
    idle_s=0.0,
    progress_fn=lambda: next(sizes),
    on_progress=seen.append,
  )
  assert result.returncode == 0
  assert seen == [100, 250, 400]


def test_cache_trim_real_syscalls_on_a_read_only_fd(monkeypatch, tmp_path):
  """DE-45: real ``sync_file_range``, DONTNEED and ``mincore`` succeed.

  The descriptor is read-only; the first tick starts write-back, and a
  later tick (once the write-back finished) proves the range gone.
  """
  if z._libc() is None or not hasattr(z.os, "posix_fadvise"):
    pytest.skip("sync_file_range / mincore / posix_fadvise are Linux-only")
  out = tmp_path / "day.tar.decomp.tmp"
  out.write_bytes(b"\1" * 65536)
  monkeypatch.setattr(z, "_page_cache_hints_enabled", lambda: True)
  trim = z._RestoreOutputCacheTrim(str(out))
  try:
    trim(65536)
    assert trim._started == 65536
    for _ in range(200):
      trim(65536)
      if trim._dropped == 65536:
        break
      time.sleep(0.05)
    assert trim._dropped == 65536
  finally:
    trim.close()
  assert trim._fd is None
  assert out.read_bytes() == b"\1" * 65536

"""Regression: restore verify/decompress memory contracts (OOM Sep 26)."""

from __future__ import annotations

import inspect
import subprocess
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
  is separate and keeps the contract that matters: it ``fdatasync``s before
  every DONTNEED, so verify always reads a complete, durable file, and the
  range written during the last poll stays cached. GNU tar lists a regular
  file by seeking from header to header, so a dropped range costs header
  reads, not a re-read of the member data.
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


def test_verify_runs_tar_tf_with_devnull(monkeypatch, tmp_path):
  """Live subprocess.run for verify must pass DEVNULL stdout/stderr."""
  tar_path = tmp_path / "day.tar"
  tar_path.write_bytes(b"x")
  seen = {}

  def _fake_run(cmd, **kwargs):
    seen["cmd"] = cmd
    seen["kwargs"] = kwargs
    return MagicMock(returncode=0)

  monkeypatch.setattr(z, "_tar_list_executable", lambda: "tar")
  monkeypatch.setattr(z, "_advise_sequential_read", lambda _p: None)
  monkeypatch.setattr(z, "_advise_drop_cache", lambda _p: None)
  monkeypatch.setattr(subprocess, "run", _fake_run)

  assert z._verify_uncompressed_tar_readable(str(tar_path)) is True
  assert seen["kwargs"].get("stdout") is subprocess.DEVNULL
  assert seen["kwargs"].get("stderr") is subprocess.DEVNULL
  assert "capture_output" not in seen["kwargs"]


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
  monkeypatch.setattr(
    connections, "all", lambda initialized_only=False: [idle, in_txn]
  )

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

  compressed = _patch_fake_decompress(monkeypatch, tmp_path, _fake_run)
  output = tmp_path / "2026-11-07.tar.decomp.tmp"
  z._decompress_to_path(str(compressed), str(output), 1)
  hook = seen.get("on_progress")
  assert isinstance(hook, z._RestoreOutputCacheTrim)
  assert hook.path == str(output)


def _record_writeback_calls(monkeypatch, *, enabled: bool) -> list:
  """Record fdatasync / DONTNEED calls; hints forced on or off."""
  calls: list = []
  monkeypatch.setattr(z, "_page_cache_hints_enabled", lambda: enabled)
  monkeypatch.setattr(z.os, "fdatasync", lambda fd: calls.append(("sync",)))
  monkeypatch.setattr(
    z.os,
    "posix_fadvise",
    lambda fd, off, n, adv: calls.append(("drop", off, n, adv)),
  )
  return calls


def test_cache_trim_writes_back_then_drops_written_range_once_per_tick(
  monkeypatch, tmp_path
):
  """DE-45: each tick syncs, then drops only bytes not dropped before."""
  out = tmp_path / "day.tar.decomp.tmp"
  out.write_bytes(b"\0" * 10000)
  calls = _record_writeback_calls(monkeypatch, enabled=True)
  trim = z._RestoreOutputCacheTrim(str(out))
  try:
    trim(4096)
    assert calls == [("sync",), ("drop", 0, 4096, z.os.POSIX_FADV_DONTNEED)]
    calls.clear()
    trim(4096)
    assert calls == []
    trim(10000)
    assert calls == [
      ("sync",),
      ("drop", 4096, 10000 - 4096, z.os.POSIX_FADV_DONTNEED),
    ]
  finally:
    trim.close()


def test_cache_trim_bounded_per_tick_and_never_past_current_size(
  monkeypatch, tmp_path
):
  """DE-45: a tick drops at most the per-tick bound, never past ``size``."""
  out = tmp_path / "day.tar.decomp.tmp"
  out.write_bytes(b"\0" * 5000)
  calls = _record_writeback_calls(monkeypatch, enabled=True)
  monkeypatch.setattr(z, "_RESTORE_CACHE_TRIM_MAX_BYTES_PER_TICK", 3000)
  trim = z._RestoreOutputCacheTrim(str(out))
  try:
    trim(5000)
    trim(5000)
    trim(5000)
  finally:
    trim.close()
  drops = [c[1:3] for c in calls if c[0] == "drop"]
  assert drops == [(0, 3000), (3000, 2000)]
  assert all(off + n <= 5000 for off, n in drops)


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
  """DE-45: real ``fdatasync`` + DONTNEED on the read-only fd succeed."""
  if not hasattr(z.os, "posix_fadvise"):
    pytest.skip("posix_fadvise is Linux-only")
  out = tmp_path / "day.tar.decomp.tmp"
  out.write_bytes(b"\1" * 65536)
  monkeypatch.setattr(z, "_page_cache_hints_enabled", lambda: True)
  trim = z._RestoreOutputCacheTrim(str(out))
  try:
    trim(65536)
    assert trim._dropped == 65536
  finally:
    trim.close()
  assert trim._fd is None
  assert out.read_bytes() == b"\1" * 65536

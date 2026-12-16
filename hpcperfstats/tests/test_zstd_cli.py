"""Tests for hpcperfstats.dbload.lib.zstd_cli (no Django)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
from unittest.mock import patch

import pytest

from hpcperfstats.dbload.lib.zstd_cli import (
  _thread_args,
  decompress_compressed_to_tar,
  drop_page_cache_for_fd,
  drop_page_cache_for_paths,
  zstd_compress_tar_to_file,
  zstd_compressed_archive_pipe_readable,
  zstd_executable,
  zstd_gzip_supported,
  zstd_test,
)


def test_zstd_thread_args_zero_uses_t0():
  assert _thread_args(0) == ["-T0"]


def test_zstd_thread_args_positive():
  assert _thread_args(4) == ["-T4"]


def test_archive_zstd_never_runs_under_nice_or_ionice(monkeypatch, tmp_path):
  """Seal, test and stream zstd run as plain zstd, never nice/ionice.

  hpcperfstats01 2026-11-02: four multi-TB seals under ``ionice -c2 -n6`` and
  ``nice -n10`` ran 9+ hours on a saturated shared volume while the space they
  free only comes back when the seal ends; the wrapper was removed.
  """
  import hpcperfstats.dbload.lib.zstd_cli as zc

  monkeypatch.setattr(zc.shutil, "which", lambda name: f"/usr/bin/{name}")
  argvs = []
  real_popen = subprocess.Popen

  def _fake_run(cmd, *args, **kwargs):
    argvs.append(list(cmd))
    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

  def _fake_popen(cmd, *args, **kwargs):
    argvs.append(list(cmd))
    return real_popen(
      ["echo"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )

  tar_path = tmp_path / "day.tar"
  tar_path.write_bytes(b"payload")
  (tmp_path / "day.tar.zst").write_bytes(b"sealed")
  with (
    patch.object(zc.subprocess, "run", side_effect=_fake_run),
    patch.object(zc.subprocess, "Popen", side_effect=_fake_popen),
  ):
    zstd_compress_tar_to_file(
      str(tar_path), str(tmp_path / "day.tar.zst"), 0, 7
    )
    zstd_test(str(tmp_path / "day.tar.zst"), 0)
    zstd_compressed_archive_pipe_readable(str(tmp_path / "day.tar.zst"), 0)
  zstd_argvs = [argv for argv in argvs if argv[0] != "/usr/bin/tar"]
  assert len(zstd_argvs) == 3
  for argv in zstd_argvs:
    assert argv[0] == zstd_executable()
    assert not {"/usr/bin/nice", "/usr/bin/ionice", "nice", "ionice"} & set(
      argv
    )
  for gone in (
    "wrap_archive_zstd_cmd",
    "_wrap_zstd_cmd",
    "_maybe_wrap_zstd_cmd",
    "_archive_zstd_priority_settings",
  ):
    assert not hasattr(zc, gone)


def test_zstd_compress_tar_to_file_uses_t0_when_thread_count_zero(
  monkeypatch, tmp_path
):
  captured = []

  def _fake_run(cmd, *args, **kwargs):
    captured.append(cmd)
    return subprocess.CompletedProcess(cmd, 0)

  tar_path = tmp_path / "day.tar"
  zst_path = tmp_path / "day.tar.zst"
  tar_path.write_bytes(b"payload")

  with patch(
    "hpcperfstats.dbload.lib.zstd_cli._run_zstd_until_shutdown",
    side_effect=_fake_run,
  ):
    zstd_compress_tar_to_file(str(tar_path), str(zst_path), 0, 6)

  assert "-T0" in captured[0]


def test_zstd_compress_tar_to_file_command_shape(monkeypatch, tmp_path):
  captured = []

  def _fake_run(cmd, *args, **kwargs):
    captured.append(cmd)
    return subprocess.CompletedProcess(cmd, 0)

  tar_path = tmp_path / "day.tar"
  zst_path = tmp_path / "day.tar.zst"
  tar_path.write_bytes(b"payload")

  with patch(
    "hpcperfstats.dbload.lib.zstd_cli._run_zstd_until_shutdown",
    side_effect=_fake_run,
  ):
    zstd_compress_tar_to_file(str(tar_path), str(zst_path), 2, 6)

  assert "-T2" in captured[0]
  assert "-6" in captured[0]
  assert "--long" not in " ".join(captured[0])


def test_zstd_test_command_shape(monkeypatch):
  captured = []

  def _fake_run(cmd, *args, **kwargs):
    captured.append(cmd)
    return subprocess.CompletedProcess(cmd, 0)

  with patch(
    "hpcperfstats.dbload.lib.zstd_cli.subprocess.run", side_effect=_fake_run
  ):
    zstd_test("/tmp/day.tar.zst", 3)

  assert "-T3" in captured[0]
  assert "--long" not in " ".join(captured[0])


def test_decompress_compressed_to_tar_keeps_compressed_on_verify_failure(
  monkeypatch,
  tmp_path,
):
  zst_path = tmp_path / "2024-01-01.tar.zst"
  tar_path = tmp_path / "2024-01-01.tar"
  zst_path.write_bytes(b"not-valid-zst")

  assert not decompress_compressed_to_tar(str(zst_path), str(tar_path), 1)
  assert zst_path.is_file()
  assert not tar_path.is_file()


def test_page_cache_hints_noop_off_linux(monkeypatch, tmp_path):
  path = tmp_path / "x.zst"
  path.write_bytes(b"x")
  open_calls = []

  monkeypatch.setattr(sys, "platform", "darwin")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._page_cache_hints_enabled",
    lambda: False,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli.os.open",
    lambda *a, **k: open_calls.append(a) or 1,
  )
  drop_page_cache_for_paths(str(path))
  assert open_calls == []


def test_drop_page_cache_for_fd_invokes_posix_fadvise(monkeypatch):
  advised = []

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._page_cache_hints_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli.os.posix_fadvise",
    lambda fd, off, ln, adv: advised.append((fd, off, ln, adv)),
  )
  drop_page_cache_for_fd(7, 4096, 1024)
  assert advised == [(7, 4096, 1024, os.POSIX_FADV_DONTNEED)]


def test_page_cache_hints_invoke_fadvise_on_linux(monkeypatch, tmp_path):
  path = tmp_path / "day.tar.zst"
  path.write_bytes(b"z")
  dropped = []

  monkeypatch.setattr(sys, "platform", "linux")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._page_cache_hints_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._advise_drop_cache",
    lambda p: dropped.append(p),
  )
  drop_page_cache_for_paths(str(path))
  assert dropped == [str(path)]


def test_page_cache_hints_disabled_when_ini_off(monkeypatch, tmp_path):
  path = tmp_path / "day.tar.zst"
  path.write_bytes(b"z")
  open_calls = []

  monkeypatch.setattr(sys, "platform", "linux")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._page_cache_hints_enabled",
    lambda: False,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli.os.open",
    lambda *a, **k: open_calls.append(a) or 1,
  )
  drop_page_cache_for_paths(str(path))
  assert open_calls == []


def test_zstd_test_applies_page_cache_hints_on_linux(monkeypatch, tmp_path):
  zst_path = tmp_path / "probe.tar.zst"
  zst_path.write_bytes(b"not-real")

  sequential = []
  dropped = []

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._advise_sequential_read",
    lambda p: sequential.append(p),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._advise_drop_cache",
    lambda p: dropped.append(p),
  )

  def _fake_run(cmd, *args, **kwargs):
    return subprocess.CompletedProcess(cmd, 0)

  with patch(
    "hpcperfstats.dbload.lib.zstd_cli.subprocess.run", side_effect=_fake_run
  ):
    zstd_test(str(zst_path), 1)

  assert sequential == [str(zst_path)]
  assert dropped == [str(zst_path)]


def test_decompress_verifies_tmp_before_replace_no_pipe_preflight(
  monkeypatch,
  tmp_path,
):
  zst_path = tmp_path / "2024-01-02.tar.zst"
  tar_path = tmp_path / "2024-01-02.tar"
  zst_path.write_bytes(b"placeholder")

  pipe_calls = []
  verify_calls = []
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli.zstd_compressed_archive_pipe_readable",
    lambda *a, **k: pipe_calls.append(a) or True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._verify_uncompressed_tar_readable",
    lambda p: verify_calls.append(p) or True,
  )

  def _fake_decompress(
    compressed_path, output_path, thread_count, resume_offset=0
  ):
    with open(output_path, "wb") as f:
      f.write(b"tar-bytes")

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._decompress_to_path",
    _fake_decompress,
  )

  assert decompress_compressed_to_tar(
    str(zst_path),
    str(tar_path),
    1,
  )
  assert pipe_calls == []
  assert len(verify_calls) == 1
  assert verify_calls[0].endswith(".decomp.tmp")
  assert tar_path.is_file()


def test_decompress_tmp_verify_failure_skips_replace(monkeypatch, tmp_path):
  zst_path = tmp_path / "2024-01-03.tar.zst"
  tar_path = tmp_path / "2024-01-03.tar"
  zst_path.write_bytes(b"bad")

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._verify_uncompressed_tar_readable",
    lambda p: False,
  )

  def _fake_decompress(
    compressed_path, output_path, thread_count, resume_offset=0
  ):
    with open(output_path, "wb") as f:
      f.write(b"bad-tar")

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._decompress_to_path",
    _fake_decompress,
  )

  assert not decompress_compressed_to_tar(str(zst_path), str(tar_path), 1)
  assert not tar_path.is_file()
  assert zst_path.is_file()
  assert not (tmp_path / "2024-01-03.tar.decomp.tmp").exists()


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_decompress_compressed_to_tar_round_trip_keeps_zst(tmp_path):
  tar_path = tmp_path / "2024-01-02.tar"
  zst_path = tmp_path / "2024-01-02.tar.zst"
  member = tmp_path / "m.txt"
  member.write_text("ok")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="m.txt")
  zstd_compress_tar_to_file(str(tar_path), str(zst_path), 1, 6)
  tar_path.unlink()

  assert decompress_compressed_to_tar(str(zst_path), str(tar_path), 1)
  assert tar_path.is_file()
  assert zst_path.is_file()


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_decompress_compressed_to_tar_invalidates_members_pre_and_post(
  monkeypatch,
  tmp_path,
):
  """Successful sealed->tar restore must invalidate pre- and post-identity caches."""
  tar_path = tmp_path / "2024-01-04.tar"
  zst_path = tmp_path / "2024-01-04.tar.zst"
  member = tmp_path / "m.txt"
  member.write_text("ok")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="m.txt")
  zstd_compress_tar_to_file(str(tar_path), str(zst_path), 1, 6)
  tar_path.unlink()

  invalidated = []

  def _capture(path, **kw):
    invalidated.append((path, kw.get("reason")))

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers"
    ".invalidate_after_daily_tar_mutation",
    _capture,
  )

  assert decompress_compressed_to_tar(str(zst_path), str(tar_path), 1)
  assert invalidated == [
    (str(zst_path), "tar_restore_pre"),
    (str(tar_path), "tar_restore"),
  ]
  assert tar_path.is_file()
  assert zst_path.is_file()


def test_decompress_compressed_to_tar_failure_does_not_invalidate(
  monkeypatch,
  tmp_path,
):
  """Failed decompress must not touch membership caches."""
  zst_path = tmp_path / "2024-01-05.tar.zst"
  tar_path = tmp_path / "2024-01-05.tar"
  zst_path.write_bytes(b"not-valid-zst")
  invalidated = []

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers"
    ".invalidate_after_daily_tar_mutation",
    lambda path, **kw: invalidated.append((path, kw.get("reason"))),
  )

  assert not decompress_compressed_to_tar(str(zst_path), str(tar_path), 1)
  assert invalidated == []
  assert zst_path.is_file()
  assert not tar_path.is_file()


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_zstd_gzip_supported_when_zstd_on_path():
  assert zstd_gzip_supported() in (True, False)


def test_concurrent_decompress_compressed_to_tar_runs_one_zstd(
  monkeypatch, tmp_path
):
  import threading
  import time

  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
    set_process_archive_members_store,
  )

  day = "2026-06-02"
  zst_path = tmp_path / (f"{day}.tar.zst")
  tar_path = tmp_path / (f"{day}.tar")
  zst_path.write_bytes(b"zst")
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  set_process_archive_members_store(store)
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._verify_uncompressed_tar_readable",
    lambda p: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers"
    ".invalidate_after_daily_tar_mutation",
    lambda *a, **k: None,
  )
  decompress_calls = []
  hold = threading.Event()
  owner_started = threading.Event()

  def _slow_decompress(
    compressed_path, output_path, thread_count, resume_offset=0
  ):
    decompress_calls.append(output_path)
    owner_started.set()
    hold.wait(timeout=5)
    with open(output_path, "wb") as f:
      f.write(b"tar")

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._decompress_to_path",
    _slow_decompress,
  )
  results = [None, None]

  def _worker(idx):
    results[idx] = decompress_compressed_to_tar(
      str(zst_path),
      str(tar_path),
      1,
    )

  try:
    t0 = threading.Thread(target=_worker, args=(0,))
    t1 = threading.Thread(target=_worker, args=(1,))
    t0.start()
    assert owner_started.wait(timeout=2)
    t1.start()
    time.sleep(0.1)
    hold.set()
    t0.join(timeout=5)
    t1.join(timeout=5)
    assert decompress_calls == [str(tar_path) + ".decomp.tmp"]
    assert results.count(True) == 2
    assert tar_path.is_file()
  finally:
    set_process_archive_members_store(None)


def test_decompress_conflict_does_not_remove_tmp(monkeypatch, tmp_path):
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    try_acquire_daily_tar_restore,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
    set_process_archive_members_store,
  )

  day = "2026-06-02"
  zst_path = tmp_path / (f"{day}.tar.zst")
  tar_path = tmp_path / (f"{day}.tar")
  tmp_out = tmp_path / (f"{day}.tar.decomp.tmp")
  zst_path.write_bytes(b"zst")
  tmp_out.write_bytes(b"owner-in-progress")
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  set_process_archive_members_store(store)
  try:
    owner = try_acquire_daily_tar_restore(
      day,
      reason="missing_tar",
      caller="owner",
    )
    assert owner
    removes = []

    def _tracking_remove(path):
      removes.append(path)
      raise AssertionError("loser must not remove decomp.tmp")

    monkeypatch.setattr("os.remove", _tracking_remove)
    assert not decompress_compressed_to_tar(
      str(zst_path),
      str(tar_path),
      1,
      wait_for_other_owner=False,
    )
    assert removes == []
    assert tmp_out.read_bytes() == b"owner-in-progress"
  finally:
    set_process_archive_members_store(None)


def test_decompress_no_wait_returns_false_on_conflict(monkeypatch, tmp_path):
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    try_acquire_daily_tar_restore,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
    set_process_archive_members_store,
  )

  day = "2026-06-02"
  zst_path = tmp_path / (f"{day}.tar.zst")
  tar_path = tmp_path / (f"{day}.tar")
  zst_path.write_bytes(b"zst")
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  set_process_archive_members_store(store)
  try:
    assert try_acquire_daily_tar_restore(
      day,
      reason="missing_tar",
      caller="owner",
    )
    called = []
    monkeypatch.setattr(
      "hpcperfstats.dbload.lib.zstd_cli._decompress_to_path",
      lambda *a, **k: called.append(1),
    )
    assert not decompress_compressed_to_tar(
      str(zst_path),
      str(tar_path),
      1,
      wait_for_other_owner=False,
    )
    assert called == []
  finally:
    set_process_archive_members_store(None)


def test_decompress_uses_file_lock_when_store_unset(monkeypatch, tmp_path):
  import threading

  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  day = "2026-06-02"
  zst_path = tmp_path / (f"{day}.tar.zst")
  tar_path = tmp_path / (f"{day}.tar")
  zst_path.write_bytes(b"zst")
  set_process_archive_members_store(None)
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._verify_uncompressed_tar_readable",
    lambda p: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers"
    ".invalidate_after_daily_tar_mutation",
    lambda *a, **k: None,
  )
  calls = []
  hold = threading.Event()
  started = threading.Event()

  def _slow_decompress(
    compressed_path, output_path, thread_count, resume_offset=0
  ):
    calls.append(1)
    started.set()
    hold.wait(timeout=2)
    with open(output_path, "wb") as f:
      f.write(b"tar")

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._decompress_to_path",
    _slow_decompress,
  )
  results = []

  def _owner():
    results.append(
      decompress_compressed_to_tar(
        str(zst_path),
        str(tar_path),
        1,
      )
    )

  t = threading.Thread(target=_owner)
  t.start()
  assert started.wait(timeout=2)
  assert not decompress_compressed_to_tar(
    str(zst_path),
    str(tar_path),
    1,
    wait_for_other_owner=False,
  )
  hold.set()
  t.join(timeout=5)
  assert calls == [1]
  assert results == [True]


def test_decompress_compressed_to_tar_does_not_skip_empty_dest(
  monkeypatch,
  tmp_path,
):
  """Size-0 dest (mkstemp) must run decompress, not short-circuit as present."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  day = "2026-06-03"
  zst_path = tmp_path / (f"{day}.tar.zst")
  tar_path = tmp_path / (f"{day}.tar")
  zst_path.write_bytes(b"zst")
  tar_path.write_bytes(b"")
  set_process_archive_members_store(None)
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._verify_uncompressed_tar_readable",
    lambda p: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers"
    ".invalidate_after_daily_tar_mutation",
    lambda *a, **k: None,
  )
  called = []

  def _write_tmp(compressed_path, output_path, thread_count, resume_offset=0):
    del compressed_path, thread_count
    called.append(output_path)
    member = tmp_path / "m.txt"
    member.write_text("ok")
    with tarfile.open(output_path, "w") as tf:
      tf.add(str(member), arcname="m.txt")

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._decompress_to_path",
    _write_tmp,
  )
  assert decompress_compressed_to_tar(
    str(zst_path),
    str(tar_path),
    1,
  )
  assert called
  assert tar_path.stat().st_size > 0


def test_decompress_wait_owner_empty_dest_is_not_success(monkeypatch, tmp_path):
  """Waiter must not treat an empty dest left by the owner as restore success."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    try_acquire_daily_tar_restore,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
    set_process_archive_members_store,
  )

  day = "2026-06-04"
  zst_path = tmp_path / (f"{day}.tar.zst")
  tar_path = tmp_path / (f"{day}.tar")
  zst_path.write_bytes(b"zst")
  store = SyncTimedbArchiveMembersStore(str(tmp_path / "archive"))
  set_process_archive_members_store(store)
  try:
    assert try_acquire_daily_tar_restore(
      day,
      reason="missing_tar",
      caller="owner",
    )
    called = []
    monkeypatch.setattr(
      "hpcperfstats.dbload.lib.zstd_cli._decompress_to_path",
      lambda *a, **k: called.append(1),
    )

    def _wait(target_path, *, log_fn=None):
      del target_path, log_fn
      tar_path.write_bytes(b"")

    monkeypatch.setattr(
      "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord"
      ".wait_for_daily_tar_restore_before_populate",
      _wait,
    )
    assert not decompress_compressed_to_tar(
      str(zst_path),
      str(tar_path),
      1,
      wait_for_other_owner=True,
    )
    assert called == []
  finally:
    set_process_archive_members_store(None)


def _fake_slow_zstd(tmp_path, pidfile):
  """A zstd stand-in: writes a partial ``-o`` output, records its pid, sleeps."""
  script = tmp_path / "fake_zstd"
  script.write_text(
    f"#!{sys.executable}\n"
    "import os, sys, time\n"
    "a = sys.argv\n"
    "open(a[a.index('-o') + 1], 'wb').write(b'partial')\n"
    f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
    "time.sleep(60)\n"
  )
  script.chmod(0o755)
  return str(script)


def _set_shutdown_when(path, flag):
  """Set the process shutdown flag once ``path`` exists (a helper thread)."""
  import threading
  import time

  def _run():
    for _ in range(400):
      if os.path.exists(path):
        flag[0] = True
        return
      time.sleep(0.025)

  t = threading.Thread(target=_run, daemon=True)
  t.start()
  return t


def _pid_gone(pid: int) -> bool:
  """True when ``pid`` no longer runs (absent or a zombie awaiting reap)."""
  try:
    with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
      return fh.read().rsplit(")", 1)[1].split()[0] == "Z"
  except OSError:
    return True


@pytest.mark.skipif(not shutil.which("tar"), reason="tar not on PATH")
def test_seal_stops_on_shutdown_and_removes_tmp(monkeypatch, tmp_path):
  """The day_close seal compress stops on shutdown only; its temp goes.

  hpcperfstats02 2026-12-14: drain had no way to stop a multi-hour seal
  compress. The blocking compress (``_seal_one_daily_tar`` ->
  ``atomic_seal_tar_to_zst`` -> ``zstd_compress_tar_to_file`` with no
  ``tgz_archive_dir``) still never yields to ingest, but the shutdown flag
  kills zstd's process group and raises ``SubprocessStopped``; the seal's
  cleanup removes ``.tar.zst.tmp`` and the open ``.tar`` is untouched.
  """
  import hashlib
  import io

  from hpcperfstats.dbload.lib import (
    shutdown_utils,
    sync_timedb_archive_helpers as ah,
    sync_timedb_progress_io as pio,
    zstd_cli,
  )

  tar_path = str(tmp_path / "2026-01-02.tar")
  with tarfile.open(tar_path, "w") as tf:
    info = tarfile.TarInfo("c401/1767312000")
    info.size = 6
    tf.addfile(info, io.BytesIO(b"hello!"))
  before = hashlib.sha256(open(tar_path, "rb").read()).hexdigest()
  zst_path = tar_path + ".zst"
  pidfile = tmp_path / "zstd.pid"
  fake = _fake_slow_zstd(tmp_path, pidfile)
  monkeypatch.setattr(zstd_cli, "zstd_executable", lambda: fake)
  monkeypatch.setattr(shutdown_utils, "shutdown_requested", [False])
  _set_shutdown_when(str(pidfile), shutdown_utils.shutdown_requested)
  with pytest.raises(pio.SubprocessStopped):
    ah.atomic_seal_tar_to_zst(tar_path, zst_path, 1, 3, True, log_fn=None)
  assert not os.path.exists(zst_path + ".tmp")
  assert not os.path.exists(zst_path)
  assert hashlib.sha256(open(tar_path, "rb").read()).hexdigest() == before
  assert not ah.tar_seal_in_progress(tar_path)
  assert _pid_gone(int(pidfile.read_text()))


def _sealed_day(tmp_path, size=3 << 20):
  """Build ``<day>.tar`` (random member), seal it, return (tar, zst, bytes)."""
  tar_path = tmp_path / "2024-02-03.tar"
  zst_path = tmp_path / "2024-02-03.tar.zst"
  member = tmp_path / "m.bin"
  member.write_bytes(os.urandom(size))
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="m.bin")
  original = tar_path.read_bytes()
  zstd_compress_tar_to_file(str(tar_path), str(zst_path), 1, 3)
  tar_path.unlink()
  return tar_path, zst_path, original


def _write_sidecar(tmp, src, offset, **overrides):
  import json

  st = os.stat(src)
  doc = {
    "version": 1,
    "zst": {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino},
    "partial_ino": os.stat(tmp).st_ino,
    "durable_offset": offset,
  }
  doc.update(overrides)
  side = str(tmp).removesuffix(".tmp") + ".resume.json"
  with open(side, "w") as f:
    json.dump(doc, f)
  return side


def _spy_runner(monkeypatch):
  from hpcperfstats.dbload.lib import sync_timedb_progress_io as pio

  real = pio.run_subprocess_with_progress
  argvs = []

  def _spy(args, **kw):
    argvs.append((list(args), kw))
    return real(args, **kw)

  monkeypatch.setattr(pio, "run_subprocess_with_progress", _spy)
  return argvs


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_stopped_restore_resumes_from_its_durable_offset(tmp_path, monkeypatch):
  """hpcperfstats02 2026-12-14: a restart threw away 66 GB of a restore.

  A partial whose sidecar names the current .tar.zst and the partial's inode
  resumes: bytes past the durable offset are cut, the prefix is skipped and
  the rest appended, and the result is the original tar.
  """
  tar_path, zst_path, original = _sealed_day(tmp_path)
  tmp = tmp_path / "2024-02-03.tar.decomp.tmp"
  offset = 1 << 20
  tmp.write_bytes(original[:offset] + b"\x00garbage past the durable point")
  side = _write_sidecar(tmp, zst_path, offset)
  argvs = _spy_runner(monkeypatch)

  assert decompress_compressed_to_tar(str(zst_path), str(tar_path), 1)

  assert tar_path.read_bytes() == original
  assert not os.path.exists(side)
  assert not tmp.exists()
  restore_argv, restore_kw = argvs[0]
  assert restore_argv[:2] == ["bash", "-c"], restore_argv
  assert str(offset) in restore_argv
  assert restore_kw["progress_pid_fn"] is not None, (
    "the skip phase must count as progress (zstd written bytes)"
  )


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
@pytest.mark.parametrize(
  "override",
  [
    {"version": 99},
    {"partial_ino": -1},
    {"durable_offset": 10 << 20},
    {"zst": {"size": 1, "mtime_ns": 1, "ino": 1}},
  ],
)
def test_restore_restarts_from_zero_when_the_resume_point_does_not_match(
  tmp_path, monkeypatch, override
):
  tar_path, zst_path, original = _sealed_day(tmp_path)
  tmp = tmp_path / "2024-02-03.tar.decomp.tmp"
  tmp.write_bytes(b"\x01" * (1 << 20))
  side = _write_sidecar(tmp, zst_path, 1 << 20, **override)
  argvs = _spy_runner(monkeypatch)

  assert decompress_compressed_to_tar(str(zst_path), str(tar_path), 1)

  assert tar_path.read_bytes() == original
  assert argvs[0][0][0] != "bash", "a mismatched sidecar is not a resume point"
  assert not os.path.exists(side)


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_failed_resumed_verify_discards_the_partial_and_its_sidecar(
  tmp_path, monkeypatch
):
  tar_path, zst_path, original = _sealed_day(tmp_path)
  tmp = tmp_path / "2024-02-03.tar.decomp.tmp"
  tmp.write_bytes(original[: 1 << 20])
  side = _write_sidecar(tmp, zst_path, 1 << 20)
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._verify_uncompressed_tar_readable",
    lambda _p: False,
  )

  assert not decompress_compressed_to_tar(str(zst_path), str(tar_path), 1)

  assert not tmp.exists()
  assert not os.path.exists(side)
  assert zst_path.is_file()


def test_stopped_restore_keeps_the_partial_and_its_sidecar(
  tmp_path, monkeypatch
):
  from hpcperfstats.dbload.lib.sync_timedb_progress_io import SubprocessStopped

  tar_path = tmp_path / "2024-02-03.tar"
  zst_path = tmp_path / "2024-02-03.tar.zst"
  zst_path.write_bytes(b"z")
  tmp = tmp_path / "2024-02-03.tar.decomp.tmp"
  side = str(tmp).removesuffix(".tmp") + ".resume.json"

  def _stopped(compressed_path, output_path, thread_count, resume_offset=0):
    with open(output_path, "wb") as f:
      f.write(b"partial")
    with open(side, "w") as f:
      f.write("{}")
    raise SubprocessStopped("zstd_decompress", output_path)

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.zstd_cli._decompress_to_path", _stopped
  )
  with pytest.raises(SubprocessStopped):
    decompress_compressed_to_tar(str(zst_path), str(tar_path), 1)
  assert tmp.read_bytes() == b"partial"
  assert os.path.exists(side)


def test_checkpoint_fdatasyncs_before_it_records_the_durable_offset(
  tmp_path, monkeypatch
):
  import json

  from hpcperfstats.dbload.lib import zstd_cli as z

  zst = tmp_path / "2024-02-03.tar.zst"
  zst.write_bytes(b"z")
  tmp = tmp_path / "2024-02-03.tar.decomp.tmp"
  tmp.write_bytes(b"x" * 4096)
  side = tmp_path / "2024-02-03.tar.decomp.resume.json"
  order = []
  real_sync = os.fdatasync
  monkeypatch.setattr(z, "_RESUME_CHECKPOINT_BYTES", 1024)
  monkeypatch.setattr(
    os, "fdatasync", lambda fd: (order.append("sync"), real_sync(fd))[1]
  )
  real_write = z._write_resume_sidecar
  monkeypatch.setattr(
    z,
    "_write_resume_sidecar",
    lambda p, d: (
      order.append(("sidecar", d["durable_offset"])),
      real_write(p, d),
    ),
  )

  z._ResumeCheckpoint(str(tmp), str(zst), 0)(4096)

  assert order == ["sync", ("sidecar", 4096)]
  doc = json.loads(side.read_text())
  assert doc["partial_ino"] == tmp.stat().st_ino
  assert z.resume_offset(str(tmp), str(zst)) == 4096


def test_checkpoint_runs_after_the_poll_interval_with_few_bytes(
  tmp_path, monkeypatch
):
  from hpcperfstats.dbload.lib import zstd_cli as z

  zst = tmp_path / "2024-02-03.tar.zst"
  zst.write_bytes(b"z")
  tmp = tmp_path / "2024-02-03.tar.decomp.tmp"
  tmp.write_bytes(b"x" * 100)
  monkeypatch.setattr(z, "_RESUME_CHECKPOINT_POLLS", 3)
  cp = z._ResumeCheckpoint(str(tmp), str(zst), 0)
  cp(100)
  cp(100)
  assert z.resume_offset(str(tmp), str(zst)) == 0
  cp(100)
  assert z.resume_offset(str(tmp), str(zst)) == 100


def test_no_checkpoint_once_shutdown_is_requested(tmp_path, monkeypatch):
  from hpcperfstats.dbload.lib import (
    sync_timedb_progress_io as pio,
    zstd_cli as z,
  )

  zst = tmp_path / "2024-02-03.tar.zst"
  zst.write_bytes(b"z")
  tmp = tmp_path / "2024-02-03.tar.decomp.tmp"
  tmp.write_bytes(b"x" * 4096)
  monkeypatch.setattr(z, "_RESUME_CHECKPOINT_BYTES", 1)
  monkeypatch.setattr(pio, "shutdown_stop_requested", lambda: True)
  monkeypatch.setattr(
    os, "fdatasync", lambda fd: pytest.fail("no fdatasync while draining")
  )
  z._ResumeCheckpoint(str(tmp), str(zst), 0)(4096)
  assert z.resume_offset(str(tmp), str(zst)) == 0


def test_gz_source_never_resumes(tmp_path):
  from hpcperfstats.dbload.lib import zstd_cli as z

  gz = tmp_path / "2024-02-03.tar.gz"
  gz.write_bytes(b"g")
  tmp = tmp_path / "2024-02-03.tar.decomp.tmp"
  tmp.write_bytes(b"x" * 10)
  _write_sidecar(tmp, gz, 10)
  assert z.resume_offset(str(tmp), str(gz)) == 0

"""Regression: sync_timedb progress + idle kill; no internal wall soft-kill."""

from __future__ import annotations

import inspect
import signal
import subprocess
import time

import pytest

from hpcperfstats.dbload import sync_timedb as st
from hpcperfstats.dbload.lib import (
  conf_parser as cfg,
  multiprocessing_pool_health as mph,
  sync_timedb_ingest_timeout as ingest_timeout,
  sync_timedb_progress_io as progress_io,
)


def test_resolve_timeout_helpers_gone():
  """Wall soft-kill names are not importable."""
  for name in (
    "resolve_ingest_per_file_timeout_s",
    "resolve_ingest_per_file_timeout_for_size_bytes",
    "max_ingest_per_file_timeout_for_paths",
    "stall_abort_polls_for_paths",
    "stall_abort_polls_for_sealed_archives",
  ):
    assert not hasattr(ingest_timeout, name), name
  assert not hasattr(cfg, "get_sync_ingest_per_file_timeout_s")
  assert not hasattr(cfg, "get_sync_ingest_per_file_timeout_s_per_mib")
  assert not hasattr(cfg, "get_sync_pool_stall_abort_after_timeouts")


def test_stall_abort_polls_disabled_pool_reclaim():
  """Poll-count stall abort name is gone; recover has no exit-124 wall."""
  src = inspect.getsource(mph)
  assert "idle pool recover exceeded wall_s" not in src
  assert "recover_thread.join()" in src


def test_run_ingest_timed_idle_only_no_sigalrm(monkeypatch, tmp_path):
  """_run_ingest_timed must not arm wall SIGALRM / setitimer."""
  stats = tmp_path / "host.job"
  stats.write_text("x")
  armed = {"n": 0}

  def _boom(*_a, **_k):
    armed["n"] += 1
    raise AssertionError("setitimer must not arm for ingest wall")

  if hasattr(signal, "setitimer"):
    monkeypatch.setattr(signal, "setitimer", _boom)
  monkeypatch.setattr(cfg, "get_sync_ingest_stall_idle_s", lambda: 1800.0)
  assert st._run_ingest_timed(str(stats), "test", lambda: "ok") == "ok"
  assert armed["n"] == 0


def test_alive_alone_does_not_reset_idle(tmp_path):
  """Process liveness alone must not count as semantic progress."""
  marker = tmp_path / "out.bin"
  marker.write_bytes(b"")
  with pytest.raises(progress_io.ProgressIdleError):
    progress_io.run_subprocess_with_progress(
      ["sleep", "30"],
      progress_path=str(marker),
      stage="test_alive",
      metric="bytes",
      idle_s=0.4,
      poll_s=0.1,
    )


def test_byte_progress_resets_idle(tmp_path):
  """Growing progress_path allows complete past idle window."""
  out = tmp_path / "grow.bin"
  out.write_bytes(b"")
  script = tmp_path / "grow.py"
  script.write_text(
    "import time, pathlib\n"
    f"p = pathlib.Path({str(out)!r})\n"
    "for i in range(5):\n"
    "  p.write_bytes(b'x' * (i + 1))\n"
    "  time.sleep(0.25)\n",
  )
  result = progress_io.run_subprocess_with_progress(
    ["python3", str(script)],
    progress_path=str(out),
    stage="test_grow",
    metric="bytes",
    idle_s=0.8,
    poll_s=0.1,
  )
  assert result.returncode == 0


def test_append_to_tar_uses_progress_helper_not_timeout_3600():
  """Tar append copy fallback uses progress+idle kill; no absolute wall."""
  from hpcperfstats.dbload.lib import sync_timedb_tar_clone_append as tca

  src = inspect.getsource(tca._copy_range)
  assert "run_subprocess_with_progress" in src
  for body in (src, inspect.getsource(st._append_to_tar)):
    assert "timeout=3600" not in body
    assert "tar_timeout_s" not in body


def test_append_to_tar_idle_kill(monkeypatch, tmp_path):
  """Hung copy fallback with flat tar size raises a RuntimeError idle stall."""
  from hpcperfstats.dbload.lib import sync_timedb_tar_clone_append as tca

  monkeypatch.setattr(
    tca, "_clone_range", lambda *_a: (_ for _ in ()).throw(OSError(18, "EXDEV"))
  )
  tar_path = tmp_path / "day.tar"
  subprocess.run(
    ["tar", "cf", str(tar_path), "-T", "/dev/null"],
    check=True,
    capture_output=True,
  )
  member = tmp_path / "raw"
  member.write_text("payload")

  def _idle(*_a, **_k):
    raise progress_io.ProgressIdleError("idle", idle_s=1.0, path=str(tar_path))

  import hpcperfstats.dbload.lib.sync_timedb_progress_io as pio

  monkeypatch.setattr(pio, "run_subprocess_with_progress", _idle)
  with pytest.raises(RuntimeError, match="idle stall"):
    st._append_to_tar(str(tar_path), [str(member)])


def test_progress_sop_log_shape(capsys):
  """SOP log lines must include advancing=true|false and metric=."""
  progress_io.log_progress_sop(
    stage="tar_append",
    path="/daily/x.tar",
    advancing=False,
    idle_s=12.5,
    last_progress=1.0,
    metric="bytes",
    force=True,
  )
  out = capsys.readouterr().out
  assert "progress stage=tar_append" in out
  assert "advancing=false" in out
  assert "metric=bytes" in out


def test_arch_no_internal_wall_timers_append_and_ingest():
  """Architecture: no wall soft-kill on tar append / ingest timed bodies."""
  append_src = inspect.getsource(st._append_to_tar)
  timed_src = inspect.getsource(st._run_ingest_timed)
  assert "timeout=3600" not in append_src
  assert "setitimer" not in timed_src
  assert "signal.alarm" not in timed_src
  assert "signal.signal" not in timed_src
  assert not hasattr(ingest_timeout, "stall_abort_polls_for_paths")


class _FakeProc:
  """Popen stand-in that exits once the fake clock reaches ``end_t``."""

  def __init__(self, clock: dict, end_t: float) -> None:
    self._clock, self._end_t, self.pid = clock, end_t, 0

  def poll(self) -> int | None:
    return 0 if self._clock["t"] >= self._end_t else None

  def communicate(self) -> tuple[str, str]:
    return "", ""


def test_f2_row3_advancing_true_thinned_false_kept(monkeypatch):
  """F2 row 3: advancing=true at start, end and every 5 min; false at 30 s."""
  logs: list[str] = []
  clock = {"t": 0.0}
  monkeypatch.setattr(progress_io, "_progress_log_last_mono", {})
  monkeypatch.setattr(
    progress_io, "log_print", lambda msg, **_k: logs.append(msg)
  )
  monkeypatch.setattr(
    progress_io.subprocess,
    "Popen",
    lambda *_a, **_k: _FakeProc(clock, 1000.0),
  )
  monkeypatch.setattr(
    progress_io.time,
    "sleep",
    lambda s: clock.__setitem__("t", clock["t"] + s),
  )

  def _run(progress_fn) -> list[float]:
    logs.clear()
    progress_io.run_subprocess_with_progress(
      ["zstd"],
      progress_path="/d/x.tar.decomp.tmp",
      stage="zstd_decompress",
      idle_s=0.0,
      poll_s=1.0,
      progress_fn=progress_fn,
      clock=lambda: clock["t"],
    )
    return [float(ln.split("last_progress=")[1].split()[0]) for ln in logs]

  ticks = iter(range(1, 10**6))
  advancing = _run(lambda: next(ticks))
  assert all("advancing=true" in ln for ln in logs)
  assert advancing == [0.0, 300.0, 600.0, 900.0, 1000.0]
  clock["t"] = 0.0
  monkeypatch.setattr(
    progress_io.subprocess,
    "Popen",
    lambda *_a, **_k: _FakeProc(clock, 95.0),
  )
  _run(lambda: 7)
  idle = [float(ln.split("idle_s=")[1].split()[0]) for ln in logs]
  assert all("advancing=false" in ln for ln in logs)
  assert idle == [0.0, 30.0, 60.0, 90.0, 95.0]


def _pid_gone(pid: int) -> bool:
  """True when ``pid`` no longer runs (absent or a zombie awaiting reap)."""
  try:
    with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
      return fh.read().rsplit(")", 1)[1].split()[0] == "Z"
  except OSError:
    return True


def test_progress_stop_predicate_kills_process_group(tmp_path):
  """A set stop predicate kills the child's whole process group.

  hpcperfstats02 2026-12-14: drain could not stop a running restore, whose
  zstd runs in its own session (``start_new_session``), so supervisord's
  group kill never reached it and the stop outlived SIGKILL. The runner
  reads the stop predicate each poll (a flag, no timer), kills the group
  (grandchildren included) and raises ``SubprocessStopped``, which is not a
  ``ProgressIdleError`` (no stall) and not a ``RuntimeError`` (the restore
  failure handlers would delete the partial).
  """
  pidfile = tmp_path / "grandchild.pid"
  polls = {"n": 0}

  def _stop() -> bool:
    polls["n"] += 1
    return polls["n"] > 3 and pidfile.is_file()

  with pytest.raises(progress_io.SubprocessStopped) as raised:
    progress_io.run_subprocess_with_progress(
      ["sh", "-c", f"sleep 60 & echo $! > {pidfile}; wait"],
      stage="zstd_decompress",
      progress_path=str(tmp_path / "out"),
      idle_s=0.0,
      poll_s=0.05,
      stop_requested=_stop,
    )
  assert not isinstance(raised.value, (RuntimeError, OSError))
  assert raised.value.stage == "zstd_decompress"
  assert raised.value.reason == "shutdown"
  grandchild = int(pidfile.read_text())
  for _ in range(100):
    if _pid_gone(grandchild):
      break
    time.sleep(0.05)
  assert _pid_gone(grandchild)


def test_progress_stop_predicate_set_before_start_spawns_nothing(
  monkeypatch,
):
  """A stop predicate already true refuses to start the child at all."""

  def _no_popen(*_a, **_k):
    raise AssertionError("no child may start while stopping")

  monkeypatch.setattr(progress_io.subprocess, "Popen", _no_popen)
  with pytest.raises(progress_io.SubprocessStopped):
    progress_io.run_subprocess_with_progress(
      ["zstd"], stage="zstd_decompress", stop_requested=lambda: True
    )

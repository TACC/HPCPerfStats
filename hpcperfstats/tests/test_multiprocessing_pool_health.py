"""Regression tests for multiprocessing pool worker-death detection."""

import multiprocessing
import os
import time
from types import SimpleNamespace

import pytest

from hpcperfstats.dbload.lib import multiprocessing_pool_health as mph


def _reset_zombie_reap_observability():
  """Clear the module's waitpid / stall-poll / zombie-age log throttles."""
  mph._WAITPID_OSERROR_LOGGED_PIDS.clear()
  mph._ZOMBIE_FIRST_SEEN_MONO.clear()
  mph._last_stall_poll_fail_log_mono = 0.0


class _DeadWorker:
  pid = 4242
  exitcode = -9

  def is_alive(self):
    return False


class _RecycledWorker:
  def __init__(self, pid=4242):
    self.pid = pid
    self.exitcode = 0
    self._joined = False

  def is_alive(self):
    return False

  def join(self, timeout=None):
    del timeout
    self._joined = True


class _RecycledWorkerNoneExit:
  def __init__(self, pid=4242):
    self.pid = pid
    self.exitcode = None
    self._joined = False

  def is_alive(self):
    return False

  def join(self, timeout=None):
    del timeout
    self._joined = True


class _AliveWorker:
  def __init__(self, pid=4243):
    self.pid = pid
    self._joined = False

  def is_alive(self):
    return not self._joined

  def join(self, timeout=None):
    del timeout
    self._joined = True


def test_alive_pool_worker_count():
  pool = SimpleNamespace(_pool=[_DeadWorker(), _AliveWorker()])
  assert mph.alive_pool_worker_count(pool) == 1


def test_abort_if_pool_workers_dead_raises():
  pool = SimpleNamespace(_pool=[_DeadWorker()])
  with pytest.raises(mph.MultiprocessingWorkerExitError) as excinfo:
    mph.abort_if_pool_workers_dead(pool, context="test")
  assert excinfo.value.exit_code == 137
  assert excinfo.value.dead_pids == (4242,)


def test_abort_if_pool_workers_dead_log_does_not_claim_oom():
  pool = SimpleNamespace(_pool=[_DeadWorker()])
  with pytest.raises(mph.MultiprocessingWorkerExitError) as excinfo:
    mph.abort_if_pool_workers_dead(pool, context="test")
  message = str(excinfo.value)
  assert "likely OOM" not in message
  assert "no longer alive" in message


def test_hard_exit_pool_worker_error_uses_os_exit(monkeypatch):
  exit_codes = []
  logs = []
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.multiprocessing_pool_health.log_print",
    lambda msg, flush=False: logs.append(msg),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.multiprocessing_pool_health.os._exit",
    lambda code: exit_codes.append(code),
  )
  exc = mph.MultiprocessingPoolStallError(
    "pool imap stalled",
    dead_pids=(),
    context="sync_timedb ingest pool",
    exit_code=124,
  )
  mph.hard_exit_pool_worker_error(exc)
  assert exit_codes == [124]
  assert any("hard exit code=124" in line for line in logs)


def test_hard_exit_ghost_preserves_taskqueue_dead_likely_cause(monkeypatch):
  """Ghost fatals must not overlay diagnostics likely_cause=unknown."""
  exit_codes = []
  logs = []
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.multiprocessing_pool_health.log_print",
    lambda msg, flush=False: logs.append(msg),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.multiprocessing_pool_health.os._exit",
    lambda code: exit_codes.append(code),
  )
  exc = mph.MultiprocessingPoolStallError(
    "pool imap idle workers with pending async",
    dead_pids=[],
    context="idle_pool_ghost_inflight",
    exit_code=124,
    likely_cause="idle_pool_taskqueue_dead",
  )
  mph.hard_exit_pool_worker_error(exc)
  assert exit_codes == [124]
  joined = "\n".join(logs)
  assert "likely_cause=idle_pool_taskqueue_dead" in joined
  assert "likely_cause=unknown" not in joined


def test_handle_pool_worker_exit_fatal_hard_exits_without_terminate(
  monkeypatch,
):
  """Regression: production limbo when terminate ran before os._exit(124)."""
  import hpcperfstats.dbload.sync_timedb as st

  exit_codes = []
  touched = []

  class _HangingPool:
    def terminate(self):
      touched.append("terminate")
      time.sleep(3600)

    def close(self):
      touched.append("close")

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.multiprocessing_pool_health.log_print",
    lambda msg, flush=False: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.multiprocessing_pool_health.os._exit",
    lambda code: exit_codes.append(code),
  )
  exc = mph.MultiprocessingPoolStallError(
    "pool imap stalled",
    dead_pids=(),
    context="sync_timedb ingest pool",
    exit_code=124,
  )
  st._handle_pool_worker_exit_fatal(
    exc, ingest_pool=_HangingPool(), archive_pool=_HangingPool()
  )
  assert exit_codes == [124]
  assert touched == []


def test_abort_recycle_grace_tolerates_many_checks(monkeypatch):
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  pool = SimpleNamespace(_pool=[_RecycledWorker(), _AliveWorker()])
  for _ in range(20):
    mph.abort_if_pool_workers_dead(pool, context="recycle_test")


def _recycle_test_pool(*, dead_count=1, alive_count=20, pool_pad=0):
  workers = [_RecycledWorker(pid=1000 + i) for i in range(dead_count)]
  workers.extend(_AliveWorker(pid=5000 + i) for i in range(alive_count))
  workers.extend([None] * pool_pad)
  return SimpleNamespace(_pool=workers)


def test_abort_recycle_20_of_21_alive_no_fatal(monkeypatch):
  """July-08 display signature: 20 alive, 1 dead recycle, 21 materialized."""
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  pool = _recycle_test_pool(dead_count=1, alive_count=20)
  ctx = {"expected_pool_workers": 24}
  mph.abort_if_pool_workers_dead(
    pool,
    context="sync_timedb ingest chunk",
    pool_health_context=ctx,
  )
  assert not any(
    "ERROR: pool worker death diagnostics" in line for line in logs
  )
  assert any("pool worker recycle in progress" in line for line in logs)


def test_abort_recycle_24_cap_20_alive_one_dead_no_fatal(monkeypatch):
  """Reproduces July-08 fatal: process_cap 24, 20 alive, 1 dead, pool below cap."""
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  pool = _recycle_test_pool(dead_count=1, alive_count=20)
  ctx = {"expected_pool_workers": 24}
  mph.abort_if_pool_workers_dead(
    pool,
    context="sync_timedb ingest chunk",
    pool_health_context=ctx,
  )
  assert not any(
    "ERROR: pool worker death diagnostics" in line for line in logs
  )


def test_abort_recycle_22_pool_19_alive_three_dead_no_fatal(monkeypatch):
  """July-08 tolerated poll: 19 alive, 3 dead recycle, 22 materialized."""
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  pool = _recycle_test_pool(dead_count=3, alive_count=19)
  ctx = {"expected_pool_workers": 24}
  mph.abort_if_pool_workers_dead(
    pool,
    context="sync_timedb ingest chunk",
    pool_health_context=ctx,
  )
  assert not any(
    "ERROR: pool worker death diagnostics" in line for line in logs
  )


def test_abort_recycle_spawn_gap_raw_pool_len_no_fatal(monkeypatch):
  """Raw _pool longer than materialized workers during replacement spawn."""
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  pool = _recycle_test_pool(dead_count=1, alive_count=20, pool_pad=1)
  mph.abort_if_pool_workers_dead(pool, context="spawn_gap")


def test_abort_recycle_consecutive_different_pids_no_fatal(monkeypatch):
  """Reproduces hpcperfstats03: grace 1/2, 2/2, then third PID must not fatal."""
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )

  def pool_with_one_dead(dead_pid, alive_count=15):
    workers = [_RecycledWorker(pid=dead_pid)]
    workers.extend(_AliveWorker(pid=6000 + i) for i in range(alive_count))
    return SimpleNamespace(_pool=workers)

  mph.abort_if_pool_workers_dead(
    pool_with_one_dead(1173), context="sync_timedb ingest chunk"
  )
  mph.abort_if_pool_workers_dead(
    pool_with_one_dead(1500), context="sync_timedb ingest chunk"
  )
  mph.abort_if_pool_workers_dead(
    pool_with_one_dead(1765), context="sync_timedb ingest chunk"
  )
  assert not any(
    "ERROR: pool worker death diagnostics" in line for line in logs
  )
  assert any("dead_pid=1765" in line for line in logs)


def test_abort_recycle_many_rapid_checks_no_fatal(monkeypatch):
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  pool = SimpleNamespace(_pool=[_RecycledWorker(), _AliveWorker()])
  for _ in range(25):
    mph.abort_if_pool_workers_dead(pool, context="rapid")


def test_abort_recycle_stuck_replacements_fatal(monkeypatch):
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  dead_workers = [_RecycledWorker(pid=100 + i) for i in range(4)]
  pool = SimpleNamespace(_pool=dead_workers)
  with pytest.raises(mph.MultiprocessingWorkerExitError) as excinfo:
    mph.abort_if_pool_workers_dead(pool, context="stuck")
  assert excinfo.value.likely_cause == "recycle_stuck"
  assert excinfo.value.exit_code == 137


def test_abort_recycle_slow_spawn_warn_not_fatal(monkeypatch):
  mono = [1000.0]

  def fake_monotonic():
    return mono[0]

  monkeypatch.setattr(mph.time, "monotonic", fake_monotonic)
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 10.0,
  )
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  pool = SimpleNamespace(_pool=[_RecycledWorker(), _AliveWorker()])
  mph.abort_if_pool_workers_dead(pool, context="slow")
  mono[0] += 15.0
  mph.abort_if_pool_workers_dead(pool, context="slow")
  assert any("WARN: pool worker recycle slow" in line for line in logs)
  assert not any(
    "ERROR: pool worker death diagnostics" in line for line in logs
  )


def test_abort_recycle_exitcode_none_grace(monkeypatch):
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  pool = SimpleNamespace(_pool=[_RecycledWorkerNoneExit(), _AliveWorker()])
  ctx = {"maxtasksperchild": 1}
  mph.abort_if_pool_workers_dead(
    pool, context="none_exit", pool_health_context=ctx
  )
  mph.abort_if_pool_workers_dead(
    pool, context="none_exit", pool_health_context=ctx
  )


def test_abort_recycle_grace_reaps_dead_worker_pids(monkeypatch):
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  waitpids = []

  def _waitpid(pid, flags):
    waitpids.append((pid, flags))
    return (pid, 0)

  monkeypatch.setattr(mph.os, "waitpid", _waitpid)
  recycled = _RecycledWorker()
  pool = SimpleNamespace(_pool=[recycled, _AliveWorker()])
  mph.abort_if_pool_workers_dead(pool, context="recycle_reap")
  assert recycled._joined is True
  assert any(pid == 4242 for pid, _flags in waitpids)


def test_abort_recycle_grace_reaps_zombie_children(monkeypatch):
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  zombie_calls = []
  warn_calls = []

  def _reap_zombies(*, context=""):
    zombie_calls.append(context)
    return []

  def _warn(*, context=""):
    warn_calls.append(context)

  monkeypatch.setattr(mph, "reap_zombie_children_of_self", _reap_zombies)
  monkeypatch.setattr(mph, "warn_unreaped_zombie_children", _warn)
  pool = SimpleNamespace(_pool=[_RecycledWorker(), _AliveWorker()])
  mph.abort_if_pool_workers_dead(pool, context="recycle_zombie")
  assert zombie_calls == ["recycle_zombie"]
  assert warn_calls == ["recycle_zombie"]


def test_warn_unreaped_zombie_children_logs_when_zombies_remain(monkeypatch):
  logs = []
  _reset_zombie_reap_observability()
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  monkeypatch.setattr(
    mph, "_iter_zombie_child_pids", lambda: iter([111, 222, 333])
  )
  mph.warn_unreaped_zombie_children(context="unit_warn")
  assert any(
    "WARN: unreaped zombie children context=unit_warn count=3" in line
    for line in logs
  )
  assert any("max_age_s=" in line for line in logs)
  assert any("sample_age_s=" in line for line in logs)


def test_warn_unreaped_zombie_children_escalates_to_error_past_threshold(
  monkeypatch,
):
  logs = []
  _reset_zombie_reap_observability()
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  monkeypatch.setattr(mph, "_iter_zombie_child_pids", lambda: iter([555]))
  mono = {"t": 1000.0}
  monkeypatch.setattr(mph.time, "monotonic", lambda: mono["t"])
  mph.warn_unreaped_zombie_children(context="age_warn")
  assert any(line.startswith("WARN: unreaped zombie children") for line in logs)
  logs.clear()
  mono["t"] = 1061.0
  mph.warn_unreaped_zombie_children(context="age_error")
  assert any(
    line.startswith("ERROR: unreaped zombie children context=age_error")
    and "max_age_s=61.0" in line
    for line in logs
  )


def test_reap_pool_worker_pids_survives_is_alive_value_error(monkeypatch):
  """Closed Process.is_alive() must not abort pool reap (RC-1)."""
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )

  class _ClosedWorker:
    pid = 7777

    def is_alive(self):
      raise ValueError("process object is closed")

    def join(self, timeout=None):
      del timeout

  waitpids = []

  def _waitpid(pid, flags):
    waitpids.append(pid)
    return (pid, 0)

  monkeypatch.setattr(mph.os, "waitpid", _waitpid)
  pool = SimpleNamespace(_pool=[_ClosedWorker()])
  reaped = mph.reap_pool_worker_pids(pool, context="closed_proc")
  assert reaped == [7777]
  assert waitpids == [7777]


def test_reap_pool_worker_pids_survives_is_alive_assertion_error(monkeypatch):
  """Foreign Process.is_alive() AssertionError must not abort pool reap."""

  class _ForeignWorker:
    pid = 8888

    def is_alive(self):
      raise AssertionError("can only test a child process")

    def join(self, timeout=None):
      del timeout

  waitpids = []

  def _waitpid(pid, flags):
    waitpids.append(pid)
    return (pid, 0)

  monkeypatch.setattr(mph.os, "waitpid", _waitpid)
  pool = SimpleNamespace(_pool=[_ForeignWorker()])
  assert mph.reap_pool_worker_pids(pool, context="foreign_proc") == [8888]


def test_waitpid_oserror_logs_errno_once_per_pid(monkeypatch):
  logs = []
  _reset_zombie_reap_observability()
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )

  def _waitpid(pid, flags):
    del flags
    err = OSError("boom")
    err.errno = 10
    raise err

  monkeypatch.setattr(mph.os, "waitpid", _waitpid)
  assert mph._waitpid_pid_nonblocking(424242, timeout_s=0) is False
  assert mph._waitpid_pid_nonblocking(424242, timeout_s=0) is False
  matches = [
    line for line in logs if "WARN: waitpid failed pid=424242 errno=10" in line
  ]
  assert len(matches) == 1


def test_imap_sliding_window_logs_stall_poll_failure(monkeypatch):
  """A raising on_stall_poll is logged (throttled WARN), never swallowed."""
  import threading

  logs = []
  _reset_zombie_reap_observability()
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: False)

  def _boom(*_a, **_k):
    raise RuntimeError("stall poll boom")

  pool = _ManualPool()
  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    ["slow0"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    context="archive_finalize",
    on_stall_poll=_boom,
  )
  results = []
  thread = threading.Thread(target=lambda: results.extend(gen), daemon=True)
  thread.start()
  warn = "WARN: on_stall_poll failed context=archive_finalize err=RuntimeError"
  deadline = time.monotonic() + 2.0
  while time.monotonic() < deadline and not any(warn in m for m in logs):
    time.sleep(0.01)
  for ar in list(pool.inflight):
    ar.finish()
  thread.join(timeout=2.0)
  assert results == ["slow0"]
  assert sum(warn in line for line in logs) == 1


def test_read_proc_stat_fields_survives_non_ascii_comm(monkeypatch, tmp_path):
  """Non-ASCII comm must not abort a /proc census (RC-4)."""
  proc_root = tmp_path / "proc"
  bad_pid = proc_root / "90001"
  good_pid = proc_root / "90002"
  bad_pid.mkdir(parents=True)
  good_pid.mkdir(parents=True)
  # Craft a stat line with non-ascii bytes in comm; bytes reader must survive.
  (bad_pid / "stat").write_bytes(
    b"90001 (bad\xffcomm) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0\n"
  )
  self_pid = os.getpid()
  (good_pid / "stat").write_bytes(
    (
      f"90002 (zombie) Z {self_pid} 1 1 0 -1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0\n"
    ).encode("ascii")
  )

  real_listdir = mph.os.listdir
  real_open = open

  def _listdir(path):
    if path == "/proc":
      return ["90001", "90002", str(self_pid)]
    return real_listdir(path)

  def _open(path, *args, **kwargs):
    path_s = str(path)
    if path_s.startswith("/proc/") and path_s.endswith("/stat"):
      pid = path_s.split("/")[2]
      mapped = proc_root / pid / "stat"
      return real_open(mapped, *args, **kwargs)
    return real_open(path, *args, **kwargs)

  monkeypatch.setattr(mph.os, "listdir", _listdir)
  monkeypatch.setattr("builtins.open", _open)
  # utf-8 replace keeps state/ppid parseable after the closing paren.
  assert mph._read_proc_stat_fields(90001) == ("S", 1)
  assert list(mph._iter_zombie_child_pids()) == [90002]


def test_iter_zombie_child_pids_skips_unreadable_and_continues(
  monkeypatch, tmp_path
):
  proc_root = tmp_path / "proc"
  zombie = proc_root / "91001"
  zombie.mkdir(parents=True)
  self_pid = os.getpid()
  (zombie / "stat").write_bytes(
    (
      f"91001 (z) Z {self_pid} 1 1 0 -1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0\n"
    ).encode("ascii")
  )
  real_open = open

  def _listdir(path):
    if path == "/proc":
      return ["91000", "91001"]
    raise OSError("unexpected")

  def _open(path, *args, **kwargs):
    path_s = str(path)
    if path_s == "/proc/91000/stat":
      raise OSError("gone")
    if path_s == "/proc/91001/stat":
      return real_open(zombie / "stat", *args, **kwargs)
    return real_open(path, *args, **kwargs)

  monkeypatch.setattr(mph.os, "listdir", _listdir)
  monkeypatch.setattr("builtins.open", _open)
  assert list(mph._iter_zombie_child_pids()) == [91001]


def test_reap_pool_worker_pids_logs_reaped(monkeypatch):
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  waitpids = []

  def _waitpid(pid, flags):
    waitpids.append(pid)
    return (pid, 0)

  monkeypatch.setattr(mph.os, "waitpid", _waitpid)
  pool = SimpleNamespace(_pool=[_RecycledWorker()])
  reaped = mph.reap_pool_worker_pids(pool, context="unit")
  assert reaped == [4242]
  assert any("Pool worker reap context=unit" in line for line in logs)


def test_abort_archive_recycle_healthy_beside_ingest_pool(monkeypatch):
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  ingest_pool = SimpleNamespace(_pool=[_AliveWorker()])
  archive_pool = SimpleNamespace(_pool=[_RecycledWorker(), _AliveWorker()])
  mph.abort_if_pool_workers_dead(
    archive_pool,
    context="archive_recycle",
    pool_health_context={
      "ingest_pool": ingest_pool,
      "archive_pool": archive_pool,
    },
  )


def test_reap_zombie_children_of_self_waitpids_state_z(monkeypatch):
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  monkeypatch.setattr(
    mph, "_iter_zombie_child_pids", lambda: iter([99901, 99902])
  )
  waitpids = []

  def _waitpid(pid, flags):
    waitpids.append(pid)
    return (pid, 0)

  monkeypatch.setattr(mph.os, "waitpid", _waitpid)
  reaped = mph.reap_zombie_children_of_self(context="unit_z")
  assert reaped == [99901, 99902]
  assert waitpids == [99901, 99902]
  assert any("Zombie child reap context=unit_z" in line for line in logs)


def test_abort_recycle_grace_logs_info_not_error(monkeypatch):
  monkeypatch.setattr(
    mph,
    "get_sync_pool_worker_recycle_grace_seconds",
    lambda: 60.0,
  )
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  pool = SimpleNamespace(_pool=[_RecycledWorker(), _AliveWorker()])
  mph._reset_recycle_tracking(pool)
  mph.abort_if_pool_workers_dead(pool, context="recycle_log")
  assert any("INFO: pool worker recycle in progress" in line for line in logs)
  assert any("grace_deadline_s=" in line for line in logs)
  assert not any(
    "ERROR: pool worker death diagnostics" in line for line in logs
  )


def test_abort_sigkill_logs_diagnostics_with_non_cgroup_hint(monkeypatch):
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, **kwargs: logs.append(str(msg))
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.read_cgroup_memory_events",
    lambda: {"oom_kill": 0},
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.read_cgroup_memory_current_bytes",
    lambda: 33205403648,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.read_cgroup_memory_max_bytes",
    lambda: 137438953472,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.format_tree_rss_breakdown_mb",
    lambda *a, **k: {
      "tree_total_mb": 31.0,
      "supervisor_mb": 1.0,
      "ingest_pool_mb": 20.0,
      "archive_pool_mb": 5.0,
    },
  )
  pool = SimpleNamespace(_pool=[_DeadWorker()])
  with pytest.raises(mph.MultiprocessingWorkerExitError) as excinfo:
    mph.abort_if_pool_workers_dead(pool, context="sigkill_test")
  assert excinfo.value.likely_cause == "sigkill_non_cgroup"
  assert any("ERROR: pool worker death diagnostics" in line for line in logs)
  assert any("likely_cause=sigkill_non_cgroup" in line for line in logs)


def test_abort_sigkill_with_cgroup_oom_reports_sigkill(monkeypatch):
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.read_cgroup_memory_events",
    lambda: {"oom_kill": 3},
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.read_cgroup_memory_current_bytes",
    lambda: 100,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.read_cgroup_memory_max_bytes",
    lambda: 1000,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.format_tree_rss_breakdown_mb",
    lambda *a, **k: {
      "tree_total_mb": 1.0,
      "supervisor_mb": 1.0,
      "ingest_pool_mb": 0.0,
      "archive_pool_mb": 0.0,
    },
  )
  pool = SimpleNamespace(_pool=[_DeadWorker()])
  with pytest.raises(mph.MultiprocessingWorkerExitError) as excinfo:
    mph.abort_if_pool_workers_dead(pool, context="cgroup_oom")
  assert excinfo.value.likely_cause == "sigkill"


def test_describe_dead_pool_workers_includes_in_flight_sample(monkeypatch):
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.read_cgroup_memory_events",
    lambda: {"oom_kill": 0},
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.read_cgroup_memory_current_bytes",
    lambda: 0,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.read_cgroup_memory_max_bytes",
    lambda: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.process_memory.format_tree_rss_breakdown_mb",
    lambda *a, **k: {
      "tree_total_mb": 0.0,
      "supervisor_mb": 0.0,
      "ingest_pool_mb": 0.0,
      "archive_pool_mb": 0.0,
    },
  )
  pool = SimpleNamespace(_pool=[_RecycledWorker(), _AliveWorker()])
  diag = mph.describe_dead_pool_workers(
    pool,
    pool_health_context={"in_flight_sample": ["/pending/a"]},
  )
  assert diag["in_flight_sample"] == ["/pending/a"]
  assert diag["likely_cause"] == "recycle"


class _ManualAsyncResult:
  def __init__(self, pool, fn, path):
    self._pool = pool
    self._fn = fn
    self._path = path
    self._ready = False
    self._result = None
    pool.inflight[self] = path
    pool.peak = max(pool.peak, len(pool.inflight))
    pool.submit_count += 1

  def ready(self):
    return self._ready

  def get(self, timeout=None):
    del timeout
    if not self._ready:
      raise multiprocessing.TimeoutError()
    return self._result

  def finish(self):
    self._result = self._fn(self._path)
    self._ready = True
    self._pool.inflight.pop(self, None)


class _ManualPool:
  def __init__(self):
    self.inflight = {}
    self.peak = 0
    self.submit_count = 0
    self._pool = [_AliveWorker()]

  def apply_async(self, fn, args=()):
    return _ManualAsyncResult(self, fn, args[0])


def test_imap_sliding_window_watch_pool_refills_before_prior_batch_drains():
  import threading

  pool = _ManualPool()
  paths = [
    "slow0",
    "fast1",
    "fast2",
    "fast3",
    "slow4",
    "fast5",
    "fast6",
    "fast7",
  ]
  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    paths,
    max_inflight=4,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 10000,
    context="test_sliding_refill",
  )
  results = []
  errors = []

  def consumer():
    try:
      for item in gen:
        results.append(item)
    except Exception as exc:
      errors.append(exc)

  thread = threading.Thread(target=consumer, daemon=True)
  thread.start()
  deadline = time.monotonic() + 2.0
  while pool.submit_count < 4 and time.monotonic() < deadline:
    time.sleep(0.005)
  assert pool.submit_count == 4
  fast_first_batch = [
    ar for ar, path in pool.inflight.items() if path.startswith("fast")
  ]
  assert len(fast_first_batch) == 3
  for ar in fast_first_batch:
    ar.finish()
  deadline = time.monotonic() + 2.0
  while pool.submit_count < 7 and time.monotonic() < deadline:
    time.sleep(0.005)
  assert pool.submit_count >= 7
  assert pool.peak == 4
  deadline = time.monotonic() + 5.0
  while len(results) < len(paths) and time.monotonic() < deadline:
    for ar in list(pool.inflight):
      ar.finish()
    time.sleep(0.01)
  thread.join(timeout=2.0)
  assert not errors
  assert sorted(results) == sorted(paths)


def test_imap_sliding_window_watch_pool_peak_concurrency():
  pool = _ManualPool()
  paths = [f"path{i}" for i in range(20)]
  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    paths,
    max_inflight=4,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 10000,
  )
  results = []
  import threading

  def consumer():
    for item in gen:
      results.append(item)

  thread = threading.Thread(target=consumer, daemon=True)
  thread.start()
  time.sleep(0.02)
  assert pool.peak == 4
  deadline = time.monotonic() + 2.0
  while (
    pool.inflight or len(results) < len(paths)
  ) and time.monotonic() < deadline:
    for ar in list(pool.inflight):
      ar.finish()
    time.sleep(0.005)
  thread.join(timeout=2.0)
  assert len(results) == len(paths)
  assert pool.peak == 4


def test_imap_sliding_window_recomputes_stall_abort_for_in_flight(monkeypatch):
  """Polls_fn still consulted; wall abort stays 0 when the helper returns 0."""
  del monkeypatch
  recorded = []

  def _polls_fn(in_flight):
    recorded.append((list(in_flight), 0))
    return 0

  pool = _ManualPool()
  paths = ["large0", "small1", "small2", "small3"]
  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    paths,
    max_inflight=2,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=_polls_fn,
  )
  import threading

  thread = threading.Thread(target=lambda: list(gen), daemon=True)
  thread.start()
  time.sleep(0.02)
  assert recorded
  assert all(polls == 0 for _paths, polls in recorded)
  for ar in list(pool.inflight):
    ar.finish()
  thread.join(timeout=2.0)


def test_sliding_window_supplements_sub_1g_when_giants_in_flight():
  pool = _ManualPool()
  chunk_paths = ["giant0", "giant1"]
  supplement_calls = []

  def _supplement(slots_needed, in_flight):
    supplement_calls.append((slots_needed, list(in_flight)))
    if not any(path.startswith("giant") for path in in_flight):
      return []
    return [f"tail{i}" for i in range(slots_needed)]

  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    chunk_paths,
    max_inflight=4,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 10000,
    supplement_paths_fn=_supplement,
  )
  import threading

  thread = threading.Thread(target=lambda: list(gen), daemon=True)
  thread.start()
  deadline = time.monotonic() + 2.0
  while pool.submit_count < 4 and time.monotonic() < deadline:
    time.sleep(0.005)
  assert pool.submit_count == 4
  assert supplement_calls
  dispatched = set(pool.inflight.values())
  assert "tail0" in dispatched
  assert "tail1" in dispatched
  for ar in list(pool.inflight):
    ar.finish()
  deadline = time.monotonic() + 2.0
  while pool.submit_count < 4 and time.monotonic() < deadline:
    time.sleep(0.005)
  thread.join(timeout=2.0)


def test_supplement_fills_idle_slot_while_chunk_path_remains_in_flight():
  pool = _ManualPool()
  paths = ["chunk0", "chunk1", "chunk2", "chunk3"]
  supplement_calls = []

  def _supplement(slots_needed, in_flight):
    supplement_calls.append((slots_needed, list(in_flight)))
    return ["tail0"]

  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    paths,
    max_inflight=2,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 10000,
    supplement_paths_fn=_supplement,
  )
  import threading

  results = []

  def consumer():
    for item in gen:
      results.append(item)

  thread = threading.Thread(target=consumer, daemon=True)
  thread.start()
  time.sleep(0.02)
  assert pool.submit_count == 2
  assert supplement_calls == []
  deadline = time.monotonic() + 2.0
  while len(results) < len(paths) + 1 and time.monotonic() < deadline:
    for ar in list(pool.inflight):
      ar.finish()
    time.sleep(0.01)
  thread.join(timeout=2.0)
  assert sorted(results) == sorted([*paths, "tail0"])


def test_supplement_duplicate_only_does_not_busy_spin():
  """Duplicate-suppressed supplement paths must exit refill, not spin forever."""
  pool = _ManualPool()
  paths = ["chunk0"]
  calls = {"n": 0}

  def _supplement(slots_needed, in_flight):
    del slots_needed
    calls["n"] += 1
    # Always offer a path already in flight -> dispatch suppressed.
    return list(in_flight)[:1] or ["chunk0"]

  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    paths,
    max_inflight=2,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 10000,
    supplement_paths_fn=_supplement,
  )
  import threading

  results = []

  def consumer():
    for item in gen:
      results.append(item)

  thread = threading.Thread(target=consumer, daemon=True)
  thread.start()
  deadline = time.monotonic() + 2.0
  while not results and time.monotonic() < deadline:
    for ar in list(pool.inflight):
      ar.finish()
    time.sleep(0.01)
  thread.join(timeout=2.0)
  assert results == ["chunk0"]
  assert calls["n"] < 50


def test_supplement_requires_giant_in_flight():
  pool = _ManualPool()
  chunk_paths = ["small0", "small1"]
  supplement_calls = []

  def _supplement(slots_needed, in_flight):
    supplement_calls.append((slots_needed, list(in_flight)))
    return ["tail0"]

  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    chunk_paths,
    max_inflight=4,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 10000,
    supplement_paths_fn=lambda slots, in_flight: (
      _supplement(slots, in_flight)
      if any(path.startswith("giant") for path in in_flight)
      else []
    ),
  )
  import threading

  thread = threading.Thread(target=lambda: list(gen), daemon=True)
  thread.start()
  deadline = time.monotonic() + 2.0
  while pool.submit_count < 2 and time.monotonic() < deadline:
    time.sleep(0.005)
  assert supplement_calls == []
  for ar in list(pool.inflight):
    ar.finish()
  thread.join(timeout=2.0)


def test_imap_sliding_window_waits_for_slow_in_flight():
  import threading

  pool = _ManualPool()
  paths = ["giant0"]
  finished = {"done": False}

  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    paths,
    max_inflight=2,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
  )

  def consumer():
    list(gen)
    finished["done"] = True

  thread = threading.Thread(target=consumer, daemon=True)
  thread.start()
  time.sleep(0.05)
  assert finished["done"] is False
  assert len(pool.inflight) == 1
  for ar in list(pool.inflight):
    ar.finish()
  thread.join(timeout=2.0)
  assert finished["done"] is True


def test_pool_workers_all_idle_false_when_wchan_unavailable(monkeypatch):
  pool = SimpleNamespace(_pool=[_AliveWorker()])
  monkeypatch.setattr(mph, "read_process_wchan", lambda _pid: None)
  assert mph.pool_workers_all_idle(pool) is False


def test_pool_workers_all_idle_true_for_futex_wchan(monkeypatch):
  pool = SimpleNamespace(_pool=[_AliveWorker()])
  monkeypatch.setattr(
    mph, "read_process_wchan", lambda _pid: "futex_wait_queue"
  )
  assert mph.pool_workers_all_idle(pool) is True


def test_pool_workers_all_idle_false_when_worker_running(monkeypatch):
  pool = SimpleNamespace(_pool=[_AliveWorker()])
  monkeypatch.setattr(mph, "read_process_wchan", lambda _pid: "0")
  assert mph.pool_workers_all_idle(pool) is False


def test_idle_pool_ghost_abort_polls_clamped():
  assert mph.idle_pool_ghost_abort_polls(10000) == 120
  assert mph.idle_pool_ghost_abort_polls(100) == 12
  assert mph.idle_pool_ghost_abort_polls(200) == 12


def test_imap_sliding_window_idle_pool_ghost_fatal(monkeypatch):
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 3)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 0)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  pool = _ManualPool()
  paths = ["ghost_path"]
  ghost_fatal = {"called": False, "paths": None}

  def on_fatal(pending_paths):
    ghost_fatal["called"] = True
    ghost_fatal["paths"] = list(pending_paths)

  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    paths,
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_ghost_fatal=on_fatal,
  )
  with pytest.raises(mph.MultiprocessingPoolStallError) as excinfo:
    list(gen)
  assert excinfo.value.context == mph._IDLE_POOL_GHOST_CONTEXT
  assert excinfo.value.exit_code == 124
  assert "idle workers with pending async" in str(excinfo.value)
  assert ghost_fatal["called"] is True
  assert ghost_fatal["paths"] == ["ghost_path"]


class _OrphanAsyncResult:
  """Simulates worker success lost from the result queue (ready() false, get(0) works)."""

  def __init__(self, pool, fn, path):
    self._pool = pool
    self._fn = fn
    self._path = path
    self._result = fn(path)
    pool.inflight[self] = path
    pool.peak = max(pool.peak, len(pool.inflight))
    pool.submit_count += 1

  def ready(self):
    return False

  def get(self, timeout=None):
    if timeout == 0:
      return self._result
    raise multiprocessing.TimeoutError()


def test_try_collect_async_result_without_ready():
  pool = _ManualPool()
  ar = _OrphanAsyncResult(pool, lambda p: p, "orphan_path")
  assert ar.ready() is False
  assert mph.try_collect_async_result(ar) == "orphan_path"


def test_reconcile_idle_pending_async_collects_orphan():
  pool = _ManualPool()
  pending = {_OrphanAsyncResult(pool, lambda p: p, "p1"): "p1"}
  collected, redispatched = mph.reconcile_idle_pending_async(
    pool,
    pending,
    lambda path: path,
  )
  assert redispatched == 0
  assert collected == [("p1", "p1")]
  assert not pending


def test_reconcile_idle_pending_async_redispatches_stale():
  pool = _ManualPool()
  stale = _ManualAsyncResult(pool, lambda p: p, "stale_path")
  pending = {stale: "stale_path"}
  redispatch_paths = []

  collected, redispatched = mph.reconcile_idle_pending_async(
    pool,
    pending,
    lambda path: path,
    on_redispatch=lambda path: redispatch_paths.append(path),
  )
  assert collected == []
  assert redispatched == 1
  assert redispatch_paths == ["stale_path"]
  assert len(pending) == 1
  assert list(pending.values()) == ["stale_path"]
  assert pool.submit_count == 2


def test_reconcile_idle_pending_async_skip_without_redispatch():
  pool = _ManualPool()
  stale = _ManualAsyncResult(pool, lambda p: p, "skip_path")
  pending = {stale: "skip_path"}
  collected, redispatched = mph.reconcile_idle_pending_async(
    pool,
    pending,
    lambda path: path,
    resolve_skip_result=lambda path: (path, False, True, 0.0),
  )
  assert redispatched == 0
  assert collected == [("skip_path", ("skip_path", False, True, 0.0))]
  assert not pending
  assert pool.submit_count == 1


def test_imap_sliding_window_orphan_collect_avoids_ghost_fatal(monkeypatch):
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 3)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 100
  )
  pool = _ManualPool()

  class _OrphanPool(_ManualPool):
    def apply_async(self, fn, args=()):
      return _OrphanAsyncResult(self, fn, args[0])

  pool = _OrphanPool()
  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    ["orphan_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
  )
  results = list(gen)
  assert results == ["orphan_path"]


def test_imap_sliding_window_reconcile_redispatch_within_budget(monkeypatch):
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 1000)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  pool = _ManualPool()
  redispatch_count = {"n": 0}

  def on_redispatch(path):
    del path
    redispatch_count["n"] += 1

  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    ["stale_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_reconcile_redispatch=on_redispatch,
  )

  import threading

  def finish_after_redispatch():
    deadline = time.monotonic() + 2.0
    while redispatch_count["n"] < 1 and time.monotonic() < deadline:
      time.sleep(0.005)
    for ar in list(pool.inflight):
      ar.finish()

  threading.Thread(target=finish_after_redispatch, daemon=True).start()
  results = list(gen)
  assert results == ["stale_path"]
  assert redispatch_count["n"] >= 1


def test_imap_sliding_window_ghost_fatal_after_reconcile_exhausted(monkeypatch):
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 3)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 1)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  pool = _ManualPool()
  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    ["ghost_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
  )
  with pytest.raises(mph.MultiprocessingPoolStallError) as excinfo:
    list(gen)
  assert excinfo.value.context == mph._IDLE_POOL_GHOST_CONTEXT
  assert excinfo.value.exit_code == 124
  assert excinfo.value.likely_cause == mph._IDLE_POOL_TASKQUEUE_DEAD_CAUSE


def test_sliding_window_suppresses_duplicate_normpath_dispatch(capsys):
  class _AutoFinishPool(_ManualPool):
    def apply_async(self, fn, args=()):
      ar = super().apply_async(fn, args)
      ar.finish()
      return ar

  pool = _AutoFinishPool()
  paths = [
    "/archive/c637-051/1780788583",
    "/archive/c637-051/1780788583",
    "/archive/c637-062/1780788583",
  ]
  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    paths,
    max_inflight=3,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    context="test_duplicate_dispatch",
  )
  results = list(gen)
  assert pool.submit_count == 2
  assert sorted(results) == [
    "/archive/c637-051/1780788583",
    "/archive/c637-062/1780788583",
  ]
  out = capsys.readouterr().out
  assert "duplicate dispatch suppressed" in out
  assert "path=c637-051/1780788583" in out
  assert "path=1780788583 " not in out.replace("path=c637-051/1780788583", "")


def test_ingest_path_dispatch_label_host_basename():
  assert (
    mph.ingest_path_dispatch_label("/archive/c637-051/1780788583")
    == "c637-051/1780788583"
  )
  assert mph.ingest_path_dispatch_label("dup_path") == "dup_path"


def test_reconcile_full_redispatch_then_recovery_callback(monkeypatch):
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 1000)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  stuck_pool = _ManualPool()
  recover_calls = {"n": 0}

  def on_recover(pool, pending_paths, pending_async, fn):
    recover_calls["n"] += 1
    assert list(pending_paths) == ["stuck_path"]
    pending_async.clear()
    new_pool = _ManualPool()
    ar = new_pool.apply_async(fn, ("stuck_path",))
    ar.finish()
    pending_async[ar] = "stuck_path"
    return {"pool": new_pool, "collected": []}

  gen = mph.imap_sliding_window_watch_pool(
    stuck_pool,
    lambda path: path,
    ["stuck_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_stuck_after_redispatch=on_recover,
  )
  results = list(gen)
  assert results == ["stuck_path"]
  assert recover_calls["n"] == 1


def test_idle_pool_ghost_fatal_sets_taskqueue_dead_cause(monkeypatch):
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 3)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 1)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  pool = _ManualPool()

  def on_recover_fail(pool, pending_paths, pending_async, fn):
    del pool, pending_paths, pending_async, fn
    return {"pool": None, "collected": []}

  gen = mph.imap_sliding_window_watch_pool(
    pool,
    lambda path: path,
    ["ghost_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_stuck_after_redispatch=on_recover_fail,
  )
  with pytest.raises(mph.MultiprocessingPoolStallError) as excinfo:
    list(gen)
  assert excinfo.value.exit_code == 124
  assert excinfo.value.likely_cause == mph._IDLE_POOL_TASKQUEUE_DEAD_CAUSE
  assert "idle_pool_taskqueue_dead" in str(excinfo.value)


def test_abort_if_pool_workers_dead_recycle_invokes_idle_reconcile(monkeypatch):
  monkeypatch.setattr(
    mph, "get_sync_pool_worker_recycle_grace_seconds", lambda: 60.0
  )
  reconcile_calls = {"n": 0}

  def reconcile_fn():
    reconcile_calls["n"] += 1

  pool = SimpleNamespace(_pool=[_RecycledWorker(), _AliveWorker()])
  ctx = {"idle_reconcile_fn": reconcile_fn}
  mph.abort_if_pool_workers_dead(
    pool, context="recycle_reconcile_test", pool_health_context=ctx
  )
  assert reconcile_calls["n"] == 1
  mph.abort_if_pool_workers_dead(
    pool, context="recycle_reconcile_test", pool_health_context=ctx
  )
  assert reconcile_calls["n"] == 2
  mph.abort_if_pool_workers_dead(
    pool,
    context="recycle_reconcile_test",
    pool_health_context=ctx,
  )
  assert reconcile_calls["n"] == 3


def test_recover_wall_raises_stall_not_soft_hang(monkeypatch):
  """Recover wall deleted: hung recover no longer raises exit-124 wall error."""
  import inspect

  src = inspect.getsource(mph)
  assert "idle pool recover exceeded wall_s" not in src
  assert "recover_thread.join()" in src


def test_recover_does_not_clear_pending_before_new_pool_ready(monkeypatch):
  """RC-F: pending_async must remain until recover callback proves new pool."""
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 1000)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  stuck_pool = _ManualPool()
  seen = {}

  def on_recover_fail_after_inspect(pool, pending_paths, pending_async, fn):
    del pool, pending_paths, fn
    seen["pending_n"] = len(pending_async)
    seen["paths"] = list(pending_async.values())
    # Simulate probe/respawn failure without clearing pending.
    raise mph.MultiprocessingPoolStallError(
      "replacement ingest pool dispatch_probe failed",
      dead_pids=[],
      context="idle_pool_recover",
      exit_code=124,
      likely_cause=mph._IDLE_POOL_TASKQUEUE_DEAD_CAUSE,
    )

  gen = mph.imap_sliding_window_watch_pool(
    stuck_pool,
    lambda path: path,
    ["stuck_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_stuck_after_redispatch=on_recover_fail_after_inspect,
  )
  with pytest.raises(mph.MultiprocessingPoolStallError) as excinfo:
    list(gen)
  assert seen["pending_n"] == 1
  assert seen["paths"] == ["stuck_path"]
  assert excinfo.value.likely_cause == mph._IDLE_POOL_TASKQUEUE_DEAD_CAUSE


def test_metrics_recycle_not_misread_as_attrition(monkeypatch):
  """The health context's maxtasksperchild alone decides whether a worker
  with no exit code is a recycle; no context means not a recycle."""
  del monkeypatch

  class _Proc:
    exitcode = None
    pid = 99

  # Without a context maxtasksperchild -> not recycle.
  assert mph._dead_worker_exitcode_is_recycle(_Proc(), pool=None) is False
  # With metrics maxtasksperchild in context -> recycle.
  assert (
    mph._dead_worker_exitcode_is_recycle(
      _Proc(),
      pool=None,
      pool_health_context={"maxtasksperchild": 16},
    )
    is True
  )
  # Explicit 0 in context -> not recycle.
  assert (
    mph._dead_worker_exitcode_is_recycle(
      _Proc(),
      pool=None,
      pool_health_context={"maxtasksperchild": 0},
    )
    is False
  )


def test_full_redispatch_thrash_triggers_immediate_recover_same_round(
  monkeypatch,
):
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 1000)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  stuck_pool = _ManualPool()
  recover_calls = {"n": 0}

  def on_recover(pool, pending_paths, pending_async, fn):
    recover_calls["n"] += 1
    pending_async.clear()
    new_pool = _ManualPool()
    ar = new_pool.apply_async(fn, ("stuck_path",))
    ar.finish()
    pending_async[ar] = "stuck_path"
    return {"pool": new_pool, "collected": []}

  gen = mph.imap_sliding_window_watch_pool(
    stuck_pool,
    lambda path: path,
    ["stuck_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_stuck_after_redispatch=on_recover,
  )
  results = list(gen)
  assert results == ["stuck_path"]
  assert recover_calls["n"] == 1


def test_post_recover_thrash_allows_second_recover(monkeypatch):
  """Sticky pool_recover_attempted must not block a second thrash recover."""
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 1000)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  stuck_pool = _ManualPool()
  recover_calls = {"n": 0}
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, flush=False: logs.append(msg)
  )

  def on_recover(pool, pending_paths, pending_async, fn):
    recover_calls["n"] += 1
    del pool, pending_paths
    pending_async.clear()
    new_pool = _ManualPool()
    ar = new_pool.apply_async(fn, ("stuck_path",))
    if recover_calls["n"] >= 2:
      ar.finish()
    pending_async[ar] = "stuck_path"
    return {"pool": new_pool, "collected": []}

  gen = mph.imap_sliding_window_watch_pool(
    stuck_pool,
    lambda path: path,
    ["stuck_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_stuck_after_redispatch=on_recover,
  )
  results = list(gen)
  assert results == ["stuck_path"]
  assert recover_calls["n"] == 2
  assert not any("idle_pool_ghost_inflight" in line for line in logs)


def test_pool_recover_cap_fatals_taskqueue_dead(monkeypatch):
  """Cap still fatals when soft-fail cannot quarantine (empty soft-fail)."""
  monkeypatch.setattr(mph, "IDLE_POOL_RECOVER_MAX", 2)
  monkeypatch.setattr(mph, "IDLE_POOL_UNHEALED_RECOVER_MAX", 99)
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 1000)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  stuck_pool = _ManualPool()
  recover_calls = {"n": 0}
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, flush=False: logs.append(msg)
  )

  def on_recover(pool, pending_paths, pending_async, fn):
    recover_calls["n"] += 1
    del pool, pending_paths
    pending_async.clear()
    new_pool = _ManualPool()
    ar = new_pool.apply_async(fn, ("stuck_path",))
    pending_async[ar] = "stuck_path"
    return {"pool": new_pool, "collected": []}

  gen = mph.imap_sliding_window_watch_pool(
    stuck_pool,
    lambda path: path,
    ["stuck_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_stuck_after_redispatch=on_recover,
    soft_fail_unhealed_paths_fn=lambda paths: [],
  )
  with pytest.raises(mph.MultiprocessingPoolStallError) as excinfo:
    list(gen)
  assert excinfo.value.exit_code == 124
  assert excinfo.value.likely_cause == "idle_pool_taskqueue_dead"
  assert recover_calls["n"] == 2
  assert any("pool_recover cap exceeded" in line for line in logs)


def test_unhealed_recover_same_skip_no_quarantines_path_not_exit_124(
  monkeypatch,
):
  """Identical pending after N probe-ok recovers -> path soft-fail, not exit 124."""
  monkeypatch.setattr(mph, "IDLE_POOL_RECOVER_MAX", 3)
  monkeypatch.setattr(mph, "IDLE_POOL_UNHEALED_RECOVER_MAX", 3)
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 1000)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  stuck_pool = _ManualPool()
  recover_calls = {"n": 0}
  soft_fail_calls = {"n": 0, "paths": None}
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, flush=False: logs.append(msg)
  )

  def on_recover(pool, pending_paths, pending_async, fn):
    recover_calls["n"] += 1
    del pool, pending_paths
    pending_async.clear()
    new_pool = _ManualPool()
    ar = new_pool.apply_async(fn, ("/host/a/stuck_path",))
    pending_async[ar] = "/host/a/stuck_path"
    return {"pool": new_pool, "collected": []}

  def soft_fail(paths):
    soft_fail_calls["n"] += 1
    soft_fail_calls["paths"] = list(paths)
    return [
      (
        path,
        (
          path,
          False,
          False,
          0.0,
          {
            "outcome": "soft_fail",
            "fail_reason": "idle_pool_unhealed_after_recover",
            "reconcile_skip": "yes",
          },
        ),
      )
      for path in paths
    ]

  gen = mph.imap_sliding_window_watch_pool(
    stuck_pool,
    lambda path: path,
    ["/host/a/stuck_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_stuck_after_redispatch=on_recover,
    soft_fail_unhealed_paths_fn=soft_fail,
  )
  results = list(gen)
  assert soft_fail_calls["n"] == 1
  assert soft_fail_calls["paths"] == ["/host/a/stuck_path"]
  assert recover_calls["n"] == 3
  assert len(results) == 1
  assert results[0][4]["fail_reason"] == "idle_pool_unhealed_after_recover"
  assert not any("pool_recover cap exceeded" in line for line in logs)
  assert any("idle_pool_unhealed_after_recover" in line for line in logs)


def test_healed_recover_different_pending_still_allows_cap(monkeypatch):
  """Changing pending between recovers resets unhealed streak; empty soft-fail -> 124."""
  monkeypatch.setattr(mph, "IDLE_POOL_RECOVER_MAX", 2)
  monkeypatch.setattr(mph, "IDLE_POOL_UNHEALED_RECOVER_MAX", 2)
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 1000)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  stuck_pool = _ManualPool()
  recover_calls = {"n": 0}
  logs = []
  monkeypatch.setattr(
    mph, "log_print", lambda msg, flush=False: logs.append(msg)
  )

  def on_recover(pool, pending_paths, pending_async, fn):
    recover_calls["n"] += 1
    del pool, pending_paths
    pending_async.clear()
    new_pool = _ManualPool()
    # Distinct pending each recover so unhealed streak never reaches max.
    path = f"stuck_path_{recover_calls['n']}"
    ar = new_pool.apply_async(fn, (path,))
    pending_async[ar] = path
    return {"pool": new_pool, "collected": []}

  gen = mph.imap_sliding_window_watch_pool(
    stuck_pool,
    lambda path: path,
    ["stuck_path_0"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_stuck_after_redispatch=on_recover,
    soft_fail_unhealed_paths_fn=lambda paths: [],
  )
  with pytest.raises(mph.MultiprocessingPoolStallError) as excinfo:
    list(gen)
  assert excinfo.value.exit_code == 124
  assert recover_calls["n"] == 2
  assert any("pool_recover cap exceeded" in line for line in logs)


def test_idle_pool_recover_skipped_when_skip_fn_returns_reason(monkeypatch):
  """populate_wait skip must prevent the recover callback / exit 124."""
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 1000)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  recover_calls = {"n": 0}
  logs = []

  def on_recover(pool, pending_paths, pending_async, fn):
    recover_calls["n"] += 1
    del pool, pending_paths, pending_async, fn
    time.sleep(30)

  monkeypatch.setattr(
    mph,
    "log_print",
    lambda msg, flush=False: logs.append(msg),
  )

  class _FinishablePool(_ManualPool):
    def apply_async(self, fn, args=()):
      ar = super().apply_async(fn, args)
      self._last_ar = ar
      return ar

  stuck_pool = _FinishablePool()
  polls = {"n": 0}

  def skip_fn(pending_paths):
    del pending_paths
    polls["n"] += 1
    if polls["n"] >= 6 and hasattr(stuck_pool, "_last_ar"):
      stuck_pool._last_ar.finish()
    return "populate_wait day=2026-06-07 reason=populate_wait"

  gen = mph.imap_sliding_window_watch_pool(
    stuck_pool,
    lambda path: path,
    ["stuck_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_stuck_after_redispatch=on_recover,
    skip_idle_pool_recover_fn=skip_fn,
  )
  results = list(gen)
  assert results == ["stuck_path"]
  assert recover_calls["n"] == 0
  assert any("pool_recover skipped" in line for line in logs)


def test_idle_redispatch_skipped_when_skip_fn_returns_populate_wait(
  monkeypatch,
):
  """populate_wait skip must disable idle redispatch (not only pool_recover)."""
  monkeypatch.setattr(mph, "idle_pool_ghost_abort_polls", lambda _n: 1000)
  monkeypatch.setattr(mph, "pool_workers_all_idle", lambda _p: True)
  monkeypatch.setattr(mph, "get_sync_pool_idle_reconcile_max_rounds", lambda: 3)
  monkeypatch.setattr(
    mph, "get_sync_pool_idle_reconcile_polls_per_round", lambda: 1
  )
  recover_calls = {"n": 0}
  redispatch_calls = {"n": 0}
  logs = []

  def on_recover(pool, pending_paths, pending_async, fn):
    recover_calls["n"] += 1
    del pool, pending_paths, pending_async, fn

  monkeypatch.setattr(
    mph,
    "log_print",
    lambda msg, flush=False: logs.append(msg),
  )

  class _FinishablePool(_ManualPool):
    def apply_async(self, fn, args=()):
      ar = super().apply_async(fn, args)
      self._last_ar = ar
      return ar

  stuck_pool = _FinishablePool()
  polls = {"n": 0}

  def skip_fn(pending_paths):
    del pending_paths
    polls["n"] += 1
    # Several idle-reconcile polls while skip is active, then orphan-collect.
    if polls["n"] >= 8 and hasattr(stuck_pool, "_last_ar"):
      stuck_pool._last_ar.finish()
    return "populate_wait day=2026-06-07 reason=populate_enqueue"

  def on_redispatch(path):
    redispatch_calls["n"] += 1
    del path

  gen = mph.imap_sliding_window_watch_pool(
    stuck_pool,
    lambda path: path,
    ["stuck_path"],
    max_inflight=1,
    poll_timeout_s=0.01,
    stall_abort_polls_fn=lambda in_flight: 100000,
    on_idle_pool_stuck_after_redispatch=on_recover,
    on_reconcile_redispatch=on_redispatch,
    skip_idle_pool_recover_fn=skip_fn,
  )
  results = list(gen)
  assert results == ["stuck_path"]
  assert recover_calls["n"] == 0
  assert redispatch_calls["n"] == 0
  assert not any("redispatch round=" in line for line in logs)
  assert any("redispatch skipped" in line for line in logs)

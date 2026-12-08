"""
Regression tests for the update_metrics prewarm process pool.

The Bokeh prewarm does not scale across free-threaded threads (shared
``sys.modules`` / ``_abc`` cache locks, stop-the-world GC), so it runs in
dedicated forkserver worker processes that receive the job's decoded table.
These tests pin the contract without starting real workers: sizing, child
result translation (database errors keep the parent's retry), per-worker
stall and death handling (no neighbour is touched), the free-list bound, the
scheduler's offload site, and the connection-budget term.
"""

from __future__ import annotations

import contextlib
import re
import threading
import time
from pathlib import Path

import pytest
from django.db import DatabaseError

from hpcperfstats.analysis.metrics.lib import prewarm_process_pool as ppp
from hpcperfstats.dbload.lib import conf_parser as cfg

REPO = Path(__file__).resolve().parents[4]
SCHEDULER_SRC = (
  REPO / "hpcperfstats" / "analysis" / "metrics" / "update_metrics.py"
)


class _FakeSlot:
  """Stands in for ``PrewarmWorker``: scripted results, records calls."""

  def __init__(self, script):
    self.script = list(script)
    self.calls = []
    self.stopped = 0

  def run(self, jid, table, timeout_s, max_tasks):
    self.calls.append((jid, table, timeout_s, max_tasks))
    item = self.script.pop(0)
    if isinstance(item, Exception):
      raise item
    return item

  def stop(self):
    self.stopped += 1


class _PicklableTable:
  """Weak-referenceable stand-in for a ``ColumnarJobTable``."""


def _pool(slots, stall=0.0, recycle=None):
  it = iter(slots)
  return ppp.PrewarmProcessPool(
    len(slots),
    max_tasks_per_child=recycle,
    stall_timeout_s=stall,
    log_fn=lambda s: None,
    worker_factory=lambda: next(it),
  )


def test_prewarm_processes_auto_tracks_metrics_pool(monkeypatch):
  monkeypatch.setattr(cfg, "_ensure_cfg_loaded", lambda: None)
  monkeypatch.setattr(cfg, "get_metrics_pool_processes", lambda: 24)
  monkeypatch.setattr(cfg, "_pipeline_get", lambda key: "auto")
  assert cfg.get_metrics_prewarm_processes() == 24
  monkeypatch.setattr(cfg, "_pipeline_get", lambda key: "0")
  assert cfg.get_metrics_prewarm_processes() == 0
  monkeypatch.setattr(cfg, "_pipeline_get", lambda key: "12")
  assert cfg.get_metrics_prewarm_processes() == 12
  monkeypatch.setattr(cfg, "_pipeline_get", lambda key: "garbage")
  assert cfg.get_metrics_prewarm_processes() == 24


def test_get_pool_is_none_when_disabled(monkeypatch):
  monkeypatch.setattr(cfg, "get_metrics_prewarm_processes", lambda: 0)
  monkeypatch.setattr(ppp, "_POOL", None)
  assert ppp.get_prewarm_process_pool() is None


def test_get_pool_is_singleton_sized_from_config(monkeypatch):
  monkeypatch.setattr(cfg, "get_metrics_prewarm_processes", lambda: 5)
  monkeypatch.setattr(cfg, "get_metrics_prewarm_max_tasks_per_child", lambda: 0)
  monkeypatch.setattr(cfg, "get_metrics_run_stall_timeout_s", lambda: 123.0)
  monkeypatch.setattr(ppp, "_POOL", None)
  # Slots are created eagerly (processes only on first use); keep them fake.
  monkeypatch.setattr(ppp, "PrewarmWorker", lambda ctx: _FakeSlot([]))
  pool = ppp.get_prewarm_process_pool()
  assert pool is ppp.get_prewarm_process_pool()
  assert (pool.processes, pool.max_tasks_per_child, pool.stall_timeout_s) == (
    5,
    None,
    123.0,
  )
  ppp.shutdown_prewarm_process_pool()
  assert ppp._POOL is None
  assert all(slot.stopped == 1 for slot in pool._slots)


def test_run_ships_table_and_returns_child_timings():
  slot = _FakeSlot([{"ok": True, "detail_s": 1.5, "plots_s": 2.5}])
  pool = _pool([slot], stall=900.0, recycle=100)
  sentinel = object()
  out = pool.run("42", [sentinel])
  assert out["detail_s"] == 1.5 and out["plots_s"] == 2.5
  assert slot.calls == [("42", [sentinel], 900.0, 100)]
  assert pool._free.qsize() == 1  # slot returned to the free list


def test_child_db_error_is_raised_as_database_error_for_retry():
  pool = _pool(
    [
      _FakeSlot(
        [{"ok": False, "db_error": True, "error": "OperationalError: x"}]
      )
    ]
  )
  with pytest.raises(DatabaseError, match="OperationalError"):
    pool.run("1", [None])


def test_child_failure_is_prewarm_child_error():
  pool = _pool(
    [_FakeSlot([{"ok": False, "db_error": False, "error": "ValueError: bad"}])]
  )
  with pytest.raises(ppp.PrewarmChildError, match="ValueError"):
    pool.run("1", [None])


def test_stall_replaces_only_the_stalled_worker():
  stalled = _FakeSlot([ppp.PrewarmChildError("prewarm worker exceeded 7s")])
  healthy = _FakeSlot([{"ok": True, "detail_s": 1.0, "plots_s": 1.0}])
  pool = _pool([stalled, healthy], stall=7.0)
  # Deterministic checkout order: the stalled slot is first in the free list.
  with pytest.raises(ppp.PrewarmChildError, match="exceeded 7s"):
    pool.run("9", [None])
  assert pool.rebuilds == 1
  assert healthy.calls == []  # neighbour untouched
  assert pool._free.qsize() == 2  # both slots available again
  out = pool.run("10", [None])
  assert out["ok"] is True
  assert healthy.calls or stalled.calls  # a slot served the next job


def test_free_list_bounds_concurrency():
  release = threading.Event()

  class _Blocking(_FakeSlot):
    def run(self, jid, table, timeout_s, max_tasks):
      release.wait(timeout=10)
      return {"ok": True, "detail_s": 0.0, "plots_s": 0.0}

  pool = _pool([_Blocking([])])
  first = threading.Thread(target=lambda: pool.run("a", [None]))
  first.start()
  waited = threading.Event()

  def second():
    waited.set()
    pool.run("b", [None])

  t2 = threading.Thread(target=second)
  t2.start()
  waited.wait(timeout=5)
  assert pool._free.qsize() == 0  # second caller is blocked on the free list
  release.set()
  first.join(timeout=10)
  t2.join(timeout=10)
  assert pool._free.qsize() == 1


def test_worker_slot_kill_and_recycle_logic():
  """``PrewarmWorker.run`` restarts dead processes and recycles at max_tasks."""

  class _Proc:
    def __init__(self):
      self.alive = True
      self.killed = 0

    def is_alive(self):
      return self.alive

    def kill(self):
      self.killed += 1
      self.alive = False

    def join(self, timeout=None):
      pass

    def start(self):
      pass

  class _Conn:
    def __init__(self, replies):
      self.sent = []
      self.replies = list(replies)
      self.closed = False

    def send(self, msg):
      self.sent.append(msg)

    def poll(self, timeout=None):
      return bool(self.replies)

    def recv(self):
      return self.replies.pop(0)

    def close(self):
      self.closed = True

  class _Ctx:
    def __init__(self):
      self.procs = []
      self.conns = []

    def Pipe(self, **kwargs):
      del kwargs  # duplex flag irrelevant to the fake
      conn = _Conn([{"ok": True, "detail_s": 0.1, "plots_s": 0.2}])
      self.conns.append(conn)
      return conn, _Conn([])

    def Process(self, **kwargs):
      del kwargs  # target/args/daemon irrelevant to the fake
      proc = _Proc()
      self.procs.append(proc)
      return proc

  ctx = _Ctx()
  slot = ppp.PrewarmWorker(ctx)
  assert slot.run("1", [None], 900.0, 1)["ok"] is True
  assert len(ctx.procs) == 1 and slot.tasks == 1
  # max_tasks=1 reached: the next run stops the old process and starts a new one.
  assert slot.run("2", [None], 900.0, 1)["ok"] is True
  assert len(ctx.procs) == 2 and ctx.procs[0].killed == 1
  # A stall kills the current process and raises; the slot restarts next time.
  ctx.conns[-1].replies.clear()
  with pytest.raises(ppp.PrewarmChildError, match="exceeded"):
    slot.run("3", [None], 0.01, None)
  assert ctx.procs[1].killed == 1 and slot._proc is None
  assert slot.run("4", [None], 900.0, None)["ok"] is True
  assert len(ctx.procs) == 3


def test_prewarm_caller_keeps_no_table_reference():
  """Regression (hs04 OOM, 2026-11-21): the parent held the decoded frame
  for the whole child prewarm (``pool.run`` and ``Connection.send`` kept
  their ``table`` argument alive), so every large job had two copies.
  After the send the table must be unreachable from the parent.
  """
  import gc
  import pickle
  import weakref

  table = _PicklableTable()
  ref = weakref.ref(table)
  alive_while_child_runs = []

  class _Conn:
    def send(self, msg):
      pickle.dumps(msg)  # what a real Connection does with the message

    def poll(self, timeout=None):
      gc.collect()
      alive_while_child_runs.append(ref() is not None)
      return True

    def recv(self):
      return {"ok": True, "detail_s": 0.0, "plots_s": 0.0}

  class _Proc:
    def is_alive(self):
      return True

  slot = ppp.PrewarmWorker(None)
  slot._proc, slot._conn = _Proc(), _Conn()
  pool = _pool([slot], stall=900.0)
  box = [table]
  del table
  assert pool.run("7", box)["ok"] is True
  assert box == []
  assert alive_while_child_runs == [False]


def test_scheduler_offloads_in_persist_detail_plot_elapsed():
  src = SCHEDULER_SRC.read_text(encoding="utf-8")
  body = src.split("def _persist_detail_plot_elapsed", 1)[1].split(
    "def _run_one", 1
  )[0]
  assert "get_prewarm_process_pool(" in body
  # The frame goes to the pool in a one-slot box with no local name, so
  # this thread holds no reference while the child prewarms.
  assert re.search(r"pool\.run\(jid, \[HANDOFF\.pop\(jid\)\]\)", body)
  assert not re.search(
    r"\btable\s*=", body.split("close_old_connections", 1)[0]
  )
  shutdown = src.split("def _shutdown_db_best_effort", 1)[1].split("\ndef ", 1)[
    0
  ]
  assert shutdown.find("shutdown_prewarm_process_pool()") < shutdown.find(
    "connections.close_all()"
  )


def test_child_initializer_installs_shim_before_django():
  import inspect

  body = inspect.getsource(ppp._child_initializer)
  assert body.find("bokeh_validation_patch") < body.find("ensure_django()")
  assert body.find("apply_pool_worker_process_title") < body.find(
    "bokeh_validation_patch"
  )


def test_worker_start_passes_parent_database_name(monkeypatch):
  """Regression (compose pipeline e2e + host_data stress, 2026-11-04).

  A forkserver child rebuilds Django from ``hpcperfstats.ini``. When the
  parent runs against another database (pytest-django's ``test_*``), the
  child read ``job_data`` from the INI database, found no job, persisted
  nothing and still reported ``ok`` -- zero ``job_plot_artifact`` rows.
  """
  from django.db import connections

  monkeypatch.setitem(connections.databases["default"], "NAME", "test_parent")
  seen = {}

  class _FakeEnd:
    def close(self):
      pass

  class _FakeProc:
    def start(self):
      pass

  class _Ctx:
    def Pipe(self, **_kw):
      return _FakeEnd(), _FakeEnd()

    def Process(self, **kwargs):
      seen.update(kwargs)
      return _FakeProc()

  ppp.PrewarmWorker(_Ctx())._start()
  assert seen["target"] is ppp._worker_main
  assert seen["args"][-1] == "test_parent"


@pytest.fixture(autouse=True)
def _database_name_restored(monkeypatch):
  """Regression (DB suite, 2026-11-16): a test running the real
  ``_child_initializer`` tail left its ``db_name`` in the settings, and
  every later DB test in that worker failed ``database "test_parent" does
  not exist``. Undoes the test's patches first (a conftest autouse fixture
  already holds ``monkeypatch``, so its teardown runs after this one).
  """
  from django.db import connections

  name = connections.databases["default"]["NAME"]
  yield
  monkeypatch.undo()
  assert connections.databases["default"]["NAME"] == name


def _stub_child_init(monkeypatch):
  """Stub the child's process-global setup; restore the DB name afterwards."""
  from django.db import connections

  import hpcperfstats.dbload.lib.blas_thread_env as blas
  import hpcperfstats.dbload.lib.django_bootstrap as boot

  monkeypatch.setattr(ppp, "apply_pool_worker_process_title", lambda *_a: None)
  monkeypatch.setattr(blas, "configure_blas_thread_env", lambda: None)
  monkeypatch.setattr(boot, "ensure_django", lambda: None)
  default = connections.databases["default"]
  monkeypatch.setitem(default, "NAME", default["NAME"])


def test_child_initializer_uses_parent_database_name(monkeypatch):
  """The child connects to the parent's database, not the INI default."""
  from django.db import connections

  _stub_child_init(monkeypatch)
  monkeypatch.setitem(connections.databases["default"], "NAME", "from_ini")
  ppp._child_initializer("update_metrics.py", "prewarm-pool", "test_parent")
  assert connections.databases["default"]["NAME"] == "test_parent"


@pytest.mark.parametrize("loaded", [True, False])
def test_child_initializer_requires_codon_metrics(monkeypatch, loaded):
  """A child without the kernel runs the parent's require check; a healthy
  child logs nothing (recycled workers repeated the status line)."""
  from hpcperfstats.analysis.metrics.lib.columnar import codon_bridge

  _stub_child_init(monkeypatch)
  calls = []
  monkeypatch.setattr(
    codon_bridge, "require_codon_metrics", lambda log: calls.append(log)
  )
  monkeypatch.setattr(
    codon_bridge, "kernels", lambda: object() if loaded else None
  )
  ppp._child_initializer("update_metrics.py", "prewarm-pool", "test_parent")
  assert len(calls) == (0 if loaded else 1)
  assert all(callable(c) for c in calls)


def test_child_without_required_kernel_exits_instead_of_numpy(
  monkeypatch, tmp_path
):
  """Under ``/opt/python3.14t`` (or REQUIRED=1) a child with no ``.so`` dies."""
  from hpcperfstats.analysis.metrics.lib.columnar import codon_bridge

  _stub_child_init(monkeypatch)
  monkeypatch.setenv(codon_bridge.CODON_METRICS_REQUIRED_ENV, "1")
  monkeypatch.setenv(codon_bridge.CODON_METRICS_DIR_ENV, str(tmp_path))
  monkeypatch.delenv(codon_bridge.CODON_METRICS_DISABLE_ENV, raising=False)
  codon_bridge.reset_for_tests()
  try:
    with pytest.raises(SystemExit, match="Codon metrics kernel required"):
      ppp._child_initializer("update_metrics.py", "prewarm-pool", "test_parent")
  finally:
    codon_bridge.reset_for_tests()


class _AliveProc:
  """Live process stand-in; records kills."""

  def __init__(self):
    self.killed = 0

  def is_alive(self):
    return True

  def kill(self):
    self.killed += 1

  def join(self, timeout=None):
    pass


def _slot_with_child(child):
  """A ``PrewarmWorker`` on a real pipe whose child end runs ``child``.

  ``child(conn)`` runs on a thread once the job message arrives and stands
  in for ``_worker_main``: it sends progress labels and maybe the result.
  """
  import multiprocessing

  parent, child_end = multiprocessing.Pipe(duplex=True)
  slot = ppp.PrewarmWorker(None)
  slot._proc, slot._conn = _AliveProc(), parent

  def serve():
    child_end.recv()
    with contextlib.suppress(OSError, EOFError):
      child(child_end)

  thread = threading.Thread(target=serve, daemon=True)
  thread.start()
  return slot, thread


def test_child_reporting_progress_past_the_window_is_not_killed():
  """Operator decision 2026-12-08 (hs04 113327 / 117529 / 120612): the
  900 s wait was an absolute cap, so 256-host jobs that refetch ~2e8 rows
  and then build ~15 artifacts were killed while making progress. A child
  that keeps reporting progress outlives the window.
  """

  def child(conn):
    for i in range(12):
      conn.send(f"copy_chunk:{i}")
      time.sleep(0.05)
    conn.send({"ok": True, "detail_s": 0.0, "plots_s": 0.0})

  slot, thread = _slot_with_child(child)
  started = time.monotonic()
  out = slot.run("5", [None], 0.25, None)
  assert out["ok"] is True
  assert time.monotonic() - started > 0.5  # twice the window
  assert slot._proc is not None and slot._proc.killed == 0
  thread.join(timeout=5)


def test_child_that_stops_reporting_is_killed_after_the_window():
  def child(conn):
    conn.send("copy_chunk:1")
    time.sleep(0.2)
    conn.send("plot_series")
    time.sleep(5)  # goes silent: hung COPY / deadlock

  slot, _thread = _slot_with_child(child)
  proc = slot._proc
  started = time.monotonic()
  with pytest.raises(ppp.PrewarmChildError) as err:
    slot.run("6", [None], 0.3, None)
  waited = time.monotonic() - started
  assert 0.5 <= waited < 3.0  # last progress at ~0.2 s + the 0.3 s window
  assert proc.killed == 1 and slot._proc is None
  assert re.fullmatch(
    r"prewarm worker exceeded 0s without progress jid=6"
    r" last=plot_series elapsed_s=\d+; killed",
    str(err.value),
  )


def test_silent_child_kill_line_names_no_progress_yet():
  slot, _thread = _slot_with_child(lambda conn: time.sleep(5))
  with pytest.raises(ppp.PrewarmChildError, match=r"last=none elapsed_s=0;"):
    slot.run("8", [None], 0.1, None)


def test_kill_line_matches_the_smoke_signature():
  import hpcperfstats.tests.sync_smoke_import  # noqa: F401, I001

  # metrics_smoke resolves only after sync_smoke_import put it on sys.path.
  from metrics_smoke.signatures import SIGNATURES

  sig = next(s for s in SIGNATURES if s.id == "PREWARM-KILLED")
  slot, _thread = _slot_with_child(
    lambda conn: (conn.send("bokeh"), time.sleep(5))
  )
  with pytest.raises(ppp.PrewarmChildError) as err:
    slot.run("123", [None], 0.1, None)
  m = sig.pattern.search(f"plot artifact prewarm failed: {err.value}")
  assert m and m["jid"] == "123" and m["last"] == "bokeh"
  assert m["elapsed"] == "0"

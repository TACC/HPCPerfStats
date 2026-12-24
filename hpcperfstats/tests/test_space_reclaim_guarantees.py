"""Reclaim guarantees: under space pressure the pipeline can always free space.

hpcperfstats02 filled to 0 bytes twice in 2026-12 while 27 days waited to
seal. These tests pin the user decisions of 2026-12-23: more seal slots under
pressure, restored tars and sealed days first, room for a seal next to a
growing broker, copy appends that let a day finish, slots taken back from a
stalled stage, no integrity sweep while samples are about to be lost, and
restore partials dropped at boot.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from hpcperfstats.dbload.lib import (
  archive_space_budget as asb,
  archive_space_forecast as asf,
  conf_parser as cfg,
  sync_timedb_archive_helpers as ah,
  sync_timedb_archive_scratch as scratch,
  sync_timedb_liveness as live,
  sync_timedb_queue_orchestrator as qo,
  sync_timedb_space_pressure as sp,
)
from hpcperfstats.dbload.lib.sync_timedb_append_day_lists import (
  note_day_remainder,
)
from hpcperfstats.dbload.lib.sync_timedb_job_store import SyncTimedbJobStore
from hpcperfstats.tests.sync_timedb_append_reset import reset_append_day_lists

TB = 10**12
GIB = 1 << 30


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
  asb.reset_for_tests()
  sp.reset_for_tests()
  reset_append_day_lists()
  monkeypatch.setattr(ah, "_SEAL_SLOTS_HELD", set())
  monkeypatch.setattr(ah, "_SEAL_SLOTS_STALLED", set())
  monkeypatch.setitem(qo._COPY_APPEND_DAY, "day", "")
  monkeypatch.setattr(ah, "_SEAL_SLOT_WAITERS", {})
  monkeypatch.setattr(qo, "_DAY_CLOSE_STALLS_LOGGED", set())
  yield
  asb.reset_for_tests()
  sp.reset_for_tests()
  reset_append_day_lists()
  live.stage_clear()


def _pressure(monkeypatch, on: bool) -> None:
  monkeypatch.setattr(sp, "under_pressure", lambda path="": on)


def _tar(tmp_path, day: str, *, tar: bytes = b"t", zst: bytes | None = None):
  path = tmp_path / f"{day}.tar"
  path.write_bytes(tar)
  if zst is not None:
    (tmp_path / f"{day}.tar.zst").write_bytes(zst)
  return str(path)


@pytest.mark.parametrize(
  ("pressure", "configured", "cores", "want"),
  [
    (False, 2, 64, 2),  # normal operation keeps the setting
    (True, 2, 64, 6),
    (True, 2, 16, 4),
    (True, 2, 2, 2),  # a small host never drops below the setting
    (True, 1, 1, 1),
    (True, 8, 64, 8),
  ],
)
def test_seal_slot_cap_opens_under_pressure(
  monkeypatch, pressure, configured, cores, want
):
  _pressure(monkeypatch, pressure)
  monkeypatch.setattr(
    cfg, "get_archive_seal_parallel_workers", lambda: configured
  )
  monkeypatch.setattr(cfg, "get_effective_cores", lambda: cores)
  monkeypatch.setattr(os, "process_cpu_count", lambda: 128)
  assert ah.seal_slot_cap() == want


def test_seal_slot_cap_counts_only_cpus_the_process_may_use(monkeypatch):
  _pressure(monkeypatch, True)
  monkeypatch.setattr(cfg, "get_archive_seal_parallel_workers", lambda: 1)
  monkeypatch.setattr(cfg, "get_effective_cores", lambda: 128)
  monkeypatch.setattr(os, "process_cpu_count", lambda: 8)
  assert ah.seal_slot_cap() == 2


def test_free_seal_slot_goes_to_a_restored_tar_before_an_older_day(
  monkeypatch, tmp_path
):
  _pressure(monkeypatch, False)
  monkeypatch.setattr(cfg, "get_archive_seal_parallel_workers", lambda: 1)
  held = _tar(tmp_path, "2026-10-20")
  older = _tar(tmp_path, "2026-10-01")
  restored = _tar(tmp_path, "2026-10-09")
  monkeypatch.setattr(asb, "tar_is_restored", lambda p: p == restored)
  assert ah.try_claim_seal_slot(held)
  assert not ah.try_claim_seal_slot(older)
  assert not ah.try_claim_seal_slot(restored)
  ah.release_seal_slot(held)
  assert not ah.try_claim_seal_slot(older)
  assert ah.try_claim_seal_slot(restored)
  ah.release_seal_slot(restored)
  assert ah.try_claim_seal_slot(older)


def test_day_close_order_under_pressure(monkeypatch, tmp_path):
  """Restored, then sealed days (only a delete is left), then oldest."""
  oldest = _tar(tmp_path, "2026-10-01")
  grown = _tar(tmp_path, "2026-10-02", zst=b"z")
  sealed = _tar(tmp_path, "2026-10-08", zst=b"z")
  restored = _tar(tmp_path, "2026-10-09", zst=b"z")
  now = time.time()
  os.utime(f"{grown}.zst", (now - 100, now - 100))  # appended after its seal
  os.utime(sealed, (now - 100, now - 100))
  monkeypatch.setattr(asb, "tar_is_restored", lambda p: p == restored)
  store = SyncTimedbJobStore("")
  for item in (oldest, grown, sealed, restored):
    store.enqueue_list("day_close", item)
  _pressure(monkeypatch, True)
  qo._prioritize_day_close_list_oldest_first(store)
  assert store.list_slice("day_close", 0, -1) == [
    restored,
    sealed,
    oldest,
    grown,
  ]
  _pressure(monkeypatch, False)
  qo._prioritize_day_close_list_oldest_first(store)
  assert store.list_slice("day_close", 0, -1) == [
    restored,
    oldest,
    grown,
    sealed,
  ]


def test_a_sealed_day_gets_a_slot_before_an_older_unsealed_one_under_pressure(
  monkeypatch, tmp_path
):
  """The slot order is the day_close order: a day claimed first because only
  its tar drop is left is not refused for the older day behind it."""
  monkeypatch.setattr(cfg, "get_archive_seal_parallel_workers", lambda: 1)
  monkeypatch.setattr(cfg, "get_effective_cores", lambda: 1)
  held = _tar(tmp_path, "2026-10-20")
  older = _tar(tmp_path, "2026-10-01")
  sealed = _tar(tmp_path, "2026-10-08", zst=b"z")
  os.utime(sealed, (1, 1))
  for pressure, first, second in (
    (True, sealed, older),
    (False, older, sealed),
  ):
    _pressure(monkeypatch, pressure)
    assert ah.try_claim_seal_slot(held)
    assert not ah.try_claim_seal_slot(older)
    assert not ah.try_claim_seal_slot(sealed)
    ah.release_seal_slot(held)
    assert not ah.try_claim_seal_slot(second)
    assert ah.try_claim_seal_slot(first)
    ah.release_seal_slot(first)
    assert ah.try_claim_seal_slot(second)
    ah.release_seal_slot(second)


def _tiers(broker: int, inflow: int | None) -> asb.Tiers:
  return asb.Tiers(
    size=110 * TB,
    pressure_line=6 * TB,
    resume=12 * TB,
    listend_floor=4 * TB,
    listend_resume=5 * TB,
    broker_limit=broker,
    hard_reserve=10 * GIB,
    inflow_per_day=inflow,
  )


@pytest.mark.parametrize(
  ("free", "inflow", "same_fs", "want"),
  [
    (50 * TB, 2 * TB, True, TB // 2),  # 6 h of inflow
    (1_200 * 10**9, 2 * TB, True, 200 * 10**9),  # stops at its disk limit
    (TB // 2, 2 * TB, True, 0),  # already blocked
    (50 * TB, None, True, 0),
    (50 * TB, 2 * TB, False, 0),
  ],
)
def test_broker_growth(monkeypatch, tmp_path, free, inflow, same_fs, want):
  monkeypatch.setattr(asb, "tiers", lambda _p: _tiers(TB, inflow))
  dev = os.stat(tmp_path).st_dev
  monkeypatch.setattr(asb, "_device", lambda _p: dev if same_fs else dev + 1)
  assert asb.broker_growth_bytes(str(tmp_path / "x.tar"), free) == want


def test_seal_admission_counts_broker_growth(monkeypatch, tmp_path):
  monkeypatch.setattr(cfg, "get_sync_archive_min_free_bytes", lambda: 10 * GIB)
  monkeypatch.setattr(asb, "tiers", lambda _p: _tiers(TB, 2 * TB))
  dev = os.stat(tmp_path).st_dev
  monkeypatch.setattr(asb, "_device", lambda _p: dev)
  _pressure(monkeypatch, False)
  tar = str(tmp_path / "2026-10-01.tar")
  lines: list[str] = []
  monkeypatch.setattr(ah, "free_bytes_for_path", lambda _p: 1_400 * 10**9)

  def admit(need: int, op: str) -> bool:
    return ah.archive_space_admit(
      tar, need, op=op, log_fn=lambda m, **k: lines.append(m)
    )

  assert admit(900 * 10**9, "seal")  # fits below the broker limit
  assert not admit(1_200 * 10**9, "seal")  # would fit only without a broker
  assert "broker_growth=400000000000" in lines[-1]
  assert admit(1_200 * 10**9, "dedupe")
  # A hung seal still reserves: what is left stays at the broker limit, so
  # another seal that fits below it still runs.
  monkeypatch.setattr(sp, "reserved_bytes", lambda: 300 * 10**9)
  assert admit(900 * 10**9, "seal")


def _park(monkeypatch, tmp_path, days: dict[str, int]) -> str:
  daily = tmp_path / "daily"
  daily.mkdir()
  for day, size in days.items():
    raw = tmp_path / f"raw-{day}"
    raw.write_bytes(b"r" * size)
    qo._APPEND_DAY_LISTS.add(day, SimpleNamespace(identity=str(raw)))
    note_day_remainder("append", day, 1)
  monkeypatch.setattr(
    qo,
    "daily_tar_path_for_stats_path",
    lambda p, d: f"{d}/{p.rsplit('raw-', 1)[1]}.tar",
  )
  monkeypatch.setattr(qo.tca, "clone_capable", lambda *_a, **_k: False)
  monkeypatch.setattr(cfg, "get_sync_archive_min_free_bytes", lambda: 1000)
  _pressure(monkeypatch, True)
  return str(daily)


def test_copy_append_goes_only_when_the_day_can_seal_after(
  monkeypatch, tmp_path
):
  daily = _park(monkeypatch, tmp_path, {"2026-09-01": 600, "2026-09-02": 300})
  monkeypatch.setattr(sp, "_free_bytes", lambda _p: 1799)
  # 600 raw + 200 seal needs 1800: the next day (300 + 100) goes instead.
  assert qo._select_append_day(daily) == frozenset({"2026-09-02"})
  monkeypatch.setattr(sp, "_free_bytes", lambda _p: 1800)
  assert qo._select_append_day(daily) == frozenset({"2026-09-01"})
  note_day_remainder("ingest", "2026-09-01", 1)  # a file still to come
  assert qo._select_append_day(daily) == frozenset({"2026-09-02"})
  monkeypatch.setitem(qo._COPY_APPEND_DAY, "day", "")
  note_day_remainder("append", "2026-09-02", 1)  # one not parked here
  assert qo._select_append_day(daily) == frozenset()


def test_only_one_day_copies_raw_at_a_time(monkeypatch, tmp_path):
  """A batch in flight left its day looking unfinished, so the next tick let
  the next day copy too, and so on."""
  daily = _park(monkeypatch, tmp_path, {"2026-09-01": 600, "2026-09-02": 300})
  monkeypatch.setattr(sp, "_free_bytes", lambda _p: TB)
  first = SimpleNamespace(identity=str(tmp_path / "raw-2026-09-01"))
  qo._APPEND_DAY_LISTS.add("2026-09-01", first)
  note_day_remainder("append", "2026-09-01", 1)
  assert qo._select_append_day(daily) == frozenset({"2026-09-01"})
  qo._APPEND_DAY_LISTS.pop_batch("2026-09-01", 1)  # submitted, not yet acked
  assert qo._select_append_day(daily) == frozenset({"2026-09-01"})
  qo._APPEND_DAY_LISTS.pop_batch("2026-09-01", 1)
  assert qo._select_append_day(daily) == frozenset()
  note_day_remainder("append", "2026-09-01", -2)  # both acked
  assert qo._select_append_day(daily) == frozenset({"2026-09-02"})


def test_copy_append_survives_a_tar_dropped_during_the_check(
  monkeypatch, tmp_path
):
  daily = _park(monkeypatch, tmp_path, {"2026-09-01": 600})
  monkeypatch.setattr(sp, "_free_bytes", lambda _p: TB)
  monkeypatch.setattr(os.path, "exists", lambda _p: True)
  assert qo._select_append_day(daily) == frozenset({"2026-09-01"})


def test_copy_append_waits_for_the_pressure_seal_age(monkeypatch, tmp_path):
  today = time.strftime("%Y-%m-%d")
  daily = _park(monkeypatch, tmp_path, {today: 10})
  monkeypatch.setattr(sp, "_free_bytes", lambda _p: TB)
  assert qo._select_append_day(daily) == frozenset()


def _stalled_worker(day: str):
  """Run a thread that enters the seal stage and hangs until released."""
  entered, go = threading.Event(), threading.Event()

  def _hung_seal():
    live.stage_mark(day, "seal")
    entered.set()
    go.wait(30)
    live.stage_clear()

  thread = threading.Thread(target=_hung_seal)
  thread.start()
  assert entered.wait(10)
  return thread, go


def test_stalled_stage_gives_its_slots_back_and_logs_its_stack_once(
  monkeypatch, tmp_path
):
  from hpcperfstats.lib import thread_stacks

  _pressure(monkeypatch, False)
  monkeypatch.setattr(cfg, "get_archive_seal_parallel_workers", lambda: 1)
  monkeypatch.setattr(cfg, "get_sync_day_close_max_inflight", lambda: 1)
  lines: list[str] = []
  monkeypatch.setattr(
    thread_stacks, "log_print", lambda m, **k: lines.append(m)
  )
  hung, nxt = _tar(tmp_path, "2026-10-01"), _tar(tmp_path, "2026-10-02")
  assert ah.try_claim_seal_slot(hung)
  thread, go = _stalled_worker("2026-10-01")
  inflight: dict[str, Future] = {hung: Future()}
  try:
    assert qo._release_stalled_day_close_slots(inflight) == 0
    assert not ah.try_claim_seal_slot(nxt)
    monkeypatch.setattr(live, "STAGE_STALL_S", 0.0)
    assert qo._release_stalled_day_close_slots(inflight) == 1
    assert qo._release_stalled_day_close_slots(inflight) == 1
    assert len(lines) == 1
    assert "day=2026-10-01 stage=seal idle_s=" in lines[0]
    assert "_hung_seal" in lines[0]
    assert ah.try_claim_seal_slot(nxt)

    store = SyncTimedbJobStore("")
    store.enqueue_list("day_close", nxt)
    monkeypatch.setattr(qo, "_run_day_close_job", lambda *a, **k: "complete")
    monkeypatch.setattr(qo, "_day_close_held_for_discover", lambda _i: False)
    fill = {
      "inflight": inflight,
      "leases": {},
      "tgz_archive_dir": str(tmp_path),
      "archive_data_dir": str(tmp_path),
    }
    with ThreadPoolExecutor(max_workers=1) as ex:
      assert qo._fill_day_close_slots(store, executor=ex, **fill)[0] == 0
      got = qo._fill_day_close_slots(store, executor=ex, stalled_n=1, **fill)
      assert got[0] == 1
  finally:
    go.set()
    thread.join()
  assert qo._release_stalled_day_close_slots(inflight) == 0
  assert not qo._DAY_CLOSE_STALLS_LOGGED


def test_a_resumed_seal_counts_towards_the_cap_again(monkeypatch, tmp_path):
  _pressure(monkeypatch, False)
  monkeypatch.setattr(cfg, "get_archive_seal_parallel_workers", lambda: 1)
  monkeypatch.setattr(qo, "log_thread_stacks", lambda *a, **k: None)
  hung = _tar(tmp_path, "2026-10-01")
  second, third = _tar(tmp_path, "2026-10-02"), _tar(tmp_path, "2026-10-03")
  assert ah.try_claim_seal_slot(hung)
  thread, go = _stalled_worker("2026-10-01")
  inflight: dict[str, Future] = {hung: Future()}
  try:
    monkeypatch.setattr(live, "STAGE_STALL_S", 0.0)
    qo._release_stalled_day_close_slots(inflight)
    assert ah.try_claim_seal_slot(second)
    monkeypatch.setattr(live, "STAGE_STALL_S", 1800.0)  # it advanced
    assert qo._release_stalled_day_close_slots(inflight) == 0
    ah.release_seal_slot(second)
    assert not ah.try_claim_seal_slot(third)
    ah.release_seal_slot(hung)
    assert ah.try_claim_seal_slot(third)
  finally:
    go.set()
    thread.join()


def test_claiming_a_slot_is_progress(monkeypatch, tmp_path):
  """Slow checks before the claim left an old beat, and the next tick took
  the slot from a seal that had just started."""
  _pressure(monkeypatch, False)
  live.stage_mark("2026-10-01", "seal")
  later = time.monotonic() + live.STAGE_STALL_S + 1
  monkeypatch.setattr(live.time, "monotonic", lambda: later)
  assert live.stalled_stages()
  assert ah.try_claim_seal_slot(_tar(tmp_path, "2026-10-01"))
  assert live.stalled_stages() == []


@pytest.mark.parametrize(("size", "beats"), [(4 << 20, True), (4096, False)])
def test_day_close_job_io_is_stage_progress(monkeypatch, tmp_path, size, beats):
  """A long scan with no loop of its own beats; a poll's few bytes do not."""
  from hpcperfstats.dbload.lib import sync_timedb_progress_io as progress_io

  monkeypatch.setattr(progress_io, "_PROGRESS_LOG_MIN_INTERVAL_S", 0.05)
  data = tmp_path / "data"
  data.write_bytes(b"d" * size)
  beaten = threading.Event()
  monkeypatch.setattr(live, "stage_heartbeat", lambda day=None: beaten.set())

  @qo._beats_on_job_io
  def job(_tar):
    data.read_bytes()
    beaten.wait(5 if beats else 0.5)
    return "complete"

  assert job(str(tmp_path / "2026-10-01.tar")) == "complete"
  assert beaten.is_set() is beats


def test_day_close_job_runs_under_the_io_watcher():
  assert qo._run_day_close_job.__wrapped__.__wrapped__.__name__ == (
    "_run_day_close_job"
  )


def test_coordinator_passes_the_stalled_days_to_the_fill(monkeypatch):
  class _Stop(Exception):
    pass

  seen: dict = {}

  def _fill(*_a, **k):
    seen.update(k)
    raise _Stop

  monkeypatch.setattr(qo, "_fill_day_close_slots", _fill)
  monkeypatch.setattr(qo, "_release_stalled_day_close_slots", lambda i: len(i))
  monkeypatch.setattr(qo, "shutdown_requested", lambda: False)
  monkeypatch.setattr(qo.tel, "set_thread_role", lambda *a, **k: None)
  with pytest.raises(_Stop):
    qo._day_close_coordinator_loop(
      client=object(),
      directory="/a",
      tgz_archive_dir="/d",
      day_executor=object(),
      poll_s=0.0,
      barrier=SimpleNamespace(
        draining=threading.Event(), mark_drained=lambda _r: None
      ),
      day_inflight={"/d/2026-10-01.tar": Future()},
      day_leases={},
      busy_flags={},
      busy_lock=threading.Lock(),
      log_fn=None,
    )
  assert seen["stalled_n"] == 1


@pytest.mark.parametrize(("pressure", "want"), [(True, 6), (False, 2)])
def test_day_close_cap_follows_the_seal_slots_under_pressure(
  monkeypatch, tmp_path, pressure, want
):
  _pressure(monkeypatch, pressure)
  monkeypatch.setattr(cfg, "get_archive_seal_parallel_workers", lambda: 2)
  monkeypatch.setattr(cfg, "get_effective_cores", lambda: 64)
  monkeypatch.setattr(os, "process_cpu_count", lambda: 64)
  monkeypatch.setattr(cfg, "get_sync_day_close_max_inflight", lambda: 2)
  monkeypatch.setattr(qo, "_run_day_close_job", lambda *a, **k: "complete")
  monkeypatch.setattr(qo, "_day_close_held_for_discover", lambda _i: False)
  store = SyncTimedbJobStore("")
  for n in range(1, 10):
    store.enqueue_list("day_close", str(tmp_path / f"2026-10-0{n}.tar"))
  with ThreadPoolExecutor(max_workers=1) as ex:
    submitted, _skips = qo._fill_day_close_slots(
      store,
      executor=ex,
      inflight={},
      leases={},
      tgz_archive_dir=str(tmp_path),
      archive_data_dir=str(tmp_path),
    )
  assert submitted == want


def test_orchestrator_sizes_the_day_close_pool_for_pressure(
  monkeypatch, tmp_path
):
  from hpcperfstats.tests.test_sync_timedb_last_exit import (
    _run,
    stub_orchestrator_boot,
  )

  archive = stub_orchestrator_boot(monkeypatch, tmp_path, stop="run_once")
  monkeypatch.setattr(cfg, "get_archive_seal_parallel_workers", lambda: 12)
  sizes: dict[str, int] = {}

  class _Pool(ThreadPoolExecutor):
    def __init__(self, max_workers=None, thread_name_prefix="", **k):
      sizes[thread_name_prefix] = max_workers
      super().__init__(max_workers, thread_name_prefix, **k)

  monkeypatch.setattr(qo, "ThreadPoolExecutor", _Pool)
  _run(archive, run_once=True)
  assert sizes[qo.DAY_CLOSE_THREAD_NAME_PREFIX] == 14


def test_a_stage_that_beats_is_never_stalled(monkeypatch):
  live.stage_mark("2026-10-01", "seal")
  now = time.monotonic()
  assert live.stalled_stages(now=now + live.STAGE_STALL_S - 1) == []
  assert live.stalled_stages(now=now + live.STAGE_STALL_S + 1)
  monkeypatch.setattr(live.time, "monotonic", lambda: now + live.STAGE_STALL_S)
  live.stage_heartbeat("2026-10-01")
  assert live.stalled_stages(now=now + live.STAGE_STALL_S + 1) == []


@pytest.mark.parametrize("near", [True, False])
def test_integrity_sweep_waits_while_samples_are_about_to_be_lost(
  monkeypatch, tmp_path, near
):
  alerts = ["archive_data_loss_near"] if near else ["sealed_archive_full"]
  asf.write_sidecar(
    str(tmp_path),
    asf.SPACE_ALERT_SIDECAR,
    {"at": time.time(), "alerts": alerts},
  )
  started: list[str] = []
  monkeypatch.setattr(
    qo, "sealed_integrity_sweep_once", lambda d, **k: started.append(d)
  )
  daily = tmp_path / "daily"
  daily.mkdir()
  qo._idle_reconstruct_pass(
    SyncTimedbJobStore(""),
    str(tmp_path),
    tgz_archive_dir=str(daily),
    force=True,
  )
  assert started == ([] if near else [str(daily)])


@pytest.mark.parametrize("pressure", [True, False])
def test_boot_drops_a_resumable_restore_partial_only_under_pressure(
  monkeypatch, tmp_path, pressure
):
  monkeypatch.setattr(scratch, "under_pressure", lambda _p: pressure)
  monkeypatch.setattr(scratch, "resume_offset", lambda _p, _z: 5)
  monkeypatch.setattr(
    cfg, "get_sync_archive_scratch_max_idle_hours", lambda: 24
  )
  monkeypatch.setattr(scratch, "effective_remediation_mode", lambda: "apply")
  sealed = tmp_path / "2026-10-01.tar.zst"
  sealed.write_bytes(b"z")
  partial = tmp_path / "2026-10-01.tar.decomp.tmp"
  partial.write_bytes(b"part")
  scratch.sweep_dead_archive_scratch(str(tmp_path), boot=True, log_fn=None)
  assert partial.exists() is not pressure
  assert sealed.exists()
  partial.write_bytes(b"part")
  scratch.sweep_dead_archive_scratch(str(tmp_path), boot=False, log_fn=None)
  assert partial.exists()  # young: the idle sweep never takes it

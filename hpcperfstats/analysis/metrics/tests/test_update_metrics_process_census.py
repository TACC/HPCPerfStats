"""update_metrics process-lifetime census thread and totals (U3)."""

from __future__ import annotations

import time
from collections import deque
from types import SimpleNamespace

import pytest

from hpcperfstats.analysis.metrics import update_metrics as um


def _tokens(line: str) -> dict[str, str]:
  return dict(w.split("=", 1) for w in line.split()[2:] if "=" in w)


def _group(value: str) -> dict[str, str]:
  return dict(kv.split(":", 1) for kv in value.split(","))


class _Pass:
  """A per-pass reporter whose scheduler stats the test sets."""

  def __init__(self, census: um._ProcessCensus, **stats: int) -> None:
    self.reporter = um._CompletionReporter()
    self.stats = dict(stats)
    self.reporter.set_extra_stats_getter(lambda: dict(self.stats))
    self.census = census

  def __enter__(self) -> _Pass:
    self.census.begin_pass()
    self.reporter.start()
    return self

  def __exit__(self, *_exc: object) -> None:
    self.reporter.stop()
    self.census.end_pass()


@pytest.fixture
def census(monkeypatch):
  """A process census whose line is read directly (no thread)."""
  c = um._ProcessCensus(interval_s=3600)
  monkeypatch.setattr(um, "_PROCESS_CENSUS", c)
  return c


def test_census_line_between_passes_has_process_tokens(census):
  """Quiet sites still print a census line with uptime and pass state."""
  line = census.line()
  assert line.startswith("metrics census ")
  tok = _tokens(line)
  assert int(tok["uptime_s"]) >= 0
  assert tok["census_gap_s"] == "-"
  assert tok["contract"] == str(um.METRICS_CONTRACT_VERSION)
  assert _group(tok["pass"]) == {
    "n": "0",
    "age_s": "-",
    "state": "idle",
    "listing": "-",
  }
  assert _group(tok["totals"])["done"] == "0"
  assert "jobs" not in tok
  assert _tokens(census.line())["census_gap_s"] != "-"


def test_running_pass_groups_ride_the_process_line(census):
  """The per-pass reporter starts no thread of its own under the census."""
  with _Pass(census, metrics_ok_total=4) as p:
    assert p.reporter._thread is None
    tok = _tokens(census.line())
    assert _group(tok["jobs"])["ok"] == "4"
    assert _group(tok["pass"])["state"] == "running"
    assert _group(tok["pass"])["n"] == "1"


def test_totals_are_monotonic_across_passes(census):
  """Totals add finished passes to the live pass and never drop."""
  seen = []
  with _Pass(census, worker_failed_outcomes_total=1) as p:
    p.reporter.sync_completed_total(3)
    seen.append(_group(_tokens(census.line())["totals"]))
  assert census.last_pass_done == 3
  seen.append(_group(_tokens(census.line())["totals"]))
  with _Pass(
    census, prewarm_failed_total=2, gate_failure_persisted_jids=1
  ) as p:
    p.reporter.sync_completed_total(1)
    seen.append(_group(_tokens(census.line())["totals"]))
  seen.append(_group(_tokens(census.line())["totals"]))
  assert [int(s["done"]) for s in seen] == [3, 3, 4, 4]
  assert seen[-1] == {
    "done": "4",
    "failed": "1",
    "prewarm_failed": "2",
    "gate_failed": "1",
    "partial_final": "0",
    "stall_exit": "0",
    "prewarm_worker_replaced": "0",
  }


def test_done_1h_rolls_across_passes_and_drops_jobs_older_than_an_hour(
  census, monkeypatch
):
  """done_1h counts the last hour's finished jobs of every pass.

  hpcperfstats04 2026-12-22: each pass's fresh reporter printed done_1h:0
  while totals done rose (METRICS-COMPLETIONS).
  """
  clock = [10_000.0]
  monkeypatch.setattr(um.time, "monotonic", lambda: clock[0])

  def done_1h() -> int:
    return int(_group(_tokens(census.line())["jobs"])["done_1h"])

  with _Pass(census) as p:
    p.reporter.sync_completed_total(5)
  clock[0] += 1800.0
  with _Pass(census) as p:
    assert done_1h() == 5
    p.reporter.sync_completed_total(2)
    assert done_1h() == 7
    assert _group(_tokens(census.line())["jobs"])["done"] == "2"
  clock[0] += 1900.0
  with _Pass(census):
    assert done_1h() == 2
  clock[0] += 3600.0
  with _Pass(census):
    assert done_1h() == 0


def test_stall_exit_and_prewarm_worker_replacements_count(census, monkeypatch):
  """A stall exit counts once; worker replacements are the pool's own."""
  from hpcperfstats.analysis.metrics.lib import prewarm_process_pool as ppp

  monkeypatch.setattr(ppp, "_POOL", SimpleNamespace(rebuilds=2))
  with _Pass(census, stall_exit_triggered=1):
    pass
  totals = _group(_tokens(census.line())["totals"])
  assert totals["stall_exit"] == "1"
  assert totals["prewarm_worker_replaced"] == "2"


def test_loop_idle_listing_phaseb_brake_and_pub_ef_tokens(census, monkeypatch):
  """Each process token reads its own source; unknown values print '-'."""
  monkeypatch.setattr(um, "_LOOP_BEATS", {})
  monkeypatch.setattr(um, "_ARTIFACT_CATCHUP_LAST_SCAN", {})
  status = {k: v for k, v in um._PUBLIC_EF_STATUS.items() if k != "last_mono"}
  monkeypatch.setattr(um, "_PUBLIC_EF_STATUS", status)
  monkeypatch.setattr(um, "_backfill_rate_brake_blocked", lambda: False)
  tok = _tokens(census.line())
  assert _group(tok["idle_s"]) == {
    "producer": "-",
    "rescan": "-",
    "pub_ef": "-",
  }
  assert _group(tok["phaseb"]) == {
    "days_due": "0",
    "last_age_s": "-",
    "listed": "0",
  }
  assert tok["brake"] == "off"
  assert tok["pub_ef_age_s"] == "-"
  assert _group(tok["pass"])["listing"] == "-"

  now = time.monotonic()
  um._loop_beat("producer")
  um._ARTIFACT_CATCHUP_LAST_SCAN.update(
    {"d1": now - um.ARTIFACT_CATCHUP_INTERVAL_S - 5, "d2": now - 10}
  )
  um._record_public_ef_refresh({"degraded": 0})
  monkeypatch.setattr(um, "_backfill_rate_brake_blocked", lambda: True)
  with _Pass(census, days_pending=1):
    tok = _tokens(census.line())
    assert _group(tok["pass"])["listing"] == "open"
  assert _group(tok["idle_s"])["producer"] == "0"
  assert _group(tok["phaseb"])["days_due"] == "1"
  assert int(_group(tok["phaseb"])["last_age_s"]) in (10, 11)
  assert tok["brake"] == "on"
  assert tok["pub_ef_age_s"] == "0"
  with _Pass(census, days_pending=0):
    assert _group(_tokens(census.line())["pass"])["listing"] == "done"


def test_ready_oldest_age_stamps_refs_on_first_sight():
  """A ref's age counts from the first census that saw it in the queue."""
  a, b = SimpleNamespace(jid="a"), SimpleNamespace(jid="b")
  assert um._ready_oldest_s(deque(), now=100.0) == "-"
  assert um._ready_oldest_s(deque([a]), now=100.0) == "0"
  assert um._ready_oldest_s(deque([b, a]), now=130.0) == "30"
  assert um._ready_oldest_s(deque([b]), now=160.0) == "30"


def test_a_new_process_starts_its_totals_at_zero(census):
  """Totals are process-lifetime: a restart (new census) resets them."""
  with _Pass(census) as p:
    p.reporter.sync_completed_total(5)
  fresh = um._ProcessCensus(interval_s=3600)
  assert _group(_tokens(fresh.line())["totals"])["done"] == "0"


def test_reporter_prints_its_own_line_without_a_process_census(monkeypatch):
  """One-shot and explicit-date runs keep the per-pass census thread."""
  monkeypatch.setattr(um, "_PROCESS_CENSUS", None)
  reporter = um._CompletionReporter(report_interval_s=3600)
  reporter.start()
  try:
    assert reporter._thread is not None
  finally:
    reporter.stop()


def test_continuous_scheduler_runs_the_census_and_times_each_pass(
  monkeypatch, tmp_path
):
  """The census thread lives for the loop; pass lines carry pass_s and done."""
  lines: list[str] = []
  started, stopped = [], []

  class _Refresher:
    def __init__(self, *_a, **_k):
      pass

    start = stop = lambda self: None

    def snapshot(self):
      return {}

  real = um._ProcessCensus

  class _Census(real):
    def start(self):
      started.append(self)

    def stop(self):
      stopped.append(self)

  monkeypatch.setattr(um, "_ProcessCensus", _Census)
  monkeypatch.setattr(um, "log_print", lambda m, *a, **k: lines.append(m))
  monkeypatch.setattr(um.cfg, "get_archive_dir_path", lambda: str(tmp_path))
  monkeypatch.setattr(um, "_PublicEfRefresher", _Refresher)
  monkeypatch.setattr(um, "PerformanceRankRefresher", _Refresher)
  monkeypatch.setattr(um, "close_old_connections", lambda: None)
  monkeypatch.setattr(um.connections, "close_all", lambda: None)
  monkeypatch.setattr(um, "sleep_until_shutdown", lambda *a, **k: None)
  monkeypatch.setattr(um, "shutdown_requested", [False])
  passes = []

  def _pass(_dates, **_kwargs):
    passes.append(1)
    um.shutdown_requested[0] = len(passes) >= 2

  monkeypatch.setattr(um, "update_metrics_for_dates", _pass)
  um._run_continuous_scheduler()
  assert len(started) == 1 and stopped == started
  assert um._PROCESS_CENSUS is None
  done = [ln for ln in lines if ln.startswith("metrics scheduler: pass 1 done")]
  assert len(done) == 1
  assert " pass_s=" in done[0] and " done=0 " in done[0]


def test_each_idle_loop_beats_inside_its_own_loop():
  """producer, rescan and pub_ef beat once per iteration of their loop."""
  import inspect

  src = inspect.getsource(um)
  for name, loop in (
    ("producer", "def _producer_loop"),
    ("rescan", "def _rescan_loop"),
    ("pub_ef", "class _PublicEfRefresher"),
  ):
    body = src[src.index(loop) :]
    beat = body.index(f'_loop_beat("{name}")')
    assert body.index("while not ") < beat < body.index("while not ") + 120


def _parked(release) -> None:
  """Stand-in for a drain thread blocked on something that never ends."""
  release.wait(30)


@pytest.fixture
def stack_lines(monkeypatch):
  """Lines logged by the census and by the shared stack sampler."""
  from hpcperfstats.lib import thread_stacks

  lines: list[str] = []
  monkeypatch.setattr(um, "log_print", lambda m, *a, **k: lines.append(m))
  monkeypatch.setattr(
    thread_stacks, "log_print", lambda m, *a, **k: lines.append(m)
  )
  return lines


def test_drain_stack_sampled_once_after_threshold_folded(stack_lines):
  """hpcperfstats03 2026-12-18: update_metrics got SIGTERM, logged one census
  line in 130 s and was SIGKILLed (drain_killed) with nothing showing what
  it waited on. The census now logs one stack sample of the other threads
  once UPDATE_METRICS_DRAIN_STACK_AFTER_S has passed since it first saw the
  flag: none before, exactly one however often it polls, identical stacks
  folded into n=, the census thread itself left out."""
  import threading

  stopped = []
  census = um._ProcessCensus(
    interval_s=3600, on_shutdown=lambda: stopped.append(1)
  )
  after = um.UPDATE_METRICS_DRAIN_STACK_AFTER_S
  release = threading.Event()
  parked = [
    threading.Thread(target=_parked, args=(release,), name=f"drain-{i}")
    for i in range(2)
  ]
  for t in parked:
    t.start()
  try:
    for now in (100.0, 100.0 + after / 2, 100.0 + after - 0.01):
      census._on_shutdown_poll(now)
    assert stopped == [1]
    assert not [m for m in stack_lines if "drain stack" in m]
    for step in range(10):
      census._on_shutdown_poll(100.0 + after + step)
  finally:
    release.set()
    for t in parked:
      t.join()
  drain = [m for m in stack_lines if m.startswith("metrics drain stack ")]
  folded = [m for m in drain if "_parked" in m]
  assert len(folded) == 1, drain
  assert f" after_s={int(after)} n=2 threads=drain-0,drain-1 " in folded[0]
  assert stopped == [1]
  me = threading.current_thread().name
  assert all(me not in m.split(" stack=", 1)[0] for m in drain), drain


def test_drain_stack_failure_is_one_warning_and_census_keeps_running(
  monkeypatch, stack_lines
):
  """A failing sample logs one WARNING, is not retried, and the census
  thread keeps logging its line."""
  from hpcperfstats.lib import thread_stacks

  def _boom():
    raise RuntimeError("frames unavailable")

  monkeypatch.setattr(thread_stacks.sys, "_current_frames", _boom)
  monkeypatch.setattr(um, "UPDATE_METRICS_DRAIN_STACK_AFTER_S", 0.0)
  monkeypatch.setattr(um, "SHUTDOWN_POLL_S", 0.01)
  monkeypatch.setattr(um, "shutdown_requested", [True])
  census = um._ProcessCensus(interval_s=3600)
  census._interval_s = 0.05
  census.start()
  try:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not any(
      m.startswith("metrics census ") for m in stack_lines
    ):
      time.sleep(0.01)
  finally:
    census.stop()
  warnings = [m for m in stack_lines if "drain stack" in m]
  assert warnings == [
    "WARNING metrics drain stack failed: RuntimeError: frames unavailable"
  ]
  assert any(m.startswith("metrics census ") for m in stack_lines)
  assert not census._thread.is_alive()


def _progress_census(monkeypatch, stats: dict) -> um._ProcessCensus:
  """A census whose attached pass reports ``stats``; stall window 900 s."""
  monkeypatch.setattr(um.cfg, "get_metrics_run_stall_timeout_s", lambda: 900)
  census = um._ProcessCensus(interval_s=3600)
  reporter = um._CompletionReporter()
  reporter.set_extra_stats_getter(lambda: dict(stats))
  census.attach(reporter)
  return census


def test_progress_stall_stack_sampled_once_per_no_progress_episode(
  monkeypatch, stack_lines
):
  """hpcperfstats04 2026-12-18 18:25-22:20 CST: 120 jobs sat in flight,
  none finished for 956 s and then about one a minute, and the census
  admit= token vanished: the sliding session loop itself was blocked, so
  its own stall sample never ran and nothing showed what it waited on. The
  census now samples every other thread once per episode in which jobs are
  in flight and none finished for metrics_run_stall_timeout_s; a finished
  job ends the episode, and the next one samples again."""
  import threading

  stats = {"inflight_jids": 120, "compute_batch_idle_s": 100.0}
  census = _progress_census(monkeypatch, stats)
  release = threading.Event()
  parked = threading.Thread(target=_parked, args=(release,), name="sess-0")
  parked.start()
  try:
    census._on_progress_poll()
    assert not [m for m in stack_lines if "progress stall" in m]
    stats["compute_batch_idle_s"] = 956.3
    for _ in range(3):
      census._on_progress_poll()
    first = [m for m in stack_lines if "_parked" in m]
    assert len(first) == 1, stack_lines
    assert first[0].startswith(
      "metrics progress stall stack idle_s=956 inflight=120 n=1 threads=sess-0 "
    )
    stats["compute_batch_idle_s"] = 6.1
    census._on_progress_poll()
    stats["compute_batch_idle_s"] = 901.0
    census._on_progress_poll()
  finally:
    release.set()
    parked.join()
  assert len([m for m in stack_lines if "_parked" in m]) == 2
  me = threading.current_thread().name
  sampled = [m for m in stack_lines if "progress stall stack" in m]
  assert all(me not in m.split(" stack=", 1)[0] for m in sampled)


def test_progress_stall_stack_needs_jobs_in_flight_and_a_pass(
  monkeypatch, stack_lines
):
  """An idle pipeline (nothing in flight) or no running pass is not a
  no-progress episode, however old the batch clock is."""
  _progress_census(
    monkeypatch, {"inflight_jids": 0, "compute_batch_idle_s": 5000.0}
  )._on_progress_poll()
  um._ProcessCensus(interval_s=3600)._on_progress_poll()
  assert not [m for m in stack_lines if "progress stall" in m]


def test_progress_stall_stack_failure_is_one_warning(monkeypatch, stack_lines):
  """A failing sample logs one WARNING per episode and acts on nothing."""
  from hpcperfstats.lib import thread_stacks

  def _boom():
    raise RuntimeError("frames unavailable")

  monkeypatch.setattr(thread_stacks.sys, "_current_frames", _boom)
  census = _progress_census(
    monkeypatch, {"inflight_jids": 3, "compute_batch_idle_s": 1000.0}
  )
  census._on_progress_poll()
  census._on_progress_poll()
  assert [m for m in stack_lines if "progress stall" in m] == [
    "WARNING metrics progress stall stack failed: RuntimeError: frames"
    " unavailable"
  ]

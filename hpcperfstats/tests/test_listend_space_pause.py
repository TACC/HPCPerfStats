"""listend stops consuming while the archive filesystem is below its floor.

The pause is a consume stop, never a nack: undispatched messages stay in
the broker and, once its disk limit blocks publishers, in the node spools.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

import hpcperfstats.listend as ld
from hpcperfstats.dbload.lib import archive_space_budget as budget

HOST = "c401-001.demo.cluster.local"
BODY = f"\n1795343696.933871 100 {HOST}\ncpu 0 1 2 3\n".encode()
GIB = 1 << 30
SIZE = 1000 * GIB


class _Disk:
  """A filesystem whose free space the test sets."""

  def __init__(self, free):
    self.free = free
    self.reads = 0

  def usage(self, _path):
    self.reads += 1
    if self.free is None:
      return None
    return SimpleNamespace(total=SIZE, used=SIZE - self.free, free=self.free)


@pytest.fixture
def disk(monkeypatch, tmp_path):
  d = _Disk(SIZE // 2)
  monkeypatch.setattr(budget, "_disk_usage", d.usage)
  monkeypatch.setattr(ld.cfg, "get_archive_dir_path", lambda: str(tmp_path))
  monkeypatch.setattr(ld.cfg, "get_archive_space_low_pct", lambda: 5.0)
  monkeypatch.setattr(
    ld.cfg, "get_sync_archive_min_free_bytes", lambda: 10 * GIB
  )
  monkeypatch.setattr(ld, "SPACE_CHECK_INTERVAL_S", 0.0)
  monkeypatch.setattr(ld, "_space_next_check", 0.0)
  monkeypatch.setattr(ld, "_space_pause_since", None)
  monkeypatch.setattr(ld, "_space_pause_log", ld.LogThrottle(600.0))
  monkeypatch.setattr(ld, "_space_pause_released_log", ld.LogThrottle(600.0))
  monkeypatch.setattr(ld, "_archive_pool_started", False)
  monkeypatch.setattr(ld, "_enqueue_recent_host_update", lambda h: None)
  d.logs = []
  monkeypatch.setattr(ld, "log_print", lambda m, **_k: d.logs.append(str(m)))
  ld._release_sticky_archive_writer()
  yield d
  ld._release_sticky_archive_writer()


@pytest.fixture
def levels(disk):
  t = budget.tiers("/")
  assert t.listend_floor < t.listend_resume
  return t


class _Channel:
  is_closed = False

  def __init__(self):
    self.acked, self.nacked, self.stops = [], [], 0

  def basic_ack(self, delivery_tag=None):
    self.acked.append(delivery_tag)

  def basic_nack(self, delivery_tag=None, requeue=False):
    self.nacked.append(delivery_tag)

  def stop_consuming(self):
    self.stops += 1


def _deliver(channel, tag=1):
  frame = SimpleNamespace(delivery_tag=tag, redelivered=False)
  ld.on_message(channel, frame, None, BODY)


def test_pauses_below_the_floor_and_resumes_at_the_resume_level(disk, levels):
  assert not ld._space_pause_active()
  disk.free = levels.listend_floor - 1
  assert ld._space_pause_active()
  disk.free = levels.listend_resume - 1
  assert ld._space_pause_active()
  disk.free = levels.listend_resume
  assert not ld._space_pause_active()
  stop, release = disk.logs
  assert stop.startswith("listend space pause: consume stopped free=")
  assert f"floor={budget.format_bytes(levels.listend_floor)}" in stop
  assert release.startswith("listend space pause released: consume resumes")


def test_a_delivery_below_the_floor_is_written_acked_and_stops_consume(
  disk, levels
):
  """The delivery in hand is kept; nothing is nacked back in a loop."""
  disk.free = levels.listend_floor - 1
  ch = _Channel()
  _deliver(ch)
  assert (ch.acked, ch.nacked, ch.stops) == ([1], [], 1)
  assert ld._consume_pause_requested(None)


def test_no_stop_with_room(disk):
  ch = _Channel()
  _deliver(ch)
  assert (ch.acked, ch.stops) == ([1], 0)
  assert not ld._consume_pause_requested(None)


def test_an_unreadable_filesystem_never_pauses(disk):
  disk.free = None
  assert not ld._space_pause_active()


def test_wait_pumps_heartbeats_until_there_is_room(disk, levels):
  disk.free = levels.listend_floor - 1
  pumps = []

  def _pump(time_limit=None):
    pumps.append(time_limit)
    if len(pumps) == 3:
      disk.free = levels.listend_resume

  conn = SimpleNamespace(is_closed=False, process_data_events=_pump)
  assert ld._wait_for_consume_resume(conn) is True
  assert len(pumps) == 3


def test_restart_below_the_floor_binds_no_consumer(disk, levels, monkeypatch):
  """The pause is recomputed from free space, before the first bind."""
  disk.free = levels.listend_floor - 1
  binds = []
  stop = ld._idle_monitor_stop_event

  class _Conn:
    is_closed = False

    def channel(self):
      return SimpleNamespace(basic_qos=lambda **_k: None, is_closed=False)

    def process_data_events(self, time_limit=None):
      stop.set()

    def close(self):
      self.is_closed = True

  m = monkeypatch.setattr
  m(ld.cfg, "get_rmq_server", lambda: "rabbitmq")
  m(ld.cfg, "get_rmq_queue", lambda: "stats")
  m(ld.pika, "BlockingConnection", lambda _p: _Conn())
  m(ld, "declare_durable_quorum_queue", lambda ch, _q, **_k: ch)
  m(ld, "set_thread_role", lambda *_a, **_k: None)
  m(ld, "_get_rmq_queue_depth_for_monitor", lambda: 0)
  m(ld, "ensure_ingest_delivery_limit_policy", lambda _q: ("ok", "-"))
  m(ld, "_bind_listend_consume", lambda *a, **_k: binds.append(a))
  m(ld, "_close_amqp_channel_and_connection_gracefully", lambda *_a: None)
  m(ld, "_amqp_consumer_count", 2)
  stop.clear()
  t = threading.Thread(
    target=ld._amqp_consumer_main, args=(ld._AmqpConsumeSession(0),)
  )
  try:
    t.start()
    t.join(30)
    assert not t.is_alive()
  finally:
    stop.set()
    t.join(5)
    stop.clear()
  assert binds == []


def test_free_space_is_read_at_most_once_per_interval(disk, monkeypatch):
  monkeypatch.setattr(ld, "SPACE_CHECK_INTERVAL_S", 3600.0)
  ld._space_pause_active()
  first = disk.reads
  for _ in range(100):
    ld._space_pause_active()
  assert disk.reads == first > 0


def test_census_reports_the_pause(disk, levels):
  assert " space_paused_s=0 " in ld._listend_census_line() + " "
  before = ld._listend_totals["space_pause"]
  disk.free = levels.listend_floor - 1
  ld._space_pause_active()
  ld._space_pause_since -= 90
  line = ld._listend_census_line()
  assert " space_paused_s=90 " in line + " "
  assert f" space_pause_total={before + 1} " in line


def test_main_rejects_a_zero_space_percentage(monkeypatch):
  """Same startup check as sync_timedb: the key has no off value."""
  import hpcperfstats.dbload.lib.pg_slot_budget as slots
  import hpcperfstats.dbload.lib.process_title as title
  import hpcperfstats.dbload.lib.python_abi_startup_log as abi

  def _reject():
    raise ValueError("archive_space_low_pct")

  monkeypatch.setattr(title, "set_daemon_process_title", lambda **_k: None)
  monkeypatch.setattr(abi, "log_python_abi_startup", lambda: None)
  monkeypatch.setattr(slots, "log_pg_slot_budget_if_needed", lambda **_k: None)
  monkeypatch.setattr(ld.cfg, "validate_archive_space_settings", _reject)
  with pytest.raises(ValueError, match="archive_space_low_pct"):
    ld.main()

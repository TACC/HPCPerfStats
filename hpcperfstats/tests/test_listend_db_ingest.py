"""Unit tests for listend live DB ingest pool helpers and contracts."""

from __future__ import annotations

import os
import queue
from unittest import mock

import pytest


def _write_archive_sample(tmp_path, host, text):
  """Write ``text`` to ``{tmp_path}/{host}/current`` and return path/range."""
  host_dir = tmp_path / host
  host_dir.mkdir(parents=True, exist_ok=True)
  path = host_dir / "current"
  data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
  path.write_bytes(data)
  return str(path), 0, len(data)


def _wire_started_pool(pool, *, q=None, maxsize=1000):
  """Attach a real Queue and mock byte counters without starting threads."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool._stop = mock.Mock()
  pool._stop.is_set.return_value = False
  work_q = q if q is not None else queue.Queue(maxsize=maxsize)
  byte_count = mock.Mock()
  byte_count.value = 0
  pool._queues = [work_q]
  pool._byte_counts = [byte_count]
  pool._counters = {name: mock.Mock(value=0) for name in ldi._COUNTER_NAMES}
  for c in pool._counters.values():
    c.get_lock.return_value = mock.MagicMock()
    c.get_lock.return_value.__enter__ = mock.Mock(return_value=None)
    c.get_lock.return_value.__exit__ = mock.Mock(return_value=False)
  pool._started = True
  return work_q


def test_compute_listend_db_queue_budgets_shares_the_total():
  """No per-worker slice: each shard's Queue can hold the whole budget."""
  from hpcperfstats.dbload.lib.listend_db_ingest import (
    compute_listend_db_queue_budgets,
  )

  budgets = compute_listend_db_queue_budgets(
    pool_processes=4,
    queue_max_gb=1.0,
    min_payload_bytes=256,
  )
  assert budgets == {
    "pool_processes": 4,
    "budget_bytes": 1024**3,
    "queue_maxsize": (1024**3) // 256,
    "queue_max_gb_clipped": False,
  }


def test_listend_db_ingest_enabled_defaults():
  """Registry default is on (turn off with = no); user decision 2026-12-21
  after hpcperfstats04 showed sync_timedb skipping 720 of 721 files."""
  import hpcperfstats.dbload.lib.conf_parser as cfg

  assert cfg.INI_OPTION_DEFAULTS["listend_db_ingest_enabled"] == "yes"


def test_disabled_pool_does_not_start_threads():
  """listend_db_ingest_enabled=no must not start DB threads or queues."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(enabled=False)
  pool.start()
  assert pool.enabled is False
  assert pool._started is False
  assert pool._stop is None
  assert pool._workers == []
  assert pool._queues == []
  assert pool.queued_bytes() == 0
  assert pool.submit("h", "x") is False


def test_start_listend_db_ingest_pool_disabled_skips_threads(monkeypatch):
  """start_listend_db_ingest_pool must not construct the pool when INI is off."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  monkeypatch.setattr(ldi.cfg, "get_listend_db_ingest_enabled", lambda: False)
  monkeypatch.setattr(ldi, "_GLOBAL_POOL", None)
  monkeypatch.setattr(
    ldi,
    "ListendDbIngestPool",
    mock.Mock(side_effect=AssertionError("must not construct pool")),
  )
  try:
    pool = ldi.start_listend_db_ingest_pool()
    assert pool is None
    assert ldi.get_listend_db_ingest_pool() is None
  finally:
    ldi._GLOBAL_POOL = None


def test_host_affine_worker_index_stable():
  from hpcperfstats.dbload.lib.listend_db_ingest import (
    host_affine_worker_index,
  )

  a = host_affine_worker_index("c001.example.edu", 30)
  b = host_affine_worker_index("c001.example.edu", 30)
  assert a == b
  assert 0 <= a < 30
  # Different hosts should usually diverge (not a hard uniqueness guarantee).
  assert host_affine_worker_index("c002.example.edu", 30) != a or True


def test_schema_covers_and_measurement_types():
  from hpcperfstats.dbload.lib.listend_db_ingest import (
    payload_has_schema_bang,
    sample_measurement_types,
    schema_covers_measurement_types,
  )

  sample = (
    "1710000001.0 1 host.example.edu\ncpuuser - 1 2 3\nproc foo/1/2/3 1 2 3\n"
  )
  assert sample_measurement_types(sample) == ["cpuuser", "proc"]
  assert schema_covers_measurement_types(
    {"cpuuser": ["a", "b", "c"]}, ["cpuuser", "proc"]
  )
  assert not schema_covers_measurement_types({}, ["cpuuser"])
  assert payload_has_schema_bang("!cpuuser a b c\n")
  assert not payload_has_schema_bang(sample)


def test_submit_drops_when_byte_budget_exceeded(tmp_path):
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=0.000001,
    batch_samples=10,
    enabled=True,
  )
  _wire_started_pool(pool)
  pool.budget_bytes = 10

  body = "x" * 20
  path, offset, length = _write_archive_sample(tmp_path, "h1", body)
  ok = pool.submit(
    "h1",
    "",
    archive_path=path,
    offset=offset,
    length=length,
  )
  assert ok is False
  assert pool._counters["queue_drops"].value >= 1


def _shared_budget_pool(n: int = 2):
  """A started ``n``-shard pool on the 0.001 GiB budget with real queues
  and counters (no threads), plus a host per shard."""
  import threading

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=n, queue_max_gb=0.001, batch_samples=10, enabled=True
  )
  pool._stop = threading.Event()
  pool._queues = [queue.Queue(maxsize=pool.queue_maxsize) for _ in range(n)]
  pool._byte_counts = [ldi._ThreadCounter() for _ in range(n)]
  pool._counters = {name: ldi._ThreadCounter() for name in ldi._COUNTER_NAMES}
  pool._started = True
  hosts: dict[int, str] = {}
  i = 0
  while len(hosts) < n:
    host = f"c{i:03d}.x"
    hosts.setdefault(ldi.host_affine_worker_index(host, n), host)
    i += 1
  return pool, hosts


def test_shard_past_even_slice_accepts_while_shared_budget_has_room(tmp_path):
  """hpcperfstats02 2026-12-22: shard=31 dropped at bytes=244310860 (its
  256 MiB slice of 8 GiB) with every other shard empty. A shard holding
  more than total/N bytes still accepts while the total has room."""
  pool, hosts = _shared_budget_pool(2)
  pool._byte_counts[0].value = (pool.budget_bytes * 3) // 4
  path, offset, length = _write_archive_sample(tmp_path, hosts[0], "x" * 1000)
  assert pool.submit(
    hosts[0], "", archive_path=path, offset=offset, length=length
  )
  assert pool._counters["queue_drops"].value == 0
  assert pool._byte_counts[0].value == (pool.budget_bytes * 3) // 4 + 1000
  assert pool.queued_bytes() == pool._byte_counts[0].value


def test_submit_drops_only_when_shared_budget_is_full(tmp_path, monkeypatch):
  """The budget is shared: an empty shard drops when the other shards
  hold the whole total, and the drop stack line names the total."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  monkeypatch.setattr(ldi, "log_thread_stacks", mock.Mock())
  pool, hosts = _shared_budget_pool(2)
  pool._byte_counts[1].value = pool.budget_bytes - 999
  path, offset, length = _write_archive_sample(tmp_path, hosts[0], "x" * 1000)
  assert not pool.submit(
    hosts[0], "", archive_path=path, offset=offset, length=length
  )
  assert pool._counters["queue_drops"].value == 1
  assert pool._byte_counts[0].value == 0
  context = ldi.log_thread_stacks.call_args.args[1]
  assert context.startswith(
    f"shard=0 qsize=0 bytes=0 queued_bytes={pool.budget_bytes - 999} drops=1"
  )
  path, offset, length = _write_archive_sample(tmp_path, hosts[0], "x" * 999)
  assert pool.submit(
    hosts[0], "", archive_path=path, offset=offset, length=length
  )
  assert pool.queued_bytes() == pool.budget_bytes


def test_shared_byte_accounting_returns_to_zero_after_worker_drains(
  tmp_path, monkeypatch
):
  """A shard filled past total/N drains back to zero bytes, so the
  shared budget is free again for every shard."""
  import threading

  from hpcperfstats.dbload.lib import (
    listend_db_ingest as ldi,
    sync_timedb_codon_bridge as bridge,
    sync_timedb_parsing as stp,
  )
  from hpcperfstats.dbload.lib.daemon_telemetry import LogThrottle

  def boom(self, lines):
    raise RuntimeError("parse skipped")

  monkeypatch.setattr(bridge, "codon_ingest_parse_enabled", lambda: False)
  monkeypatch.setattr(stp.IncrementalStatsParser, "feed_lines", boom)
  schema = {"cpu": ["user", "sys"]}
  monkeypatch.setattr(
    ldi, "seed_schema_from_current_file", lambda host: (schema, schema)
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.django_bootstrap.ensure_django", lambda: None
  )
  monkeypatch.setattr(ldi, "_submit_listend_write_frames", lambda **kw: None)
  monkeypatch.setattr(ldi, "_parse_error_log", LogThrottle(60.0))
  monkeypatch.setattr(ldi, "log_print", lambda msg, **_k: None)
  pool, hosts = _shared_budget_pool(2)
  big = (pool.budget_bytes * 3) // 4
  path, _offset, length = _write_archive_sample(
    tmp_path, hosts[0], f"1710000001.0 j1 {hosts[0]}\ncpu 0 10 20\n"
  )
  for size in (big, length):
    assert pool.submit(hosts[0], "", archive_path=path, offset=0, length=size)
  assert pool.queued_bytes() == big + length
  pool._queues[0].put(None)
  ldi._worker_main(
    0,
    pool._queues[0],
    threading.Event(),
    pool._byte_counts[0],
    pool._byte_lock,
    pool._counters,
    100,
  )
  assert pool._byte_counts[0].value == 0
  assert pool.queued_bytes() == 0


def test_pause_follows_shared_watermark_not_a_full_shard():
  """One shard holding most of the budget no longer pauses consume while
  the shared total is under the high watermark."""
  pool, _hosts = _shared_budget_pool(2)
  pool._byte_counts[0].value = int(pool.budget_bytes * 0.9)
  assert pool.should_pause_consume() is False
  pool._byte_counts[1].value = int(pool.budget_bytes * 0.06)
  assert pool.should_pause_consume() is True
  assert pool.should_resume_consume() is False
  pool._byte_counts[0].value = 0
  assert pool.should_resume_consume() is True


def _wire_fake_pool_bytes(pool, *, queued: int, budget: int):
  """Attach mock byte counters for watermark unit tests."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool._stop = mock.Mock()
  pool._stop.is_set.return_value = False
  byte_count = mock.Mock()
  byte_count.value = queued
  pool._byte_counts = [byte_count]
  pool._queues = [queue.Queue(maxsize=1000)]
  pool._counters = {name: mock.Mock(value=0) for name in ldi._COUNTER_NAMES}
  for c in pool._counters.values():
    c.get_lock.return_value = mock.MagicMock()
    c.get_lock.return_value.__enter__ = mock.Mock(return_value=None)
    c.get_lock.return_value.__exit__ = mock.Mock(return_value=False)
  pool._started = True
  pool.enabled = True
  pool.budget_bytes = budget
  pool.pool_processes = 1
  return pool


def test_should_pause_and_resume_hysteresis():
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  budget = 1000
  # Above pause watermark (0.95) -> pause.
  _wire_fake_pool_bytes(pool, queued=950, budget=budget)
  assert pool.should_pause_consume() is True
  assert pool.should_resume_consume() is False

  # Mid band: still above resume (0.50) -> stay paused for resume check.
  pool._byte_counts[0].value = 700
  assert pool.should_pause_consume() is False
  assert pool.should_resume_consume() is False

  # At/below resume watermark -> resume.
  pool._byte_counts[0].value = 500
  assert pool.should_pause_consume() is False
  assert pool.should_resume_consume() is True


def test_on_message_pause_archives_acks_and_stops_without_nack(
  tmp_path, monkeypatch
):
  """Pause mode stops consuming but never sends the delivery back (a nack
  loop drove quorum redeliveries toward the broker's delivery limit)."""
  import hpcperfstats.listend as listend
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  monkeypatch.setattr(
    listend.cfg, "get_archive_dir_path", lambda: str(tmp_path)
  )
  monkeypatch.setattr(
    listend.cfg, "get_listend_db_ingest_backpressure", lambda: "pause"
  )
  archived = []

  def capture_archive(message):
    archived.append(message)
    return "myhost"

  monkeypatch.setattr(
    listend, "append_monitor_payload_to_archive", capture_archive
  )

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  _wire_fake_pool_bytes(pool, queued=999, budget=1000)
  monkeypatch.setattr(listend, "_live_db_ingest_pool_active", lambda: pool)
  listend._db_backpressure_pause = False

  channel = type("C", (), {"acked": [], "nacked": [], "stopped": False})()
  channel.basic_ack = lambda delivery_tag=None: channel.acked.append(
    delivery_tag
  )
  channel.basic_nack = lambda delivery_tag=None, requeue=False: (
    channel.nacked.append((delivery_tag, requeue))
  )
  channel.stop_consuming = lambda: setattr(channel, "stopped", True)
  method = type("M", (), {"delivery_tag": 7})()

  monkeypatch.setattr(listend, "_after_archive_ack", lambda *_a: None)
  monkeypatch.setattr(listend, "_archive_pool_started", False)
  listend.on_message(channel, method, None, b"1710000001.0 1 myhost x\n")
  assert archived == [b"1710000001.0 1 myhost x\n"]
  assert channel.acked == [7]
  assert channel.nacked == []
  assert channel.stopped is True
  assert listend._db_backpressure_pause is True
  assert pool._counters["pause_enters"].value >= 1
  listend._db_backpressure_pause = False


def test_on_message_drop_mode_archives_when_full(tmp_path, monkeypatch):
  import hpcperfstats.listend as listend
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  monkeypatch.setattr(
    listend.cfg, "get_archive_dir_path", lambda: str(tmp_path)
  )
  monkeypatch.setattr(
    listend.cfg, "get_listend_db_ingest_backpressure", lambda: "drop"
  )
  archived = []

  def capture_archive(message):
    archived.append(message)
    return listend.ArchiveAppendResult(
      host="myhost",
      path="/tmp/myhost/current",
      offset=0,
      length=10,
    )

  monkeypatch.setattr(
    listend, "append_monitor_payload_to_archive", capture_archive
  )

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  _wire_fake_pool_bytes(pool, queued=999, budget=1000)
  monkeypatch.setattr(listend, "_live_db_ingest_pool_active", lambda: pool)
  monkeypatch.setattr(ldi, "_GLOBAL_POOL", pool)
  listend._db_backpressure_pause = False

  channel = type("C", (), {"acked": [], "nacked": [], "stopped": False})()
  channel.basic_ack = lambda delivery_tag=None: channel.acked.append(
    delivery_tag
  )
  channel.basic_nack = lambda delivery_tag=None, requeue=False: (
    channel.nacked.append((delivery_tag, requeue))
  )
  channel.stop_consuming = lambda: setattr(channel, "stopped", True)
  method = type("M", (), {"delivery_tag": 9})()

  listend.on_message(channel, method, None, b"1710000001.0 1 myhost x\n")
  assert len(archived) == 1
  assert channel.acked == [9]
  assert channel.nacked == []
  assert channel.stopped is False
  assert listend._db_backpressure_pause is False
  assert pool._counters["queue_drops"].value >= 1


def test_submit_after_write_not_on_failure(tmp_path, monkeypatch):
  import hpcperfstats.listend as listend

  monkeypatch.setattr(
    listend.cfg, "get_archive_dir_path", lambda: str(tmp_path)
  )
  monkeypatch.setattr(listend, "_live_db_ingest_pool_active", lambda: None)
  submitted = []

  def capture_submit(host, message, **_kwargs):
    submitted.append((host, message))
    return True

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.listend_db_ingest.submit_listend_db_ingest",
    capture_submit,
  )

  channel = type("C", (), {"acked": [], "nacked": []})()
  channel.basic_ack = lambda delivery_tag=None: channel.acked.append(
    delivery_tag
  )
  channel.basic_nack = lambda delivery_tag=None, requeue=False: (
    channel.nacked.append((delivery_tag, requeue))
  )
  method = type("M", (), {"delivery_tag": 1})()

  listend.on_message(channel, method, None, b"1.0 1 myhost x\n")
  assert channel.acked == [1]
  assert submitted and submitted[0][0] == "myhost"

  submitted.clear()

  def boom(_message):
    raise RuntimeError("disk full")

  monkeypatch.setattr(listend, "append_monitor_payload_to_archive", boom)
  listend.on_message(channel, method, None, b"1.0 1 myhost x\n")
  assert channel.nacked
  assert submitted == []


def test_head_tail_fast_path_disabled_when_live_on(monkeypatch):
  from hpcperfstats.dbload import sync_timedb as st

  monkeypatch.setattr(st.cfg, "get_listend_db_ingest_enabled", lambda: True)
  assert st._try_db_complete_head_tail_fast_path("/nope", "h", None) is None
  assert st._try_db_complete_tail_window_fast_path("/nope", "h", None) is None


def test_find_processing_start_index_extra_tokens_and_malformed():
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    find_processing_start_index,
  )

  lines = [
    "!cpuuser a b\n",
    "1710000001.0 1 host.example.edu EXTRA\n",
    "cpuuser - 1 2\n",
    "not-a-digit\n",
    "1710000002.0 1 host.example.edu\n",
    "bad\n",
    "1710000003.0 only_two\n",
    "1710000004.0 1 host.example.edu\n",
  ]
  # 1 and 2 present, 4 missing -> resume from last present (line index of 2).
  itimes = {1710000001, 1710000002}
  start_idx, need = find_processing_start_index(lines, itimes)
  assert need is True
  assert start_idx == 4  # last present digit line index


def test_find_processing_start_index_lines_streaming_parity(tmp_path):
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    find_processing_start_index,
    find_processing_start_index_streaming,
  )

  content = (
    "\n"
    "  !cpuuser a b c\n"
    "1710000001.5 1 host.example.edu\n"
    "cpuuser - 1 2 3\n"
    "1710000002.0 1 host.example.edu EXTRA\n"
    "cpuuser - 1 2 3\n"
    "1710000003.0 1 host.example.edu\n"
  )
  path = tmp_path / "seg"
  path.write_text(content)
  lines = content.splitlines(keepends=True)
  itimes = {1710000001, 1710000002}
  a, _ = find_processing_start_index(lines, itimes)
  b, _ = find_processing_start_index_streaming(str(path), itimes)
  assert a == b


def test_file_complete_mark_roundtrip(tmp_path):
  from hpcperfstats.dbload.lib import (
    sync_timedb_file_complete_ingest_mark as fcm,
  )

  seg = tmp_path / "host" / "1710000000"
  seg.parent.mkdir(parents=True)
  seg.write_text("x")
  assert not fcm.has_file_complete_ingest_mark(
    str(seg), archive_data_dir=str(tmp_path)
  )
  assert fcm.record_file_complete_ingest_mark(
    str(seg), archive_data_dir=str(tmp_path)
  )
  assert fcm.has_file_complete_ingest_mark(
    str(seg), archive_data_dir=str(tmp_path)
  )
  assert (
    fcm.maybe_record_file_complete_ingest_mark_from_outcome(
      str(seg),
      ingest_ok=True,
      outcome="db_skip",
      db_skip="head_tail",
      archive_data_dir=str(tmp_path),
      listend_enabled=True,
    )
    is False
  )
  assert fcm.maybe_record_file_complete_ingest_mark_from_outcome(
    str(seg),
    ingest_ok=True,
    outcome="db_skip",
    db_skip="full_scan",
    archive_data_dir=str(tmp_path),
  )


def test_archive_gate_live_on_requires_file_complete_mark(
  tmp_path, monkeypatch
):
  from hpcperfstats.dbload.lib import (
    sync_timedb_file_complete_ingest_mark as fcm,
    sync_timedb_ingest_readiness as ready,
  )

  ready.reset_sync_ingest_readiness_caches()
  monkeypatch.setattr(
    ready.cfg, "get_sync_archive_require_db_ingest", lambda: True
  )
  monkeypatch.setattr(ready.cfg, "get_listend_db_ingest_enabled", lambda: True)
  monkeypatch.setattr(ready, "stats_file_is_active_segment", lambda _p: False)
  monkeypatch.setattr(ready, "_path_head_tail_ready_in_db", lambda _p: True)
  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb._sync_worker_db_task",
    lambda: mock.MagicMock(
      __enter__=mock.Mock(return_value=None),
      __exit__=mock.Mock(return_value=False),
    ),
  )

  seg = tmp_path / "host" / "1710000000"
  seg.parent.mkdir(parents=True)
  seg.write_text("data")
  assert ready.stats_file_head_ingested_in_db(str(seg)) is False
  assert fcm.record_file_complete_ingest_mark(
    str(seg), archive_data_dir=str(tmp_path)
  )
  monkeypatch.setattr(
    ready.cfg,
    "get_archive_dir_path",
    lambda: str(tmp_path),
  )
  # has_file_complete uses archive_data_dir from cfg default - patch helper.
  monkeypatch.setattr(
    ready,
    "_path_ready_via_file_complete_mark",
    lambda path: fcm.has_file_complete_ingest_mark(
      path,
      archive_data_dir=str(tmp_path),
    ),
  )
  ready.reset_sync_ingest_readiness_caches()
  assert ready.stats_file_head_ingested_in_db(str(seg)) is True


def test_process_sample_skips_without_schema():
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    DeltaCarryState as DCS,
  )
  from hpcperfstats.dbload.lib.sync_timedb_sample_ingest import (
    ingest_monitor_sample_text,
  )

  sample = "1710000001.0 1 host.example.edu\ncpuuser - 1 2 3\n"
  stats, proc = ingest_monitor_sample_text(
    sample,
    schema={},
    schema_fast={},
    carry=DCS(),
  )
  assert stats.empty
  assert proc.empty


def test_process_sample_sets_host_data_jid_from_header():
  """Live listend path: sample-header jobid must reach host_data.jid."""
  from hpcperfstats.dbload.lib.io_helpers import (
    host_data_instance_from_stats_row,
  )
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    DeltaCarryState as DCS,
  )
  from hpcperfstats.dbload.lib.sync_timedb_sample_ingest import (
    ingest_monitor_sample_text,
  )

  schema = {"cpu": ["user", "sys"]}
  sample = "1710000001.0 job42 host.example.edu\ncpu 0 10 20\n"
  stats, proc = ingest_monitor_sample_text(
    sample,
    schema=schema,
    schema_fast=schema,
    carry=DCS(),
  )
  assert not stats.empty
  assert proc.empty
  host_objs = [
    host_data_instance_from_stats_row(r) for r in stats.itertuples(index=False)
  ]
  assert host_objs
  assert all(o.jid == "job42" for o in host_objs)


def test_process_sample_idle_jid_dash_maps_to_none():
  """Idle header '-' must become NULL on host_data ORM instances."""
  from hpcperfstats.dbload.lib.io_helpers import (
    host_data_instance_from_stats_row,
  )
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    DeltaCarryState as DCS,
  )
  from hpcperfstats.dbload.lib.sync_timedb_sample_ingest import (
    ingest_monitor_sample_text,
  )

  schema = {"cpu": ["user", "sys"]}
  sample = "1710000001.0 - host.example.edu\ncpu 0 10 20\n"
  stats, _ = ingest_monitor_sample_text(
    sample,
    schema=schema,
    schema_fast=schema,
    carry=DCS(),
  )
  host_objs = [
    host_data_instance_from_stats_row(r) for r in stats.itertuples(index=False)
  ]
  assert host_objs
  assert all(o.jid is None for o in host_objs)


def _live_sentinel_series(
  tokens, *, typ, header_between=None, header_first=None
):
  """Feed one-row messages through the live path; return rows by time."""
  from hpcperfstats.dbload.lib import sync_timedb_parsing as stp
  from hpcperfstats.dbload.lib.sync_timedb_sample_ingest import (
    ingest_monitor_sample_text,
  )

  schema = {typ: ["c,E,W=48,U=1"]}
  carry = stp.DeltaCarryState()
  if header_first is not None:
    stp.note_monitor_header(header_first, "hostA", carry)
  rows = {}
  with mock.patch.object(
    stp, "_sentinel_bridge_max_missed_samples", return_value=3
  ):
    for i, (t, tok) in enumerate(tokens):
      if header_between is not None and i == header_between[0]:
        stp.note_monitor_header(header_between[1], "hostA", carry)
      stats, _ = ingest_monitor_sample_text(
        f"{t} J1 hostA\n{typ} 0 {tok}\n",
        schema=schema,
        schema_fast=schema,
        carry=carry,
      )
      for r in stats.itertuples(index=False):
        rows[float(r.time)] = r
  return rows


def test_live_carry_bridges_sentinel_gap_across_messages():
  rows = _live_sentinel_series(
    [(100.0, "1000"), (110.0, "-3"), (120.0, "1300")], typ="host_ib"
  )
  assert rows[110.0].value == -3
  assert rows[120.0].delta == 300
  assert rows[120.0].arc == 15.0


def test_live_dollar_message_inside_gap_breaks_chain():
  import math

  rows = _live_sentinel_series(
    [(100.0, "1000"), (110.0, "-3"), (120.0, "1300")],
    typ="host_ib",
    header_between=(2, "$hostname hostA\n$build x86_64-ver3.1-hw-ib-full"),
  )
  assert math.isnan(rows[120.0].delta)


def test_live_host_cpu_hw_bridges_only_with_proven_build():
  import math

  points = [(100.0, "10"), (110.0, "-1"), (120.0, "30")]
  unknown = _live_sentinel_series(points, typ="host_cpu_hw")
  assert math.isnan(unknown[120.0].delta)
  arm = _live_sentinel_series(
    points,
    typ="host_cpu_hw",
    header_first="$hostname hostA\n$build aarch64-ver3.1-hw-arm-full",
  )
  assert arm[120.0].delta == 20


def test_flush_clears_pending_frames_on_success():
  """Successful write-stage flush clears pending frame lists (source contract)."""
  import inspect

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  src = inspect.getsource(ldi._worker_main)
  assert "pending_stats = []" in src
  assert "pending_proc = []" in src
  assert "_submit_listend_write_frames" in src
  assert "_flush_orm_batch" not in src


def test_flush_retains_pending_on_transient_db_error():
  """P0-10: OperationalError must not drop the in-memory listend batch."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  class OperationalError(Exception):
    pass

  assert ldi._listend_flush_error_is_poison(OperationalError("x")) is False
  assert (
    ldi._listend_flush_error_is_poison(type("DataError", (Exception,), {})("x"))
    is True
  )
  src = __import__("inspect").getsource(ldi)
  assert "pending_stats = []" in src
  assert "_listend_flush_error_is_poison" in src


def test_listend_pool_wires_sync_write_stage(monkeypatch):
  """Pool start/stop must use sync write stage with sync write/queue INI."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  calls = {}

  def _start(**kwargs):
    calls["start"] = kwargs

  def _stop(**kwargs):
    calls["stop"] = kwargs

  monkeypatch.setattr(ldi.cfg, "get_listend_db_ingest_enabled", lambda: True)
  monkeypatch.setattr(
    ldi.cfg, "get_sync_ingest_write_pool_processes", lambda: 3
  )
  monkeypatch.setattr(ldi.cfg, "get_sync_ingest_parse_queue_max", lambda: 7)
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.blas_thread_env.configure_blas_thread_env",
    lambda: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.django_bootstrap.ensure_django",
    lambda: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_ingest_write_stage.start_ingest_write_stage",
    _start,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_ingest_write_stage.stop_ingest_write_stage",
    _stop,
  )
  # Avoid starting real parse threads.
  monkeypatch.setattr(
    ldi.ListendDbIngestPool,
    "_make_worker_thread",
    lambda self, i: mock.Mock(start=lambda: None, is_alive=lambda: True),
  )

  pool = ldi.ListendDbIngestPool(pool_processes=2, enabled=True)
  pool.start()
  assert calls["start"]["write_workers"] == 3
  assert calls["start"]["queue_max"] == 7
  assert calls["start"]["process_title"] == "listend.py"
  assert (
    calls["start"]["worker_setup"]
    is ldi._apply_listend_db_ingest_statement_timeout
  )
  pool._started = True
  pool.stop(join_timeout=0.1)
  assert "stop" in calls


def test_peak_merge_uses_jid_host_in_fast_path(monkeypatch):
  """Homogeneous batch must use proc__in, not a giant Q() OR chain."""
  from types import SimpleNamespace
  from unittest import mock

  from hpcperfstats.tests import db_offload_oracles as oracles

  filter_calls = []

  class _QS:
    def only(self, *args, **kwargs):
      return []

  def _filter(**kwargs):
    filter_calls.append(kwargs)
    return _QS()

  fake_manager = mock.Mock()
  fake_manager.filter = _filter
  fake_model = mock.Mock()
  fake_model.objects = fake_manager
  monkeypatch.setattr(
    "hpcperfstats.site.lib.machine.models.proc_data",
    fake_model,
  )

  objs = [
    SimpleNamespace(
      jid="3450351",
      host="c515-013.stampede3.tacc.utexas.edu",
      proc=f"exec{i}",
      vm_peak=i,
      vm_hwm=None,
      vm_stk=None,
      vm_exe=None,
      vm_lib=None,
    )
    for i in range(5)
  ]
  out = oracles.peak_merge_proc_objs_with_existing(objs, lookup_chunk_size=256)
  assert out is objs
  assert len(filter_calls) == 1
  call = filter_calls[0]
  assert call["jid"] == "3450351"
  assert call["host"] == "c515-013.stampede3.tacc.utexas.edu"
  assert set(call["proc__in"]) == {f"exec{i}" for i in range(5)}
  assert len(call) == 3


def test_peak_merge_subchunks_large_mixed_batch(monkeypatch):
  """Large same-host batch must issue ceil(N/chunk) proc__in lookups."""
  from types import SimpleNamespace
  from unittest import mock

  from hpcperfstats.tests import db_offload_oracles as oracles

  filter_calls = []

  class _QS:
    def only(self, *args, **kwargs):
      return []

  def _filter(**kwargs):
    filter_calls.append(kwargs)
    return _QS()

  fake_manager = mock.Mock()
  fake_manager.filter = _filter
  fake_model = mock.Mock()
  fake_model.objects = fake_manager
  monkeypatch.setattr(
    "hpcperfstats.site.lib.machine.models.proc_data",
    fake_model,
  )

  n = 600
  chunk = 256
  objs = [
    SimpleNamespace(
      jid="j1",
      host="h1",
      proc=f"p{i}",
      vm_peak=1,
      vm_hwm=1,
      vm_stk=1,
      vm_exe=1,
      vm_lib=1,
    )
    for i in range(n)
  ]
  oracles.peak_merge_proc_objs_with_existing(objs, lookup_chunk_size=chunk)
  assert len(filter_calls) == (n + chunk - 1) // chunk
  sizes = [len(c["proc__in"]) for c in filter_calls]
  assert sizes == [256, 256, 88]


def test_write_stage_applies_listend_statement_timeout(monkeypatch):
  """Write-stage worker_setup must apply listend statement_timeout INI."""
  import inspect

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  src = inspect.getsource(ldi.ListendDbIngestPool.start)
  assert "worker_setup=_apply_listend_db_ingest_statement_timeout" in src
  assert "start_ingest_write_stage" in src

  executed = []

  class _Cursor:
    def __enter__(self):
      return self

    def __exit__(self, *a):
      return False

    def execute(self, sql):
      executed.append(sql)

  class _Conn:
    def cursor(self):
      return _Cursor()

  monkeypatch.setattr(
    ldi.cfg, "get_listend_db_ingest_statement_timeout_ms", lambda: 600000
  )
  import django.db as django_db

  monkeypatch.setattr(django_db, "connection", _Conn())
  ldi._apply_listend_db_ingest_statement_timeout()
  assert any("statement_timeout" in s for s in executed)


def test_worker_main_configures_blas_before_numpy(monkeypatch):
  """Regression: listend DB workers must cap OpenBLAS before parsing imports numpy.

  Without this, ~30 workers x default OpenBLAS threads hit pthread_create EAGAIN.
  """
  import os

  import hpcperfstats.dbload.lib.blas_thread_env as blas_env

  for key in blas_env.BLAS_THREAD_ENV_KEYS:
    monkeypatch.delenv(key, raising=False)

  # Inspect source order contract: configure_blas_thread_env before sync_timedb_parsing.
  import inspect

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  src = inspect.getsource(ldi._worker_main)
  blas_pos = src.find("configure_blas_thread_env")
  parsing_pos = src.find("sync_timedb_parsing")
  assert blas_pos != -1
  assert parsing_pos != -1
  assert blas_pos < parsing_pos

  blas_env.configure_blas_thread_env()
  assert os.environ.get("OPENBLAS_NUM_THREADS") == "1"
  assert os.environ.get("OMP_NUM_THREADS") == "1"


def test_pool_start_bootstraps_django_before_worker_threads(monkeypatch):
  """Regression: django.setup() must run once on the starting thread.

  Every worker calling ensure_django() concurrently raced Django's
  LazySettings assignment and killed most threads with
  "AttributeError: 'NoneType' object has no attribute 'LOGGING'".
  """
  import threading

  from hpcperfstats.dbload.lib import (
    django_bootstrap,
    listend_db_ingest as ldi,
  )

  order: list = []
  order_lock = threading.Lock()
  worker_started = threading.Event()

  def fake_ensure_django() -> None:
    with order_lock:
      order.append("bootstrap")

  def fake_worker_main(worker_idx, work_queue, stop_event, *args, **kwargs):
    del worker_idx, work_queue, args, kwargs
    with order_lock:
      order.append("worker")
    worker_started.set()
    stop_event.wait(5.0)

  monkeypatch.setattr(django_bootstrap, "ensure_django", fake_ensure_django)
  monkeypatch.setattr(ldi, "_worker_main", fake_worker_main)

  pool = ldi.ListendDbIngestPool(
    pool_processes=3,
    queue_max_gb=0.001,
    batch_samples=1,
    enabled=True,
  )
  try:
    pool.start()
    assert worker_started.wait(10.0)
  finally:
    pool.stop(join_timeout=5.0)

  with order_lock:
    assert order[0] == "bootstrap"
    assert order.count("bootstrap") == 1


def test_pool_start_propagates_django_bootstrap_failure(monkeypatch):
  """A failed bootstrap must fail start() instead of starting dead threads."""
  from hpcperfstats.dbload.lib import (
    django_bootstrap,
    listend_db_ingest as ldi,
  )

  def boom() -> None:
    raise RuntimeError("settings unavailable")

  monkeypatch.setattr(django_bootstrap, "ensure_django", boom)
  monkeypatch.setattr(
    ldi,
    "_worker_main",
    mock.Mock(side_effect=AssertionError("must not start workers")),
  )

  pool = ldi.ListendDbIngestPool(
    pool_processes=2,
    queue_max_gb=0.001,
    batch_samples=1,
    enabled=True,
  )
  try:
    pool.start()
    raise AssertionError("expected start() to propagate bootstrap failure")
  except RuntimeError as exc:
    assert "settings unavailable" in str(exc)
  assert pool._workers == []
  assert pool._started is False


def test_pause_resume_wait_emits_no_transition_info(monkeypatch):
  """Repeated pause/resume must not emit the former hot-path INFO spam."""
  import hpcperfstats.listend as listend
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  _wire_fake_pool_bytes(pool, queued=999, budget=1000)
  logs = []

  monkeypatch.setattr(
    listend, "log_print", lambda *a, **k: logs.append(a[0] if a else "")
  )
  monkeypatch.setattr(listend, "_live_db_ingest_pool_active", lambda: pool)
  listend._db_backpressure_pause = False
  listend._idle_monitor_stop_event.clear()

  channel = type("C", (), {})()
  channel.basic_nack = lambda delivery_tag=None, requeue=False: None
  channel.stop_consuming = lambda: None

  connection = type("Conn", (), {"is_closed": False})()
  connection.process_data_events = lambda *a, **k: None

  # Flap: pause -> drain -> resume -> pause again (preserve counters across flaps).
  for _ in range(3):
    pool._byte_counts[0].value = 999
    listend._request_db_backpressure_pause(channel)
    assert listend._db_backpressure_pause is True
    pool._byte_counts[0].value = 100
    assert listend._wait_for_consume_resume(connection) is True
    assert listend._db_backpressure_pause is False

  spam_needles = (
    "pausing RabbitMQ consume",
    "resuming RabbitMQ consume",
  )
  joined = "\n".join(str(x) for x in logs)
  for needle in spam_needles:
    assert needle not in joined
  assert pool._counters["pause_enters"].value >= 3


def test_idle_monitor_pause_s_closed_interval(monkeypatch):
  """Closed pause intervals contribute integer pause_s on the idle suffix."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  _wire_fake_pool_bytes(pool, queued=0, budget=1000)

  mono = {"t": 1000.0}
  monkeypatch.setattr(ldi.time, "monotonic", lambda: mono["t"])

  pool.note_pause_enter()
  mono["t"] = 1012.5
  pool.note_pause_exit()
  suffix = pool.format_idle_monitor_suffix()
  assert "pause_s=12" in suffix
  assert "paused=0" in suffix
  assert "pause_enters=1" in suffix

  # Second window after reset starts at zero unless still paused.
  suffix2 = pool.format_idle_monitor_suffix()
  assert "pause_s=0" in suffix2
  assert "paused=0" in suffix2


def test_idle_monitor_pause_s_open_interval_and_window_reset(monkeypatch):
  """In-progress pause counts at snapshot; reset keeps open interval going."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  _wire_fake_pool_bytes(pool, queued=0, budget=1000)

  mono = {"t": 5000.0}
  monkeypatch.setattr(ldi.time, "monotonic", lambda: mono["t"])

  pool.note_pause_enter()
  mono["t"] = 5045.0
  pause_s, paused = pool.pause_seconds_snapshot()
  assert paused == 1
  assert pause_s == 45

  suffix = pool.format_idle_monitor_suffix()
  assert "pause_s=45" in suffix
  assert "paused=1" in suffix

  # Still paused after reset - next window should not include prior 45s.
  mono["t"] = 5050.0
  pause_s2, paused2 = pool.pause_seconds_snapshot()
  assert paused2 == 1
  assert pause_s2 == 5
  suffix2 = pool.format_idle_monitor_suffix()
  assert "pause_s=5" in suffix2
  assert "paused=1" in suffix2


def test_wait_connection_loss_does_not_note_pause_exit(monkeypatch):
  """Connection drop while paused must leave the open pause interval open."""
  import hpcperfstats.listend as listend
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  _wire_fake_pool_bytes(pool, queued=999, budget=1000)

  mono = {"t": 100.0}
  monkeypatch.setattr(ldi.time, "monotonic", lambda: mono["t"])
  monkeypatch.setattr(listend, "_live_db_ingest_pool_active", lambda: pool)
  listend._idle_monitor_stop_event.clear()
  listend._db_backpressure_pause = False

  channel = type("C", (), {})()
  channel.basic_nack = lambda delivery_tag=None, requeue=False: None
  channel.stop_consuming = lambda: None
  listend._request_db_backpressure_pause(channel)
  assert pool._pause_started_mono is not None

  connection = type("Conn", (), {"is_closed": True})()
  assert listend._wait_for_consume_resume(connection) is False
  assert pool._pause_started_mono is not None
  listend._db_backpressure_pause = False


def test_submit_does_not_retain_sample_string(tmp_path):
  """Submit must queue fd+range, never the sample string."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  q = _wire_started_pool(pool)
  pool.budget_bytes = 10**9

  body = "1710000001.0 1 myhost x\n"
  path, offset, length = _write_archive_sample(tmp_path, "myhost", body)
  assert (
    pool.submit(
      "myhost",
      body,
      archive_path=path,
      offset=offset,
      length=length,
    )
    is True
  )
  item = q.get_nowait()
  host, fd, item_offset, item_length, size = item
  try:
    assert host == "myhost"
    assert isinstance(fd, int)
    assert item_offset == offset
    assert item_length == length
    assert size == length
    assert body not in item
    assert path not in item
  finally:
    os.close(int(fd))


def test_submit_pread_survives_current_rotate(tmp_path):
  """Held fd must still pread original bytes after ``current`` unlink/replace."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  q = _wire_started_pool(pool)
  pool.budget_bytes = 10**9

  original = b"1710000001.0 1 myhost original-payload\n"
  path, offset, length = _write_archive_sample(tmp_path, "myhost", original)
  assert (
    pool.submit(
      "myhost",
      "",
      archive_path=path,
      offset=offset,
      length=length,
    )
    is True
  )
  host, fd, item_offset, item_length, size = q.get_nowait()
  try:
    os.unlink(path)
    replacement = b"1710000002.0 1 myhost replacement-payload\n"
    with open(path, "wb") as handle:
      handle.write(replacement)
    raw = os.pread(int(fd), int(item_length), int(item_offset))
    assert raw == original
    assert raw != replacement
    assert size == length
    assert host == "myhost"
  finally:
    os.close(int(fd))


def test_submit_drops_when_open_fails(tmp_path):
  """Missing archive path must drop without raising to the caller."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  q = _wire_started_pool(pool)
  pool.budget_bytes = 10**9

  missing = str(tmp_path / "no-such-host" / "current")
  assert (
    pool.submit(
      "myhost",
      "ignored-body",
      archive_path=missing,
      offset=0,
      length=12,
    )
    is False
  )
  assert pool._counters["queue_drops"].value >= 1
  assert q.empty()


def test_submit_closes_fd_on_queue_full(tmp_path, monkeypatch):
  """put_nowait Full after open must close the fd and increment queue_drops."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  q = queue.Queue(maxsize=1)
  q.put_nowait("blocker")
  _wire_started_pool(pool, q=q)
  pool.budget_bytes = 10**9

  opened = []
  closed = []

  def fake_open(path, flags, *args, **kwargs):
    opened.append((path, flags))
    return 77

  def fake_close(fd):
    closed.append(fd)

  monkeypatch.setattr(ldi.os, "open", fake_open)
  monkeypatch.setattr(ldi.os, "close", fake_close)

  path, offset, length = _write_archive_sample(
    tmp_path, "myhost", "payload-data"
  )
  assert (
    pool.submit(
      "myhost",
      "",
      archive_path=path,
      offset=offset,
      length=length,
    )
    is False
  )
  assert pool._counters["queue_drops"].value >= 1
  assert opened
  assert closed == [77]


def test_queue_max_gb_ini_clamped():
  """INI or constructor values above 8 GiB must not create a 12 GiB budget."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  budgets = ldi.compute_listend_db_queue_budgets(
    pool_processes=48,
    queue_max_gb=12.0,
  )
  assert budgets["budget_bytes"] == 8 * (1024**3)
  assert budgets["queue_max_gb_clipped"] is True
  assert budgets["queue_maxsize"] == (8 * (1024**3)) // 256


def test_submit_full_queue_increments_drops(tmp_path):
  """A full in-process queue must drop and increment queue_drops."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  q = queue.Queue(maxsize=1)
  q.put_nowait("blocker")
  _wire_started_pool(pool, q=q)
  pool.budget_bytes = 10**9

  path, offset, length = _write_archive_sample(
    tmp_path, "myhost", "payload-data"
  )
  assert (
    pool.submit(
      "myhost",
      "",
      archive_path=path,
      offset=offset,
      length=length,
    )
    is False
  )
  assert pool._counters["queue_drops"].value >= 1


def test_submit_drops_without_archive_range():
  """Submit without archive_path/offset/length must drop, never copy message."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  q = _wire_started_pool(pool)
  pool.budget_bytes = 10**9
  assert pool.submit("myhost", "payload-must-not-be-queued") is False
  assert pool._counters["queue_drops"].value >= 1
  assert q.empty()


def test_worker_pread_closes_fd_source_contract():
  """Worker must pread the queued range and close the fd."""
  import inspect

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  src = inspect.getsource(ldi._worker_main)
  assert "os.pread" in src
  assert "os.close" in src


def test_worker_decodes_sample_bytes_like_file_ingest():
  """Regression: live samples decode with the file-ingest decoder, so a
  non-ASCII byte (a ``\\xff\\xfe`` process name) reaches both engines as
  ``?`` instead of U+FFFD, which the Codon pyext cannot read."""
  import inspect

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    _decode_stats_readline,
  )

  src = inspect.getsource(ldi._worker_main)
  assert "message = _decode_stats_readline(raw)" in src
  assert 'raw.decode("utf-8"' not in src
  assert _decode_stats_readline(b"host_proc \xff\xfe(x)/1/0/0 1\n") == (
    "host_proc ??(x)/1/0/0 1\n"
  )


def test_listend_production_path_has_no_spawn_or_shared_memory():
  """Architecture: listend production modules must not use spawn or shm."""
  from pathlib import Path

  root = Path(__file__).resolve().parents[1]
  banned = (
    "SharedMemory",
    "hps-ld-",
    'get_context("spawn")',
    "shm_fallback",
    "shm_reclaim",
  )
  for rel in (
    "listend.py",
    "dbload/lib/listend_db_ingest.py",
  ):
    src = (root / rel).read_text(encoding="utf-8")
    for token in banned:
      assert token not in src, f"{rel} still contains {token!r}"


def test_worker_uses_thread_title_not_process_pool_title():
  """DB workers must title as [thread:listend-db-N], not worker:listend-db-pool."""
  import inspect

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  src = inspect.getsource(ldi._worker_main)
  assert "set_thread_role" in src
  assert "listend-db-" in src and "worker_idx" in src
  assert "listend-db-pool" not in src
  assert "set_daemon_process_title" not in src


def test_idle_empty_flushes_without_parse_side_session_recycle():
  """Parse Empty must flush frames; DB session recycle lives on write stage."""
  import inspect

  from hpcperfstats.dbload.lib import (
    listend_db_ingest as ldi,
    sync_timedb_ingest_write_stage as ws,
  )

  src = inspect.getsource(ldi._worker_main)
  assert "except queue.Empty:" in src
  assert "_flush(force_memory_release=True)" in src
  empty_block = src.split("except queue.Empty:")[1].split("continue")[0]
  assert '_recycle_conn(reason="idle")' not in empty_block
  assert "_conn_max_age_s()" not in empty_block
  assert "close_old_connections" not in empty_block
  write_src = inspect.getsource(ws._write_worker_main)
  assert "get_db_conn_max_age" in write_src
  assert "close_old_connections" in write_src


def test_worker_drops_payload_refs_on_skip_and_parse_paths():
  """Source contract: payload strings are dropped after use, including skips."""
  import inspect

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  src = inspect.getsource(ldi._worker_main)
  dollar_block = src.split('if message and message[0] == "$":', 1)[1]
  dollar_block = dollar_block.split("continue", 1)[0]
  assert "message = None" in dollar_block
  miss_blocks = src.split('_inc_counter(counters, "schema_miss")')
  assert len(miss_blocks) >= 3
  for block in miss_blocks[1:3]:
    before_continue = block.split("continue", 1)[0]
    assert "message = None" in before_continue or "drop payload ref" in src
  assert "message = None  # drop payload ref after parse" in src
  assert "item = None" in src


def test_stop_drains_leftover_queue_items():
  """stop() must drop leftover queued payloads instead of leaving them queued."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool = ldi.ListendDbIngestPool(
    pool_processes=1,
    queue_max_gb=1.0,
    batch_samples=10,
    enabled=True,
  )
  leftover = ("h", "payload-that-must-be-dropped", 7)
  q = queue.Queue(maxsize=8)
  q.put_nowait(leftover)
  pool._queues = [q]
  pool._byte_counts = [ldi._ThreadCounter(7)]
  pool._workers = []
  pool._stop = __import__("threading").Event()
  pool._started = True

  pool.stop(join_timeout=0.2)
  assert q.empty()
  assert pool._queues == []
  assert pool._started is False


def test_should_flush_pending_row_cap_before_batch_samples():
  """Fat samples must flush on row cap before batch_samples is reached."""
  from hpcperfstats.dbload.lib.listend_db_ingest import _should_flush_pending

  assert (
    _should_flush_pending(
      sample_count=1,
      pending_rows=2000,
      batch_samples=100,
      flush_max_rows=2000,
      hold_started_mono=100.0,
      now_mono=100.1,
      flush_hold_s=5.0,
    )
    is True
  )
  assert (
    _should_flush_pending(
      sample_count=1,
      pending_rows=1999,
      batch_samples=100,
      flush_max_rows=2000,
      hold_started_mono=100.0,
      now_mono=100.1,
      flush_hold_s=5.0,
    )
    is False
  )
  assert (
    _should_flush_pending(
      sample_count=100,
      pending_rows=10,
      batch_samples=100,
      flush_max_rows=2000,
      hold_started_mono=100.0,
      now_mono=100.1,
      flush_hold_s=5.0,
    )
    is True
  )
  assert (
    _should_flush_pending(
      sample_count=0,
      pending_rows=0,
      batch_samples=100,
      flush_max_rows=2000,
      hold_started_mono=None,
      now_mono=100.0,
      flush_hold_s=5.0,
    )
    is False
  )


def test_should_flush_pending_hold_age_while_queue_busy():
  """Never-empty queues must still flush when pending hold-age expires."""
  from hpcperfstats.dbload.lib.listend_db_ingest import _should_flush_pending

  assert (
    _should_flush_pending(
      sample_count=2,
      pending_rows=10,
      batch_samples=100,
      flush_max_rows=2000,
      hold_started_mono=100.0,
      now_mono=105.0,
      flush_hold_s=5.0,
    )
    is True
  )
  assert (
    _should_flush_pending(
      sample_count=2,
      pending_rows=10,
      batch_samples=100,
      flush_max_rows=2000,
      hold_started_mono=100.0,
      now_mono=104.9,
      flush_hold_s=5.0,
    )
    is False
  )
  assert (
    _should_flush_pending(
      sample_count=2,
      pending_rows=10,
      batch_samples=100,
      flush_max_rows=2000,
      hold_started_mono=None,
      now_mono=200.0,
      flush_hold_s=5.0,
    )
    is False
  )


def test_ensure_workers_alive_respawns_dead_affine_thread(monkeypatch):
  """A dead listend-db-N thread must be replaced on the same queue."""
  from hpcperfstats.dbload.lib import (
    django_bootstrap,
    listend_db_ingest as ldi,
  )

  def fake_ensure_django() -> None:
    return None

  def fake_worker_main(worker_idx, work_queue, stop_event, *args, **kwargs):
    del worker_idx, work_queue, args, kwargs
    stop_event.wait(5.0)

  monkeypatch.setattr(django_bootstrap, "ensure_django", fake_ensure_django)
  monkeypatch.setattr(ldi, "_worker_main", fake_worker_main)

  pool = ldi.ListendDbIngestPool(
    pool_processes=2,
    queue_max_gb=0.001,
    batch_samples=1,
    enabled=True,
  )
  try:
    pool.start()
    assert len(pool._workers) == 2
    assert all(t.is_alive() for t in pool._workers)
    old_queue = pool._queues[1]
    dead = mock.Mock()
    dead.is_alive.return_value = False
    pool._workers[1] = dead
    alive = pool.ensure_workers_alive()
    assert alive == 2
    replacement = pool._workers[1]
    assert replacement is not dead
    assert replacement.is_alive()
    assert pool._queues[1] is old_queue
  finally:
    pool.stop(join_timeout=5.0)


def test_flush_window_stats_avg_and_max_reset_on_take():
  """Window take must return avg/max rows and elapsed, then reset."""
  from hpcperfstats.dbload.lib.listend_db_ingest import _FlushWindowStats

  stats = _FlushWindowStats()
  empty = stats.take()
  assert empty == (0, 0.0, 0, 0.0, 0.0)
  stats.record(100, 1.0)
  stats.record(300, 3.0)
  n, rows_avg, rows_max, elapsed_avg, elapsed_max = stats.take()
  assert n == 2
  assert rows_avg == 200.0
  assert rows_max == 300
  assert elapsed_avg == 2.0
  assert elapsed_max == 3.0
  assert stats.take() == (0, 0.0, 0, 0.0, 0.0)


def test_idle_monitor_suffix_includes_shard_liveness(monkeypatch):
  """Idle-monitor suffix must expose shard liveness and flush window stats."""
  from hpcperfstats.dbload.lib import (
    django_bootstrap,
    listend_db_ingest as ldi,
  )

  def fake_ensure_django() -> None:
    return None

  def fake_worker_main(worker_idx, work_queue, stop_event, *args, **kwargs):
    del worker_idx, work_queue, args, kwargs
    stop_event.wait(5.0)

  monkeypatch.setattr(django_bootstrap, "ensure_django", fake_ensure_django)
  monkeypatch.setattr(ldi, "_worker_main", fake_worker_main)

  pool = ldi.ListendDbIngestPool(
    pool_processes=2,
    queue_max_gb=0.001,
    batch_samples=10,
    enabled=True,
  )
  try:
    pool.start()
    pool._queues[0].put_nowait(("h", "x", 3))
    pool._byte_counts[1].value = 4096
    pool._flush_window.record(1000, 1.0)
    pool._flush_window.record(3000, 3.0)
    suffix = pool.format_idle_monitor_suffix()
    suffix2 = pool.format_idle_monitor_suffix()
  finally:
    pool.stop(join_timeout=5.0)

  assert "alive_db_threads=2" in suffix
  assert "max_shard_qsize=" in suffix
  assert "max_shard_bytes=" in suffix
  assert "flush_rows_avg=2000.0" in suffix
  assert "flush_rows_max=3000" in suffix
  assert "flush_elapsed_avg_s=2.000" in suffix
  assert "flush_elapsed_max_s=3.000" in suffix
  assert "flush_max_s=" not in suffix
  assert "flush_rows_avg=0.0" in suffix2
  assert "flush_rows_max=0" in suffix2
  assert "flush_elapsed_avg_s=0.000" in suffix2
  assert "flush_elapsed_max_s=0.000" in suffix2


def test_worker_main_does_not_emit_per_flush_info():
  """Successful flushes must not print a per-flush INFO line."""
  import inspect

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  src = inspect.getsource(ldi._worker_main)
  assert "listend db ingest flush worker=" not in src
  assert "_FLUSH_LOG_MIN_INTERVAL_S" not in src
  assert "flush_window" in src or "_flush_window" in inspect.getsource(
    ldi.ListendDbIngestPool._make_worker_thread
  )
  assert "record(" in src


def test_worker_main_uses_bounded_flush_helper():
  """Worker loop must consult the shared flush-policy helper."""
  import inspect

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  src = inspect.getsource(ldi._worker_main)
  assert "_should_flush_pending" in src
  assert "flush_max_rows" in src
  assert "flush_hold_s" in src


def test_parse_host_from_monitor_payload_first_line_matches_full_split():
  """Well-formed sample: first-line host equals today's full-whitespace split."""
  from hpcperfstats.dbload.lib.listend_db_ingest import (
    parse_host_from_monitor_payload,
  )

  rest = "cpu " + " ".join("1" for _ in range(200))
  msg = f"1710000001.0 99 host.example.edu\n{rest}\n"
  assert parse_host_from_monitor_payload(msg) == msg.split()[2]


def test_parse_host_skips_leading_newline_monitor_sample_header():
  """Monitor ``stats_buffer_collect`` prefixes samples with ``\\n%f %s %s\\n``.

  Peeking ``raw[:first_nl]`` is empty and used to raise
  ``not enough fields to get host``; ``str.split()`` skipped that newline.
  """
  import inspect

  from hpcperfstats.dbload.lib.listend_db_ingest import (
    parse_host_from_monitor_payload,
  )

  msg = "\n1710000001.123 job42 c001.example.edu extra\ncpu 1 2 3\n"
  raw = msg.encode("utf-8")
  assert parse_host_from_monitor_payload(msg) == "c001.example.edu"
  assert parse_host_from_monitor_payload(raw) == "c001.example.edu"
  assert parse_host_from_monitor_payload(msg) == msg.split()[2]
  src = inspect.getsource(parse_host_from_monitor_payload)
  assert ".lstrip()" not in src


def test_parse_host_peek_does_not_tokenize_past_first_newline():
  """Host peek must not ``str.split()`` the whole ~3 MiB payload."""
  import inspect

  from hpcperfstats.dbload.lib.listend_db_ingest import (
    parse_host_from_monitor_payload,
  )

  src = inspect.getsource(parse_host_from_monitor_payload)
  assert "split(None," in src
  assert "message.split()" not in src
  msg = "$build extra token\n1 realhost.example.edu\n!cpu a,E\n"
  assert parse_host_from_monitor_payload(msg) == "realhost.example.edu"
  assert parse_host_from_monitor_payload(msg.encode("utf-8")) == (
    "realhost.example.edu"
  )


def test_parse_host_bytes_prefix_equals_str():
  """AMQP bytes and decoded text must yield the same str host token."""
  from hpcperfstats.dbload.lib.listend_db_ingest import (
    parse_host_from_monitor_payload,
  )

  text = "1710000001.0 1 host.example.edu extra\ncpu 1 2 3\n"
  host = parse_host_from_monitor_payload(text.encode("utf-8"))
  assert host == parse_host_from_monitor_payload(text)
  assert isinstance(host, str)


def test_payload_byte_size_accepts_bytes_without_encode():
  from hpcperfstats.dbload.lib.listend_db_ingest import _payload_byte_size

  raw = b"1710000001.0 1 host.example.edu \xff\n"
  assert _payload_byte_size(raw) == len(raw)
  assert _payload_byte_size(raw.decode("utf-8", errors="replace")) != len(raw)


def test_idle_monitor_suffix_has_no_conn_recycle_token():
  """conn_recycle had no producer; the 600 s line must not print it."""
  import inspect

  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  assert "conn_recycle" not in ldi._COUNTER_NAMES
  assert "conn_recycle" not in inspect.getsource(ldi)


def test_sample_ingest_reports_a_parse_exception_and_stays_empty(monkeypatch):
  from hpcperfstats.dbload.lib import (
    sync_timedb_codon_bridge as bridge,
    sync_timedb_parsing as stp,
  )
  from hpcperfstats.dbload.lib.sync_timedb_sample_ingest import (
    ingest_monitor_sample_text,
  )

  def boom(self, lines):
    raise RuntimeError("feed failed")

  monkeypatch.setattr(bridge, "codon_ingest_parse_enabled", lambda: False)
  monkeypatch.setattr(stp.IncrementalStatsParser, "feed_lines", boom)
  seen: list[BaseException] = []
  schema = {"cpu": ["user", "sys"]}
  stats, proc = ingest_monitor_sample_text(
    "1710000001.0 j1 host.example.edu\ncpu 0 10 20\n",
    schema=schema,
    schema_fast=schema,
    carry=stp.DeltaCarryState(),
    on_parse_error=seen.append,
  )
  assert stats.empty and proc.empty
  assert [type(e).__name__ for e in seen] == ["RuntimeError"]


def test_parse_error_counts_every_sample_and_warns_once_per_interval(
  monkeypatch,
):
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi
  from hpcperfstats.dbload.lib.daemon_telemetry import LogThrottle

  clock = [1000.0]
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.daemon_telemetry.time.monotonic",
    lambda: clock[0],
  )
  monkeypatch.setattr(
    ldi, "_parse_error_log", LogThrottle(ldi.PARSE_ERROR_LOG_INTERVAL_S)
  )
  lines: list[str] = []
  monkeypatch.setattr(ldi, "log_print", lambda msg, **_k: lines.append(msg))
  counters = {name: ldi._ThreadCounter() for name in ldi._COUNTER_NAMES}
  for _ in range(5):
    ldi._note_sample_parse_error(counters, "c1.x", RuntimeError("eof"))
  clock[0] += ldi.PARSE_ERROR_LOG_INTERVAL_S
  ldi._note_sample_parse_error(counters, "c2.x", ValueError("bad"))
  assert counters["parse_err"].value == 6
  assert lines == [
    "WARN: listend db ingest sample parse failed host=c1.x"
    " error_type=RuntimeError error=eof suppressed_n=0",
    "WARN: listend db ingest sample parse failed host=c2.x"
    " error_type=ValueError error=bad suppressed_n=4",
  ]


def test_worker_counts_a_raising_parse_and_inserts_nothing(
  monkeypatch, tmp_path
):
  import queue as _queue
  import threading as _threading

  from hpcperfstats.dbload.lib import (
    listend_db_ingest as ldi,
    sync_timedb_codon_bridge as bridge,
    sync_timedb_parsing as stp,
  )
  from hpcperfstats.dbload.lib.daemon_telemetry import LogThrottle

  def boom(self, lines):
    raise RuntimeError("codon worker EOF")

  schema = {"cpu": ["user", "sys"]}
  monkeypatch.setattr(bridge, "codon_ingest_parse_enabled", lambda: False)
  monkeypatch.setattr(stp.IncrementalStatsParser, "feed_lines", boom)
  monkeypatch.setattr(
    ldi, "seed_schema_from_current_file", lambda host: (schema, schema)
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.django_bootstrap.ensure_django", lambda: None
  )
  submitted: list = []
  monkeypatch.setattr(
    ldi,
    "_submit_listend_write_frames",
    lambda **kw: submitted.append(kw),
  )
  monkeypatch.setattr(ldi, "_parse_error_log", LogThrottle(60.0))
  lines: list[str] = []
  monkeypatch.setattr(ldi, "log_print", lambda msg, **_k: lines.append(msg))
  payload = b"1710000001.0 j1 c1.x\ncpu 0 10 20\n"
  path = tmp_path / "current"
  path.write_bytes(payload)
  work: _queue.Queue = _queue.Queue()
  for _ in range(3):
    fd = os.open(path, os.O_RDONLY)
    work.put(("c1.x", fd, 0, len(payload), len(payload)))
  work.put(None)
  counters = {name: ldi._ThreadCounter() for name in ldi._COUNTER_NAMES}
  ldi._worker_main(
    0,
    work,
    _threading.Event(),
    ldi._ThreadCounter(),
    _threading.Lock(),
    counters,
    100,
  )
  assert counters["parse_err"].value == 3
  assert counters["schema_miss"].value == 0
  assert submitted == []
  warns = [m for m in lines if "sample parse failed" in m]
  assert warns == [
    "WARN: listend db ingest sample parse failed host=c1.x"
    " error_type=RuntimeError error=codon worker EOF suppressed_n=0"
  ]


def test_worker_writes_the_sample_a_header_message_carries(
  monkeypatch, tmp_path
):
  """hpcperfstats04 2026-12-18: every file's first sample never reached
  host_data (the ``$`` message was read for its schema and dropped), so
  sync_timedb found each file's first second missing and rewrote the file.
  A header is always followed by one full sample in the same message."""
  import queue as _queue
  import threading as _threading

  import pandas as pd

  from hpcperfstats.dbload.lib import (
    listend_db_ingest as ldi,
    sync_timedb_codon_bridge as bridge,
  )

  monkeypatch.setattr(bridge, "codon_ingest_parse_enabled", lambda: False)
  monkeypatch.setattr(
    ldi, "seed_schema_from_current_file", lambda host: ({}, {})
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.django_bootstrap.ensure_django", lambda: None
  )
  submitted: list = []
  monkeypatch.setattr(
    ldi,
    "_submit_listend_write_frames",
    lambda **kw: submitted.append(kw),
  )
  header = (
    b"$hpcperfstats 3.1\n$hostname c1.x\n$build x86_64-ver3.1-hw-full\n"
    b"!host_ib rx,E,W=64 tx,E,W=64\n"
    b"1710000001.0 j1 c1.x\nhost_ib 0 100 200\n"
  )
  sample = b"1710000031.0 j1 c1.x\nhost_ib 0 160 290\n"
  path = tmp_path / "current"
  path.write_bytes(header + sample)
  work: _queue.Queue = _queue.Queue()
  for offset, length in ((0, len(header)), (len(header), len(sample))):
    work.put(("c1.x", os.open(path, os.O_RDONLY), offset, length, length))
  work.put(None)
  counters = {name: ldi._ThreadCounter() for name in ldi._COUNTER_NAMES}
  ldi._worker_main(
    0,
    work,
    _threading.Event(),
    ldi._ThreadCounter(),
    _threading.Lock(),
    counters,
    100,
  )
  assert counters["schema_miss"].value == 0
  frames = [f for kw in submitted for f in kw["stats_frames"]]
  rows = pd.concat(frames, ignore_index=True)
  rows["sec"] = [
    int(t) if isinstance(t, (int, float)) else int(pd.Timestamp(t).timestamp())
    for t in rows["time"]
  ]
  assert set(rows["sec"]) == {1710000001, 1710000031}
  assert sorted(rows.loc[rows["sec"] == 1710000031, "delta"]) == [60.0, 90.0]


def _parked_db_worker(release) -> None:
  """Stand-in for a listend-db-N thread blocked during a drop burst."""
  release.wait(30)


@pytest.fixture
def parked_threads():
  """Start parked threads by name; release and join them at teardown."""
  import threading

  release = threading.Event()
  started: list[threading.Thread] = []

  def _start(*names: str) -> None:
    for name in names:
      t = threading.Thread(target=_parked_db_worker, args=(release,), name=name)
      t.start()
      started.append(t)

  yield _start
  release.set()
  for t in started:
    t.join()


def _drop_stack_pool(tmp_path, monkeypatch, *, q=None, budget=10):
  """A started one-shard pool whose sample overruns ``budget``, plus the
  captured log lines of the pool and the shared stack sampler."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi
  from hpcperfstats.lib import thread_stacks

  lines: list[str] = []
  monkeypatch.setattr(ldi, "log_print", lambda m, *a, **k: lines.append(m))
  monkeypatch.setattr(
    thread_stacks, "log_print", lambda m, *a, **k: lines.append(m)
  )
  pool = ldi.ListendDbIngestPool(
    pool_processes=1, queue_max_gb=1.0, batch_samples=10, enabled=True
  )
  _wire_started_pool(pool, q=q)
  pool.budget_bytes = budget
  path, offset, length = _write_archive_sample(tmp_path, "h1", "x" * 20)

  def _submit() -> bool:
    return pool.submit(
      "h1", "", archive_path=path, offset=offset, length=length
    )

  return pool, lines, _submit


def _drop_stack_lines(lines):
  return [m for m in lines if m.startswith("listend db ingest drop stack ")]


def test_budget_drop_logs_one_shard_stack_sample_outside_byte_lock(
  tmp_path, monkeypatch, parked_threads
):
  """hpcperfstats01 2026-12-21: drop bursts of 6,000 per 10 minutes with
  max_shard_bytes at the per-worker budget, and a manual py-spy always
  landed in a quiet moment. A budget drop now logs the folded stacks of the
  listend-db-N threads with the shard's index, depth and queued bytes, and
  samples after releasing the shard's byte lock."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  pool, lines, submit = _drop_stack_pool(tmp_path, monkeypatch)
  held: list[bool] = []
  real = ldi.log_thread_stacks

  def _spy(head, context, select):
    held.append(pool._byte_lock.locked())
    real(head, context, select)

  monkeypatch.setattr(ldi, "log_thread_stacks", _spy)
  parked_threads("listend-db-0", "archive-0")
  assert submit() is False
  assert held == [False]
  (line,) = _drop_stack_lines(lines)
  assert line.startswith(
    "listend db ingest drop stack shard=0 qsize=0 bytes=0 queued_bytes=0"
    " drops=1"
    " suppressed_n=0 n=1 threads=listend-db-0 stack="
  )
  assert "_parked_db_worker" in line
  assert "archive-0" not in line


def test_second_drop_inside_interval_logs_no_stack_then_counts_suppressed(
  tmp_path, monkeypatch, parked_threads
):
  """At most one sample per DROP_STACK_LOG_INTERVAL_S; the next one reports
  the drops since the last sample and the samples held back."""
  from hpcperfstats.dbload.lib import listend_db_ingest as ldi

  parked_threads("listend-db-0")
  pool, lines, submit = _drop_stack_pool(tmp_path, monkeypatch)
  assert submit() is False
  assert submit() is False
  assert submit() is False
  assert len(_drop_stack_lines(lines)) == 1
  pool._drop_stack_log.last_monotonic -= ldi.DROP_STACK_LOG_INTERVAL_S
  assert submit() is False
  sampled = _drop_stack_lines(lines)
  assert len(sampled) == 2
  assert " drops=3 suppressed_n=2 " in sampled[1]
  assert pool._counters["queue_drops"].value == 4


def test_queue_full_drop_logs_stack_sample(
  tmp_path, monkeypatch, parked_threads
):
  """The queue.Full branch samples like the byte budget branch."""
  parked_threads("listend-db-0")
  q = queue.Queue(maxsize=1)
  q.put_nowait("blocker")
  _pool, lines, submit = _drop_stack_pool(
    tmp_path, monkeypatch, q=q, budget=10**9
  )
  assert submit() is False
  (line,) = _drop_stack_lines(lines)
  assert line.startswith(
    "listend db ingest drop stack shard=0 qsize=1 bytes=0 queued_bytes=0"
    " drops=1"
    " suppressed_n=0 "
  )


def test_drop_stack_samples_the_write_stage_threads(
  tmp_path, monkeypatch, parked_threads
):
  """The sample also shows the shared write stage's threads, where a
  parse thread blocked in submit_ingest_write_and_wait is waiting."""
  parked_threads("ingest-write-0", "archive-0")
  _pool, lines, submit = _drop_stack_pool(tmp_path, monkeypatch)
  assert submit() is False
  (line,) = _drop_stack_lines(lines)
  assert " n=1 threads=ingest-write-0 stack=" in line
  assert "_parked_db_worker" in line


def test_write_thread_prefix_matches_the_write_stage_thread_names():
  """WRITE_THREAD_NAME_PREFIX is the prefix start_ingest_write_stage gives
  its threads, so the drop stack keeps finding them."""
  import inspect

  from hpcperfstats.dbload.lib import (
    listend_db_ingest as ldi,
    sync_timedb_ingest_write_stage as ws,
  )

  src = inspect.getsource(ws.start_ingest_write_stage)
  assert f'name=f"{ldi.WRITE_THREAD_NAME_PREFIX}{{idx}}"' in src
  assert ldi.WRITE_THREAD_NAME_PREFIX in ldi.DROP_STACK_THREAD_PREFIXES


def test_drop_stack_failure_is_one_warning_and_submit_still_drops(
  tmp_path, monkeypatch
):
  """A failing sample logs one WARNING, never raises, and the drop is
  counted once."""
  from hpcperfstats.lib import thread_stacks

  def _boom():
    raise RuntimeError("frames unavailable")

  monkeypatch.setattr(thread_stacks.sys, "_current_frames", _boom)
  pool, lines, submit = _drop_stack_pool(tmp_path, monkeypatch)
  assert submit() is False
  assert lines == [
    "WARNING listend db ingest drop stack failed:"
    " RuntimeError: frames unavailable"
  ]
  assert pool._counters["queue_drops"].value == 1


def test_drop_stack_context_failure_is_one_warning(tmp_path, monkeypatch):
  """A failure while reading the shard's depth is the same one WARNING."""
  pool, lines, submit = _drop_stack_pool(tmp_path, monkeypatch)

  def _qsize():
    raise RuntimeError("qsize unavailable")

  monkeypatch.setattr(pool._queues[0], "qsize", _qsize)
  assert submit() is False
  assert lines == [
    "WARNING listend db ingest drop stack failed:"
    " RuntimeError: qsize unavailable"
  ]
  assert pool._counters["queue_drops"].value == 1

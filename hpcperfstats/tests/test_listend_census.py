"""listend liveness telemetry: thread_start role families (L2)."""

import ast
import re
import threading
from pathlib import Path

import pytest

import hpcperfstats.listend as listend
from hpcperfstats.dbload.lib import daemon_telemetry as dt

REPO = Path(__file__).resolve().parents[2]
ROLE_SOURCES = (
  REPO / "hpcperfstats/listend.py",
  REPO / "hpcperfstats/dbload/lib/listend_db_ingest.py",
)


@pytest.fixture
def listend_process(monkeypatch):
  """Make the shared helpers see a listend process with no roles started."""
  lines: list[str] = []
  monkeypatch.setattr(
    dt, "resolve_script_process_title_name", lambda: dt.LISTEND_SCRIPT
  )
  monkeypatch.setattr(dt, "set_daemon_thread_title", lambda *_a, **_k: None)
  monkeypatch.setattr(dt, "log_print", lambda msg, **_k: lines.append(msg))
  monkeypatch.setattr(dt, "_STARTED_ROLES", set())
  return lines


def _start_in_thread(role, script_name=dt.LISTEND_SCRIPT):
  t = threading.Thread(
    target=dt.set_thread_role, args=(role,), kwargs={"script_name": script_name}
  )
  t.start()
  t.join()


def test_role_family_maps_an_index_suffix_to_n():
  assert dt.role_family("amqp-consumer-12") == "amqp-consumer-N"
  assert dt.role_family("listend-db-0") == "listend-db-N"
  assert dt.role_family("idle-monitor") == "idle-monitor"
  assert dt.role_family("ingest-write-pool") == "ingest-write-pool"


def test_every_family_logs_thread_start_once(listend_process):
  for i in range(3):
    for family in ("amqp-consumer", "archive", "listend-db"):
      _start_in_thread(f"{family}-{i}")
  for role in ("idle-monitor", "recent-host-worker", "ingest-write-pool"):
    _start_in_thread(role)
    _start_in_thread(role)
  logged = [line.split("role=", 1)[1] for line in listend_process]
  assert sorted(logged) == sorted(listend.LISTEND_THREAD_ROLES)
  assert all(
    x.startswith("listend thread_start role=") for x in listend_process
  )


def test_a_sync_timedb_script_role_logs_nothing_under_listend(listend_process):
  _start_in_thread("ingest-pool", script_name=dt.SYNC_TIMEDB_SCRIPT)
  assert listend_process == []


def _literal_roles(path):
  """Role literals passed as ``role=`` or first arg of set_thread_role."""
  roles = []
  for node in ast.walk(ast.parse(path.read_text())):
    if not isinstance(node, ast.Call):
      continue
    name = getattr(node.func, "id", getattr(node.func, "attr", ""))
    if name not in ("set_thread_role", "set_daemon_thread_title"):
      continue
    args = [kw.value for kw in node.keywords if kw.arg == "role"]
    if name == "set_thread_role" and node.args:
      args.append(node.args[0])
    for arg in args:
      roles.append(ast.unparse(arg))
  return roles


def test_every_listend_thread_role_call_site_is_a_listed_family():
  families = set(listend.LISTEND_THREAD_ROLES)
  seen = []
  for path in ROLE_SOURCES:
    for src in _literal_roles(path):
      text = re.sub(r"\{[^}]*\}", "0", src.strip("f\"'"))
      seen.append(dt.role_family(text))
  assert seen, "no thread role call sites found"
  assert set(seen) <= families
  assert families - {"ingest-write-pool"} <= set(seen)


CENSUS_TOKENS = (
  "uptime_s",
  "census_gap_s",
  *(f"{k}_total" for k in listend._LISTEND_TOTAL_KEYS),
  "db_ok_total",
  "db_err_total",
  "db_parse_err_total",
  "db_drop_total",
  "consuming",
  "alive",
  "busy_idle_s",
  "recent_host_idle_s",
  "last_msg_age_s",
  "last_rotate_age_s",
  "broker_policy",
  "space_paused_s",
  "hold_paused_s",
  "spool_left_min_s",
  "spool_left_min_host",
  "spool_unknown_n",
  "spool_warmup_n",
  "spool_fallback_n",
  "spool_dropped",
)


@pytest.fixture
def fresh_census(monkeypatch):
  """A listend with no events since boot, no consumers and no pools."""
  m = monkeypatch.setattr
  m(listend, "_listend_totals", dict.fromkeys(listend._LISTEND_TOTAL_KEYS, 0))
  m(listend, "_spool_by_host", {})
  m(listend, "_listend_last_mono", {})
  m(listend, "_census_progress", {})
  m(listend, "_archive_done_by_worker", [])
  m(listend, "_archive_queues", [])
  m(listend, "_archive_threads", [])
  m(listend, "_archive_pool_started", False)
  m(listend, "_amqp_sessions", [])
  m(listend, "_amqp_consumer_threads", [])
  m(listend, "_live_db_ingest_pool_active", lambda: None)


def _tokens(line):
  assert line.startswith("listend census ")
  return dict(t.split("=", 1) for t in line.split()[2:])


@pytest.mark.usefixtures("fresh_census")
def test_census_has_every_token_in_order_and_zero_at_boot():
  tokens = _tokens(listend._listend_census_line(now=1000.0))
  assert tuple(tokens) == CENSUS_TOKENS
  assert all(tokens[f"{k}_total"] == "0" for k in listend._LISTEND_TOTAL_KEYS)
  assert tokens["consuming"] == "0/0"
  assert tokens["alive"] == "consume:0/0,archive:0/0,db:0/0"
  assert tokens["busy_idle_s"] == "consume:0,archive:0,db:0"
  for age in ("recent_host_idle_s", "last_msg_age_s", "last_rotate_age_s"):
    assert tokens[age] == "-"


@pytest.mark.usefixtures("fresh_census")
def test_census_totals_count_events_and_never_decrease(monkeypatch):
  monkeypatch.setattr(listend.time, "monotonic", lambda: 100.0)
  listend._count_listend(consumed=3, archived=3, acked=2, rotate=1)
  listend._note_listend_dup_event(
    skipped=4,
    stale_unarchived=1,
    error_nacks=2,
    redelivered=4,
  )
  listend._count_listend(archive_hold=1)
  first = _tokens(listend._listend_census_line(now=130.0))
  assert first["consumed_total"] == "3"
  assert first["acked_total"] == "2"
  assert first["dup_skipped_total"] == "4"
  assert first["stale_unarchived_total"] == "1"
  assert first["nack_error_total"] == "2"
  assert first["archive_hold_total"] == "1"
  assert first["last_msg_age_s"] == "30"
  assert first["last_rotate_age_s"] == "30"
  listend._emit_listend_dup_summary()
  second = _tokens(listend._listend_census_line(now=190.0))
  for key in listend._LISTEND_TOTAL_KEYS:
    assert int(second[f"{key}_total"]) >= int(first[f"{key}_total"])
  assert second["dup_skipped_total"] == "4"


@pytest.mark.usefixtures("fresh_census")
def test_census_never_calls_the_10_minute_suffix(monkeypatch):
  calls = []

  class _Pool:
    pool_processes = 2
    _workers = ()

    def snapshot_counters(self):
      return {
        "db_ok": 5,
        "db_err": 1,
        "parse_err": 3,
        "queue_drops": 7,
        "db_queue_depth": 0,
      }

    def format_idle_monitor_suffix(self):
      calls.append("suffix")
      return ""

    def ensure_workers_alive(self):
      calls.append("respawn")
      return 0

  monkeypatch.setattr(listend, "_live_db_ingest_pool_active", _Pool)
  tokens = _tokens(listend._listend_census_line(now=10.0))
  assert calls == []
  assert (tokens["db_ok_total"], tokens["db_err_total"]) == ("5", "1")
  assert tokens["db_parse_err_total"] == "3"
  assert tokens["db_drop_total"] == "7"
  assert tokens["alive"].endswith(",db:0/2")


@pytest.mark.usefixtures("fresh_census")
def test_busy_idle_counts_only_a_stuck_archive_worker_with_work(monkeypatch):
  import queue

  busy, empty = queue.Queue(), queue.Queue()
  busy.put("item")
  monkeypatch.setattr(listend, "_archive_queues", [busy, empty])
  monkeypatch.setattr(listend, "_archive_done_by_worker", [4, 9])
  listend._listend_census_line(now=0.0)
  listend._archive_done_by_worker[1] = 10
  tokens = _tokens(listend._listend_census_line(now=60.0))
  assert tokens["busy_idle_s"] == "consume:0,archive:60,db:0"
  listend._archive_done_by_worker[0] = 5
  tokens = _tokens(listend._listend_census_line(now=120.0))
  assert tokens["busy_idle_s"] == "consume:0,archive:0,db:0"


@pytest.mark.usefixtures("fresh_census")
def test_consuming_and_alive_count_sessions_and_threads(monkeypatch):
  done = threading.Thread(target=lambda: None)
  done.start()
  done.join()
  attached = listend._AmqpConsumeSession(0)
  attached.attach_monotonic = 1.0
  waiting = listend._AmqpConsumeSession(1)
  monkeypatch.setattr(listend, "_amqp_sessions", [attached, waiting])
  monkeypatch.setattr(listend, "_amqp_consumer_threads", [done, done])
  monkeypatch.setattr(listend, "_archive_threads", [done])
  monkeypatch.setattr(listend, "_archive_pool_started", True)
  monkeypatch.setattr(listend, "_archive_pool_n", 1)
  tokens = _tokens(listend._listend_census_line(now=5.0))
  assert tokens["consuming"] == "1/2"
  assert tokens["alive"] == "consume:0/2,archive:0/1,db:0/0"


@pytest.mark.usefixtures("fresh_census")
def test_full_valkey_queue_counts_a_drop(monkeypatch):
  import queue

  full = queue.Queue(maxsize=1)
  full.put("x")
  monkeypatch.setattr(listend, "_recent_host_queue", full)
  listend._enqueue_recent_host_update("a.example.com")
  listend._enqueue_rotation_record(
    listend._RotationRecord("a.example.com", "/no/1", 5, 1, 0, 2)
  )
  assert listend._listend_totals["valkey_drop"] == 2


@pytest.mark.usefixtures("fresh_census")
def test_reconnect_counts_once_per_request(monkeypatch):
  monkeypatch.setattr(listend, "log_print", lambda *_a, **_k: None)
  monkeypatch.setattr(listend, "_current_amqp_session", lambda: None)
  monkeypatch.setattr(listend, "_is_amqp_io_thread", lambda *_a: False)
  monkeypatch.setattr(
    listend,
    "_schedule_amqp_reconnect_teardown_on_io_thread",
    lambda *_a, **_k: None,
  )
  monkeypatch.setattr(listend, "_amqp_reconnect_requested", False)
  listend._request_amqp_full_reconnect(None, "gone")
  listend._request_amqp_full_reconnect(None, "gone again")
  assert listend._listend_totals["reconnect"] == 1


def test_idle_monitor_logs_census_before_the_10_minute_line(monkeypatch):
  order = []
  monkeypatch.setattr(listend, "set_thread_role", lambda *_a, **_k: None)
  monkeypatch.setattr(listend, "IDLE_CHECK_INTERVAL", 0)
  monkeypatch.setattr(listend, "_listend_census_line", lambda: "census")
  monkeypatch.setattr(listend, "log_print", lambda msg, **_k: order.append(msg))

  def _report(_now):
    order.append("report")
    listend._idle_monitor_stop_event.set()

  monkeypatch.setattr(listend, "_emit_idle_monitor_report", _report)
  listend._idle_monitor_stop_event.clear()
  try:
    listend._idle_monitor()
  finally:
    listend._idle_monitor_stop_event.clear()
  assert order == ["census", "report"]

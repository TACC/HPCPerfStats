"""listend SIGTERM exit contract: flag-only handler, exit 143 after teardown."""

import itertools
import os
import signal
import threading
import time
from types import SimpleNamespace

import pytest
from pika.exceptions import AMQPConnectionError

import hpcperfstats.listend as listend
from hpcperfstats.dbload.lib import (
  listend_db_ingest,
  pg_slot_budget,
  process_title,
  python_abi_startup_log,
)
from hpcperfstats.dbload.lib.daemon_telemetry import LogThrottle

TEARDOWN = ["sessions_stop", "archive_stop", "db_stop", "clear_amqp", "sigchld"]


@pytest.fixture
def harness(monkeypatch, tmp_path):
  """Patch listend.main's collaborators; record the call order."""
  calls: list[str] = []
  logs: list[str] = []
  hooks: dict = {}
  release = threading.Event()

  def _step(name):
    def _run(*_a, **_k):
      calls.append(name)
      if name in hooks:
        hooks[name]()

    return _run

  def _consumer(session):
    calls.append("consume")
    session.attach_monotonic = time.monotonic()
    hooks.get("consume", _sigterm_self)()
    release.wait(5)

  m = monkeypatch.setattr
  m(listend.os.path, "realpath", lambda _p: str(tmp_path / "listend.py"))
  m(process_title, "set_daemon_process_title", lambda **_k: None)
  m(python_abi_startup_log, "log_python_abi_startup", lambda: None)
  m(pg_slot_budget, "log_pg_slot_budget_if_needed", lambda **_k: None)
  m(listend, "log_print", lambda msg, **_k: logs.append(str(msg)))
  m(listend, "_idle_thread_started", True)
  m(listend, "_recent_host_worker_thread_started", True)
  m(listend_db_ingest, "start_listend_db_ingest_pool", _step("db_start"))
  m(listend_db_ingest, "stop_listend_db_ingest_pool", _step("db_stop"))
  m(listend, "start_listend_archive_pool", _step("archive_start"))
  m(listend, "stop_listend_archive_pool", _step("archive_stop"))
  m(listend, "_stop_amqp_consumer_sessions", _step("sessions_stop"))
  m(listend, "clear_amqp_connection", _step("clear_amqp"))
  m(listend, "send_sigchld_to_parent", _step("sigchld"))
  m(listend.cfg, "get_listend_amqp_consumer_count", lambda: 1)
  m(listend.cfg, "get_archive_dir_path", lambda: str(tmp_path))
  m(
    listend,
    "_AmqpConsumeSession",
    lambda index: SimpleNamespace(index=index, attach_monotonic=None),
  )
  m(listend, "_valkey_boot_probe", lambda: "ok")
  m(listend, "_amqp_broker_probe", lambda: None)
  m(listend, "_listend_qos_prefetch_count", lambda: 32)
  m(listend, "_amqp_consumer_main", _consumer)
  previous = signal.getsignal(signal.SIGTERM)
  listend._idle_monitor_stop_event.clear()
  yield calls, logs, hooks
  release.set()
  listend._idle_monitor_stop_event.clear()
  signal.signal(signal.SIGTERM, previous)


def _sigterm_self():
  os.kill(os.getpid(), signal.SIGTERM)


def _run_main_until_consumer_sigterm():
  with pytest.raises(SystemExit) as exc:
    listend.main()
  return exc.value.code


def test_sigterm_in_main_loop_exits_143_after_full_teardown(harness):
  calls, logs, _hooks = harness
  assert _run_main_until_consumer_sigterm() == 143
  assert "Shutting down listend daemon on user request" in logs
  assert "consume" in calls
  assert [c for c in calls if c in TEARDOWN] == TEARDOWN


def test_second_sigterm_during_teardown_does_not_abort_it(harness):
  calls, _logs, hooks = harness
  hooks["archive_stop"] = _sigterm_self
  assert _run_main_until_consumer_sigterm() == 143
  assert [c for c in calls if c in TEARDOWN] == TEARDOWN


def test_sigterm_during_startup_exits_143_before_consumers(harness):
  calls, _logs, hooks = harness
  hooks["db_start"] = _sigterm_self
  with pytest.raises(SystemExit) as exc:
    listend.main()
  assert exc.value.code == 143
  assert "archive_start" not in calls
  assert "consume" not in calls
  assert [c for c in calls if c in TEARDOWN] == TEARDOWN


def test_already_running_exits_without_teardown_signal(harness, tmp_path):
  calls, logs, _hooks = harness
  from fcntl import LOCK_EX, LOCK_NB, flock

  with open(tmp_path / "listend_lock", "w") as held:
    flock(held, LOCK_EX | LOCK_NB)
    with pytest.raises(SystemExit) as exc:
      listend.main()
  assert exc.value.code in (None, 0)
  assert "listend is already running" in logs
  assert "db_start" not in calls
  assert "sigchld" not in calls


def _last_exit(tmp_path):
  return listend.LISTEND_LAST_EXIT.read(str(tmp_path))


def test_sigterm_records_stopping_then_exited_143(harness, tmp_path):
  _calls, _logs, hooks = harness
  seen = {}
  hooks["sessions_stop"] = lambda: seen.update(_last_exit(tmp_path))
  assert _run_main_until_consumer_sigterm() == 143
  assert seen["state"] == "stopping"
  assert seen["signal"] == "SIGTERM"
  record = _last_exit(tmp_path)
  assert record["state"] == "exited"
  assert (record["code"], record["reason"]) == (143, "shutdown")
  assert record["error_type"] is None
  assert record["drain_s"] is not None
  assert listend.LISTEND_LAST_EXIT.classify(record)[0] == "clean"


def test_sigterm_during_startup_records_shutdown(harness, tmp_path):
  _calls, _logs, hooks = harness
  hooks["db_start"] = _sigterm_self
  with pytest.raises(SystemExit):
    listend.main()
  record = _last_exit(tmp_path)
  assert (record["state"], record["code"]) == ("exited", 143)
  assert record["reason"] == "shutdown"


def test_exception_records_exit_1_with_error_type(
  harness, tmp_path, monkeypatch
):
  def _boom(_index):
    raise RuntimeError("consumer setup failed")

  monkeypatch.setattr(listend, "_AmqpConsumeSession", _boom)
  with pytest.raises(RuntimeError):
    listend.main()
  record = _last_exit(tmp_path)
  assert (record["code"], record["reason"]) == (1, "error")
  assert record["error_type"] == "RuntimeError"


def test_already_running_writes_no_last_exit_record(harness, tmp_path):
  from fcntl import LOCK_EX, LOCK_NB, flock

  with open(tmp_path / "listend_lock", "w") as held:
    flock(held, LOCK_EX | LOCK_NB)
    with pytest.raises(SystemExit):
      listend.main()
  assert _last_exit(tmp_path) is None
  assert not (tmp_path / ".listend_last_exit.lock").exists()


BOOT_READY_TOKENS = (
  "pid",
  "process_id",
  "build",
  "abi",
  "gil",
  "queue",
  "consumers",
  "consuming",
  "prefetch",
  "archive_threads",
  "db_ingest",
  "db_workers",
  "backpressure",
  "valkey",
  "previous_exit",
  "exit_code",
  "exit_reason",
  "drain_s",
)


def _boot_ready_lines(logs):
  return [m for m in logs if m.startswith("listend boot_ready ")]


def _run_until_boot_ready(logs, hooks):
  """Run main; SIGTERM once a boot_ready line is logged (or after 5 s)."""
  hooks["consume"] = lambda: None

  def _watch():
    deadline = time.monotonic() + 5
    while not _boot_ready_lines(logs) and time.monotonic() < deadline:
      time.sleep(0.05)
    _sigterm_self()

  watcher = threading.Thread(target=_watch, daemon=True)
  watcher.start()
  with pytest.raises(SystemExit):
    listend.main()
  watcher.join(5)
  return _boot_ready_lines(logs)


@pytest.fixture
def boot_cfg(monkeypatch):
  monkeypatch.setattr(listend.cfg, "get_rmq_queue", lambda: "stats")
  monkeypatch.setattr(
    listend.cfg, "get_listend_db_ingest_backpressure", lambda: "drop"
  )


@pytest.mark.usefixtures("boot_cfg")
def test_boot_ready_logged_once_with_every_token(harness):
  _calls, logs, hooks = harness
  lines = _run_until_boot_ready(logs, hooks)
  assert len(lines) == 1
  tokens = dict(t.split("=", 1) for t in lines[0].split()[2:])
  assert tuple(tokens) == BOOT_READY_TOKENS
  assert tokens["pid"] == str(os.getpid())
  assert tokens["queue"] == "stats"
  assert (tokens["consumers"], tokens["consuming"]) == ("1", "1/1")
  assert tokens["prefetch"] == "32"
  assert (tokens["db_ingest"], tokens["db_workers"]) == ("off", "0")
  assert (tokens["backpressure"], tokens["valkey"]) == ("drop", "ok")
  assert tokens["previous_exit"] == "none"


def _boot_ready_tokens(monkeypatch, pool, codon_line=None):
  """Format one boot_ready line with stubbed probes; return its tokens."""
  from hpcperfstats.dbload.lib import sync_timedb_codon_bridge as bridge

  monkeypatch.setattr(listend.cfg, "get_rmq_queue", lambda: "stats")
  monkeypatch.setattr(
    listend.cfg, "get_listend_db_ingest_backpressure", lambda: "drop"
  )
  monkeypatch.setattr(listend, "_valkey_boot_probe", lambda: "ok")
  monkeypatch.setattr(listend, "_live_db_ingest_pool_active", lambda: pool)
  if isinstance(codon_line, Exception):

    def _raise():
      raise codon_line

    monkeypatch.setattr(bridge, "format_codon_parse_startup_line", _raise)
  elif codon_line is not None:
    monkeypatch.setattr(
      bridge, "format_codon_parse_startup_line", lambda: codon_line
    )
  rec = SimpleNamespace(process_id="p1", previous=("none", None, None, None))
  line = listend._format_listend_boot_ready_line(rec, 2, 2)
  return dict(t.split("=", 1) for t in line.split()[2:])


@pytest.mark.parametrize(
  ("line", "status"),
  [
    (
      "codon_parse status=enabled module=m api=parse_stats_lines_codon"
      " gil=off contexts=32 codon_mode=process_pool codonrt_serialize=0",
      "enabled",
    ),
    ("codon_parse status=disabled reason=extension_unavailable", "disabled"),
    (RuntimeError("bridge import failed"), "error"),
  ],
)
def test_boot_ready_reports_codon_parse_with_live_db_on(
  monkeypatch, line, status
):
  pool = SimpleNamespace(pool_processes=32)
  tokens = _boot_ready_tokens(monkeypatch, pool, line)
  assert tokens["db_ingest"] == "on"
  assert tokens["codon_parse"] == status
  keys = list(tokens)
  assert keys.index("codon_parse") == keys.index("db_workers") + 1


def test_boot_ready_has_no_codon_parse_with_live_db_off(monkeypatch):
  tokens = _boot_ready_tokens(monkeypatch, None)
  assert tokens["db_ingest"] == "off"
  assert "codon_parse" not in tokens


@pytest.mark.usefixtures("boot_cfg")
def test_boot_ready_after_bounded_wait_reports_partial_consuming(
  harness, monkeypatch
):
  _calls, logs, hooks = harness
  release = threading.Event()
  monkeypatch.setattr(listend, "BOOT_READY_WAIT_S", 0.0)
  monkeypatch.setattr(
    listend, "_amqp_consumer_main", lambda _session: release.wait(5)
  )
  try:
    lines = _run_until_boot_ready(logs, hooks)
  finally:
    release.set()
  assert len(lines) == 1
  assert " consuming=0/1 " in lines[0]


@pytest.mark.usefixtures("boot_cfg")
def test_boot_ready_reports_previous_clean_exit(harness):
  _calls, logs, hooks = harness
  _run_until_boot_ready(logs, hooks)
  logs.clear()
  listend._idle_monitor_stop_event.clear()
  lines = _run_until_boot_ready(logs, hooks)
  assert len(lines) == 1
  assert "previous_exit=clean exit_code=143 exit_reason=shutdown" in lines[0]


def test_boot_ready_wait_sits_between_reconnect_cap_and_stall_limit():
  assert 60 < listend.BOOT_READY_WAIT_S < 120


def test_pool_start_failures_log_action_required_and_error_type(harness):
  _calls, logs, hooks = harness

  def _fail_db():
    raise RuntimeError("django bootstrap failed")

  def _fail_archive():
    raise PermissionError(13, "denied")

  hooks["db_start"] = _fail_db
  hooks["archive_start"] = _fail_archive
  assert _run_main_until_consumer_sigterm() == 143
  assert (
    "ACTION_REQUIRED kind=db_pool_start_failed Failed to start listend db "
    "ingest pool: django bootstrap failed error_type=RuntimeError"
  ) in logs
  assert (
    "ACTION_REQUIRED kind=archive_pool_start_failed Failed to start listend "
    "archive pool: [Errno 13] denied error_type=PermissionError"
  ) in logs


class _RefusingBroker:
  """Fake broker that refuses connections until ``refuse_s`` has passed."""

  def __init__(self, refuse_s):
    self.start = time.monotonic()
    self.refuse_s = refuse_s
    self.attempts = 0
    self.accepted_at = None

  def probe(self):
    self.attempts += 1
    if time.monotonic() - self.start < self.refuse_s:
      return AMQPConnectionError("Connection refused")
    if self.accepted_at is None:
      self.accepted_at = time.monotonic()
    return None


def _staggered_consumer(started):
  def _consume(session):
    started.append(time.monotonic())
    time.sleep(listend._AMQP_CONSUME_STAGGER_SECONDS * session.index)
    session.attach_monotonic = time.monotonic()
    listend._idle_monitor_stop_event.wait(5)

  return _consume


@pytest.mark.usefixtures("boot_cfg")
def test_no_consumer_or_boot_ready_until_broker_accepts(harness, monkeypatch):
  """hpcperfstats03 T0: consumers raced a broker that was still starting."""
  _calls, logs, hooks = harness
  n = 4
  broker = _RefusingBroker(refuse_s=0.6)
  started: list[float] = []
  m = monkeypatch.setattr
  m(listend.cfg, "get_listend_amqp_consumer_count", lambda: n)
  m(listend, "BROKER_PROBE_INTERVAL_S", 0.02)
  m(listend, "_AMQP_CONSUME_STAGGER_SECONDS", 0.05)
  m(listend, "BOOT_READY_WAIT_S", 0.3)
  m(listend, "_amqp_broker_probe", broker.probe)
  m(listend, "_amqp_consumer_main", _staggered_consumer(started))
  lines = _run_until_boot_ready(logs, hooks)
  assert broker.accepted_at is not None and broker.attempts > 1
  assert len(started) == n
  assert min(started) >= broker.accepted_at
  ready = [i for i, m in enumerate(logs) if m.startswith("listend broker_")]
  boot = logs.index(lines[0])
  assert logs[ready[-1]].startswith("listend broker_ready ")
  assert ready[-1] < boot
  assert len(lines) == 1 and f" consuming={n}/{n} " in lines[0]


def test_broker_wait_line_is_rate_limited(harness, monkeypatch):
  _calls, logs, _hooks = harness
  broker = _RefusingBroker(refuse_s=0.4)
  monkeypatch.setattr(listend, "BROKER_PROBE_INTERVAL_S", 0.01)
  monkeypatch.setattr(listend, "BROKER_WAIT_LOG_INTERVAL_S", 60.0)
  monkeypatch.setattr(listend, "_amqp_broker_probe", broker.probe)
  assert listend._wait_for_amqp_broker() is True
  waits = [m for m in logs if m.startswith("listend broker_wait ")]
  ready = [m for m in logs if m.startswith("listend broker_ready ")]
  assert broker.attempts > 5
  assert len(waits) == 1
  assert "attempts=1 suppressed_n=0 error_type=AMQPConnectionError" in waits[0]
  assert len(ready) == 1 and f"attempts={broker.attempts}" in ready[0]


def _simulated_broker_outage(monkeypatch, outage_s):
  """Run one broker wait on a fake clock against an ``outage_s`` refusal.

  Returns ``(start, [(t, line), ...])``: every listend line with the fake
  monotonic time it was logged at.
  """
  now = [1000.0]
  start = now[0]
  logs: list[tuple[float, str]] = []

  def _wait(timeout):
    now[0] += timeout
    return False

  def _probe():
    if now[0] - start < outage_s:
      return AMQPConnectionError("Connection refused")
    return None

  m = monkeypatch.setattr
  m(listend, "log_print", lambda msg, **_k: logs.append((now[0], msg)))
  m(listend.time, "monotonic", lambda: now[0])
  m(listend._idle_monitor_stop_event, "wait", _wait)
  m(listend, "_amqp_broker_probe", _probe)
  assert listend._wait_for_amqp_broker() is True
  return start, logs


def test_broker_wait_line_backs_off_over_a_long_outage(monkeypatch):
  """hpcperfstats02 2026-12-21: RabbitMQ down for hours (disk full) logged
  ``broker_wait`` every 30 s, 442 lines that failed LISTEND-LOG-VOLUME."""
  outage_s = 3 * 3600.0
  start, logs = _simulated_broker_outage(monkeypatch, outage_s)
  waits = [(t, m) for t, m in logs if m.startswith("listend broker_wait ")]
  ready = [(t, m) for t, m in logs if m.startswith("listend broker_ready ")]
  assert len(waits) <= 25
  assert waits[0][0] == start and " attempts=1 suppressed_n=0 " in waits[0][1]
  gaps = [b[0] - a[0] for a, b in itertools.pairwise(waits)]
  assert gaps[0] == pytest.approx(listend.BROKER_WAIT_LOG_INTERVAL_S)
  assert gaps == sorted(gaps)
  assert max(gaps) == pytest.approx(listend.BROKER_WAIT_LOG_MAX_INTERVAL_S)
  logged_or_held = sum(
    1 + int(m.split(" suppressed_n=")[1].split()[0]) for _t, m in waits
  )
  assert f" attempts={logged_or_held} " in waits[-1][1]
  assert len(ready) == 1
  ready_t, ready_line = ready[0]
  assert ready_t - start <= outage_s + listend.BROKER_PROBE_INTERVAL_S
  probes = int(outage_s / listend.BROKER_PROBE_INTERVAL_S) + 1
  assert ready_line.endswith(f" attempts={probes}")


def test_broker_wait_backoff_restarts_fast_on_the_next_wait(monkeypatch):
  _simulated_broker_outage(monkeypatch, 3 * 3600.0)
  start, logs = _simulated_broker_outage(monkeypatch, 100.0)
  waits = [t for t, m in logs if m.startswith("listend broker_wait ")]
  assert waits[:2] == [start, start + listend.BROKER_WAIT_LOG_INTERVAL_S]


def test_sigterm_during_broker_wait_exits_143_without_consumers(
  harness, monkeypatch
):
  calls, logs, _hooks = harness
  broker = _RefusingBroker(refuse_s=60.0)
  monkeypatch.setattr(listend, "BROKER_PROBE_INTERVAL_S", 0.02)
  monkeypatch.setattr(listend, "_amqp_broker_probe", broker.probe)
  threading.Timer(0.2, _sigterm_self).start()
  assert _run_main_until_consumer_sigterm() == 143
  assert "consume" not in calls
  assert not _boot_ready_lines(logs)
  assert [c for c in calls if c in TEARDOWN] == TEARDOWN


def test_log_throttle_counts_held_lines(monkeypatch):
  now = [100.0]
  monkeypatch.setattr(listend.time, "monotonic", lambda: now[0])
  throttle = LogThrottle(30.0)
  assert [throttle.take() for _ in range(16)] == [0] + [None] * 15
  now[0] += 30.0
  assert throttle.take() == 15
  assert throttle.take() is None


def test_connect_error_line_is_rate_limited_across_consumers(monkeypatch):
  """272 connect-error lines in 85 s: 16 consumers retrying every 5 s."""
  logs: list[str] = []
  now = [100.0]
  monkeypatch.setattr(listend, "log_print", lambda msg, **_k: logs.append(msg))
  monkeypatch.setattr(listend.time, "monotonic", lambda: now[0])
  interval_s = listend.AMQP_RECONNECT_LOG_INTERVAL_S
  monkeypatch.setattr(
    listend, "_amqp_connect_error_log", LogThrottle(interval_s)
  )
  exc = AMQPConnectionError("Connection refused")
  kinds = {listend._log_amqp_outer_loop_error(exc) for _ in range(16)}
  assert kinds == {"connection"}
  assert len(logs) == 1 and logs[0].endswith(" suppressed_n=0")
  now[0] += interval_s - 1.0
  listend._log_amqp_outer_loop_error(exc)
  assert len(logs) == 1
  now[0] += 1.0
  listend._log_amqp_outer_loop_error(exc)
  assert len(logs) == 2
  assert logs[1].startswith("Error establishing RabbitMQ connection: ")
  assert logs[1].endswith(" suppressed_n=16")

"""listend never drops or hot-loops a delivery it cannot write yet.

2026-12-22 (a site's archive disk filled): listend nacked every ENOSPC
delivery with ``requeue=True`` and no delay, so the quorum ingest queue
redelivered the same messages in a tight loop; RabbitMQ 4.x drops a message
once its delivery limit (default 20) is exceeded and no dead-letter
exchange is set. Now a write error only an operator can clear (full disk,
quota, permission, read-only) holds the delivery unacked, stops consuming
and retries the same write until it succeeds; the DB backpressure pause
archives and acks the delivery in hand instead of nacking it; and listend
keeps a ``delivery-limit: -1`` policy on the ingest queue.
"""

from __future__ import annotations

import errno
import json
import threading
import time
import urllib.error

import pytest

import hpcperfstats.listend as ld

HOST = "c401-001.demo.cluster.local"
BODY = f"\n1795343696.933871 100 {HOST}\ncpu 0 1 2 3\n".encode()


class _Conn:
  """Connection double: threadsafe callbacks run at once, timers on demand."""

  is_closed = False
  is_closing = False

  def __init__(self):
    self.timers = []

  def call_later(self, delay, cb):
    self.timers.append((delay, cb))

  def fire_timers(self):
    timers, self.timers = self.timers, []
    for _delay, cb in timers:
      cb()

  def add_callback_threadsafe(self, cb):
    cb()


class _Channel:
  is_closed = False
  is_closing = False

  def __init__(self):
    self.acked, self.nacked, self.stops = [], [], 0

  def basic_ack(self, delivery_tag=None):
    self.acked.append(delivery_tag)

  def basic_nack(self, delivery_tag=None, requeue=False):
    self.nacked.append((delivery_tag, requeue))

  def stop_consuming(self):
    self.stops += 1


class _Frame:
  def __init__(self, tag):
    self.delivery_tag = tag
    self.redelivered = False


def _enospc():
  return OSError(errno.ENOSPC, "No space left on device")


class _FlakyAppend:
  """``append_monitor_payload_to_archive`` that fails ``fails`` times."""

  def __init__(self, fails, exc=None):
    self.fails, self.calls = fails, 0
    self.exc = exc or _enospc()

  def __call__(self, _message):
    self.calls += 1
    if self.calls <= self.fails:
      raise self.exc
    return ld.ArchiveAppendResult(HOST, "/x/current", 0, 0)


@pytest.fixture
def hold_env(monkeypatch):
  lines = []
  monkeypatch.setattr(ld, "log_print", lambda m, **_k: lines.append(str(m)))
  monkeypatch.setattr(ld, "ARCHIVE_HOLD_RETRY_S", 0.01)
  monkeypatch.setattr(ld, "_archive_hold_count", 0)
  monkeypatch.setattr(ld, "_archive_hold_since", None)
  monkeypatch.setattr(ld, "_archive_hold_log", ld.LogThrottle(600.0))
  monkeypatch.setattr(ld, "_archive_hold_released_log", ld.LogThrottle(600.0))
  monkeypatch.setattr(ld, "_amqp_sessions", [])
  monkeypatch.setattr(ld, "_db_backpressure_pause", False)
  monkeypatch.setattr(
    ld, "_listend_dup_stats", dict.fromkeys(ld._LISTEND_DUP_STAT_KEYS, 0)
  )
  monkeypatch.setattr(
    ld, "_listend_totals", dict.fromkeys(ld._LISTEND_TOTAL_KEYS, 0)
  )
  monkeypatch.setattr(ld, "_live_db_ingest_pool_active", lambda: None)
  monkeypatch.setattr(ld, "_after_archive_ack", lambda *_a: None)
  ld._archive_pool_stop.clear()
  ld._idle_monitor_stop_event.clear()
  ld._amqp_tls.held = []
  yield lines
  ld._amqp_tls.held = []


def _session():
  session = ld._AmqpConsumeSession(0)
  session.bind(_Conn(), _Channel())
  return session


def test_space_error_holds_delivery_and_stops_consume_without_nack(
  hold_env, monkeypatch
):
  """ENOSPC: consumers stop, no nack, the same write retries, then ack."""
  session = _session()
  monkeypatch.setattr(ld, "_amqp_sessions", [session])
  flaky = _FlakyAppend(fails=3)
  monkeypatch.setattr(ld, "append_monitor_payload_to_archive", flaky)
  ld._archive_and_submit_then_ack(
    7, BODY, session=session, ack_generation=session.generation
  )
  ch = session.channel
  assert flaky.calls == 4
  assert ch.nacked == []
  assert ch.acked == [7]
  assert ch.stops == 1
  assert session.pause_stop_requested is True
  assert ld._archive_hold_count == 0
  assert ld._listend_dup_stats["error_nacks"] == 0
  assert ld._listend_totals["archive_hold"] == 1
  stopped = [m for m in hold_env if "listend archive hold: " in m]
  assert stopped == [
    "ACTION_REQUIRED kind=archive_write_failed listend archive hold:"
    " consume stopped until the archive write succeeds: [Errno 28] No"
    " space left on device error_type=OSError suppressed_n=0"
  ]
  released = [m for m in hold_env if "listend archive hold released" in m]
  assert len(released) == 1
  assert "Error processing message" not in "\n".join(hold_env)


def test_space_error_in_the_exception_chain_holds(hold_env, monkeypatch):
  """A wrapper raised while handling ENOSPC is a space error too."""
  session = _session()
  try:
    raise _enospc()
  except OSError as inner:
    try:
      raise RuntimeError("append failed") from inner
    except RuntimeError as wrapped:
      exc = wrapped
  monkeypatch.setattr(
    ld, "append_monitor_payload_to_archive", _FlakyAppend(1, exc)
  )
  ld._archive_and_submit_then_ack(
    8, BODY, session=session, ack_generation=session.generation
  )
  assert session.channel.nacked == []
  assert session.channel.acked == [8]


def test_hold_waits_while_the_disk_stays_full(hold_env, monkeypatch):
  """The consumer stays stopped while the write keeps failing."""
  session = _session()
  monkeypatch.setattr(ld, "_amqp_sessions", [session])
  flaky = _FlakyAppend(fails=10**9)
  monkeypatch.setattr(ld, "append_monitor_payload_to_archive", flaky)
  worker = threading.Thread(
    target=ld._archive_and_submit_then_ack,
    args=(9, BODY),
    kwargs={"session": session, "ack_generation": session.generation},
    daemon=True,
  )
  worker.start()
  deadline = time.monotonic() + 5.0
  while flaky.calls < 5 and time.monotonic() < deadline:
    time.sleep(0.01)
  assert ld._archive_hold_active() is True
  assert ld._consume_pause_requested(session) is True
  assert session.channel.nacked == []
  flaky.fails = 0
  worker.join(timeout=5.0)
  assert not worker.is_alive()
  assert session.channel.acked == [9]
  assert ld._archive_hold_active() is False


def test_held_delivery_is_released_when_its_session_rebinds(
  hold_env, monkeypatch
):
  """A held delivery whose channel closed is redelivered by the broker."""
  session = _session()
  enqueued = session.generation
  flaky = _FlakyAppend(fails=10**9)
  monkeypatch.setattr(ld, "append_monitor_payload_to_archive", flaky)

  def rebind_after_first_retry(_s):
    if flaky.calls >= 2:
      session.bind(_Conn(), _Channel())
    return False

  monkeypatch.setattr(ld._archive_pool_stop, "wait", rebind_after_first_retry)
  old_channel = session.channel
  ld._archive_and_submit_then_ack(
    10, BODY, session=session, ack_generation=enqueued
  )
  assert old_channel.acked == old_channel.nacked == []
  assert session.channel.acked == session.channel.nacked == []
  assert ld._archive_hold_count == 0
  assert ld._listend_dup_stats["stale_unarchived"] == 1


def test_non_operator_archive_error_nacks_once_after_the_delay(
  hold_env, monkeypatch
):
  """EIO is not a hold error: no hold, and one nack once the delay ends.

  The broker has no delivery limit, so an immediate nack would loop a
  message that always fails.
  """
  session = _session()
  monkeypatch.setattr(
    ld,
    "append_monitor_payload_to_archive",
    _FlakyAppend(1, OSError(errno.EIO, "Input/output error")),
  )
  ld._archive_and_submit_then_ack(
    11, BODY, session=session, ack_generation=session.generation
  )
  assert session.channel.nacked == []
  assert [d for d, _cb in session.connection.timers] == [ld.ERROR_NACK_DELAY_S]
  session.connection.fire_timers()
  assert session.channel.nacked == [(11, True)]
  assert session.channel.stops == 0
  assert ld._listend_totals["archive_hold"] == 0


def test_delayed_nack_is_dropped_when_its_session_rebinds(
  hold_env, monkeypatch
):
  """The old tag must never reach the new channel."""
  session = _session()
  conn, old = session.connection, session.channel
  monkeypatch.setattr(
    ld,
    "append_monitor_payload_to_archive",
    _FlakyAppend(1, OSError(errno.EIO, "Input/output error")),
  )
  ld._archive_and_submit_then_ack(
    14, BODY, session=session, ack_generation=session.generation
  )
  session.bind(_Conn(), _Channel())
  conn.fire_timers()
  assert old.nacked == session.channel.nacked == []
  assert session.reconnect_requested is False


@pytest.mark.parametrize("closed", [False, True])
def test_sync_path_other_error_nacks_after_the_delay(
  hold_env, monkeypatch, closed
):
  """Without the archive pool the nack waits too, and a channel that closed
  meanwhile gets no nack and no reconnect request."""
  monkeypatch.setattr(ld, "_archive_pool_started", False)
  reconnects = []
  monkeypatch.setattr(
    ld, "_request_amqp_full_reconnect", lambda *a, **_k: reconnects.append(a)
  )
  monkeypatch.setattr(
    ld,
    "append_monitor_payload_to_archive",
    _FlakyAppend(1, OSError(errno.EIO, "Input/output error")),
  )
  ch = _Channel()
  ch.connection = _Conn()
  ld.on_message(ch, _Frame(15), None, BODY)
  assert ch.nacked == ch.acked == []
  assert [d for d, _cb in ch.connection.timers] == [ld.ERROR_NACK_DELAY_S]
  ch.is_closed = closed
  ch.connection.fire_timers()
  assert ch.nacked == ([] if closed else [(15, True)])
  assert reconnects == []


def test_sync_path_space_error_holds_on_the_io_thread(hold_env, monkeypatch):
  """Without the archive pool the I/O thread holds and retries the write."""
  monkeypatch.setattr(ld, "_archive_pool_started", False)
  flaky = _FlakyAppend(fails=2)
  monkeypatch.setattr(ld, "append_monitor_payload_to_archive", flaky)
  ch = _Channel()
  ld.on_message(ch, _Frame(12), None, BODY)
  assert ch.nacked == ch.acked == []
  assert ch.stops == 1
  assert ld._archive_hold_active() is True
  conn = type("Conn", (), {"is_closed": False})()
  conn.process_data_events = lambda **_k: time.sleep(0.01)
  assert ld._wait_for_consume_resume(conn) is True
  assert flaky.calls == 3
  assert ch.acked == [12]
  assert ch.nacked == []
  assert ld._archive_hold_active() is False


def test_db_backpressure_pause_archives_and_acks_without_nack(
  hold_env, monkeypatch
):
  """The pause stops consuming; the delivery in hand is written, not sent
  back."""

  class _Pool:
    def should_pause_consume(self):
      return True

    def note_pause_enter(self):
      return None

  monkeypatch.setattr(ld, "_live_db_ingest_pool_active", lambda: _Pool())
  monkeypatch.setattr(
    ld, "_listend_db_backpressure_mode_is_pause", lambda: True
  )
  monkeypatch.setattr(ld, "_archive_pool_started", False)
  flaky = _FlakyAppend(fails=0)
  monkeypatch.setattr(ld, "append_monitor_payload_to_archive", flaky)
  ch = _Channel()
  ld.on_message(ch, _Frame(13), None, BODY)
  assert ld._db_backpressure_pause is True
  assert ch.stops == 1
  assert ch.nacked == []
  assert ch.acked == [13]
  assert flaky.calls == 1


def test_consumer_stopped_for_a_hold_rebinds_instead_of_reconnecting(
  hold_env,
):
  """A stop the hold asked for is a pause, even once the hold is gone."""
  session = _session()
  assert ld._consume_pause_requested(session) is False
  session.pause_stop_requested = True
  assert ld._consume_pause_requested(session) is True


class _Resp:
  def __init__(self, body):
    self.body = body

  def read(self):
    return self.body

  def __enter__(self):
    return self

  def __exit__(self, *_a):
    return False


def _fake_management(monkeypatch, queue):
  calls = []

  def urlopen(req, timeout=None):
    calls.append((req.get_method(), req.full_url, req.data))
    if req.get_method() == "GET":
      if queue is None:
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
      return _Resp(json.dumps(queue).encode())
    return _Resp(b"")

  monkeypatch.setattr(ld.urllib.request, "urlopen", urlopen)
  monkeypatch.setattr(ld.cfg, "get_rmq_server", lambda: "rabbitmq")
  monkeypatch.delenv("RABBITMQ_MANAGEMENT_URL", raising=False)
  return calls


@pytest.mark.parametrize("queue", [None, {"name": "stats", "arguments": {}}])
def test_policy_put_disables_delivery_limit(monkeypatch, queue):
  calls = _fake_management(monkeypatch, queue)
  state, detail = ld.ensure_ingest_delivery_limit_policy("stats")
  assert (state, detail) == ("ok", "applied")
  method, url, data = calls[-1]
  assert method == "PUT"
  assert url == (
    "http://rabbitmq:15672/api/policies/%2F/"
    "hpcperfstats-ingest-no-delivery-limit"
  )
  assert json.loads(data) == {
    "pattern": "^stats$",
    "definition": {"delivery-limit": -1},
    "priority": 0,
    "apply-to": "quorum_queues",
  }


def test_policy_respects_a_foreign_policy_that_disables_the_limit(
  monkeypatch,
):
  calls = _fake_management(
    monkeypatch,
    {
      "policy": "site-quorum",
      "effective_policy_definition": {"delivery-limit": -1},
    },
  )
  assert ld.ensure_ingest_delivery_limit_policy("stats") == (
    "ok",
    "policy=site-quorum",
  )
  assert [c[0] for c in calls] == ["GET"]


def test_policy_shadowed_by_a_foreign_policy_is_missing_and_not_clobbered(
  monkeypatch,
):
  calls = _fake_management(
    monkeypatch,
    {
      "policy": "site-quorum",
      "effective_policy_definition": {"max-length": 10},
    },
  )
  assert ld.ensure_ingest_delivery_limit_policy("stats") == (
    "missing",
    "shadowed_by=site-quorum",
  )
  assert [c[0] for c in calls] == ["GET"]


def test_policy_queue_argument_wins(monkeypatch):
  _fake_management(monkeypatch, {"arguments": {"x-delivery-limit": 5}})
  assert ld.ensure_ingest_delivery_limit_policy("stats") == (
    "missing",
    "queue_argument=5",
  )
  _fake_management(monkeypatch, {"arguments": {"x-delivery-limit": -1}})
  assert ld.ensure_ingest_delivery_limit_policy("stats") == (
    "ok",
    "queue_argument=-1",
  )


def test_policy_http_failure_is_missing(monkeypatch):
  def urlopen(req, timeout=None):
    raise urllib.error.URLError("refused")

  monkeypatch.setattr(ld.urllib.request, "urlopen", urlopen)
  state, detail = ld.ensure_ingest_delivery_limit_policy("stats")
  assert state == "missing"
  assert detail == "error_type=URLError"


def test_broker_policy_line_and_census_token(monkeypatch):
  lines = []
  monkeypatch.setattr(ld, "log_print", lambda m, **_k: lines.append(m))
  monkeypatch.setattr(ld, "_broker_policy_next_check", 0.0)
  monkeypatch.setattr(ld, "_broker_policy_state", "-")
  monkeypatch.setattr(
    ld,
    "ensure_ingest_delivery_limit_policy",
    lambda q: ("missing", "shadowed_by=site-quorum"),
  )
  ld._apply_ingest_delivery_limit_policy("stats")
  assert lines == [
    "ACTION_REQUIRED kind=broker_policy_missing listend broker policy"
    " queue=stats state=missing detail=shadowed_by=site-quorum"
  ]
  assert " broker_policy=missing" in ld._listend_census_line(now=1.0)
  ld._apply_ingest_delivery_limit_policy("stats")
  assert len(lines) == 1, "a reconnect inside the interval does not recheck"


@pytest.mark.parametrize(("state", "checks"), [("missing", 1), ("ok", 0)])
def test_idle_monitor_rechecks_only_a_missing_policy(
  monkeypatch, state, checks
):
  """A management API that was down at the bind must not leave a stable
  consumer without the policy."""
  calls = []
  monkeypatch.setattr(ld, "set_thread_role", lambda *_a, **_k: None)
  monkeypatch.setattr(ld, "IDLE_CHECK_INTERVAL", 0)
  monkeypatch.setattr(ld, "_listend_census_line", lambda: "census")
  monkeypatch.setattr(ld, "log_print", lambda *_a, **_k: None)
  monkeypatch.setattr(ld.cfg, "get_rmq_queue", lambda: "stats")
  monkeypatch.setattr(ld, "_broker_policy_state", state)
  monkeypatch.setattr(ld, "_apply_ingest_delivery_limit_policy", calls.append)
  monkeypatch.setattr(
    ld,
    "_emit_idle_monitor_report",
    lambda _now: ld._idle_monitor_stop_event.set(),
  )
  ld._idle_monitor_stop_event.clear()
  try:
    ld._idle_monitor()
  finally:
    ld._idle_monitor_stop_event.clear()
  assert calls == ["stats"] * checks

"""Regression tests for listend quorum declare / consume-setup helpers."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

import pytest

import hpcperfstats.tests.sync_smoke_import  # noqa: F401

# isort: off
# listend_smoke resolves only after sync_smoke_import put it on sys.path.
from listend_smoke.components import LOG_LINES_FAIL_PER_H

# isort: on


def test_declare_existing_queue_logs_attach_through_the_callers_log_fn(
  monkeypatch,
):
  import hpcperfstats.lib.rmq_quorum_queue as rq

  default: list[str] = []
  monkeypatch.setattr(rq, "log_print", default.append)
  given: list[str] = []
  rq.declare_durable_quorum_queue(MagicMock(), "q", log_fn=given.append)
  rq.declare_durable_quorum_queue(MagicMock(), "q")
  line = "AMQP attached to existing queue 'q' (passive declare; type unchanged)"
  assert given == default == [line]


def test_declare_existing_queue_uses_passive_without_x_queue_type():
  from hpcperfstats.lib.rmq_quorum_queue import declare_durable_quorum_queue

  channel = MagicMock()
  out = declare_durable_quorum_queue(channel, "stampede3")
  assert out is channel
  channel.queue_declare.assert_called_once_with(
    queue="stampede3",
    durable=True,
    passive=True,
  )
  kwargs = channel.queue_declare.call_args.kwargs
  assert "arguments" not in kwargs or kwargs.get("arguments") in (None, {})


def test_is_quorum_consume_setup_error_detects_541_text():
  from hpcperfstats.lib.rmq_quorum_queue import is_quorum_consume_setup_error

  exc = Exception(
    '(541, "INTERNAL_ERROR - timed out consuming from quorum queue '
    "'stampede3' in vhost '/': {'%2F_stampede3', 'rabbit@rabbitmq-prod'}\")"
  )
  assert is_quorum_consume_setup_error(exc) is True
  assert is_quorum_consume_setup_error(OSError("disk full")) is False


def test_is_quorum_consume_setup_error_detects_reply_code():
  from hpcperfstats.lib.rmq_quorum_queue import is_quorum_consume_setup_error

  class _E(Exception):
    reply_code = 541

  assert is_quorum_consume_setup_error(_E("x")) is True


def test_next_amqp_reconnect_backoff_seconds_grows_and_caps():
  from hpcperfstats.lib.rmq_quorum_queue import (
    next_amqp_reconnect_backoff_seconds,
  )

  assert next_amqp_reconnect_backoff_seconds(5) == 10
  assert next_amqp_reconnect_backoff_seconds(10) == 20
  assert next_amqp_reconnect_backoff_seconds(40) == 60
  assert next_amqp_reconnect_backoff_seconds(60) == 60


def test_listend_amqp_connection_parameters_sets_heartbeat():
  from hpcperfstats.lib.rmq_quorum_queue import (
    LISTEND_AMQP_HEARTBEAT_SECONDS,
    listend_amqp_connection_parameters,
  )

  p = listend_amqp_connection_parameters("rabbitmq")
  assert p.host == "rabbitmq"
  assert p.heartbeat == LISTEND_AMQP_HEARTBEAT_SECONDS


def test_listend_amqp_connection_parameters_sets_frame_max():
  import pika

  from hpcperfstats.lib.rmq_quorum_queue import (
    LISTEND_AMQP_FRAME_MAX,
    LISTEND_AMQP_HEARTBEAT_SECONDS,
    listend_amqp_connection_parameters,
  )

  p = listend_amqp_connection_parameters("rabbitmq")
  assert p.frame_max == LISTEND_AMQP_FRAME_MAX
  assert p.frame_max == 131072
  assert p.heartbeat == LISTEND_AMQP_HEARTBEAT_SECONDS
  assert pika.spec.FRAME_MAX_SIZE >= LISTEND_AMQP_FRAME_MAX


def test_listend_accepts_every_message_the_broker_accepts():
  """ls6 2026-12-06: an 80695349-byte message was over pika's 64 MiB default.

  The broker accepted it (max_message_size 128 MiB), every consumer that got
  it died with ``Error while consuming from RabbitMQ: (80695349, 67108864)``
  and the redelivery churned all 16 consumers. The client inbound cap must
  equal the broker's max_message_size.
  """
  import re
  from pathlib import Path

  from hpcperfstats.lib.rmq_quorum_queue import (
    listend_amqp_connection_parameters,
  )

  conf = Path(__file__).resolve().parents[2] / (
    "services-conf/rabbitmq_max_message_size.conf"
  )
  m = re.search(r"^max_message_size\s*=\s*(\d+)", conf.read_text(), re.M)
  assert m
  p = listend_amqp_connection_parameters("rabbitmq")
  assert p.max_inbound_message_body_size == int(m.group(1))
  assert p.max_inbound_message_body_size > 80695349


def test_bind_consume_skips_cancel_on_fresh_channel(monkeypatch):
  """Fresh channel must not cancel before the first basic_consume."""
  import hpcperfstats.listend as listend

  channel = MagicMock()
  cancel_calls = []
  channel.cancel = lambda: cancel_calls.append(1)
  channel.basic_consume = MagicMock()

  listend._bind_listend_consume(channel, "stampede3", had_consumer=False)
  assert cancel_calls == []
  channel.basic_consume.assert_called_once_with("stampede3", listend.on_message)

  listend._bind_listend_consume(channel, "stampede3", had_consumer=True)
  assert cancel_calls == [1]


def test_classify_amqp_outer_error_logs_consume_setup_for_541(monkeypatch):
  import hpcperfstats.listend as listend

  logs = []
  monkeypatch.setattr(listend, "log_print", lambda m: logs.append(m))
  monkeypatch.setattr(
    listend, "_amqp_consume_setup_log", listend.LogThrottle(30.0)
  )
  exc = Exception(
    '(541, "INTERNAL_ERROR - timed out consuming from quorum queue '
    "'stampede3'\")"
  )
  kind = listend._log_amqp_outer_loop_error(exc)
  assert kind == "quorum_consume_setup"
  assert logs == [
    f"AMQP quorum consume-setup timeout (541): {exc} suppressed_n=0"
  ]
  assert not any("Error establishing RabbitMQ connection" in m for m in logs)


def test_is_quorum_consume_setup_error_detects_bare_541_internal_error():
  from hpcperfstats.lib.rmq_quorum_queue import is_quorum_consume_setup_error

  assert (
    is_quorum_consume_setup_error(Exception("(541, 'INTERNAL_ERROR')")) is True
  )

  class _TupleExc(Exception):
    def __init__(self) -> None:
      super().__init__(541, "INTERNAL_ERROR")

  assert is_quorum_consume_setup_error(_TupleExc()) is True


def test_is_amqp_peer_reset_reconnect_error_detects_connection_reset():
  from hpcperfstats.lib.rmq_quorum_queue import (
    is_amqp_peer_reset_reconnect_error,
  )

  assert (
    is_amqp_peer_reset_reconnect_error(
      ConnectionResetError(104, "Connection reset by peer")
    )
    is True
  )
  assert (
    is_amqp_peer_reset_reconnect_error(
      Exception("Timeout during AMQP handshake")
    )
    is True
  )
  assert is_amqp_peer_reset_reconnect_error(OSError("disk full")) is False


def test_should_use_amqp_exponential_reconnect_backoff_peer_reset():
  from hpcperfstats.lib.rmq_quorum_queue import (
    should_use_amqp_exponential_reconnect_backoff,
  )

  assert (
    should_use_amqp_exponential_reconnect_backoff(
      ConnectionResetError(104, "reset")
    )
    is True
  )


def test_apply_amqp_reconnect_backoff_grows():
  import hpcperfstats.listend as listend

  session = listend._AmqpConsumeSession(0)
  assert listend._apply_amqp_reconnect_backoff(session) == 10
  assert session.reconnect_backoff_s == 10
  assert listend._apply_amqp_reconnect_backoff(session) == 20


def test_reconnect_backoff_is_per_consumer_session(monkeypatch):
  """One consumer's 541 storm must not grow or reset a sibling's backoff."""
  import hpcperfstats.listend as listend

  a, b = listend._AmqpConsumeSession(0), listend._AmqpConsumeSession(1)
  for _ in range(3):
    listend._apply_amqp_reconnect_backoff(a)
  assert (a.reconnect_backoff_s, b.reconnect_backoff_s) == (40, 5)
  assert listend._apply_amqp_reconnect_backoff(b) == 10
  assert a.reconnect_backoff_s == 40
  b.attach_monotonic = 1000.0
  monkeypatch.setattr(listend.time, "monotonic", lambda: 1031.0)
  listend._maybe_reset_amqp_reconnect_backoff_after_stable_consume(b)
  listend._maybe_reset_amqp_reconnect_backoff_after_stable_consume(a)
  assert (a.reconnect_backoff_s, b.reconnect_backoff_s) == (40, 5)


def test_maybe_reset_backoff_after_stable_consume(monkeypatch):
  import hpcperfstats.listend as listend

  session = listend._AmqpConsumeSession(0)
  session.reconnect_backoff_s = 40
  session.attach_monotonic = 1000.0
  monkeypatch.setattr(listend.time, "monotonic", lambda: 1010.0)
  listend._maybe_reset_amqp_reconnect_backoff_after_stable_consume(session)
  assert session.reconnect_backoff_s == 40
  monkeypatch.setattr(listend.time, "monotonic", lambda: 1031.0)
  listend._maybe_reset_amqp_reconnect_backoff_after_stable_consume(session)
  assert session.reconnect_backoff_s == 5


def test_request_amqp_full_reconnect_closes_channel_then_connection(
  monkeypatch,
):
  import hpcperfstats.listend as listend

  calls = []

  def _fake_close(channel, connection, *, stop_consuming=False):
    calls.append(("close", stop_consuming, channel, connection))

  monkeypatch.setattr(
    listend, "_close_amqp_channel_and_connection_gracefully", _fake_close
  )
  monkeypatch.setattr(listend, "log_print", lambda _m: None)

  channel = MagicMock()
  conn = MagicMock()
  channel.connection = conn
  monkeypatch.setattr(listend, "_amqp_reconnect_requested", False)
  listend._request_amqp_full_reconnect(channel, "Channel is closed.")
  assert calls == [("close", True, channel, conn)]


def test_reconnect_request_test_does_not_leak_into_consumer_pool_tests():
  """The flag it sets made the next module's acks no-op (test order)."""
  import subprocess
  import sys
  from pathlib import Path

  here = Path(__file__).resolve()
  out = subprocess.run(
    [
      sys.executable,
      "-m",
      "pytest",
      "-q",
      "-p",
      "no:cacheprovider",
      f"{here}::test_request_amqp_full_reconnect_closes_channel_then_connection",
      f"{here.with_name('test_listend_amqp_consumer_pool.py')}"
      "::test_n1_skips_reorder",
    ],
    cwd=here.parents[2],
    capture_output=True,
    text=True,
    timeout=300,
    check=False,
  )
  assert out.returncode == 0, out.stdout[-2000:]


def _run_consumer_until_sleeps(
  monkeypatch, listend, connect, n_sleeps, on_sleep=None, stamps=None
):
  """Run one consumer thread body until it has slept ``n_sleeps`` times.

  Every process-wide ``LogThrottle`` of listend starts fresh; ``on_sleep``
  gets the sleep count after each reconnect sleep. When ``stamps`` is a
  list, it gets ``time.monotonic()`` of each logged line.
  """
  logs: list[str] = []
  sleeps: list[float] = []

  def _sleep(seconds):
    sleeps.append(seconds)
    if on_sleep is not None:
      on_sleep(len(sleeps))
    if len(sleeps) >= n_sleeps:
      listend._idle_monitor_stop_event.set()

  def _log(msg, **_k):
    logs.append(str(msg))
    if stamps is not None:
      stamps.append(listend.time.monotonic())

  m = monkeypatch.setattr
  m(listend, "log_print", _log)
  m(listend, "set_thread_role", lambda *_a, **_k: None)
  m(listend.cfg, "get_rmq_server", lambda: "rabbitmq")
  m(listend.cfg, "get_rmq_queue", lambda: "stats")
  m(listend.pika, "BlockingConnection", connect)
  m(listend, "ensure_ingest_delivery_limit_policy", lambda _q: ("ok", "-"))
  m(listend, "_broker_policy_next_check", 0.0)
  for name, value in list(vars(listend).items()):
    if isinstance(value, listend.LogThrottle):
      m(listend, name, listend.LogThrottle(value.interval_s))
  m(listend, "_amqp_consumer_count", 2)
  m(listend.time, "sleep", _sleep)
  listend._idle_monitor_stop_event.clear()
  # The consumer binds its session to thread-local state, so it gets a thread.
  t = threading.Thread(
    target=listend._amqp_consumer_main, args=(listend._AmqpConsumeSession(0),)
  )
  try:
    t.start()
    t.join(30)
    assert not t.is_alive()
  finally:
    listend._idle_monitor_stop_event.set()
    t.join(5)
    listend._idle_monitor_stop_event.clear()
  return logs, sleeps


def test_refused_connections_back_off_and_log_once_per_window(monkeypatch):
  """A broker down mid-run: 5 s retries were 16 lines per retry round."""
  from pika.exceptions import AMQPConnectionError

  import hpcperfstats.listend as listend

  def _refuse(_parameters):
    raise AMQPConnectionError("Connection refused")

  logs, sleeps = _run_consumer_until_sleeps(monkeypatch, listend, _refuse, 5)
  assert sleeps == [10, 20, 40, 60, 60]
  starting = [m for m in logs if m.startswith("Starting Connection")]
  errors = [m for m in logs if "Error establishing RabbitMQ" in m]
  assert starting == ["Starting Connection suppressed_n=0"]
  assert len(errors) == 1 and errors[0].endswith(" suppressed_n=0")


RETRY_STEP_S = 60.0 / 16


def _storm(monkeypatch, listend, connect, hours):
  """Run one consumer against ``connect`` for ``hours`` of fake time.

  Each reconnect sleep advances the fake clock by ``RETRY_STEP_S``: 16
  consumers at the 60 s backoff cap share the process-wide throttles, so
  together they retry about that often. Returns the logged lines, the
  fake-clock second of each, and the second of each connection attempt.
  """
  now = [0.0]
  attempts: list[float] = []
  stamps: list[float] = []

  def _connect(parameters):
    attempts.append(now[0])
    return connect(parameters)

  def _advance(_n_sleeps):
    now[0] += RETRY_STEP_S
    if now[0] >= hours * 3600.0:
      listend._idle_monitor_stop_event.set()

  monkeypatch.setattr(listend.time, "monotonic", lambda: now[0])
  logs, _ = _run_consumer_until_sleeps(
    monkeypatch, listend, _connect, 10**9, _advance, stamps
  )
  return logs, stamps, attempts


def _suppressed_n(line):
  """Return the ``suppressed_n=`` value at the end of ``line``."""
  return int(line.rsplit("suppressed_n=", 1)[1])


def test_refused_connection_storm_logs_connect_lines_once_per_window(
  monkeypatch,
):
  """hpcperfstats01 2026-12-22: ``Starting Connection`` logged every 30 s.

  One hour of 16 consumers retrying a refusing broker logs ``Starting
  Connection`` and ``Error establishing RabbitMQ connection`` at most once
  per ``AMQP_RECONNECT_LOG_INTERVAL_S`` each, plus the first, and the
  lines plus their ``suppressed_n=`` account for every attempt up to the
  last line. With the 60 s census and the 10-minute idle line the hour
  stays within the deploy smoke's ``LOG_LINES_FAIL_PER_H``.
  """
  from pika.exceptions import AMQPConnectionError

  import hpcperfstats.listend as listend

  def _refuse(_parameters):
    raise AMQPConnectionError("Connection refused")

  logs, stamps, attempts = _storm(monkeypatch, listend, _refuse, 1)
  assert len(attempts) > 900
  background = 3600 // listend.IDLE_CHECK_INTERVAL + (
    3600 // listend.MESSAGE_WINDOW_SECONDS
  )
  assert background + len(logs) <= LOG_LINES_FAIL_PER_H, len(logs)
  cap = 1 + int(3600 // listend.AMQP_RECONNECT_LOG_INTERVAL_S)
  for prefix in ("Starting Connection", "Error establishing RabbitMQ"):
    hits = [
      (t, m) for t, m in zip(stamps, logs, strict=True) if m.startswith(prefix)
    ]
    assert 2 <= len(hits) <= cap, (prefix, len(hits))
    assert _suppressed_n(hits[0][1]) == 0
    represented = sum(1 + _suppressed_n(m) for _, m in hits)
    assert represented == sum(t <= hits[-1][0] for t in attempts)


def test_connection_closed_during_consume_backs_off(monkeypatch):
  from pika.exceptions import ConnectionClosedByBroker

  import hpcperfstats.listend as listend

  channel = MagicMock()
  channel.start_consuming.side_effect = ConnectionClosedByBroker(
    320, "CONNECTION_FORCED"
  )
  connection = MagicMock(is_closed=False)
  connection.channel.return_value = channel
  m = monkeypatch.setattr
  m(listend, "declare_durable_quorum_queue", lambda ch, _q, **_k: ch)
  m(listend, "_get_rmq_queue_depth_for_monitor", lambda: 0)
  m(listend, "_negotiated_amqp_frame_max", lambda *_a: 131072)
  m(listend, "_listend_qos_prefetch_count", lambda: 32)
  logs, sleeps = _run_consumer_until_sleeps(
    monkeypatch, listend, lambda _p: connection, 3
  )
  assert sleeps == [10, 20, 40]
  assert sum("Error while consuming from RabbitMQ: " in m for m in logs) == 3


@pytest.mark.parametrize("raised_by", ["basic_consume", "start_consuming"])
def test_541_reconnect_storm_logs_each_reconnect_line_once_per_window(
  monkeypatch, raised_by
):
  """hpcperfstats01 2026-12-22: 971 attached / prefetch and 963 541 lines.

  The boot attach and prefetch lines always log; 100 reconnects inside one
  throttle window then log the first reconnect's attach, prefetch and 541
  lines once, and after the window one line of each carries
  ``suppressed_n=`` for the reconnects held back.
  """
  from pika.exceptions import ChannelClosedByBroker

  import hpcperfstats.listend as listend

  channel = MagicMock()
  getattr(channel, raised_by).side_effect = ChannelClosedByBroker(
    541, "INTERNAL_ERROR - timed out consuming from quorum queue 'stats'"
  )
  connection = MagicMock(is_closed=False)
  connection.channel.return_value = channel
  m = monkeypatch.setattr
  m(listend, "_get_rmq_queue_depth_for_monitor", lambda: 0)
  m(listend, "_negotiated_amqp_frame_max", lambda *_a: 131072)
  m(listend, "_listend_qos_prefetch_count", lambda: 32)

  def _age_throttles(n_sleeps):
    if n_sleeps == 100:
      for value in vars(listend).values():
        if isinstance(value, listend.LogThrottle) and value.last_monotonic:
          value.last_monotonic -= value.interval_s + 1.0

  logs, sleeps = _run_consumer_until_sleeps(
    monkeypatch, listend, lambda _p: connection, 101, _age_throttles
  )
  assert sleeps[:5] == [10, 20, 40, 60, 60] and len(sleeps) == 101
  attached = [m for m in logs if m.startswith("AMQP attached to existing")]
  rebinds = [m for m in logs if m.startswith("listend amqp consumer=0 ")]
  timeouts = [m for m in logs if "consume-setup timeout (541)" in m]
  assert len(attached) == len(rebinds) == 3 and len(timeouts) == 2
  assert "suppressed_n=" not in attached[0] + rebinds[0]
  assert [m.rsplit(" ", 1)[1] for m in attached[1:] + rebinds[1:]] == [
    "suppressed_n=0",
    "suppressed_n=98",
  ] * 2
  assert timeouts[0].endswith(" suppressed_n=0")
  assert timeouts[1].endswith(" suppressed_n=99")


def test_541_storm_logs_startup_depth_line_once_per_window(monkeypatch):
  """hpcperfstats01 2026-12-22: about 60 startup depth lines an hour.

  Consumer 0 logs ``Messages waiting to be consumed at startup:`` on every
  bind. In an hour of quorum 541 reconnects the line logs at most once per
  ``AMQP_RECONNECT_LOG_INTERVAL_S`` plus the first, its ``suppressed_n=``
  accounts for every bind up to the last line, and the management-API
  depth probe runs only for a line that logs.
  """
  from pika.exceptions import ChannelClosedByBroker

  import hpcperfstats.listend as listend

  probes: list[int] = []

  def _probe():
    probes.append(1)
    return 7

  channel = MagicMock()
  channel.basic_consume.side_effect = ChannelClosedByBroker(
    541, "INTERNAL_ERROR - timed out consuming from quorum queue 'stats'"
  )
  connection = MagicMock(is_closed=False)
  connection.channel.return_value = channel
  m = monkeypatch.setattr
  m(listend, "_get_rmq_queue_depth_for_monitor", _probe)
  m(listend, "_negotiated_amqp_frame_max", lambda *_a: 131072)
  m(listend, "_listend_qos_prefetch_count", lambda: 32)
  logs, stamps, attempts = _storm(
    monkeypatch, listend, lambda _p: connection, 1
  )
  assert len(attempts) > 900
  hits = [
    (t, m)
    for t, m in zip(stamps, logs, strict=True)
    if m.startswith("Messages waiting to be consumed at startup: 7")
  ]
  cap = 1 + int(3600 // listend.AMQP_RECONNECT_LOG_INTERVAL_S)
  assert 2 <= len(hits) <= cap, len(hits)
  assert _suppressed_n(hits[0][1]) == 0
  represented = sum(1 + _suppressed_n(m) for _, m in hits)
  assert represented == sum(t <= hits[-1][0] for t in attempts)
  assert len(probes) == len(hits)


def test_541_loop_of_hours_stays_within_log_volume_budget(monkeypatch):
  """hpcperfstats01 2026-12-22: a quorum 541 loop logged 126 lines/h.

  Three hours of 16 consumers in a 541 reconnect loop: every steady hour
  (after the first) of throttled reconnect lines plus the 60 s census and
  the 10-minute idle line stays within ``LOG_LINES_FAIL_PER_H``, the
  budget ``LISTEND-LOG-VOLUME`` grades.
  """
  from pika.exceptions import ChannelClosedByBroker

  import hpcperfstats.listend as listend

  channel = MagicMock()
  channel.basic_consume.side_effect = ChannelClosedByBroker(
    541, "INTERNAL_ERROR - timed out consuming from quorum queue 'stats'"
  )
  connection = MagicMock(is_closed=False)
  connection.channel.return_value = channel
  m = monkeypatch.setattr
  m(listend, "_get_rmq_queue_depth_for_monitor", lambda: 0)
  m(listend, "_negotiated_amqp_frame_max", lambda *_a: 131072)
  m(listend, "_listend_qos_prefetch_count", lambda: 32)
  _, stamps, attempts = _storm(monkeypatch, listend, lambda _p: connection, 3)
  assert len(attempts) > 2700
  background = 3600 // listend.IDLE_CHECK_INTERVAL + (
    3600 // listend.MESSAGE_WINDOW_SECONDS
  )
  per_hour = [
    background + sum(h * 3600 <= t < (h + 1) * 3600 for t in stamps)
    for h in (1, 2)
  ]
  assert max(per_hour) <= LOG_LINES_FAIL_PER_H, per_hour


def test_classify_amqp_outer_error_logs_peer_reset(monkeypatch):
  import hpcperfstats.listend as listend

  logs = []
  monkeypatch.setattr(listend, "log_print", lambda m: logs.append(m))
  kind = listend._log_amqp_outer_loop_error(
    ConnectionResetError(104, "Connection reset by peer")
  )
  assert kind == "peer_reset"
  assert any("peer reset" in m.lower() for m in logs)


def test_classify_amqp_outer_error_logs_handshake_as_peer_reset(monkeypatch):
  import hpcperfstats.listend as listend

  logs = []
  monkeypatch.setattr(listend, "log_print", lambda m: logs.append(m))
  kind = listend._log_amqp_outer_loop_error(
    Exception("Timeout during AMQP handshake")
  )
  assert kind == "peer_reset"
  assert any("peer reset" in m.lower() for m in logs)


def test_classify_amqp_outer_error_logs_establishing_for_tcp(monkeypatch):
  import hpcperfstats.listend as listend

  logs = []
  monkeypatch.setattr(listend, "log_print", lambda m: logs.append(m))
  monkeypatch.setattr(
    listend, "_amqp_connect_error_log", listend.LogThrottle(30.0)
  )
  kind = listend._log_amqp_outer_loop_error(Exception("Connection refused"))
  assert kind == "connection"
  assert any("Error establishing RabbitMQ connection" in m for m in logs)


def test_declare_missing_queue_creates_durable_quorum_on_replacement_channel():
  from hpcperfstats.lib.rmq_quorum_queue import declare_durable_quorum_queue

  created = MagicMock()
  connection = MagicMock()
  connection.channel.return_value = created

  class _NotFound(Exception):
    reply_code = 404

  def _passive_missing(**kwargs):
    if kwargs.get("passive"):
      raise _NotFound(
        "(404, \"NOT_FOUND - no queue 'stampede3' in vhost '/'\")"
      )
    return MagicMock()

  original = MagicMock()
  original.connection = connection
  original.queue_declare.side_effect = _passive_missing

  out = declare_durable_quorum_queue(original, "stampede3")
  assert out is created
  created.queue_declare.assert_called_once_with(
    queue="stampede3",
    durable=True,
    arguments={"x-queue-type": "quorum"},
  )


def test_declare_create_path_x_queue_type_mismatch_passive_attaches():
  from hpcperfstats.lib.rmq_quorum_queue import declare_durable_quorum_queue

  attached = MagicMock()
  create_ch = MagicMock()
  connection = MagicMock()
  connection.channel.side_effect = [create_ch, attached]

  class _NotFound(Exception):
    reply_code = 404

  class _TypeMismatch(Exception):
    reply_code = 406

  original = MagicMock()
  original.connection = connection

  def _passive_missing(**_kwargs):
    raise _NotFound("NOT_FOUND - no queue 'stampede3'")

  original.queue_declare.side_effect = _passive_missing

  def _quorum_mismatch(**kwargs):
    if kwargs.get("arguments", {}).get("x-queue-type") == "quorum":
      raise _TypeMismatch(
        "(406, \"PRECONDITION_FAILED - inequivalent arg 'x-queue-type' "
        "for queue 'stampede3' in vhost '/': received 'quorum' but "
        "current is 'classic'\")"
      )
    return MagicMock()

  create_ch.queue_declare.side_effect = _quorum_mismatch
  create_ch.connection = connection

  out = declare_durable_quorum_queue(original, "stampede3")
  assert out is attached
  attached.queue_declare.assert_called_with(
    queue="stampede3",
    durable=True,
    passive=True,
  )


def test_declare_unrelated_precondition_still_fails_closed():
  from hpcperfstats.lib.rmq_quorum_queue import (
    QuorumQueuePreconditionError,
    declare_durable_quorum_queue,
  )

  class _NotFound(Exception):
    reply_code = 404

  class _DurableMismatch(Exception):
    reply_code = 406

  create_ch = MagicMock()
  connection = MagicMock()
  connection.channel.return_value = create_ch

  original = MagicMock()
  original.connection = connection
  original.queue_declare.side_effect = _NotFound("NOT_FOUND")
  create_ch.queue_declare.side_effect = _DurableMismatch(
    "(406, \"PRECONDITION_FAILED - inequivalent arg 'durable' "
    "for queue 'stampede3'\")"
  )

  with pytest.raises(QuorumQueuePreconditionError) as ei:
    declare_durable_quorum_queue(original, "stampede3")
  assert (
    "inequivalent arg" in str(ei.value).lower()
    or "durable" in str(ei.value).lower()
  )


def test_drain_declares_quorum_queue(monkeypatch):
  from unittest.mock import MagicMock, patch

  channel = MagicMock()
  connection = MagicMock()
  connection.is_closed = False
  connection.channel.return_value = channel
  channel.basic_get.return_value = (None, None, None)

  with (
    patch(
      "hpcperfstats.listend_drain.pika.BlockingConnection",
      return_value=connection,
    ),
    patch(
      "hpcperfstats.listend_drain.cfg.get_rmq_queue",
      return_value="test-q",
    ),
    patch(
      "hpcperfstats.listend_drain.cfg.get_rmq_server",
      return_value="localhost",
    ),
    patch(
      "hpcperfstats.listend_drain.append_monitor_payload_to_archive",
    ),
  ):
    from hpcperfstats.listend_drain import drain_queue_to_archive

    assert drain_queue_to_archive() == 0
  channel.queue_declare.assert_called_with(
    queue="test-q",
    durable=True,
    passive=True,
  )


def test_every_amqp_connection_error_uses_exponential_backoff():
  from pika.exceptions import AMQPConnectionError, ConnectionClosedByBroker

  from hpcperfstats.lib.rmq_quorum_queue import (
    should_use_amqp_exponential_reconnect_backoff as grows,
  )

  assert grows(AMQPConnectionError("Connection refused"))
  assert grows(ConnectionClosedByBroker(320, "CONNECTION_FORCED"))
  assert not grows(OSError("disk full"))

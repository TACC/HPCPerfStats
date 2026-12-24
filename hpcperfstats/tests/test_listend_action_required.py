"""listend ACTION_REQUIRED tags and error_type on existing error lines."""

from __future__ import annotations

import errno

import pytest

import hpcperfstats.listend as listend
from hpcperfstats.lib.rmq_quorum_queue import QuorumQueuePreconditionError

TAG = "ACTION_REQUIRED kind="


@pytest.fixture
def lines(monkeypatch):
  out = []
  monkeypatch.setattr(listend, "log_print", lambda m, **_k: out.append(m))
  monkeypatch.setattr(listend, "ARCHIVE_HOLD_RETRY_S", 0.01)
  monkeypatch.setattr(listend, "_archive_hold_count", 0)
  monkeypatch.setattr(listend, "_archive_hold_since", None)
  monkeypatch.setattr(listend, "_archive_hold_log", listend.LogThrottle(60.0))
  monkeypatch.setattr(listend, "_amqp_sessions", [])
  listend._amqp_tls.held = []
  yield out
  listend._amqp_tls.held = []


class _Frame:
  delivery_tag = 7
  redelivered = False


class _Channel:
  def __init__(self):
    self.nacked = []

  def basic_ack(self, delivery_tag=None):
    raise AssertionError("acked after a failed append")

  def basic_nack(self, delivery_tag=None, requeue=False):
    self.nacked.append(delivery_tag)


def _sync_append_failure(monkeypatch, lines, exc, text="Error processing"):
  def boom(_payload):
    raise exc

  monkeypatch.setattr(listend, "_archive_pool_started", False)
  monkeypatch.setattr(listend, "append_monitor_payload_to_archive", boom)
  monkeypatch.setattr(
    listend, "_is_amqp_channel_or_connection_dead", lambda *_a: False
  )
  channel = _Channel()
  channel.stop_consuming = lambda: None
  listend.on_message(
    channel, _Frame(), None, b"1710000001.0 1 h.example.com x\n"
  )
  return [m for m in lines if text in m]


@pytest.mark.parametrize(
  "code", [errno.ENOSPC, errno.EDQUOT, errno.EACCES, errno.EPERM, errno.EROFS]
)
def test_archive_errno_an_operator_must_fix_is_tagged(monkeypatch, lines, code):
  """An operator errno holds the delivery (no nack) on a tagged line."""
  exc = OSError(code, "nope")
  (line,) = _sync_append_failure(
    monkeypatch, lines, exc, "listend archive hold:"
  )
  assert line.startswith(f"{TAG}archive_write_failed listend archive hold:")
  assert line.endswith(f"error_type={type(exc).__name__} suppressed_n=0")
  assert listend._archive_hold_active()


@pytest.mark.parametrize(
  "exc", [OSError(errno.EAGAIN, "busy"), ValueError("bad payload")]
)
def test_transient_archive_error_keeps_the_untagged_line(
  monkeypatch, lines, exc
):
  (line,) = _sync_append_failure(monkeypatch, lines, exc)
  assert line.startswith("Error processing message; leaving on server: ")
  assert f"error_type={type(exc).__name__}" in line


def test_archive_worker_transient_failure_is_not_tagged(monkeypatch, lines):
  def boom(_payload):
    raise OSError(errno.EIO, "Input/output error")

  monkeypatch.setattr(listend, "append_monitor_payload_to_archive", boom)
  monkeypatch.setattr(listend, "_threadsafe_basic_nack", lambda *_a, **_k: None)
  session = listend._AmqpConsumeSession(0)
  session.bind(object(), object())
  listend._archive_and_submit_then_ack(
    7,
    b"1710000001.0 1 h.example.com x\n",
    session=session,
    ack_generation=session.generation,
  )
  hits = [m for m in lines if "Error processing message" in m]
  assert hits == [
    "Error processing message; leaving on server: [Errno 5] Input/output"
    " error error_type=OSError"
  ]


def test_archive_worker_hold_is_tagged(monkeypatch, lines):
  calls = []

  def full_once(_payload):
    calls.append(1)
    if len(calls) == 1:
      raise OSError(errno.ENOSPC, "No space left on device")
    return listend.ArchiveAppendResult("h", "/x", 0, 0)

  monkeypatch.setattr(listend, "append_monitor_payload_to_archive", full_once)
  monkeypatch.setattr(listend, "_threadsafe_basic_ack", lambda *_a, **_k: None)
  session = listend._AmqpConsumeSession(0)
  session.bind(object(), object())
  listend._archive_and_submit_then_ack(
    7,
    b"1710000001.0 1 h.example.com x\n",
    session=session,
    ack_generation=session.generation,
  )
  assert [m for m in lines if TAG in m] == [
    f"{TAG}archive_write_failed listend archive hold: consume stopped until"
    " the archive write succeeds: [Errno 28] No space left on device"
    " error_type=OSError suppressed_n=0"
  ]
  assert not listend._archive_hold_active()


@pytest.mark.parametrize(
  ("exc", "tagged"),
  [
    (QuorumQueuePreconditionError("406 inequivalent arg"), True),
    (type("E", (Exception,), {"reply_code": 404})("NOT_FOUND"), True),
    (Exception("Connection refused"), False),
  ],
)
def test_queue_declare_rejection_is_tagged(lines, exc, tagged, monkeypatch):
  monkeypatch.setattr(
    listend, "_amqp_connect_error_log", listend.LogThrottle(30.0)
  )
  assert listend._log_amqp_outer_loop_error(exc) == "connection"
  (line,) = lines
  assert line.startswith(f"{TAG}queue_declare_rejected ") is tagged
  assert "Error establishing RabbitMQ connection: " in line
  assert line.endswith(f"error_type={type(exc).__name__} suppressed_n=0")


def test_every_listend_kind_is_used_at_a_call_site():
  src = open(listend.__file__, encoding="utf-8").read()
  for kind in listend.LISTEND_ACTION_REQUIRED_KINDS:
    assert src.count(f'"{kind}"') >= 2, kind


def test_unknown_kind_is_refused():
  with pytest.raises(ValueError):
    listend._error_line("x", OSError(), "made_up")

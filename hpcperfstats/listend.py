"""
RabbitMQ listener daemon. Consumes messages from the configured queue and
appends payloads to per-host files under the archive directory. Single-instance
via file lock.

Attributes:
  DEBUG: ``[DEFAULT] debug`` flag; gates best-effort failure logging.
  IDLE_CHECK_INTERVAL: Seconds between idle-monitor wakeups.
  MESSAGE_WINDOW_SECONDS: Idle-monitor report window and log cadence.
  RECENT_HOST_TTL_SECONDS: Valkey TTL for recent-host, identity and
    rotation keys.
  ArchiveAppendResult: Result of a durable archive append (host + byte range).
  _idle_monitor_stop_event: Set on shutdown; stops the idle monitor and
    consume threads.
  _idle_thread_started: Whether the idle-monitor thread was started.
  _last_idle_report_time: Unix time of the last idle-monitor line.
  _last_message_time: Unix time of the last durable archive append.
  _message_timestamps: In-window unix timestamps for the 10-minute
    idle-monitor consume count.
  _db_backpressure_pause: Set when ``on_message`` stops consume for live-DB
    queue backpressure.
  _amqp_reconnect_requested: Process-global (N=1) request for a full
    BlockingConnection rebuild by the outer reconnect loop.
  _amqp_connection_generation: Consume-session id; stale ack/nack callbacks
    no-op after ``set_amqp_connection`` so leftover tags cannot 406.
  _amqp_connection: Current BlockingConnection for threadsafe ack/nack.
  _amqp_channel: Current consume channel (ack/nack via connection callbacks).
  _archive_queues: Host-affine threading.Queue list for archive workers.
  _archive_threads: Daemon archive Thread list.
  _archive_pool_stop: Event to stop archive workers.
  _archive_pool_started: Whether the archive thread pool is running.
  _archive_pool_n: Number of archive worker threads.
  _archive_pool_lock: Guard for start/stop of the archive pool.
  _recent_host_queue: Bounded queue feeding the Valkey writer thread.
  _recent_host_pending: Newest message unix second per host whose
    ``recent_host`` item is on ``_recent_host_queue``; at most one item per
    host is queued.
  _recent_host_pending_lock: Guard for ``_recent_host_pending``.
  _recent_host_valkey_client: Lazily created Valkey client, or None.
  _recent_host_worker_stop_event: Set on shutdown to stop the Valkey writer.
  _recent_host_worker_thread_started: Whether the Valkey writer was started.
  _timestamps_lock: Guard for ``_message_timestamps`` and ``_unlink_events``.
  _unlink_events: In-window ``(unix time, closed bytes)`` per ``$`` unlink.
  _MIN_PLAUSIBLE_UNIX_SECONDS: Lowest unix seconds accepted as a stats
    timestamp (schema host line ``1 <fqdn>`` is below this).
  _DIGIT_EPOCH_NAME_MAX_ATTEMPTS: Max digit names to probe when finding a
    free epoch filename during ``$`` rotate.
  _sticky_archive_tls: Per-archive-thread kept ``current`` fd and flock sidecar.
  _digit_epoch_link_cache: host_dir -> (digit epoch path, inode) for ``$`` rotate.
  _digit_epoch_link_cache_lock: Guard for the digit-link cache.
  _DUP_GUARD_SLOTS: Header keys per generation dict in the per-host
    duplicate-sample guard.
  _DUP_GUARD_MAX_HOSTS: Host guards kept before the oldest is dropped.
  _dup_guard_by_host: host_dir -> ``[current, previous]`` dicts of header
    key -> appended span; written only by the host's affine archive thread.
  _SCHEMA_PREFIX_MAX_BYTES: Most bytes read from the head of ``current`` to
    find its schema lines when no live ``$`` is cached.
  _segment_state_by_host: host_dir -> ``[name day, live schema]``: the local
    day of the ``current`` segment's digit name (``None`` when it has no digit
    name) and the schema prefix of the host's last live ``$`` (``b""`` until
    one arrives); written only by the host's affine archive thread.
  _LISTEND_DUP_STAT_KEYS: Ordered counter names of the ``listend
    dup_samples`` summary line.
  _listend_dup_stats: Window counters for skipped duplicates and the
    archive-then-requeue paths (stale acks, nacks).
  _listend_dup_hosts: Hosts with a skipped duplicate in the window.
  _listend_dup_stats_lock: Guard for the two dup-summary structures.
  _ARCHIVE_REORDER_HOLD_SECONDS: Per-host reorder hold when N>1 consumers.
  _AMQP_CONSUME_STAGGER_SECONDS: Delay before first consume per consumer index.
  _AmqpConsumeSession: Per-consumer connection, generation, and reconnect flag.
  _ArchiveWorkItem: Archive queue item with originating connection and peek.
  _amqp_tls: Thread-local consume session for ``on_message``.
  _amqp_consumer_count: Competing AMQP consumer threads (default 1 in tests).
  _amqp_applied_prefetch: Last per-consumer ``basic_qos`` prefetch.
  _amqp_consumer_threads: Live AMQP consume Thread list.
  _amqp_sessions: ``_AmqpConsumeSession`` list matching consume threads.
  _archive_inflight: Items popped from archive queues not yet acked.
  _archive_inflight_lock: Guard for ``_archive_inflight``.
  LISTEND_LAST_EXIT: listend last-exit record
    (``{archive_dir}/.listend_last_exit.json``) and its exit reasons.
  LISTEND_THREAD_ROLES: Thread role families that log ``listend
    thread_start role=`` once per process (``daemon_telemetry.role_family``
    maps ``archive-3`` to ``archive-N``); ``listend-db-N`` and
    ``ingest-write-pool`` start only when live DB ingest is on.
  BOOT_READY_WAIT_S: Longest wait, counted from ``broker_ready``, for
    every consumer to start consuming before ``boot_ready`` logs anyway;
    above the 541 reconnect backoff cap and below the deploy smoke's boot
    stall limit.
  BROKER_PROBE_INTERVAL_S: Sleep between boot broker probes.
  BROKER_WAIT_LOG_INTERVAL_S: Gap between the first two ``listend
    broker_wait`` lines of a wait; each later gap doubles.
  BROKER_WAIT_LOG_MAX_INTERVAL_S: Cap of the doubling ``broker_wait`` gap.
  AMQP_RECONNECT_LOG_INTERVAL_S: At most one ``Starting Connection``, one
    ``Error establishing RabbitMQ connection`` and one 541 consume-setup
    line, one startup queue-depth line, and after each consumer's first
    bind one queue-attach and one ``listend amqp consumer=`` rebind line,
    per this many seconds across all consumers, so a reconnect loop of
    hours stays within the deploy smoke's log volume budget.
  _amqp_connect_error_log: Process-wide ``LogThrottle`` of the connect
    error line.
  _amqp_starting_connection_log: Process-wide ``LogThrottle`` of the
    ``Starting Connection`` line; separate from the error throttle so a
    reconnect attempt never hides the error line that follows it.
  _amqp_consume_setup_log: Process-wide ``LogThrottle`` of the ``AMQP
    quorum consume-setup timeout (541):`` line.
  _amqp_queue_attached_log: Process-wide ``LogThrottle`` of the reconnect
    ``AMQP attached to existing queue`` line.
  _amqp_rebind_log: Process-wide ``LogThrottle`` of the reconnect
    ``listend amqp consumer=`` line.
  _amqp_startup_depth_log: Process-wide ``LogThrottle`` of consumer 0's
    ``Messages waiting to be consumed at startup:`` line.
  _LISTEND_TOTAL_KEYS: Ordered names of the process-lifetime totals on the
    ``listend census`` line (each logs as ``<name>_total``).
  _DUP_EVENT_TOTALS: ``_listend_dup_stats`` key -> lifetime total it also
    adds to.
  _listend_totals: Process-lifetime event totals; never reset.
  _listend_last_mono: Total name -> monotonic time it last rose.
  _archive_done_by_worker: Items each archive thread finished; slot ``i``
    is written only by ``archive-i``.
  _census_progress: Census-thread memory of the last count seen per busy
    family and when it last moved.
  LISTEND_ACTION_REQUIRED_KINDS: ``kind=`` values of the ``ACTION_REQUIRED``
    prefix on listend lines that need an operator.
  ARCHIVE_OPERATOR_ERRNOS: Archive write errnos (disk full, quota,
    permission, read-only) that retries cannot clear.
  action_required_tag: ``ACTION_REQUIRED kind=<kind> `` prefix; raises
    ``ValueError`` outside ``LISTEND_ACTION_REQUIRED_KINDS``.
  ARCHIVE_HOLD_RETRY_S: Gap between two tries of a held archive write.
  ERROR_NACK_DELAY_S: Time a delivery that failed for any other reason
    stays unacked before its nack; the broker has no delivery limit, so
    this paces a message that always fails.
  _archive_hold_lock: Guard for the archive hold count and start time.
  _archive_hold_count: Deliveries held unacked on an archive write error
    only an operator clears; consume stays stopped while it is above 0.
  _archive_hold_since: Monotonic start of the current hold, or None.
  _archive_hold_log: Process-wide ``LogThrottle`` of the ``listend archive
    hold:`` stop line and its ``waiting`` line.
  _archive_hold_released_log: Process-wide ``LogThrottle`` of the
    ``listend archive hold released`` line.
  SPACE_CHECK_INTERVAL_S: Shortest gap between two free-space readings of
    the archive filesystem (shared by every consumer).
  _space_check_lock: Guard for the space pause state.
  _space_next_check: Monotonic time of the next free-space reading.
  _space_pause_since: Monotonic start of the current space pause, or None.
  _space_pause_log: Process-wide ``LogThrottle`` of the ``listend space
    pause:`` line.
  _space_pause_released_log: Process-wide ``LogThrottle`` of the ``listend
    space pause released`` line.
  SPOOL_MARK: Start of the monitor's trailing spool report line, with the
    newline before it.
  SPOOL_MARK_SCAN_BYTES: Tail of a body searched for ``SPOOL_MARK`` (above
    the monitor's ``SPOOL_HEADROOM_MARK_MAX``).
  SPOOL_HOST_SEEN_S: The census counts a host's spool report only when the
    host sent this recently before now, or before the consume pause began.
  _spool_by_host: Host -> newest ``_SpoolReport``; each key is written only
    by the host's affine archive thread.
  INGEST_POLICY_NAME: Broker policy listend keeps on the ingest queue.
  INGEST_POLICY_DEFINITION: That policy's definition: no quorum delivery
    limit, so the broker never drops a message it redelivers.
  RMQ_MANAGEMENT_TIMEOUT_S: Timeout of one management HTTP request.
  BROKER_POLICY_CHECK_INTERVAL_S: Shortest gap between two delivery-limit
    policy checks (consumer 0 binds again on every reconnect).
  _broker_policy_next_check: Monotonic time before which consumer 0 skips
    the policy check.
  _broker_policy_state: ``ok`` / ``missing`` from the last policy check,
    ``-`` before one (census ``broker_policy=``).
"""

from __future__ import annotations

import contextlib
import errno
import functools
import heapq
import itertools
import json
import os
import queue
import re
import signal
import sys
import time
import urllib.error
import urllib.request
from base64 import b64encode
from collections import deque
from collections.abc import Callable
from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock
from threading import Event, Lock, Thread, current_thread, local, main_thread
from typing import Any, NamedTuple
from urllib.parse import quote

import pika
import valkey
from pika.exceptions import (
  AMQPChannelError,
  ChannelWrongStateError,
  ConnectionWrongStateError,
  StreamLostError,
)

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.dbload.lib import (
  archive_space_budget,
  archive_space_forecast,
)
from hpcperfstats.dbload.lib.daemon_last_exit import (
  LastExitRecorder,
  LastExitSidecar,
  format_previous_exit_tokens,
)
from hpcperfstats.dbload.lib.daemon_telemetry import (
  LISTEND_SCRIPT,
  LogThrottle,
  census_clock_tokens,
  make_action_required_tag,
  set_thread_role,
)
from hpcperfstats.dbload.lib.file_locking import (
  POLL_INTERVAL_SECONDS,
  READ_WAIT_TIMEOUT_SECONDS,
  _lock_path,
  _maybe_reset_stale_lock_file,
  _refresh_lock_sidecar_mtime,
  _try_open_write_lock_fd,
  file_read_lock_wait,
  file_write_lock,
)
from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.shutdown_utils import send_sigchld_to_parent
from hpcperfstats.dbload.lib.sync_timedb_negative_states import is_space_error
from hpcperfstats.lib.ingest_rotation import push_rotation_record
from hpcperfstats.lib.monitor_identity import (
  parse_monitor_identity_from_dollar_message,
  set_monitor_identity,
)
from hpcperfstats.lib.rmq_quorum_queue import (
  AMQP_RECONNECT_BACKOFF_INITIAL_SECONDS,
  AMQP_RECONNECT_STABLE_CONSUME_SECONDS,
  QuorumQueuePreconditionError,
  declare_durable_quorum_queue,
  is_amqp_not_found_error,
  is_amqp_peer_reset_reconnect_error,
  is_quorum_consume_setup_error,
  listend_amqp_connection_parameters,
  next_amqp_reconnect_backoff_seconds,
  should_use_amqp_exponential_reconnect_backoff,
)

DEBUG = cfg.get_debug()

MESSAGE_WINDOW_SECONDS = 600  # 10 minutes
IDLE_CHECK_INTERVAL = 60  # seconds
RECENT_HOST_TTL_SECONDS = 7 * 24 * 60 * 60  # 1 week
# Monitor schema dumps start with ``$`` then ``1 <fqdn>``; that ``1`` is not
# a sample unix second. Real host_data timestamps are post-2001.
_MIN_PLAUSIBLE_UNIX_SECONDS = 1_000_000_000
_DIGIT_EPOCH_NAME_MAX_ATTEMPTS = 10_000
_sticky_archive_tls = local()
_digit_epoch_link_cache: dict[str, tuple[str, int]] = {}
_digit_epoch_link_cache_lock = Lock()
# A key is one appended message (from its first new header). Two
# generations keep the last 1x-2x this many messages per host: at one
# message a minute, 4-8 h of history (broker redelivery lands within
# minutes). Worst case about 52 KiB per host (about 200 MiB at 4000 hosts).
_DUP_GUARD_SLOTS = 256
_DUP_GUARD_MAX_HOSTS = 16_384
_dup_guard_by_host: dict[str, list] = {}
_SCHEMA_PREFIX_MAX_BYTES = 4 << 20
_segment_state_by_host: dict[str, list] = {}
_LISTEND_DUP_STAT_KEYS = (
  "skipped",
  "redelivered",
  "fresh",
  "trimmed_msgs",
  "skipped_bytes",
  "stale_unarchived",
  "stale_acks",
  "error_nacks",
)
_listend_dup_stats: dict[str, int] = dict.fromkeys(_LISTEND_DUP_STAT_KEYS, 0)
_listend_dup_hosts: set[str] = set()
_listend_dup_stats_lock = Lock()
_LISTEND_TOTAL_KEYS = (
  "consumed",
  "archived",
  "acked",
  "nack_error",
  "archive_hold",
  "space_pause",
  "dup_skipped",
  "stale_unarchived",
  "rotate",
  "archive_err",
  "valkey_write",
  "valkey_drop",
  "db_submit",
  "reconnect",
)
_DUP_EVENT_TOTALS = {
  "skipped": "dup_skipped",
  "stale_unarchived": "stale_unarchived",
  "error_nacks": "nack_error",
}
_listend_totals: dict[str, int] = dict.fromkeys(_LISTEND_TOTAL_KEYS, 0)
_listend_last_mono: dict[str, float] = {}
_archive_done_by_worker: list[int] = []
_census_progress: dict[str, tuple[int, float]] = {}
LISTEND_ACTION_REQUIRED_KINDS = (
  "archive_write_failed",
  "queue_declare_rejected",
  "db_pool_start_failed",
  "archive_pool_start_failed",
  "broker_policy_missing",
)
ARCHIVE_OPERATOR_ERRNOS = frozenset(
  {errno.ENOSPC, errno.EDQUOT, errno.EACCES, errno.EPERM, errno.EROFS}
)
action_required_tag = make_action_required_tag(LISTEND_ACTION_REQUIRED_KINDS)
ARCHIVE_HOLD_RETRY_S = 5.0
ERROR_NACK_DELAY_S = 60.0
_archive_hold_lock = Lock()
_archive_hold_count = 0
_archive_hold_since: float | None = None
SPACE_CHECK_INTERVAL_S = 1.0
_space_check_lock = Lock()
_space_next_check = 0.0
_space_pause_since: float | None = None
SPOOL_MARK = b"\n%spool "
SPOOL_MARK_SCAN_BYTES = 512
SPOOL_HOST_SEEN_S = 3600.0
_spool_by_host: dict[str, _SpoolReport] = {}
INGEST_POLICY_NAME = "hpcperfstats-ingest-no-delivery-limit"
INGEST_POLICY_DEFINITION = {"delivery-limit": -1}
RMQ_MANAGEMENT_TIMEOUT_S = 2.0
_broker_policy_state = "-"
BROKER_POLICY_CHECK_INTERVAL_S = 600.0
_broker_policy_next_check = 0.0


def _error_line(text: str, exc: BaseException, kind: str | None = None) -> str:
  """
  Return ``<text>: <exc> error_type=<class>``, tagged when ``kind`` is set.

  Args:
    text (str): The line's fixed text, which greps and docs match.
    exc (BaseException): The failure being logged.
    kind (str | None): ``LISTEND_ACTION_REQUIRED_KINDS`` entry when an
      operator must act, else ``None``.

  Returns:
    str: The log line.

  Raises:
    ValueError: When ``kind`` is not a listend kind.

  Examples:
    >>> _error_line("Failed", OSError("x"))
    'Failed: x error_type=OSError'
    >>> _error_line("Failed", OSError("x"), "db_pool_start_failed")[:42]
    'ACTION_REQUIRED kind=db_pool_start_failed '
  """
  prefix = action_required_tag(kind) if kind else ""
  return f"{prefix}{text}: {exc} error_type={type(exc).__name__}"


def _archive_error_kind(exc: BaseException) -> str | None:
  """
  Return ``archive_write_failed`` for an archive errno only an operator fixes.

  Args:
    exc (BaseException): Exception from the archive append or ack.

  Returns:
    str | None: The kind, or ``None`` for a transient or non-I/O error.

  Examples:
    >>> import errno
    >>> _archive_error_kind(OSError(errno.ENOSPC, "full"))
    'archive_write_failed'
    >>> _archive_error_kind(OSError(errno.EAGAIN, "busy")) is None
    True
  """
  if isinstance(exc, OSError) and exc.errno in ARCHIVE_OPERATOR_ERRNOS:
    return "archive_write_failed"
  return None


LISTEND_THREAD_ROLES = (
  "amqp-consumer-N",
  "archive-N",
  "listend-db-N",
  "idle-monitor",
  "recent-host-worker",
  "ingest-write-pool",
)
LISTEND_LAST_EXIT = LastExitSidecar(
  daemon="listend",
  log_prefix="listend",
  reasons=("shutdown", "interrupted", "error"),
)


def _listend_exit_code(
  exc: BaseException | None, sigterm_received: bool
) -> tuple[int, str]:
  """
  Map how ``main`` ended to the exit code and last-exit reason.

  Args:
    exc (BaseException | None): Exception leaving ``main``, or None.
    sigterm_received (bool): Whether SIGTERM set the shutdown flag.

  Returns:
    tuple[int, str]: ``(1, "error")`` for an exception other than
      ``SystemExit``, ``(143, "shutdown")`` after SIGTERM, else
      ``(0, "interrupted")`` (KeyboardInterrupt).

  Examples:
    >>> _listend_exit_code(None, True)
    (143, 'shutdown')
    >>> _listend_exit_code(ValueError("x"), True)
    (1, 'error')
    >>> _listend_exit_code(None, False)
    (0, 'interrupted')
  """
  if exc is not None and not isinstance(exc, SystemExit):
    return (1, "error")
  return (143, "shutdown") if sigterm_received else (0, "interrupted")


BOOT_READY_WAIT_S = 90.0
BROKER_PROBE_INTERVAL_S = 1.0
BROKER_WAIT_LOG_INTERVAL_S = 30.0
BROKER_WAIT_LOG_MAX_INTERVAL_S = 600.0
AMQP_RECONNECT_LOG_INTERVAL_S = 600.0


_amqp_connect_error_log = LogThrottle(AMQP_RECONNECT_LOG_INTERVAL_S)
_amqp_starting_connection_log = LogThrottle(AMQP_RECONNECT_LOG_INTERVAL_S)
_amqp_consume_setup_log = LogThrottle(AMQP_RECONNECT_LOG_INTERVAL_S)
_amqp_queue_attached_log = LogThrottle(AMQP_RECONNECT_LOG_INTERVAL_S)
_amqp_rebind_log = LogThrottle(AMQP_RECONNECT_LOG_INTERVAL_S)
_amqp_startup_depth_log = LogThrottle(AMQP_RECONNECT_LOG_INTERVAL_S)
_archive_hold_log = LogThrottle(AMQP_RECONNECT_LOG_INTERVAL_S)
_archive_hold_released_log = LogThrottle(AMQP_RECONNECT_LOG_INTERVAL_S)
_space_pause_log = LogThrottle(AMQP_RECONNECT_LOG_INTERVAL_S)
_space_pause_released_log = LogThrottle(AMQP_RECONNECT_LOG_INTERVAL_S)


def _log_throttled(
  throttle: LogThrottle, message: str | Callable[[], str]
) -> None:
  """
  Log ``message`` with ``suppressed_n=`` when ``throttle`` lets it through.

  Args:
    throttle (LogThrottle): Process-wide throttle of this line.
    message (str | Callable[[], str]): Line text without the
      ``suppressed_n=`` suffix, or a callable that builds it; the callable
      runs only when the line logs, so a suppressed line costs no probe.

  Returns:
    None

  Examples:
    >>> from unittest import mock
    >>> t = LogThrottle(30.0)
    >>> with mock.patch.dict(_log_throttled.__globals__, log_print=print):
    ...   _log_throttled(t, "Starting Connection")
    ...   _log_throttled(t, "Starting Connection")
    Starting Connection suppressed_n=0
  """
  held = throttle.take()
  if held is not None:
    text = message() if callable(message) else message
    log_print(f"{text} suppressed_n={held}")


def _amqp_broker_probe() -> BaseException | None:
  """
  Open and close one AMQP connection to the configured broker.

  Each attempt is bounded by pika's connect timeouts.

  Returns:
    BaseException | None: None when the broker accepted the connection,
    else the exception the attempt raised.

  Examples:
    >>> _amqp_broker_probe() is None  # doctest: +SKIP
    True
  """
  try:
    pika.BlockingConnection(
      listend_amqp_connection_parameters(cfg.get_rmq_server())
    ).close()
  except Exception as exc:
    return exc
  return None


def _wait_for_amqp_broker() -> bool:
  """
  Probe the broker until it accepts a connection or shutdown starts.

  listend has nothing to do without the broker, so the wait has no
  wall-clock deadline and reports progress. While refused it logs
  ``listend broker_wait`` on the first refusal, then after
  ``BROKER_WAIT_LOG_INTERVAL_S``, with the gap doubling after each line up
  to ``BROKER_WAIT_LOG_MAX_INTERVAL_S`` so an outage of hours stays a few
  lines per hour (``suppressed_n=`` counts the attempts not logged). On
  accept it logs one ``listend broker_ready`` line at once; each wait
  starts again at the short gap. SIGTERM ends the wait within one probe.

  Returns:
    bool: True when the broker accepted, False when shutdown began first.

  Examples:
    >>> _wait_for_amqp_broker()  # doctest: +SKIP
    True
  """
  started = time.monotonic()
  throttle = LogThrottle(BROKER_WAIT_LOG_INTERVAL_S)
  attempts = 0
  while True:
    attempts += 1
    exc = _amqp_broker_probe()
    waited = f"waited_s={time.monotonic() - started:.1f} attempts={attempts}"
    if exc is None:
      log_print(f"listend broker_ready {waited}", flush=True)
      return True
    held = throttle.take()
    if held is not None:
      log_print(
        f"listend broker_wait {waited} suppressed_n={held}"
        f" error_type={type(exc).__name__}"
        f" error={_format_amqp_consume_error(exc)[:200]}",
        flush=True,
      )
      if attempts > 1:
        throttle.interval_s = min(
          2 * throttle.interval_s, BROKER_WAIT_LOG_MAX_INTERVAL_S
        )
    if _idle_monitor_stop_event.wait(BROKER_PROBE_INTERVAL_S):
      return False


def _valkey_boot_probe() -> str:
  """
  Ping Valkey once on a short-lived client with 2 s timeouts.

  The recent-host writer's cached client has no socket timeout, so the
  probe uses its own client and cannot block ``main``'s wait loop.

  Returns:
    str: ``ok`` when the ping succeeds, else ``err``.

  Examples:
    >>> _valkey_boot_probe() in ("ok", "err")  # doctest: +SKIP
    True
  """
  try:
    client = valkey.from_url(
      cfg.get_valkey_location(), socket_timeout=2, socket_connect_timeout=2
    )
    try:
      client.ping()
    finally:
      client.close()
  except Exception:
    return "err"
  return "ok"


def _codon_parse_status() -> str:
  """
  Return the Codon ingest-parse status the live DB parse threads run under.

  Reads the ``status=`` word of the bridge's
  ``format_codon_parse_startup_line``, the same source as sync_timedb's
  ``codon_parse status=`` startup line.

  Returns:
    str: ``enabled`` or ``disabled``, or ``error`` when the bridge raised.

  Examples:
    >>> _codon_parse_status() in ("enabled", "disabled", "error")
    True
  """
  try:
    from hpcperfstats.dbload.lib.sync_timedb_codon_bridge import (
      format_codon_parse_startup_line,
    )

    return format_codon_parse_startup_line().split()[1].partition("=")[2]
  except Exception:
    return "error"


def _format_listend_boot_ready_line(
  last_exit: LastExitRecorder, consuming: int, consumers: int
) -> str:
  """
  Build the once-per-process ``listend boot_ready`` line.

  Args:
    last_exit (LastExitRecorder): This process's last-exit recorder; gives
      ``process_id`` and the graded previous exit.
    consuming (int): Consumers that have started consuming.
    consumers (int): Configured AMQP consumer threads.

  Returns:
    str: The full log message (tokens are ``key=value`` with no spaces).

  Examples:
    >>> line = _format_listend_boot_ready_line(
    ...   LastExitRecorder("/a", LISTEND_LAST_EXIT), 1, 2
    ... )  # doctest: +SKIP
    >>> line.split()[:2]  # doctest: +SKIP
    ['listend', 'boot_ready']
  """
  from hpcperfstats.dbload.lib.daemon_telemetry import runtime_identity_tokens

  db_pool = _live_db_ingest_pool_active()
  return (
    f"listend boot_ready pid={os.getpid()} "
    f"process_id={last_exit.process_id or '-'} "
    f"{runtime_identity_tokens()} "
    f"queue={cfg.get_rmq_queue()} consumers={consumers} "
    f"consuming={consuming}/{consumers} "
    f"prefetch={_listend_qos_prefetch_count()} "
    f"archive_threads={_archive_pool_n} "
    f"db_ingest={'off' if db_pool is None else 'on'} "
    f"db_workers={0 if db_pool is None else db_pool.pool_processes} "
    f"{'' if db_pool is None else f'codon_parse={_codon_parse_status()} '}"
    f"backpressure={cfg.get_listend_db_ingest_backpressure()} "
    f"valkey={_valkey_boot_probe()} "
    f"{format_previous_exit_tokens(last_exit.previous)}"
  )


class ArchiveAppendResult(NamedTuple):
  """Durable archive append outcome for ack and path+range DB enqueue.

  Attributes:
    host: FQDN host token from the monitor payload.
    path: Absolute path of the ``current`` file written.
    offset: Byte offset of this payload in ``path`` (0 for ``$`` rewrite).
    length: Byte length written (0 when every sample was a duplicate).
    dup_samples: Duplicate samples skipped by the archive guard.
  """

  host: str
  path: str
  offset: int
  length: int
  dup_samples: int = 0


class _SpoolReport(NamedTuple):
  """
  One node's spool state from the ``%spool`` line of its newest message.

  Attributes:
    received_at: Unix time of the host's last message.
    sent_at: Node unix time of the report, or None without a report.
    left_s: Seconds of samples the node's spool could still take then.
    warmup: The node's rate window was not full yet.
    fallback: The node keeps unsent samples in memory (spool unusable).
    dropped: Samples the node has dropped since its daemon started.
  """

  received_at: float
  sent_at: float | None = None
  left_s: int = 0
  warmup: bool = False
  fallback: bool = False
  dropped: int = 0


class _AmqpConsumeSession:
  """Per-AMQP-consumer BlockingConnection state for ack and reconnect.

  Attributes:
    index: Consumer index (0..N-1).
    connection: Current pika BlockingConnection, or None.
    channel: Current consume channel, or None.
    generation: Bumped on each bind so stale acks no-op.
    reconnect_requested: True when this consumer should rebuild.
    io_thread_ident: ``ident`` of the consume I/O thread, or None.
    attach_monotonic: When the current consume session started, or None.
    reconnect_backoff_s: This consumer's outer-loop reconnect sleep after
      a 541 or connection failure; reset after a stable consume.
    pause_stop_requested: True when an archive hold asked this consumer
      to stop consuming; the stop is then a pause, not a reconnect.
  """

  def __init__(self, index: int) -> None:
    """
    Store a new unconnected consume session.

    Args:
      index (int): Consumer index (0..N-1).

    Returns:
      None

    Examples:
      >>> _AmqpConsumeSession(0).index
      0
    """
    self.index = int(index)
    self.connection: Any = None
    self.channel: Any = None
    self.generation = 0
    self.reconnect_requested = False
    self.io_thread_ident: int | None = None
    self.attach_monotonic: float | None = None
    self.reconnect_backoff_s = AMQP_RECONNECT_BACKOFF_INITIAL_SECONDS
    self.pause_stop_requested = False

  def bind(self, connection: Any, channel: Any) -> None:
    """
    Attach a live connection/channel and bump the generation.

    Args:
      connection (Any): Pika ``BlockingConnection``, or ``None`` to clear.
      channel (Any): Consume channel, or ``None`` to clear.

    Returns:
      None

    Examples:
      >>> s = _AmqpConsumeSession(1)
      >>> s.bind(None, None)
      >>> s.generation
      1
    """
    self.connection = connection
    self.channel = channel
    self.generation += 1
    self.reconnect_requested = False


class _ArchiveWorkItem(NamedTuple):
  """Host-affine archive queue item with originating AMQP session.

  Attributes:
    delivery_tag: AMQP delivery tag (channel-scoped).
    message: Raw AMQP body bytes (or ``str`` in tests).
    host: Host token for affine index and reorder.
    unix_second: Peeked sample unix second, or None.
    is_dollar: True when the payload starts with ``$`` after whitespace.
    session: Originating ``_AmqpConsumeSession``, or None (global ack).
    recv_monotonic: ``time.monotonic()`` when queued.
    ack_generation: Session generation at enqueue. ``0`` skips that check.
    redelivered: AMQP ``redelivered`` flag of the delivery.
  """

  delivery_tag: Any
  message: Any
  host: str
  unix_second: int | None
  is_dollar: bool
  session: Any
  recv_monotonic: float
  ack_generation: int = 0
  redelivered: bool = False


_message_timestamps = deque()
_unlink_events: deque[tuple[float, int]] = deque()
_timestamps_lock = Lock()
_last_message_time = None
_last_idle_report_time = None
_idle_thread_started = False
_idle_monitor_stop_event = Event()
_recent_host_worker_thread_started = False
_recent_host_worker_stop_event = Event()
_recent_host_queue = queue.Queue(maxsize=100000)
_recent_host_pending: dict[str, int] = {}
_recent_host_pending_lock = Lock()


class _RotationRecord(NamedTuple):
  """
  One closed ``$`` segment queued for the ``ingest_rotation:v1`` record.

  The writer thread tails ``closed_path`` for ``closed_last_sample_at``, so
  the archive thread does no extra file I/O.

  Attributes:
    fqdn: Host FQDN.
    closed_path: Digit-epoch path of the closed segment.
    rotated_at: listend wall-clock seconds when the ``$`` arrived.
    closed_epoch: Closed segment's digit-epoch name as int.
    closed_bytes: Size of the closed segment at unlink.
    new_epoch: Digit-epoch name of the new ``current``.
  """

  fqdn: str
  closed_path: str
  rotated_at: int
  closed_epoch: int | None
  closed_bytes: int
  new_epoch: int


_recent_host_valkey_client = None
_db_backpressure_pause = False
_amqp_reconnect_requested = False
_amqp_connection: Any = None
_amqp_channel: Any = None
_amqp_connection_generation = 0
_archive_queues: list = []
_archive_threads: list = []
_archive_pool_stop = Event()
_archive_pool_started = False
_archive_pool_n = 0
_archive_pool_lock = Lock()
_ARCHIVE_REORDER_HOLD_SECONDS = 1.0
_AMQP_CONSUME_STAGGER_SECONDS = 0.5
_amqp_tls = local()
_amqp_consumer_count = 1
_amqp_applied_prefetch = 0
_amqp_consumer_threads: list = []
_amqp_sessions: list = []
_archive_inflight = 0
_archive_inflight_lock = Lock()


def _parse_plausible_unix_seconds(token: str) -> int | None:
  """Return truncated unix seconds when ``token`` is a plausible sample time.

  Schema host lines (``1 <fqdn>``) and other small integers are not sample
  timestamps. Accept only values at or above
  ``_MIN_PLAUSIBLE_UNIX_SECONDS``.

  Args:
    token (str): Leading field from a digit-starting stats line.

  Returns:
    int | None: Truncated unix seconds, or ``None`` when not plausible.

  Examples:
    >>> _parse_plausible_unix_seconds("1786487860.470903")
    1786487860
    >>> _parse_plausible_unix_seconds("1") is None
    True
  """
  try:
    ts = int(float(token))
  except TypeError, ValueError:
    return None
  if ts < _MIN_PLAUSIBLE_UNIX_SECONDS:
    return None
  return ts


def _first_plausible_unix_seconds_from_open_file(fd: Any) -> int | None:
  """Scan an open stats file for the first plausible unix-second token.

  Args:
    fd (Any): Text file object already opened for reading.

  Returns:
    int | None: First plausible timestamp seconds, or ``None`` if none.

  Examples:
    >>> from io import StringIO
    >>> _first_plausible_unix_seconds_from_open_file(
    ...   StringIO("$\\n1 host.example\\n1786487860 1 host.example\\n")
    ... )
    1786487860
  """
  for line in fd:
    if not line:
      continue
    s = line.lstrip()
    if not s or not s[0].isdigit():
      continue
    parsed = _parse_plausible_unix_seconds(s.split(maxsplit=1)[0])
    if parsed is not None:
      return parsed
  return None


def _get_first_timestamp_seconds(
  file_path: str,
  use_lock: bool = True,
) -> int | None:
  """Return first plausible unix timestamp seconds in a stats file.

  Skips ``$`` schema host lines (``1 <fqdn>``). Expects a sample line
  ``"<t> <jid> <host> ..."`` with ``t >= 1e9``.

  Args:
    file_path (str): Path to ``current`` or a closed epoch file.
    use_lock (bool): When True, take a read lock before scanning.

  Returns:
    int | None: First plausible unix seconds, or ``None`` if none / I/O
    error.

  Examples:
    >>> _get_first_timestamp_seconds("/no/such/file", False) is None
    True
  """
  try:
    if use_lock:
      with file_read_lock_wait(file_path), open(file_path) as fd:
        return _first_plausible_unix_seconds_from_open_file(fd)
    with open(file_path) as fd:
      return _first_plausible_unix_seconds_from_open_file(fd)
  except Exception:
    return None


def _remember_digit_epoch_link(host_dir: str, epoch_path: str) -> None:
  """Cache the digit epoch path and inode that currently shares ``current``.

  Args:
    host_dir (str): Per-host archive directory.
    epoch_path (str): Digit-named hardlink of ``current``.

  Returns:
    None

  Examples:
    >>> _remember_digit_epoch_link("/no/host", "/no/epoch")
  """
  try:
    ino = os.stat(epoch_path).st_ino
  except OSError:
    return
  with _digit_epoch_link_cache_lock:
    _digit_epoch_link_cache[host_dir] = (epoch_path, ino)


def _current_is_hardlinked_to_digit_epoch(
  host_dir: str,
  current_path: str,
) -> bool:
  """Return True if ``current_path`` shares an inode with any digit epoch file.

  Any samefile digit name is durable enough to unlink ``current`` as long
  as the new-current link uses a different unused name (never
  ``os.remove`` of that inode). A cached (path, inode) skips ``scandir``
  when it still matches.

  Args:
    host_dir (str): Per-host archive directory.
    current_path (str): Path to the live ``current`` file.

  Returns:
    bool: True when a digit-named sibling is the same inode.

  Examples:
    >>> _current_is_hardlinked_to_digit_epoch("/no/host", "/no/current")
    False
  """
  with _digit_epoch_link_cache_lock:
    cached = _digit_epoch_link_cache.get(host_dir)
  if cached is not None:
    epoch_path, ino = cached
    try:
      cur = os.stat(current_path)
      ep = os.stat(epoch_path)
      if cur.st_ino == ep.st_ino == ino:
        return True
    except OSError:
      pass
    with _digit_epoch_link_cache_lock:
      _digit_epoch_link_cache.pop(host_dir, None)
  try:
    with os.scandir(host_dir) as it:
      for entry in it:
        if not entry.is_file():
          continue
        name = entry.name
        if name.endswith(".lock") or not name.isdigit():
          continue
        try:
          if os.path.samefile(current_path, entry.path):
            _remember_digit_epoch_link(host_dir, entry.path)
            return True
        except OSError:
          continue
  except Exception:
    return False
  return False


def _link_current_to_unique_digit_epoch(
  host_dir: str,
  current_path: str,
  start_ts: int,
  step: int,
) -> int:
  """Hardlink ``current_path`` to an unused digit epoch name.

  Walks ``start_ts, start_ts+step, ...`` until a name is free or already
  samefile with ``current_path``. Never ``os.remove`` a different inode.

  Args:
    host_dir (str): Per-host archive directory.
    current_path (str): Path to the live ``current`` file.
    start_ts (int): First candidate unix-second filename.
    step (int): ``+1`` after creating new current, ``-1`` when ensuring
      a pre-unlink safety link.

  Returns:
    int: Digit epoch seconds used for the hardlink.

  Raises:
    ValueError: ``step`` is 0.
    RuntimeError: No free name within ``_DIGIT_EPOCH_NAME_MAX_ATTEMPTS``.

  Examples:
    >>> _link_current_to_unique_digit_epoch("/x", "/x/current", 1, 0)
    Traceback (most recent call last):
        ...
    ValueError: step must be non-zero
  """
  if step == 0:
    raise ValueError("step must be non-zero")
  ts = int(start_ts)
  for _ in range(_DIGIT_EPOCH_NAME_MAX_ATTEMPTS):
    if ts <= 0:
      break
    link_path = os.path.join(host_dir, str(ts))
    if os.path.exists(link_path):
      try:
        if os.path.samefile(current_path, link_path):
          _remember_digit_epoch_link(host_dir, link_path)
          return ts
      except OSError:
        pass
      ts += step
      continue
    os.link(current_path, link_path)
    _remember_digit_epoch_link(host_dir, link_path)
    return ts
  raise RuntimeError(
    f"Unable to find unused digit epoch name in {host_dir} (start={start_ts} step={step})"
  )


def _ensure_current_hardlinked_to_timestamp(
  host_dir: str,
  current_path: str,
  cutoff_epoch_ts: int,
) -> None:
  """Hardlink ``current`` to a free digit name at or below first sample ts.

  Safety fallback when ``current`` exists but is not yet linked to any
  digit epoch file. If ``str(first_ts)`` is a closed different inode,
  walk downward from ``min(first_ts, cutoff-1)`` instead of raising
  ``Timestamp link path exists but is not hardlinked to current``.

  Args:
    host_dir (str): Per-host archive directory.
    current_path (str): Path to the live ``current`` file.
    cutoff_epoch_ts (int): Rotate-time unix seconds; safety link names
      stay strictly below this when first_ts is at/after cutoff.

  Returns:
    None

  Raises:
    RuntimeError: No plausible timestamp in ``current``, or no free
      digit name in the walk budget.

  Examples:
    >>> _ensure_current_hardlinked_to_timestamp("/x", "/x/current", 1)
    Traceback (most recent call last):
        ...
    RuntimeError: Unable to find timestamp in current file
  """
  # The caller holds the write lock for current_path.
  first_ts_sec = _get_first_timestamp_seconds(current_path, use_lock=False)
  if first_ts_sec is None:
    raise RuntimeError("Unable to find timestamp in current file")

  start_ts = min(int(first_ts_sec), int(cutoff_epoch_ts) - 1)
  if start_ts <= 0:
    raise RuntimeError(f"Unable to find unused digit epoch name in {host_dir}")
  _link_current_to_unique_digit_epoch(host_dir, current_path, start_ts, step=-1)


def _digit_epoch_start_ts_for_new_current(
  current_path: str,
  *,
  fallback_ts: int,
) -> int:
  """Return digit epoch start for a newly written ``current`` file.

  Prefers the first plausible sample unix second in ``current_path``.
  Falls back to ``fallback_ts`` when the ``$`` payload has no sample
  timestamp yet (schema-only rotate).

  Args:
    current_path (str): Path to the live ``current`` file (already written).
    fallback_ts (int): Wall-clock unix seconds when no sample ts is found.

  Returns:
    int: Starting digit epoch seconds (caller steps +1 on name conflict).

  Examples:
    >>> _digit_epoch_start_ts_for_new_current("/no/file", fallback_ts=9)
    9
  """
  first = _get_first_timestamp_seconds(current_path, use_lock=False)
  if first is not None:
    return int(first)
  return int(fallback_ts)


def _get_recent_host_valkey_client() -> Any:
  """
  Get or create the Valkey client used for recent-host timestamps.

  A failed ``from_url`` leaves the cache empty so the next call retries.

  Returns:
    Any: Cached ``valkey.Valkey`` client, or ``None`` when creation failed.

  Examples:
    >>> _get_recent_host_valkey_client()  # doctest: +SKIP
  """
  global _recent_host_valkey_client
  if _recent_host_valkey_client is not None:
    return _recent_host_valkey_client
  try:
    _recent_host_valkey_client = valkey.from_url(
      cfg.get_valkey_location(), decode_responses=True
    )
  except Exception:
    _recent_host_valkey_client = None
  return _recent_host_valkey_client


def _set_recent_host_timestamp(
  valkey_client: Any, host: Any, stamp: int
) -> None:
  """
  Set ``recent_host:<fqdn>`` to ``stamp`` (non-FQDN skipped).

  Args:
    valkey_client (Any): valkey-py client.
    host (Any): Host FQDN string.
    stamp (int): Unix seconds of the host's newest archived message.

  Returns:
    None

  Examples:
    >>> _set_recent_host_timestamp(None, None, 0)
  """
  if not host or "." not in host:
    return
  valkey_client.set(
    f"recent_host:{host}",
    str(stamp),
    ex=RECENT_HOST_TTL_SECONDS,
  )


def _enqueue_recent_host_update(host: Any) -> None:
  """
  Queue a best-effort Valkey host timestamp update, coalesced per host.

  Records the current unix second as the host's newest pending timestamp
  and queues the host only when no item for it is already queued; the
  writer SETs whatever timestamp is newest when it gets to the host. A
  dropped item (``queue.Full``) clears the host's pending entry so the
  next message queues it again.

  Args:
    host (Any): Host FQDN string (must contain ``.``).

  Returns:
    None

  Examples:
    >>> _enqueue_recent_host_update(None)  # doctest: +SKIP
  """
  if not host or "." not in host:
    return
  with _recent_host_pending_lock:
    queued = host in _recent_host_pending
    _recent_host_pending[host] = int(time.time())
  if not queued and not _queue_valkey_item(host, "update", host):
    with _recent_host_pending_lock:
      _recent_host_pending.pop(host, None)


def _queue_valkey_item(item: Any, what: str, fqdn: Any) -> bool:
  """
  Put one item on the Valkey writer queue; a full queue drops and counts it.

  Args:
    item (Any): FQDN ``str``, identity ``dict`` or ``_RotationRecord``.
    what (str): Item kind for the ``DEBUG`` drop line.
    fqdn (Any): Host the item is for, for the ``DEBUG`` drop line.

  Returns:
    bool: True when queued, False when dropped.

  Examples:
    >>> _queue_valkey_item("a.example.com", "update", "a.example.com")
    ... # doctest: +SKIP
  """
  try:
    _recent_host_queue.put_nowait(item)
  except queue.Full:
    _count_listend(valkey_drop=1)
    if DEBUG:
      log_print(f"Recent-host Valkey queue is full; dropping {what} for {fqdn}")
    return False
  return True


def _enqueue_monitor_identity_update(identity: Any) -> None:
  """
  Queue a best-effort Valkey ``monitor_identity:{fqdn}`` SET.

  Identity writes ride the same background worker as ``recent_host`` so
  RabbitMQ ack / archive I/O timing is unchanged. Missing ``$build`` is
  already tolerated by the parser (slug may be null).

  Args:
    identity (Any): Mapping from
      ``parse_monitor_identity_from_dollar_message`` (must include ``fqdn``).

  Returns:
    None

  Examples:
    >>> _enqueue_monitor_identity_update(None)  # doctest: +SKIP
  """
  if not isinstance(identity, dict):
    return
  fqdn = identity.get("fqdn")
  if not fqdn or "." not in str(fqdn):
    return
  _queue_valkey_item(identity, "monitor_identity", fqdn)


def _enqueue_rotation_record(record: _RotationRecord) -> None:
  """
  Queue a best-effort ``ingest_rotation:v1:{fqdn}`` LPUSH for one ``$``.

  Rides the recent-host writer thread like ``monitor_identity``; ack, pause,
  archive and DB-gate behavior do not change. ``queue.Full`` drops it.

  Args:
    record (_RotationRecord): Closed-segment facts from the ``$`` branch.

  Returns:
    None

  Examples:
    >>> _enqueue_rotation_record(
    ...   _RotationRecord("a.example.com", "/no/1", 5, 1, 0, 2)
    ... )  # doctest: +SKIP
  """
  if not record.fqdn or "." not in record.fqdn:
    return
  _queue_valkey_item(record, "rotation", record.fqdn)


def _write_rotation_record(valkey_client: Any, record: _RotationRecord) -> None:
  """
  Tail the closed segment and LPUSH the rotation entry (writer thread).

  ``closed_last_sample_at`` is the closed file's last sample second, or None
  when the tail read fails (file gone after day-close, unreadable tail).

  Args:
    valkey_client (Any): valkey-py client.
    record (_RotationRecord): Queued rotation.

  Returns:
    None

  Examples:
    >>> _write_rotation_record(
    ...   None, _RotationRecord("a.example.com", "/no/1", 5, 1, 0, 2)
    ... )  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    read_stats_file_tail_identity,
  )

  try:
    _host, last = read_stats_file_tail_identity(record.closed_path)
  except Exception:
    last = None
  push_rotation_record(
    valkey_client,
    record.fqdn,
    {
      "rotated_at": int(record.rotated_at),
      "closed_epoch": record.closed_epoch,
      "closed_bytes": int(record.closed_bytes),
      "new_epoch": int(record.new_epoch),
      "closed_last_sample_at": int(last.timestamp()) if last else None,
    },
    ttl_seconds=RECENT_HOST_TTL_SECONDS,
  )


def _recent_host_worker() -> None:
  """
  Background worker that writes recent-host and monitor-identity keys to Valkey.

  Queue items are an FQDN ``str`` (``recent_host`` SET of the host's newest
  pending timestamp, popped from ``_recent_host_pending``), an identity
  ``dict`` (``monitor_identity`` JSON) or a ``_RotationRecord``
  (``ingest_rotation:v1`` LPUSH after a tail read of the closed segment). Valkey-only; no DB writes,
  pause/ack, or archive-gate changes.

  Returns:
    None

  Examples:
    >>> _recent_host_worker()  # doctest: +SKIP
  """
  set_thread_role("recent-host-worker", script_name=LISTEND_SCRIPT)
  while not _recent_host_worker_stop_event.is_set():
    try:
      item = _recent_host_queue.get(timeout=1.0)
    except queue.Empty:
      continue
    if isinstance(item, str):
      with _recent_host_pending_lock:
        stamp = _recent_host_pending.pop(item, None) or int(time.time())

    try:
      valkey_client = _get_recent_host_valkey_client()
      if valkey_client is None:
        _count_listend(valkey_drop=1)
      elif isinstance(item, _RotationRecord):
        _write_rotation_record(valkey_client, item)
      elif isinstance(item, dict):
        set_monitor_identity(
          valkey_client,
          item,
          ttl_seconds=RECENT_HOST_TTL_SECONDS,
        )
      else:
        _set_recent_host_timestamp(valkey_client, item, stamp)
      if valkey_client is not None:
        _count_listend(valkey_write=1)
    except Exception as e:
      _count_listend(valkey_drop=1)
      if DEBUG:
        label = (
          item.fqdn
          if isinstance(item, _RotationRecord)
          else item.get("fqdn")
          if isinstance(item, dict)
          else item
        )
        log_print(
          f"Failed to update recent-host/monitor_identity Valkey for {label}: {e}"
        )
    finally:
      _recent_host_queue.task_done()


def _coerce_monitor_payload(message: Any) -> bytes:
  """Return AMQP/archive bytes for a monitor payload.

  Args:
    message (Any): AMQP body bytes, UTF-8 ``str``, or empty.

  Returns:
    bytes: Payload bytes to append; empty when ``message`` is empty.

  Examples:
    >>> _coerce_monitor_payload("ab")
    b'ab'
    >>> _coerce_monitor_payload(b"ab")
    b'ab'
  """
  if isinstance(message, (bytes, bytearray, memoryview)):
    return bytes(message)
  if isinstance(message, str):
    return message.encode("utf-8")
  if not message:
    return b""
  return bytes(message)


def _monitor_payload_as_text(message: Any) -> str:
  """Decode a monitor payload to UTF-8 text after durable archive.

  Args:
    message (Any): AMQP body bytes or already-decoded ``str``.

  Returns:
    str: UTF-8 text (``errors=replace`` for non-text bytes).

  Examples:
    >>> _monitor_payload_as_text(b"ab")
    'ab'
  """
  if isinstance(message, str):
    return message
  if isinstance(message, (bytes, bytearray, memoryview)):
    return bytes(message).decode("utf-8", errors="replace")
  return str(message)


def _first_sample_header(payload: bytes, is_dollar: bool) -> tuple[int, bytes]:
  """Return the offset and bytes of the payload's first sample header line.

  A sample header is a digit-leading ``<epoch.frac> <jid> <host>`` line.
  For a digit payload it is the first line after leading whitespace (O(1)).
  A ``$`` payload walks its schema lines to the first plausible unix-second
  line, skipping the ``1 <fqdn>`` host line.

  Args:
    payload (bytes): Raw AMQP body.
    is_dollar (bool): True for a ``$`` schema-rotation payload.

  Returns:
    tuple[int, bytes]: ``(offset, line without newline)``, or ``(-1, b"")``
    when the payload has no sample header.

  Examples:
    >>> _first_sample_header(b"\\n1700000000.5 1 h\\ncpu 1\\n", False)
    (1, b'1700000000.5 1 h')
    >>> _first_sample_header(b"$x\\n1 h\\n1700000000.5 1 h\\n", True)[0]
    7
    >>> _first_sample_header(b"foo bar h\\n", False)
    (-1, b'')
  """
  n = len(payload)
  i = 0
  while i < n and payload[i] in b" \t\n\r\v\f":
    i += 1
  while i < n:
    nl = payload.find(b"\n", i)
    end = n if nl < 0 else nl
    if 48 <= payload[i] <= 57:
      line = payload[i:end]
      if not is_dollar:
        return i, line
      token = line.split(None, 1)[0].decode("ascii", "replace")
      if _parse_plausible_unix_seconds(token) is not None:
        return i, line
    if not is_dollar:
      break
    i = end + 1
  return -1, b""


def _sample_header_key(payload: bytes, pos: int) -> int:
  """Return the guard key of the header line starting at ``pos``.

  The key is the process-local hash of the whole header line, so samples
  that share a timestamp but not a jid (shared-node bursts freeze one
  timestamp across per-jid payloads) stay distinct.

  Args:
    payload (bytes): Raw AMQP body.
    pos (int): Offset of a sample header line.

  Returns:
    int: ``hash`` of the header line bytes (without the newline).

  Examples:
    >>> _sample_header_key(b"1700000000.5 1 h\\ncpu 1\\n", 0) == hash(
    ...   b"1700000000.5 1 h"
    ... )
    True
  """
  nl = payload.find(b"\n", pos)
  return hash(payload[pos:] if nl < 0 else payload[pos:nl])


def _spool_mark_offset(payload: bytes) -> int:
  """Return where the trailing ``%spool`` line starts, else ``len(payload)``.

  Only the last line of the body counts: the monitor writes one per body,
  with send-time values, so a resend of the same samples never repeats it.

  Args:
    payload (bytes): Raw AMQP body.

  Returns:
    int: Offset of the ``%`` of the trailing report line, or the body
    length when the body does not end with one.

  Examples:
    >>> _spool_mark_offset(b"cpu 1\\n%spool v=1 t=1\\n")
    6
    >>> _spool_mark_offset(b"cpu 1\\n")
    6
  """
  n = len(payload)
  mark = payload.rfind(SPOOL_MARK, max(0, n - SPOOL_MARK_SCAN_BYTES))
  if mark < 0 or payload.find(b"\n", mark + 1) not in (-1, n - 1):
    return n
  return mark + 1


def _note_spool_headroom(host: str, payload: bytes, now: float) -> None:
  """Record the host's spool report, or that the host sent none.

  Resends and spool drains arrive out of order, so the report with the
  newest node time wins. A missing, unreadable or other-version line keeps
  the last report.

  Args:
    host (str): Hostname token.
    payload (bytes): Raw AMQP body.
    now (float): Unix time the message is handled.

  Returns:
    None

  Examples:
    >>> _note_spool_headroom("doctest", b"x", 1.0)
    >>> _spool_by_host.pop("doctest").sent_at is None
    True
  """
  last = _spool_by_host.get(host) or _SpoolReport(now)
  report = last._replace(received_at=now)
  line = payload[_spool_mark_offset(payload) :]
  if line:
    kv = dict(
      token.split("=", 1)
      for token in line.decode("ascii", "replace").split()
      if "=" in token
    )
    with contextlib.suppress(KeyError, ValueError):
      sent_at = float(kv["t"])
      if kv["v"] == "1" and sent_at >= (last.sent_at or 0.0):
        report = _SpoolReport(
          received_at=now,
          sent_at=sent_at,
          left_s=int(kv["left_s"]),
          warmup=kv["bind"] == "warmup",
          fallback=kv["fallback"] == "1",
          dropped=int(kv["dropped"]),
        )
  _spool_by_host[host] = report


def _smallest_spool(
  now: float,
) -> tuple[list[_SpoolReport], list[_SpoolReport], float | None, str]:
  """Return the spool reports of the hosts still sending, and the smallest.

  A report counts down from its node time, a lower bound of what is left.
  A host silent for ``SPOOL_HOST_SEEN_S`` is down, not filling its spool,
  and is left out; while listend itself has stopped consuming, that age
  counts from the start of the stop.

  Args:
    now (float): Unix time.

  Returns:
    tuple[list[_SpoolReport], list[_SpoolReport], float | None, str]: All
    counted reports, those with a spool line, the smallest time left in
    seconds (None with no report) and its host (``-``).

  Examples:
    >>> _smallest_spool(0.0)[2:]  # doctest: +SKIP
    (None, '-')
  """
  mono = time.monotonic()
  stops = [s for s in (_space_pause_since, _archive_hold_since) if s]
  stopped_s = mono - min(stops) if stops else 0.0
  oldest = now - stopped_s - SPOOL_HOST_SEEN_S
  rows = [
    (host, r)
    for host, r in list(_spool_by_host.items())
    if r.received_at >= oldest
  ]
  known = [(h, r) for h, r in rows if r.sent_at is not None]
  left, host = min(
    ((r.left_s - max(0.0, now - (r.sent_at or now)), h) for h, r in known),
    default=(None, "-"),
  )
  return [r for _h, r in rows], [r for _h, r in known], left, host


def _publish_spool_report(now: float | None = None) -> None:
  """Write the smallest node spool time for sync_timedb's space forecast.

  Args:
    now (float | None): Unix time (tests inject).

  Returns:
    None

  Examples:
    >>> _publish_spool_report(0.0)  # doctest: +SKIP
  """
  now = time.time() if now is None else now
  _rows, _known, left, host = _smallest_spool(now)
  archive_space_forecast.write_sidecar(
    cfg.get_archive_dir_path(),
    archive_space_forecast.LISTEND_SPOOL_SIDECAR,
    {"at": now, "left_min_s": left, "host": host},
  )


def _spool_census_tokens(now: float | None = None) -> str:
  """Return the ``spool_*`` census tokens (``_smallest_spool``).

  Args:
    now (float | None): Unix time (tests inject).

  Returns:
    str: ``spool_left_min_s= spool_left_min_host= spool_unknown_n=
    spool_warmup_n= spool_fallback_n= spool_dropped=`` (``-`` with no
    report).

  Examples:
    >>> _spool_census_tokens(0.0).startswith("spool_left_min_s=")
    True
  """
  rows, known, left, host = _smallest_spool(time.time() if now is None else now)
  return (
    f"spool_left_min_s={'-' if left is None else int(left)}"
    f" spool_left_min_host={host}"
    f" spool_unknown_n={len(rows) - len(known)}"
    f" spool_warmup_n={sum(r.warmup for r in known)}"
    f" spool_fallback_n={sum(r.fallback for r in known)}"
    f" spool_dropped={sum(r.dropped for r in known)}"
  )


def _dup_guard_for_new_host(host_dir: str) -> list:
  """Create and register an empty duplicate guard for one host.

  The guard is ``[current, previous]`` dicts of header key -> appended
  span. ``append_monitor_payload_to_archive`` adds keys to ``current`` and
  turns it into ``previous`` (dropping the older) once it holds
  ``_DUP_GUARD_SLOTS`` keys. Past ``_DUP_GUARD_MAX_HOSTS`` hosts the
  oldest-inserted host is dropped.

  Args:
    host_dir (str): Per-host archive directory (the guard key).

  Returns:
    list: The new ``[{}, {}]`` guard.

  Examples:
    >>> _dup_guard_for_new_host("/tmp/doctest-host")
    [{}, {}]
    >>> del _dup_guard_by_host["/tmp/doctest-host"]
  """
  if len(_dup_guard_by_host) >= _DUP_GUARD_MAX_HOSTS:
    with contextlib.suppress(RuntimeError, StopIteration, KeyError):
      del _dup_guard_by_host[next(iter(_dup_guard_by_host))]
  guard: list = [{}, {}]
  _dup_guard_by_host[host_dir] = guard
  return guard


def _dup_guard_new_bytes_offset(
  payload: bytes, pos: int, guard: list, key: int
) -> int:
  """Return where the not-yet-archived part of ``payload`` starts.

  Starting at the first header, a header already recorded with span ``s``
  means ``payload[pos:pos+s]`` was archived before (a redelivered or
  re-sent message, or a merged re-send that begins with it); continue at
  the next header after that span. The first unseen header ends the walk,
  so the result is a sample boundary. A trailing ``%spool`` line ends the
  body: it holds no sample. A span that does not end on a header keeps the
  bytes (never drops an unproven sample).

  Args:
    payload (bytes): Raw AMQP body.
    pos (int): Offset of the first sample header line.
    guard (list): The host's ``[current, previous]`` dicts.
    key (int): ``_sample_header_key(payload, pos)``.

  Returns:
    int: 0 when nothing is a duplicate, ``len(payload)`` when everything
    is, else the offset of the first new byte (a newline or header).

  Examples:
    >>> body = b"\\n1700000000.5 1 h\\ncpu 1\\n"
    >>> k = _sample_header_key(body, 1)
    >>> _dup_guard_new_bytes_offset(body, 1, [{}, {}], k)
    0
    >>> newer = b"\\n1700000060.5 1 h\\ncpu 2\\n"
    >>> seen = [{}, {k: len(body) - 1}]
    >>> _dup_guard_new_bytes_offset(body + newer, 1, seen, k) == len(body)
    True
  """
  n = _spool_mark_offset(payload)
  start = 0
  current, previous = guard
  while True:
    span = current.get(key) or previous.get(key)
    if not span:
      return start
    end = pos + span
    if end >= n:
      return len(payload)
    nxt = end
    while nxt < n and payload[nxt] in b" \t\n\r\v\f":
      nxt += 1
    if nxt >= n:
      return len(payload)
    if not 48 <= payload[nxt] <= 57:
      return start
    start, pos = end, nxt
    key = _sample_header_key(payload, pos)


def _note_listend_dup_event(host: str = "", **counts: int) -> None:
  """Add to the duplicate/requeue diagnosis counters.

  Called only on rare paths (duplicate found, stale ack, nack), never per
  normal message. ``_emit_listend_dup_summary`` logs and resets the
  counters once per idle-monitor window; the ``_DUP_EVENT_TOTALS`` keys
  also add to the census lifetime totals, which never reset.

  Args:
    host (str): Host to add to the window's duplicate-host set, or empty.
    **counts (int): Amount to add per ``_LISTEND_DUP_STAT_KEYS`` name.

  Returns:
    None

  Examples:
    >>> _note_listend_dup_event(error_nacks=0)
  """
  totals = {
    _DUP_EVENT_TOTALS[k]: n for k, n in counts.items() if k in _DUP_EVENT_TOTALS
  }
  with _listend_dup_stats_lock:
    for name, count in counts.items():
      _listend_dup_stats[name] += count
    if host:
      _listend_dup_hosts.add(host)
  _count_listend(**totals)


def _count_listend(**counts: int) -> None:
  """Add to the census lifetime totals and stamp each total that rose.

  Args:
    **counts (int): Amount to add per ``_LISTEND_TOTAL_KEYS`` name.

  Returns:
    None

  Examples:
    >>> _count_listend(valkey_drop=0)
  """
  now = time.monotonic()
  with _listend_dup_stats_lock:
    for name, count in counts.items():
      if count:
        _listend_totals[name] += count
        _listend_last_mono[name] = now


def _emit_listend_dup_summary() -> None:
  """Log and reset the window's duplicate/requeue counters when non-zero.

  One line per idle-monitor window, for example
  ``listend dup_samples skipped=4 redelivered=4 fresh=0 trimmed_msgs=0
  skipped_bytes=812 hosts=1 stale_unarchived=2 stale_acks=1
  error_nacks=0``.

  Returns:
    None

  Examples:
    >>> _emit_listend_dup_summary()
  """
  with _listend_dup_stats_lock:
    stats = dict(_listend_dup_stats)
    hosts = len(_listend_dup_hosts)
    for k in _listend_dup_stats:
      _listend_dup_stats[k] = 0
    _listend_dup_hosts.clear()
  if not any(stats.values()):
    return
  fields = " ".join(f"{k}={stats[k]}" for k in _LISTEND_DUP_STAT_KEYS[:5])
  tail = " ".join(f"{k}={stats[k]}" for k in _LISTEND_DUP_STAT_KEYS[5:])
  log_print(f"listend dup_samples {fields} hosts={hosts} {tail}")


def _release_sticky_archive_writer(*, unlink_sidecar: bool = True) -> None:
  """Close this thread's kept ``current`` fd and optional flock sidecar.

  Args:
    unlink_sidecar (bool): When True, remove ``{current}.fnctl.lock`` after
      unlock (host switch, ``$`` rotate, worker exit).

  Returns:
    None

  Examples:
    >>> _release_sticky_archive_writer()
  """
  st = getattr(_sticky_archive_tls, "state", None)
  _sticky_archive_tls.state = None
  if not st:
    return
  data_fd = st.get("data_fd")
  lock_fd = st.get("lock_fd")
  lock_path = st.get("lock_path")
  if data_fd is not None:
    with contextlib.suppress(OSError):
      data_fd.close()
  if lock_fd is not None:
    with contextlib.suppress(OSError):
      flock(lock_fd, LOCK_UN)
    with contextlib.suppress(OSError):
      lock_fd.close()
  if unlink_sidecar and lock_path:
    with contextlib.suppress(OSError):
      os.remove(lock_path)


def _sticky_append_sample_bytes(
  host: str,
  host_dir: str,
  current_path: str,
  payload_bytes: bytes,
) -> int:
  """Append sample bytes on a kept O_APPEND fd under a sticky flock sidecar.

  Reuses the per-thread ``current`` fd and ``{current}.fnctl.lock`` fd.
  Takes ``LOCK_EX`` only around the write, then ``LOCK_UN`` so
  ``sync_timedb`` can read ``current``. Does not unlink the sidecar between
  samples. Does not change ``file_write_lock`` (tar callers still unlink).

  Args:
    host (str): Hostname token (affine worker / TLS key).
    host_dir (str): Per-host archive directory.
    current_path (str): Path to the live ``current`` file.
    payload_bytes (bytes): Raw AMQP body to write.

  ``current`` is unbuffered: a write cut short (disk full) is truncated
  back under the lock, so a retried delivery is written once.

  Returns:
    int: Byte offset of this payload in ``current`` before the write.

  Raises:
    OSError: Open or write of ``current`` or the sidecar failed.
    TimeoutError: Exclusive flock was not acquired in time.
    Exception: Unexpected failure while opening the kept fd or sidecar
      (fd is closed, then the original error is re-raised).

  Examples:
    >>> callable(_sticky_append_sample_bytes)
    True
  """
  st = getattr(_sticky_archive_tls, "state", None)
  need_open = (
    st is None
    or st.get("host") != host
    or st.get("current_path") != current_path
  )
  if not need_open and st is not None:
    data_fd = st.get("data_fd")
    lock_fd = st.get("lock_fd")
    lock_path = st.get("lock_path") or _lock_path(current_path)
    if data_fd is None or lock_fd is None:
      need_open = True
    else:
      try:
        os.fstat(data_fd.fileno())
        fd_stat = os.fstat(lock_fd.fileno())
        path_stat = os.stat(lock_path)
        if fd_stat.st_ino != path_stat.st_ino:
          need_open = True
      except OSError:
        need_open = True
  if need_open:
    _release_sticky_archive_writer(unlink_sidecar=True)
    data_fd = None
    try:
      try:
        data_fd = open(current_path, "ab", buffering=0)
      except FileNotFoundError:
        os.makedirs(host_dir, exist_ok=True)
        data_fd = open(current_path, "ab", buffering=0)
      start = time.time()
      lock_fd = None
      while True:
        now = time.time()
        _maybe_reset_stale_lock_file(current_path, now, 0)
        try:
          lock_fd = _try_open_write_lock_fd(current_path)
          break
        except OSError as exc:
          if exc.errno not in (errno.EACCES, errno.EAGAIN):
            raise
          if (now - start) >= READ_WAIT_TIMEOUT_SECONDS:
            raise TimeoutError(
              f"Timed out waiting for write lock: {current_path}"
            ) from exc
          time.sleep(POLL_INTERVAL_SECONDS)
      flock(lock_fd, LOCK_UN)
      try:
        size = int(os.fstat(data_fd.fileno()).st_size)
      except OSError:
        size = 0
      st = {
        "host": host,
        "current_path": current_path,
        "data_fd": data_fd,
        "lock_fd": lock_fd,
        "lock_path": _lock_path(current_path),
        "size": size,
      }
      _sticky_archive_tls.state = st
    except Exception:
      if data_fd is not None:
        with contextlib.suppress(OSError):
          data_fd.close()
      raise
  data_fd = st["data_fd"]
  lock_fd = st["lock_fd"]
  start = time.time()
  while True:
    try:
      flock(lock_fd, LOCK_EX | LOCK_NB)
      break
    except OSError as exc:
      if exc.errno not in (errno.EACCES, errno.EAGAIN):
        raise
      if (time.time() - start) >= READ_WAIT_TIMEOUT_SECONDS:
        raise TimeoutError(
          f"Timed out waiting for write lock: {current_path}"
        ) from exc
      time.sleep(POLL_INTERVAL_SECONDS)
  offset = int(st["size"])
  written = 0
  try:
    _refresh_lock_sidecar_mtime(lock_fd)
    view = memoryview(payload_bytes)
    while written < len(view):
      written += data_fd.write(view[written:])
  except BaseException:
    if written:
      with contextlib.suppress(OSError):
        fd = data_fd.fileno()
        os.ftruncate(fd, os.fstat(fd).st_size - written)
    # Release unlocks before it closes; never touch the closed lock fd after.
    _release_sticky_archive_writer(unlink_sidecar=False)
    raise
  with contextlib.suppress(OSError):
    flock(lock_fd, LOCK_UN)
  st["size"] = offset + len(payload_bytes)
  return offset


def _local_day(epoch: float) -> Any:
  """Return the site-local calendar day of a unix time.

  sync_timedb files raw by the local day of its digit name, so listend uses
  the same ``[DEFAULT] timezone`` (the container clock may be UTC).

  Args:
    epoch (float): Unix seconds.

  Returns:
    Any: ``datetime.date`` in the configured timezone.

  Examples:
    >>> _local_day(1797303600).isoformat()  # doctest: +SKIP
    '2026-12-14'
  """
  from datetime import datetime

  return datetime.fromtimestamp(epoch, cfg.get_local_timezone()).date()


def _segment_state(host_dir: str, current_path: str) -> list:
  """Return the host's ``[name day, live schema]``, seeding it once.

  After a restart the name day comes from the digit name ``current`` is
  linked to (one ``scandir``, then cached; ``None`` when there is none).

  Args:
    host_dir (str): Per-host archive directory.
    current_path (str): Path to the live ``current`` file.

  Returns:
    list: The host's mutable ``[day or None, schema bytes]`` entry.

  Examples:
    >>> _segment_state("/no/host", "/no/host/current")
    [None, b'']
    >>> del _segment_state_by_host["/no/host"]
  """
  state = _segment_state_by_host.get(host_dir)
  if state is not None:
    return state
  day = None
  if os.path.exists(current_path) and _current_is_hardlinked_to_digit_epoch(
    host_dir, current_path
  ):
    with _digit_epoch_link_cache_lock:
      name = os.path.basename(
        (_digit_epoch_link_cache.get(host_dir) or ("",))[0]
      )
    if name.isdigit():
      day = _local_day(int(name))
  if len(_segment_state_by_host) >= _DUP_GUARD_MAX_HOSTS:
    with contextlib.suppress(RuntimeError, StopIteration, KeyError):
      del _segment_state_by_host[next(iter(_segment_state_by_host))]
  state = [day, b""]
  _segment_state_by_host[host_dir] = state
  return state


def _schema_prefix_from_current(current_path: str) -> bytes:
  """Return the ``$`` schema lines at the head of ``current``.

  Args:
    current_path (str): Path to the live ``current`` file.

  Returns:
    bytes: The bytes before the first sample header, or ``b""`` when the
    file does not start with ``$`` or has no sample header within
    ``_SCHEMA_PREFIX_MAX_BYTES``.

  Examples:
    >>> _schema_prefix_from_current("/no/file")
    b''
  """
  try:
    with open(current_path, "rb") as fd:
      head = fd.read(_SCHEMA_PREFIX_MAX_BYTES)
  except OSError:
    return b""
  pos = _first_sample_header(head, True)[0] if head.startswith(b"$") else -1
  return head[:pos] if pos > 0 else b""


def _rotate_current(
  host: str, host_dir: str, current_path: str, body: bytes
) -> tuple[int, int, _RotationRecord | None]:
  """Close ``current`` and start a new segment holding ``body``.

  The closed segment keeps its digit name; the new ``current`` is linked to
  a free digit name from its first sample second (``+1`` on conflict).

  Args:
    host (str): Hostname token from the payload.
    host_dir (str): Per-host archive directory.
    current_path (str): Path to the live ``current`` file.
    body (bytes): Full contents of the new segment (schema lines first).

  Returns:
    tuple[int, int, _RotationRecord | None]: Digit name of the new segment,
    bytes of the closed segment (``-1`` when there was no ``current``) and
    the rotation record of the closed segment, if any.

  Raises:
    RuntimeError: ``current`` cannot be hardlinked safely before unlink.
    OSError: The archive write fails.
    TimeoutError: The exclusive flock cannot be acquired.

  Examples:
    >>> callable(_rotate_current)
    True
  """
  _release_sticky_archive_writer(unlink_sidecar=True)
  os.makedirs(host_dir, exist_ok=True)
  # Wall clock is only the safety-link cutoff / fallback when the payload
  # has no sample timestamp.
  rotate_wall_ts = int(time.time())
  closed_bytes = -1
  closed_path = ""
  with file_write_lock(current_path):
    if os.path.exists(current_path):
      if not _current_is_hardlinked_to_digit_epoch(host_dir, current_path):
        _ensure_current_hardlinked_to_timestamp(
          host_dir, current_path, rotate_wall_ts
        )
        if not _current_is_hardlinked_to_digit_epoch(host_dir, current_path):
          raise RuntimeError(
            "current is not hardlinked to a digit epoch before unlink"
          )
      with _digit_epoch_link_cache_lock:
        closed_path = (_digit_epoch_link_cache.get(host_dir) or ("",))[0]
      closed_bytes = os.path.getsize(current_path)
      os.unlink(current_path)
    with open(current_path, "wb") as fd:
      fd.write(body)
    epoch_ts = _digit_epoch_start_ts_for_new_current(
      current_path, fallback_ts=rotate_wall_ts
    )
    new_epoch = _link_current_to_unique_digit_epoch(
      host_dir, current_path, epoch_ts, step=1
    )
  # Epoch name and current share an inode until the next rotation.
  # sync_timedb skips epoch files same-inode-as-current to avoid read races.
  rotation = None
  if closed_path:
    name = os.path.basename(closed_path)
    rotation = _RotationRecord(
      fqdn=host,
      closed_path=closed_path,
      rotated_at=rotate_wall_ts,
      closed_epoch=int(name) if name.isdigit() else None,
      closed_bytes=closed_bytes,
      new_epoch=int(new_epoch),
    )
  return int(new_epoch), closed_bytes, rotation


def append_monitor_payload_to_archive(message: Any) -> ArchiveAppendResult:
  """
  Append one monitor payload to the per-host archive ``current`` file.

  Used by the long-running daemon and by ``listend_drain`` integration tests.
  Writes AMQP bytes as-is (no UTF-8 roundtrip). Sample appends reuse a
  kept O_APPEND fd and sticky flock sidecar. ``$`` rotate still uses
  ``file_write_lock``.

  Duplicate guard: samples this host already appended (same header line,
  looked up in the host's ring) are not written again. The common case is
  one O(1) ring lookup and a single write of the whole body; a body that
  begins with already-archived samples writes only its new suffix. A ``$``
  whose sample was already archived is skipped without rotating.

  Args:
    message (Any): Monitor payload ``str`` or AMQP ``bytes``.

  Returns:
    ArchiveAppendResult: Host, path, byte offset, byte length (``0`` when
    every sample was a duplicate) and skipped duplicate samples.

  Raises:
    RuntimeError: When ``$`` rotate cannot hardlink ``current`` safely.
    ValueError: When the payload is empty or malformed.
    OSError: When the archive write fails.
    TimeoutError: When the exclusive flock cannot be acquired.

  Examples:
    >>> callable(append_monitor_payload_to_archive)
    True
  """
  payload_bytes = _coerce_monitor_payload(message)
  if not payload_bytes:
    raise ValueError("Empty message body")
  is_dollar = payload_bytes.startswith(b"$")
  header_pos, header = _first_sample_header(payload_bytes, is_dollar)
  # A digit payload's host is field 3 of the header line already split here
  # (same token parse_host_from_monitor_payload returns).
  fields = () if is_dollar else header.split(None, 3)
  if len(fields) >= 3:
    host = fields[2].decode("utf-8", errors="replace")
  else:
    from hpcperfstats.dbload.lib.listend_db_ingest import (
      parse_host_from_monitor_payload,
    )

    host = parse_host_from_monitor_payload(payload_bytes)
  key = hash(header) if header_pos >= 0 else None
  _note_spool_headroom(host, payload_bytes, time.time())

  # A `$` payload is the monitor schema dump sent on every schema rotation
  # (daemon start, config reload, job end, MONITOR_DAEMON_SCHEMA_ROTATE_SEC).
  # A failed send is later resent from the ring buffer or dumpfile.
  host_dir = os.path.join(cfg.get_archive_dir_path(), host)
  current_path = os.path.join(host_dir, "current")
  guard = _dup_guard_by_host.get(host_dir)
  dup_samples = 0
  if guard is not None and (key in guard[0] or key in guard[1]):
    new_from = _dup_guard_new_bytes_offset(
      payload_bytes, header_pos, guard, key
    )
    if is_dollar and new_from < len(payload_bytes):
      new_from = 0
    if new_from:
      dup_samples = max(
        1,
        payload_bytes.count(b" %s\n" % host.encode(), header_pos, new_from),
      )
      all_dup = new_from == len(payload_bytes)
      _note_listend_dup_event(
        host,
        skipped=dup_samples,
        skipped_bytes=new_from,
        trimmed_msgs=int(not all_dup),
      )
      if all_dup:
        return ArchiveAppendResult(host, current_path, 0, 0, dup_samples)
      payload_bytes = payload_bytes[new_from:]
      header_pos, header = _first_sample_header(payload_bytes, False)
      key = hash(header)
  payload_len = len(payload_bytes)
  write_offset = 0
  closed_unlink_bytes = -1
  rotation: _RotationRecord | None = None
  state = _segment_state(host_dir, current_path)
  sample_ts = (
    _parse_plausible_unix_seconds(
      header.split(None, 1)[0].decode("ascii", "replace")
    )
    if header_pos >= 0
    else None
  )
  sample_day = _local_day(sample_ts) if sample_ts is not None else None
  if is_dollar:
    new_epoch, closed_unlink_bytes, rotation = _rotate_current(
      host, host_dir, current_path, payload_bytes
    )
    state[0] = _local_day(new_epoch)
    # A `$` whose samples are on today's local day (or that has none) is
    # live; a 3.0 dumpfile resend starts with old samples.
    if sample_day is None or sample_day == _local_day(time.time()):
      state[1] = (
        payload_bytes[:header_pos] if header_pos >= 0 else payload_bytes
      )
  elif (
    sample_day is not None
    and state[0] is not None
    and sample_day != state[0]
    and (schema := state[1] or _schema_prefix_from_current(current_path))
  ):
    # Never append a sample to a segment named for another local day: the
    # live stream after a replay `$`, or a stream crossing local midnight.
    new_epoch, closed_unlink_bytes, rotation = _rotate_current(
      host, host_dir, current_path, schema + payload_bytes
    )
    state[0] = _local_day(new_epoch)
    write_offset = len(schema)
  else:
    write_offset = _sticky_append_sample_bytes(
      host,
      host_dir,
      current_path,
      payload_bytes,
    )
  unlinked_current = closed_unlink_bytes >= 0
  if key is not None:
    if guard is None:
      guard = _dup_guard_for_new_host(host_dir)
    current = guard[0]
    current[key] = _spool_mark_offset(payload_bytes) - header_pos
    if len(current) >= _DUP_GUARD_SLOTS:
      guard[0], guard[1] = {}, current
  _enqueue_recent_host_update(host)
  if is_dollar:
    try:
      identity = parse_monitor_identity_from_dollar_message(
        _monitor_payload_as_text(message),
        updated_at=int(time.time()),
      )
    except Exception:
      identity = None
    if identity is not None:
      _enqueue_monitor_identity_update(identity)
  if rotation is not None:
    _enqueue_rotation_record(rotation)

  now = time.time()
  with _timestamps_lock:
    global _last_message_time
    _last_message_time = now
    _message_timestamps.append(now)
    if unlinked_current:
      _unlink_events.append((now, closed_unlink_bytes))
    cutoff_window = now - MESSAGE_WINDOW_SECONDS
    while _message_timestamps and _message_timestamps[0] < cutoff_window:
      _message_timestamps.popleft()
    while _unlink_events and _unlink_events[0][0] < cutoff_window:
      _unlink_events.popleft()
  _count_listend(archived=1, rotate=int(rotation is not None))

  return ArchiveAppendResult(
    host=host,
    path=current_path,
    offset=int(write_offset),
    length=int(payload_len),
    dup_samples=dup_samples,
  )


def _rmq_queue_api_path(queue_name: str) -> str:
  """
  Return the management API path of one queue on the default vhost.

  Args:
    queue_name (str): Queue name.

  Returns:
    str: ``/api/queues/%2F/<quoted name>``.

  Examples:
    >>> _rmq_queue_api_path("a b")
    '/api/queues/%2F/a%20b'
  """
  return f"/api/queues/%2F/{quote(str(queue_name), safe='')}"


def _rmq_management_request(
  path: str, *, method: str = "GET", body: dict | None = None
) -> Any:
  """
  Send one RabbitMQ management HTTP request and return its JSON body.

  The base URL and credentials come from ``RABBITMQ_MANAGEMENT_URL`` /
  ``_USER`` / ``_PASSWORD`` (default ``http://<rmq server>:15672``,
  guest), the same as the Admin Monitor stats.

  Args:
    path (str): API path starting with ``/api/``.
    method (str): HTTP method.
    body (dict | None): JSON request body, or None.

  Returns:
    Any: Parsed JSON response, or None for an empty body (``PUT``).

  Raises:
    urllib.error.URLError: The request failed (``HTTPError`` for a
      non-2xx status).

  Examples:
    >>> _rmq_management_request("/api/overview")  # doctest: +SKIP
    {'rabbitmq_version': '4.4.1', ...}
  """
  base = os.environ.get(
    "RABBITMQ_MANAGEMENT_URL", f"http://{cfg.get_rmq_server()}:15672"
  )
  user = os.environ.get("RABBITMQ_MANAGEMENT_USER", "guest")
  password = os.environ.get("RABBITMQ_MANAGEMENT_PASSWORD", "guest")
  token = b64encode(f"{user}:{password}".encode()).decode()
  req = urllib.request.Request(
    f"{str(base).rstrip('/')}{path}",
    data=None if body is None else json.dumps(body).encode(),
    method=method,
    headers={
      "Authorization": f"Basic {token}",
      "Content-Type": "application/json",
    },
  )
  with urllib.request.urlopen(req, timeout=RMQ_MANAGEMENT_TIMEOUT_S) as resp:
    raw = resp.read()
  return json.loads(raw.decode()) if raw else None


def ensure_ingest_delivery_limit_policy(queue_name: str) -> tuple[str, str]:
  """
  Make sure the broker never drops an ingest message it redelivers.

  RabbitMQ 4.x quorum queues drop (or dead-letter) a message redelivered
  more than ``delivery-limit`` times (default 20); ``-1`` disables the
  limit. A queue argument ``x-delivery-limit`` beats any user policy, and
  only one user policy applies to a queue. So: an existing
  ``x-delivery-limit`` decides; a foreign policy already applied to the
  queue is kept (never clobbered) and only checked; otherwise listend
  upserts ``INGEST_POLICY_NAME`` (priority 0, quorum queues, exact name
  pattern), which leaves every other policy alone.

  Args:
    queue_name (str): Ingest queue name.

  Returns:
    tuple[str, str]: ``("ok" | "missing", detail)``; detail is
    ``applied``, ``policy=<name>``, ``queue_argument=<n>``,
    ``shadowed_by=<name>`` or ``error_type=<class>``.

  Examples:
    >>> ensure_ingest_delivery_limit_policy("stats")  # doctest: +SKIP
    ('ok', 'applied')
  """
  try:
    try:
      queue_info = _rmq_management_request(_rmq_queue_api_path(queue_name))
    except urllib.error.HTTPError as exc:
      if exc.code != 404:
        return "missing", f"error_type={type(exc).__name__}"
      queue_info = None
    queue_info = queue_info or {}
    limit = (queue_info.get("arguments") or {}).get("x-delivery-limit")
    if limit is not None:
      state = "ok" if int(limit) < 0 else "missing"
      return state, f"queue_argument={limit}"
    applied = queue_info.get("policy") or ""
    if applied and applied != INGEST_POLICY_NAME:
      effective = queue_info.get("effective_policy_definition") or {}
      if int(effective.get("delivery-limit", 0)) < 0:
        return "ok", f"policy={applied}"
      return "missing", f"shadowed_by={applied}"
    _rmq_management_request(
      f"/api/policies/%2F/{INGEST_POLICY_NAME}",
      method="PUT",
      body={
        "pattern": f"^{re.escape(str(queue_name))}$",
        "definition": INGEST_POLICY_DEFINITION,
        "priority": 0,
        "apply-to": "quorum_queues",
      },
    )
  except Exception as exc:
    return "missing", f"error_type={type(exc).__name__}"
  return "ok", "applied"


def _apply_ingest_delivery_limit_policy(queue_name: str) -> None:
  """
  Check the ingest queue's delivery-limit policy and log the outcome.

  Runs on consumer 0 before a consume bind and, while the policy is
  missing, on the idle monitor; at most once per
  ``BROKER_POLICY_CHECK_INTERVAL_S`` (so a reconnect storm makes no HTTP
  storm), and logs one line per check. A missing policy does not stop
  consuming: the line carries ``ACTION_REQUIRED kind=broker_policy_missing``
  and the census ``broker_policy=missing`` until a later check passes.

  Args:
    queue_name (str): Ingest queue name.

  Returns:
    None

  Examples:
    >>> _apply_ingest_delivery_limit_policy("stats")  # doctest: +SKIP
  """
  global _broker_policy_next_check, _broker_policy_state
  now = time.monotonic()
  if now < _broker_policy_next_check:
    return
  _broker_policy_next_check = now + BROKER_POLICY_CHECK_INTERVAL_S
  state, detail = ensure_ingest_delivery_limit_policy(queue_name)
  _broker_policy_state = state
  tag = action_required_tag("broker_policy_missing") if state != "ok" else ""
  log_print(
    f"{tag}listend broker policy queue={queue_name} state={state}"
    f" detail={detail}"
  )


def _get_rmq_queue_depth_for_monitor() -> int | str:
  """
  Return ready-queue depth for the configured ingest queue.

  Prefers RabbitMQ management HTTP ``messages_ready`` (same field as
  ``rabbitmqctl list_queues``). AMQP ``queue.declare-ok.message_count`` is
  0 for quorum queues with consumers. Passive AMQP on a separate
  short-lived connection is fallback only. Probe failure is ``n/a``, not 0.

  Returns:
    int | str: Ready count integer, or ``n/a`` when both probes fail.

  Examples:
    >>> # rabbitmqctl messages_ready=126034 while AMQP message_count=0
    >>> _get_rmq_queue_depth_for_monitor()  # doctest: +SKIP
    126034
  """
  host = cfg.get_rmq_server()
  queue_name = cfg.get_rmq_queue()
  try:
    data = _rmq_management_request(_rmq_queue_api_path(queue_name)) or {}
    ready = data.get("messages_ready")
    if ready is not None:
      return int(ready)
  except Exception as e:
    if DEBUG:
      log_print(f"Failed to get queue depth via management API: {e}")

  parameters = listend_amqp_connection_parameters(host)
  connection = None
  try:
    connection = pika.BlockingConnection(parameters)
    channel = connection.channel()
    q = channel.queue_declare(queue=queue_name, durable=True, passive=True)
    return q.method.message_count
  except Exception as e:
    if DEBUG:
      log_print(f"Failed to get queue depth in monitor: {e}")
    return "n/a"
  finally:
    if connection is not None:
      try:
        if not connection.is_closed:
          connection.close()
      except Exception:
        pass


def _maybe_reset_amqp_reconnect_backoff_after_stable_consume(
  session: _AmqpConsumeSession,
) -> None:
  """
  Reset this consumer's reconnect backoff after a stable consume.

  Stable means attached for ``AMQP_RECONNECT_STABLE_CONSUME_SECONDS``.

  Backoff must not reset on ``Beginning Consume`` alone; only after the
  consumer has been attached long enough to indicate broker health.

  Args:
    session (_AmqpConsumeSession): Consumer whose attach time and backoff
      are used.

  Returns:
    None

  Examples:
    >>> s = _AmqpConsumeSession(0)
    >>> s.reconnect_backoff_s = 40
    >>> _maybe_reset_amqp_reconnect_backoff_after_stable_consume(s)
    >>> s.reconnect_backoff_s
    40
  """
  attach = session.attach_monotonic
  if (
    attach is not None
    and time.monotonic() - attach >= AMQP_RECONNECT_STABLE_CONSUME_SECONDS
  ):
    session.reconnect_backoff_s = AMQP_RECONNECT_BACKOFF_INITIAL_SECONDS


def _apply_amqp_reconnect_backoff(session: _AmqpConsumeSession) -> int:
  """
  Grow this consumer's outer-loop reconnect sleep and return the new value.

  Args:
    session (_AmqpConsumeSession): Consumer whose backoff grows; other
      consumers keep theirs.

  Returns:
    int: Next reconnect sleep in seconds.

  Examples:
    >>> _apply_amqp_reconnect_backoff(_AmqpConsumeSession(0))
    10
  """
  session.reconnect_backoff_s = next_amqp_reconnect_backoff_seconds(
    session.reconnect_backoff_s
  )
  return session.reconnect_backoff_s


def _close_amqp_channel_and_connection_gracefully(
  channel: Any,
  connection: Any,
  *,
  stop_consuming: bool = False,
) -> None:
  """
  Tear down channel then connection to reduce broker termination timeouts.

  Args:
    channel (Any): Pika channel, or ``None``.
    connection (Any): Pika ``BlockingConnection``, or ``None``.
    stop_consuming (bool): When ``True``, call ``stop_consuming`` first.

  Returns:
    None

  Examples:
    >>> _close_amqp_channel_and_connection_gracefully(
    ...   None, None
    ... )  # doctest: +SKIP
  """
  if stop_consuming and channel is not None:
    try:
      if hasattr(channel, "stop_consuming"):
        channel.stop_consuming()
    except Exception:
      pass
  if channel is not None:
    try:
      if not getattr(channel, "is_closed", True):
        channel.close()
    except Exception:
      pass
  if connection is not None:
    try:
      if not getattr(connection, "is_closed", True):
        connection.close()
    except Exception:
      pass


def _bind_listend_consume(
  channel: Any,
  queue_name: str,
  *,
  had_consumer: bool,
) -> None:
  """
  Register ``on_message``; cancel only when a prior consumer was bound.

  Skipping ``cancel()`` on a fresh channel avoids an extra quorum Ra checkout
  before the first ``basic_consume`` (541 consume-setup timeouts).

  Args:
    channel (Any): Open pika channel.
    queue_name (str): Queue to consume from.
    had_consumer (bool): ``True`` when this channel already had an active
      consumer that should be cancelled before rebinding.

  Returns:
    None

  Examples:
    >>> _bind_listend_consume(None, "q", had_consumer=False)  # doctest: +SKIP
  """
  if had_consumer:
    with contextlib.suppress(Exception):
      channel.cancel()
  channel.basic_consume(queue_name, on_message)


def _format_amqp_consume_error(exc: BaseException) -> str:
  """
  Return a non-empty consume-error string for logs.

  Some pika/AMQP failures stringify to ``\"\"`` (production: bare
  ``Error while consuming from RabbitMQ:``). Fall back to the exception
  type and ``repr(args)`` so the reconnect loop still records a reason.

  Args:
    exc (BaseException): Exception raised from connect or consume.

  Returns:
    str: ``str(exc)`` when non-empty; otherwise type name plus args.

  Examples:
    >>> _format_amqp_consume_error(Exception("Channel is closed."))
    'Channel is closed.'
    >>> _format_amqp_consume_error(Exception())
    'Exception'
  """
  text = str(exc).strip()
  if text:
    return text
  args = getattr(exc, "args", ())
  if args:
    return f"{type(exc).__name__} {args!r}"
  return type(exc).__name__


def _log_amqp_outer_loop_error(exc: BaseException) -> str:
  """
  Log an outer reconnect-loop failure; return a coarse error kind.

  ``Error establishing RabbitMQ connection`` goes through the process-wide
  ``_amqp_connect_error_log`` throttle and the 541 line through
  ``_amqp_consume_setup_log``, so N consumers retrying log each line once
  per ``AMQP_RECONNECT_LOG_INTERVAL_S`` with ``suppressed_n=``.

  Args:
    exc (BaseException): Exception from connect, declare, or consume setup.

  Returns:
    str: ``\"quorum_consume_setup\"`` for 541 / Ra checkout timeouts,
    ``\"peer_reset\"`` for connection reset / stream lost / handshake timeout,
    else ``\"connection\"``.

  Examples:
    >>> _log_amqp_outer_loop_error(Exception("x"))  # doctest: +SKIP
  """
  if is_quorum_consume_setup_error(exc):
    _log_throttled(
      _amqp_consume_setup_log, f"AMQP quorum consume-setup timeout (541): {exc}"
    )
    return "quorum_consume_setup"
  if is_amqp_peer_reset_reconnect_error(exc):
    log_print(f"AMQP peer reset / stream lost / handshake timeout: {exc}")
    return "peer_reset"
  rejected = isinstance(exc, QuorumQueuePreconditionError) or (
    is_amqp_not_found_error(exc)
  )
  _log_throttled(
    _amqp_connect_error_log,
    _error_line(
      "Error establishing RabbitMQ connection",
      exc,
      "queue_declare_rejected" if rejected else None,
    ),
  )
  return "connection"


def _live_db_ingest_pool_active() -> Any:
  """
  Return the started live DB ingest pool, or ``None``.

  Returns:
    Any: ``ListendDbIngestPool`` when enabled and started, else ``None``.

  Examples:
    >>> _live_db_ingest_pool_active()  # doctest: +SKIP
  """
  try:
    from hpcperfstats.dbload.lib.listend_db_ingest import (
      get_listend_db_ingest_pool,
    )

    pool = get_listend_db_ingest_pool()
  except Exception:
    return None
  if pool is None or not pool.enabled or not pool._started:
    return None
  return pool


def _listend_db_backpressure_mode_is_pause() -> bool:
  """
  Return True when INI backpressure mode is ``pause`` (not ``drop``).

  Defaults to False (``drop``) when the getter fails so archive+ack remains
  the fail-open path.

  Returns:
    bool: True when consume should pause on DB-full; False for drop-on-full.

  Examples:
    >>> isinstance(_listend_db_backpressure_mode_is_pause(), bool)
    True
  """
  try:
    return cfg.get_listend_db_ingest_backpressure() == "pause"
  except Exception:
    return False


def _is_amqp_channel_or_connection_dead(
  exc: BaseException | None = None,
  channel: Any = None,
) -> bool:
  """
  Return True when the AMQP channel or connection is unusable.

  Matches closed-channel/connection messages (including pika
  ``closed or closing connection`` and 406 ``unknown delivery tag`` /
  ``PRECONDITION_FAILED``), pika wrong-state / stream-lost errors, and
  ``channel.is_closed`` / ``connection.is_closed`` / ``is_closing`` when
  those attributes exist. Idle-monitor depth probes use a separate
  short-lived connection and must not share this consumer channel.

  Args:
    exc (BaseException | None): Exception from ack/nack/consume, if any.
    channel (Any): Pika channel to inspect, or ``None``.

  Returns:
    bool: ``True`` when a full connection restart is required.

  Examples:
    >>> _is_amqp_channel_or_connection_dead(Exception("Channel is closed."))
    True
    >>> _is_amqp_channel_or_connection_dead(OSError("disk full"))
    False
  """
  if channel is not None:
    try:
      if getattr(channel, "is_closed", False):
        return True
    except Exception:
      pass
    try:
      conn = getattr(channel, "connection", None)
      if conn is not None and (
        getattr(conn, "is_closed", False) or getattr(conn, "is_closing", False)
      ):
        return True
    except Exception:
      pass
  if exc is None:
    return False
  if isinstance(
    exc,
    (
      ChannelWrongStateError,
      ConnectionWrongStateError,
      StreamLostError,
      AMQPChannelError,
    ),
  ):
    return True
  msg = str(exc).lower()
  dead_markers = (
    "channel is closed",
    "connection is closed",
    "closed or closing connection",
    "unknown delivery tag",
    "precondition_failed",
  )
  return any(marker in msg for marker in dead_markers)


def _current_amqp_session() -> _AmqpConsumeSession | None:
  """
  Return the consume session bound to this thread, if any.

  Returns:
    _AmqpConsumeSession | None: Thread-local session, or ``None``.

  Examples:
    >>> _current_amqp_session() is None
    True
  """
  return getattr(_amqp_tls, "session", None)


def _listend_qos_prefetch_count() -> int:
  """
  Return the ``basic_qos`` prefetch for one consume channel.

  Pause mode uses 1 per consumer. Drop mode uses
  ``get_listend_amqp_prefetch`` as the per-consumer window.

  Returns:
    int: Prefetch count, at least 1.

  Examples:
    >>> callable(_listend_qos_prefetch_count)
    True
  """
  live_pool = _live_db_ingest_pool_active()
  if live_pool is not None and _listend_db_backpressure_mode_is_pause():
    return 1
  return max(1, int(cfg.get_listend_amqp_prefetch()))


def _negotiated_amqp_frame_max(connection: Any, parameters: Any) -> int:
  """
  Return negotiated ``frame_max``, falling back to requested parameters.

  Args:
    connection (Any): Open pika ``BlockingConnection``, or ``None``.
    parameters (Any): ``ConnectionParameters`` used to connect.

  Returns:
    int: Frame max bytes, or 0 when unknown.

  Examples:
    >>> _negotiated_amqp_frame_max(None, None)
    0
  """
  try:
    impl = getattr(connection, "_impl", None)
    params = getattr(impl, "params", None)
    fm = getattr(params, "frame_max", None)
    if fm:
      return int(fm)
  except Exception:
    pass
  try:
    fm = getattr(parameters, "frame_max", None)
    if fm:
      return int(fm)
  except Exception:
    pass
  return 0


def _is_amqp_io_thread(session: _AmqpConsumeSession | None = None) -> bool:
  """
  Return True when this thread owns the consume BlockingConnection I/O.

  Competing AMQP consumers each own a connection. Archive and idle-monitor
  threads must not close those connections: pika ``BlockingConnection`` is
  not thread-safe, and ``add_callback_threadsafe()`` on a closed or closing
  connection raises ``ConnectionWrongStateError``. Tests without a session
  still treat the process MainThread as the I/O thread.

  Args:
    session (_AmqpConsumeSession | None): Consume session whose I/O thread
      should be compared, or ``None`` to use thread-local then MainThread.

  Returns:
    bool: ``True`` on the session I/O thread or, without a session, the
    process MainThread.

  Examples:
    >>> isinstance(_is_amqp_io_thread(), bool)
    True
  """
  sess = session if session is not None else _current_amqp_session()
  if sess is not None and sess.io_thread_ident is not None:
    try:
      return current_thread().ident == sess.io_thread_ident
    except Exception:
      return False
  try:
    return current_thread() is main_thread()
  except Exception:
    return False


def _consume_connection_unusable(conn: Any, channel: Any = None) -> bool:
  """
  Return True when the consume connection cannot accept callbacks or acks.

  Args:
    conn (Any): Stored ``BlockingConnection``, or ``None``.
    channel (Any): Consume channel, or ``None``.

  Returns:
    bool: ``True`` when ``conn`` is missing, closed, closing, or the
    channel is already dead.

  Examples:
    >>> _consume_connection_unusable(None)
    True
  """
  if conn is None:
    return True
  try:
    if getattr(conn, "is_closed", False):
      return True
  except Exception:
    return True
  try:
    if getattr(conn, "is_closing", False):
      return True
  except Exception:
    pass
  return _is_amqp_channel_or_connection_dead(None, channel)


def _consume_amqp_for_threadsafe_op(
  session: _AmqpConsumeSession | None = None,
  *,
  ack_generation: int = 0,
) -> tuple[Any, Any, int] | None:
  """
  Return the current consume connection snapshot, or ``None`` if unusable.

  Marks a connection-scoped reconnect when the stored connection is already
  closed/closing so archive threads never call ``add_callback_threadsafe``
  on a dead ``BlockingConnection``. A non-zero enqueue generation that no
  longer matches the live session is skipped without requesting reconnect.

  Args:
    session (_AmqpConsumeSession | None): Originating consume session, or
      ``None`` to use the process-global snapshot (tests / N=1).
    ack_generation (int): Generation captured when the message was
      enqueued. ``0`` keeps the schedule-time stale check only.

  Returns:
    tuple[Any, Any, int] | None: ``(connection, channel, generation)`` when
    an ack/nack may be scheduled; ``None`` when the consume session is
    missing, already dead, or a different generation than enqueue.

  Examples:
    >>> _consume_amqp_for_threadsafe_op() is None
    True
  """
  if session is not None:
    conn = session.connection
    ch = session.channel
    live_generation = session.generation
    reconnect = session.reconnect_requested
  else:
    conn = _amqp_connection
    ch = _amqp_channel
    live_generation = _amqp_connection_generation
    reconnect = _amqp_reconnect_requested
  if ack_generation and live_generation != ack_generation:
    return None
  if conn is None or ch is None:
    return None
  if reconnect or _consume_connection_unusable(conn, ch):
    _request_amqp_full_reconnect(
      ch,
      "consume connection unusable before ack/nack",
      session=session,
    )
    return None
  return conn, ch, live_generation


def _consume_amqp_callback_stale(
  conn: Any,
  generation: int,
  session: _AmqpConsumeSession | None = None,
) -> bool:
  """
  Return True when a deferred ack/nack belongs to a prior consume session.

  Args:
    conn (Any): Connection captured when the callback was scheduled.
    generation (int): Session generation at schedule time.
    session (_AmqpConsumeSession | None): Originating session, or ``None``
      to compare against the process-global snapshot.

  Returns:
    bool: ``True`` when reconnect ran or the stored connection changed.

  Examples:
    >>> _consume_amqp_callback_stale(object(), -1)
    True
  """
  if session is not None:
    return (
      session.generation != generation
      or session.reconnect_requested
      or session.connection is not conn
    )
  return (
    _amqp_connection_generation != generation
    or _amqp_reconnect_requested
    or _amqp_connection is not conn
  )


def _request_amqp_full_reconnect(
  channel: Any,
  reason: str,
  session: _AmqpConsumeSession | None = None,
) -> None:
  """
  Request a consume-connection rebuild; close only on that connection's I/O
  thread.

  Sets the session (or process-global) reconnect flag and logs at most once
  while the flag is already set. Does not set ``_db_backpressure_pause``;
  pause/resume remains same-connection. Does not close sibling consumer
  connections.

  Archive workers (and any non-I/O-thread caller) only set the flag: pika
  ``BlockingConnection`` is not thread-safe, so ``stop_consuming`` /
  ``close()`` from ``listend-archive-N`` races the consume loop.

  Args:
    channel (Any): Pika channel whose connection should be torn down on
      the I/O thread, or inspected for ``connection``.
    reason (str): Short reason string for the reconnect log line.
    session (_AmqpConsumeSession | None): Originating session, or ``None``
      to use thread-local then the process-global flag.

  Returns:
    None

  Examples:
    >>> callable(_request_amqp_full_reconnect)
    True
  """
  global _amqp_reconnect_requested
  sess = session if session is not None else _current_amqp_session()
  if sess is not None:
    already = sess.reconnect_requested
    sess.reconnect_requested = True
    if already:
      return
    _count_listend(reconnect=1)
    log_print(f"AMQP reconnect requested (channel/connection dead): {reason}")
    if _is_amqp_io_thread(sess):
      conn = (
        sess.connection
        if sess.connection is not None
        else (
          getattr(channel, "connection", None) if channel is not None else None
        )
      )
      ch = sess.channel if sess.channel is not None else channel
      _close_amqp_channel_and_connection_gracefully(
        ch, conn, stop_consuming=True
      )
      return
    _schedule_amqp_reconnect_teardown_on_io_thread(channel, session=sess)
    return
  already = _amqp_reconnect_requested
  _amqp_reconnect_requested = True
  if already:
    return
  _count_listend(reconnect=1)
  log_print(f"AMQP reconnect requested (channel/connection dead): {reason}")
  if _is_amqp_io_thread():
    conn = getattr(channel, "connection", None) if channel is not None else None
    _close_amqp_channel_and_connection_gracefully(
      channel, conn, stop_consuming=True
    )
    return
  _schedule_amqp_reconnect_teardown_on_io_thread(channel)


def _schedule_amqp_reconnect_teardown_on_io_thread(
  channel: Any,
  session: _AmqpConsumeSession | None = None,
) -> None:
  """
  Ask the consume I/O thread to stop consuming and close the connection.

  Archive threads must not call ``stop_consuming`` or ``close`` themselves.
  When the consume connection is already closed or closing, skip scheduling
  (``add_callback_threadsafe`` would raise; ``start_consuming`` will exit).

  Args:
    channel (Any): Channel that reported the failure, or ``None``.
    session (_AmqpConsumeSession | None): Originating session, or ``None``
      for the process-global consume connection.

  Returns:
    None

  Examples:
    >>> _schedule_amqp_reconnect_teardown_on_io_thread(None)
  """

  def _teardown() -> None:
    """
    Close the consume channel/connection on the pika I/O thread.

    Returns:
      None

    Examples:
      >>> callable(_teardown)
      True
    """
    if session is not None:
      if not session.reconnect_requested:
        return
      ch = session.channel if session.channel is not None else channel
      conn = (
        session.connection
        if session.connection is not None
        else (getattr(ch, "connection", None) if ch is not None else None)
      )
      _close_amqp_channel_and_connection_gracefully(
        ch, conn, stop_consuming=True
      )
      return
    if not _amqp_reconnect_requested:
      return
    ch = _amqp_channel if _amqp_channel is not None else channel
    conn = (
      _amqp_connection
      if _amqp_connection is not None
      else (getattr(ch, "connection", None) if ch is not None else None)
    )
    _close_amqp_channel_and_connection_gracefully(ch, conn, stop_consuming=True)

  conn = None
  if session is not None:
    conn = session.connection
  if conn is None:
    conn = _amqp_connection
  if conn is None and channel is not None:
    conn = getattr(channel, "connection", None)
  if conn is None:
    return
  try:
    if getattr(conn, "is_closed", False) or getattr(conn, "is_closing", False):
      return
  except Exception:
    return
  try:
    if hasattr(conn, "add_callback_threadsafe"):
      conn.add_callback_threadsafe(_teardown)
  except Exception:
    pass


def _request_db_backpressure_pause(channel: Any) -> None:
  """
  Stop consuming for DB backpressure; nothing is sent back to the broker.

  The delivery in hand is archived and acked as usual (live DB ingest is
  best effort; sync_timedb ingests the archive); consume restarts at the
  resume watermark.

  Args:
    channel (Any): Pika channel used by the consumer.

  Returns:
    None

  Examples:
    >>> _request_db_backpressure_pause(None)  # doctest: +SKIP
  """
  global _db_backpressure_pause
  pool = _live_db_ingest_pool_active()
  if pool is not None and not _db_backpressure_pause:
    with contextlib.suppress(Exception):
      pool.note_pause_enter()
    # Pause duration is reported on the 10-minute idle-monitor line
    # (pause_s / paused) - no per-flap INFO here.
  _db_backpressure_pause = True
  try:
    channel.stop_consuming()
  except Exception as stop_err:
    if DEBUG:
      log_print(f"Failed to stop_consuming on db backpressure: {stop_err}")


def _archive_hold_error(exc: BaseException) -> bool:
  """
  Return True for an archive write error only an operator clears.

  A full filesystem anywhere in the exception chain (``is_space_error``)
  or an ``ARCHIVE_OPERATOR_ERRNOS`` errno (quota, permission, read-only).

  Args:
    exc (BaseException): Exception from the archive append.

  Returns:
    bool: True when the delivery should be held and the write retried.

  Examples:
    >>> _archive_hold_error(OSError(errno.ENOSPC, "full"))
    True
    >>> _archive_hold_error(OSError(errno.EIO, "io"))
    False
  """
  return is_space_error(exc) or _archive_error_kind(exc) is not None


def _archive_hold_active() -> bool:
  """
  Return True while any delivery is held on an archive write error.

  Returns:
    bool: True when consume must stay stopped.

  Examples:
    >>> isinstance(_archive_hold_active(), bool)
    True
  """
  return _archive_hold_count > 0


def _archive_hold_enter(exc: BaseException) -> None:
  """
  Count one held delivery; the first hold stops every consumer.

  Each consumer is asked, on its own I/O thread, to ``stop_consuming``
  (pika cancels the consumer and returns its undispatched prefetch); the
  delivery stays unacked on its channel while the write is retried.

  Args:
    exc (BaseException): The archive write error.

  Returns:
    None

  Examples:
    >>> callable(_archive_hold_enter)
    True
  """
  global _archive_hold_count, _archive_hold_since
  with _archive_hold_lock:
    _archive_hold_count += 1
    first = _archive_hold_count == 1
    if first:
      _archive_hold_since = time.monotonic()
  _count_listend(archive_hold=1)
  if not first:
    return
  _log_throttled(
    _archive_hold_log,
    _error_line(
      "listend archive hold: consume stopped until the archive write succeeds",
      exc,
      "archive_write_failed",
    ),
  )
  for session in list(_amqp_sessions):
    conn, ch = session.connection, session.channel
    if conn is None or ch is None:
      continue
    session.pause_stop_requested = True
    with contextlib.suppress(Exception):
      conn.add_callback_threadsafe(ch.stop_consuming)


def _archive_hold_exit() -> None:
  """
  Release one held delivery; the last release lets consume restart.

  Returns:
    None

  Examples:
    >>> callable(_archive_hold_exit)
    True
  """
  global _archive_hold_count, _archive_hold_since
  with _archive_hold_lock:
    _archive_hold_count -= 1
    if _archive_hold_count:
      return
    since, _archive_hold_since = _archive_hold_since, None
  paused_s = time.monotonic() - since if since is not None else 0.0
  _log_throttled(
    _archive_hold_released_log,
    f"listend archive hold released: consume resumes paused_s={paused_s:.0f}",
  )


def _log_archive_hold_waiting() -> None:
  """
  Log the rate-limited ``listend archive hold waiting`` line.

  Shares the stop line's throttle, so a long hold logs at most one line
  per ``AMQP_RECONNECT_LOG_INTERVAL_S``.

  Returns:
    None

  Examples:
    >>> callable(_log_archive_hold_waiting)
    True
  """
  since = _archive_hold_since
  _log_throttled(
    _archive_hold_log,
    lambda: (
      f"listend archive hold waiting held={_archive_hold_count}"
      f" paused_s={time.monotonic() - (since or time.monotonic()):.0f}"
      f" retry_s={ARCHIVE_HOLD_RETRY_S:g}"
    ),
  )


def _space_pause_active() -> bool:
  """
  Return True while the archive filesystem is too full to consume.

  Reads free space at most once per ``SPACE_CHECK_INTERVAL_S`` for the whole
  process: the pause starts below the listend floor and ends at the listend
  resume level (``archive_space_budget.listend_should_pause``; unreadable
  free space never pauses). Nothing is persisted, so a restart decides from
  free space before its first bind.

  Returns:
    bool: True when consume must stay stopped.

  Examples:
    >>> isinstance(_space_pause_active(), bool)
    True
  """
  global _space_next_check, _space_pause_since
  if time.monotonic() < _space_next_check:
    return _space_pause_since is not None
  with _space_check_lock:
    now = time.monotonic()
    since = _space_pause_since
    if now < _space_next_check:
      return since is not None
    _space_next_check = now + SPACE_CHECK_INTERVAL_S
    path = cfg.get_archive_dir_path()
    paused = archive_space_budget.listend_should_pause(path, since is not None)
    if paused == (since is not None):
      return paused
    _space_pause_since = now if paused else None
  free = archive_space_budget.format_bytes(
    archive_space_budget.free_bytes(path)
  )
  if since is not None:
    _log_throttled(
      _space_pause_released_log,
      f"listend space pause released: consume resumes free={free}"
      f" paused_s={now - since:.0f}",
    )
    return False
  _count_listend(space_pause=1)
  t = archive_space_budget.tiers(path)
  floor, resume = (t.listend_floor, t.listend_resume) if t else (None, None)
  _log_throttled(
    _space_pause_log,
    f"listend space pause: consume stopped free={free}"
    f" floor={archive_space_budget.format_bytes(floor)}"
    f" resume={archive_space_budget.format_bytes(resume)}",
  )
  return True


def _consume_pause_requested(session: _AmqpConsumeSession | None) -> bool:
  """
  Return True when the consumer must wait instead of consuming.

  Args:
    session (_AmqpConsumeSession | None): The consumer, or None.

  Returns:
    bool: True for a DB backpressure pause, a space pause, an archive
    hold, or a stop an archive hold asked this consumer for (a pause,
    never a reconnect).

  Examples:
    >>> _consume_pause_requested(None) in (True, False)
    True
  """
  return (
    _db_backpressure_pause
    or _archive_hold_active()
    or _space_pause_active()
    or bool(session is not None and session.pause_stop_requested)
  )


def _retry_held_on_io_thread() -> None:
  """
  Retry the writes this I/O thread holds (no archive pool), oldest first.

  A delivery whose channel closed is released (the broker redelivers it);
  one that now fails for another reason is nacked once, as on the first
  failure; one that writes is acked.

  Returns:
    None

  Examples:
    >>> _retry_held_on_io_thread()
  """
  held = getattr(_amqp_tls, "held", None)
  while held:
    channel, delivery_tag, payload, redelivered = held[0]
    result = None
    if getattr(channel, "is_closed", False):
      _note_listend_dup_event(stale_unarchived=1)
    else:
      try:
        result = append_monitor_payload_to_archive(payload)
      except Exception as exc:
        if _archive_hold_error(exc):
          _log_archive_hold_waiting()
          return
        _nack_after_archive_error(channel, delivery_tag, exc, archived=False)
    held.pop(0)
    _archive_hold_exit()
    if result is not None:
      with contextlib.suppress(Exception):
        channel.basic_ack(delivery_tag=delivery_tag)
        _count_listend(acked=1)
      _after_archive_ack(result, redelivered)


def _wait_for_consume_resume(connection: Any) -> bool:
  """
  Wait out a DB backpressure pause, a space pause and any archive hold.

  Pumps ``process_data_events`` so RabbitMQ heartbeats stay alive and
  held deliveries' acks run; retries this thread's held writes every
  ``ARCHIVE_HOLD_RETRY_S``.

  Args:
    connection (Any): Open pika ``BlockingConnection``.

  Returns:
    bool: ``True`` when resume is allowed; ``False`` when the connection is
    unusable or shutdown was requested.

  Examples:
    >>> _wait_for_consume_resume(None)  # doctest: +SKIP
  """
  global _db_backpressure_pause
  next_retry = 0.0
  while (
    _db_backpressure_pause or _archive_hold_active() or _space_pause_active()
  ):
    if _idle_monitor_stop_event.is_set():
      return False
    if connection is None or getattr(connection, "is_closed", True):
      return False
    if _db_backpressure_pause:
      pool = _live_db_ingest_pool_active()
      if pool is None or pool.should_resume_consume():
        _db_backpressure_pause = False
        if pool is not None:
          with contextlib.suppress(Exception):
            pool.note_pause_exit()
        # Resume is visible via idle-monitor pause_s / paused=0 - no INFO.
        continue
    if time.monotonic() >= next_retry:
      next_retry = time.monotonic() + ARCHIVE_HOLD_RETRY_S
      _retry_held_on_io_thread()
    try:
      connection.process_data_events(time_limit=1)
    except Exception as exc:
      if DEBUG:
        log_print(f"process_data_events during consume pause wait: {exc}")
      return False
  return True


def set_amqp_connection(connection: Any, channel: Any) -> None:
  """
  Store the consume BlockingConnection/channel for archive-thread ack/nack.

  Increments ``_amqp_connection_generation`` so deferred ack/nack callbacks
  from a prior session no-op (avoids 406 unknown delivery tag).

  Args:
    connection (Any): Pika ``BlockingConnection``, or ``None`` to clear.
    channel (Any): Consume channel, or ``None`` to clear.

  Returns:
    None

  Examples:
    >>> set_amqp_connection(None, None)
  """
  global _amqp_connection, _amqp_channel, _amqp_connection_generation
  _amqp_connection = connection
  _amqp_channel = channel
  _amqp_connection_generation += 1


def clear_amqp_connection() -> None:
  """
  Clear stored AMQP connection/channel (reconnect or shutdown).

  Returns:
    None

  Examples:
    >>> clear_amqp_connection()
  """
  set_amqp_connection(None, None)


def archive_queue_depth() -> int:
  """
  Return total pending items across host-affine archive queues.

  Returns:
    int: Sum of ``qsize()`` across archive queues (0 when pool stopped).

  Examples:
    >>> archive_queue_depth() >= 0
    True
  """
  total = 0
  for q in _archive_queues:
    with contextlib.suppress(Exception):
      total += int(q.qsize())
  return total


def archive_inflight_count() -> int:
  """
  Return archive items popped from queues and not yet acked.

  Includes per-host reorder-held items.

  Returns:
    int: In-flight count, never negative.

  Examples:
    >>> archive_inflight_count() >= 0
    True
  """
  with _archive_inflight_lock:
    return int(_archive_inflight)


def _archive_inflight_add(delta: int) -> None:
  """
  Add ``delta`` to the archive in-flight counter (floor at 0).

  Args:
    delta (int): Positive on queue get; negative after ack/nack/flush.

  Returns:
    None

  Examples:
    >>> _archive_inflight_add(0)
  """
  global _archive_inflight
  with _archive_inflight_lock:
    _archive_inflight = max(0, int(_archive_inflight) + int(delta))


def alive_amqp_consumer_count() -> int:
  """
  Return how many AMQP consume threads are still alive.

  Returns:
    int: Count of living consume threads.

  Examples:
    >>> alive_amqp_consumer_count() >= 0
    True
  """
  n = 0
  for t in _amqp_consumer_threads:
    try:
      if t.is_alive():
        n += 1
    except Exception:
      pass
  return n


def _format_listend_idle_archive_suffix() -> str:
  """
  Return idle-monitor suffix for archive queues and AMQP consumers.

  Returns:
    str: Leading ``; `` suffix, or empty when neither pool is active.

  Examples:
    >>> isinstance(_format_listend_idle_archive_suffix(), str)
    True
  """
  parts: list[str] = []
  try:
    if _archive_pool_started:
      parts.append(
        f"archive_q_depth={archive_queue_depth()} inflight={archive_inflight_count()}"
      )
  except Exception:
    pass
  try:
    if _amqp_consumer_threads or _amqp_applied_prefetch:
      n_alive = alive_amqp_consumer_count()
      if n_alive <= 0:
        n_alive = max(0, int(_amqp_consumer_count))
      parts.append(
        f"amqp_consumers={n_alive} prefetch={int(_amqp_applied_prefetch or 0)}"
      )
  except Exception:
    pass
  if not parts:
    return ""
  return "; " + "; ".join(parts)


def _threadsafe_basic_ack(
  delivery_tag: Any,
  *,
  session: _AmqpConsumeSession | None = None,
  ack_generation: int = 0,
) -> None:
  """
  Schedule ``basic_ack`` on the originating consume connection I/O thread.

  Skips ``add_callback_threadsafe`` when the consume connection is already
  closed/closing (pika raises ``ConnectionWrongStateError``). Deferred
  callbacks no-op after generation/connection change so leftover tags
  cannot 406 on a new channel.

  Args:
    delivery_tag (Any): AMQP delivery tag to acknowledge.
    session (_AmqpConsumeSession | None): Originating consume session, or
      ``None`` to use the process-global snapshot.
    ack_generation (int): Generation captured when the message was
      enqueued. ``0`` keeps the schedule-time stale check only.

  Returns:
    None

  Examples:
    >>> callable(_threadsafe_basic_ack)
    True
  """
  if delivery_tag is None:
    return
  snapshot = _consume_amqp_for_threadsafe_op(
    session, ack_generation=ack_generation
  )
  if snapshot is None:
    _note_listend_dup_event(stale_acks=1)
    return
  conn, ch, gen = snapshot

  def _ack() -> None:
    """
    Run ``basic_ack`` on the connection thread.

    Returns:
      None

    Examples:
      >>> callable(_ack)
      True
    """
    if _consume_amqp_callback_stale(conn, gen, session):
      _note_listend_dup_event(stale_acks=1)
      return
    try:
      ch.basic_ack(delivery_tag=delivery_tag)
      _count_listend(acked=1)
    except Exception as exc:
      if _is_amqp_channel_or_connection_dead(exc, ch):
        _request_amqp_full_reconnect(ch, str(exc), session=session)
      elif DEBUG:
        log_print(f"threadsafe basic_ack failed: {exc}")

  try:
    if hasattr(conn, "add_callback_threadsafe"):
      conn.add_callback_threadsafe(_ack)
    else:
      _ack()
  except Exception as exc:
    if _is_amqp_channel_or_connection_dead(exc, ch):
      _request_amqp_full_reconnect(ch, str(exc), session=session)
    elif DEBUG:
      log_print(f"add_callback_threadsafe ack failed: {exc}")


def _call_after_nack_delay(conn: Any, nack: Callable[[], None]) -> None:
  """
  Run ``nack`` after ``ERROR_NACK_DELAY_S`` on the connection's I/O thread.

  Call it on that thread. The pika timer blocks nothing: the delivery only
  keeps its prefetch slot. A connection that closes first drops the timer,
  and the broker redelivers the message.

  Args:
    conn (Any): Consume connection; one without ``call_later`` nacks now.
    nack (Callable[[], None]): Sends the nack.

  Returns:
    None

  Examples:
    >>> _call_after_nack_delay(None, lambda: print("nack"))
    nack
  """
  if hasattr(conn, "call_later"):
    conn.call_later(ERROR_NACK_DELAY_S, nack)
  else:
    nack()


def _threadsafe_basic_nack(
  delivery_tag: Any,
  *,
  requeue: bool = True,
  session: _AmqpConsumeSession | None = None,
  ack_generation: int = 0,
) -> None:
  """
  Schedule a delayed ``basic_nack`` on the consume connection I/O thread.

  Same closed-connection and generation guards as ``_threadsafe_basic_ack``;
  the nack waits ``ERROR_NACK_DELAY_S`` (``_call_after_nack_delay``).

  Args:
    delivery_tag (Any): AMQP delivery tag to negatively acknowledge.
    requeue (bool): When ``True``, requeue the message on the broker.
    session (_AmqpConsumeSession | None): Originating consume session, or
      ``None`` to use the process-global snapshot.
    ack_generation (int): Generation captured when the message was
      enqueued. ``0`` keeps the schedule-time stale check only.

  Returns:
    None

  Examples:
    >>> callable(_threadsafe_basic_nack)
    True
  """
  if delivery_tag is None:
    return
  snapshot = _consume_amqp_for_threadsafe_op(
    session, ack_generation=ack_generation
  )
  if snapshot is None:
    return
  conn, ch, gen = snapshot

  def _nack() -> None:
    """
    Run ``basic_nack`` on the connection thread.

    Returns:
      None

    Examples:
      >>> callable(_nack)
      True
    """
    if _consume_amqp_callback_stale(conn, gen, session):
      return
    try:
      if hasattr(ch, "basic_nack"):
        ch.basic_nack(delivery_tag=delivery_tag, requeue=requeue)
    except Exception as exc:
      if _is_amqp_channel_or_connection_dead(exc, ch):
        _request_amqp_full_reconnect(ch, str(exc), session=session)
      elif DEBUG:
        log_print(f"threadsafe basic_nack failed: {exc}")

  try:
    if hasattr(conn, "add_callback_threadsafe"):
      conn.add_callback_threadsafe(lambda: _call_after_nack_delay(conn, _nack))
    else:
      _nack()
  except Exception as exc:
    if _is_amqp_channel_or_connection_dead(exc, ch):
      _request_amqp_full_reconnect(ch, str(exc), session=session)
    elif DEBUG:
      log_print(f"add_callback_threadsafe nack failed: {exc}")


def _after_archive_ack(result: ArchiveAppendResult, redelivered: bool) -> None:
  """Attribute skipped duplicates, then best-effort live-DB submit.

  Runs after the archive append and its ack. Duplicates count as
  ``redelivered`` (broker redelivery) or ``fresh`` (a re-published copy).
  Nothing is submitted when every sample was a duplicate. Errors are
  swallowed (logged under ``DEBUG``): the message is already acked.

  Args:
    result (ArchiveAppendResult): Outcome of the archive append.
    redelivered (bool): AMQP ``redelivered`` flag of the delivery.

  Returns:
    None

  Examples:
    >>> _after_archive_ack(ArchiveAppendResult("h", "/x", 0, 0), False)
  """
  try:
    if result.dup_samples:
      key = "redelivered" if redelivered else "fresh"
      _note_listend_dup_event(**{key: result.dup_samples})
    if not result.length:
      return
    from hpcperfstats.dbload.lib.listend_db_ingest import (
      submit_listend_db_ingest,
    )

    submitted = submit_listend_db_ingest(
      result.host,
      "",
      archive_path=result.path,
      offset=result.offset,
      length=result.length,
    )
    _count_listend(db_submit=int(bool(submitted)))
  except Exception as submit_err:
    if DEBUG:
      log_print(f"listend db ingest submit error: {submit_err}")


def _archive_and_submit_then_ack(
  delivery_tag: Any,
  message: Any,
  *,
  session: _AmqpConsumeSession | None = None,
  ack_generation: int = 0,
  redelivered: bool = False,
) -> None:
  """
  Archive payload, threadsafe ack, then best-effort live-DB submit.

  Hard order: durable filesystem archive -> ACK -> submit. Never ACK without
  a successful archive append. Live-DB enqueue after ack holds an archive
  fd plus byte range; this path must not decode the full sample.

  An item whose consume session was rebound or asked to reconnect after
  enqueue is not archived: its ack would be dropped and the broker
  redelivers the message once that channel closes, so archiving it here
  would write it twice.

  An archive write error only an operator clears (``_archive_hold_error``)
  is never nacked: the delivery is held unacked, consume stops, and the
  same write is retried every ``ARCHIVE_HOLD_RETRY_S`` until it succeeds,
  the item goes stale (its channel closed; the broker redelivers it) or
  the pool stops.

  Args:
    delivery_tag (Any): AMQP delivery tag.
    message (Any): Monitor payload ``str`` or AMQP ``bytes``.
    session (_AmqpConsumeSession | None): Originating consume session, or
      ``None`` to ack on the process-global connection.
    ack_generation (int): Generation captured when the message was
      enqueued. ``0`` keeps the schedule-time stale check only.
    redelivered (bool): AMQP ``redelivered`` flag of the delivery.

  Returns:
    None

  Examples:
    >>> callable(_archive_and_submit_then_ack)
    True
  """
  ack_channel = session.channel if session is not None else _amqp_channel

  def _stale() -> bool:
    """
    Return True when this item's consume session moved on since enqueue.

    Returns:
      bool: True when its ack would be dropped.

    Examples:
      >>> callable(_stale)
      True
    """
    if session is not None:
      live_gen, reconnect = session.generation, session.reconnect_requested
    else:
      live_gen, reconnect = (
        _amqp_connection_generation,
        _amqp_reconnect_requested,
      )
    return bool(ack_generation and (live_gen != ack_generation or reconnect))

  result = None
  try:
    result = _append_holding(message, _stale)
    if result is None:
      _note_listend_dup_event(stale_unarchived=1)
      return
    _threadsafe_basic_ack(
      delivery_tag, session=session, ack_generation=ack_generation
    )
    _after_archive_ack(result, redelivered)
  except Exception as e:
    if _is_amqp_channel_or_connection_dead(e, ack_channel):
      _request_amqp_full_reconnect(ack_channel, str(e), session=session)
      return
    log_print(
      _error_line(
        "Error processing message; leaving on server", e, _archive_error_kind(e)
      )
    )
    _count_listend(archive_err=int(result is None))
    _note_listend_dup_event(error_nacks=1)
    _threadsafe_basic_nack(
      delivery_tag,
      requeue=True,
      session=session,
      ack_generation=ack_generation,
    )


def _append_holding(
  message: Any, stale: Callable[[], bool]
) -> ArchiveAppendResult | None:
  """
  Append on an archive worker, holding the delivery while the write fails.

  An ``_archive_hold_error`` counts one hold (the first stops consume) and
  retries the same write every ``ARCHIVE_HOLD_RETRY_S``; the hold is
  released before this returns or raises.

  Args:
    message (Any): Monitor payload ``str`` or AMQP ``bytes``.
    stale (Callable[[], bool]): True once the delivery's consume session
      moved on (its ack would be dropped).

  Returns:
    ArchiveAppendResult | None: The append, or None when the delivery went
    stale (checked before the first try and between retries) or the
    archive pool stopped while it was held.

  Raises:
    Exception: An append error that is not an archive hold error.

  Examples:
    >>> _append_holding(b"x", lambda: True) is None
    True
  """
  held = False
  try:
    while not stale() and not (held and _archive_pool_stop.is_set()):
      try:
        return append_monitor_payload_to_archive(message)
      except Exception as exc:
        if not _archive_hold_error(exc):
          raise
        if held:
          _log_archive_hold_waiting()
        else:
          held = True
          _archive_hold_enter(exc)
      _archive_pool_stop.wait(ARCHIVE_HOLD_RETRY_S)
    return None
  finally:
    if held:
      _archive_hold_exit()


def _archive_reorder_sort_key(
  unix_second: int | None,
  is_dollar: bool,
  recv_seq: int,
) -> tuple[int, int, int]:
  """
  Return heap order: unix second, ``$`` before digit, then receive seq.

  Args:
    unix_second (int | None): Peeked sample timestamp, or None.
    is_dollar (bool): True when the payload is a ``$`` rotation.
    recv_seq (int): Per-worker receive sequence for stable ties.

  Returns:
    tuple[int, int, int]: Sort key for ``heapq``.

  Examples:
    >>> _archive_reorder_sort_key(1710000001, True, 0) < (
    ...   _archive_reorder_sort_key(1710000001, False, 1)
    ... )
    True
  """
  return (int(unix_second or 0), 0 if is_dollar else 1, int(recv_seq))


def _archive_worker_main(worker_idx: int, work_queue: queue.Queue) -> None:
  """
  Host-affine archive thread: optional reorder, archive, threadsafe ack.

  When ``_amqp_consumer_count > 1``, same-host items wait in a small heap
  keyed by ``(unix_second, $ before digit, recv_seq)`` so competing
  consumers cannot invert ``current`` chronology. N=1 and missing
  timestamps flush immediately.

  Args:
    worker_idx (int): Archive worker index (0..N-1).
    work_queue (queue.Queue): Per-worker ``_ArchiveWorkItem`` queue.

  Returns:
    None

  Examples:
    >>> callable(_archive_worker_main)
    True
  """
  set_thread_role(f"archive-{int(worker_idx)}", script_name=LISTEND_SCRIPT)
  recv_seq = itertools.count()
  heaps: dict[str, list] = {}

  def _flush_work(work: _ArchiveWorkItem) -> None:
    """
    Archive one item then decrement in-flight.

    Args:
      work (_ArchiveWorkItem): Queued payload and originating session.

    Returns:
      None

    Examples:
      >>> callable(_flush_work)
      True
    """
    try:
      _archive_and_submit_then_ack(
        work.delivery_tag,
        work.message,
        session=work.session,
        ack_generation=work.ack_generation,
        redelivered=work.redelivered,
      )
    finally:
      _archive_inflight_add(-1)
      with contextlib.suppress(IndexError):
        _archive_done_by_worker[worker_idx] += 1

  def _drain_host(host: str, *, force: bool = False) -> None:
    """
    Flush ready reorder-held items for one host.

    Args:
      host (str): Host token whose heap should drain.
      force (bool): When True, flush the entire heap (shutdown).

    Returns:
      None

    Examples:
      >>> callable(_drain_host)
      True
    """
    heap = heaps.get(host)
    if not heap:
      return
    now = time.monotonic()
    flushed_any = False
    while heap:
      _key, recv_mono, work = heap[0]
      ready = (
        force
        or flushed_any
        or (now - recv_mono) >= _ARCHIVE_REORDER_HOLD_SECONDS
        or len(heap) >= 2
      )
      if not ready:
        break
      heapq.heappop(heap)
      _flush_work(work)
      flushed_any = True
    if not heap:
      heaps.pop(host, None)

  def _drain_all(*, force: bool = False) -> None:
    """
    Drain every per-host reorder heap.

    Args:
      force (bool): When True, flush remaining held items immediately.

    Returns:
      None

    Examples:
      >>> callable(_drain_all)
      True
    """
    for host_key in list(heaps):
      _drain_host(host_key, force=force)

  try:
    while not _archive_pool_stop.is_set():
      try:
        item = work_queue.get(timeout=0.25)
      except queue.Empty:
        _drain_all(force=False)
        continue
      if item is None:
        work_queue.task_done()
        break
      try:
        _archive_inflight_add(1)
        if isinstance(item, _ArchiveWorkItem):
          work = item
        else:
          delivery_tag, message = item
          work = _ArchiveWorkItem(
            delivery_tag=delivery_tag,
            message=message,
            host="",
            unix_second=None,
            is_dollar=False,
            session=None,
            recv_monotonic=time.monotonic(),
          )
        skip_reorder = (
          int(_amqp_consumer_count) <= 1 or work.unix_second is None
        )
        if skip_reorder:
          _flush_work(work)
        else:
          host = work.host or ""
          seq = next(recv_seq)
          key = _archive_reorder_sort_key(work.unix_second, work.is_dollar, seq)
          heapq.heappush(
            heaps.setdefault(host, []),
            (key, work.recv_monotonic, work),
          )
          _drain_host(host, force=False)
      finally:
        with contextlib.suppress(Exception):
          work_queue.task_done()
  finally:
    _drain_all(force=True)
    _release_sticky_archive_writer(unlink_sidecar=True)


def start_listend_archive_pool(n_threads: int | None = None) -> int:
  """
  Start host-affine archive writer threads (idempotent).

  Args:
    n_threads (int | None): Worker count; default from
      ``get_listend_archive_worker_threads`` (2x AMQP consumer count).

  Returns:
    int: Number of archive worker threads started (or already running).

  Examples:
    >>> start_listend_archive_pool(1)  # doctest: +SKIP
  """
  global _archive_pool_started, _archive_pool_n
  with _archive_pool_lock:
    if _archive_pool_started:
      return int(_archive_pool_n)
    n = int(
      n_threads
      if n_threads is not None
      else cfg.get_listend_archive_worker_threads()
    )
    n = max(1, n)
    _archive_pool_stop.clear()
    _archive_queues.clear()
    _archive_threads.clear()
    _archive_done_by_worker[:] = [0] * n
    for i in range(n):
      q: queue.Queue = queue.Queue()
      t = Thread(
        target=_archive_worker_main,
        args=(i, q),
        name=f"listend-archive-{i}",
        daemon=True,
      )
      _archive_queues.append(q)
      _archive_threads.append(t)
      t.start()
    _archive_pool_n = n
    _archive_pool_started = True
    log_print(
      f"listend archive pool started threads={n}",
      flush=True,
    )
    return n


def stop_listend_archive_pool(*, join_timeout: float = 15.0) -> None:
  """
  Stop archive workers and drain queues (best-effort).

  Args:
    join_timeout (float): Seconds to wait for each worker join.

  Returns:
    None

  Examples:
    >>> stop_listend_archive_pool()
  """
  global _archive_pool_started, _archive_pool_n
  with _archive_pool_lock:
    if not _archive_pool_started:
      return
    _archive_pool_stop.set()
    for q in _archive_queues:
      with contextlib.suppress(Exception):
        q.put_nowait(None)
    deadline = time.monotonic() + max(0.1, float(join_timeout))
    for t in _archive_threads:
      remaining = deadline - time.monotonic()
      if remaining <= 0:
        break
      with contextlib.suppress(Exception):
        t.join(timeout=remaining)
    _archive_queues.clear()
    _archive_threads.clear()
    _archive_pool_n = 0
    _archive_pool_started = False


def _dispatch_to_archive_pool(
  delivery_tag: Any,
  message: Any,
  host: str,
  *,
  session: _AmqpConsumeSession | None = None,
  unix_second: int | None = None,
  is_dollar: bool = False,
  redelivered: bool = False,
) -> None:
  """
  Put an ``_ArchiveWorkItem`` on the host-affine archive queue.

  Args:
    delivery_tag (Any): AMQP delivery tag.
    message (Any): Raw AMQP body bytes (or ``str`` in tests).
    host (str): Host token for affine index.
    session (_AmqpConsumeSession | None): Originating consume session.
    unix_second (int | None): Peeked sample unix second, or None.
    is_dollar (bool): True when the payload is a ``$`` rotation.
    redelivered (bool): AMQP ``redelivered`` flag of the delivery.

  Returns:
    None

  Examples:
    >>> callable(_dispatch_to_archive_pool)
    True
  """
  from hpcperfstats.dbload.lib.listend_db_ingest import (
    host_affine_worker_index,
  )

  n = max(1, int(_archive_pool_n) if _archive_pool_n else 1)
  idx = host_affine_worker_index(host, n)
  if session is not None:
    ack_generation = int(session.generation)
  else:
    ack_generation = int(_amqp_connection_generation)
  _archive_queues[idx].put(
    _ArchiveWorkItem(
      delivery_tag=delivery_tag,
      message=message,
      host=host,
      unix_second=unix_second,
      is_dollar=bool(is_dollar),
      session=session,
      recv_monotonic=time.monotonic(),
      ack_generation=ack_generation,
      redelivered=redelivered,
    )
  )


def on_message(
  channel: Any,
  method_frame: Any,
  _header_frame: Any,
  body: Any,
) -> None:
  """
  Consume callback: pause-check, then host-affine archive dispatch (or sync).

  When the archive pool is running, peek host from the AMQP bytes, enqueue
  ``(delivery_tag, payload_bytes)``, and return without archive/ack on this
  thread. Archive workers perform durable append -> threadsafe ack ->
  best-effort DB submit. Without a started pool (unit tests), process
  synchronously on this thread.

  When live DB ingest is on and backpressure mode is ``pause``, high-watermark
  queues stop consuming until the resume watermark; the delivery in hand is
  still archived and acked. Mode ``drop`` (default) keeps consuming,
  shedding live DB enqueue.

  Below the archive space floor (``_space_pause_active``) the consumer
  stops the same way: the listend floor is far above the hard reserve, so
  the deliveries already here still fit.

  On the sync path an archive write error only an operator clears holds
  the delivery on this I/O thread (``_amqp_tls.held``) and stops
  consuming; ``_wait_for_consume_resume`` retries the write.

  Args:
    channel (Any): Pika channel delivering the message.
    method_frame (Any): Method frame with ``delivery_tag``.
    _header_frame (Any): Unused AMQP header frame.
    body (Any): Raw message body bytes.

  Returns:
    None

  Examples:
    >>> callable(on_message)
    True
  """
  delivery_tag = getattr(method_frame, "delivery_tag", None)
  redelivered = bool(getattr(method_frame, "redelivered", False))
  _count_listend(consumed=1)
  result = None
  try:
    payload = (
      body
      if isinstance(body, (bytes, bytearray))
      else _coerce_monitor_payload(body)
    )
    pool = _live_db_ingest_pool_active()
    if pool is not None and _listend_db_backpressure_mode_is_pause():
      from hpcperfstats.dbload.lib.listend_db_ingest import (
        parse_monitor_payload_archive_hint,
      )

      try:
        peek_host, _ts, _dollar = parse_monitor_payload_archive_hint(payload)
      except Exception:
        peek_host = ""
      if pool.should_pause_consume() or (
        peek_host and not pool.can_enqueue(peek_host, payload)
      ):
        _request_db_backpressure_pause(channel)

    if _space_pause_active():
      with contextlib.suppress(Exception):
        channel.stop_consuming()

    if _archive_pool_started and _archive_queues:
      from hpcperfstats.dbload.lib.listend_db_ingest import (
        parse_monitor_payload_archive_hint,
      )

      host, unix_second, is_dollar = parse_monitor_payload_archive_hint(payload)
      _dispatch_to_archive_pool(
        delivery_tag,
        payload,
        host,
        session=_current_amqp_session(),
        unix_second=unix_second,
        is_dollar=is_dollar,
        redelivered=redelivered,
      )
      return

    # Sync path (tests / pool not started): archive -> ack -> submit.
    result = _append_or_hold_on_io_thread(
      channel, delivery_tag, payload, redelivered
    )
    if result is None:
      return
    channel.basic_ack(delivery_tag=delivery_tag)
    _count_listend(acked=1)
    _after_archive_ack(result, redelivered)
  except Exception as e:
    _nack_after_archive_error(channel, delivery_tag, e, archived=result)


def _append_or_hold_on_io_thread(
  channel: Any, delivery_tag: Any, payload: Any, redelivered: bool
) -> ArchiveAppendResult | None:
  """
  Append on the consume I/O thread; hold the delivery on a hold error.

  A held delivery goes on ``_amqp_tls.held`` and this consumer stops;
  ``_wait_for_consume_resume`` retries it.

  Args:
    channel (Any): Pika channel that delivered the message.
    delivery_tag (Any): Delivery tag.
    payload (Any): Monitor payload bytes.
    redelivered (bool): AMQP ``redelivered`` flag.

  Returns:
    ArchiveAppendResult | None: The append, or None when held.

  Raises:
    Exception: An append error that is not an archive hold error.

  Examples:
    >>> callable(_append_or_hold_on_io_thread)
    True
  """
  try:
    return append_monitor_payload_to_archive(payload)
  except Exception as exc:
    if not _archive_hold_error(exc):
      raise
    held = getattr(_amqp_tls, "held", None) or []
    held.append((channel, delivery_tag, payload, redelivered))
    _amqp_tls.held = held
    _archive_hold_enter(exc)
  with contextlib.suppress(Exception):
    channel.stop_consuming()
  return None


def _nack_after_archive_error(
  channel: Any, delivery_tag: Any, exc: BaseException, *, archived: Any
) -> None:
  """
  Log a failed delivery; nack it with requeue after ``ERROR_NACK_DELAY_S``.

  Runs on the delivery's I/O thread. Never acks. A dead channel cannot nack; it asks for a reconnect instead.

  Args:
    channel (Any): Pika channel that delivered the message.
    delivery_tag (Any): Delivery tag, or None.
    exc (BaseException): The failure.
    archived (Any): The archive append result when the append succeeded
      and a later step failed, else None or False.

  Returns:
    None

  Examples:
    >>> callable(_nack_after_archive_error)
    True
  """
  if _is_amqp_channel_or_connection_dead(exc, channel):
    _request_amqp_full_reconnect(channel, str(exc))
    return
  log_print(
    _error_line(
      "Error processing message; leaving on server",
      exc,
      _archive_error_kind(exc),
    )
  )
  _count_listend(archive_err=int(not archived))
  _note_listend_dup_event(error_nacks=1)
  if delivery_tag is None or not hasattr(channel, "basic_nack"):
    return

  def _nack() -> None:
    """
    Nack the delivery unless its channel closed during the delay.

    Returns:
      None

    Examples:
      >>> callable(_nack)
      True
    """
    if getattr(channel, "is_closed", False):
      return
    try:
      channel.basic_nack(delivery_tag=delivery_tag, requeue=True)
    except Exception as nack_err:
      if DEBUG:
        log_print(f"Failed to nack message after processing error: {nack_err}")
      if _is_amqp_channel_or_connection_dead(nack_err, channel):
        _request_amqp_full_reconnect(channel, str(nack_err))

  _call_after_nack_delay(getattr(channel, "connection", None), _nack)


def _consume_window_totals(now: float) -> tuple[int, int, int]:
  """
  Count in-window consumed messages, unlinks, and sealed unlink bytes.

  Entries are unix timestamps recorded after a durable archive append.

  Args:
    now (float): Unix time used as the window end.

  Returns:
    tuple[int, int, int]: ``(messages, unlinks, unlink_bytes)`` for events
    at or after ``now - MESSAGE_WINDOW_SECONDS``.

  Examples:
    >>> n, u, b = _consume_window_totals(1_000_000.0)
    >>> n >= 0 and u >= 0 and b >= 0
    True
  """
  cutoff_10 = now - MESSAGE_WINDOW_SECONDS
  with _timestamps_lock:
    count_last_10 = sum(1 for ts in _message_timestamps if ts >= cutoff_10)
    unlink_count_last_10 = 0
    unlink_bytes_last_10 = 0
    for ts, nbytes in _unlink_events:
      if ts >= cutoff_10:
        unlink_count_last_10 += 1
        unlink_bytes_last_10 += nbytes
  return count_last_10, unlink_count_last_10, unlink_bytes_last_10


def _emit_idle_monitor_report(now: float) -> None:
  """
  Log one 10-minute consume/queue/unlink status line when the window elapsed.

  Also emits the ``listend dup_samples`` summary for the same window when
  any duplicate or requeue counter is non-zero.

  Args:
    now (float): Unix time of this idle-monitor sample.

  Returns:
    None

  Examples:
    >>> callable(_emit_idle_monitor_report)
    True
  """
  global _last_idle_report_time
  if (
    _last_idle_report_time is not None
    and (now - _last_idle_report_time) < MESSAGE_WINDOW_SECONDS
  ):
    return

  count_last_10, unlink_count_last_10, unlink_bytes_last_10 = (
    _consume_window_totals(now)
  )
  avg_unlink_bytes = (
    unlink_bytes_last_10 // unlink_count_last_10
    if unlink_count_last_10 > 0
    else 0
  )

  queue_depth = _get_rmq_queue_depth_for_monitor()

  db_suffix = ""
  try:
    from hpcperfstats.dbload.lib.listend_db_ingest import (
      get_listend_db_ingest_pool,
    )

    pool = get_listend_db_ingest_pool()
    if pool is not None and pool.enabled and pool._started:
      db_suffix = "; " + pool.format_idle_monitor_suffix()
  except Exception:
    pass

  archive_suffix = ""
  with contextlib.suppress(Exception):
    archive_suffix = _format_listend_idle_archive_suffix()

  log_print(
    f"Messages consumed in the last 10 minutes: {count_last_10}; messages waiting to be consumed: {queue_depth}; current file unlinks (last 10 minutes): {unlink_count_last_10}; unlink_bytes_last_10={unlink_bytes_last_10}; average unlink file size: {avg_unlink_bytes} bytes{db_suffix}{archive_suffix}"
  )
  _emit_listend_dup_summary()

  _last_idle_report_time = now


def _busy_idle_s(family: str, done: int, busy: bool, now: float) -> int:
  """
  Return seconds a family's done count has not moved while it had work.

  The census thread is the only caller; it keeps the last count and the
  time it moved per family in ``_census_progress``. A family with no work
  reads 0.

  Args:
    family (str): Key such as ``archive-3`` or ``db``.
    done (int): The family's completed-work count now.
    busy (bool): Whether the family has queued work now.
    now (float): Monotonic now.

  Returns:
    int: Whole seconds since the count last moved while busy.

  Examples:
    >>> _busy_idle_s("doctest", 1, True, 10.0)
    0
    >>> _busy_idle_s("doctest", 1, True, 70.0)
    60
  """
  last_done, since = _census_progress.get(family, (done, now))
  if done != last_done or not busy:
    since = now
  _census_progress[family] = (done, since)
  return int(now - since)


def _listend_census_line(now: float | None = None) -> str:
  """
  Return the 60 s ``listend census`` line; reads state, changes none.

  Never calls ``format_idle_monitor_suffix`` (that resets the flush window
  and respawns DB threads).

  Args:
    now (float | None): Monotonic now (tests inject).

  Returns:
    str: ``listend census uptime_s= census_gap_s=`` then the totals since
      boot (``<name>_total=``), ``consuming=k/n``,
      ``alive=consume:k/n,archive:k/n,db:k/n``,
      ``busy_idle_s=consume:s,archive:s,db:s`` and the ages
      ``recent_host_idle_s= last_msg_age_s= last_rotate_age_s=`` (``-``
      before the first event), then ``broker_policy=`` (``ok`` /
      ``missing`` from the last delivery-limit policy check, ``-`` before
      one), ``space_paused_s=`` and ``hold_paused_s=`` (0 while consuming)
      and the ``spool_*`` tokens (``_spool_census_tokens``).

  Examples:
    >>> _listend_census_line().startswith("listend census uptime_s=")
    True
  """
  now = time.monotonic() if now is None else float(now)
  with _listend_dup_stats_lock:
    totals = dict(_listend_totals)
    last = dict(_listend_last_mono)
  pool = _live_db_ingest_pool_active()
  db = pool.snapshot_counters() if pool is not None else {}
  db_threads = list(getattr(pool, "_workers", ())) if pool is not None else []
  db_n = int(pool.pool_processes) if pool is not None else 0
  sessions = list(_amqp_sessions)
  consuming = sum(s.attach_monotonic is not None for s in sessions)
  archive_alive = sum(t.is_alive() for t in list(_archive_threads))
  archive_n = int(_archive_pool_n) if _archive_pool_started else 0
  archive_idle = max(
    (
      _busy_idle_s(f"archive-{i}", done, q.qsize() > 0, now)
      for i, (done, q) in enumerate(
        zip(list(_archive_done_by_worker), list(_archive_queues), strict=False)
      )
    ),
    default=0,
  )
  consume_idle = _busy_idle_s("consume", totals["consumed"], consuming > 0, now)
  db_idle = _busy_idle_s(
    "db",
    int(db.get("db_ok", 0)) + int(db.get("db_err", 0)),
    int(db.get("db_queue_depth", 0)) > 0,
    now,
  )

  def _age(name: str) -> str:
    """
    Return whole seconds since total ``name`` last rose, or ``-``.

    Args:
      name (str): A ``_LISTEND_TOTAL_KEYS`` name.

    Returns:
      str: Age in seconds, or ``-`` before the first event.

    Examples:
      >>> callable(_age)
      True
    """
    return str(int(now - last[name])) if name in last else "-"

  def _since_s(start: float | None) -> int:
    """
    Return whole seconds since a pause began, 0 when there is none.

    Args:
      start (float | None): Monotonic start of the pause, or None.

    Returns:
      int: Seconds.

    Examples:
      >>> callable(_since_s)
      True
    """
    return 0 if start is None else max(0, int(now - start))

  counts = " ".join(f"{k}_total={totals[k]}" for k in _LISTEND_TOTAL_KEYS)
  return (
    f"listend census {census_clock_tokens(now)} {counts}"
    f" db_ok_total={int(db.get('db_ok', 0))}"
    f" db_err_total={int(db.get('db_err', 0))}"
    f" db_parse_err_total={int(db.get('parse_err', 0))}"
    f" db_drop_total={int(db.get('queue_drops', 0))}"
    f" consuming={consuming}/{len(sessions)}"
    f" alive=consume:{alive_amqp_consumer_count()}/"
    f"{len(_amqp_consumer_threads)},archive:{archive_alive}/{archive_n},"
    f"db:{sum(t.is_alive() for t in db_threads)}/{db_n}"
    f" busy_idle_s=consume:{consume_idle},archive:{archive_idle},db:{db_idle}"
    f" recent_host_idle_s={_age('valkey_write')}"
    f" last_msg_age_s={_age('consumed')}"
    f" last_rotate_age_s={_age('rotate')}"
    f" broker_policy={_broker_policy_state}"
    f" space_paused_s={_since_s(_space_pause_since)}"
    f" hold_paused_s={_since_s(_archive_hold_since)}"
    f" {_spool_census_tokens()}"
  )


def _idle_monitor() -> None:
  """
  Log the 60 s census and the 10-minute consume and queue-depth line.

  Wakes every IDLE_CHECK_INTERVAL seconds and logs one ``listend census``
  line per wake; the consume line logs once per MESSAGE_WINDOW_SECONDS
  window. The census goes first, so a slow broker probe in the 10-minute
  line shows as ``census_gap_s`` on the next census. A missing broker
  policy is checked again here, since a stable consumer never rebinds.

  Returns:
    None

  Examples:
    >>> callable(_idle_monitor)
    True
  """
  set_thread_role("idle-monitor", script_name=LISTEND_SCRIPT)
  while not _idle_monitor_stop_event.is_set():
    time.sleep(IDLE_CHECK_INTERVAL)
    if _idle_monitor_stop_event.is_set():
      break
    try:
      log_print(_listend_census_line(), flush=True)
      _publish_spool_report()
    except Exception as exc:
      log_print(f"listend census census_error={type(exc).__name__}")
    if _broker_policy_state == "missing":
      _apply_ingest_delivery_limit_policy(cfg.get_rmq_queue())
    _emit_idle_monitor_report(time.time())


def _stop_amqp_consumer_sessions(*, join_timeout: float = 15.0) -> None:
  """
  Stop competing AMQP consume threads and close their connections.

  Args:
    join_timeout (float): Seconds to wait for each consumer join.

  Returns:
    None

  Examples:
    >>> _stop_amqp_consumer_sessions(join_timeout=0.1)
  """
  global _amqp_consumer_threads, _amqp_sessions
  _idle_monitor_stop_event.set()
  for session in list(_amqp_sessions):
    session.reconnect_requested = True
    conn = session.connection
    ch = session.channel
    if conn is None:
      continue
    try:
      if getattr(conn, "is_closed", False) or getattr(
        conn, "is_closing", False
      ):
        continue
    except Exception:
      continue
    try:
      if hasattr(conn, "add_callback_threadsafe"):
        conn.add_callback_threadsafe(
          lambda c=ch, k=conn: _close_amqp_channel_and_connection_gracefully(
            c, k, stop_consuming=True
          )
        )
    except Exception:
      pass
  deadline = time.monotonic() + max(0.1, float(join_timeout))
  for t in list(_amqp_consumer_threads):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
      break
    with contextlib.suppress(Exception):
      t.join(timeout=remaining)
  _amqp_consumer_threads = []
  _amqp_sessions = []


def _amqp_consumer_main(session: _AmqpConsumeSession) -> None:
  """
  Own one BlockingConnection and consume until stop or process exit.

  Reconnect/541 backoff is local to this thread. Does not close sibling
  consumer connections.

  Args:
    session (_AmqpConsumeSession): Per-consumer connection state.

  Returns:
    None

  Raises:
    KeyboardInterrupt: Re-raised when consume is interrupted.
    SystemExit: Re-raised when the process is asked to exit.
    Exception: Re-raised from the consume loop interrupt path.

  Examples:
    >>> callable(_amqp_consumer_main)
    True
  """
  global _amqp_applied_prefetch
  global _amqp_reconnect_requested
  set_thread_role(
    f"amqp-consumer-{int(session.index)}", script_name=LISTEND_SCRIPT
  )
  session.io_thread_ident = current_thread().ident
  _amqp_tls.session = session
  connection = None
  while not _idle_monitor_stop_event.is_set():
    _log_throttled(_amqp_starting_connection_log, "Starting Connection")
    # A consumer's first bind (generation 0) always logs its attach and
    # prefetch lines; every later bind is a reconnect and is throttled.
    first_bind = session.generation == 0
    parameters = listend_amqp_connection_parameters(cfg.get_rmq_server())
    reconnect_sleep_s = AMQP_RECONNECT_BACKOFF_INITIAL_SECONDS
    channel = None
    try:
      connection = pika.BlockingConnection(parameters)
      channel = connection.channel()
      session.bind(connection, channel)
      if int(_amqp_consumer_count) <= 1:
        set_amqp_connection(connection, channel)
      queue_name = cfg.get_rmq_queue()
      channel = declare_durable_quorum_queue(
        channel,
        queue_name,
        log_fn=log_print
        if first_bind
        else functools.partial(_log_throttled, _amqp_queue_attached_log),
      )
      session.bind(connection, channel)
      if int(_amqp_consumer_count) <= 1:
        set_amqp_connection(connection, channel)
      if session.index == 0:
        _apply_ingest_delivery_limit_policy(queue_name)
        _log_throttled(
          _amqp_startup_depth_log,
          lambda: (
            "Messages waiting to be consumed at startup: "
            f"{_get_rmq_queue_depth_for_monitor()}"
          ),
        )
      prefetch = _listend_qos_prefetch_count()
      channel.basic_qos(prefetch_count=prefetch)
      _amqp_applied_prefetch = prefetch
      frame_max = _negotiated_amqp_frame_max(connection, parameters)
      bind_line = (
        f"listend amqp consumer={session.index} prefetch={prefetch}"
        f" frame_max={frame_max} queue={queue_name}"
      )
      if first_bind:
        log_print(bind_line, flush=True)
      else:
        _log_throttled(_amqp_rebind_log, bind_line)
      consume_start_logged = False
      had_consumer = False
      stagger_done = False
      while not _idle_monitor_stop_event.is_set():
        if _consume_pause_requested(session):
          if not _wait_for_consume_resume(connection):
            break
          if connection.is_closed:
            break
          try:
            prefetch = _listend_qos_prefetch_count()
            channel.basic_qos(prefetch_count=prefetch)
            _amqp_applied_prefetch = prefetch
          except Exception:
            break
          had_consumer = False
        session.pause_stop_requested = False
        if not stagger_done and session.index:
          time.sleep(_AMQP_CONSUME_STAGGER_SECONDS * int(session.index))
          stagger_done = True
        _bind_listend_consume(channel, queue_name, had_consumer=had_consumer)
        had_consumer = True
        if not consume_start_logged:
          log_print("Beginning Consume from queue: " + queue_name)
          consume_start_logged = True
          session.attach_monotonic = time.monotonic()
        try:
          channel.start_consuming()
        except KeyboardInterrupt, SystemExit:
          with contextlib.suppress(Exception):
            channel.stop_consuming()
          raise
        except StreamLostError as e:
          if DEBUG:
            log_print(f"RabbitMQ stream lost while consuming: {e}")
          _maybe_reset_amqp_reconnect_backoff_after_stable_consume(session)
          reconnect_sleep_s = _apply_amqp_reconnect_backoff(session)
          break
        except AttributeError as e:
          msg = str(e)
          if "NoneType" in msg and "poll" in msg:
            if DEBUG:
              log_print(
                f"RabbitMQ connection poller torn down during consume: {e}"
              )
            _maybe_reset_amqp_reconnect_backoff_after_stable_consume(session)
            reconnect_sleep_s = _apply_amqp_reconnect_backoff(session)
          else:
            log_print(
              f"Error while consuming from RabbitMQ: {_format_amqp_consume_error(e)}"
            )
          break
        except Exception as e:
          if is_quorum_consume_setup_error(e):
            _log_throttled(
              _amqp_consume_setup_log,
              f"AMQP quorum consume-setup timeout (541): {e}",
            )
          elif is_amqp_peer_reset_reconnect_error(e):
            log_print(f"AMQP peer reset / stream lost during consume: {e}")
          else:
            log_print(
              f"Error while consuming from RabbitMQ: {_format_amqp_consume_error(e)}"
            )
          if should_use_amqp_exponential_reconnect_backoff(e):
            _maybe_reset_amqp_reconnect_backoff_after_stable_consume(session)
            reconnect_sleep_s = _apply_amqp_reconnect_backoff(session)
          break
        if _consume_pause_requested(session):
          continue
        if session.reconnect_requested:
          session.reconnect_requested = False
          _maybe_reset_amqp_reconnect_backoff_after_stable_consume(session)
          reconnect_sleep_s = _apply_amqp_reconnect_backoff(session)
        else:
          _maybe_reset_amqp_reconnect_backoff_after_stable_consume(session)
        break
    except KeyboardInterrupt, SystemExit:
      log_print("Shutting down listend daemon on user request")
      break
    except Exception as e:
      _log_amqp_outer_loop_error(e)
      _maybe_reset_amqp_reconnect_backoff_after_stable_consume(session)
      if should_use_amqp_exponential_reconnect_backoff(e):
        reconnect_sleep_s = _apply_amqp_reconnect_backoff(session)
    finally:
      session.bind(None, None)
      if int(_amqp_consumer_count) <= 1:
        clear_amqp_connection()
        _amqp_reconnect_requested = False
      _close_amqp_channel_and_connection_gracefully(channel, connection)
      session.reconnect_requested = False
      session.attach_monotonic = None
    if _idle_monitor_stop_event.is_set():
      break
    time.sleep(reconnect_sleep_s)


def main() -> None:
  """
  Run this module's command-line entrypoint.

  Once the single-instance flock is held, ``LISTEND_LAST_EXIT`` records
  ``running``, ``stopping`` when teardown starts after SIGTERM, and
  ``exited`` with the code and reason after teardown. A process that exits
  on ``listend is already running`` writes no record. No consumer thread
  starts before the broker accepts a connection (``_wait_for_amqp_broker``);
  the ``BOOT_READY_WAIT_S`` window starts after that. A rejected
  ``archive_space_low_pct`` ends startup before any work.

  Returns:
    None

  Raises:
    ValueError: From ``validate_archive_space_settings``.
    Exception: Raised when ``main`` hits a ``Exception`` failure path.
    SystemExit: Code 143 after the teardown when SIGTERM was received.

  Examples:
    >>> main()  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.process_title import set_daemon_process_title
  from hpcperfstats.dbload.lib.python_abi_startup_log import (
    log_python_abi_startup,
  )

  set_daemon_process_title(name="listend.py", role="main")
  log_python_abi_startup()
  cfg.validate_archive_space_settings()
  from hpcperfstats.dbload.lib.pg_slot_budget import (
    log_pg_slot_budget_if_needed,
  )

  log_pg_slot_budget_if_needed(
    log_fn=lambda message: log_print(message, flush=True)
  )
  global _idle_thread_started
  global _recent_host_worker_thread_started
  global _amqp_consumer_count
  global _amqp_consumer_threads
  global _amqp_sessions
  sigterm_received = {"value": False}

  def _sigterm_handler(signum: Any, frame: Any) -> None:
    """
    Record SIGTERM and stop the idle monitor; ``main`` exits 143 after teardown.

    Flag-only: raising here would let the main loop swallow the exit and a
    second SIGTERM abort the ``finally`` teardown.

    Args:
      signum (Any): Signal number (``signal.signal`` handler contract).
      frame (Any): Interrupted stack frame (unused).

    Returns:
      None

    Examples:
      >>> _sigterm_handler(None, None)  # doctest: +SKIP
    """
    sigterm_received["value"] = True
    _idle_monitor_stop_event.set()

  previous_sigterm_handler = signal.getsignal(signal.SIGTERM)
  signal.signal(signal.SIGTERM, _sigterm_handler)
  last_exit: LastExitRecorder | None = None
  exit_exc: BaseException | None = None
  try:
    lock_path = os.path.join(
      os.path.dirname(os.path.realpath(__file__)), "listend_lock"
    )
    with open(lock_path, "w") as fd:
      try:
        flock(fd, LOCK_EX | LOCK_NB)
      except OSError:
        log_print("listend is already running")
        sys.exit()
      last_exit = LastExitRecorder(
        cfg.get_archive_dir_path(), LISTEND_LAST_EXIT
      )
      last_exit.begin()

      if not _idle_thread_started:
        idle_thread = Thread(target=_idle_monitor, daemon=True)
        idle_thread.start()
        _idle_thread_started = True
      if not _recent_host_worker_thread_started:
        recent_host_thread = Thread(target=_recent_host_worker, daemon=True)
        recent_host_thread.start()
        _recent_host_worker_thread_started = True

      try:
        from hpcperfstats.dbload.lib.listend_db_ingest import (
          start_listend_db_ingest_pool,
        )

        start_listend_db_ingest_pool()
      except Exception as pool_err:
        log_print(
          _error_line(
            "Failed to start listend db ingest pool",
            pool_err,
            "db_pool_start_failed",
          )
        )
      if sigterm_received["value"]:
        return

      try:
        start_listend_archive_pool()
      except Exception as arch_err:
        log_print(
          _error_line(
            "Failed to start listend archive pool",
            arch_err,
            "archive_pool_start_failed",
          )
        )
      if sigterm_received["value"] or not _wait_for_amqp_broker():
        return

      n = max(1, int(cfg.get_listend_amqp_consumer_count()))
      _amqp_consumer_count = n
      _amqp_consumer_threads = []
      _amqp_sessions = []
      log_print(f"listend amqp consumers={n}", flush=True)
      for i in range(n):
        session = _AmqpConsumeSession(i)
        _amqp_sessions.append(session)
        t = Thread(
          target=_amqp_consumer_main,
          args=(session,),
          name=f"listend-amqp-{i}",
          daemon=True,
        )
        _amqp_consumer_threads.append(t)
        t.start()
      boot_ready_deadline = time.monotonic() + BOOT_READY_WAIT_S
      try:
        while not _idle_monitor_stop_event.wait(0.5):
          if boot_ready_deadline is None:
            continue
          consuming = sum(
            s.attach_monotonic is not None for s in _amqp_sessions
          )
          if consuming >= n or time.monotonic() >= boot_ready_deadline:
            log_print(
              _format_listend_boot_ready_line(last_exit, consuming, n),
              flush=True,
            )
            boot_ready_deadline = None
      except KeyboardInterrupt:
        pass
      log_print("Shutting down listend daemon on user request")
  except BaseException as exc:
    exit_exc = exc
    raise
  finally:
    if last_exit is not None and sigterm_received["value"]:
      last_exit.mark_stopping("SIGTERM")
    _idle_monitor_stop_event.set()
    _recent_host_worker_stop_event.set()
    with contextlib.suppress(Exception):
      _stop_amqp_consumer_sessions()
    with contextlib.suppress(Exception):
      stop_listend_archive_pool()
    try:
      from hpcperfstats.dbload.lib.listend_db_ingest import (
        stop_listend_db_ingest_pool,
      )

      stop_listend_db_ingest_pool()
    except Exception:
      pass
    clear_amqp_connection()
    if sigterm_received["value"]:
      send_sigchld_to_parent()
    signal.signal(signal.SIGTERM, previous_sigterm_handler)
    if last_exit is not None:
      code, reason = _listend_exit_code(exit_exc, sigterm_received["value"])
      last_exit.mark_exited(
        code,
        reason,
        error_type=type(exit_exc).__name__ if code == 1 else None,
      )
      last_exit.close()
    if sigterm_received["value"]:
      raise SystemExit(143)


if __name__ == "__main__":
  main()

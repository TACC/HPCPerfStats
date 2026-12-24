"""Every listend log line and token the listend smoke checks read.

One row per line or token: ``id``, a regex with named groups, the doc anchor
in ``docs/reference/listend-state-machine.md`` that explains it, the tiers
that use it and the record kind it gives a parsed line. ``logparse``
classifies lines from this table, so renaming a log line is a one-row edit
here; a line or token removed from the code moves its literal to
``REMOVED_LINES`` so the drift test proves no doc or rule still greps it.

Drift rules (``hpcperfstats/tests/test_listend_smoke_signatures.py``):

- ``origin="code"``: ``literal`` appears in ``hpcperfstats/listend.py``,
  ``hpcperfstats/dbload/lib/listend_db_ingest.py``, a
  ``hpcperfstats/dbload/lib/daemon_*.py`` module or a module named in
  ``modules``.
- ``origin="external"``: text from the broker or pika; ``note`` says which.
  The ``BROKER-BOOT-*`` rows are rabbitmq container log text that
  ``tests/run_daemon_smoke.sh`` counts with the same literals.
- ``literal`` is a substring of every line ``regex`` matches (the parser
  tests it before running the regex), and ``example`` matches ``regex``.

The row type and the ``line`` / ``tokens`` builders are
``smoke_core.signature``'s. Checks read a line's named groups by running the
row's ``pattern`` on the record message (``group``).

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  LD (str): listend state machine reference, checkout-relative.
  WATCHER_MARK (str): Text every rabbitmq-watcher line carries (the
    watcher logs under its own script prefix, so the driver's listend
    record filter drops it; ``checks`` reads those lines separately).
  SIGNATURES (tuple[Signature, ...]): The table.
  SIG (dict[str, Signature]): ``SIGNATURES`` by id.
  REMOVED_LINES (tuple[str, ...]): Literals of lines or tokens taken out of
    the code; no doc, rule or signature may contain them.
"""

from __future__ import annotations

import re
from dataclasses import replace

from smoke_core.logparse import Record
from smoke_core.signature import Signature, line, tokens

LD = "docs/reference/listend-state-machine.md"
WATCHER_MARK = "[rabbitmq-watcher]"

_STEPS = f"{LD}#section-1-message-steps"
_BOOT = f"{LD}#section-2-boot-and-exit"
_LINES = f"{LD}#section-3-operator-log-lines"
_PYTHON_ABI = "hpcperfstats/dbload/lib/python_abi_startup_log.py"
_CENSUS = f"{LD}#section-4-listend-census"
_ERRORS = f"{LD}#section-5-error-and-broker-lines"
_HOLD = f"{LD}#archive-hold"
_POLICY = f"{LD}#broker-delivery-limit"
_SPACE = f"{LD}#space-pause"
_INGEST = "hpcperfstats/dbload/lib/listend_db_ingest.py"
_QUORUM = "hpcperfstats/lib/rmq_quorum_queue.py"
_WATCHER = "hpcperfstats/rabbitmq_watcher.py"

SIGNATURES: tuple[Signature, ...] = (
  line(
    "BOOT-READY",
    "boot_ready",
    "listend boot_ready ",
    _LINES,
    example="listend boot_ready pid=7 process_id=a build=x abi=cp314t gil=0"
    " queue=stats consumers=16 consuming=16/16 prefetch=32"
    " archive_threads=32 db_ingest=off db_workers=0 backpressure=drop"
    " valkey=ok previous_exit=clean exit_code=143 exit_reason=shutdown"
    " drain_s=4.200",
  ),
  *tokens(
    "BOOT-READY",
    (
      "pid",
      "build",
      "queue",
      "consumers",
      "consuming",
      "prefetch",
      "archive_threads",
      "db_ingest",
      "codon_parse",
      "backpressure",
      "valkey",
      "previous_exit",
      "exit_code",
      "exit_reason",
    ),
    _LINES,
  ),
  line(
    "PYTHON-ABI",
    "other",
    "python_abi executable=",
    _BOOT,
    example="python_abi executable=/opt/python3.14t/bin/python"
    " Py_GIL_DISABLED=1 sys._is_gil_enabled=false psycopg_impl=c",
    modules=(_PYTHON_ABI,),
  ),
  *(
    replace(sig, modules=(_PYTHON_ABI,))
    for sig in tokens("PYTHON-ABI", ("Py_GIL_DISABLED", "psycopg_impl"), _BOOT)
  ),
  line(
    "THREAD-START",
    "thread_start",
    "listend thread_start role=",
    _LINES,
    example="listend thread_start role=archive-N",
  ),
  *tokens("THREAD-START", ("role",), _LINES),
  line(
    "CENSUS",
    "census",
    "listend census uptime_s=",
    _CENSUS,
    example="listend census uptime_s=120 census_gap_s=60.0 consumed_total=9",
  ),
  *tokens(
    "CENSUS",
    (
      "uptime_s",
      "census_gap_s",
      "consumed_total",
      "archived_total",
      "acked_total",
      "nack_error_total",
      "archive_hold_total",
      "space_pause_total",
      "dup_skipped_total",
      "stale_unarchived_total",
      "rotate_total",
      "archive_err_total",
      "valkey_write_total",
      "valkey_drop_total",
      "db_submit_total",
      "reconnect_total",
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
      "spool_fallback_n",
      "spool_dropped",
    ),
    _CENSUS,
  ),
  line(
    "CENSUS-ERROR",
    "error",
    "listend census census_error=",
    _LINES,
    example="listend census census_error=KeyError",
  ),
  line(
    "STATUS",
    "status",
    "Messages consumed in the last 10 minutes: ",
    _LINES,
    regex=(
      r"Messages consumed in the last 10 minutes: (?P<consumed>\d+);"
      r" messages waiting to be consumed: (?P<waiting>\d+|n/a);"
      r" current file unlinks \(last 10 minutes\): (?P<unlinks>\d+)"
    ),
    example="Messages consumed in the last 10 minutes: 4063; messages"
    " waiting to be consumed: 426; current file unlinks (last 10 minutes):"
    " 3; unlink_bytes_last_10=9 average unlink file size: 3 bytes;"
    " archive_q_depth=497 inflight=179; amqp_consumers=16 prefetch=32",
  ),
  *tokens(
    "STATUS",
    (
      "archive_q_depth",
      "inflight",
      "queue_drops",
      "pause_enters",
      "pause_s",
      "paused",
      "schema_miss",
      "db_err",
      "flush_elapsed_max_s",
    ),
    _LINES,
  ),
  line(
    "DUP-SAMPLES",
    "other",
    "listend dup_samples ",
    _LINES,
    example="listend dup_samples skipped=36 redelivered=36 fresh=0"
    " trimmed_msgs=0 skipped_bytes=1 hosts=3 stale_unarchived=77"
    " stale_acks=12 error_nacks=0",
  ),
  *tokens("DUP-SAMPLES", ("skipped", "stale_unarchived"), _LINES),
  line(
    "DB-DISABLED",
    "other",
    "listend db ingest disabled; skipping live DB pool",
    _STEPS,
    modules=(_INGEST,),
  ),
  line(
    "DB-POOL-STARTED",
    "other",
    "listend db ingest pool started workers=",
    _STEPS,
    example="listend db ingest pool started workers=32",
  ),
  line(
    "DB-QUEUE-CLIPPED",
    "warn",
    "listend db ingest queue_max_gb clipped to 8.0 GiB",
    _ERRORS,
  ),
  line(
    "ARCHIVE-POOL-STARTED",
    "other",
    "listend archive pool started threads=",
    _STEPS,
    regex=r"listend archive pool started threads=(?P<threads>\d+)",
    example="listend archive pool started threads=32",
  ),
  line(
    "AMQP-CONSUMERS",
    "other",
    "listend amqp consumers=",
    _STEPS,
    regex=r"listend amqp consumers=(?P<n>\d+)",
    example="listend amqp consumers=16",
  ),
  line(
    "AMQP-CONSUMER",
    "other",
    "listend amqp consumer=",
    _STEPS,
    regex=r"listend amqp consumer=(?P<index>\d+)",
    example="listend amqp consumer=3 prefetch=32 frame_max=131072 queue=q",
  ),
  *tokens("AMQP-CONSUMER", ("frame_max", "suppressed_n"), _STEPS),
  line(
    "STARTING-CONNECTION",
    "other",
    "Starting Connection",
    _STEPS,
    example="Starting Connection suppressed_n=15",
  ),
  *tokens("STARTING-CONNECTION", ("suppressed_n",), _STEPS),
  line(
    "BEGIN-CONSUME",
    "other",
    "ing Consume from queue: ",
    _STEPS,
    regex=r"Begin+ing Consume from queue: ",
    example="Beginning Consume from queue: stats",
    note="images built before 2026-11-27 log Begining (one n)",
  ),
  line(
    "ALREADY-RUNNING",
    "other",
    "listend is already running",
    _BOOT,
  ),
  line(
    "BROKER-WAIT",
    "other",
    "listend broker_wait ",
    _BOOT,
    example="listend broker_wait waited_s=30.2 attempts=31 suppressed_n=29"
    " error_type=AMQPConnectionError error=Connection refused",
  ),
  *tokens(
    "BROKER-WAIT", ("waited_s", "attempts", "suppressed_n", "error_type"), _BOOT
  ),
  line(
    "BROKER-READY",
    "other",
    "listend broker_ready ",
    _BOOT,
    example="listend broker_ready waited_s=84.9 attempts=86",
  ),
  *tokens("BROKER-READY", ("waited_s", "attempts"), _BOOT),
  line(
    "CONNECT-ERROR",
    "error",
    "Error establishing RabbitMQ connection",
    _ERRORS,
    example="Error establishing RabbitMQ connection: x error_type=AMQPError"
    " suppressed_n=15",
  ),
  *tokens("CONNECT-ERROR", ("error_type", "suppressed_n"), _ERRORS),
  line(
    "CONSUME-ERROR",
    "error",
    "Error while consuming from RabbitMQ: ",
    _ERRORS,
    example="Error while consuming from RabbitMQ: (320, 'CONNECTION_FORCED')",
  ),
  line(
    "QUORUM-541",
    "other",
    "AMQP quorum consume-setup timeout (541): ",
    _ERRORS,
    example="AMQP quorum consume-setup timeout (541): (541, 'INTERNAL_ERROR"
    " - timed out consuming from quorum queue') suppressed_n=98",
  ),
  *tokens("QUORUM-541", ("suppressed_n",), _ERRORS),
  line(
    "PEER-RESET",
    "other",
    "AMQP peer reset / stream lost",
    _ERRORS,
    example="AMQP peer reset / stream lost during consume: reset",
  ),
  line(
    "RECONNECT-REQUESTED",
    "other",
    "AMQP reconnect requested (channel/connection dead): ",
    _ERRORS,
  ),
  line(
    "PROCESSING-ERROR",
    "error",
    "Error processing message; leaving on server",
    _ERRORS,
    example="Error processing message; leaving on server: full"
    " error_type=OSError",
  ),
  line(
    "UNKNOWN-DELIVERY-TAG",
    "error",
    "unknown delivery tag",
    _ERRORS,
    example="threadsafe basic_ack failed: (406, 'PRECONDITION_FAILED -"
    " unknown delivery tag 9')",
    note="broker 406 reply text; listend.py also names it",
  ),
  line(
    "ACK-SCHEDULE-FAILED",
    "error",
    "ack failed: ",
    _ERRORS,
    regex=r"(?:threadsafe basic_|add_callback_threadsafe )n?ack failed: ",
    example="add_callback_threadsafe nack failed: closed",
  ),
  line(
    "NACK-AFTER-ERROR-FAILED",
    "error",
    "Failed to nack message after processing error: ",
    _ERRORS,
  ),
  line(
    "QUEUE-DEPTH-FAILED",
    "warn",
    "Failed to get queue depth",
    _ERRORS,
    example="Failed to get queue depth via management API: timeout",
  ),
  line(
    "DB-WORKER-RESPAWN",
    "error",
    "listend db ingest worker dead; respawning index=",
    _ERRORS,
    example="ERROR: listend db ingest worker dead; respawning index=3",
  ),
  line(
    "DB-SUBMIT-FAILED",
    "error",
    "listend db ingest submit failed host=",
    _ERRORS,
    example="ERROR: listend db ingest submit failed host=c1.x: boom",
  ),
  line(
    "DB-PARSE-FAILED",
    "warn",
    "listend db ingest sample parse failed host=",
    _ERRORS,
    example="WARN: listend db ingest sample parse failed host=c1.x"
    " error_type=RuntimeError error=codon worker EOF suppressed_n=0",
  ),
  line(
    "DB-DROP-STACK",
    "other",
    "listend db ingest drop stack",
    _LINES,
    regex=(
      r"listend db ingest drop stack shard=(?P<shard>\d+)"
      r" qsize=(?P<qsize>\d+) bytes=(?P<bytes>\d+)"
      r"(?: queued_bytes=(?P<queued_bytes>\d+))? drops=(?P<drops>\d+)"
      r" suppressed_n=(?P<suppressed_n>\d+) n=(?P<n>\d+)"
    ),
    example="listend db ingest drop stack shard=7 qsize=93 bytes=268000000"
    " queued_bytes=8589000000 drops=5812 suppressed_n=4 n=1"
    " threads=listend-db-7"
    " stack=threading.py:373:wait < listend_db_ingest.py:1203:_flush",
  ),
  line(
    "DB-POOL-START-FAILED",
    "error",
    "Failed to start listend db ingest pool",
    _ERRORS,
  ),
  line(
    "ARCHIVE-POOL-START-FAILED",
    "error",
    "Failed to start listend archive pool",
    _ERRORS,
  ),
  line(
    "ACTION-REQUIRED",
    "action_required",
    "ACTION_REQUIRED kind=",
    _LINES,
    regex=r"ACTION_REQUIRED kind=(?P<kind>\S+)",
    example="ACTION_REQUIRED kind=archive_write_failed Error processing"
    " message; leaving on server: full error_type=OSError",
  ),
  line(
    "ARCHIVE-HOLD",
    "other",
    "listend archive hold: consume stopped",
    _HOLD,
    example="ACTION_REQUIRED kind=archive_write_failed listend archive hold:"
    " consume stopped until the archive write succeeds: [Errno 28] No space"
    " left on device error_type=OSError suppressed_n=0",
  ),
  line(
    "ARCHIVE-HOLD-WAITING",
    "other",
    "listend archive hold waiting ",
    _HOLD,
    example="listend archive hold waiting held=3 paused_s=600 retry_s=5"
    " suppressed_n=118",
  ),
  *tokens("ARCHIVE-HOLD-WAITING", ("held", "paused_s"), _HOLD),
  line(
    "ARCHIVE-HOLD-RELEASED",
    "other",
    "listend archive hold released: ",
    _HOLD,
    example="listend archive hold released: consume resumes paused_s=1800"
    " suppressed_n=0",
  ),
  line(
    "SPACE-PAUSE",
    "other",
    "listend space pause: consume stopped free=",
    _SPACE,
    example="listend space pause: consume stopped free=3.2T floor=3.3T"
    " resume=3.8T suppressed_n=0",
  ),
  line(
    "SPACE-PAUSE-RELEASED",
    "other",
    "listend space pause released: consume resumes free=",
    _SPACE,
    example="listend space pause released: consume resumes free=3.9T"
    " paused_s=5400 suppressed_n=0",
  ),
  line(
    "BROKER-POLICY",
    "other",
    "listend broker policy queue=",
    _POLICY,
    regex=r"listend broker policy queue=\S+ state=(?P<state>\S+)",
    example="listend broker policy queue=stats state=ok detail=applied",
  ),
  line(
    "SHUTDOWN",
    "other",
    "Shutting down listend daemon on user request",
    _BOOT,
  ),
  line(
    "PG-SLOT-WARN",
    "warn",
    "WARN: estimated Django PG slot peak ",
    _ERRORS,
    modules=("hpcperfstats/dbload/lib/pg_slot_budget.py",),
  ),
  line(
    "WATCHER-LINE",
    "other",
    "mem_used_gib=",
    _ERRORS,
    regex=r"\[rabbitmq-watcher\] (?:ERROR threshold_gib=\d+ )?mem_used_gib=",
    example="[rabbitmq-watcher] mem_used_gib=5.20 mem_used_bytes=1"
    " connections=2143 disk_free_bytes=9000 disk_free_limit_bytes=1000"
    " disk_alarm=0",
    modules=(_WATCHER,),
  ),
  line(
    "WATCHER-ERROR",
    "error",
    "threshold_gib=",
    _ERRORS,
    regex=r"\[rabbitmq-watcher\] ERROR threshold_gib=(?P<band>\d+)",
    example="[rabbitmq-watcher] ERROR threshold_gib=40 mem_used_gib=41.00",
    modules=(_WATCHER,),
  ),
  line(
    "WATCHER-FETCH-FAILED",
    "warn",
    " fetch_failed reason=",
    _ERRORS,
    regex=r"\[rabbitmq-watcher\] fetch_failed reason=",
    example="[rabbitmq-watcher] fetch_failed reason=timeout",
    modules=(_WATCHER,),
  ),
  line(
    "BROKER-BOOT-FAILED",
    "other",
    "BOOT FAILED",
    _ERRORS,
    tiers=("t0",),
    origin="external",
    note="RabbitMQ boot failure banner in the rabbitmq container log;"
    " tests/run_daemon_smoke.sh counts it (BOOT_FAILED_TOKEN), never in"
    " the pipeline log",
  ),
  line(
    "BROKER-BOOT-SEGMENT-WRITER-AWAIT",
    "other",
    "ra_log_segment_writer,await",
    _ERRORS,
    tiers=("t0",),
    origin="external",
    example="{failed_to_start_child,ra_log_wal,{timeout,{gen_server,call,"
    "[ra_log_segment_writer,await,60000]}}}",
    note="Ra WAL replay timeout in the rabbitmq container log;"
    " tests/run_daemon_smoke.sh counts it (SEGMENT_WRITER_AWAIT_TOKEN)",
  ),
  line(
    "QUEUE-ATTACHED",
    "other",
    "AMQP attached to existing queue ",
    _STEPS,
    modules=(_QUORUM,),
  ),
)
SIG: dict[str, Signature] = {s.id: s for s in SIGNATURES}

REMOVED_LINES: tuple[str, ...] = ("conn_recycle=",)


def group(record: Record, sid: str, name: str) -> str | None:
  """Return one named group of signature ``sid`` in a record's message.

  Args:
    record (Record): Parsed record.
    sid (str): Signature id whose ``pattern`` has the group.
    name (str): Group name.

  Returns:
    str | None: The group text, or None when the line does not match.

  Examples:
    >>> from smoke_core.logparse import parse_line
    >>> r = parse_line(
    ...   "2026-12-04T18:00:00Z [listend:main] listend amqp consumers=16", ()
    ... )
    >>> group(r, "AMQP-CONSUMERS", "n")
    '16'
  """
  m: re.Match[str] | None = SIG[sid].pattern.search(record.message)
  return m.group(name) if m is not None else None

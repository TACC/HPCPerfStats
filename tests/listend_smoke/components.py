"""listend component registry, thresholds and known issues.

Every component of listend (each thread role family of
``LISTEND_THREAD_ROLES`` and each step of the message path) is one
``Component`` row naming the check ids that watch its progress, stalls and
incorrect behavior, or an ``n/a:`` reason. The check functions in
``checks`` put the component names they evaluated into ``Finding.covers``;
the coverage gate (``smoke_core.registry``) turns a component that a run's
selected checks should have evaluated but did not into
``LISTEND-COVERAGE-<component>`` (harness layer, exit 3).

``LISTEND_THREAD_ROLES`` and ``LISTEND_ACTION_REQUIRED_KINDS`` mirror the
constants in ``hpcperfstats/listend.py`` (that module imports Django,
pika and Valkey, too heavy for the analyzer); the drift tests in
``hpcperfstats/tests/test_listend_smoke_components.py`` compare them.

Thresholds cite the calibration capture of 2026-12-05 (four sites,
about 25 h of pipeline log each); every fault that capture showed must
fail, so none is set loose enough for the pasted value to pass.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  CENSUS_INTERVAL_S (float): ``listend census`` cadence (mirror of
    ``listend.IDLE_CHECK_INTERVAL``).
  STATUS_INTERVAL_S (float): 600 s consume line cadence (mirror of
    ``listend.MESSAGE_WINDOW_SECONDS``).
  BOOT_READY_WAIT_S (float): Mirror of ``listend.BOOT_READY_WAIT_S``.
  BOOT_READY_FAIL_S (float): No ``boot_ready`` this long after the
    process's first line fails (above ``BOOT_READY_WAIT_S``).
  CENSUS_GAP_FAIL_S (float): Census gap that fails (five intervals; the
    capture saw every 600 s line exactly 600 s apart on all four sites).
  STATUS_GAP_FAIL_S (float): 600 s line gap that fails (1.5 intervals;
    the capture saw every gap at exactly 600 s).
  CONSUMING_SHORT_CENSUS (int): Census lines in a row with
    ``consuming`` below the consumer count that fail.
  CONSUME_IDLE_FAIL_S (float): ``busy_idle_s consume`` that fails (the
    capture consumed 1203-4735 messages per 10 minutes on every site).
  LAST_MSG_FAIL_S (float): ``last_msg_age_s`` that fails while the broker
    has ready messages.
  ARCHIVE_IDLE_FAIL_S (float): ``busy_idle_s archive`` that fails.
  ARCHIVE_Q_DEPTH_FAIL (int): ``archive_q_depth`` on two 600 s lines in a
    row that fails (the backlog site showed up to 497 with up to 426
    messages waiting at the broker).
  WAITING_FAIL_CONSUME_S (float): Broker ``messages waiting``, in seconds
    of the same 600 s line's consume rate, that fails on two lines in a
    row (any waiting fails when nothing was consumed).
  DUP_RATIO_FAIL (float): Duplicate skips or stale unarchived items per
    consumed message that fail (the capture's one dup site showed 1-36
    skips and 12-77 stale items against 1203-1595 messages a window, so
    the lowest pasted ratio, 1 in 1595, is above this).
  ROTATE_AGE_FAIL_S (float): ``last_rotate_age_s`` that fails (the 6 h
    monitor rotation timer plus an hour; with hundreds of hosts some host
    rotates every few minutes).
  RECENT_HOST_IDLE_FAIL_S (float): ``recent_host_idle_s`` that fails
    (sampled ``recent_host`` ages were 0-22 minutes).
  VALKEY_DEFICIT_FAIL_FRAC (float): ``ingest_rotation:v1`` or
    ``monitor_identity`` key count below the ``recent_host`` count by this
    share fails (one site had 1521 / 1522 against 2128, a 28 % gap; the
    others matched within 22 keys of 666-987, at most 3.3 %).
  RECENT_HOST_JOIN_FAIL_FRAC (float): Fresh ``current`` files whose
    ``recent_host`` is missing or lags, as a share of fresh hosts, that
    fails (``recent_host`` counts sat within 3 % of the host dirs).
  CONSUME_ERRORS_FAIL_PER_H (float): ``Error while consuming``, 541 and
    peer-reset errors per hour that fail (541 lines add ``suppressed_n=``) (one site logged 7284 consume
    errors in 25 h; the others none).
  LOG_LINES_FAIL_PER_H (float): listend lines per steady hour that fail
    (the 600 s line made 6 lines an hour; the census adds 60; the
    consumer-churn site logged 1290-1830 an hour).
  LOG_BOOT_GRACE_S (float): Seconds after a process's first line left out
    of the log volume (boot lines and the consumer stagger).
  RECONNECT_RISING_N (int): Census lines in a row with a rising
    ``reconnect_total`` that fail.
  WATCHER_INTERVAL_S (float): rabbitmq-watcher cadence (the capture saw
    302-303 s gaps).
  BROKER_DEFAULT_DISK_LIMIT_BYTES (int): RabbitMQ's built-in
    ``disk_free_limit``, far too small for a site.
  WATCHER_GAP_FAIL_S (float): Watcher line gap that fails (three
    intervals).
  DB_IDLE_FAIL_S (float): ``busy_idle_s db`` that fails (live DB only).
  DB_DROP_FAIL_FRAC (float): ``db_drop_total`` per ``db_submit_total``
    that fails in drop mode (live DB is off on every calibrated site, so
    this is a chosen live-ingest bound, not a measured one).
  DB_RESPAWN_FAIL_N (int): ``worker dead; respawning`` lines per tier
    that fail.
  FLUSH_ELAPSED_FAIL_S (float): ``flush_elapsed_max_s`` on a 600 s line
    that fails.
  PAUSE_SHARE_FAIL (float): Share of the window spent paused that fails.
  LIVE_COMPLETE_SHOWN (int): Incomplete sample seconds named in the
    ``LISTEND-LIVE-DB-COMPLETE`` message.
  SENTINEL_SUMMARY_SHOWN (int): Unsummarized -13 / -14 series named in
    the ``LISTEND-SENTINEL-SUMMARY`` message.
  SPOOL_DEFAULT_S (float): Spool time assumed for a node that sends no
    ``%spool`` report (user decision 2026-12-23: 48 h).
  FRAME_MAX (int): Mirror of ``LISTEND_AMQP_FRAME_MAX`` (RabbitMQ default).
  RESTART_START_SLACK_S (float): Main process start drift between tiers
    that still counts as the same process.
  LOG_WINDOW_SLACK_S (float): Log start later than the window start by
    more than this is ``LISTEND-LOG-WINDOW-SHORT``.
  CAMPAIGN_QUEUE_SUFFIX (str): Name suffix of the monitor measurement
    harness's queues (mirror of ``MEASURE_SUFFIX`` in
    ``monitor/measurement/lib/rmq_cleanup.py``). The harness publishes to
    them during a leg and drains them after it; listend never consumes
    them.
  CAMPAIGN_QUEUE_READY_WARN (int): Ready messages on a campaign queue above
    which ``LISTEND-BROKER-UNCONSUMED`` warns instead of informing. One
    leg at the default leg length and a short CADENCE sample interval stays
    below it; the killed-harness leftovers of the calibration capture held
    363-991.
  BROKER_RECREATE_SLACK_S (float): Seconds before the pipeline StartedAt
    within which a rabbitmq container counts as created by this deploy
    (``LISTEND-BROKER-BOOT``; an older container's log may hold an earlier
    deploy's boot). A full deploy creates the broker shortly before the
    pipeline; ``restart: always`` restarts keep the created time.
  LISTEND_THREAD_ROLES (tuple[str, ...]): Mirror of the code constant.
  LISTEND_ACTION_REQUIRED_KINDS (tuple[str, ...]): Mirror of the code
    constant.
  REQUIRED_ROLES (tuple[str, ...]): Role families every booted process
    starts; ``listend-db-N`` and ``ingest-write-pool`` only start with live
    DB ingest on (``DB_ROLES``).
  DB_ROLES (tuple[str, ...]): Role families of the live DB pool.
  COMPONENT_KINDS (tuple[str, ...]): Valid ``Component.kind`` values.
  LIVE_DB_NA (str): n/a reason of the live-DB-only steps.
  ERR (str): ``LISTEND-COMPONENT-ERROR``.
  REGISTRY (tuple[Component, ...]): Every component.
  COMPONENTS (dict[str, Component]): ``REGISTRY`` by name.
  KNOWN_ISSUES (tuple[KnownIssue, ...]): Findings downgraded to info until
    their expiry date (none: every calibration fault must fail).
  ACKNOWLEDGED_PATH (Path): Committed per-host acknowledge list.
"""

from __future__ import annotations

from pathlib import Path

from smoke_core.registry import NA_PREFIX, Component, KnownIssue

CENSUS_INTERVAL_S = 60.0
STATUS_INTERVAL_S = 600.0
BOOT_READY_WAIT_S = 90.0
BOOT_READY_FAIL_S = 120.0
CENSUS_GAP_FAIL_S = 5 * CENSUS_INTERVAL_S
STATUS_GAP_FAIL_S = 1.5 * STATUS_INTERVAL_S
CONSUMING_SHORT_CENSUS = 3
CONSUME_IDLE_FAIL_S = 300.0
LAST_MSG_FAIL_S = 300.0
ARCHIVE_IDLE_FAIL_S = 300.0
ARCHIVE_Q_DEPTH_FAIL = 100
WAITING_FAIL_CONSUME_S = 60.0
DUP_RATIO_FAIL = 0.0005
ROTATE_AGE_FAIL_S = 6 * 3600.0 + 3600.0
RECENT_HOST_IDLE_FAIL_S = 600.0
VALKEY_DEFICIT_FAIL_FRAC = 0.10
RECENT_HOST_JOIN_FAIL_FRAC = 0.03
CONSUME_ERRORS_FAIL_PER_H = 1.0
LOG_LINES_FAIL_PER_H = 120.0
LOG_BOOT_GRACE_S = 600.0
RECONNECT_RISING_N = 5
WATCHER_INTERVAL_S = 300.0
WATCHER_GAP_FAIL_S = 3 * WATCHER_INTERVAL_S
BROKER_DEFAULT_DISK_LIMIT_BYTES = 50_000_000
DB_IDLE_FAIL_S = 300.0
DB_DROP_FAIL_FRAC = 0.01
DB_RESPAWN_FAIL_N = 2
FLUSH_ELAPSED_FAIL_S = 60.0
PAUSE_SHARE_FAIL = 0.5
LIVE_COMPLETE_SHOWN = 3
SENTINEL_SUMMARY_SHOWN = 3
SPOOL_DEFAULT_S = 48 * 3600.0
FRAME_MAX = 131072
RESTART_START_SLACK_S = 2.0
LOG_WINDOW_SLACK_S = CENSUS_GAP_FAIL_S
CAMPAIGN_QUEUE_SUFFIX = "_measure"
CAMPAIGN_QUEUE_READY_WARN = 300
BROKER_RECREATE_SLACK_S = 3600.0

LISTEND_THREAD_ROLES: tuple[str, ...] = (
  "amqp-consumer-N",
  "archive-N",
  "listend-db-N",
  "idle-monitor",
  "recent-host-worker",
  "ingest-write-pool",
)
LISTEND_ACTION_REQUIRED_KINDS: tuple[str, ...] = (
  "archive_write_failed",
  "queue_declare_rejected",
  "db_pool_start_failed",
  "archive_pool_start_failed",
  "broker_policy_missing",
)
DB_ROLES: tuple[str, ...] = ("listend-db-N", "ingest-write-pool")
REQUIRED_ROLES: tuple[str, ...] = tuple(
  r for r in LISTEND_THREAD_ROLES if r not in DB_ROLES
)

COMPONENT_KINDS = ("role", "subsystem")
LIVE_DB_NA = f"{NA_PREFIX}live DB ingest only (listend_db_ingest_enabled)"
ERR = "LISTEND-COMPONENT-ERROR"
ACKNOWLEDGED_PATH = Path(__file__).with_name("acknowledged.json")

_ROLES = ("LISTEND-T0-ROLES",)
_CENSUS = ("LISTEND-CENSUS-ALIVE",)


def _sub(
  name: str,
  progress: tuple[str, ...] | str,
  stall: tuple[str, ...] | str,
  incorrect: tuple[str, ...] | str,
) -> Component:
  """Build a ``subsystem:<name>`` component (one message-path step).

  Args:
    name (str): Step name.
    progress (tuple[str, ...] | str): Progress check ids or n/a reason.
    stall (tuple[str, ...] | str): Stall check ids or n/a reason.
    incorrect (tuple[str, ...] | str): Incorrect-behavior check ids or n/a.

  Returns:
    Component: The row.

  Examples:
    >>> _sub("boot", ("A",), ("A",), ("B",)).name
    'subsystem:boot'
  """
  return Component(f"subsystem:{name}", "subsystem", progress, stall, incorrect)


REGISTRY: tuple[Component, ...] = (
  Component(
    "role:amqp-consumer-N",
    "role",
    (*_ROLES, "LISTEND-CONSUME-PROGRESS"),
    ("LISTEND-CONSUME-STALL", "LISTEND-CONSUMING"),
    ("LISTEND-AMQP-ERRORS", ERR),
  ),
  Component(
    "role:archive-N",
    "role",
    (*_ROLES, "LISTEND-ARCHIVE-PROGRESS"),
    ("LISTEND-ARCHIVE-STALL",),
    ("LISTEND-ARCHIVE-POOL", ERR),
  ),
  Component(
    "role:listend-db-N",
    "role",
    (*_ROLES, "LISTEND-LIVE-DB-SUBMIT"),
    ("LISTEND-LIVE-DB-SUBMIT",),
    ("LISTEND-LIVE-DB-WRITE", ERR),
  ),
  Component(
    "role:idle-monitor",
    "role",
    (*_ROLES, *_CENSUS),
    _CENSUS,
    ("LISTEND-CENSUS-TOTALS", ERR),
  ),
  Component(
    "role:recent-host-worker",
    "role",
    (*_ROLES, "LISTEND-VALKEY"),
    ("LISTEND-VALKEY",),
    ("LISTEND-VALKEY-FACTS", ERR),
  ),
  Component(
    "role:ingest-write-pool",
    "role",
    (*_ROLES, "LISTEND-LIVE-DB-WRITE"),
    ("LISTEND-LIVE-DB-WRITE",),
    ("LISTEND-LIVE-DB-WRITE", ERR),
  ),
  _sub(
    "boot",
    ("LISTEND-BOOT-READY",),
    ("LISTEND-BOOT-READY",),
    (
      "LISTEND-ONE-INSTANCE",
      "LISTEND-RESTARTED-BETWEEN-TIERS",
      "LISTEND-T0-PSYCOPG-IMPL",
    ),
  ),
  _sub(
    "config",
    ("LISTEND-CONFIG",),
    f"{NA_PREFIX}read once at boot, no loop",
    ("LISTEND-CONFIG",),
  ),
  _sub(
    "thread-roles",
    _ROLES,
    _ROLES,
    _ROLES,
  ),
  _sub(
    "archive-pool",
    ("LISTEND-ARCHIVE-POOL",),
    f"{NA_PREFIX}started once at boot, no loop",
    ("LISTEND-ARCHIVE-POOL",),
  ),
  _sub(
    "live-db-pool",
    ("LISTEND-DB-POOL",),
    f"{NA_PREFIX}started once at boot, no loop",
    ("LISTEND-DB-POOL",),
  ),
  _sub(
    "amqp-connect",
    ("LISTEND-CONSUMING",),
    ("LISTEND-CONSUMING",),
    ("LISTEND-QUEUE-DECLARE",),
  ),
  _sub(
    "consume-start",
    ("LISTEND-CONSUMING",),
    ("LISTEND-CONSUMING", "LISTEND-BOOT-READY"),
    ("LISTEND-BROKER-CONSUMERS",),
  ),
  _sub(
    "receive",
    ("LISTEND-CONSUME-PROGRESS",),
    ("LISTEND-CONSUME-STALL", "LISTEND-BROKER-BACKLOG"),
    ("LISTEND-BROKER-BACKLOG", "LISTEND-BROKER-UNCONSUMED"),
  ),
  _sub(
    "archive-enqueue",
    ("LISTEND-BROKER-BACKLOG",),
    ("LISTEND-ARCHIVE-STALL", "LISTEND-BROKER-BACKLOG"),
    f"{NA_PREFIX}the outcome is graded at archive-append",
  ),
  _sub(
    "archive-append",
    ("LISTEND-ARCHIVE-PROGRESS",),
    ("LISTEND-ARCHIVE-HOLD",),
    (
      "LISTEND-ARCHIVE-PROGRESS",
      "LISTEND-DUP-RATIO",
      "LISTEND-ARCHIVE-REPEAT-HEADER",
    ),
  ),
  _sub(
    "ack",
    ("LISTEND-ACK",),
    ("LISTEND-UNACKED-PINNED",),
    ("LISTEND-ACK",),
  ),
  _sub(
    "nack",
    f"{NA_PREFIX}failure path",
    f"{NA_PREFIX}failure path",
    ("LISTEND-NACK",),
  ),
  _sub(
    "rotation",
    ("LISTEND-ROTATION",),
    ("LISTEND-ROTATION",),
    ("LISTEND-ROTATION-SEGMENTS", "LISTEND-VALKEY-FACTS"),
  ),
  _sub(
    "valkey-keys",
    ("LISTEND-VALKEY",),
    ("LISTEND-VALKEY",),
    ("LISTEND-VALKEY", "LISTEND-VALKEY-FACTS"),
  ),
  _sub(
    "live-db-submit",
    ("LISTEND-LIVE-DB-SUBMIT",),
    ("LISTEND-LIVE-DB-SUBMIT",),
    ("LISTEND-LIVE-DB-SUBMIT",),
  ),
  _sub(
    "live-db-write",
    ("LISTEND-LIVE-DB-WRITE",),
    ("LISTEND-LIVE-DB-WRITE",),
    (
      "LISTEND-LIVE-DB-WRITE",
      "LISTEND-LIVE-DB-COMPLETE",
      "LISTEND-LIVE-DB-CODON",
      "LISTEND-SENTINEL-SUMMARY",
    ),
  ),
  _sub(
    "backpressure",
    f"{NA_PREFIX}only under load",
    ("LISTEND-LIVE-DB-BACKPRESSURE",),
    ("LISTEND-LIVE-DB-BACKPRESSURE",),
  ),
  _sub(
    "space-pause",
    f"{NA_PREFIX}only while the archive filesystem is low",
    ("LISTEND-SPACE-PAUSE",),
    ("LISTEND-SPOOL-DEADLINE",),
  ),
  _sub(
    "census",
    ("LISTEND-CENSUS-ALIVE",),
    ("LISTEND-CENSUS-ALIVE",),
    ("LISTEND-CENSUS-TOTALS", "LISTEND-QUEUE-PROBE"),
  ),
  _sub(
    "reconnect",
    f"{NA_PREFIX}failure path",
    ("LISTEND-RECONNECT-RISING",),
    ("LISTEND-AMQP-ERRORS", "LISTEND-REBIND"),
  ),
  _sub(
    "broker-memory",
    ("LISTEND-WATCHER",),
    f"{NA_PREFIX}the watcher reports, it has no queue",
    ("LISTEND-WATCHER",),
  ),
  _sub(
    "broker-disk",
    ("LISTEND-BROKER-DISK-LIMIT",),
    f"{NA_PREFIX}a limit, it has no queue",
    ("LISTEND-BROKER-DISK-LIMIT",),
  ),
  _sub(
    "broker-boot",
    ("LISTEND-BROKER-BOOT",),
    f"{NA_PREFIX}the broker boots once per deploy",
    ("LISTEND-BROKER-BOOT",),
  ),
  _sub(
    "rabbitmq-queues",
    ("LISTEND-BROKER-CONSUMERS",),
    ("LISTEND-UNACKED-PINNED",),
    (
      "LISTEND-BROKER-UNCONSUMED",
      "LISTEND-QUEUE-DECLARE",
      "LISTEND-BROKER-POLICY",
    ),
  ),
  _sub(
    "shutdown",
    ("LISTEND-PREVIOUS-EXIT",),
    ("LISTEND-PREVIOUS-EXIT",),
    ("LISTEND-PREVIOUS-EXIT", "LISTEND-LAST-EXIT-RECORD"),
  ),
  _sub(
    "errors",
    f"{NA_PREFIX}error lines only",
    f"{NA_PREFIX}error lines only",
    (ERR, "LISTEND-LOG-VOLUME"),
  ),
)
COMPONENTS: dict[str, Component] = {c.name: c for c in REGISTRY}

KNOWN_ISSUES: tuple[KnownIssue, ...] = ()

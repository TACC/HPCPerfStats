"""sync_timedb component registry, thresholds, coverage gate, known issues.

Every component of the pipeline (each thread role, job kind, day_close
stage and subsystem) is one ``Component`` row naming the check ids that
watch its progress, stalls and incorrect behavior, or an ``n/a:`` reason.
The check functions in ``tiers`` put the component names they evaluated
into ``Finding.covers``; the coverage gate turns a component that a run's
selected checks should have evaluated but did not into
``SYNC-COVERAGE-<component>`` (harness layer, exit 3). ``n/a`` and
``skipped`` findings count as evaluated.

The role and stage tuples mirror
``hpcperfstats.dbload.lib.sync_timedb_roles`` and ``JOB_KINDS`` mirrors
``sync_timedb_job_store.JOB_KINDS_ALL`` (that module imports ``conf_parser``
and the persistence stack, too heavy for the analyzer); the drift tests in
``hpcperfstats/tests/test_sync_smoke_components.py`` compare them.
``live_constants`` imports the code module lazily, so a missing package is a
harness finding instead of a crash.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  COORD_IDLE_FAIL_S (float): E7 ``coord_idle_s`` above this fails.
  CENSUS_ALIVE_FAIL_S (float): Census gap that fails (5 intervals; the
    calibration capture measured p99 and max 61 s under a backlog).
  STAGE_IDLE_FAIL_S (float): E7 ``dc_stage`` idle seconds that fail.
  STAGE_AGE_WARN_S (float): E7 ``dc_stage`` age that warns (4.5x the
    longest seal of the calibration capture).
  DISCOVER_STALL_S (float): ``busy=discover`` with no ``discover seen=``
    line for this long fails.
  RSS_HOLD_STALL_S (float): ``rss_hold ... inflight=0`` lasting this long
    fails.
  CODON_STALL_S (float): Full ``codon_slot_occ`` with frozen
    ``total_completed`` for this long fails.
  PERSIST_STALL_S (float): E7 ``persist`` age that warns while queues move.
  INTEGRITY_OLDEST_CHECK_WARN_S (float): Oldest integrity check age that
    warns while unchecked sealed days remain.
  COMPLETED_WINDOW (int): Census lines ``total_completed`` must rise across.
  STATUS_INTERVAL_S (float): ``queue_orchestrator status`` cadence (mirror
    of ``sync_timedb_progress_report.PROGRESS_REPORT_INTERVAL_S``); a
    window shorter than N of these cannot hold N status lines.
  CENSUS_INTERVAL_S (float): Census cadence (mirror of
    ``sync_timedb_queue_orchestrator.CENSUS_LOG_INTERVAL_S``).
  TIER_OVERDUE_S (float): Scheduled tier lateness the suite reports.
  BOOT_IDLE_FAIL_S (float): No ``[sync_timedb`` line for this long while
    ``boot_ready`` is missing fails ``SYNC-T0-BOOT-READY``.
  QUEUE_STALL_S (float): A queue whose inflight/queued pair stays identical
    with no day ACK for this long fails ``SYNC-STALL-QUEUE-NO-ACK-<kind>``.
  PROGRESS_IDLE_FAIL_S (float): A ``progress stage=`` path whose last line
    is ``advancing=false`` with ``idle_s`` at least this fails.
  ALREADY_IN_PROGRESS_DOZENS (int): ``another command is already in
    progress`` lines in one window that count as "dozens" (one is a
    rollback, dozens a session leak).
  FREE_SPACE_WARN_PCT (float): Archive ``avail_pct`` below this warns in
    ``SYNC-T2-ADVANCE``.
  LOG_WINDOW_SLACK_S (float): Log start later than the previous capture end
    (or StartedAt) by more than this is ``SYNC-LOG-WINDOW-SHORT``.
  RESTART_START_SLACK_S (float): Main process start time drift between
    tiers that still counts as the same process.
  SYNC_DAY_CLOSE_MIN_AGE_H (float): Pipeline INI default of
    ``sync_day_close_min_age_hours`` (``conf_parser.INI_OPTION_DEFAULTS``),
    used when the facts carry no ``config.min_age_h``.
  SYNC_TIMEDB_THREAD_ROLES (tuple[str, ...]): Mirror of the code constant.
  EXTERNAL_THREAD_ROLES (tuple[str, ...]): Mirror of the code constant.
  DAY_CLOSE_STAGES (tuple[str, ...]): Mirror of the code constant.
  JOB_KINDS (tuple[str, ...]): Mirror of ``JOB_KINDS_ALL``.
  REQUIRED_ROLES (tuple[str, ...]): Roles every booted process starts
    (``SYNC-T0-ROLES`` and the E2 test); excludes the manual
    ``sealed-archive-pool`` and roles whose threads start only under load
    (pools, day-close workers, rebuild and sweep workers, writers).
  COMPONENT_KINDS (tuple[str, ...]): Valid ``Component.kind`` values.
  NA_PREFIX (str): Prefix of an n/a reason in a progress/stall/incorrect
    field.
  HELPER_NA (str): n/a reason for helper roles with no work unit.
  PARENT_NA (str): n/a reason for helper stalls covered by the parent.
  ERR (str): ``SYNC-COMPONENT-ERROR``.
  REGISTRY (tuple[Component, ...]): Every component.
  COMPONENTS (dict[str, Component]): ``REGISTRY`` by name.
  KNOWN_ISSUES (tuple[KnownIssue, ...]): Findings downgraded to info until
    their expiry date.
  KNOWN_ISSUE_TAG (str): Tag on a downgraded finding.
  KNOWN_ISSUE_EXPIRED_TAG (str): Tag on a matching finding past expiry.
  ACKNOWLEDGED_PATH (Path): Committed per-host acknowledge list.
  ACKNOWLEDGED_TAG (str): Tag on a finding whose items are all
    acknowledged.
  ACKNOWLEDGED_EXPIRED_TAG (str): Tag on a finding with an acknowledgement
    past its expiry.
  _ACK_FIELDS (tuple[str, ...]): Keys every acknowledge-list item holds.
  _ID_JUNK_RE (re.Pattern[str]): Characters a finding id cannot hold.
  _ROLE_SUFFIX_RE (re.Pattern[str]): Trailing thread index of a role.
  _ROLE_ALIASES (dict[str, str]): Thread-name role prefixes to roles.
  Checks (type): A component field: check ids, or an ``n/a:`` reason.
  _STUCK (tuple[str, ...]): The stage-stuck check id.
  _PERSIST (tuple[str, ...]): The write-behind persist check id.
  _STAGE_FAIL (tuple[str, ...]): Fail-grade day_close stage lines.
  ANY_FAIL_RE (re.Pattern[str]): Union of every ``fail_patterns`` regex
    (a cheap pre-filter before attributing a line to a component).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from site_smoke.finding import Finding

COORD_IDLE_FAIL_S = 300.0
CENSUS_ALIVE_FAIL_S = 300.0
STAGE_IDLE_FAIL_S = 1800.0
STAGE_AGE_WARN_S = 21600.0
DISCOVER_STALL_S = 3600.0
RSS_HOLD_STALL_S = 900.0
CODON_STALL_S = 900.0
PERSIST_STALL_S = 120.0
INTEGRITY_OLDEST_CHECK_WARN_S = 86400.0
COMPLETED_WINDOW = 5
STATUS_INTERVAL_S = 600.0
CENSUS_INTERVAL_S = 60.0
TIER_OVERDUE_S = 3600.0
BOOT_IDLE_FAIL_S = 600.0
QUEUE_STALL_S = 3600.0
PROGRESS_IDLE_FAIL_S = 600.0
ALREADY_IN_PROGRESS_DOZENS = 24
FREE_SPACE_WARN_PCT = 10.0
LOG_WINDOW_SLACK_S = CENSUS_ALIVE_FAIL_S
RESTART_START_SLACK_S = 2.0
SYNC_DAY_CLOSE_MIN_AGE_H = 60.0

SYNC_TIMEDB_THREAD_ROLES: tuple[str, ...] = (
  "main",
  "ingest-coordinator",
  "ingest-pool",
  "ingest-write-pool",
  "append-coordinator",
  "archive-pool",
  "archive-seal",
  "archive-validation",
  "archive-discovery",
  "populate-pool",
  "reconstruct-coordinator",
  "day-close-coordinator",
  "day-close",
  "day-raw-removal",
  "day-raw-removal-verify",
  "sealed-map-rebuild",
  "integrity-sweep",
  "discover-bg",
  "gz-gate-stream-watch",
  "job-store-persist",
  "sidecar-persist-file_complete_ingest_mark",
  "sidecar-persist-zero_host_ingest_mark",
  "sealed-archive-pool",
)
EXTERNAL_THREAD_ROLES: tuple[str, ...] = (
  "daily-tar-restore-renew",
  "hps-log-drain",
  "idle-pool-recover",
  "worker",
)
DAY_CLOSE_STAGES: tuple[str, ...] = (
  "migrate_legacy_gz",
  "complete_check",
  "disk_remaining_raw",
  "pre_seal_verify",
  "wait_on_ingest",
  "reconcile_merge",
  "dedupe",
  "no_tar_handoff",
  "raw_delete_pre_seal",
  "seal",
  "post_seal_verify",
  "raw_delete",
  "tar_drop",
)
JOB_KINDS: tuple[str, ...] = ("ingest", "discover", "append", "day_close")
REQUIRED_ROLES: tuple[str, ...] = (
  "main",
  "ingest-coordinator",
  "ingest-write-pool",
  "append-coordinator",
  "populate-pool",
  "reconstruct-coordinator",
  "day-close-coordinator",
  "discover-bg",
)

COMPONENT_KINDS = ("role", "external_role", "job_kind", "stage", "subsystem")
NA_PREFIX = "n/a: "
HELPER_NA = f"{NA_PREFIX}helper with no work unit of its own"
PARENT_NA = f"{NA_PREFIX}covered by the parent component"
ERR = "SYNC-COMPONENT-ERROR"
KNOWN_ISSUE_TAG = "known-issue"
KNOWN_ISSUE_EXPIRED_TAG = "known-issue-expired"
ACKNOWLEDGED_PATH = Path(__file__).with_name("acknowledged.json")
ACKNOWLEDGED_TAG = "acknowledged"
ACKNOWLEDGED_EXPIRED_TAG = "acknowledged-expired"
_ACK_FIELDS = ("host", "finding_id", "item", "reason", "expires")
_ID_JUNK_RE = re.compile(r"[^A-Z0-9-]+")
_ROLE_SUFFIX_RE = re.compile(r"[-_]\d+$")
_ROLE_ALIASES = {"ingest-write": "ingest-write-pool"}

Checks = tuple[str, ...] | str


@dataclass(frozen=True)
class Component:
  """One sync_timedb component and the checks that watch it.

  Attributes:
    name (str): ``<kind prefix>:<name>`` (``role:main``, ``stage:seal``,
      ``kind:append``, ``subsystem:quarantine``).
    kind (str): One of ``COMPONENT_KINDS``.
    progress (tuple[str, ...] | str): Check ids that show progress, or an
      ``n/a:`` reason.
    stall (tuple[str, ...] | str): Check ids that detect a stall, or an
      ``n/a:`` reason.
    incorrect (tuple[str, ...] | str): Check ids that detect incorrect
      behavior, or an ``n/a:`` reason.
    log_patterns (tuple[str, ...]): Regexes that attribute an ERROR/WARN
      line to this component (subsystems; roles match by log prefix).
    fail_patterns (tuple[str, ...]): Regexes of lines that fail
      ``SYNC-COMPONENT-ERROR-<component>`` (whatever their level).
  """

  name: str
  kind: str
  progress: Checks
  stall: Checks
  incorrect: Checks
  log_patterns: tuple[str, ...] = ()
  fail_patterns: tuple[str, ...] = ()
  _log_res: tuple[re.Pattern[str], ...] = field(
    init=False, repr=False, compare=False
  )
  _fail_res: tuple[re.Pattern[str], ...] = field(
    init=False, repr=False, compare=False
  )

  def __post_init__(self) -> None:
    """Compile the log and fail patterns once (the dataclass is frozen).

    Returns:
      None

    Examples:
      >>> Component("role:x", "role", (), (), (), ("a",))._log_res[0].pattern
      'a'
    """
    object.__setattr__(
      self, "_log_res", tuple(re.compile(p) for p in self.log_patterns)
    )
    object.__setattr__(
      self, "_fail_res", tuple(re.compile(p) for p in self.fail_patterns)
    )

  @property
  def check_ids(self) -> tuple[str, ...]:
    """Return every check id the component names, without duplicates.

    Returns:
      tuple[str, ...]: Ids from ``progress``, ``stall`` and ``incorrect``
      in that order (n/a reasons skipped).

    Examples:
      >>> Component("k:x", "job_kind", ("A",), "n/a: q", ("A", "B")).check_ids
      ('A', 'B')
    """
    out: list[str] = []
    for value in (self.progress, self.stall, self.incorrect):
      if isinstance(value, tuple):
        out.extend(c for c in value if c not in out)
    return tuple(out)

  @property
  def finding_suffix(self) -> str:
    """Return the name as a finding id suffix (``ROLE-MAIN``).

    Returns:
      str: ``normalize_id(name)``.

    Examples:
      >>> COMPONENTS["stage:raw_delete"].finding_suffix
      'STAGE-RAW-DELETE'
    """
    return normalize_id(self.name)

  def matches_line(self, message: str) -> bool:
    """Return True when a ``log_patterns`` regex finds ``message``.

    Args:
      message (str): Log message.

    Returns:
      bool: True on a match.

    Examples:
      >>> COMPONENTS["subsystem:quarantine"].matches_line("Quarantined x")
      True
    """
    return any(p.search(message) for p in self._log_res)

  def is_fail_line(self, message: str) -> bool:
    """Return True when ``message`` is a line ``SYNC-COMPONENT-ERROR`` fails.

    Args:
      message (str): Log message.

    Returns:
      bool: True on a ``fail_patterns`` match.

    Examples:
      >>> COMPONENTS["role:archive-seal"].is_fail_line("Seal failed day=x")
      True
    """
    return any(p.search(message) for p in self._fail_res)


@dataclass(frozen=True)
class KnownIssue:
  """A tracked problem whose findings are info until an expiry date.

  Attributes:
    id (str): Short UPPER-KEBAB name.
    finding_prefixes (tuple[str, ...]): Finding ids (or id prefixes) it
      may downgrade.
    signature (str): Regex that must match the finding's message or
      ``body_excerpt`` (the evidence lines).
    reason (str): Why it is accepted and where it is tracked.
    expires (date): Last day the downgrade applies.
  """

  id: str
  finding_prefixes: tuple[str, ...]
  signature: str
  reason: str
  expires: date


@dataclass(frozen=True)
class Acknowledgement:
  """One pre-existing operator-action item a host's smoke reports as info.

  Unlike ``KnownIssue`` (a log signature on every host), it names one item
  of one finding on one host, so a new item of the same finding still
  fails.

  Attributes:
    host (str): Short host name (``hpcperfstats01``).
    finding_id (str): Exact finding id (``SYNC-INTEGRITY``).
    item (str): One entry of the finding's ``actual`` list: the string
      itself, or a row's ``day``.
    reason (str): Why it is accepted and what clears it.
    expires (date): Last day the acknowledgement applies.
  """

  host: str
  finding_id: str
  item: str
  reason: str
  expires: date


def normalize_id(text: str) -> str:
  """Turn a name into an UPPER-KEBAB finding id part.

  Args:
    text (str): Role, stage, component or queue name.

  Returns:
    str: Uppercase with every run of other characters replaced by ``-``.

  Examples:
    >>> normalize_id("sidecar-persist-zero_host_ingest_mark")
    'SIDECAR-PERSIST-ZERO-HOST-INGEST-MARK'
  """
  return _ID_JUNK_RE.sub("-", text.upper()).strip("-")


def _role(
  name: str,
  progress: Checks,
  stall: Checks,
  incorrect: Checks,
  *,
  kind: str = "role",
  fail: tuple[str, ...] = (),
) -> Component:
  """Build a thread-role component (log lines match by role prefix).

  Args:
    name (str): Role name.
    progress (tuple[str, ...] | str): Progress check ids or n/a reason.
    stall (tuple[str, ...] | str): Stall check ids or n/a reason.
    incorrect (tuple[str, ...] | str): Incorrect-behavior check ids or n/a.
    kind (str): ``role`` or ``external_role``.
    fail (tuple[str, ...]): Fail-grade line regexes.

  Returns:
    Component: ``role:<name>``.

  Examples:
    >>> _role("x", (), (), ()).name
    'role:x'
  """
  return Component(
    f"role:{name}", kind, progress, stall, incorrect, fail_patterns=fail
  )


def _helper(name: str, kind: str = "role") -> Component:
  """Build a helper-role component: only its ERROR/WARN lines are checked.

  Args:
    name (str): Role name.
    kind (str): ``role`` or ``external_role``.

  Returns:
    Component: Helper with n/a progress and stall.

  Examples:
    >>> _helper("worker", "external_role").progress == HELPER_NA
    True
  """
  return _role(name, HELPER_NA, PARENT_NA, (ERR,), kind=kind)


_STUCK = ("SYNC-STAGE-STUCK",)
_STAGE_FAIL = (r"day_close error", r"stage_exit .*\bresult=fail\b")
_PERSIST = ("SYNC-PERSIST",)

REGISTRY: tuple[Component, ...] = (
  _role(
    "main",
    ("SYNC-T0-BOOT-READY", "SYNC-T0-ONE-ORCHESTRATOR"),
    ("SYNC-T0-BOOT-READY",),
    ("SYNC-T0-ONE-ORCHESTRATOR", "SYNC-T0-ABI", ERR),
    fail=(r"fail-closed coordinator death",),
  ),
  _role(
    "ingest-coordinator",
    ("SYNC-T0-COMPLETED-RISING", "SYNC-STALL-COMPLETION-RATE"),
    ("SYNC-COORD-IDLE", "SYNC-STALL-COMPLETION-RATE"),
    (ERR,),
    fail=(r"contract violation", r"local_inflight_desync"),
  ),
  _role(
    "ingest-pool",
    ("SYNC-T0-COMPLETED-RISING",),
    ("SYNC-STALL-COMPLETION-RATE", "SYNC-STALL-CODON-SLOTS"),
    (ERR,),
  ),
  _role(
    "ingest-write-pool",
    ("SYNC-T0-COMPLETED-RISING",),
    ("SYNC-FORBIDDEN-WRITE-STAGE-STATEMENT-TIMEOUT",),
    (
      "SYNC-FORBIDDEN-DB-LOCK-WAIT",
      "SYNC-FORBIDDEN-ALREADY-IN-PROGRESS",
      ERR,
    ),
  ),
  _role(
    "append-coordinator",
    ("SYNC-STALL-QUEUE-NO-ACK",),
    ("SYNC-COORD-IDLE", "SYNC-STALL-PROGRESS"),
    (ERR, "SYNC-INVARIANT-APPEND-JOURNAL-STALE"),
  ),
  _role(
    "archive-pool",
    ("SYNC-STALL-QUEUE-NO-ACK", "SYNC-ARCHIVE-DRAIN"),
    ("SYNC-STALL-PROGRESS",),
    (ERR, "SYNC-INVARIANT-SALVAGE-STALE"),
  ),
  _role(
    "archive-seal",
    _STUCK,
    (*_STUCK, "SYNC-STALL-PROGRESS", "SYNC-STALL-SEAL-SLOT-ORDER"),
    (ERR, "SYNC-INVARIANT-TAR-ZST-DUAL"),
    fail=(r"Seal failed",),
  ),
  _helper("archive-validation"),
  _helper("archive-discovery"),
  _role(
    "populate-pool",
    ("SYNC-QUEUE-NOT-DRAINING",),
    ("SYNC-QUEUE-NOT-DRAINING",),
    (ERR, "SYNC-INVARIANT-MEMBERS-SHARD-FLAGGED"),
  ),
  _role(
    "reconstruct-coordinator",
    ("SYNC-CENSUS-ALIVE",),
    ("SYNC-CENSUS-ALIVE",),
    (ERR,),
  ),
  _role(
    "day-close-coordinator",
    ("SYNC-T1-DAYCLOSE-CADENCE",),
    ("SYNC-COORD-IDLE", "SYNC-STALL-DAY-CLOSE-PRE-STAGE"),
    (ERR, "SYNC-OPERATOR-ACTION"),
  ),
  _role(
    "day-close",
    _STUCK,
    _STUCK,
    (ERR,),
    fail=_STAGE_FAIL,
  ),
  _role(
    "day-raw-removal",
    _STUCK,
    (*_STUCK, "SYNC-INVARIANT-VERIFIED-RAW-STUCK"),
    (ERR, "SYNC-INVARIANT-MANIFEST-DONE-RAW"),
  ),
  _role(
    "day-raw-removal-verify",
    _STUCK,
    _STUCK,
    (ERR, "SYNC-INVARIANT-MANIFEST-DONE-RAW"),
  ),
  _role(
    "sealed-map-rebuild",
    ("SYNC-QUEUE-NOT-DRAINING",),
    ("SYNC-QUEUE-NOT-DRAINING",),
    (ERR,),
    fail=(r"rebuild failed", r"worker crashed"),
  ),
  _role(
    "integrity-sweep",
    ("SYNC-INTEGRITY",),
    ("SYNC-INTEGRITY",),
    ("SYNC-INTEGRITY", ERR),
  ),
  _role(
    "discover-bg",
    ("SYNC-STALL-DISCOVER",),
    ("SYNC-STALL-DISCOVER",),
    (ERR,),
  ),
  _helper("gz-gate-stream-watch"),
  _role(
    "job-store-persist",
    _PERSIST,
    (*_PERSIST, "SYNC-INVARIANT-JOB-STORE-STALE"),
    (*_PERSIST, ERR),
  ),
  _role(
    "sidecar-persist-file_complete_ingest_mark",
    _PERSIST,
    _PERSIST,
    (*_PERSIST, ERR),
  ),
  _role(
    "sidecar-persist-zero_host_ingest_mark",
    _PERSIST,
    _PERSIST,
    (*_PERSIST, ERR),
  ),
  _role(
    "sealed-archive-pool",
    f"{NA_PREFIX}manual CLI (sync_timedb_archive.py), not run by supervisord",
    f"{NA_PREFIX}manual CLI, outside the live smoke",
    ("SYNC-T0-ONE-ORCHESTRATOR", ERR),
  ),
  _role(
    "daily-tar-restore-renew",
    ("SYNC-STALL-PROGRESS",),
    ("SYNC-STALL-PROGRESS",),
    (
      "SYNC-FORBIDDEN-DUAL-ZSTD-RESTORE",
      "SYNC-INVARIANT-TWO-RESTORES",
      "SYNC-INVARIANT-DECOMP-TMP-STALE",
      "SYNC-INVARIANT-PRE-RESTORE-STALE",
      ERR,
    ),
    kind="external_role",
  ),
  _helper("hps-log-drain", "external_role"),
  _helper("idle-pool-recover", "external_role"),
  _helper("worker", "external_role"),
  *(
    Component(
      f"kind:{k}",
      "job_kind",
      ("SYNC-STALL-QUEUE-NO-ACK",),
      ("SYNC-STALL-QUEUE-NO-ACK",),
      (
        "SYNC-INVARIANT-DEAD-LETTER-TERMINAL"
        if k == "ingest"
        else "SYNC-INVARIANT-PENDING-NOT-BUSY",
      ),
    )
    for k in JOB_KINDS
  ),
  *(
    Component(
      f"stage:{s}", "stage", _STUCK, _STUCK, (ERR,), fail_patterns=_STAGE_FAIL
    )
    for s in DAY_CLOSE_STAGES
  ),
  Component(
    "subsystem:boot-steps",
    "subsystem",
    ("SYNC-T0-BOOT-READY", "SYNC-T0-DEADEND"),
    ("SYNC-T0-BOOT-READY",),
    (
      "SYNC-T0-DEADEND",
      "SYNC-T0-JOB-STORE",
      "SYNC-INVARIANT-PERSISTENCE-RESET",
    ),
  ),
  Component(
    "subsystem:deploy-identity",
    "subsystem",
    f"{NA_PREFIX}one value per boot",
    f"{NA_PREFIX}one value per boot",
    ("SYNC-DEPLOY-SKEW", "SYNC-T0-ABI"),
  ),
  Component(
    "subsystem:shutdown-drain",
    "subsystem",
    ("SYNC-T0-PREVIOUS-EXIT",),
    ("SYNC-T0-PREVIOUS-EXIT",),
    ("SYNC-T0-PREVIOUS-EXIT",),
  ),
  Component(
    "subsystem:legacy-gz-migration",
    "subsystem",
    _STUCK,
    _STUCK,
    ("SYNC-OPERATOR-ACTION", ERR),
    log_patterns=(r"legacy gz", r"legacy_gz", r"migrate_legacy_gz"),
  ),
  Component(
    "subsystem:quarantine",
    "subsystem",
    ("SYNC-QUARANTINE-GROWTH",),
    f"{NA_PREFIX}event-driven",
    ("SYNC-QUARANTINE-GROWTH", ERR),
    log_patterns=(r"[Qq]uarantin",),
  ),
  Component(
    "subsystem:db-gate",
    "subsystem",
    ("SYNC-GATE-DRAIN",),
    ("SYNC-GATE-DRAIN", "SYNC-STALL-ACK-THRASH"),
    ("SYNC-STALL-ACK-THRASH", ERR),
    log_patterns=(r"gate_skip", r"waiting_on_ingest", r"head_tail_ingested"),
  ),
  Component(
    "subsystem:space-admission",
    "subsystem",
    ("SYNC-T2-ADVANCE",),
    ("SYNC-STALL-RSS-HOLD",),
    (ERR,),
    log_patterns=(
      r"archive_space_admit deny",
      r"space_pressure deny",
      r"tar salvaged",
      r"\brss_(?:hold|release)\b",
    ),
  ),
  Component(
    "subsystem:write-behind",
    "subsystem",
    _PERSIST,
    _PERSIST,
    (*_PERSIST, ERR),
    log_patterns=(r"write-behind",),
  ),
  Component(
    "subsystem:dead-letters",
    "subsystem",
    ("SYNC-QUEUE-NOT-DRAINING",),
    ("SYNC-QUEUE-NOT-DRAINING",),
    (
      "SYNC-OPERATOR-ACTION",
      "SYNC-INVARIANT-DEAD-LETTER-TERMINAL",
      "SYNC-FORBIDDEN-DEAD-LETTER-MEMBERS-STORE",
    ),
  ),
  Component(
    "subsystem:codon-bridge",
    "subsystem",
    ("SYNC-STALL-CODON-SLOTS",),
    ("SYNC-STALL-CODON-SLOTS",),
    ("SYNC-CODON",),
  ),
  Component(
    "subsystem:lease-steal",
    "subsystem",
    ("SYNC-REAPED-GROWTH",),
    ("SYNC-STALL-ORPHAN-INFLIGHT",),
    ("SYNC-REAPED-GROWTH", ERR),
    log_patterns=(
      r"stole dead-owner leases",
      r"runtime steal",
      r"reaped kind=",
      r"reap error",
    ),
  ),
  Component(
    "subsystem:archive-backlog",
    "subsystem",
    ("SYNC-ARCHIVE-DRAIN", "SYNC-T1-DAYCLOSE-CADENCE"),
    ("SYNC-T2-ADVANCE", "SYNC-STALL-FALSE-DONE"),
    ("SYNC-INVARIANT-TAR-ZST-DUAL",),
  ),
  Component(
    "subsystem:ingest-bands",
    "subsystem",
    ("SYNC-T1-HOT-BAND",),
    ("SYNC-STALL-HOT-BAND-STARVATION",),
    ("SYNC-STALL-ALONE-PROGRESS",),
  ),
)
COMPONENTS: dict[str, Component] = {c.name: c for c in REGISTRY}
ANY_FAIL_RE = re.compile(
  "|".join(f"(?:{p})" for c in REGISTRY for p in c.fail_patterns)
)

KNOWN_ISSUES: tuple[KnownIssue, ...] = (
  KnownIssue(
    id="CODON-MEMORYERROR",
    finding_prefixes=("SYNC-CODON",),
    signature=r"codon parse_file failed|MemoryError",
    reason=(
      "codon parse_file failed -> RuntimeError: MemoryError ingest"
      " failures are tracked as TODO.md item 4 (owned elsewhere)"
    ),
    expires=date(2027, 1, 31),
  ),
)


def components_for_check(check_id: str) -> list[str]:
  """Return the names of components that name ``check_id``.

  Args:
    check_id (str): Check or finding id.

  Returns:
    list[str]: Component names in registry order.

  Examples:
    >>> components_for_check("SYNC-T0-PREVIOUS-EXIT")
    ['subsystem:shutdown-drain']
  """
  return [c.name for c in REGISTRY if check_id in c.check_ids]


def component_for_role(role: str | None) -> str | None:
  """Map a log prefix role to its component name.

  ``worker:<pool>`` is the worker process role; a thread index suffix
  (``day-close_3``, ``ingest-write-7``) is dropped.

  Args:
    role (str | None): ``Record.role``.

  Returns:
    str | None: ``role:<name>``, or None for an unregistered role.

  Examples:
    >>> component_for_role("ingest-write-7")
    'role:ingest-write-pool'
    >>> component_for_role("worker:ingest")
    'role:worker'
  """
  if not role:
    return None
  if role.startswith("worker:"):
    role = "worker"
  for candidate in (role, _ROLE_SUFFIX_RE.sub("", role)):
    candidate = _ROLE_ALIASES.get(candidate, candidate)
    if f"role:{candidate}" in COMPONENTS:
      return f"role:{candidate}"
  return None


def attach_covers(findings: Iterable[Finding]) -> None:
  """Fill empty ``covers`` from the registry (components naming the id).

  Args:
    findings (Iterable[Finding]): Findings to update in place.

  Returns:
    None

  Examples:
    >>> f = Finding("SYNC-T0-ABI", "info", "deploy", "deploy-skew")
    >>> attach_covers([f])
    >>> f.covers
    ['role:main', 'subsystem:deploy-identity']
  """
  for f in findings:
    if not f.covers:
      f.covers = components_for_check(f.id)


def required_components(selected_checks: Iterable[str]) -> list[str]:
  """Return components that at least one selected check evaluates.

  Args:
    selected_checks (Iterable[str]): Check ids run this tier (invariant
      ids included).

  Returns:
    list[str]: Component names in registry order.

  Examples:
    >>> required_components(["SYNC-T0-PREVIOUS-EXIT"])
    ['subsystem:shutdown-drain']
  """
  chosen = set(selected_checks)
  return [c.name for c in REGISTRY if chosen.intersection(c.check_ids)]


def coverage_findings(
  findings: Iterable[Finding], required: Iterable[str]
) -> list[Finding]:
  """Return ``SYNC-COVERAGE-<component>`` for each silent component.

  Args:
    findings (Iterable[Finding]): Every finding of the run (any severity,
      ``n/a`` and ``skipped`` included).
    required (Iterable[str]): Components the run's checks should cover.

  Returns:
    list[Finding]: One harness fail per required component that no
    finding lists in ``covers``.

  Examples:
    >>> [f.id for f in coverage_findings([], ["role:main"])]
    ['SYNC-COVERAGE-ROLE-MAIN']
  """
  covered = {name for f in findings for name in f.covers}
  return [
    Finding(
      f"SYNC-COVERAGE-{COMPONENTS[name].finding_suffix}",
      "fail",
      "harness",
      "real-data",
      message=f"no check evaluated component {name} in this run",
      expected="at least one finding (n/a and skipped count)",
      actual="none",
      covers=[name],
    )
    for name in required
    if name not in covered
  ]


def apply_known_issues(
  findings: Iterable[Finding],
  today: date,
  issues: tuple[KnownIssue, ...] = KNOWN_ISSUES,
) -> list[Finding]:
  """Downgrade warn/fail findings that match an unexpired known issue.

  Args:
    findings (Iterable[Finding]): Findings of the run.
    today (date): Analysis date (UTC).
    issues (tuple[KnownIssue, ...]): Known issues to apply.

  Returns:
    list[Finding]: Same order; a matching finding becomes ``info`` tagged
    ``KNOWN_ISSUE_TAG`` until ``expires`` and keeps its severity tagged
    ``KNOWN_ISSUE_EXPIRED_TAG`` after it.

  Examples:
    >>> f = Finding(
    ...   "SYNC-CODON",
    ...   "warn",
    ...   "data",
    ...   "real-data",
    ...   message="codon parse_file failed n=3",
    ... )
    >>> apply_known_issues([f], date(2026, 12, 1))[0].severity
    'info'
  """
  out: list[Finding] = []
  for f in findings:
    issue = next(
      (
        i
        for i in issues
        if f.severity in ("warn", "fail")
        and f.id.startswith(i.finding_prefixes)
        and re.search(i.signature, f"{f.message}\n{f.body_excerpt or ''}")
      ),
      None,
    )
    if issue is None:
      out.append(f)
    elif today <= issue.expires:
      out.append(
        replace(
          f,
          severity="info",
          message=f"{f.message} (known issue {issue.id} until"
          f" {issue.expires.isoformat()}: {issue.reason})",
          tags=[*f.tags, KNOWN_ISSUE_TAG],
        )
      )
    else:
      out.append(replace(f, tags=[*f.tags, KNOWN_ISSUE_EXPIRED_TAG]))
  return out


def load_acknowledged(path: Path = ACKNOWLEDGED_PATH) -> tuple[Acknowledgement, ...]:
  """Read and validate the acknowledge list.

  Args:
    path (Path): ``{"schema_version": 1, "items": [...]}`` document; each
      item holds every ``_ACK_FIELDS`` key, ``expires`` as ``YYYY-MM-DD``
      and a non-blank ``reason``.

  Returns:
    tuple[Acknowledgement, ...]: Items in file order.

  Raises:
    ValueError: The file is unreadable, not that shape, or an item is
      incomplete; the message starts with ``acknowledged``.

  Examples:
    >>> all(a.reason for a in load_acknowledged())
    True
  """
  try:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("schema_version") != 1:
      raise ValueError("expected schema_version 1")
    acks = []
    for item in doc["items"]:
      missing = [k for k in _ACK_FIELDS if not str(item.get(k, "")).strip()]
      if missing:
        raise ValueError(f"item {item} lacks {', '.join(missing)}")
      acks.append(
        Acknowledgement(
          **{k: item[k] for k in _ACK_FIELDS[:4]},
          expires=date.fromisoformat(item["expires"]),
        )
      )
  except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
    raise ValueError(f"acknowledged list {path}: {exc}") from exc
  return tuple(acks)


def apply_acknowledged(
  findings: Iterable[Finding],
  host: str | None,
  today: date,
  acks: tuple[Acknowledgement, ...],
) -> list[Finding]:
  """Report acknowledged items of warn/fail findings as acknowledged.

  An item is a string entry of ``actual`` or a row's ``day``. A finding
  whose every item has an unexpired acknowledgement for ``host`` becomes
  ``info`` tagged ``ACKNOWLEDGED_TAG``; one with other items keeps its
  severity with ``actual`` narrowed to those. An expired acknowledgement
  counts as none and tags the finding ``ACKNOWLEDGED_EXPIRED_TAG``. The
  message lists each acknowledged item with its expiry and reason.

  Args:
    findings (Iterable[Finding]): Findings of the run.
    host (str | None): This host's name (a domain suffix is dropped);
      None applies nothing.
    today (date): Analysis date (UTC).
    acks (tuple[Acknowledgement, ...]): ``load_acknowledged()`` result.

  Returns:
    list[Finding]: Same order.

  Examples:
    >>> ack = Acknowledgement("h", "X", "d1", "why", date(2027, 1, 1))
    >>> f = Finding("X", "fail", "data", "real-data", actual=["d1"])
    >>> apply_acknowledged([f], "h.example", date(2026, 12, 2), (ack,))[
    ...   0
    ... ].severity
    'info'
  """
  short = (host or "").split(".")[0]
  out: list[Finding] = []
  for f in findings:
    mine = {
      a.item: a for a in acks if a.host == short and a.finding_id == f.id
    }
    items = f.actual if isinstance(f.actual, list) else []
    keys = [i.get("day") if isinstance(i, dict) else i for i in items]
    if f.severity not in ("warn", "fail") or not mine.keys() & set(keys):
      out.append(f)
      continue
    live = {k: a for k, a in mine.items() if today <= a.expires}
    rest = [i for i, k in zip(items, keys, strict=True) if k not in live]
    noted = "; ".join(
      f"{k} until {a.expires.isoformat()}: {a.reason}"
      for k, a in live.items()
      if k in keys
    )
    tags = list(f.tags)
    if len(live) < len(mine.keys() & set(keys)):
      tags.append(ACKNOWLEDGED_EXPIRED_TAG)
    if not live:
      out.append(replace(f, tags=tags))
    elif rest:
      out.append(
        replace(f, actual=rest, message=f"{f.message} (acknowledged: {noted})")
      )
    else:
      out.append(
        replace(
          f,
          severity="info",
          message=f"{f.message} (acknowledged: {noted})",
          tags=[*tags, ACKNOWLEDGED_TAG],
        )
      )
  return out


def live_constants() -> tuple[dict[str, tuple[str, ...]] | None, str | None]:
  """Import the code constants the registry mirrors, if the package exists.

  Returns:
    tuple[dict | None, str | None]: ``({"roles", "external_roles",
    "stages"}, None)`` from ``hpcperfstats.dbload.lib.sync_timedb_roles``,
    or ``(None, reason)`` when it cannot be imported.

  Examples:
    >>> consts, err = live_constants()
    >>> err is None or isinstance(err, str)
    True
  """
  try:
    from hpcperfstats.dbload.lib import sync_timedb_roles as roles
  except Exception as exc:
    return None, f"{type(exc).__name__}: {exc}"
  return {
    "roles": tuple(roles.SYNC_TIMEDB_THREAD_ROLES),
    "external_roles": tuple(roles.EXTERNAL_THREAD_ROLES),
    "stages": tuple(roles.DAY_CLOSE_STAGES),
  }, None


def registry_drift(consts: dict[str, tuple[str, ...]]) -> list[str]:
  """Describe differences between the registry mirrors and code constants.

  Args:
    consts (dict[str, tuple[str, ...]]): ``live_constants()`` result.

  Returns:
    list[str]: One line per mismatching tuple; empty when in sync.

  Examples:
    >>> registry_drift(
    ...   {
    ...     "roles": SYNC_TIMEDB_THREAD_ROLES,
    ...     "external_roles": EXTERNAL_THREAD_ROLES,
    ...     "stages": DAY_CLOSE_STAGES,
    ...   }
    ... )
    []
  """
  mirrors = {
    "roles": SYNC_TIMEDB_THREAD_ROLES,
    "external_roles": EXTERNAL_THREAD_ROLES,
    "stages": DAY_CLOSE_STAGES,
  }
  return [
    f"{key}: registry {list(mirrors[key])} != code {list(consts.get(key, ()))}"
    for key in mirrors
    if tuple(consts.get(key, ())) != mirrors[key]
  ]

"""Every sync_timedb log line, token and pattern the smoke checks read.

One row per line or token: ``id``, a regex with named groups, the doc anchor
that explains it, the tiers that use it, the record kind it gives a parsed
line, and the Group E item (``E1``..``E9``) when the code does not emit it
yet. ``logparse`` classifies lines from this table, so renaming a log line is
a one-row edit here; a line removed from the code moves its literal to
``REMOVED_LINES`` so the drift test proves no doc or rule still greps it.

Drift rules (``hpcperfstats/tests/test_sync_smoke_signatures.py``):

- ``origin="code"``: ``literal`` appears in a ``sync_timedb*`` module (or a
  module named in ``modules``), unless ``planned_item`` is set.
- ``origin="absent"``: ``literal`` must not appear there (a regression line).
- ``origin="external"``: text from Postgres or psycopg; ``note`` says which.
- ``origin="facts"``: not a log line; ``regex`` runs on process command
  lines from the facts collector.
- ``literal`` is a substring of every line ``regex`` matches (the parser
  tests it before running the regex), and ``example`` matches ``regex``.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  SD (str): Stall-signatures reference, checkout-relative.
  VD (str): Verify-sync_timedb how-to, checkout-relative.
  TIERS (tuple[str, ...]): Valid tier names.
  LINE_KINDS (tuple[str, ...]): Record kinds a line signature may give.
  SIGNATURE_KINDS (tuple[str, ...]): ``LINE_KINDS`` plus ``token`` and
    ``stall``.
  ORIGINS (tuple[str, ...]): Valid ``origin`` values.
  TRIGGERS (tuple[str, ...]): When a forbidden match fails a check: on any
    match, on dozens of matches in the window, or on a count that grows
    between tiers.
  PLANNED_ITEMS (tuple[str, ...]): Group E item ids.
  BODY_FACET (str): Optional leading ``janitor:`` / ``ingest:`` /
    ``archive:`` body facet that ``log_print`` puts before the text.
  SIGNATURES (tuple[Signature, ...]): The table.
  REMOVED_LINES (tuple[str, ...]): Literals of lines taken out of the code;
    no doc, rule, signature or ``sync_timedb*`` module may contain them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

SD = "docs/reference/sync-timedb-stall-signatures.md"
VD = "docs/how-to/operate/verify-sync-timedb.md"

TIERS = ("t0", "t1", "t2")
LINE_KINDS = (
  "census",
  "status",
  "progress_day",
  "stage_enter",
  "stage_exit",
  "dead_letter",
  "boot_ready",
  "thread_start",
  "action_required",
  "forbidden",
  "error",
  "warn",
  "other",
)
SIGNATURE_KINDS = (*LINE_KINDS, "token", "stall")
ORIGINS = ("code", "absent", "external", "facts")
TRIGGERS = ("any", "dozens", "growing")
PLANNED_ITEMS = tuple(f"E{n}" for n in range(1, 10))
BODY_FACET = r"(?:(?:janitor|ingest|archive):\s*)?"


@dataclass(frozen=True, slots=True)
class Signature:
  """One log line, census or status token, stall pattern or forbidden line.

  Attributes:
    id (str): UPPER-KEBAB id; checks prefix it (``SYNC-STALL-...``).
    regex (str): Pattern with named groups, run with ``search`` on the
      record message (on a process command line for ``origin="facts"``).
    doc_anchor (str): ``<checkout-relative doc>#<heading slug>``.
    tiers (tuple[str, ...]): Tiers whose checks read it.
    kind (str): One of ``SIGNATURE_KINDS``.
    planned_item (str | None): ``E1``..``E9`` while the code does not emit
      it yet, else None.
    literal (str): Fixed text of the line or token (see module rules).
    origin (str): One of ``ORIGINS``.
    modules (tuple[str, ...]): Checkout-relative non-``sync_timedb*``
      modules that emit the literal.
    parent (str | None): For a token, the id of the line that carries it.
    trigger (str): For a forbidden line, one of ``TRIGGERS``.
    example (str): A message the regex matches.
    note (str): Why the entry exists or where external text comes from.
    pattern (re.Pattern[str]): ``regex`` compiled once.
  """

  id: str
  regex: str
  doc_anchor: str
  tiers: tuple[str, ...]
  kind: str
  planned_item: str | None = None
  literal: str = ""
  origin: str = "code"
  modules: tuple[str, ...] = ()
  parent: str | None = None
  trigger: str = "any"
  example: str = ""
  note: str = ""
  pattern: re.Pattern[str] = field(init=False, repr=False, compare=False)

  def __post_init__(self) -> None:
    """Compile ``regex`` into ``pattern`` (the dataclass is frozen).

    Returns:
      None

    Examples:
      >>> _line("X", "census", "ab", "#a").pattern.pattern
      'ab'
    """
    object.__setattr__(self, "pattern", re.compile(self.regex))


def _line(
  sid: str,
  kind: str,
  literal: str,
  anchor: str,
  *,
  regex: str | None = None,
  tiers: tuple[str, ...] = TIERS,
  example: str = "",
  **extra: str | tuple[str, ...] | None,
) -> Signature:
  """Build a line signature whose regex defaults to the escaped literal.

  Args:
    sid (str): Signature id.
    kind (str): Record kind from ``LINE_KINDS``.
    literal (str): Fixed text of the line.
    anchor (str): Doc anchor.
    regex (str | None): Pattern; ``re.escape(literal)`` when None.
    tiers (tuple[str, ...]): Tiers that read it.
    example (str): Matching message; the literal itself when empty.
    **extra (str | tuple[str, ...] | None): Other ``Signature`` fields
      (``planned_item``, ``origin``, ``modules``, ``trigger``, ``note``).

  Returns:
    Signature: The row.

  Examples:
    >>> _line("A", "other", "x=", "#a").example
    'x='
  """
  return Signature(
    id=sid,
    regex=regex if regex is not None else re.escape(literal),
    doc_anchor=anchor,
    tiers=tiers,
    kind=kind,
    literal=literal,
    example=example or literal,
    **extra,
  )


def _tokens(
  parent: str,
  names: tuple[str, ...],
  anchor: str,
  *,
  tiers: tuple[str, ...] = TIERS,
  planned_item: str | None = None,
) -> tuple[Signature, ...]:
  """Build one token signature per ``name=`` on the ``parent`` line.

  Args:
    parent (str): Id of the line that carries the tokens.
    names (tuple[str, ...]): Token keys.
    anchor (str): Doc anchor.
    tiers (tuple[str, ...]): Tiers that read them.
    planned_item (str | None): Group E item when not emitted yet.

  Returns:
    tuple[Signature, ...]: Rows with ids ``<parent>-<NAME>``.

  Examples:
    >>> _tokens("CENSUS", ("busy",), "#a")[0].id
    'CENSUS-BUSY'
  """
  return tuple(
    Signature(
      id=f"{parent}-{name.upper().replace('_', '-')}",
      regex=rf"(?:^|\s){re.escape(name)}=(?P<value>\S*)",
      doc_anchor=anchor,
      tiers=tiers,
      kind="token",
      planned_item=planned_item,
      literal=f"{name}=",
      parent=parent,
      example=f"{name}=7",
    )
    for name in names
  )


def _stall(
  sid: str, regex: str, literal: str, example: str, note: str
) -> Signature:
  """Build a stall-pattern row (a window function over parsed records).

  Args:
    sid (str): Pattern id (``STALL-...``).
    regex (str): Pattern for the line the window reads.
    literal (str): Fixed text that line carries.
    example (str): A message the window reads.
    note (str): The SD pattern row it encodes.

  Returns:
    Signature: The row.

  Examples:
    >>> _stall("STALL-X", "a", "a", "a b", "n").kind
    'stall'
  """
  return Signature(
    id=sid,
    regex=regex,
    doc_anchor=f"{SD}#stall-patterns",
    tiers=TIERS,
    kind="stall",
    literal=literal,
    example=example,
    note=note,
  )


_SUMMARY = f"{SD}#orchestrator-summary-lines"
_INGEST = f"{SD}#ingest-lines"
_DAY_CLOSE = f"{SD}#archive-and-day_close-lines"
_THREADS = f"{SD}#thread-titles-and-log-prefixes"
_MUST_NOT = f"{SD}#lines-that-must-not-appear"
_DEAD_END = f"{VD}#verify-dead-end-remediation"
_T12 = ("t1", "t2")
_DAY = r"(?P<day>\d{4}-\d{2}-\d{2})"

SIGNATURES: tuple[Signature, ...] = (
  _line(
    "CENSUS",
    "census",
    "queue_orchestrator census ",
    _SUMMARY,
    example="queue_orchestrator census ingest=3/0 total_completed=7",
  ),
  _line(
    "STATUS",
    "status",
    "queue_orchestrator status ",
    _SUMMARY,
    example="queue_orchestrator status ingest_hot=0/0 ingest_catchup=0/0",
  ),
  _line(
    "PROGRESS-DAY",
    "progress_day",
    "queue_orchestrator progress day=",
    _SUMMARY,
    regex=rf"queue_orchestrator progress day={_DAY}",
    example="queue_orchestrator progress day=2026-11-27 dc_run=2",
  ),
  _line(
    "STAGE-ENTER",
    "stage_enter",
    "queue_orchestrator day_close stage_enter day=",
    _DAY_CLOSE,
    regex=(
      rf"queue_orchestrator day_close stage_enter day={_DAY}"
      r" stage=(?P<stage>\S+)"
    ),
    example="queue_orchestrator day_close stage_enter day=2026-11-27"
    " stage=wait_on_ingest",
  ),
  _line(
    "STAGE-EXIT",
    "stage_exit",
    "queue_orchestrator day_close stage_exit day=",
    _DAY_CLOSE,
    regex=(
      rf"queue_orchestrator day_close stage_exit day={_DAY}"
      r" stage=(?P<stage>\S+)(?: result=(?P<result>\S+))?"
    ),
    example="queue_orchestrator day_close stage_exit day=2026-11-27"
    " stage=wait_on_ingest result=yielded reason=wait_on_ingest",
  ),
  _line(
    "STAGE-PROGRESS",
    "other",
    "queue_orchestrator day_close stage_progress day=",
    _DAY_CLOSE,
    regex=(
      rf"queue_orchestrator day_close stage_progress day={_DAY}"
      r" stage=(?P<stage>\S+)"
    ),
    example="queue_orchestrator day_close stage_progress day=2026-11-01"
    " stage=reconcile_merge members_done=4 advancing=true",
  ),
  _line(
    "DAY-CLOSE-VACATE",
    "other",
    "queue_orchestrator day_close vacate day=",
    _DAY_CLOSE,
    regex=(
      rf"queue_orchestrator day_close vacate day={_DAY}"
      r".* outcome=(?P<outcome>\S+)"
    ),
    tiers=_T12,
    example="queue_orchestrator day_close vacate day=2026-11-14"
    " identity=/d/2026-11-14.tar outcome=yielded held_s=0.4",
  ),
  _line(
    "DAY-CLOSE-TAR-DROP",
    "other",
    "queue_orchestrator day_close tar_drop day=",
    _DAY_CLOSE,
    tiers=_T12,
  ),
  _line(
    "SEAL-SLOT-RESERVED",
    "other",
    "seal_slot reserved_for=",
    _DAY_CLOSE,
    regex=rf"seal_slot reserved_for={_DAY} refused=(?P<key>\S+)",
    tiers=_T12,
    example="INFO: seal_slot reserved_for=2026-10-19"
    " refused=/d/2026-11-12.tar waiters=2",
  ),
  _line(
    "STALL-CONFIRMED",
    "other",
    "stall_confirmed",
    _DAY_CLOSE,
    regex=r"\bstall_confirmed\b",
    tiers=_T12,
  ),
  _line(
    "DEAD-LETTER",
    "dead_letter",
    "queue_orchestrator dead_letter kind=",
    _INGEST,
    regex=(
      r"queue_orchestrator dead_letter kind=(?P<job_kind>\S+)"
      r" identity=(?P<identity>\S+)"
    ),
    example="queue_orchestrator dead_letter kind=ingest identity=/a/x"
    " attempt=5 reason=timeout cycle=0 readmit_at=None",
  ),
  _line(
    "DEAD-LETTER-TERMINAL",
    "dead_letter",
    "queue_orchestrator dead_letter terminal kind=",
    _INGEST,
    tiers=_T12,
    example="ERROR: queue_orchestrator dead_letter terminal kind=day_close"
    " identity=/d/2026-11-01.tar reason=x (day stays in census)",
  ),
  _line(
    "DEAD-LETTER-TERMINAL-QUARANTINE",
    "dead_letter",
    "terminal quarantine path=",
    _INGEST,
    regex=(
      r"queue_orchestrator dead_letter terminal quarantine"
      r" path=(?P<path>\S+) moved=(?P<moved>\S+)"
    ),
    tiers=_T12,
    example="ERROR: queue_orchestrator dead_letter terminal quarantine"
    " path=/a/x moved=False failure_class=code_fault",
  ),
  _line(
    "DEAD-LETTER-READMIT",
    "dead_letter",
    "queue_orchestrator dead_letter readmit n=",
    _INGEST,
    tiers=_T12,
  ),
  _line(
    "DEAD-LETTER-NOW",
    "dead_letter",
    "queue_orchestrator day_close dead_letter_now id=",
    _DAY_CLOSE,
    example="ERROR: queue_orchestrator day_close dead_letter_now"
    " id=/d/2026-11-01.tar outcome=seal_guard_after_merge",
  ),
  _line(
    "REVERIFY-EXHAUSTED",
    "error",
    "queue_orchestrator day_close reverify_cycles exhausted",
    _DEAD_END,
    tiers=_T12,
  ),
  _line(
    "SEALED-INTEGRITY-FAILED",
    "error",
    "sealed integrity sweep failed path=",
    _DEAD_END,
    regex=(
      r"sealed integrity sweep failed path=(?P<path>\S+)"
      r".* action=(?P<action>\S+)"
    ),
    tiers=_T12,
    example="ERROR: sealed integrity sweep failed path=/d/x.tar.zst"
    " readable_members=1 expected_members=2"
    " action=operator_restore_needed err=''",
  ),
  _line(
    "SEALED-INTEGRITY-INCONCLUSIVE",
    "other",
    "sealed integrity sweep inconclusive path=",
    f"{SD}#census-sidecars",
    tiers=_T12,
    example="WARN: sealed integrity sweep inconclusive path=/d/x.tar.zst"
    " err=TimeoutError: 'lock' (no census row; retried)",
  ),
  _line(
    "LEGACY-GZ-KEPT",
    "error",
    "legacy gz kept gz=",
    f"{SD}#legacy-gzip-migration-lines",
    regex=r"legacy gz kept gz=(?P<gz>\S+) reason=(?P<reason>\S+)",
    tiers=_T12,
    example="ERROR legacy gz kept gz=/d/x.tar.gz reason=zst_missing",
  ),
  _line(
    "ACTION-REQUIRED",
    "action_required",
    "ACTION_REQUIRED kind=",
    _DEAD_END,
    regex=(
      rf"^{BODY_FACET}ACTION_REQUIRED kind=(?P<action>dead_letter_terminal"
      r"|reverify_exhausted|operator_restore_needed|legacy_gz_kept)\b"
    ),
    tiers=_T12,
    example="ACTION_REQUIRED kind=legacy_gz_kept ERROR legacy gz kept"
    " gz=/d/x.tar.gz reason=zst_missing",
  ),
  _line(
    "BOOT-READY",
    "boot_ready",
    "queue_orchestrator boot_ready ",
    _SUMMARY,
    tiers=("t0",),
    example="queue_orchestrator boot_ready archive_dir=/a pid=7"
    " process_id=ab flock=held build=unknown abi=3.14t gil=0"
    " job_store=present previous_exit=clean exit_code=143",
  ),
  _line(
    "THREAD-START",
    "thread_start",
    "queue_orchestrator thread_start role=",
    _THREADS,
    regex=r"queue_orchestrator thread_start role=(?P<role>\S+)",
    tiers=("t0",),
    example="queue_orchestrator thread_start role=populate-pool",
  ),
  _line(
    "BOOT-DISCOVER",
    "other",
    "queue_orchestrator boot discover seen=",
    f"{VD}#run-t0",
    tiers=("t0",),
  ),
  _line(
    "DISCOVER-SEEN",
    "other",
    "queue_orchestrator discover seen=",
    _SUMMARY,
    regex=r"queue_orchestrator discover seen=(?P<seen>\d+)",
    example="queue_orchestrator discover seen=12 ingest=3 append=0"
    " day_close=0 skipped=9 daily_scan_day_close=0",
    note="periodic rescan summary; the boot pass logs BOOT-DISCOVER",
  ),
  _line(
    "PYTHON-ABI",
    "other",
    "python_abi executable=",
    f"{VD}#run-t0",
    regex=(
      r"python_abi executable=(?P<exe>\S+)"
      r" Py_GIL_DISABLED=(?P<gil_disabled>\S+)"
    ),
    tiers=("t0",),
    modules=("hpcperfstats/dbload/lib/python_abi_startup_log.py",),
    example="python_abi executable=/opt/python3.14t/bin/python3.14t"
    " Py_GIL_DISABLED=1",
  ),
  _line(
    "CODON-PARSE-STATUS",
    "other",
    "codon_parse status=",
    f"{VD}#verify-the-codon-parse-bridge",
    regex=r"codon_parse status=(?P<status>\S+)",
    tiers=("t0",),
    example="codon_parse status=enabled module=x",
  ),
  _line(
    "CODON-PARSE-FAILED",
    "error",
    "codon parse_file failed",
    f"{VD}#verify-the-codon-parse-bridge",
  ),
  _line(
    "NOT-HEAD-TAIL-INGESTED",
    "other",
    "not_head_tail_ingested",
    f"{VD}#check-the-archive-and-delete-db-gate",
    tiers=_T12,
  ),
  _line("INGEST-FILL-EMPTY", "other", "ingest fill empty deep_queue", _INGEST),
  _line(
    "INGEST-FILL-UNDER-CAPACITY", "other", "ingest fill under-capacity", _INGEST
  ),
  _line("STUCK-COHORT-RECYCLE", "other", "stuck_cohort_recycle", _INGEST),
  _line("INGEST-TIMEOUT", "other", "ingest per-file timeout path=", _INGEST),
  _line(
    "ARCHIVE-JOB-DONE",
    "other",
    "archive_job_done day=",
    _DAY_CLOSE,
    regex=rf"archive_job_done day={_DAY}.* outcome=(?P<outcome>\S+)",
    example="INFO: archive_job_done day=2026-11-01 elapsed_s=1.0"
    " outcome=ok tar_bytes=0",
  ),
  _line(
    "RSS-HOLD",
    "other",
    "rss_hold",
    f"{SD}#memory-admission-lines",
    regex=r"queue_orchestrator rss_hold rss_mib=(?P<rss_mib>\d+)",
    example="queue_orchestrator rss_hold rss_mib=9 limit_mib=8 inflight=2",
  ),
  _line(
    "PROGRESS-STAGE",
    "other",
    "progress stage=",
    _INGEST,
    regex=(
      r"(?:^|\s)progress stage=(?P<stage>\S+) path=(?P<path>\S+)"
      r" advancing=(?P<advancing>true|false)"
    ),
    example="progress stage=zstd_decompress path=/d/x.tar.decomp.tmp"
    " advancing=false idle_s=1.0 metric=bytes",
  ),
  _line(
    "DEAD-END-SNAPSHOT-VERIFIED",
    "other",
    "dead_end migration snapshot verified",
    _DEAD_END,
    tiers=("t0",),
  ),
  _line(
    "DAY-REMAINDER-REBUILT",
    "other",
    "queue_orchestrator day_remainder rebuilt",
    _DEAD_END,
    tiers=("t0",),
  ),
  _line(
    "QUARANTINE-BOOT-RESTORE",
    "other",
    "quarantine boot restore",
    _DEAD_END,
    tiers=("t0",),
  ),
  *_tokens(
    "CENSUS",
    ("total_ingested", "total_completed", "busy", "codon_slot_occ"),
    _SUMMARY,
  ),
  *_tokens("CENSUS", ("ingest", "append", "discover", "day_close"), _SUMMARY),
  *_tokens(
    "CENSUS",
    ("fill_block", "legacy_gz_days", "legacy_gz_kept"),
    _SUMMARY,
  ),
  *_tokens(
    "CENSUS",
    (
      "uptime_s",
      "census_gap_s",
      "total_day_complete",
      "total_tar_delete",
      "total_dead_letter",
      "total_gate_skip",
      "total_ingest_handoff",
    ),
    _SUMMARY,
  ),
  *_tokens(
    "CENSUS",
    (
      "coord_idle_s",
      "dc_stage",
      "dead_letter",
      "persist",
      "codon_respawn_n",
      "sealed_map_q",
      "populate_q",
      "populate_deferred_append",
      "integrity",
      "seal_slot_waiters",
      "seal_slot_oldest_waiter",
    ),
    _SUMMARY,
  ),
  *_tokens(
    "STATUS",
    ("ingest_hot", "ingest_catchup", "oldest_day", "oldest_age_s"),
    _SUMMARY,
  ),
  *_tokens("STATUS", ("orphan_inflight",), _SUMMARY),
  Signature(
    id="STATUS-Q-DELTA",
    regex=(
      r"(?:^|\s)(?P<queue>ingest_hot|ingest_catchup|ingest|append|discover"
      r"|day_close)_q_delta=(?P<value>\S*)"
    ),
    doc_anchor=_SUMMARY,
    tiers=TIERS,
    kind="token",
    literal="_q_delta=",
    parent="STATUS",
    example="append_q_delta=7",
    note="omitted while the queue delta is 0",
  ),
  *_tokens(
    "STATUS",
    ("days_open", "days_age_eligible", "open_tar", "dual_tar_zst", "tar_gz"),
    _SUMMARY,
    tiers=_T12,
  ),
  *_tokens(
    "PROGRESS-DAY",
    (
      "complete",
      "incomplete_raw",
      "yielded",
      "deferred_age",
      "verify_failed",
      "tar_delete",
      "gate_skip",
      "ingest_handoff",
      "reconstruct_enq",
      "incomplete_seen",
      "dc_run",
    ),
    _SUMMARY,
  ),
  *_tokens(
    "PROGRESS-DAY",
    ("sealed", "gz_migrated", "gz_merged", "reconcile"),
    _SUMMARY,
    tiers=_T12,
  ),
  *_tokens("DAY-CLOSE-VACATE", ("held_s",), _DAY_CLOSE, tiers=_T12),
  _stall(
    "STALL-QUEUE-NO-ACK",
    r"queue_orchestrator status .*_q_delta=",
    "_q_delta=",
    "queue_orchestrator status ingest_hot=0/0 append_q_delta=0",
    "Queues non-zero, queued delta near 0, no day ACKs",
  ),
  _stall(
    "STALL-ORPHAN-INFLIGHT",
    r"\borphan_inflight=",
    "orphan_inflight=",
    "queue_orchestrator status ingest_hot=0/0 orphan_inflight=discover:2",
    "Inflight without busy=",
  ),
  _stall(
    "STALL-ACK-THRASH",
    r"queue_orchestrator progress day=\S+ .*\bgate_skip=",
    "gate_skip=",
    "queue_orchestrator progress day=2026-11-27 gate_skip=3",
    "gate_skip= without ingest_handoff=",
  ),
  _stall(
    "STALL-FALSE-DONE",
    r"queue_orchestrator census ",
    "queue_orchestrator census ",
    "queue_orchestrator census ingest=0/0 total_completed=5",
    "Empty queues and no reconstruct_enq= or incomplete_seen= on a backlog"
    " site",
  ),
  _stall(
    "STALL-COMPLETION-RATE",
    r"queue_orchestrator census .*\btotal_completed=",
    "total_completed=",
    "queue_orchestrator census ingest=64/900 total_completed=5",
    "Census ingest= at the full pool, deep map, frozen total_completed",
  ),
  _stall(
    "STALL-HOT-BAND-STARVATION",
    r"queue_orchestrator status .*\bingest_catchup=",
    "ingest_catchup=",
    "queue_orchestrator status ingest_hot=0/40 ingest_catchup=22/0",
    "ingest_catchup inflight above catchup_cap while ingest_hot is queued deep",
  ),
  _stall(
    "STALL-ALONE-PROGRESS",
    r"ingest fill empty deep_queue.*\bfill_block=skip_file_cache_pressure",
    "ingest fill empty deep_queue",
    "queue_orchestrator ingest fill empty deep_queue local_inflight=0"
    " fill_block=skip_file_cache_pressure",
    "ingest fill empty deep_queue ... local_inflight=0 ..."
    " fill_block=skip_file_cache_pressure with frozen total_completed",
  ),
  _stall(
    "STALL-DAY-CLOSE-PRE-STAGE",
    r"queue_orchestrator census .*\bday_close=",
    "day_close=",
    "queue_orchestrator census ingest=0/0 day_close=4/61",
    "day_close= sticky at sync_day_close_max_inflight with no stage_enter"
    " lines",
  ),
  _line(
    "FORBIDDEN-DB-LOCK-WAIT",
    "forbidden",
    "DB lock wait",
    _MUST_NOT,
    origin="absent",
    note="in-process lock around ORM writes; removed from the write path",
  ),
  _line(
    "FORBIDDEN-WRITE-STAGE-STATEMENT-TIMEOUT",
    "forbidden",
    "canceling statement due to statement timeout",
    _MUST_NOT,
    regex=(
      r"canceling statement due to statement timeout.*host_data_ingest_stage"
      r"|host_data_ingest_stage.*canceling statement due to statement timeout"
    ),
    origin="external",
    example="canceling statement due to statement timeout"
    " CONTEXT: COPY host_data_ingest_stage",
    note="Postgres server error text; only on the write-stage table",
  ),
  _line(
    "FORBIDDEN-ALREADY-IN-PROGRESS",
    "forbidden",
    "another command is already in progress",
    _MUST_NOT,
    origin="external",
    trigger="dozens",
    note="psycopg error text; one is a rollback, dozens per file a leak",
  ),
  _line(
    "FORBIDDEN-DEAD-LETTER-MEMBERS-STORE",
    "forbidden",
    "ArchiveMembersStoreUnavailableError",
    _MUST_NOT,
    regex=(
      r"queue_orchestrator dead_letter kind=ingest\s.*"
      r"ArchiveMembersStoreUnavailableError"
    ),
    trigger="growing",
    example="queue_orchestrator dead_letter kind=ingest identity=/a/x"
    " attempt=5 reason=ArchiveMembersStoreUnavailableError cycle=0",
    note="append-inflight defer not applied when the count grows",
  ),
  _line(
    "FORBIDDEN-DUAL-ZSTD-RESTORE",
    "forbidden",
    ".tar.decomp.tmp",
    _MUST_NOT,
    regex=(
      r"\bzstd\b.*\s-d\b.*-o\s*\S*/"
      r"(?P<day>\d{4}-\d{2}-\d{2})\.tar\.decomp\.tmp"
    ),
    origin="facts",
    example="zstd -d -q -o /d/2026-11-04.tar.decomp.tmp /d/2026-11-04.tar.zst",
    note="two such processes for one day are two restores of one tar",
  ),
)

REMOVED_LINES: tuple[str, ...] = (
  "removing stats file (day raw removal preflight)",
  "queue_orchestrator day_close claim day=",
  "Reading Chunk Data",
  "populate deferred while append inflight",
)

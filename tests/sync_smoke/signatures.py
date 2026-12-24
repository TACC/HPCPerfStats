"""Every sync_timedb log line, token and pattern the smoke checks read.

One row per line or token: ``id``, a regex with named groups, the doc anchor
that explains it, the tiers that use it, the record kind it gives a parsed
line, and the Group E item (``E1``..``E9``) when the code does not emit it
yet. ``smoke_core.logparse`` classifies lines from this table, so renaming a
log line is a one-row edit here; a line removed from the code moves its
literal to ``REMOVED_LINES`` so the drift test proves no doc or rule still
greps it.

Drift rules (``hpcperfstats/tests/test_sync_smoke_signatures.py``):

- ``origin="code"``: ``literal`` appears in a ``sync_timedb*`` or
  ``daemon_*`` module (or a module named in ``modules``), unless
  ``planned_item`` is set.
- ``origin="absent"``: ``literal`` must not appear there (a regression line).
- ``origin="external"``: text from Postgres or psycopg; ``note`` says which.
- ``origin="facts"``: not a log line; ``regex`` runs on process command
  lines from the facts collector.
- ``literal`` is a substring of every line ``regex`` matches (the parser
  tests it before running the regex), and ``example`` matches ``regex``.

The row type and the ``line`` / ``tokens`` / ``stall`` builders come from
``smoke_core.signature``.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  SD (str): Stall-signatures reference, checkout-relative.
  VD (str): Verify-sync_timedb how-to, checkout-relative.
  PLANNED_ITEMS (tuple[str, ...]): Group E item ids.
  SIGNATURES (tuple[Signature, ...]): The table.
  REMOVED_LINES (tuple[str, ...]): Literals of lines taken out of the code;
    no doc, rule, signature or ``sync_timedb*`` module may contain them.
"""

from __future__ import annotations

from dataclasses import replace

from smoke_core.signature import (
  BODY_FACET,
  TIERS,
  Signature,
  line,
  stall,
  tokens,
)

SD = "docs/reference/sync-timedb-stall-signatures.md"
VD = "docs/how-to/operate/verify-sync-timedb.md"

PLANNED_ITEMS = tuple(f"E{n}" for n in range(1, 10))

_SUMMARY = f"{SD}#orchestrator-summary-lines"
_INGEST = f"{SD}#ingest-lines"
_DAY_CLOSE = f"{SD}#archive-and-day_close-lines"
_THREADS = f"{SD}#thread-titles-and-log-prefixes"
_MUST_NOT = f"{SD}#lines-that-must-not-appear"
_DEAD_END = f"{VD}#verify-dead-end-remediation"
_STALLS = f"{SD}#stall-patterns"
_T12 = ("t1", "t2")
_DAY = r"(?P<day>\d{4}-\d{2}-\d{2})"

SIGNATURES: tuple[Signature, ...] = (
  line(
    "CENSUS",
    "census",
    "queue_orchestrator census ",
    _SUMMARY,
    example="queue_orchestrator census ingest=3/0 total_completed=7",
  ),
  line(
    "STATUS",
    "status",
    "queue_orchestrator status ",
    _SUMMARY,
    example="queue_orchestrator status ingest_hot=0/0 ingest_catchup=0/0",
  ),
  line(
    "PROGRESS-DAY",
    "progress_day",
    "queue_orchestrator progress day=",
    _SUMMARY,
    regex=rf"queue_orchestrator progress day={_DAY}",
    example="queue_orchestrator progress day=2026-11-27 dc_run=2",
  ),
  line(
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
  line(
    "DAY-CLOSE-STALLED",
    "error",
    "day_close stage stalled",
    _DAY_CLOSE,
    regex=(
      rf"day_close stage stalled\b.*?day={_DAY} stage=(?P<stage>\S+)"
      r" idle_s=(?P<idle_s>\d+)"
    ),
    example="ERROR: day_close stage stalled day=2026-11-27 stage=seal"
    " idle_s=1812 n=1 threads=day-close_0 stack=a.py:1:f",
  ),
  line(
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
  line(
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
  line(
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
  line(
    "DAY-CLOSE-SEAL-QUIET-WAIT",
    "other",
    "queue_orchestrator day_close seal_quiet_wait day=",
    _DAY_CLOSE,
    regex=(
      rf"queue_orchestrator day_close seal_quiet_wait day={_DAY}"
      r" reason=(?P<reason>\S+)"
    ),
    tiers=_T12,
    example="queue_orchestrator day_close seal_quiet_wait day=2026-11-07"
    " reason=append_pending",
    note="at most once per hour per day; census seal_quiet_wait= counts them",
  ),
  line(
    "DAY-CLOSE-TAR-DROP",
    "other",
    "queue_orchestrator day_close tar_drop day=",
    _DAY_CLOSE,
    tiers=_T12,
  ),
  line(
    "SEAL-SLOT-RESERVED",
    "other",
    "seal_slot reserved_for=",
    _DAY_CLOSE,
    regex=rf"seal_slot reserved_for={_DAY} refused=(?P<key>\S+)",
    tiers=_T12,
    example="INFO: seal_slot reserved_for=2026-10-19"
    " refused=/d/2026-11-12.tar waiters=2",
  ),
  line(
    "STALL-CONFIRMED",
    "other",
    "stall_confirmed",
    _DAY_CLOSE,
    regex=r"\bstall_confirmed\b",
    tiers=_T12,
  ),
  line(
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
  line(
    "DEAD-LETTER-TERMINAL",
    "dead_letter",
    "queue_orchestrator dead_letter terminal kind=",
    _INGEST,
    tiers=_T12,
    example="ERROR: queue_orchestrator dead_letter terminal kind=day_close"
    " identity=/d/2026-11-01.tar reason=x (day stays in census)",
  ),
  line(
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
  line(
    "DEAD-LETTER-READMIT",
    "dead_letter",
    "queue_orchestrator dead_letter readmit n=",
    _INGEST,
    tiers=_T12,
  ),
  line(
    "DEAD-LETTER-NOW",
    "dead_letter",
    "queue_orchestrator day_close dead_letter_now id=",
    _DAY_CLOSE,
    example="ERROR: queue_orchestrator day_close dead_letter_now"
    " id=/d/2026-11-01.tar outcome=seal_guard_after_merge",
  ),
  line(
    "DEAD-LETTER-TERMINAL-RETRY",
    "dead_letter",
    "queue_orchestrator dead_letter terminal_retry kind=",
    _DEAD_END,
    tiers=_T12,
    example="ERROR: queue_orchestrator dead_letter terminal_retry"
    " kind=day_close identity=/d/2026-11-01.tar reason=error changed=build",
  ),
  line(
    "DEAD-LETTER-TERMINAL-HELD",
    "dead_letter",
    "queue_orchestrator dead_letter terminal_held kind=",
    _DEAD_END,
    tiers=_T12,
    example="ERROR: queue_orchestrator dead_letter terminal_held"
    " kind=day_close identity=/d/2026-11-01.tar reason=error (retried once"
    " its tar, its zst or the build changes)",
  ),
  line(
    "MERGE-FAILED",
    "error",
    "queue_orchestrator day_close merge_failed day=",
    _DAY_CLOSE,
    regex=rf"queue_orchestrator day_close merge_failed day={_DAY}",
    example="ERROR: queue_orchestrator day_close merge_failed day=2026-11-01"
    " zst=/d/2026-11-01.tar.zst (a member the open tar lacks could not be"
    " copied from it)",
  ),
  line(
    "SEAL-ZST-EXCEEDS-TAR",
    "other",
    "Seal refused: existing zst byte sum exceeds tar",
    _DAY_CLOSE,
    regex=(
      r"Seal refused: existing zst byte sum exceeds tar"
      r" \(zst=(?P<zst_bytes>\d+) tar=(?P<tar_bytes>\d+)\): \S*/"
      rf"{_DAY}\.tar\.zst"
    ),
    example="Seal refused: existing zst byte sum exceeds tar (zst=20 tar=10):"
    " /d/2026-11-01.tar.zst",
  ),
  line(
    "TAR-KEY-COLLISION",
    "other",
    "tar member key collision tar=",
    _DAY_CLOSE,
    regex=rf"tar member key collision tar=\S*/{_DAY}\.tar",
    example="WARN: tar member key collision tar=/d/2026-11-01.tar key=h/1"
    " names=['a/h/1', 'b/h/1']",
  ),
  line(
    "APPEND-SMALLER-COPY",
    "other",
    "archive append adds a smaller copy archive=",
    _DAY_CLOSE,
    example="WARNING archive append adds a smaller copy archive=/d/x.tar"
    " member=h/1 raw_size=5 archived_size=9",
  ),
  line(
    "SPACE-RELEASE",
    "other",
    "queue_orchestrator space_release days=",
    _DAY_CLOSE,
    example="queue_orchestrator space_release days=3 raw_deleted=900"
    " tars_dropped=2 free=1.2T",
  ),
  line(
    "DAY-REMAINDER-CORRECTED",
    "other",
    "queue_orchestrator day_remainder corrected day=",
    _SUMMARY,
    tiers=_T12,
    example="WARN: queue_orchestrator day_remainder corrected day=2026-11-01"
    " kind=append was=3 now=0",
  ),
  line(
    "REVERIFY-EXHAUSTED",
    "error",
    "queue_orchestrator day_close reverify_cycles exhausted",
    _DEAD_END,
    tiers=_T12,
  ),
  line(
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
  line(
    "SEALED-INTEGRITY-INCONCLUSIVE",
    "other",
    "sealed integrity sweep inconclusive path=",
    f"{SD}#census-sidecars",
    tiers=_T12,
    example="WARN: sealed integrity sweep inconclusive path=/d/x.tar.zst"
    " err=TimeoutError: 'lock' (no census row; retried)",
  ),
  line(
    "SEAL-GUARD-MERGE",
    "other",
    "seal guard: tar lacks existing zst members",
    f"{SD}#seal-guard-merge",
    regex=(
      r"seal guard: tar lacks existing zst members"
      r" missing_members=(?P<missing>\d+) .*zst=\S*/"
      rf"{_DAY}\.tar\.zst -> reconcile_merge"
    ),
    example="WARNING seal guard: tar lacks existing zst members"
    " missing_members=3 sample=h1/1767225600 zst=/d/2026-11-01.tar.zst"
    " -> reconcile_merge",
  ),
  line(
    "LEGACY-GZ-KEPT",
    "error",
    "legacy gz kept gz=",
    f"{SD}#legacy-gzip-migration-lines",
    regex=r"legacy gz kept gz=(?P<gz>\S+) reason=(?P<reason>\S+)",
    tiers=_T12,
    example="ERROR legacy gz kept gz=/d/x.tar.gz reason=zst_missing",
  ),
  line(
    "ACTION-REQUIRED",
    "action_required",
    "ACTION_REQUIRED kind=",
    _DEAD_END,
    regex=(
      rf"^{BODY_FACET}ACTION_REQUIRED kind=(?P<action>dead_letter_terminal"
      r"|reverify_exhausted|operator_restore_needed|legacy_gz_kept"
      r"|archive_data_loss_near|sealed_archive_full)\b"
    ),
    tiers=_T12,
    example="ACTION_REQUIRED kind=legacy_gz_kept ERROR legacy gz kept"
    " gz=/d/x.tar.gz reason=zst_missing",
  ),
  line(
    "BOOT-READY",
    "boot_ready",
    "queue_orchestrator boot_ready ",
    _SUMMARY,
    tiers=("t0",),
    example="queue_orchestrator boot_ready archive_dir=/a pid=7"
    " process_id=ab flock=held build=unknown abi=3.14t gil=0"
    " job_store=present previous_exit=clean exit_code=143",
  ),
  line(
    "THREAD-START",
    "thread_start",
    "queue_orchestrator thread_start role=",
    _THREADS,
    regex=r"queue_orchestrator thread_start role=(?P<role>\S+)",
    tiers=("t0",),
    example="queue_orchestrator thread_start role=populate-pool",
  ),
  line(
    "BOOT-DISCOVER",
    "other",
    "queue_orchestrator boot discover seen=",
    f"{VD}#run-t0",
    tiers=("t0",),
  ),
  line(
    "DISCOVER-SEEN",
    "other",
    "queue_orchestrator discover seen=",
    _SUMMARY,
    regex=r"queue_orchestrator discover seen=(?P<seen>\d+)",
    example="queue_orchestrator discover seen=12 ingest=3 append=0"
    " day_close=0 skipped=9 daily_scan_day_close=0",
    note="periodic rescan summary; the boot pass logs BOOT-DISCOVER",
  ),
  line(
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
  line(
    "CODON-PARSE-STATUS",
    "other",
    "codon_parse status=",
    f"{VD}#verify-the-codon-parse-bridge",
    regex=r"codon_parse status=(?P<status>\S+)",
    tiers=("t0",),
    example="codon_parse status=enabled module=x",
  ),
  line(
    "CODON-PARSE-FAILED",
    "error",
    "codon parse_file failed",
    f"{VD}#verify-the-codon-parse-bridge",
  ),
  line(
    "NOT-HEAD-TAIL-INGESTED",
    "other",
    "not_head_tail_ingested",
    f"{VD}#check-the-archive-and-delete-db-gate",
    tiers=_T12,
  ),
  line("INGEST-FILL-EMPTY", "other", "ingest fill empty deep_queue", _INGEST),
  line(
    "INGEST-FILL-UNDER-CAPACITY", "other", "ingest fill under-capacity", _INGEST
  ),
  line("STUCK-COHORT-RECYCLE", "other", "stuck_cohort_recycle", _INGEST),
  line("INGEST-TIMEOUT", "other", "ingest per-file timeout path=", _INGEST),
  line(
    "INGEST-FILE",
    "other",
    "ingest file path=",
    _INGEST,
    regex=r"ingest file path=\S+ outcome=(?P<outcome>\S+)",
    example="ingest file path=/a/h/1767225600 outcome=db_skip elapsed_s=0.4"
    " timeout_s=0.0 ingest_ok=yes archive=yes db_skip=full_scan"
    " size_bytes=9",
  ),
  *tokens(
    "INGEST-FILE",
    ("db_skip", "elapsed_s", "parse_elapsed_s", "postgres_s", "stats_rows"),
    _INGEST,
  ),
  line(
    "ARCHIVE-JOB-DONE",
    "other",
    "archive_job_done day=",
    _DAY_CLOSE,
    regex=rf"archive_job_done day={_DAY}.* outcome=(?P<outcome>\S+)",
    example="INFO: archive_job_done day=2026-11-01 elapsed_s=1.0"
    " outcome=ok tar_bytes=0",
  ),
  line(
    "RSS-HOLD",
    "other",
    "rss_hold",
    f"{SD}#memory-admission-lines",
    regex=r"queue_orchestrator rss_hold rss_mib=(?P<rss_mib>\d+)",
    example="queue_orchestrator rss_hold rss_mib=9 limit_mib=8 inflight=2",
  ),
  line(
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
  line(
    "DEAD-END-SNAPSHOT-VERIFIED",
    "other",
    "dead_end migration snapshot verified",
    _DEAD_END,
    tiers=("t0",),
  ),
  line(
    "DAY-REMAINDER-REBUILT",
    "other",
    "queue_orchestrator day_remainder rebuilt",
    _DEAD_END,
    tiers=("t0",),
  ),
  line(
    "QUARANTINE-BOOT-RESTORE",
    "other",
    "quarantine boot restore",
    _DEAD_END,
    tiers=("t0",),
  ),
  line(
    "QUARANTINE-PERIODIC-RESTORE",
    "other",
    "quarantine periodic restore restored=",
    _DEAD_END,
    regex=r"quarantine periodic restore restored=(?P<restored>\d+)",
    tiers=_T12,
    example="INFO: quarantine periodic restore restored=3",
    note="idle reconstruct pass; logged only when it restored a file",
  ),
  line(
    "SUBPROCESS-STOPPED",
    "other",
    "subprocess stopped stage=",
    _DAY_CLOSE,
    regex=(
      r"subprocess stopped stage=(?P<stage>\S+) path=(?P<path>\S+)"
      r" reason=(?P<reason>\S+)"
    ),
    example="subprocess stopped stage=zstd_decompress"
    " path=/d/2026-11-16.tar.decomp.tmp reason=shutdown",
    note="drain stopped a restore, its verify or a day_close seal compress",
  ),
  line(
    "APPEND-STOPPED",
    "other",
    "queue_orchestrator append stopped path=",
    _DAY_CLOSE,
    regex=(
      r"queue_orchestrator append stopped path=(?P<path>\S+)"
      r" reason=(?P<reason>\S+)"
    ),
    example="queue_orchestrator append stopped path=/d/2026-11-16.tar"
    " reason=shutdown",
    note="requeued with no attempt bump",
  ),
  line(
    "STAGE-EXIT-UNARCHIVED-RAW",
    "other",
    "unarchived_raw n=",
    _DAY_CLOSE,
    regex=(
      rf"queue_orchestrator day_close stage_exit day={_DAY}"
      r" stage=seal result=yielded reason=unarchived_raw n=(?P<n>\d+)"
    ),
    tiers=_T12,
    example="queue_orchestrator day_close stage_exit day=2026-11-16"
    " stage=seal result=yielded reason=unarchived_raw n=2",
    note="closed raw named for the day in no archive; handed to ingest",
  ),
  line(
    "STAGE-EXIT-UNARCHIVED-RAW-GATE",
    "other",
    "unarchived_raw_gate n=",
    _DAY_CLOSE,
    regex=(
      rf"queue_orchestrator day_close stage_exit day={_DAY}"
      r" stage=seal result=yielded reason=unarchived_raw_gate n=(?P<n>\d+)"
    ),
    tiers=_T12,
    example="queue_orchestrator day_close stage_exit day=2026-11-16"
    " stage=seal result=yielded reason=unarchived_raw_gate n=1",
    note="a live segment named for the day holds the seal (bounded hold)",
  ),
  line(
    "STAGE-EXIT-SEAL-ENOSPC",
    "other",
    "env:ENOSPC",
    _DAY_CLOSE,
    regex=(
      rf"queue_orchestrator day_close stage_exit day={_DAY}"
      r" stage=(?P<stage>seal|reconcile_merge) result=yielded"
      r" reason=env:ENOSPC"
    ),
    tiers=_T12,
    example="queue_orchestrator day_close stage_exit day=2026-11-28"
    " stage=seal result=yielded reason=env:ENOSPC",
    note="seal refused by archive_space_admit; deferred, nothing verified",
  ),
  line(
    "DAY-CLOSE-RAW-GATE-EXPIRED",
    "other",
    "day_close raw_gate expired day=",
    _DAY_CLOSE,
    regex=(
      rf"day_close raw_gate expired day={_DAY} n=(?P<n>\d+)"
      r" reason=(?P<reason>\S+)"
    ),
    tiers=_T12,
    example="day_close raw_gate expired day=2026-11-16 n=1 reason=max_hold"
    " held_s=172800",
    note="the live-segment hold ended; the segment takes the late path",
  ),
  line(
    "LATE-HOLD-BEGIN",
    "other",
    "append late_hold begin day=",
    _DAY_CLOSE,
    regex=(
      rf"append late_hold begin day={_DAY} pending_bytes=(?P<pending>\d+)"
      r" sealed_bytes=(?P<sealed>\d+)"
    ),
    tiers=_T12,
    example="append late_hold begin day=2026-11-16 pending_bytes=77391216"
    " sealed_bytes=507529790104",
    note="once per day; the first pending time is persisted",
  ),
  line(
    "LATE-HOLD-RELEASE",
    "other",
    "append late_hold release day=",
    _DAY_CLOSE,
    regex=(
      rf"append late_hold release day={_DAY}"
      r" reason=(?P<reason>fraction|max_hold) held_s=(?P<held_s>\d+)"
    ),
    tiers=_T12,
    example="append late_hold release day=2026-11-16 reason=max_hold"
    " held_s=172800 pending_bytes=77391216",
    note="once per day per process; the restore batch may still wait",
  ),
  line(
    "LATE-HOLD-SAVE-FAILED",
    "warn",
    "append late_hold save failed path=",
    _DAY_CLOSE,
    regex=r"append late_hold save failed path=(?P<path>\S+)",
    example="WARN: append late_hold save failed"
    " path=/a/.sync_timedb_late_append_hold.json err=OSError(28, 'ENOSPC')",
    note="the in-memory hold continues; a restart restarts the hold clock",
  ),
  line(
    "RESTORE-RESUME",
    "other",
    "archive: restore resume path=",
    _DAY_CLOSE,
    regex=r"archive: restore resume path=(?P<path>\S+) offset=(?P<offset>\d+)",
    modules=("hpcperfstats/dbload/lib/zstd_cli.py",),
    example="archive: restore resume path=/d/2026-11-16.tar.decomp.tmp"
    " offset=1048576",
  ),
  line(
    "RESTORE-RESUME-CHECKPOINT-FAILED",
    "warn",
    "restore resume checkpoint failed path=",
    _DAY_CLOSE,
    regex=r"restore resume checkpoint failed path=(?P<path>\S+)",
    modules=("hpcperfstats/dbload/lib/zstd_cli.py",),
    example="WARN: restore resume checkpoint failed"
    " path=/d/2026-11-16.tar.decomp.tmp err=OSError(28, 'ENOSPC')",
    note="the restore continues; the last durable offset stands",
  ),
  *tokens(
    "CENSUS",
    ("total_ingested", "total_completed", "busy", "codon_slot_occ"),
    _SUMMARY,
  ),
  *tokens("CENSUS", ("ingest", "append", "discover", "day_close"), _SUMMARY),
  *tokens(
    "CENSUS",
    ("fill_block", "legacy_gz_days", "legacy_gz_kept", "seal_quiet_wait"),
    _SUMMARY,
  ),
  *tokens(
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
  *tokens(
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
  *tokens(
    "CENSUS",
    ("append_writers", "parked", "restoring", "restore_held", "late_held"),
    _SUMMARY,
  ),
  *tokens("CENSUS", ("raw_gate_held",), _SUMMARY, tiers=_T12),
  *tokens("CENSUS", ("space", "free", "resume_at"), _SUMMARY),
  *tokens("CENSUS", ("listend_floor", "hard_reserve"), _SUMMARY),
  *(
    replace(sig, modules=("hpcperfstats/dbload/lib/archive_space_budget.py",))
    for sig in tokens(
      "CENSUS", ("ledger", "restored_n", "never_removed"), _SUMMARY
    )
  ),
  *(
    replace(sig, modules=("hpcperfstats/dbload/lib/archive_space_forecast.py",))
    for sig in tokens(
      "CENSUS",
      ("loss_eta_h", "node_spool_h", "reclaim_per_h", "sealed_full_days"),
      _SUMMARY,
    )
  ),
  *tokens(
    "STATUS",
    ("ingest_hot", "ingest_catchup", "oldest_day", "oldest_age_s"),
    _SUMMARY,
  ),
  *tokens("STATUS", ("orphan_inflight",), _SUMMARY),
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
  *tokens(
    "STATUS",
    ("days_open", "days_seal_quiet", "open_tar", "dual_tar_zst", "tar_gz"),
    _SUMMARY,
    tiers=_T12,
  ),
  *tokens(
    "PROGRESS-DAY",
    (
      "complete",
      "incomplete_raw",
      "yielded",
      "deferred_quiet",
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
  *tokens(
    "PROGRESS-DAY",
    ("sealed", "gz_migrated", "gz_merged", "reconcile"),
    _SUMMARY,
    tiers=_T12,
  ),
  *tokens("DAY-CLOSE-VACATE", ("held_s",), _DAY_CLOSE, tiers=_T12),
  stall(
    _STALLS,
    "STALL-QUEUE-NO-ACK",
    r"queue_orchestrator status .*_q_delta=",
    "_q_delta=",
    "queue_orchestrator status ingest_hot=0/0 append_q_delta=0",
    "Queues non-zero, queued delta near 0, no day ACKs",
  ),
  stall(
    _STALLS,
    "STALL-ORPHAN-INFLIGHT",
    r"\borphan_inflight=",
    "orphan_inflight=",
    "queue_orchestrator status ingest_hot=0/0 orphan_inflight=discover:2",
    "Inflight without busy=",
  ),
  stall(
    _STALLS,
    "STALL-ACK-THRASH",
    r"queue_orchestrator progress day=\S+ .*\bgate_skip=",
    "gate_skip=",
    "queue_orchestrator progress day=2026-11-27 gate_skip=3",
    "gate_skip= without ingest_handoff=",
  ),
  stall(
    _STALLS,
    "STALL-FALSE-DONE",
    r"queue_orchestrator census ",
    "queue_orchestrator census ",
    "queue_orchestrator census ingest=0/0 total_completed=5",
    "Empty queues and no reconstruct_enq= or incomplete_seen= on a backlog"
    " site",
  ),
  stall(
    _STALLS,
    "STALL-COMPLETION-RATE",
    r"queue_orchestrator census .*\btotal_completed=",
    "total_completed=",
    "queue_orchestrator census ingest=64/900 total_completed=5",
    "Census ingest= at the full pool, deep map, frozen total_completed",
  ),
  stall(
    _STALLS,
    "STALL-HOT-BAND-STARVATION",
    r"queue_orchestrator status .*\bingest_catchup=",
    "ingest_catchup=",
    "queue_orchestrator status ingest_hot=0/40 ingest_catchup=22/0",
    "ingest_catchup inflight above catchup_cap while ingest_hot is queued deep",
  ),
  stall(
    _STALLS,
    "STALL-ALONE-PROGRESS",
    r"ingest fill empty deep_queue.*\bfill_block=skip_file_cache_pressure",
    "ingest fill empty deep_queue",
    "queue_orchestrator ingest fill empty deep_queue local_inflight=0"
    " fill_block=skip_file_cache_pressure",
    "ingest fill empty deep_queue ... local_inflight=0 ..."
    " fill_block=skip_file_cache_pressure with frozen total_completed",
  ),
  stall(
    _STALLS,
    "STALL-DAY-CLOSE-PRE-STAGE",
    r"queue_orchestrator census .*\bday_close=",
    "day_close=",
    "queue_orchestrator census ingest=0/0 day_close=4/61",
    "day_close= sticky at sync_day_close_max_inflight with no stage_enter"
    " lines",
  ),
  line(
    "FORBIDDEN-DB-LOCK-WAIT",
    "forbidden",
    "DB lock wait",
    _MUST_NOT,
    origin="absent",
    note="in-process lock around ORM writes; removed from the write path",
  ),
  line(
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
  line(
    "FORBIDDEN-ALREADY-IN-PROGRESS",
    "forbidden",
    "another command is already in progress",
    _MUST_NOT,
    origin="external",
    trigger="dozens",
    note="psycopg error text; one is a rollback, dozens per file a leak",
  ),
  line(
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
  line(
    "FORBIDDEN-DUAL-ZSTD-RESTORE",
    "forbidden",
    ".tar.decomp.tmp",
    _MUST_NOT,
    regex=(
      r"(?:\bzstd\b.*\s-d\b.*-o\s*|\brestore-resume\s.*\s)\S*/"
      r"(?P<day>\d{4}-\d{2}-\d{2})\.tar\.decomp\.tmp"
    ),
    origin="facts",
    example="zstd -d -q -o /d/2026-11-04.tar.decomp.tmp /d/2026-11-04.tar.zst",
    note="two such processes for one day (a zstd -d -o or a resumed"
    " bash ... restore-resume pipeline) are two restores of one tar",
  ),
)

REMOVED_LINES: tuple[str, ...] = (
  "removing stats file (day raw removal preflight)",
  "queue_orchestrator day_close claim day=",
  "Reading Chunk Data",
  "populate deferred while append inflight",
  "migrate_legacy_gz wait reason=",
  "Rebuilt daily tar union",
)

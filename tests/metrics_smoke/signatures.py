"""Every update_metrics log line and token the metrics smoke checks read.

One row per line or token: ``id``, a regex with named groups, the doc anchor
that explains it, the tiers that use it and the record kind it gives a
parsed line. ``logparse`` classifies lines from this table, so renaming a
log line is a one-row edit here; a line removed from the code moves its
literal to ``REMOVED_LINES`` so the drift test proves no doc or rule still
greps it.

Drift rules (``hpcperfstats/tests/test_metrics_smoke_signatures.py``):

- ``origin="code"``: ``literal`` appears in ``update_metrics.py``,
  ``lib/metrics.py``, ``lib/performance_rank_refresher.py``,
  ``lib/prewarm_process_pool.py``, ``lib/columnar/codon_bridge.py`` or a
  ``dbload/lib/daemon_*`` module, or in a module named in ``modules``.
- ``literal`` is a substring of every line ``regex`` matches (the parser
  tests it before running the regex), and ``example`` matches ``regex``.

``ACTION_KINDS`` maps each ``ACTION_REQUIRED kind=`` of
``UPDATE_METRICS_ACTION_REQUIRED_KINDS`` to the rows of the lines that
carry it; the regexes do not require the prefix, so an image that logs the
line without it still counts.

The row type and the ``line`` / ``tokens`` builders are
``smoke_core.signature``'s.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  SM (str): update_metrics state machine reference, checkout-relative.
  CENSUS_TOKENS (tuple[str, ...]): Census token keys the checks read.
  BOOT_TOKENS (tuple[str, ...]): ``update_metrics boot_ready`` token keys.
  ACTION_KINDS (dict[str, tuple[str, ...]]): ``ACTION_REQUIRED`` kind to
    the signature ids of the lines that carry it.
  SIGNATURES (tuple[Signature, ...]): The table.
  REMOVED_LINES (tuple[str, ...]): Literals of lines taken out of the code;
    no doc, rule, signature or scanned module may contain them.
"""

from __future__ import annotations

from dataclasses import replace

from smoke_core.signature import TIERS, Signature, line, tokens

SM = "docs/reference/update-metrics-state-machine.md"

_CENSUS = f"{SM}#section-7-operator-census"
_PROCESS = f"{SM}#section-41-process"
_NEG = f"{SM}#section-6-negative-state-exit-table"
_LANE = f"{SM}#section-45-backfill-lane"
_T12 = ("t1", "t2")
_DB_UNAVAILABLE = "hpcperfstats/dbload/lib/db_unavailable.py"
_PYTHON_ABI = "hpcperfstats/dbload/lib/python_abi_startup_log.py"

CENSUS_TOKENS: tuple[str, ...] = (
  "uptime_s",
  "census_gap_s",
  "contract",
  "pass",
  "idle_s",
  "phaseb",
  "brake",
  "ready_oldest_s",
  "pub_ef_age_s",
  "totals",
  "jobs",
  "queue",
  "scan",
  "readiness",
  "strict",
  "deferred",
  "batch",
  "fail",
  "fail_kinds",
  "prewarm",
  "pub_ef",
  "mem_gib",
  "gc",
  "backfill",
  "census_error",
)
BOOT_TOKENS: tuple[str, ...] = (
  "pid",
  "process_id",
  "build",
  "abi",
  "gil",
  "mode",
  "contract",
  "codon",
  "codon_required",
  "pool",
  "workers",
  "days",
  "backfill",
  "memory_budget_gib",
  "previous_exit",
  "exit_code",
  "exit_reason",
  "drain_s",
  "drain_cancelled",
  "stall_reason",
  "stall_detail",
)
ACTION_KINDS: dict[str, tuple[str, ...]] = {
  "stall_exit": ("STALL-EXIT",),
  "codon_unavailable": ("CODON-REFUSED",),
  "backfill_failed_final": ("BACKFILL-FAILED-FINAL",),
  "pub_ef_degraded": ("PUB-EF-DEGRADED", "PUB-EF-ARTIFACTS-DEGRADED"),
}

SIGNATURES: tuple[Signature, ...] = (
  line(
    "CENSUS",
    "census",
    "metrics census",
    _CENSUS,
    regex=r"^metrics census(?:\s|$)",
    example="metrics census uptime_s=600 census_gap_s=60.0 contract=19",
  ),
  *tokens("CENSUS", CENSUS_TOKENS, _CENSUS),
  Signature(
    id="CENSUS-BACKFILL-DB",
    regex=r"(?:^|\s)backfill_db\(hourly\)=(?P<value>\S*)",
    doc_anchor=_CENSUS,
    tiers=TIERS,
    kind="token",
    literal="backfill_db(hourly)=",
    parent="CENSUS",
    example="backfill_db(hourly)=7",
    note="the key holds parentheses, so the generic token parser skips it",
  ),
  line(
    "PASS-DONE",
    "status",
    " done; next pass in ",
    _CENSUS,
    regex=r"metrics scheduler: pass (?P<n>\d+) done; next pass in ",
    example="metrics scheduler: pass 3 done; next pass in 60s pass_s=812.4"
    " done=118 public_ef_last={} performance_rank={}",
  ),
  *tokens("PASS-DONE", ("pass_s", "done"), _CENSUS),
  line(
    "BOOT-READY",
    "boot_ready",
    "update_metrics boot_ready ",
    _CENSUS,
    tiers=("t0",),
    example="update_metrics boot_ready pid=7 process_id=ab mode=continuous"
    " contract=19 codon=enabled previous_exit=clean exit_code=143",
  ),
  *tokens("BOOT-READY", BOOT_TOKENS, _CENSUS, tiers=TIERS),
  line(
    "THREAD-START",
    "thread_start",
    "update_metrics thread_start role=",
    _CENSUS,
    regex=r"update_metrics thread_start role=(?P<role>\S+)",
    tiers=("t0",),
    example="update_metrics thread_start role=census",
  ),
  line(
    "STALL-EXIT",
    "action_required",
    "metrics scheduler: stall exit ",
    _NEG,
    regex=(
      r"metrics scheduler: stall exit triggered"
      r" \(stall_reason=(?P<stall_reason>[^)]*)\)"
    ),
    example="ACTION_REQUIRED kind=stall_exit metrics scheduler: stall exit"
    " triggered (stall_reason=compute_all_failed); exiting for supervisor"
    " restart.",
  ),
  line(
    "CODON-REFUSED",
    "action_required",
    "update_metrics refusing to start: ",
    _PROCESS,
    modules=("hpcperfstats/analysis/metrics/lib/columnar/codon_bridge.py",),
    example="ACTION_REQUIRED kind=codon_unavailable update_metrics refusing"
    " to start: Codon metrics kernel required but unavailable (x)",
    note="SystemExit text on stderr: no [update_metrics:role] prefix",
  ),
  line(
    "BACKFILL-FAILED-FINAL",
    "action_required",
    " times; retrying ",
    _CENSUS,
    regex=(
      r"ACTION_REQUIRED kind=backfill_failed_final .*jid=(?P<jid>\S+)"
      r" failed \d+ times; retrying "
    ),
    tiers=_T12,
    example="ACTION_REQUIRED kind=backfill_failed_final metrics scheduler:"
    " jid=42 failed 5 times; retrying daily (last=worker x)",
  ),
  line(
    "RETRY-DAILY",
    "other",
    " times; retrying ",
    _CENSUS,
    regex=r"jid=(?P<jid>\S+) failed \d+ times; retrying daily",
    example="metrics scheduler: jid=42 failed 5 times; retrying daily"
    " (last=prewarm_failed x)",
  ),
  line(
    "FIRST-FAILURE",
    "other",
    " first failure kind=",
    _CENSUS,
    regex=r"jid=(?P<jid>\S+) first failure kind=(?P<kind>\S+)"
    r" lane=(?P<lane>\S+)(?: suppressed_n=(?P<suppressed>\d+))?",
    example="metrics scheduler: jid=42 first failure"
    " kind=sliding_worker_exception lane=fresh (last=ValueError: x)",
    note="once per jid per backoff cycle, at most FIRST_FAILURE_LOG_BURST"
    " per FIRST_FAILURE_LOG_WINDOW_S; suppressed_n counts the lines held"
    " back since the previous one",
  ),
  line(
    "PUB-EF-DEGRADED",
    "action_required",
    "/pub/ EF refresh degraded ",
    _NEG,
    example="ACTION_REQUIRED kind=pub_ef_degraded metrics scheduler: WARNING"
    " /pub/ EF refresh degraded consecutive=2 degraded_total=2 stats={}",
  ),
  line(
    "PUB-EF-ARTIFACTS-DEGRADED",
    "action_required",
    "/pub/ EF artifacts degraded ",
    _NEG,
    example="ACTION_REQUIRED kind=pub_ef_degraded metrics scheduler: /pub/ EF"
    " artifacts degraded {}",
  ),
  line(
    "PUB-EF-FAILED",
    "error",
    "metrics scheduler: /pub/ EF refresh failed: ",
    _NEG,
  ),
  line(
    "CODON-STATUS",
    "other",
    "codon_metrics status=",
    _PROCESS,
    tiers=("t0",),
    modules=("hpcperfstats/analysis/metrics/lib/columnar/codon_bridge.py",),
    example="codon_metrics status=disabled reason=missing required=1",
  ),
  *tokens("CODON-STATUS", ("status", "required"), _PROCESS, tiers=("t0",)),
  line(
    "PYTHON-ABI",
    "other",
    "python_abi executable=",
    _PROCESS,
    tiers=("t0",),
    modules=(_PYTHON_ABI,),
    example="python_abi executable=/opt/python3.14t/bin/python"
    " Py_GIL_DISABLED=1 sys._is_gil_enabled=false psycopg_impl=c",
  ),
  *(
    replace(sig, modules=(_PYTHON_ABI,))
    for sig in tokens(
      "PYTHON-ABI",
      ("Py_GIL_DISABLED", "psycopg_impl"),
      _PROCESS,
      tiers=("t0",),
    )
  ),
  line(
    "DB-UNAVAILABLE",
    "error",
    "database unavailable, exiting",
    _PROCESS,
    regex=r"(?P<context>\S+): database unavailable, exiting: ",
    modules=(_DB_UNAVAILABLE,),
    example="run_with_db_retry: database unavailable, exiting: server closed"
    " the connection unexpectedly",
  ),
  line(
    "POOL-RESET-ABANDONED",
    "other",
    "abandoned task after pool reset, not exiting",
    _PROCESS,
    regex=r"(?P<context>\S+): abandoned task after pool reset, not exiting",
    modules=(_DB_UNAVAILABLE,),
    example="run_with_db_retry: abandoned task after pool reset, not"
    " exiting: server closed the connection unexpectedly",
    note="a thread a pool reset abandoned; the process lives on, so neither"
    " METRICS-DB-UNAVAILABLE nor METRICS-ERRORS grades it",
  ),
  line(
    "SLIDING-STALL-STACK",
    "other",
    "metrics sliding stall stack",
    f"{SM}#section-43-consumer-and-compute",
    regex=r"metrics sliding stall stack pending=(?P<pending>\d+)"
    r" n=(?P<n>\d+) threads=(?P<threads>\S+) stack=(?P<stack>.*)",
    modules=("hpcperfstats/analysis/metrics/lib/metrics_sliding_session.py",),
    example="metrics sliding stall stack pending=20 n=20"
    " threads=metrics-pool_0,metrics-pool_1,... stack=socket.py:12:recv"
    " < copy_fetch.py:80:run_copy_to_bytes",
    note="diagnostic only: one line per distinct metrics-pool thread stack"
    " when a sliding session stalls, before its refs fail with"
    " sliding_session_stall; no check grades it",
  ),
  line(
    "DRAIN-STACK",
    "other",
    "metrics drain stack",
    _PROCESS,
    regex=r"metrics drain stack after_s=(?P<after_s>\d+)"
    r" n=(?P<n>\d+) threads=(?P<threads>\S+) stack=(?P<stack>.*)",
    example="metrics drain stack after_s=60 n=1 threads=MainThread"
    " stack=threading.py:373:wait < metrics_sliding_session.py:900:"
    "run_metrics_sliding_session",
    note="diagnostic only: one line per distinct thread stack of a process"
    " still draining UPDATE_METRICS_DRAIN_STACK_AFTER_S after SIGTERM, so"
    " a drain_killed exit (pipeline_previous.log) shows what it waited on;"
    " no check grades it",
  ),
  line(
    "DRAIN-CANCEL",
    "other",
    "metrics drain cancel statements",
    _PROCESS,
    regex=r"metrics drain cancel statements n=(?P<n>\d+)"
    r" total=(?P<total>\d+) after_s=(?P<after_s>\d+)",
    example="metrics drain cancel statements n=1 total=1 after_s=0",
    note="diagnostic only: after SIGTERM the census cancels the metrics"
    " workers' in-flight compute statements each poll, at most one line"
    " per DRAIN_CANCEL_LOG_INTERVAL_S; the total reaches the next boot as"
    " the boot_ready drain_cancelled= token, which METRICS-T0-PREVIOUS-EXIT"
    " and METRICS-RESTART grade",
  ),
  line(
    "PROGRESS-STALL-STACK",
    "other",
    "metrics progress stall stack",
    _PROCESS,
    regex=r"metrics progress stall stack idle_s=(?P<idle_s>\d+)"
    r" inflight=(?P<inflight>\d+) n=(?P<n>\d+) threads=(?P<threads>\S+)"
    r" stack=(?P<stack>.*)",
    example="metrics progress stall stack idle_s=956 inflight=120 n=1"
    " threads=MainThread stack=connection.py:495:wait"
    " < metrics.py:2210:_persist_metrics_batch",
    note="diagnostic only: one line per distinct thread stack, once per"
    " episode in which jobs are in flight and none finished for"
    " metrics_run_stall_timeout_s (the batch idle_s METRICS-COMPUTE"
    " grades), so a blocked sliding session shows what it waited on;"
    " no check grades it",
  ),
  line(
    "FIRST-LAST-BOUND",
    "warn",
    "metrics first_last bisection bound ",
    f"{SM}#section-43-consumer-and-compute",
    regex=r"metrics first_last bisection bound jid=(?P<jid>\S+)"
    r" host=(?P<host>\S+) loop=(?P<loop>first|last) steps=(?P<steps>\d+)"
    r".* suppressed_n=(?P<suppressed>\d+)",
    modules=("hpcperfstats/analysis/metrics/lib/metrics_host_data_sql.py",),
    example="WARN metrics first_last bisection bound jid=71526 host=c117-002"
    " loop=first steps=256 start=2026-11-01 00:13:02-05:00"
    " end=2026-11-01 20:13:12-06:00 lo=2026-11-01 06:31:00+00:00"
    " hi=2026-11-01 06:32:00+00:00 t=2026-11-01 06:32:00+00:00 own=True"
    " suppressed_n=0",
    note="a job-bound bisection stopped at FIRST_LAST_BISECT_MAX_STEPS and"
    " failed its job (worker_compute_error); at most one line per"
    " FIRST_LAST_BOUND_LOG_INTERVAL_S, suppressed_n counts the rest",
  ),
  line(
    "PREWARM-KILLED",
    "error",
    "prewarm worker exceeded ",
    _NEG,
    regex=r"prewarm worker exceeded (?P<s>\d+)s(?: without progress)?"
    r" jid=(?P<jid>[^;\s]+)"
    r"(?: last=(?P<last>\S+) elapsed_s=(?P<elapsed>\d+))?; killed",
    example="plot artifact prewarm failed: prewarm worker exceeded 900s"
    " without progress jid=123 last=copy_chunk:812 elapsed_s=2400; killed",
    note="s is the no-progress window, last the child's last progress"
    " label; the optional groups also match the line of a process that"
    " predates the stalled check (a tier window spanning the deploy)",
  ),
  line(
    "PREWARM-WORKER-REPLACED",
    "other",
    "prewarm process pool: worker replaced ",
    _CENSUS,
    example="prewarm process pool: worker replaced reason=x rebuilds=2",
  ),
  line(
    "PREWARM-POOL-READY",
    "other",
    "prewarm process pool: ready processes=",
    _CENSUS,
    tiers=("t0",),
  ),
  line(
    "PLOT-PREWARM-FAILED",
    "other",
    "plot artifact prewarm failed: ",
    _NEG,
  ),
  line(
    "CANDIDATES-READY",
    "other",
    "Candidate iterators ready for ",
    _CENSUS,
    tiers=("t0", "t1"),
    example="Candidate iterators ready for 7 day(s); first keyset",
  ),
  line(
    "LISTING-DONE",
    "other",
    "metrics scheduler: listing done; leaving ",
    _CENSUS,
    tiers=("t0", "t1"),
  ),
  line(
    "LISTING-FAILED",
    "warn",
    "metrics scheduler: listing query failed day=",
    _NEG,
    regex=r"metrics scheduler: listing query failed day=(?P<day>\S+?);",
    example="metrics scheduler: listing query failed day=2026-12-01;"
    " cooling down 60s: canceling statement due to statement timeout",
  ),
  line(
    "RESCAN-FAILED",
    "warn",
    "metrics scheduler: candidate rescan failed day=",
    _CENSUS,
    example="metrics scheduler: candidate rescan failed day=2026-12-01"
    " errors_total=3 OperationalError: x",
  ),
  line(
    "NO-PROGRESS",
    "error",
    "metrics scheduler: no progress for ",
    _NEG,
    example="metrics scheduler: no progress for 900.0s; exiting producer",
  ),
  line(
    "WINDOW-ROLLOVER",
    "other",
    "metrics scheduler: window_rollover today=",
    _CENSUS,
    regex=r"metrics scheduler: window_rollover today=(?P<today>\S+) old_end=",
    tiers=_T12,
    example="metrics scheduler: window_rollover today=2026-12-05"
    " old_end=2026-12-04 new_end=2026-12-05",
  ),
  line(
    "ROLLOVER-CENSUS-FAILED",
    "warn",
    "metrics scheduler: window_rollover census failed",
    _CENSUS,
    tiers=_T12,
  ),
  line(
    "MEMORY-BUDGET",
    "other",
    "metrics scheduler: memory budget bytes=",
    _CENSUS,
    tiers=("t0",),
  ),
  *tokens("MEMORY-BUDGET", ("bytes",), _CENSUS, tiers=("t0",)),
  line(
    "ABSOLUTE-POOL",
    "other",
    "Metrics absolute pool effective_cores=",
    _CENSUS,
    tiers=("t0",),
  ),
  *tokens("ABSOLUTE-POOL", ("metrics_pool_processes",), _CENSUS, tiers=("t0",)),
  line(
    "COMPUTE-COMPLETE",
    "other",
    " compute complete total=",
    _CENSUS,
    example="jid=42 compute complete total=3.1s metrics=1.0s",
  ),
  line(
    "FINISHED-SCHEDULER",
    "other",
    "Finished metrics scheduler mode=",
    _PROCESS,
    regex=r"Finished metrics scheduler mode=(?P<mode>[^:\s]+):",
    example="Finished metrics scheduler mode=strict_date: processed=3",
  ),
  line(
    "BACKFILL-STATUS",
    "other",
    "metrics backfill status: ",
    _LANE,
    note="--backfill-status one-shot; out of the live smoke (D12)",
  ),
  line(
    "FAILED-FINAL-PERSIST",
    "other",
    " failed_final version=",
    _CENSUS,
    example="metrics backfill: jid=42 failed_final version=19 last_error=x",
  ),
  line(
    "RANK-FILLING",
    "other",
    "performance rank: filling filled_total=",
    _CENSUS,
  ),
  line(
    "RANK-FILL-DONE",
    "other",
    "performance rank: fill done filled_total=",
    _CENSUS,
  ),
  line(
    "RANK-RECONCILE",
    "other",
    "performance rank: reconcile lap ",
    _CENSUS,
    example="performance rank: reconcile lap 2 done rewritten_total=9",
  ),
  line(
    "RANK-LISTING-FAILED",
    "warn",
    "performance rank: listing failed: ",
    _CENSUS,
  ),
  line(
    "RANK-JID-FAILED",
    "other",
    " rank refresh failed, skipped: ",
    _CENSUS,
    example="performance rank: jid=42 rank refresh failed, skipped: x",
  ),
)

REMOVED_LINES: tuple[str, ...] = ()

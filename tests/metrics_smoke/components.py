"""update_metrics component registry, thresholds and known issues.

Every component of update_metrics (each thread role of
``UPDATE_METRICS_THREAD_ROLES``, each step of the scheduler and the prewarm
process pool) is one ``Component`` row naming the check ids that watch its
progress, stalls and incorrect behavior, or an ``n/a:`` reason. The checks
in ``checks`` emit findings whose id is the check id, so the registry fills
their ``covers`` (``smoke_core.registry.attach_covers``); the coverage gate
turns a component a run's selected checks should have evaluated but did
not into ``METRICS-COVERAGE-<component>`` (harness layer, exit 3).

``UPDATE_METRICS_THREAD_ROLES``, ``UPDATE_METRICS_ACTION_REQUIRED_KINDS``
and ``BACKFILL_DB_REFRESH_S`` mirror the constants in
``hpcperfstats/analysis/metrics/update_metrics.py`` (that module needs
Django, too heavy for the analyzer), ``RANK_PROGRESS_LOG_INTERVAL_S``
mirrors ``performance_rank_refresher`` and ``METRICS_MIN_RUNTIME_S``
mirrors ``site/lib/machine/cache_utils.py``; the drift tests in ``hpcperfstats/tests/test_metrics_smoke_components.py``
compare them.

Thresholds come from the calibration capture of hpcperfstats01-04
(2026-12-05, about 25 h of pipeline log per site) or, where the capture had
no sample, from the daemon's own constant or INI default named beside them.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  CENSUS_INTERVAL_S (float): Census cadence (mirror of
    ``update_metrics.CENSUS_LOG_INTERVAL_S``).
  CENSUS_GAP_FAIL_S (float): Census gap that fails: five intervals. Every
    calibration site printed the census every 60-62 s while the process
    lived; the longer gaps (120-360 s) came only with restarts.
  BOOT_SLEEP_S (float): supervisord ``sleep 90`` before update_metrics
    starts.
  EARLIEST_SIGNAL_S (float): Seconds after StartedAt before boot_ready and
    a first census can exist (``BOOT_SLEEP_S`` plus one census interval);
    a T0 that ends earlier is too early.
  BOOT_READY_FAIL_S (float): No boot_ready this long after StartedAt fails.
  STALL_EXIT_AFTER_S (float): Mirror of ``STALL_EXIT_AFTER_SECONDS``; a
    producer, rescan, batch or admission idle this long is a stall.
  PREWARM_OLDEST_FAIL_S (float): Oldest pending prewarm that fails
    (``metrics_run_stall_timeout_s`` default: a child past it is killed).
  PASS_INTERVAL_S (float): ``metrics_scheduler_pass_interval_s`` default.
  PASS_IDLE_FAIL_S (float): Census ``state:idle`` spanning this long fails
    (five pass intervals; the loop idles one interval between passes).
  LISTING_OPEN_FAIL_S (float): ``listing:open`` with no finished job for
    this long fails (``metrics_readiness_host_wait_seconds`` default, the
    longest wait the fresh lane allows a job).
  LISTING_FAILS_PER_DAY_FAIL (int): ``listing query failed`` lines for one
    day in one window that fail (each one is a ``LISTING_QUERY_COOLDOWN``
    of the same keyset page; a third is not a transient cancel).
  RANK_PROGRESS_LOG_INTERVAL_S (float): Mirror of the Performance rank
    refresher's ``PROGRESS_LOG_INTERVAL_S``: while it fills it logs its
    first ``filling`` line one interval after its thread starts.
  PUB_EF_INTERVAL_S (float): ``metrics_public_ef_interval_s`` default.
  PUB_EF_AGE_FAIL_S (float): ``pub_ef_age_s`` above two refresh periods
    fails.
  PUB_EF_CONSECUTIVE_FAIL (int): Degraded /pub/ EF refreshes in a row
    (``consecutive=``) that fail. One no-progress watchdog under DB load
    only warns: the pool join still waits for the slow period, so its
    artifact is written.
  ARTIFACT_CATCHUP_INTERVAL_S (float): Mirror of the Phase B interval.
  PHASE_B_AGE_FAIL_S (float): ``phaseb last_age_s`` above two Phase B
    intervals with days due fails.
  Q2_WARN_PCT (float): Admin Monitor Q2 warn band for fresh coverage.
  Q2_FAIL_PCT (float): Admin Monitor Q2 fail band. Every calibration site
    read 54-65 % and must fail.
  ARTIFACT_WARN_PCT (float): Done jobs with plot and detail artifacts
    below this warns (the Q2 warn band). Window-coverage gate failures
    are not done jobs: the gate deletes their artifacts on purpose.
  ARTIFACT_FAIL_PCT (float): Below this fails (the Q2 fail band).
  GATE_FAILED_WARN_PCT (float): Share of window-coverage gate failures
    with some telemetry, among the coverage-window jobs that are not gate
    failures with no telemetry at all, above which ``METRICS-GATE-FAILED``
    warns (operator decision 2026-12-07).
  GATE_FAILED_FAIL_PCT (float): Share above which it fails.
  METRICS_MIN_RUNTIME_S (int): Mirror of the update_metrics runtime
    floor: a job with a known runtime below it is never computed, so its
    version stays NULL and its dirty stamp never clears; the collector
    leaves such jobs out of every count the product filters the same way.
  BACKFILL_DB_REFRESH_S (float): Mirror of
    ``update_metrics.BACKFILL_CENSUS_INTERVAL_S``: census
    ``backfill_db(hourly)`` counts repeat between refreshes, so equal
    counts are flat only across at least this span.
  DIRTY_OLDEST_FAIL_S (float): Oldest ``metrics_dirty_at`` stamp that
    fails. A stamp on a job update_metrics computes is consumed by the
    fresh-window listing or by the backfill lane's dirty pass, which runs
    first in every lane fill, so it clears within hours. Stamps on jobs
    below ``METRICS_MIN_RUNTIME_S`` never clear and the collector does not
    count them; the calibration sites held stamps 28-35 days old counted
    with those short jobs included (one day leaves no doubt).
  COMPLETED_WINDOW (int): Census lines ``done`` must rise across while
    jobs are ready; also the census lines ``failing`` must stay above 0
    for ``METRICS-FAILING`` to fail.
  DEFERRED_RISING_LINES (int): Census lines in a row whose deferred queue
    gauge ``q`` rises at each one before the readiness check warns
    (``quar`` counts quarantines for the process life, so it only rises).
  PREWARM_KILL_FAIL_JOBS (int): Distinct jobs with a killed prewarm worker
    in one window that fail; fewer warn, and one job killed twice fails
    (hpcperfstats04 killed 33 in 25 h).
  FAILING_DAILY_FAIL (int): Census ``fail=...daily:`` value that fails: a
    job that exhausted the backoff and retries daily (hpcperfstats04 held
    31 failing jobs).
  GC_PAUSE_SHARE_WARN (float): Share of wall time in GC pauses that warns.
    The calibration pastes held no ``gc=`` values; 5 % is the share at
    which GC pauses alone cost a metrics thread one job in twenty.
  RESTART_START_SLACK_S (float): Main process start drift between tiers
    that still counts as the same process.
  UPDATE_METRICS_THREAD_ROLES (tuple[str, ...]): Mirror of the constant.
  UPDATE_METRICS_ACTION_REQUIRED_KINDS (tuple[str, ...]): Mirror of the
    constant.
  CENSUS_TOTAL_KEYS (tuple[str, ...]): Census ``totals=`` keys, the
    ``_CENSUS_TOTAL_FIELDS`` names plus ``prewarm_worker_replaced``; each
    only rises for the process life (``METRICS-TOTALS-RESET``).
  REQUIRED_ROLES (tuple[str, ...]): Roles every continuous process starts
    before its first pass ends (``METRICS-T0-ROLES``); the pool roles start
    on their first task and ``completion-reporter`` runs its own thread
    only in one-shot runs.
  POOL_ROLES (dict[str, str]): Pool role to the census evidence that it
    had work (then it must have started).
  COMPONENT_KINDS (tuple[str, ...]): Valid ``Component.kind`` values.
  KNOWN_ISSUES (tuple[KnownIssue, ...]): Findings downgraded to info until
    their expiry date (none: every calibration fault fails).
  ACKNOWLEDGED_PATH (Path): Committed per-host acknowledge list.
  REGISTRY (tuple[Component, ...]): Every component.
  COMPONENTS (dict[str, Component]): ``REGISTRY`` by name.
"""

from __future__ import annotations

from pathlib import Path

from smoke_core.registry import NA_PREFIX, Checks, Component, KnownIssue

CENSUS_INTERVAL_S = 60.0
CENSUS_GAP_FAIL_S = 5 * CENSUS_INTERVAL_S
BOOT_SLEEP_S = 90.0
EARLIEST_SIGNAL_S = BOOT_SLEEP_S + CENSUS_INTERVAL_S
BOOT_READY_FAIL_S = 300.0
STALL_EXIT_AFTER_S = 900.0
PREWARM_OLDEST_FAIL_S = 900.0
PASS_INTERVAL_S = 60.0
PASS_IDLE_FAIL_S = 5 * PASS_INTERVAL_S
LISTING_OPEN_FAIL_S = 21600.0
LISTING_FAILS_PER_DAY_FAIL = 3
RANK_PROGRESS_LOG_INTERVAL_S = 3600.0
PUB_EF_INTERVAL_S = 3600.0
PUB_EF_AGE_FAIL_S = 2 * PUB_EF_INTERVAL_S
PUB_EF_CONSECUTIVE_FAIL = 2
ARTIFACT_CATCHUP_INTERVAL_S = 3600.0
PHASE_B_AGE_FAIL_S = 2 * ARTIFACT_CATCHUP_INTERVAL_S
Q2_WARN_PCT = 95.0
Q2_FAIL_PCT = 80.0
ARTIFACT_WARN_PCT = Q2_WARN_PCT
ARTIFACT_FAIL_PCT = Q2_FAIL_PCT
GATE_FAILED_WARN_PCT = 5.0
GATE_FAILED_FAIL_PCT = 20.0
METRICS_MIN_RUNTIME_S = 300
BACKFILL_DB_REFRESH_S = 3600.0
DIRTY_OLDEST_FAIL_S = 86400.0
COMPLETED_WINDOW = 5
DEFERRED_RISING_LINES = 5
PREWARM_KILL_FAIL_JOBS = 3
FAILING_DAILY_FAIL = 1
GC_PAUSE_SHARE_WARN = 0.05
RESTART_START_SLACK_S = 2.0

UPDATE_METRICS_THREAD_ROLES: tuple[str, ...] = (
  "main",
  "census",
  "readiness-producer",
  "candidate-rescan",
  "completion-reporter",
  "metrics-pool",
  "public-ef-refresh",
  "public-ef-pool",
  "performance-rank",
)
UPDATE_METRICS_ACTION_REQUIRED_KINDS: tuple[str, ...] = (
  "stall_exit",
  "codon_unavailable",
  "backfill_failed_final",
  "pub_ef_degraded",
)
CENSUS_TOTAL_KEYS: tuple[str, ...] = (
  "done",
  "failed",
  "prewarm_failed",
  "gate_failed",
  "partial_final",
  "stall_exit",
  "prewarm_worker_replaced",
)
REQUIRED_ROLES: tuple[str, ...] = (
  "main",
  "census",
  "readiness-producer",
  "candidate-rescan",
  "public-ef-refresh",
  "performance-rank",
)
POOL_ROLES: dict[str, str] = {
  "metrics-pool": "a job finished (totals done > 0)",
  "public-ef-pool": "a /pub/ EF refresh finished (pub_ef_age_s set)",
}

COMPONENT_KINDS = ("role", "step", "subsystem")
ACKNOWLEDGED_PATH = Path(__file__).with_name("acknowledged.json")
KNOWN_ISSUES: tuple[KnownIssue, ...] = ()

_NO_LOOP = f"{NA_PREFIX}one value per boot, no loop to stall"
_FAILURE_PATH = f"{NA_PREFIX}failure path; graded by its wrong-behavior check"


def _c(
  name: str, kind: str, progress: Checks, stall: Checks, incorrect: Checks
) -> Component:
  """Build one component row.

  Args:
    name (str): ``role:<role>``, ``step:<step>`` or ``subsystem:<name>``.
    kind (str): One of ``COMPONENT_KINDS``.
    progress (tuple[str, ...] | str): Progress check ids or n/a reason.
    stall (tuple[str, ...] | str): Stall check ids or n/a reason.
    incorrect (tuple[str, ...] | str): Wrong-behavior check ids or n/a.

  Returns:
    Component: The row.

  Examples:
    >>> _c("role:x", "role", ("A",), ("A",), ("B",)).check_ids
    ('A', 'B')
  """
  return Component(name, kind, progress, stall, incorrect)


def _m(*suffixes: str) -> tuple[str, ...]:
  """Prefix check suffixes with ``METRICS-``.

  Args:
    *suffixes (str): Check id suffixes.

  Returns:
    tuple[str, ...]: Full check ids.

  Examples:
    >>> _m("COMPUTE", "FAILING")
    ('METRICS-COMPUTE', 'METRICS-FAILING')
  """
  return tuple(f"METRICS-{s}" for s in suffixes)


REGISTRY: tuple[Component, ...] = (
  _c(
    "role:main",
    "role",
    _m("T0-BOOT-READY"),
    _m("T0-BOOT-READY"),
    _m("RESTART", "T0-ROLES"),
  ),
  _c(
    "role:census",
    "role",
    _m("CENSUS-ALIVE"),
    _m("CENSUS-ALIVE"),
    _m("TOTALS-RESET", "CENSUS-ERROR"),
  ),
  _c(
    "role:readiness-producer",
    "role",
    _m("PRODUCER"),
    _m("PRODUCER"),
    _m("READINESS-DEGRADED", "LISTING-FAILED"),
  ),
  _c(
    "role:candidate-rescan",
    "role",
    _m("RESCAN"),
    _m("RESCAN"),
    _m("RESCAN-FAILED"),
  ),
  _c(
    "role:completion-reporter",
    "role",
    _m("COMPLETIONS"),
    f"{NA_PREFIX}attached to the census thread in continuous mode; its"
    " silence is the census gap (role:census)",
    _m("CENSUS-ERROR"),
  ),
  _c(
    "role:metrics-pool",
    "role",
    _m("COMPUTE"),
    _m("COMPUTE"),
    _m("FAILING", "DB-UNAVAILABLE", "FIRST-LAST-BOUND"),
  ),
  _c(
    "role:public-ef-refresh",
    "role",
    _m("PUB-EF"),
    _m("PUB-EF"),
    _m("PUB-EF-DEGRADED"),
  ),
  _c(
    "role:public-ef-pool",
    "role",
    _m("PUB-EF"),
    _m("PUB-EF"),
    _m("PUB-EF-DEGRADED"),
  ),
  _c(
    "role:performance-rank",
    "role",
    _m("PERF-RANK"),
    _m("PERF-RANK"),
    _m("PERF-RANK"),
  ),
  _c(
    "step:boot",
    "step",
    _m("T0-BOOT-READY"),
    _m("T0-BOOT-READY"),
    _m("CODON", "RESTART", "T0-PSYCOPG-IMPL"),
  ),
  _c(
    "step:pool-budget",
    "step",
    _m("T0-BOOT-CONFIG"),
    _NO_LOOP,
    _m("T0-BOOT-CONFIG"),
  ),
  _c(
    "step:thread-roles",
    "step",
    _m("T0-ROLES"),
    _m("T0-ROLES"),
    _m("T0-ROLES"),
  ),
  _c(
    "step:fresh-listing",
    "step",
    _m("LISTING-PROGRESS"),
    _m("LISTING-STALL"),
    _m("LISTING-FAILED"),
  ),
  _c(
    "step:candidate-rescan",
    "step",
    _m("RESCAN"),
    _m("RESCAN"),
    _m("RESCAN-FAILED"),
  ),
  _c(
    "step:readiness-producer",
    "step",
    _m("PRODUCER"),
    _m("PRODUCER"),
    _m("READINESS-DEGRADED", "GATE-FAILED"),
  ),
  _c(
    "step:memory-admission",
    "step",
    _m("ADMISSION"),
    _m("ADMISSION"),
    f"{NA_PREFIX}wrong admission shows as compute failures (step:compute)",
  ),
  _c(
    "step:compute",
    "step",
    _m("COMPUTE"),
    _m("COMPUTE", "STALL-EXIT"),
    _m("FAILING", "DB-UNAVAILABLE", "STALL-EXIT"),
  ),
  _c(
    "step:persist",
    "step",
    _m("FRESH-COVERAGE"),
    f"{NA_PREFIX}persist runs on the compute thread; step:compute",
    _m("FRESH-COVERAGE", "POWER-METRICS-STORED"),
  ),
  _c(
    "step:prewarm-artifacts",
    "step",
    _m("ARTIFACTS", "PREWARM"),
    _m("PREWARM"),
    _m("PREWARM-KILLED"),
  ),
  _c(
    "step:completion-reporter",
    "step",
    _m("COMPLETIONS"),
    f"{NA_PREFIX}covered by step:compute and step:pass-census",
    f"{NA_PREFIX}prints only; its counts are graded by the census checks",
  ),
  _c(
    "step:failure-backoff",
    "step",
    _FAILURE_PATH,
    _FAILURE_PATH,
    _m("FAILING"),
  ),
  _c(
    "step:phase-b",
    "step",
    _m("PHASE-B"),
    _m("PHASE-B"),
    _m("PHASE-B"),
  ),
  _c(
    "step:backfill-lane",
    "step",
    _m("BACKFILL-PROGRESS"),
    _m("BACKFILL-SLOTS"),
    _m("BACKFILL-CURSOR", "BACKFILL-FAILED-FINAL"),
  ),
  _c(
    "step:quiescence-partial-final",
    "step",
    _m("PARTIAL-FINAL"),
    f"{NA_PREFIX}runs inside the backfill lane; step:backfill-lane",
    _m("PARTIAL-FINAL"),
  ),
  _c(
    "step:late-data",
    "step",
    _m("DIRTY-STALE"),
    _m("DIRTY-STALE"),
    f"{NA_PREFIX}a dirty job is recomputed like any other (step:compute)",
  ),
  _c(
    "step:public-ef",
    "step",
    _m("PUB-EF"),
    _m("PUB-EF"),
    _m("PUB-EF-DEGRADED"),
  ),
  _c(
    "step:window-rollover",
    "step",
    _m("ROLLOVER"),
    _m("ROLLOVER"),
    _m("ROLLOVER"),
  ),
  _c(
    "step:pass-census",
    "step",
    _m("PASS-CADENCE", "CENSUS-ALIVE"),
    _m("CENSUS-ALIVE", "PASS-CADENCE"),
    _m("TOTALS-RESET", "CENSUS-ERROR"),
  ),
  _c(
    "step:gc-memory",
    "step",
    f"{NA_PREFIX}no work unit; GC and RSS are levels, not progress",
    _m("GC-MEMORY"),
    _m("GC-MEMORY"),
  ),
  _c(
    "step:stall-exit-shutdown",
    "step",
    _m("T0-PREVIOUS-EXIT", "LAST-EXIT-RECORD"),
    f"{NA_PREFIX}the stall is the exit; STALL_EXIT_AFTER_SECONDS cannot"
    " fire before T0",
    _m("STALL-EXIT", "RESTART"),
  ),
  _c(
    "step:errors",
    "step",
    f"{NA_PREFIX}error lines are not progress",
    f"{NA_PREFIX}error lines are not a loop",
    _m("ERRORS"),
  ),
  _c(
    "subsystem:nvidia-gpu-host-data",
    "subsystem",
    f"{NA_PREFIX}ingest writes these rows; the census checks grade progress",
    f"{NA_PREFIX}a row count per window, not a loop that can stall",
    _m("GPU-FLOPS-ROWS"),
  ),
  _c(
    "subsystem:opa-host-data",
    "subsystem",
    f"{NA_PREFIX}the monitor writes these rows; the census checks grade"
    " ingest progress",
    f"{NA_PREFIX}a row classification per window, not a loop that can stall",
    _m("OPA-TRAFFIC-NOT-MEASURED"),
  ),
  _c(
    "subsystem:prewarm-process-pool",
    "subsystem",
    _m("PREWARM"),
    _m("PREWARM"),
    _m("PREWARM-KILLED"),
  ),
)
COMPONENTS: dict[str, Component] = {c.name: c for c in REGISTRY}

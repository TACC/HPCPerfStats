"""Data-quality SLIs Q1-Q4 (record-only) and the H8 agreement check.

Q1 ingest freshness, Q2 metrics completeness, Q3 volume against the
``Q3_BASELINE_WEEKS`` same-weekday median and Q4 accounting freshness are
computed from DB truth with the windows of the deployed Admin Monitor
``section=data_quality`` (H8), but graded with this module's ``Q*_WARN_*``
/ ``Q*_FAIL_*`` thresholds. While
``budgets.json`` ``record_only`` is true a breach is reported as ``info``
tagged ``record-only``. ``H8-AGREE`` asserts that the deployed section's
values match the harness's own (time-based values shifted by the section's
``computed_at`` age); without the section it reports ``H8-ABSENT``.

``PERF-RANK-COVERAGE`` is graded for real (not record-only): every job that
ended in the Q2 window must carry a stored job-list Performance rank
(``job_data.performance_sort_rank``). The update_metrics rank thread fills
unranked jobs newest first, so a recent unranked job means the thread is not
running or its refresh keeps failing.

``ARCHIVE-SPACE-ALERT`` is graded for real: it reads the archive space
forecast through the Admin Monitor ``section=archive_space``, the same answer
the page banner shows.

Attributes:
  Q1_WARN_MINUTES (float): Q1 warn above this age.
  Q1_FAIL_MINUTES (float): Q1 fail above this age.
  Q1_LOOKBACK_DAYS (int): Oldest ``host_data`` time Q1 probes.
  Q1_SKEW_MINUTES (int): Newest sample time accepted past ``now``.
  Q2_WARN_PCT (float): Q2 warn below this share.
  Q2_WINDOW_START_HOURS (int): Oldest job end age Q2 counts.
  Q2_WINDOW_END_HOURS (int): Youngest job end age Q2 counts.
  Q2_MIN_RUNTIME_S (int): Shortest job runtime Q2 counts; mirrors
    ``cache_utils.METRICS_MIN_RUNTIME_S`` (update_metrics never lists
    shorter jobs, and the Admin Monitor Q2 leaves them out).
  Q3_WARN_PCT (float): Q3 warn below this share of the weekday median.
  Q3_BASELINE_WEEKS (int): Prior same-weekday days in the median.
  Q4_WARN_HOURS (float): Q4 warn above this age.
  H8_TOLERANCE (dict[str, float]): Allowed absolute difference per Q id.
  PERF_RANK_WARN_PCT (float): PERF-RANK-COVERAGE warn below this share.
  PERF_RANK_FAIL_PCT (float): PERF-RANK-COVERAGE fail below this share.
  SPACE_ALERT_SEVERITY (dict[str, str]): Severity per forecast alert kind;
    mirrors ``archive_space_forecast.ARCHIVE_SPACE_ALERT_KINDS``.
  R_ADMIN (str): Route template of the Admin Monitor API.
  _MEMO (weakref.WeakKeyDictionary): Per-run cache of computed Q values.
"""

from __future__ import annotations

import statistics
import weakref
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from site_smoke.finding import Finding
from site_smoke.policy import admin_section_budget_finding, record_only
from site_smoke.registry import check
from site_smoke.sampler import json_or_none, role_get
from site_smoke.truth_db import TruthError

if TYPE_CHECKING:
  from site_smoke.config import RunContext

Q1_WARN_MINUTES = 15.0
Q1_FAIL_MINUTES = 120.0
Q1_LOOKBACK_DAYS = 7
Q1_SKEW_MINUTES = 5
Q2_WARN_PCT = 95.0
Q2_WINDOW_START_HOURS = 26
Q2_WINDOW_END_HOURS = 2
Q2_MIN_RUNTIME_S = 300
Q3_WARN_PCT = 30.0
Q3_BASELINE_WEEKS = 8
Q4_WARN_HOURS = 24.0
H8_TOLERANCE = {"Q1": 2.0, "Q2": 2.0, "Q3": 1.0, "Q4": 0.05}
PERF_RANK_WARN_PCT = 100.0
PERF_RANK_FAIL_PCT = 99.0
SPACE_ALERT_SEVERITY = {
  "archive_data_loss_near": "fail",
  "sealed_archive_full": "warn",
}
R_ADMIN = "api/admin_monitor/"
_MEMO: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


@dataclass(frozen=True)
class QValue:
  """One data-quality measurement and its threshold verdict.

  Attributes:
    id (str): ``Q1`` .. ``Q4``.
    value (float | None): Measured value (None when unknown).
    unit (str): ``minutes``, ``%`` or ``hours``.
    warn (float | None): Warn threshold.
    fail (float | None): Fail threshold.
    severity (str): ``info``, ``warn`` or ``fail`` before record-only.
    detail (str): Human detail.
  """

  id: str
  value: float | None
  unit: str
  warn: float | None
  fail: float | None
  severity: str
  detail: str


def grade(
  value: float | None,
  warn: float | None,
  fail: float | None,
  *,
  higher_is_worse: bool,
) -> str:
  """Return ``info``, ``warn`` or ``fail`` for a value and its thresholds.

  Args:
    value (float | None): Measured value; None grades ``info`` (unknown).
    warn (float | None): Warn threshold (None: no warn level).
    fail (float | None): Fail threshold (None: no fail level).
    higher_is_worse (bool): Ages (Q1, Q4) vs shares (Q2, Q3).

  Returns:
    str: Severity.

  Examples:
    >>> grade(20, 15, 120, higher_is_worse=True)
    'warn'
    >>> grade(90, 95, None, higher_is_worse=False)
    'warn'
  """
  if value is None:
    return "info"

  def breached(limit: float | None) -> bool:
    """Say whether ``value`` is past ``limit`` in the bad direction.

    Args:
      limit (float | None): Threshold.

    Returns:
      bool: Past the limit.

    Examples:
      >>> breached(None)  # doctest: +SKIP
      False
    """
    if limit is None:
      return False
    return value > limit if higher_is_worse else value < limit

  if breached(fail):
    return "fail"
  return "warn" if breached(warn) else "info"


def q1(now: datetime, newest: datetime | None) -> QValue:
  """Q1: minutes since the newest ``host_data`` sample.

  Args:
    now (datetime): DB ``now()``.
    newest (datetime | None): Newest sample in the lookback, or None.

  Returns:
    QValue: ``fail`` with no value when no sample is recent.

  Examples:
    >>> t = datetime(2026, 1, 1)
    >>> q1(t, t.replace(minute=0)).severity
    'info'
    >>> q1(t, None).severity
    'fail'
  """
  if newest is None:
    return QValue(
      "Q1",
      None,
      "minutes",
      Q1_WARN_MINUTES,
      Q1_FAIL_MINUTES,
      "fail",
      f"no host_data in the last {Q1_LOOKBACK_DAYS} days",
    )
  minutes = max(0.0, (now - newest).total_seconds() / 60)
  return QValue(
    "Q1",
    round(minutes, 2),
    "minutes",
    Q1_WARN_MINUTES,
    Q1_FAIL_MINUTES,
    grade(minutes, Q1_WARN_MINUTES, Q1_FAIL_MINUTES, higher_is_worse=True),
    f"newest host_data sample at {newest.isoformat()}",
  )


def q2(total: int, with_metrics: int) -> QValue:
  """Q2: percent of recently ended jobs with persisted metrics.

  Args:
    total (int): Jobs that ended in the Q2 window.
    with_metrics (int): Of those, jobs with ``metrics_version`` set.

  Returns:
    QValue: Unknown (``info``) when no job ended in the window.

  Examples:
    >>> q2(100, 90).severity
    'warn'
    >>> q2(0, 0).value is None
    True
  """
  pct = round(100.0 * with_metrics / total, 2) if total else None
  return QValue(
    "Q2",
    pct,
    "%",
    Q2_WARN_PCT,
    None,
    grade(pct, Q2_WARN_PCT, None, higher_is_worse=False),
    f"{with_metrics} of {total} jobs that ended {Q2_WINDOW_START_HOURS}h to "
    f"{Q2_WINDOW_END_HOURS}h ago have metrics",
  )


def q3(target: int, baseline: list[int]) -> QValue:
  """Q3: last complete site-local day's jobs vs the weekday median.

  Args:
    target (int): Jobs that ended on the last complete day.
    baseline (list[int]): Counts of the same weekday in prior weeks.

  Returns:
    QValue: Unknown (``info``) when the median is zero.

  Examples:
    >>> q3(20, [100, 100, 100]).severity
    'warn'
  """
  median = statistics.median(baseline) if baseline else 0
  pct = round(100.0 * target / median, 2) if median else None
  return QValue(
    "Q3",
    pct,
    "%",
    Q3_WARN_PCT,
    None,
    grade(pct, Q3_WARN_PCT, None, higher_is_worse=False),
    f"{target} jobs on the last complete day; weekday median over "
    f"{len(baseline)} weeks is {median:g}",
  )


def q4(now: datetime, newest: datetime | None) -> QValue:
  """Q4: hours since the newest ``job_data.end_time``.

  Args:
    now (datetime): DB ``now()``.
    newest (datetime | None): Newest end time not after now, or None.

  Returns:
    QValue: ``fail`` with no value when there is no job.

  Examples:
    >>> t = datetime(2026, 1, 3)
    >>> q4(t, datetime(2026, 1, 1)).severity
    'warn'
  """
  if newest is None:
    return QValue("Q4", None, "hours", Q4_WARN_HOURS, None, "fail", "no jobs")
  hours = (now - newest).total_seconds() / 3600
  return QValue(
    "Q4",
    round(hours, 3),
    "hours",
    Q4_WARN_HOURS,
    None,
    grade(hours, Q4_WARN_HOURS, None, higher_is_worse=True),
    f"newest job end time {newest.isoformat()}",
  )


def quality_finding(q: QValue, record_only_on: bool) -> Finding:
  """Turn a ``QValue`` into its finding, applying record-only mode.

  Args:
    q (QValue): Measurement.
    record_only_on (bool): Thresholds are record-only.

  Returns:
    Finding: Layer ``quality``; a breach is ``info`` + ``record-only``
    while record-only is on.

  Examples:
    >>> f = quality_finding(q2(100, 50), True)
    >>> (f.id, f.severity, f.tags)
    ('Q2', 'info', ['record-only'])
  """
  severity, tags = record_only(q.severity, record_only_on)
  return Finding(
    id=q.id,
    severity=severity,
    layer="quality",
    why_live="data-quality",
    message=f"{q.id} {q.value!r} {q.unit} ({q.severity}): {q.detail}",
    expected={"warn": q.warn, "fail": q.fail},
    actual=q.value,
    tags=list(tags),
  )


def compute_quality(
  truth: Any, record: list[dict]
) -> tuple[datetime, dict[str, QValue | TruthError]]:
  """Measure Q1-Q4 independently and return DB ``now()`` and the values.

  The Q1 ``host_data`` window is bound as literal timestamps around one
  harness ``now``. A failed template leaves its ``TruthError`` as that Q's
  value, so the other Qs are still measured.

  Args:
    truth (Any): ``TruthDB``.
    record (list[dict]): ``db_queries`` list to append to.

  Returns:
    tuple[datetime, dict[str, QValue | TruthError]]: DB ``now()`` from the
    first answer that carries it (harness UTC time when none does) and
    ``{"Q1": QValue | TruthError, ...}``.

  Examples:
    >>> compute_quality(truth, [])[1]["Q1"].unit  # doctest: +SKIP
    'minutes'
  """
  now = datetime.now(UTC)
  measures = (
    (
      "Q1",
      "Q1_INGEST_FRESHNESS",
      {
        "lo": now - timedelta(days=Q1_LOOKBACK_DAYS),
        "hi": now + timedelta(minutes=Q1_SKEW_MINUTES),
      },
      lambda rows: q1(rows[0]["now"], rows[0]["newest"]),
    ),
    (
      "Q2",
      "Q2_METRICS_COMPLETENESS",
      {
        "start_hours": Q2_WINDOW_START_HOURS,
        "end_hours": Q2_WINDOW_END_HOURS,
        "min_runtime": Q2_MIN_RUNTIME_S,
      },
      lambda rows: q2(int(rows[0]["total"]), int(rows[0]["with_metrics"])),
    ),
    (
      "Q3",
      "Q3_WEEKDAY_COUNTS",
      {"tz": truth.tz, "weeks": Q3_BASELINE_WEEKS},
      lambda rows: q3(
        int(rows[0]["n"]) if rows else 0, [int(r["n"]) for r in rows[1:]]
      ),
    ),
    (
      "Q4",
      "Q4_ACCOUNTING_FRESHNESS",
      {},
      lambda rows: q4(rows[0]["now"], rows[0]["newest"]),
    ),
  )
  db_now = None
  values: dict[str, QValue | TruthError] = {}
  for qid, name, params, measure in measures:
    try:
      rows = truth.query(name, params, record)
    except TruthError as exc:
      values[qid] = exc
      continue
    db_now = db_now or (rows[0].get("now") if rows else None)
    values[qid] = measure(rows)
  return db_now or now, values


def _quality(ctx: RunContext) -> tuple[datetime, dict, list[dict]]:
  """Return the run's Q values, measuring them once per context.

  Failed templates are cached as their ``TruthError`` too, so a timeout
  runs (and is reported) once per run, not once per check.

  Args:
    ctx (RunContext): Run context.

  Returns:
    tuple[datetime, dict, list[dict]]: DB now, Q values (``QValue`` or
    ``TruthError``), queries.

  Examples:
    >>> _quality(ctx)[1]["Q4"].id  # doctest: +SKIP
    'Q4'
  """
  if ctx not in _MEMO:
    queries: list[dict] = []
    now, values = compute_quality(ctx.truth, queries)
    _MEMO[ctx] = (now, values, queries)
  return _MEMO[ctx]


def h8_disagreements(
  harness: dict[str, QValue], section: dict, now: datetime
) -> dict[str, dict]:
  """Compare the deployed ``data_quality`` section with the harness values.

  Q1 and Q4 are ages: the section's value is shifted by the age of its
  ``computed_at`` (it is cached) before comparing with ``H8_TOLERANCE``.

  Args:
    harness (dict[str, QValue]): Harness Q values.
    section (dict): ``data_quality`` object (``checks``, ``computed_at``).
    now (datetime): DB ``now()`` when the harness measured.

  Returns:
    dict[str, dict]: Q id to ``{"harness", "deployed"}`` for each
    disagreement (missing ids included).

  Examples:
    >>> h = {"Q2": q2(100, 99)}
    >>> sec = {"checks": [{"id": "Q2", "value": 99.0}], "computed_at": None}
    >>> h8_disagreements(h, sec, datetime(2026, 1, 1))
    {}
  """
  deployed = {c.get("id"): c.get("value") for c in section.get("checks") or []}
  age_min = 0.0
  computed_at = section.get("computed_at")
  if computed_at:
    stamp = datetime.fromisoformat(str(computed_at).replace("Z", "+00:00"))
    age_min = max(0.0, (now - stamp).total_seconds() / 60)
  shift = {"Q1": age_min, "Q4": age_min / 60}
  out: dict[str, dict] = {}
  for qid, q in harness.items():
    theirs = deployed.get(qid)
    if q.value is None and theirs is None:
      continue
    if (
      q.value is None
      or theirs is None
      or abs(q.value - (float(theirs) + shift.get(qid, 0.0)))
      > H8_TOLERANCE[qid]
    ):
      out[qid] = {"harness": q.value, "deployed": theirs}
  return out


def _q_check(ctx: RunContext, qid: str) -> list[Finding]:
  """Emit one Q finding (``skipped`` when a DB query timed out).

  Args:
    ctx (RunContext): Run context.
    qid (str): ``Q1`` .. ``Q4``.

  Returns:
    list[Finding]: One finding with the Q queries attached.

  Examples:
    >>> _q_check(ctx, "Q1")  # doctest: +SKIP
  """
  _now, values, queries = _quality(ctx)
  if isinstance(values[qid], TruthError):
    return [
      Finding(
        id=qid,
        severity="skipped",
        layer="quality",
        why_live="data-quality",
        message=f"quality query failed: {values[qid]}",
        db_queries=list(queries),
      )
    ]
  finding = quality_finding(
    values[qid], bool(ctx.budgets.get("record_only", True))
  )
  finding.db_queries = list(queries)
  return [finding]


@check("Q1", layer="quality", why_live="data-quality", order=70)
def check_q1(ctx: RunContext) -> list[Finding]:
  """Q1 ingest freshness (record-only).

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: One Q1 finding.

  Examples:
    >>> check_q1(ctx)  # doctest: +SKIP
  """
  return _q_check(ctx, "Q1")


@check("Q2", layer="quality", why_live="data-quality", order=71)
def check_q2(ctx: RunContext) -> list[Finding]:
  """Q2 metrics completeness (record-only).

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: One Q2 finding.

  Examples:
    >>> check_q2(ctx)  # doctest: +SKIP
  """
  return _q_check(ctx, "Q2")


@check("Q3", layer="quality", why_live="data-quality", order=72)
def check_q3(ctx: RunContext) -> list[Finding]:
  """Q3 volume vs the same-weekday median (record-only).

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: One Q3 finding.

  Examples:
    >>> check_q3(ctx)  # doctest: +SKIP
  """
  return _q_check(ctx, "Q3")


@check("Q4", layer="quality", why_live="data-quality", order=73)
def check_q4(ctx: RunContext) -> list[Finding]:
  """Q4 accounting freshness (record-only).

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: One Q4 finding.

  Examples:
    >>> check_q4(ctx)  # doctest: +SKIP
  """
  return _q_check(ctx, "Q4")


def h8_findings(
  harness: dict[str, QValue], status: int, body: Any, now: datetime
) -> list[Finding]:
  """Map the Admin Monitor ``data_quality`` response to H8 findings.

  Args:
    harness (dict[str, QValue]): Harness Q values.
    status (int): HTTP status of ``api/admin_monitor/?section=data_quality``.
    body (Any): JSON body (None when not JSON).
    now (datetime): DB ``now()`` of the harness measurement.

  Returns:
    list[Finding]: ``H8-ABSENT`` (info) without the section, else one
    ``H8-AGREE`` (``info`` when every value agrees, ``fail`` otherwise).

  Examples:
    >>> [f.id for f in h8_findings({}, 400, None, datetime(2026, 1, 1))]
    ['H8-ABSENT']
  """
  section = body.get("data_quality") if isinstance(body, dict) else None
  if status != 200 or not isinstance(section, dict) or "checks" not in section:
    return [
      Finding(
        id="H8-ABSENT",
        severity="info",
        layer="quality",
        why_live="deploy-skew",
        message="Admin Monitor section=data_quality is not deployed",
        http_status=status,
      )
    ]
  diff = h8_disagreements(harness, section, now)
  return [
    Finding(
      id="H8-AGREE",
      severity="fail" if diff else "info",
      layer="quality",
      why_live="cross-layer",
      message=(
        f"data_quality disagrees with the harness on {', '.join(sorted(diff))}"
        if diff
        else "data_quality agrees with the harness Q1-Q4"
      ),
      expected={k: v["harness"] for k, v in diff.items()},
      actual={k: v["deployed"] for k, v in diff.items()},
      http_status=status,
      suspect_files=(
        ["hpcperfstats/site/lib/machine/admin_monitor_data_quality.py"]
        if diff
        else []
      ),
    )
  ]


def space_alert_finding(status: int, body: Any) -> Finding:
  """Grade the Admin Monitor ``archive_space`` answer.

  Args:
    status (int): HTTP status of ``api/admin_monitor/?section=archive_space``.
    body (Any): JSON body (None when not JSON).

  Returns:
    Finding: ``fail`` when samples are about to be lost or the section does
    not answer, ``warn`` when sealed days fill the disk or no fresh forecast
    was published, else ``info``.

  Examples:
    >>> space_alert_finding(200, {"archive_space": None}).severity
    'warn'
    >>> space_alert_finding(200, {"archive_space": {"alerts": []}}).severity
    'info'
  """
  suspect = "hpcperfstats/dbload/lib/archive_space_forecast.py"
  forecast = None
  if status != 200 or not isinstance(body, dict) or "archive_space" not in body:
    severity = "fail"
    message = "Admin Monitor section=archive_space did not answer"
    suspect = "hpcperfstats/site/lib/machine/api.py"
  elif (forecast := body["archive_space"]) is None:
    severity = "warn"
    message = "sync_timedb published no fresh archive space forecast"
  else:
    grades = {
      k: SPACE_ALERT_SEVERITY.get(k, "fail") for k in forecast["alerts"]
    }
    severity = max(
      grades.values(), key=("info", "warn", "fail").index, default="info"
    )
    message = (
      f"archive space alert: {', '.join(sorted(grades))}"
      if grades
      else "archive space forecast has no alert"
    )
  return Finding(
    id="ARCHIVE-SPACE-ALERT",
    severity=severity,
    layer="quality",
    why_live="data-quality",
    message=message,
    actual=forecast,
    http_status=status,
    suspect_files=[] if severity == "info" else [suspect],
  )


@check(
  "ARCHIVE-SPACE-ALERT",
  layer="quality",
  why_live="data-quality",
  needs_roles=("operator",),
  staff_only=True,
  covers_routes=(R_ADMIN,),
  order=76,
)
def check_space_alert(ctx: RunContext) -> list[Finding]:
  """The archive filesystem is not heading for lost samples or a full disk.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: One finding from ``space_alert_finding``.

  Examples:
    >>> check_space_alert(ctx)  # doctest: +SKIP
  """
  resp = role_get(
    ctx, "operator", "/api/admin_monitor/", {"section": "archive_space"}
  )
  finding = space_alert_finding(resp.status, json_or_none(resp))
  finding.url = resp.url
  finding.role = "operator"
  finding.request_id = resp.request_id
  return [finding]


def perf_rank_coverage(
  total: int, ranked: int, oldest_unranked: datetime | None
) -> QValue:
  """PERF-RANK-COVERAGE: percent of recently ended jobs with a stored rank.

  Args:
    total (int): Jobs that ended in the Q2 window.
    ranked (int): Of those, jobs whose ``performance_sort_rank`` is set.
    oldest_unranked (datetime | None): Oldest end time of an unranked one.

  Returns:
    QValue: Unknown (``info``) when no job ended in the window.

  Examples:
    >>> perf_rank_coverage(100, 100, None).severity
    'info'
    >>> perf_rank_coverage(100, 95, datetime(2026, 1, 1)).severity
    'fail'
  """
  pct = round(100.0 * ranked / total, 2) if total else None
  detail = (
    f"{ranked} of {total} jobs that ended {Q2_WINDOW_START_HOURS}h to "
    f"{Q2_WINDOW_END_HOURS}h ago have a stored Performance rank"
  )
  if oldest_unranked is not None:
    detail += f"; oldest unranked ended {oldest_unranked.isoformat()}"
  return QValue(
    "PERF-RANK-COVERAGE",
    pct,
    "%",
    PERF_RANK_WARN_PCT,
    PERF_RANK_FAIL_PCT,
    grade(pct, PERF_RANK_WARN_PCT, PERF_RANK_FAIL_PCT, higher_is_worse=False),
    detail,
  )


@check("PERF-RANK-COVERAGE", layer="quality", why_live="data-quality", order=75)
def check_perf_rank_coverage(ctx: RunContext) -> list[Finding]:
  """Recently ended jobs carry a stored Performance rank (graded).

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: One finding; ``skipped`` when the query fails.

  Examples:
    >>> check_perf_rank_coverage(ctx)  # doctest: +SKIP
  """
  queries: list[dict] = []
  try:
    row = ctx.truth.query(
      "PERF_RANK_COVERAGE",
      {"start_hours": Q2_WINDOW_START_HOURS, "end_hours": Q2_WINDOW_END_HOURS},
      queries,
    )[0]
  except TruthError as exc:
    return [
      Finding(
        id="PERF-RANK-COVERAGE",
        severity="skipped",
        layer="quality",
        why_live="data-quality",
        message=f"performance rank query failed: {exc}",
      )
    ]
  finding = quality_finding(
    perf_rank_coverage(
      int(row["total"]), int(row["ranked"]), row["oldest_unranked"]
    ),
    False,
  )
  if finding.severity != "info":
    finding.suspect_files = [
      "hpcperfstats/analysis/metrics/lib/performance_rank_refresher.py",
      "hpcperfstats/site/lib/machine/job_list_performance.py",
    ]
  finding.db_queries = queries
  return [finding]


@check(
  "H8-DATA-QUALITY",
  layer="quality",
  why_live="cross-layer",
  needs_roles=("operator",),
  staff_only=True,
  covers_routes=(R_ADMIN,),
  order=74,
)
def check_h8(ctx: RunContext) -> list[Finding]:
  """Assert the deployed ``data_quality`` section agrees with Q1-Q4.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: From ``h8_findings`` (``skipped`` on a DB timeout), plus
    a ``LOAD-BUDGET-ROUTE`` when the section answer is past its section
    budget.

  Examples:
    >>> check_h8(ctx)  # doctest: +SKIP
  """
  now, values, queries = _quality(ctx)
  failed = [qid for qid, v in values.items() if isinstance(v, TruthError)]
  if failed:
    return [
      Finding(
        id="H8-DATA-QUALITY",
        severity="skipped",
        layer="quality",
        why_live="cross-layer",
        message=f"quality query failed for {', '.join(failed)}; not compared",
        db_queries=list(queries),
      )
    ]
  resp = role_get(
    ctx, "operator", "/api/admin_monitor/", {"section": "data_quality"}
  )
  findings = h8_findings(values, resp.status, json_or_none(resp), now)
  for finding in findings:
    finding.url = resp.url
    finding.role = "operator"
    finding.request_id = resp.request_id
    finding.db_queries = list(queries)
  budget = admin_section_budget_finding(
    ctx.budgets, resp.url, resp.elapsed_ms, "operator"
  )
  return findings if budget is None else [*findings, budget]

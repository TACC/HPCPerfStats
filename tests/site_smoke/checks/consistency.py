"""Cross-checks between DB truth and the deployed API (C*, T1-T4).

Each check compares values with a pure predicate (``c1_day_listed``,
``t1_count``, ...) that returns None when the layers agree or a ``fail``
finding carrying ``truth {db, api}``, ``expected`` / ``actual`` and a
``fault_layer`` from ``site_smoke.fault_layer.classify``. The thin I/O
wrapper adds the response facts (URL, status, request id, log window) and,
on a mismatch, the whitelisted drill-down queries in ``db_queries``. A DB
query timeout makes that item ``skipped``.

API reads use the staff ``operator`` jar (it sees every job, like DB truth);
under profile ``non-staff`` the run loop reports these checks ``n/a``.

Attributes:
  R_HOME (str): Route template of the search options endpoint.
  R_JOBS (str): Route template of the job list.
  R_HIST (str): Route template of the single histogram endpoint.
  R_BATCH (str): Route template of the batch histogram endpoint.
  R_DETAIL (str): Route template of job detail.
  R_TYPE (str): Route template of type detail.
  R_PLOTS (str): Route template of job plots.
  R_MONITOR (str): Route template of the staff job monitor.
  R_PUB (str): Route template of the public dashboard.
  R_HOST_PLOT (str): Route template of the host plot.
  POWER_BUCKET_SECTION (str): ``api/power_efficiency/`` section whose day
    rows C15 reads (the cheapest section with per-bucket job counts and
    node-hours).
  CACHED_ROUTES (frozenset[str]): Routes wrapped in ``dynamic_cache_page``.
  ROW_FIELDS (tuple[str, ...]): Job fields compared between list and
    detail (C6).
  T3_FIELDS (tuple[str, ...]): ``job_data`` columns compared with the API
    detail row (T3).
  HIST_METRIC (str): Histogram metric whose ``nj`` C4 reads.
  PLOT_POLLS (int): Plot requests per polled job before giving up.
  PLOT_POLL_WAIT_MAX_S (float): Upper bound on one plot poll back-off.
  BUDGET_RESERVE (float): Share of the request cap left for later checks;
    fan-out loops stop once fewer requests remain.
  HOST_WINDOW_MAX (timedelta): Longest host plot window (api.py limit).
  NODE_HOURS_TOL (float): Absolute tolerance of the C5 node-hour sum and
    the C15 floor.
  POWER_NODE_HOURS_REL_TOL (float): Relative C15 node-hour tolerance (float
    summation order on large days); the larger of the two applies.
  C9_FRESH_READS (int): Fresh ``job_monitor`` reads C9 makes at most; a
    mismatch is reported only when the last one still disagrees.
  _MEMO (weakref.WeakKeyDictionary): Per-run cache of API results.
"""

from __future__ import annotations

import secrets
import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from site_smoke.checks import access
from site_smoke.checks.api import POWER_EFFICIENCY_DAYS, R_POWER
from site_smoke.fault_layer import (
  UNOBSERVED,
  ApiError,
  CacheState,
  cache_state_from_response,
  classify,
)
from site_smoke.finding import Finding, log_window_around
from site_smoke.policy import apply_flake_policy
from site_smoke.registry import check
from site_smoke.sampler import PAGE_SIZE, json_or_none, role_get
from site_smoke.truth_db import TruthError

if TYPE_CHECKING:
  from site_smoke.client import SmokeResponse
  from site_smoke.config import RunContext

R_HOME = "api/home/"
R_JOBS = "api/jobs/"
R_HIST = "api/jobs/histograms/"
R_BATCH = "api/jobs/histograms/batch/"
R_DETAIL = "api/jobs/<str:pk>/"
R_TYPE = "api/jobs/<str:jid>/<str:type_name>/"
R_PLOTS = "api/jobs/<str:pk>/plots/"
R_MONITOR = "api/job_monitor/"
R_PUB = "api/pub/cluster-dashboard/"
R_HOST_PLOT = "api/host_plot/"
POWER_BUCKET_SECTION = "machine_use"
CACHED_ROUTES = frozenset(
  {R_HOME, R_JOBS, R_HIST, R_BATCH, R_TYPE, R_HOST_PLOT, R_MONITOR}
)
ROW_FIELDS = (
  "jid",
  "submit_time",
  "start_time",
  "end_time",
  "runtime",
  "timelimit",
  "node_hrs",
  "nhosts",
  "ncores",
  "username",
  "account",
  "queue",
  "state",
  "QOS",
  "jobname",
  "host_list",
)
T3_FIELDS = (
  "username",
  "account",
  "queue",
  "state",
  "nhosts",
  "host_list",
  "start_time",
  "end_time",
)
HIST_METRIC = "runtime"
PLOT_POLLS = 3
PLOT_POLL_WAIT_MAX_S = 5.0
BUDGET_RESERVE = 0.5
C9_FRESH_READS = 2
HOST_WINDOW_MAX = timedelta(days=7)
NODE_HOURS_TOL = 0.01
POWER_NODE_HOURS_REL_TOL = 1e-6
_MEMO: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


@dataclass
class ApiResult:
  """One API read: the response, its route template and decoded body.

  Attributes:
    route (str): Route template requested.
    resp (SmokeResponse): Response.
    data (Any): JSON body of a 200 response, else None.
    role (str): Client role that read it.
  """

  route: str
  resp: SmokeResponse
  data: Any
  role: str = "operator"

  @property
  def error(self) -> ApiError | None:
    """Return the ``ApiError`` of a failed read, or None.

    Returns:
      ApiError | None: Error for a non-200 status or non-JSON body.

    Examples:
      >>> from site_smoke.client import SmokeResponse
      >>> ApiResult(
      ...   R_HOME, SmokeResponse(503, {}, "", "/", 1, None, False, None), None
      ... ).error
      ApiError(status=503, detail='non-200 or non-JSON body')
    """
    if self.data is None:
      return ApiError(self.resp.status, "non-200 or non-JSON body")
    return None

  def cache_state(self, db_changed_at: datetime | None = None) -> CacheState:
    """Return the cache state of the response.

    Args:
      db_changed_at (datetime | None): Known DB change time.

    Returns:
      CacheState: From ``cache_state_from_response``.

    Examples:
      >>> result.cache_state().from_cache  # doctest: +SKIP
      False
    """
    return cache_state_from_response(
      self.resp,
      cached_route=self.route in CACHED_ROUTES,
      db_changed_at=db_changed_at,
    )

  def field(self, name: str) -> Any:
    """Return a top-level JSON field, or the ``ApiError`` when the read failed.

    Args:
      name (str): Field name (``nj``).

    Returns:
      Any: Field value, None when absent, or ``ApiError``.

    Examples:
      >>> result.field("nj")  # doctest: +SKIP
      412
    """
    if self.error is not None:
      return self.error
    return self.data.get(name) if isinstance(self.data, dict) else None


def api_call(
  ctx: RunContext,
  route: str,
  path: str,
  params: Mapping[str, Any] | None = None,
  *,
  role: str = "operator",
  expensive: bool = False,
  memo: bool = True,
) -> ApiResult:
  """GET an API path once per run (memoised per context) and decode it.

  Args:
    ctx (RunContext): Run context.
    route (str): Route template (for coverage and cache semantics).
    path (str): Concrete site path.
    params (Mapping[str, Any] | None): Query parameters.
    role (str): Client role.
    expensive (bool): Expensive-read throttle class.
    memo (bool): Reuse an earlier identical read in this run (off for
      polling).

  Returns:
    ApiResult: Response and decoded JSON.

  Examples:
    >>> api_call(ctx, R_HOME, "/api/home/").data[
    ...   "machine_name"
    ... ]  # doctest: +SKIP
    'ls6'
  """
  key = (role, path, tuple(sorted((params or {}).items())))
  cache = _MEMO.setdefault(ctx, {})
  if memo and key in cache:
    return cache[key]
  resp = role_get(ctx, role, path, params, expensive=expensive)
  result = ApiResult(route, resp, json_or_none(resp), role)
  cache[key] = result
  return result


def _truth_value(value: Any) -> Any:
  """Render a compared value for ``Finding.truth``.

  Args:
    value (Any): Value, ``ApiError`` or ``UNOBSERVED``.

  Returns:
    Any: None for ``UNOBSERVED``, a dict for ``ApiError``, else the value.

  Examples:
    >>> _truth_value(ApiError(500))
    {'error': 500, 'detail': ''}
    >>> _truth_value(UNOBSERVED) is None
    True
  """
  if value is UNOBSERVED:
    return None
  if isinstance(value, ApiError):
    return {"error": value.status, "detail": value.detail}
  return value


def mismatch(
  check_id: str,
  message: str,
  *,
  db: Any,
  api: Any,
  page: Any = UNOBSERVED,
  cache_state: CacheState | None = None,
  expected: Any = UNOBSERVED,
  actual: Any = UNOBSERVED,
  severity: str = "fail",
) -> Finding:
  """Build a mismatch finding with truth evidence and its fault layer.

  Args:
    check_id (str): Exact check id (``C4``).
    message (str): Human summary.
    db (Any): DB truth value or ``UNOBSERVED``.
    api (Any): API value, ``ApiError`` or ``UNOBSERVED``.
    page (Any): Rendered page value or ``UNOBSERVED``.
    cache_state (CacheState | None): Cache state of the API response.
    expected (Any): Expected value; ``db`` when left out.
    actual (Any): Observed value; ``api`` when left out.
    severity (str): ``fail`` or ``warn``; a ``fail`` whose fault is
      ``api_stale_cache`` is reported as ``warn`` tagged ``stale-cache``
      (a page-cache entry older than the DB state is expected until it
      expires; the fault layer still names it).

  Returns:
    Finding: Layer ``data`` finding with ``truth`` and ``fault_layer``.

  Examples:
    >>> f = mismatch("T1", "day count", db=3, api=2)
    >>> (f.id, f.expected, f.actual, f.fault_layer)
    ('T1', 3, 2, 'api')
    >>> s = mismatch("T1", "day", db=3, api=2, cache_state=CacheState(True))
    >>> (s.severity, s.tags)
    ('warn', ['stale-cache'])
  """
  truth = {"db": _truth_value(db), "api": _truth_value(api)}
  if page is not UNOBSERVED:
    truth["page"] = page
  fault = classify(db, api, page, cache_state)
  tags = []
  if fault == "api_stale_cache" and severity == "fail":
    severity, tags = "warn", ["stale-cache"]
  return Finding(
    id=check_id,
    severity=severity,
    tags=tags,
    layer="data",
    why_live="cross-layer",
    message=message,
    expected=_truth_value(db) if expected is UNOBSERVED else expected,
    actual=_truth_value(api) if actual is UNOBSERVED else actual,
    truth=truth,
    fault_layer=fault,
  )


def home_days(home: Any) -> set[str]:
  """Return every ``YYYY-MM-DD`` listed in a ``api/home/`` ``date_list``.

  Args:
    home (Any): ``api/home/`` JSON.

  Returns:
    set[str]: Listed days.

  Examples:
    >>> sorted(home_days({"date_list": [["2026-01", [["2026-01-02", "2"]]]]}))
    ['2026-01-02']
  """
  days: set[str] = set()
  for _month, entries in (home or {}).get("date_list") or []:
    days.update(str(entry[0]) for entry in entries or [])
  return days


def home_months(home: Any) -> list[str]:
  """Return the sorted ``YYYY-MM`` keys of a ``api/home/`` ``date_list``.

  Args:
    home (Any): ``api/home/`` JSON.

  Returns:
    list[str]: Months.

  Examples:
    >>> home_months({"date_list": [["2026-02", []], ["2026-01", []]]})
    ['2026-01', '2026-02']
  """
  return sorted(str(month) for month, _ in (home or {}).get("date_list") or [])


def _parse_instant(value: Any) -> Any:
  """Turn an ISO 8601 string into an aware datetime; pass others through.

  Args:
    value (Any): API or DB value.

  Returns:
    Any: ``datetime`` for parseable ISO strings, else ``value``.

  Examples:
    >>> _parse_instant("2026-01-02T03:04:05-06:00").utcoffset()
    datetime.timedelta(days=-1, seconds=64800)
    >>> _parse_instant(3)
    3
  """
  if isinstance(value, str) and "T" in value:
    try:
      return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
      return value
  return value


def c1_day_listed(
  day: str,
  db_count: int,
  listed: bool,
  nj: Any,
  *,
  home_cache: CacheState | None = None,
  list_cache: CacheState | None = None,
) -> Finding | None:
  """C1: a day with jobs is in ``date_list`` and its job list has ``nj >= 1``.

  Args:
    day (str): ``YYYY-MM-DD`` sampled day.
    db_count (int): DB jobs that ended that site-local day.
    listed (bool): The day is in ``api/home/`` ``date_list``.
    nj (Any): ``api/jobs/?end_time__date=<day>`` ``nj`` or ``ApiError``.
    home_cache (CacheState | None): Cache state of ``api/home/``.
    list_cache (CacheState | None): Cache state of the job list.

  Returns:
    Finding | None: ``C1`` fail, or None when consistent.

  Examples:
    >>> c1_day_listed("2026-01-02", 3, True, 3) is None
    True
    >>> c1_day_listed("2026-01-02", 3, True, 0).actual
    0
  """
  if db_count > 0 and not listed:
    return mismatch(
      "C1",
      f"{day} has {db_count} jobs in the DB but is not in date_list",
      db=True,
      api=False,
      cache_state=home_cache,
      expected={"day": day, "listed": True},
      actual={"day": day, "listed": False},
    )
  if listed and (not isinstance(nj, int) or nj < 1):
    return mismatch(
      "C1",
      f"{day} is in date_list but its job list nj is {nj!r}",
      db=db_count,
      api=nj,
      cache_state=list_cache,
      expected=">= 1",
      actual=_truth_value(nj),
    )
  return None


def t1_count(
  scope: str, key: str, db_count: int, nj: Any, cache: CacheState | None = None
) -> Finding | None:
  """T1: the API ``nj`` of a day or month equals the DB count in the site TZ.

  Args:
    scope (str): ``day`` or ``month``.
    key (str): ``YYYY-MM-DD`` or ``YYYY-MM``.
    db_count (int): DB count.
    nj (Any): API ``nj`` or ``ApiError``.
    cache (CacheState | None): Cache state of the job list.

  Returns:
    Finding | None: ``T1`` fail, or None when equal.

  Examples:
    >>> t1_count("day", "2026-01-02", 4, 4) is None
    True
    >>> t1_count("month", "2026-01", 40, 39).expected
    40
  """
  if nj == db_count:
    return None
  return mismatch(
    "T1",
    f"{scope} {key}: API nj {nj!r} != DB count {db_count} (site TZ)",
    db=db_count,
    api=nj,
    cache_state=cache,
  )


def c3_sum(
  kind: str,
  key: str,
  parts: Mapping[str, Any],
  total: Any,
  db_parts: Mapping[str, int],
  db_total: int,
  cache: CacheState | None = None,
) -> Finding | None:
  """C3: day counts sum to the month (or month counts to the year).

  Args:
    kind (str): ``month`` (parts are days) or ``year`` (parts are months).
    key (str): ``YYYY-MM`` or ``YYYY``.
    parts (Mapping[str, Any]): API ``nj`` per part (int or ``ApiError``).
    total (Any): API ``nj`` of the whole period.
    db_parts (Mapping[str, int]): DB count per part (every part with jobs,
      including parts the API did not list).
    db_total (int): DB count of the period.
    cache (CacheState | None): Cache state of the period response.

  Returns:
    Finding | None: ``C3`` fail, or None when the parts add up.

  Examples:
    >>> c3_sum("month", "2026-01", {"a": 1, "b": 2}, 3, {}, 3) is None
    True
    >>> c3_sum("month", "2026-01", {"a": 1}, 3, {"a": 1, "b": 2}, 3).fault_layer
    'api'
  """
  errors = [v for v in [*parts.values(), total] if isinstance(v, ApiError)]
  if errors:
    return mismatch(
      "C3",
      f"{kind} {key}: an API read failed",
      db=db_total,
      api=errors[0],
      cache_state=cache,
    )
  api_sum = sum(int(v or 0) for v in parts.values())
  if api_sum == total:
    return None
  db_sum = sum(int(v) for v in db_parts.values())
  return mismatch(
    "C3",
    f"{kind} {key}: parts sum to {api_sum}, total nj is {total}",
    db={"total": db_total, "parts_sum": db_sum},
    api={"total": total, "parts_sum": api_sum},
    cache_state=cache,
    expected=total,
    actual=api_sum,
  )


def c4_nj_agree(
  day: str,
  values: Mapping[str, Any],
  db_count: int,
  caches: Mapping[str, CacheState] | None = None,
) -> Finding | None:
  """C4: ``nj`` agrees across the list, histogram and batch endpoints.

  Args:
    day (str): ``YYYY-MM-DD``.
    values (Mapping[str, Any]): Endpoint (``list``, ``histogram``,
      ``batch``) to ``nj`` or ``ApiError``.
    db_count (int): DB count of the day.
    caches (Mapping[str, CacheState] | None): Cache state per endpoint.

  Returns:
    Finding | None: ``C4`` fail naming the odd endpoint, or None.

  Examples:
    >>> c4_nj_agree("d", {"list": 2, "histogram": 2, "batch": 2}, 2) is None
    True
    >>> c4_nj_agree("d", {"list": 2, "histogram": 2, "batch": 1}, 2).truth
    {'db': 2, 'api': 1}
  """
  caches = caches or {}
  if len({repr(v) for v in values.values()}) == 1 and not any(
    isinstance(v, ApiError) for v in values.values()
  ):
    return None
  odd = next(
    (name for name, v in values.items() if v != db_count),
    next(iter(values)),
  )
  return mismatch(
    "C4",
    f"{day}: nj differs across endpoints {dict(values)!r}; odd: {odd}",
    db=db_count,
    api=values[odd],
    cache_state=caches.get(odd),
    expected=dict.fromkeys(values, db_count),
    actual={name: _truth_value(v) for name, v in values.items()},
  )


def c5_page_sums(
  day: str, nj: int, total_node_hours: float, rows: list[dict]
) -> Finding | None:
  """C5: the list aggregates equal the sums over every page.

  Args:
    day (str): ``YYYY-MM-DD``.
    nj (int): API ``nj``.
    total_node_hours (float): ``aggregates.total_node_hours``.
    rows (list[dict]): Rows of every page.

  Returns:
    Finding | None: ``C5`` fail, or None when row count and node hours add
    up (within ``NODE_HOURS_TOL``).

  Examples:
    >>> c5_page_sums(
    ...   "d", 2, 3.0, [{"node_hrs": 1.0}, {"node_hrs": 2.0}]
    ... ) is None
    True
    >>> c5_page_sums("d", 3, 3.0, [{"node_hrs": 3.0}]).actual["rows"]
    1
  """
  node_hours = round(sum(float(r.get("node_hrs") or 0) for r in rows), 4)
  if len(rows) == nj and abs(node_hours - float(total_node_hours)) <= (
    NODE_HOURS_TOL
  ):
    return None
  return mismatch(
    "C5",
    f"{day}: aggregates do not match page sums",
    db=UNOBSERVED,
    api={"rows": len(rows), "node_hours": node_hours},
    expected={"rows": nj, "node_hours": total_node_hours},
    actual={"rows": len(rows), "node_hours": node_hours},
  )


def c6_row_matches(
  jid: str, list_row: dict | None, detail_row: dict | None
) -> Finding | None:
  """C6: the job list row equals the job detail ``job_data``.

  Args:
    jid (str): Job id.
    list_row (dict | None): ``api/jobs/?jid=<jid>`` row (None if absent).
    detail_row (dict | None): ``api/jobs/<jid>/`` ``job_data``.

  Returns:
    Finding | None: ``C6`` fail listing the differing fields, or None.

  Examples:
    >>> c6_row_matches(
    ...   "1", {"jid": "1", "nhosts": 2}, {"jid": "1", "nhosts": 2}
    ... ) is None
    True
    >>> c6_row_matches("1", {"nhosts": 2}, {"nhosts": 3}).expected
    {'nhosts': 3}
  """
  if list_row is None or detail_row is None:
    return mismatch(
      "C6",
      f"{jid}: missing from the {'list' if list_row is None else 'detail'}",
      db=UNOBSERVED,
      api={"list": list_row is not None, "detail": detail_row is not None},
    )
  diff = [
    f
    for f in ROW_FIELDS
    if (f in list_row or f in detail_row)
    and list_row.get(f) != detail_row.get(f)
  ]
  if not diff:
    return None
  return mismatch(
    "C6",
    f"{jid}: list row and detail job_data differ in {', '.join(diff)}",
    db=UNOBSERVED,
    api={f: list_row.get(f) for f in diff},
    expected={f: detail_row.get(f) for f in diff},
    actual={f: list_row.get(f) for f in diff},
  )


def c7_type(jid: str, type_name: str, result: Any) -> Finding | None:
  """C7: a schema type returns 200 and is non-empty once ready.

  Args:
    jid (str): Job id.
    type_name (str): Schema type.
    result (Any): Type detail JSON, or ``ApiError``.

  Returns:
    Finding | None: ``C7`` fail, or None (a ``loading`` artifact passes).

  Examples:
    >>> c7_type("1", "cpu", {"status": "ready", "stats_data": [1]}) is None
    True
    >>> c7_type("1", "cpu", {"status": "ready", "stats_data": []}).id
    'C7'
  """
  if isinstance(result, ApiError):
    return mismatch(
      "C7",
      f"{jid}/{type_name}: HTTP {result.status}",
      db=UNOBSERVED,
      api=result,
    )
  if not isinstance(result, dict):
    return mismatch(
      "C7",
      f"{jid}/{type_name}: body is not an object",
      db=UNOBSERVED,
      api=result,
    )
  if result.get("status") != "ready":
    return None
  if (
    result.get("tplot_item")
    or result.get("stats_data")
    or result.get("tplot_unavailable_reason")
  ):
    return None
  return mismatch(
    "C7",
    f"{jid}/{type_name}: ready but no plot, stats or unavailable reason",
    db=UNOBSERVED,
    api={"status": "ready", "empty": True},
    expected="plot, stats_data or tplot_unavailable_reason",
    actual="empty",
  )


def c7_plots(jid: str, statuses: list[int], last: Any) -> Finding | None:
  """C7 plots: polled job plots end ready (200) within ``PLOT_POLLS``.

  Args:
    jid (str): Job id.
    statuses (list[int]): HTTP status of each poll.
    last (Any): Last JSON body (None when not JSON).

  Returns:
    Finding | None: ``warn`` while still loading (202), ``fail`` on an
    error status, None when ready.

  Examples:
    >>> c7_plots("1", [202, 200], {}) is None
    True
    >>> c7_plots("1", [202, 202, 202], {}).severity
    'warn'
  """
  final = statuses[-1] if statuses else None
  if final == 200 and isinstance(last, dict):
    return None
  if final == 202:
    return mismatch(
      "C7",
      f"{jid}: plots still loading after {len(statuses)} polls",
      db=UNOBSERVED,
      api={"status": 202, "loading_plots": (last or {}).get("loading_plots")},
      expected=200,
      actual=202,
      severity="warn",
    )
  return mismatch(
    "C7", f"{jid}: plots HTTP {final}", db=UNOBSERVED, api=ApiError(final)
  )


def c9_monitor_total(
  username: str, total_jobs: int, db_count: int, cache: CacheState | None
) -> Finding | None:
  """C9: ``job_monitor`` ``total_jobs`` equals the DB nj of its window.

  Args:
    username (str): Job user.
    total_jobs (int): ``job_monitor`` row ``total_jobs``.
    db_count (int): DB jobs of the user since the monitor ``start_time``.
    cache (CacheState | None): Cache state of ``api/job_monitor/``.

  Returns:
    Finding | None: ``C9`` fail, or None when equal.

  Examples:
    >>> c9_monitor_total("u", 4, 4, None) is None
    True
    >>> c9_monitor_total("u", 4, 5, None).fault_layer
    'api'
  """
  if total_jobs == db_count:
    return None
  return mismatch(
    "C9",
    f"job_monitor total_jobs {total_jobs} for {username} != DB nj {db_count}",
    db=db_count,
    api=total_jobs,
    cache_state=cache,
  )


def c10_out_of_range(
  monthly: Iterable[str],
  yearly: Iterable[str],
  months: list[str],
) -> list[str]:
  """C10: return pub periods outside the ``date_list`` month range.

  Args:
    monthly (Iterable[str]): Pub ``monthly_period_keys`` (``YYYY-MM``).
    yearly (Iterable[str]): Pub ``yearly_period_keys`` (``YYYY``).
    months (list[str]): Sorted ``date_list`` months.

  Returns:
    list[str]: Sorted out-of-range period keys (all of them when
    ``months`` is empty).

  Examples:
    >>> c10_out_of_range(["2025-12", "2026-01"], ["2024", "2026"], ["2026-01"])
    ['2024', '2025-12']
  """
  if not months:
    return sorted({*monthly, *yearly})
  lo, hi = months[0], months[-1]
  out = {m for m in monthly if not lo <= m <= hi}
  out |= {y for y in yearly if not lo[:4] <= y <= hi[:4]}
  return sorted(out)


def c10_finding(out: list[str], db_present: list[str]) -> Finding | None:
  """C10: turn out-of-range pub periods into a finding.

  Args:
    out (list[str]): Out-of-range period keys the API lists.
    db_present (list[str]): Those keys that have ready artifact rows.

  Returns:
    Finding | None: ``C10`` fail (``data`` when the DB holds the stale
    artifacts too, else ``api``), or None when nothing is out of range.

  Examples:
    >>> c10_finding([], []) is None
    True
    >>> c10_finding(["2024"], ["2024"]).fault_layer
    'data'
  """
  if not out:
    return None
  return mismatch(
    "C10",
    f"pub periods outside the date_list range: {', '.join(out)}",
    db=sorted(db_present),
    api=sorted(out),
    expected="within date_list range",
    actual=sorted(out),
  )


def c11_machine_names(names: Mapping[str, Any]) -> Finding | None:
  """C11: ``machine_name`` is the same, non-empty, everywhere.

  Args:
    names (Mapping[str, Any]): Source endpoint to ``machine_name``.

  Returns:
    Finding | None: ``C11`` fail, or None.

  Examples:
    >>> c11_machine_names({"home": "ls6", "pub": "ls6"}) is None
    True
    >>> c11_machine_names({"home": "ls6", "pub": ""}).actual
    {'home': 'ls6', 'pub': ''}
  """
  values = set(names.values())
  if len(values) == 1 and all(values):
    return None
  return mismatch(
    "C11",
    f"machine_name differs: {dict(names)!r}",
    db=UNOBSERVED,
    api=dict(names),
    expected="one non-empty name",
    actual=dict(names),
  )


def c13_hosts(
  jid: str,
  api_hosts: list[str] | None,
  api_nhosts: Any,
  db_hosts: list[str] | None,
  db_nhosts: Any,
) -> Finding | None:
  """C13: ``host_list`` and ``nhosts`` agree (API, and API vs DB).

  Args:
    jid (str): Job id.
    api_hosts (list[str] | None): Detail ``host_list``.
    api_nhosts (Any): Detail ``job_data.nhosts``.
    db_hosts (list[str] | None): DB ``host_list``.
    db_nhosts (Any): DB ``nhosts``.

  Returns:
    Finding | None: ``C13`` fail, or None.

  Examples:
    >>> c13_hosts("1", ["a", "b"], 2, ["a", "b"], 2) is None
    True
    >>> c13_hosts("1", ["a"], 2, ["a"], 2).fault_layer
    'data'
  """
  api = {"host_list": list(api_hosts or []), "nhosts": api_nhosts}
  db = {"host_list": list(db_hosts or []), "nhosts": db_nhosts}
  if api == db and len(api["host_list"]) == api_nhosts:
    return None
  return mismatch(
    "C13",
    f"{jid}: host_list ({len(api['host_list'])}) vs nhosts {api_nhosts!r}",
    db=db,
    api=api,
  )


def c14_host_plot(
  host: str, result: Any, db_samples: int | None, cache: CacheState | None
) -> Finding | None:
  """C14: ``host_plot`` returns a plot or a reason (and a plot if DB has data).

  Args:
    host (str): Host FQDN.
    result (Any): ``api/host_plot/`` JSON or ``ApiError``.
    db_samples (int | None): DB samples of the host in the window (None
      when not queried).
    cache (CacheState | None): Cache state of the response.

  Returns:
    Finding | None: ``fail`` without plot and reason, ``warn`` when the DB
    has samples but the API gave a reason, else None.

  Examples:
    >>> c14_host_plot("h", {"plot_item": {"x": 1}}, None, None) is None
    True
    >>> c14_host_plot("h", {"plot_item": None}, None, None).severity
    'fail'
    >>> c14_host_plot("h", {"plot_unavailable_reason": "r"}, 3, None).severity
    'warn'
  """
  if not isinstance(result, dict):
    return mismatch(
      "C14", f"{host}: host_plot failed", db=UNOBSERVED, api=result
    )
  if result.get("plot_item"):
    return None
  reason = result.get("plot_unavailable_reason")
  if not reason:
    return mismatch(
      "C14",
      f"{host}: host_plot has neither plot_item nor a reason",
      db=db_samples if db_samples is not None else UNOBSERVED,
      api={"plot_item": None, "reason": None},
    )
  if db_samples:
    return mismatch(
      "C14",
      f"{host}: DB has samples but host_plot says {reason!r}",
      db=True,
      api=False,
      cache_state=cache,
      expected="plot_item",
      actual=reason,
      severity="warn",
    )
  return None


def c15_closed_bucket(body: Any) -> dict | None:
  """C15: return the oldest full day bucket of a power_efficiency section.

  The first and last buckets of a window are clipped (``partial``); every
  other one is a whole site-local day that ended before the window end, so
  jobs still running or ingested during the run touch it least.

  Args:
    body (Any): Section JSON (``bucket``, ``rows``).

  Returns:
    dict | None: The row, or None when the section is not bucketed by day
    or has no full bucket.

  Examples:
    >>> c15_closed_bucket(
    ...   {
    ...     "bucket": "day",
    ...     "rows": [
    ...       {"label": "2026-12-01", "partial": True},
    ...       {"label": "2026-12-02", "partial": False},
    ...     ],
    ...   }
    ... )["label"]
    '2026-12-02'
    >>> c15_closed_bucket({"bucket": "week", "rows": []}) is None
    True
  """
  if not isinstance(body, dict) or body.get("bucket") != "day":
    return None
  return next(
    (
      row
      for row in body.get("rows") or []
      if isinstance(row, dict) and row.get("partial") is False
    ),
    None,
  )


def c15_power_bucket(
  label: str, db: Mapping[str, Any], row: Mapping[str, Any]
) -> Finding | None:
  """C15: a power_efficiency day's jobs and node-hours equal the DB's.

  The job count must match exactly; node-hours within the larger of
  ``NODE_HOURS_TOL`` and ``POWER_NODE_HOURS_REL_TOL`` x the DB value (the
  API rounds to 4 decimals). A DB at or above the API on both values is a
  ``warn``: a long job that ended before the API answered but was ingested
  after it adds to the DB only. The API above the DB on either value is a
  ``fail``.

  Args:
    label (str): Bucket label (``YYYY-MM-DD``).
    db (Mapping[str, Any]): ``TruthDB.power_day_bucket`` result.
    row (Mapping[str, Any]): API bucket row (``jobs``, ``node_hours``).

  Returns:
    Finding | None: ``C15`` warn or fail, or None when they agree.

  Examples:
    >>> db = {"jobs": 3, "node_hours": 12.0}
    >>> c15_power_bucket("d", db, {"jobs": 3, "node_hours": 12.004}) is None
    True
    >>> c15_power_bucket("d", db, {"jobs": 4, "node_hours": 12.0}).severity
    'fail'
    >>> c15_power_bucket("d", db, {"jobs": 2, "node_hours": 9.0}).severity
    'warn'
  """
  db_jobs, db_nh = int(db["jobs"]), float(db["node_hours"])
  api_jobs, api_nh = row.get("jobs"), row.get("node_hours")
  tol = max(NODE_HOURS_TOL, POWER_NODE_HOURS_REL_TOL * abs(db_nh))
  numeric = isinstance(api_jobs, int) and isinstance(api_nh, int | float)
  if numeric and api_jobs == db_jobs and abs(api_nh - db_nh) <= tol:
    return None
  db_ahead = numeric and api_jobs <= db_jobs and api_nh - db_nh <= tol
  cause = "; likely late ingest of a long job" if db_ahead else ""
  return mismatch(
    "C15",
    f"power_efficiency {label}: jobs / node-hours differ from the DB "
    f"(node-hour tolerance {tol:g}){cause}",
    db={"jobs": db_jobs, "node_hours": round(db_nh, 4)},
    api={"jobs": api_jobs, "node_hours": api_nh},
    severity="warn" if db_ahead else "fail",
  )


def t2_years(
  db_years: Iterable[int], api_years: Any, cache: CacheState | None = None
) -> Finding | None:
  """T2: ``year_list`` equals the DB's distinct site-local years.

  Args:
    db_years (Iterable[int]): DB years.
    api_years (Any): ``api/home/`` ``year_list`` or ``ApiError``.
    cache (CacheState | None): Cache state of ``api/home/``.

  Returns:
    Finding | None: ``T2`` fail, or None.

  Examples:
    >>> t2_years([2026, 2025], [2025, 2026]) is None
    True
    >>> t2_years([2026], [2025]).expected
    [2026]
  """
  db = sorted(int(y) for y in db_years)
  api = (
    api_years
    if isinstance(api_years, ApiError)
    else sorted(int(y) for y in api_years or [])
  )
  if api == db:
    return None
  return mismatch(
    "T2",
    "year_list differs from the DB years",
    db=db,
    api=api,
    cache_state=cache,
  )


def t3_row(jid: str, db_row: dict | None, api_row: Any) -> Finding | None:
  """T3: the sampled jid's DB row equals the API detail ``job_data``.

  Args:
    jid (str): Job id.
    db_row (dict | None): ``T3_JOB_ROWS`` row (None when missing).
    api_row (Any): Detail ``job_data`` dict or ``ApiError``.

  Returns:
    Finding | None: ``T3`` fail listing differing fields, or None.

  Examples:
    >>> t3_row("1", {"nhosts": 1}, {"nhosts": 1}) is None
    True
    >>> t3_row("1", {"nhosts": 1}, {"nhosts": 2}).actual
    {'nhosts': 2}
  """
  if isinstance(api_row, ApiError) or db_row is None or api_row is None:
    return mismatch(
      "T3",
      f"{jid}: {'no DB row' if db_row is None else 'no API row'}",
      db=db_row is not None,
      api=api_row if isinstance(api_row, ApiError) else api_row is not None,
    )
  diff = [
    f
    for f in T3_FIELDS
    if f in db_row and _parse_instant(api_row.get(f)) != db_row[f]
  ]
  if not diff:
    return None
  return mismatch(
    "T3",
    f"{jid}: DB row and API detail differ in {', '.join(diff)}",
    db={f: db_row[f] for f in diff},
    api={f: api_row.get(f) for f in diff},
  )


def t4_newest(
  newest: dict | None, result: Any, cache: CacheState | None = None
) -> Finding | None:
  """T4: the newest ``host_data`` sample exists and its host plots.

  Args:
    newest (dict | None): ``{"time", "host"}`` from DB truth.
    result (Any): ``api/host_plot/`` JSON around that sample, ``ApiError``,
      or None when not requested.
    cache (CacheState | None): Cache state of the host plot response.

  Returns:
    Finding | None: ``warn`` (fault ``data``) when there is no sample in 7
    days, ``fail`` when the API has no plot for a sample the DB holds.

  Examples:
    >>> t4_newest(None, None).fault_layer
    'data'
    >>> t4_newest({"time": 1, "host": "h"}, {"plot_item": None}).fault_layer
    'api'
  """
  if newest is None:
    return mismatch(
      "T4",
      "no host_data sample in the last 7 days",
      db=None,
      api=None,
      expected="a sample within 7 days",
      actual=None,
      severity="warn",
    )
  if isinstance(result, dict) and result.get("plot_item"):
    return None
  return mismatch(
    "T4",
    f"newest sample of {newest.get('host')} has no host_plot",
    db=True,
    api=result if isinstance(result, ApiError) else False,
    cache_state=cache,
    expected="plot_item",
    actual=_truth_value(result) if isinstance(result, ApiError) else None,
  )


class _Run:
  """Collector of one check's findings, passes and retry state.

  Attributes:
    ctx (RunContext): Run context.
    check_id (str): Check id.
    findings (list[Finding]): Findings so far.
    ok (int): Items that agreed.
    retried (bool): Some response passed only on the client retry.
  """

  def __init__(self, ctx: RunContext, check_id: str) -> None:
    """Start an empty collector.

    Args:
      ctx (RunContext): Run context.
      check_id (str): Check id.

    Returns:
      None

    Examples:
      >>> _Run(ctx, "C1").ok  # doctest: +SKIP
      0
    """
    self.ctx = ctx
    self.check_id = check_id
    self.findings: list[Finding] = []
    self.ok = 0
    self.retried = False

  def api(
    self,
    route: str,
    path: str,
    params: Mapping[str, Any] | None = None,
    **kw: Any,
  ) -> ApiResult:
    """Read the API through ``api_call`` and note client retries.

    Args:
      route (str): Route template.
      path (str): Site path.
      params (Mapping[str, Any] | None): Query parameters.
      **kw (Any): ``api_call`` keywords (``role``, ``expensive``,
        ``memo``).

    Returns:
      ApiResult: The read.

    Examples:
      >>> run.api(R_HOME, "/api/home/")  # doctest: +SKIP
    """
    result = api_call(self.ctx, route, path, params, **kw)
    self.retried |= result.resp.retried
    return result

  def report(
    self,
    finding: Finding | None,
    result: ApiResult | None = None,
    queries: list[dict] | None = None,
    drill: Callable[[list[dict]], Any] | None = None,
  ) -> None:
    """Count a pass, or attach evidence and drill-down to a mismatch.

    Args:
      finding (Finding | None): Predicate result.
      result (ApiResult | None): API read the finding is about.
      queries (list[dict] | None): DB queries the comparison ran.
      drill (Callable[[list[dict]], Any] | None): Drill-down that appends
        whitelisted queries to the list it gets.

    Returns:
      None

    Examples:
      >>> run.report(None)  # doctest: +SKIP
    """
    if finding is None:
      self.ok += 1
      return
    queries = list(queries or [])
    if drill is not None:
      try:
        drill(queries)
      except TruthError as exc:
        finding.message += f" (drill-down failed: {exc})"
    finding.db_queries = queries
    if result is not None:
      resp = result.resp
      finding.url = resp.url
      finding.role = result.role
      finding.http_status = resp.status
      finding.request_id = resp.request_id
      finding.timing_ms = resp.elapsed_ms
      if resp.started_at is not None:
        finding.log_window = log_window_around(resp.started_at)
      if result.error is not None:
        finding.body_excerpt = resp.text
      finding.repro = (
        f"curl -sS -H \"X-API-Key: $HPCPERFSTATS_API_KEY\" '{resp.url}'"
      )
      apply_flake_policy(finding, resp.retried, resp.first_attempt)
    self.findings.append(finding)

  def read_failed(self, message: str, result: ApiResult) -> None:
    """Report a failed API read as a mismatch of this check.

    Args:
      message (str): Human summary (``api/home/ failed``).
      result (ApiResult): The failed read; its ``error`` is the API value.

    Returns:
      None

    Examples:
      >>> run.read_failed("api/home/ failed", home)  # doctest: +SKIP
    """
    self.report(
      mismatch(self.check_id, message, db=UNOBSERVED, api=result.error),
      result,
    )

  def skip(self, message: str, queries: list[dict] | None = None) -> None:
    """Record a ``skipped`` item (DB timeout, no samples, budget).

    Args:
      message (str): Why.
      queries (list[dict] | None): Queries that ran.

    Returns:
      None

    Examples:
      >>> run.skip("T2_YEARS timed out")  # doctest: +SKIP
    """
    self.findings.append(
      Finding(
        id=self.check_id,
        severity="skipped",
        layer="data",
        why_live="cross-layer",
        message=message,
        db_queries=list(queries or []),
      )
    )

  def budget_left(self) -> bool:
    """Say whether fan-out may continue without eating the reserve.

    Returns:
      bool: More than ``BUDGET_RESERVE`` of the cap remains.

    Examples:
      >>> run.budget_left()  # doctest: +SKIP
      True
    """
    limiter = self.ctx.limiter
    return limiter.remaining > limiter.max_requests * BUDGET_RESERVE

  def done(self) -> list[Finding]:
    """Return the findings plus one ``info`` summary when items passed.

    Returns:
      list[Finding]: Findings; the summary turns ``warn`` + ``flaky``
      when a passing read needed the client retry.

    Examples:
      >>> run.done()  # doctest: +SKIP
    """
    if self.ok:
      summary = Finding(
        id=self.check_id,
        severity="info",
        layer="data",
        why_live="cross-layer",
        message=f"{self.ok} item(s) consistent",
      )
      self.findings.append(apply_flake_policy(summary, self.retried))
    return self.findings


def _samples_or_skip(run: _Run) -> Any:
  """Return ``ctx.samples`` when it has days, else record a skip.

  Args:
    run (_Run): Collector.

  Returns:
    Any: ``Samples`` or None.

  Examples:
    >>> _samples_or_skip(run)  # doctest: +SKIP
  """
  samples = run.ctx.samples
  if samples is None or not samples.days:
    run.skip("no samples (empty data or sampler failure)")
    return None
  return samples


def _list_params(**extra: str) -> dict[str, str]:
  """Return job-list query parameters without filter options.

  Args:
    **extra (str): Filter parameters (``end_time__date``, ``jid``, ...).

  Returns:
    dict[str, str]: Parameters.

  Examples:
    >>> _list_params(end_time__date="2026-01")
    {'include_filter_options': '0', 'end_time__date': '2026-01'}
  """
  return {"include_filter_options": "0", **extra}


def _jobs_for(run: _Run, value: str) -> ApiResult:
  """Read the job list filtered by ``end_time__date=value``.

  Args:
    run (_Run): Collector.
    value (str): ``YYYY-MM-DD``, ``YYYY-MM`` or ``YYYY``.

  Returns:
    ApiResult: Job list read.

  Examples:
    >>> _jobs_for(run, "2026-01-02").field("nj")  # doctest: +SKIP
  """
  return run.api(R_JOBS, "/api/jobs/", _list_params(end_time__date=value))


def _page_jids(result: ApiResult) -> list[str]:
  """Return the jids of a job list page.

  Args:
    result (ApiResult): Job list read.

  Returns:
    list[str]: Jids (empty on error).

  Examples:
    >>> _page_jids(result)  # doctest: +SKIP
  """
  if not isinstance(result.data, dict):
    return []
  return [str(r.get("jid")) for r in result.data.get("job_list") or []]


def _detail(run: _Run, jid: str) -> ApiResult:
  """Read a job detail without the slow XALT and proc parts.

  Args:
    run (_Run): Collector.
    jid (str): Job id.

  Returns:
    ApiResult: Detail read.

  Examples:
    >>> _detail(run, "1001").field("host_list")  # doctest: +SKIP
  """
  return run.api(
    R_DETAIL,
    f"/api/jobs/{quote(jid, safe='')}/",
    {"defer": "xalt,proc"},
    expensive=True,
  )


def _month_bounds(month: str) -> tuple[date, date]:
  """Return the first and last day of ``YYYY-MM``.

  Args:
    month (str): Month key.

  Returns:
    tuple[date, date]: First and last day.

  Examples:
    >>> _month_bounds("2024-02")
    (datetime.date(2024, 2, 1), datetime.date(2024, 2, 29))
  """
  first = date.fromisoformat(f"{month}-01")
  nxt = (first + timedelta(days=32)).replace(day=1)
  return first, nxt - timedelta(days=1)


def _host_window(row: dict) -> tuple[datetime, datetime]:
  """Return the job's host plot window, capped at ``HOST_WINDOW_MAX``.

  Args:
    row (dict): DB row with ``start_time`` / ``end_time``.

  Returns:
    tuple[datetime, datetime]: ``(lo, hi)``.

  Examples:
    >>> t = datetime(2026, 1, 1)
    >>> _host_window({"start_time": t, "end_time": t + timedelta(days=9)})[1]
    datetime.datetime(2026, 1, 8, 0, 0)
  """
  lo = row["start_time"]
  return lo, min(row["end_time"], lo + HOST_WINDOW_MAX)


def _host_plot(run: _Run, host: str, lo: datetime, hi: datetime) -> ApiResult:
  """Read ``api/host_plot/`` for one host and window.

  Args:
    run (_Run): Collector.
    host (str): Host FQDN.
    lo (datetime): Window start.
    hi (datetime): Window end.

  Returns:
    ApiResult: Host plot read.

  Examples:
    >>> _host_plot(run, "c1.example", lo, hi)  # doctest: +SKIP
  """
  return run.api(
    R_HOST_PLOT,
    "/api/host_plot/",
    {
      "host": host,
      "end_time__gte": lo.isoformat(),
      "end_time__lte": hi.isoformat(),
    },
    expensive=True,
  )


@check(
  "C1",
  layer="data",
  why_live="real-data",
  needs_roles=("operator",),
  covers_routes=(R_HOME, R_JOBS),
  order=50,
)
def check_c1(ctx: RunContext) -> list[Finding]:
  """C1: every sampled day is in ``date_list`` and lists ``nj >= 1`` jobs.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatches plus a summary.

  Examples:
    >>> check_c1(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C1")
  samples = _samples_or_skip(run)
  if samples is None:
    return run.done()
  home = run.api(R_HOME, "/api/home/")
  if home.error is not None:
    run.read_failed("api/home/ failed", home)
    return run.done()
  listed = home_days(home.data)
  for day in samples.days:
    queries: list[dict] = []
    d = date.fromisoformat(day)
    try:
      db_count = ctx.truth.range_count(d, d, queries)
    except TruthError as exc:
      run.skip(str(exc), queries)
      continue
    jobs = _jobs_for(run, day)
    finding = c1_day_listed(
      day,
      db_count,
      day in listed,
      jobs.field("nj"),
      home_cache=home.cache_state(),
      list_cache=jobs.cache_state(),
    )
    run.report(
      finding,
      jobs,
      queries,
      lambda q, d=d, jobs=jobs: ctx.truth.drill_day(
        d, _page_jids(jobs), PAGE_SIZE, q
      ),
    )
  return run.done()


@check(
  "T1",
  layer="data",
  why_live="cross-layer",
  needs_roles=("operator",),
  covers_routes=(R_JOBS,),
  order=51,
)
def check_t1(ctx: RunContext) -> list[Finding]:
  """T1: day and month ``nj`` equal the DB counts in the site time zone.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatches plus a summary.

  Examples:
    >>> check_t1(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "T1")
  samples = _samples_or_skip(run)
  if samples is None:
    return run.done()
  periods = [
    ("day", d, *(date.fromisoformat(d),) * 2)
    for d in [*samples.days, *samples.random_days]
  ]
  if samples.month:
    periods.append(("month", samples.month, *_month_bounds(samples.month)))
  for scope, key, lo, hi in dict.fromkeys(periods):
    queries: list[dict] = []
    try:
      db_count = ctx.truth.range_count(lo, hi, queries)
    except TruthError as exc:
      run.skip(str(exc), queries)
      continue
    jobs = _jobs_for(run, key)
    drill = (
      (
        lambda q, lo=lo, jobs=jobs: ctx.truth.drill_day(
          lo, _page_jids(jobs), PAGE_SIZE, q
        )
      )
      if scope == "day"
      else None
    )
    run.report(
      t1_count(scope, key, db_count, jobs.field("nj"), jobs.cache_state()),
      jobs,
      queries,
      drill,
    )
  return run.done()


@check(
  "C3",
  layer="data",
  why_live="real-data",
  tiers=("deep",),
  needs_roles=("operator",),
  covers_routes=(R_HOME, R_JOBS),
  order=52,
)
def check_c3(ctx: RunContext) -> list[Finding]:
  """C3: day counts sum to the month, month counts to the year.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatches plus a summary.

  Examples:
    >>> check_c3(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C3")
  samples = _samples_or_skip(run)
  if samples is None:
    return run.done()
  home = run.api(R_HOME, "/api/home/")
  if home.error is not None:
    run.read_failed("api/home/ failed", home)
    return run.done()
  listed = sorted(home_days(home.data))
  months = home_months(home.data)
  plans = []
  if samples.month:
    plans.append(
      (
        "month",
        samples.month,
        [d for d in listed if d.startswith(samples.month)],
      )
    )
  if samples.year:
    plans.append(
      ("year", samples.year, [m for m in months if m.startswith(samples.year)])
    )
  for kind, key, part_keys in plans:
    queries: list[dict] = []
    lo, hi = (
      _month_bounds(key)
      if kind == "month"
      else (date(int(key), 1, 1), date(int(key), 12, 31))
    )
    try:
      db_days = ctx.truth.range_day_counts(lo, hi, queries)
    except TruthError as exc:
      run.skip(str(exc), queries)
      continue
    db_parts: dict[str, int] = {}
    for day, n in db_days.items():
      part = day if kind == "month" else day[:7]
      db_parts[part] = db_parts.get(part, 0) + n
    parts: dict[str, Any] = {}
    for part in part_keys:
      if not run.budget_left():
        run.skip(f"{kind} {key}: request budget reserve reached", queries)
        break
      parts[part] = _jobs_for(run, part).field("nj")
    else:
      total = _jobs_for(run, key)
      run.report(
        c3_sum(
          kind,
          key,
          parts,
          total.field("nj"),
          db_parts,
          sum(db_days.values()),
          total.cache_state(),
        ),
        total,
        queries,
      )
  return run.done()


@check(
  "C4",
  layer="data",
  why_live="real-data",
  needs_roles=("operator",),
  covers_routes=(R_JOBS, R_HIST, R_BATCH),
  order=53,
)
def check_c4(ctx: RunContext) -> list[Finding]:
  """C4: ``nj`` agrees across the list, histogram and batch endpoints.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatches plus a summary.

  Examples:
    >>> check_c4(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C4")
  samples = _samples_or_skip(run)
  if samples is None:
    return run.done()
  for day in samples.days:
    queries: list[dict] = []
    d = date.fromisoformat(day)
    try:
      db_count = ctx.truth.range_count(d, d, queries)
    except TruthError as exc:
      run.skip(str(exc), queries)
      continue
    reads = {
      "list": _jobs_for(run, day),
      "histogram": run.api(
        R_HIST,
        "/api/jobs/histograms/",
        {"end_time__date": day, "group": "metric", "metric": HIST_METRIC},
        expensive=True,
      ),
      "batch": run.api(
        R_BATCH,
        "/api/jobs/histograms/batch/",
        {"end_time__date": day, "metrics": HIST_METRIC},
        expensive=True,
      ),
    }
    finding = c4_nj_agree(
      day,
      {name: r.field("nj") for name, r in reads.items()},
      db_count,
      {name: r.cache_state() for name, r in reads.items()},
    )
    odd = reads["list"]
    if finding is not None:
      odd = next(
        (r for r in reads.values() if r.field("nj") != db_count), reads["list"]
      )
    run.report(finding, odd, queries)
  return run.done()


@check(
  "C5",
  layer="data",
  why_live="real-data",
  tiers=("deep",),
  needs_roles=("operator",),
  covers_routes=(R_JOBS,),
  order=54,
)
def check_c5(ctx: RunContext) -> list[Finding]:
  """C5: list aggregates equal page sums (only with ``--max-pages`` > 0).

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: One ``n/a`` when off; else mismatches plus a summary.

  Examples:
    >>> check_c5(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C5")
  max_pages = ctx.config.max_pages
  if max_pages <= 0:
    return [
      Finding(
        id="C5",
        severity="n/a",
        layer="data",
        why_live="real-data",
        message="page sums off (--max-pages 0)",
      )
    ]
  samples = _samples_or_skip(run)
  if samples is None:
    return run.done()
  queries: list[dict] = []
  candidates = []
  try:
    for day in samples.days:
      d = date.fromisoformat(day)
      n = ctx.truth.range_count(d, d, queries)
      if 0 < n <= max_pages * PAGE_SIZE:
        candidates.append((n, day))
  except TruthError as exc:
    run.skip(str(exc), queries)
    return run.done()
  if not candidates:
    run.skip(f"no sampled day fits in {max_pages} pages", queries)
    return run.done()
  day = min(candidates)[1]
  first = _jobs_for(run, day)
  if first.error is not None:
    run.read_failed(f"{day}: list failed", first)
    return run.done()
  rows = list(first.data.get("job_list") or [])
  num_pages = int((first.data.get("pagination") or {}).get("num_pages") or 1)
  for page in range(2, min(num_pages, max_pages) + 1):
    nxt = run.api(
      R_JOBS, "/api/jobs/", _list_params(end_time__date=day, page=str(page))
    )
    if nxt.error is not None:
      run.read_failed(f"{day}: page {page} failed", nxt)
      return run.done()
    rows.extend(nxt.data.get("job_list") or [])
  run.report(
    c5_page_sums(
      day,
      int(first.data.get("nj") or 0),
      float((first.data.get("aggregates") or {}).get("total_node_hours") or 0),
      rows,
    ),
    first,
    queries,
  )
  return run.done()


@check(
  "C6",
  layer="data",
  why_live="real-data",
  needs_roles=("operator",),
  covers_routes=(R_JOBS, R_DETAIL),
  order=55,
)
def check_c6(ctx: RunContext) -> list[Finding]:
  """C6: each sampled job's list row equals its detail ``job_data``.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatches plus a summary.

  Examples:
    >>> check_c6(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C6")
  samples = _samples_or_skip(run)
  if samples is None:
    return run.done()
  for job in samples.jobs:
    listing = run.api(R_JOBS, "/api/jobs/", _list_params(jid=job.jid))
    detail = _detail(run, job.jid)
    if listing.error is not None or detail.error is not None:
      bad = listing if listing.error is not None else detail
      run.read_failed(f"{job.jid}: read failed", bad)
      continue
    rows = [
      r for r in listing.data.get("job_list") or [] if r.get("jid") == job.jid
    ]
    run.report(
      c6_row_matches(
        job.jid, rows[0] if rows else None, detail.data.get("job_data")
      ),
      detail,
      drill=lambda q, jid=job.jid: ctx.truth.drill_jid(jid, q),
    )
  return run.done()


def _poll_plots(run: _Run, jid: str) -> tuple[list[int], Any, ApiResult]:
  """Poll a job's plots while they answer 202, at most ``PLOT_POLLS`` times.

  Args:
    run (_Run): Collector.
    jid (str): Job id.

  Returns:
    tuple[list[int], Any, ApiResult]: Statuses, last JSON body (None when
    not JSON) and the last read.

  Examples:
    >>> _poll_plots(run, "1001")[0]  # doctest: +SKIP
    [202, 200]
  """
  statuses: list[int] = []
  path = f"/api/jobs/{quote(jid, safe='')}/plots/"
  while True:
    result = run.api(R_PLOTS, path, expensive=True, memo=False)
    statuses.append(result.resp.status)
    try:
      body = result.resp.json()
    except ValueError:
      body = None
    if result.resp.status != 202 or len(statuses) >= PLOT_POLLS:
      return statuses, body, result
    wait = (body or {}).get("retry_after_seconds") or 2
    run.ctx.limiter.backoff(min(float(wait), PLOT_POLL_WAIT_MAX_S))


@check(
  "C7",
  layer="data",
  why_live="real-data",
  needs_roles=("operator",),
  covers_routes=(R_DETAIL, R_TYPE, R_PLOTS),
  order=56,
)
def check_c7(ctx: RunContext) -> list[Finding]:
  """C7: every schema type answers 200 and has content once ready; plots poll.

  Plots are polled only for the first ``config.plot_poll_jobs`` jobs.
  Type requests stop once the request reserve is reached.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatches plus a summary.

  Examples:
    >>> check_c7(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C7")
  samples = _samples_or_skip(run)
  if samples is None:
    return run.done()
  for index, job in enumerate(samples.jobs):
    detail = _detail(run, job.jid)
    if detail.error is not None:
      run.read_failed(f"{job.jid}: detail failed", detail)
      continue
    for type_name in sorted((detail.data.get("schema") or {}).keys()):
      if not run.budget_left():
        run.skip(
          f"{job.jid}: request budget reserve reached before {type_name}"
        )
        break
      result = run.api(
        R_TYPE,
        f"/api/jobs/{quote(job.jid, safe='')}/{quote(type_name, safe='')}/",
        expensive=True,
      )
      run.report(
        c7_type(job.jid, type_name, result.error or result.data),
        result,
        drill=lambda q, jid=job.jid: ctx.truth.drill_jid(jid, q),
      )
    if index < ctx.config.plot_poll_jobs:
      statuses, body, last = _poll_plots(run, job.jid)
      run.report(
        c7_plots(job.jid, statuses, body),
        last,
        drill=lambda q, jid=job.jid: ctx.truth.drill_jid(jid, q),
      )
  return run.done()


@check(
  "C9",
  layer="data",
  why_live="cross-layer",
  needs_roles=("operator",),
  covers_routes=(R_MONITOR,),
  order=57,
)
def check_c9(ctx: RunContext) -> list[Finding]:
  """C9: ``job_monitor`` ``total_jobs`` equals the DB nj of the same window.

  Compares the sampled users present in the monitor (or its first row).
  The job list cannot express the monitor's sub-day window start, so the
  DB count over the exact window is the reference: ``start_time`` to the
  response's ``end_time``. The page cache is not dropped when accounting
  ingest adds jobs that ended inside a cached window, so C9 reads a nonce
  URL (its own cache key) and the API counts the rows the DB holds when C9
  asks. Jobs ingested between that answer and the DB count can still make
  the DB higher, so a mismatch is read again (fresh nonce, fresh count, up
  to ``C9_FRESH_READS``) and only the last read is reported.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatches plus a summary.

  Examples:
    >>> check_c9(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C9")
  sampled = ctx.samples.users if ctx.samples else []
  for attempt in range(1, C9_FRESH_READS + 1):
    nonce = f"{ctx.config.seed}-{secrets.token_hex(6)}"
    param = access.CACHED_ROUTES[R_MONITOR]
    path = access.nonce_path("/api/job_monitor/", param, nonce)
    monitor = run.api(R_MONITOR, path, memo=False)
    if monitor.error is not None:
      run.read_failed("job_monitor failed", monitor)
      return run.done()
    rows = {r.get("username"): r for r in monitor.data.get("results") or []}
    users = [u for u in sampled if u in rows] or list(rows)[:1]
    if not users:
      run.skip("job_monitor has no rows in its window")
      return run.done()
    since = _parse_instant(monitor.data.get("start_time"))
    until = _parse_instant(monitor.data.get("end_time"))
    if since is None or until is None:
      run.skip("job_monitor response has no start_time/end_time window")
      return run.done()
    compared: list[tuple[str, Finding | None, list[dict], str | None]] = []
    for user in users:
      queries: list[dict] = []
      try:
        db_count = ctx.truth.user_window_count(user, since, until, queries)
      except TruthError as exc:
        compared.append((user, None, queries, str(exc)))
        continue
      total = int(rows[user].get("total_jobs") or 0)
      finding = c9_monitor_total(user, total, db_count, monitor.cache_state())
      compared.append((user, finding, queries, None))
    if attempt == C9_FRESH_READS or all(c[1] is None for c in compared):
      break
  for user, finding, queries, skipped in compared:
    if skipped is not None:
      run.skip(skipped, queries)
      continue
    run.report(
      finding,
      monitor,
      queries,
      lambda q, user=user: ctx.truth.drill_facet("user", user, q),
    )
  return run.done()
  rows = {r.get("username"): r for r in monitor.data.get("results") or []}
  sampled = ctx.samples.users if ctx.samples else []
  users = [u for u in sampled if u in rows] or list(rows)[:1]
  if not users:
    run.skip("job_monitor has no rows in its window")
    return run.done()
  since = _parse_instant(monitor.data.get("start_time"))
  until = _parse_instant(monitor.data.get("end_time"))
  if since is None or until is None:
    run.skip("job_monitor response has no start_time/end_time window")
    return run.done()
  for user in users:
    queries: list[dict] = []
    try:
      db_count = ctx.truth.user_window_count(user, since, until, queries)
    except TruthError as exc:
      run.skip(str(exc), queries)
      continue
    run.report(
      c9_monitor_total(
        user,
        int(rows[user].get("total_jobs") or 0),
        db_count,
        monitor.cache_state(),
      ),
      monitor,
      queries,
      lambda q, user=user: ctx.truth.drill_facet("user", user, q),
    )
  return run.done()


@check(
  "C10",
  layer="data",
  why_live="real-data",
  needs_roles=("operator",),
  covers_routes=(R_HOME, R_PUB),
  order=58,
)
def check_c10(ctx: RunContext) -> list[Finding]:
  """C10: public dashboard periods fall within the ``date_list`` range.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatch (with ``public_metrics_artifact`` readiness
    drill-down) or a summary.

  Examples:
    >>> check_c10(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C10")
  home = run.api(R_HOME, "/api/home/")
  pub = run.api(R_PUB, "/api/pub/cluster-dashboard/", role="anon")
  for result in (home, pub):
    if result.error is not None:
      run.read_failed(f"{result.route} failed", result)
      return run.done()
  sections = (pub.data.get("sections") or {}).get("expansion_factor") or {}
  out = c10_out_of_range(
    sections.get("monthly_period_keys") or [],
    sections.get("yearly_period_keys") or [],
    home_months(home.data),
  )
  queries: list[dict] = []
  present: list[str] = []
  try:
    for key in out:
      rows = ctx.truth.drill_pub_period(key, queries)
      if any(not r.get("rebuild_required") for r in rows):
        present.append(key)
  except TruthError as exc:
    run.skip(str(exc), queries)
    return run.done()
  run.report(c10_finding(out, present), pub, queries)
  return run.done()


@check(
  "C11",
  layer="data",
  why_live="real-data",
  needs_roles=("operator",),
  covers_routes=(R_HOME, R_PUB),
  order=59,
)
def check_c11(ctx: RunContext) -> list[Finding]:
  """C11: ``machine_name`` is identical on the home and pub endpoints.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatch or a summary.

  Examples:
    >>> check_c11(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C11")
  home = run.api(R_HOME, "/api/home/")
  pub = run.api(R_PUB, "/api/pub/cluster-dashboard/", role="anon")
  for result in (home, pub):
    if result.error is not None:
      run.read_failed(f"{result.route} failed", result)
      return run.done()
  run.report(
    c11_machine_names(
      {
        "home": home.data.get("machine_name"),
        "pub": pub.data.get("machine_name"),
      }
    ),
    pub,
  )
  return run.done()


def _jobs_with_rows(
  run: _Run,
) -> tuple[list, dict[str, dict], list[dict]] | None:
  """Return sampled jobs, their DB rows and the queries, or record a skip.

  Args:
    run (_Run): Collector.

  Returns:
    tuple[list, dict[str, dict], list[dict]] | None: ``(jobs, rows,
    queries)`` or None after a skip.

  Examples:
    >>> _jobs_with_rows(run)  # doctest: +SKIP
  """
  samples = _samples_or_skip(run)
  if samples is None:
    return None
  queries: list[dict] = []
  try:
    rows = run.ctx.truth.job_rows([j.jid for j in samples.jobs], queries)
  except TruthError as exc:
    run.skip(str(exc), queries)
    return None
  return samples.jobs, rows, queries


@check(
  "C13",
  layer="data",
  why_live="cross-layer",
  needs_roles=("operator",),
  covers_routes=(R_DETAIL,),
  order=60,
)
def check_c13(ctx: RunContext) -> list[Finding]:
  """C13: ``host_list`` and ``nhosts`` agree in the API and with the DB.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatches plus a summary.

  Examples:
    >>> check_c13(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C13")
  loaded = _jobs_with_rows(run)
  if loaded is None:
    return run.done()
  jobs, rows, queries = loaded
  for job in jobs:
    detail = _detail(run, job.jid)
    row = rows.get(job.jid) or {}
    if detail.error is not None:
      run.read_failed(f"{job.jid}: detail failed", detail)
      continue
    run.report(
      c13_hosts(
        job.jid,
        detail.data.get("host_list"),
        (detail.data.get("job_data") or {}).get("nhosts"),
        row.get("host_list"),
        row.get("nhosts"),
      ),
      detail,
      queries,
      lambda q, jid=job.jid: ctx.truth.drill_jid(jid, q),
    )
  return run.done()


@check(
  "C14",
  layer="data",
  why_live="real-data",
  needs_roles=("operator",),
  covers_routes=(R_HOST_PLOT,),
  order=61,
)
def check_c14(ctx: RunContext) -> list[Finding]:
  """C14: ``host_plot`` of each job's first host returns a plot or a reason.

  Only the first ``config.plot_poll_jobs`` jobs with hosts are plotted
  (``host_plot`` reads raw ``host_data``).

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatches plus a summary.

  Examples:
    >>> check_c14(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C14")
  loaded = _jobs_with_rows(run)
  if loaded is None:
    return run.done()
  jobs, rows, base = loaded
  plotted = [j for j in jobs if j.hosts and j.jid in rows]
  for job in plotted[: ctx.config.plot_poll_jobs]:
    lo, hi = _host_window(rows[job.jid])
    host = job.hosts[0]
    result = _host_plot(run, host, lo, hi)
    queries = list(base)
    payload = result.error or result.data
    db_samples = None
    if isinstance(payload, dict) and not payload.get("plot_item"):
      try:
        db_samples = len(ctx.truth.drill_host(host, lo, hi, queries))
      except TruthError as exc:
        run.skip(str(exc), queries)
        continue
    run.report(
      c14_host_plot(host, payload, db_samples, result.cache_state()),
      result,
      queries,
    )
  return run.done()


@check(
  "T2",
  layer="data",
  why_live="cross-layer",
  # T2_YEARS is a DISTINCT over every job_data row: never in the smoke tier.
  tiers=("deep",),
  needs_roles=("operator",),
  covers_routes=(R_HOME,),
  order=62,
)
def check_t2(ctx: RunContext) -> list[Finding]:
  """T2: ``api/home/`` ``year_list`` equals the DB's distinct years.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatch or a summary.

  Examples:
    >>> check_t2(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "T2")
  queries: list[dict] = []
  try:
    db_years = ctx.truth.years(queries)
  except TruthError as exc:
    run.skip(str(exc), queries)
    return run.done()
  home = run.api(R_HOME, "/api/home/")
  run.report(
    t2_years(db_years, home.field("year_list"), home.cache_state()),
    home,
    queries,
  )
  return run.done()


@check(
  "T3",
  layer="data",
  why_live="cross-layer",
  needs_roles=("operator",),
  covers_routes=(R_DETAIL,),
  order=63,
)
def check_t3(ctx: RunContext) -> list[Finding]:
  """T3: each sampled jid's DB row equals the API detail ``job_data``.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatches plus a summary.

  Examples:
    >>> check_t3(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "T3")
  loaded = _jobs_with_rows(run)
  if loaded is None:
    return run.done()
  jobs, rows, queries = loaded
  for job in jobs:
    detail = _detail(run, job.jid)
    api_row = detail.error or (detail.data or {}).get("job_data")
    run.report(
      t3_row(job.jid, rows.get(job.jid), api_row),
      detail,
      queries,
      lambda q, jid=job.jid: ctx.truth.drill_jid(jid, q),
    )
  return run.done()


@check(
  "T4",
  layer="data",
  why_live="cross-layer",
  needs_roles=("operator",),
  covers_routes=(R_HOST_PLOT,),
  order=64,
)
def check_t4(ctx: RunContext) -> list[Finding]:
  """T4: the newest ``host_data`` sample (7 days) shows on ``host_plot``.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: Mismatch or a summary.

  Examples:
    >>> check_t4(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "T4")
  queries: list[dict] = []
  try:
    newest = ctx.truth.newest_host_data(queries)
  except TruthError as exc:
    run.skip(str(exc), queries)
    return run.done()
  if newest is None:
    run.report(t4_newest(None, None), None, queries)
    return run.done()
  hi = newest["time"]
  lo = hi - timedelta(hours=1)
  result = _host_plot(run, newest["host"], lo, hi + timedelta(seconds=1))
  run.report(
    t4_newest(newest, result.error or result.data, result.cache_state()),
    result,
    queries,
    lambda q: ctx.truth.drill_host(newest["host"], lo, hi, q),
  )
  return run.done()


@check(
  "C15",
  layer="data",
  why_live="cross-layer",
  needs_roles=("operator",),
  covers_routes=(R_POWER,),
  order=65,
)
def check_c15(ctx: RunContext) -> list[Finding]:
  """C15: one closed power_efficiency day equals a DB recomputation.

  Reads the ``POWER_BUCKET_SECTION`` section over the last
  ``POWER_EFFICIENCY_DAYS`` days, takes its oldest full day bucket and
  recounts that site-local day's jobs and prorated node-hours from
  ``job_data`` with SQL of its own (``C15_POWER_DAY_BUCKET``), capped at
  the response's ``window_end`` so jobs that ended after the API computed
  (or cached) its answer do not count.

  Args:
    ctx (RunContext): Run context.

  Returns:
    list[Finding]: A mismatch or a summary, or one skip.

  Examples:
    >>> check_c15(ctx)  # doctest: +SKIP
  """
  run = _Run(ctx, "C15")
  result = run.api(
    R_POWER,
    "/" + R_POWER,
    {"section": POWER_BUCKET_SECTION, "days": str(POWER_EFFICIENCY_DAYS)},
    expensive=True,
  )
  if result.error is not None:
    run.read_failed(f"power_efficiency {POWER_BUCKET_SECTION} failed", result)
    return run.done()
  row = c15_closed_bucket(result.data)
  cap = _parse_instant(result.data.get("window_end"))
  if row is None or not isinstance(cap, datetime):
    run.skip("power_efficiency answer has no full day bucket or window_end")
    return run.done()
  queries: list[dict] = []
  try:
    db = ctx.truth.power_day_bucket(
      date.fromisoformat(row["label"]), cap, queries
    )
  except TruthError as exc:
    run.skip(str(exc), queries)
    return run.done()
  run.report(c15_power_bucket(row["label"], db, row), result, queries)
  return run.done()

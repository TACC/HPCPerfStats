"""Browser page checks: every page_map view rendered in headless Chromium.

``BROWSER-PAGES`` renders each view per sample with the CSP enforced, waits
for the H7 ready signal (or the page_map fallback, reported as
``H7-ABSENT``), checks the h1, compares a thin slice of the rendered page
with the API response the page itself received, and records sub-request
statuses, console and page errors, CSP violations, timings and web vitals.
``ACCESS-PAGE-MATRIX`` checks what anonymous and non-staff users see.

Attributes:
  BROWSER_VIEWS (tuple[str, ...]): page_map views ``BROWSER-PAGES``
    handles; a page_map view outside this tuple is an unhandled-view fail.
  DEEP_MAX_JOBS (int): Sampled jobs rendered per deep run.
  DEEP_MAX_DAYS (int): Sampled days rendered as job lists per deep run.
  DERIVE_DAYS (int): Newest days tried when deriving a sample via the API.
  DERIVE_DETAIL_MAX (int): Job details read at most while looking for a
    derived job with schema types.
  WEB_VITAL_THRESHOLDS (dict[str, tuple[float, float]]): ``(good,
    needs-improvement)`` upper bounds for LCP ms, CLS and long-task ms;
    above the second bound is poor.
  ANON_REDIRECT_PATHS (dict[str, str]): ``/machine/`` path an anonymous
    visitor must be sent to ``/login_prompt`` from, to its page_map view.
  NO_JOBS_TEXT (str): Job list empty-state text.
  PLOT_UNAVAILABLE_TEXT (str): Plot placeholder text when no plot exists.
  PUB_EMPTY_TEXT (str): Pub dashboard text for a grouping without data.
  TEST_LOGIN_DISABLED_TEXT (str): PageTestLogin banner when the API is off.
  JOB_LIST_JS (str): Page function extracting the job list facts from the
    ``job-list-*`` test ids (``job-list-total`` ``data-nj``), or from the
    heading and table caption on a build without them.
  HOSTS_JS (str): Page function extracting the Hosts table
    (``job-detail-hosts-row`` / ``job-detail-hosts-empty``).
  JOB_MONITOR_JS (str): Page function counting ``job-monitor-row`` rows
    and the ``job-monitor-empty`` state.
  KEY_MINTING_VIEWS (tuple[str, ...]): Views whose page calls
    ``GET /api/user-api-key/``, which mints a key when the session identity
    (username, is_staff) has none.
  KEY_IDENTITY_ROLES (tuple[str, ...]): Roles that authenticated with a key
    of exactly their session identity, so that GET finds the key.
  VIEW_API_PATHS (dict[str, str]): Example-URL views to the API path regex
    whose response the rendered page is compared with.
  STAFF_DENIED_VIEWS (dict[str, str | None]): Staff views a non-staff
    visit must show as denied, to the API path regex of a view that refuses
    in the client (it sends no request, so no 403 is seen) or None when the
    API's 403 is expected.
  POWER_EFFICIENCY_SECTIONS (tuple[str, ...]): Power Usage and Efficiency
    chart sections; each root is ``power-efficiency-<id>-section`` with
    ``data-section-state``.
  POWER_EFFICIENCY_CARDS (int): Summary cards the page renders.
  POWER_EFFICIENCY_JS (str): Page function returning the summary card
    count and the ``Jobs`` card text.
  STAFF_VIEW_REASON (str): Gap reason for a staff view under non-staff.
  MINT_KEY_REASON (str): Gap reason for a key-minting view without
    ``--allow-writes``.
  BROWSER_SIDE_EFFECT (str): Report-header line for the session writes the
    browser checks cause.
  ADMIN_SECTIONS (tuple[str, ...]): Admin Monitor section ids; each root is
    ``admin-monitor-<id>-section`` with ``data-section-state``.
  ADMIN_H8_SECTION (str): Section added by H8; missing means not deployed.
  ADMIN_SECTION_API (dict[str, str]): Admin Monitor section id to the
    ``section`` query value its panel requests.
  SETTLED (tuple[str, ...]): Final section states; any other state after
    the wait is a stuck section.
  ADMIN_SECTION_WAIT_MS (dict[str, int]): Admin Monitor section id to how
    long ``expand_sections`` waits on it: the section's
    ``ADMIN_SECTION_SERVER_BOUND_MS`` plus ``SECTION_SETTLE_MARGIN_MS``
    (``policy``); sections without a documented server bound get
    ``SETTLE_TIMEOUT_MS``.
  TEXT_JS (str): Page function returning one element's text by id.
  STAFF_MENU_LABEL (str): Accessible name of the staff actions menu button.
  STAFF_COMMIT_PREFIX (str): Text the staff menu commit link starts with.
  STAFF_BUILD_JS (str): Page function returning the open staff menu's
    commit link text and its ``staff-build-line`` lines.
  STAFF_VERSION_LINE (re.Pattern[str]): ``Version <tag>`` with an optional
    `` +<N> commit(s)``.
  STAFF_CANDIDATE_LINE (re.Pattern[str]): ``<version> candidate``.
  VIEW_HANDLERS (dict[str, Callable[[VisitRun], None]]): View-specific
    interactions and rendered-vs-API comparisons run after the ready wait.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from site_smoke import browser as smoke_browser
from site_smoke.finding import Finding, log_window_around
from site_smoke.policy import (
  ADMIN_ROUTE,
  ADMIN_SECTION_SERVER_BOUND_MS,
  SECTION_SETTLE_MARGIN_MS,
  admin_section_route,
  budget_finding,
  record_only,
)
from site_smoke.registry import check
from site_smoke.samples import JobSample, Samples
from site_smoke.truth_db import TYPED_SCAN_ROWS

if TYPE_CHECKING:
  from site_smoke.browser import BrowserSession, PageRecorder
  from site_smoke.config import RunContext

BROWSER_VIEWS = (
  "search",
  "jobList",
  "jobDetail",
  "typeDetail",
  "hostDetail",
  "adminMonitor",
  "jobMonitor",
  "powerEfficiency",
  "pageApiKey",
  "pageTestLogin",
  "notFound",
  "pubClusterDashboard",
)
DEEP_MAX_JOBS = 3
DEEP_MAX_DAYS = 3
DERIVE_DAYS = 3
DERIVE_DETAIL_MAX = 6
WEB_VITAL_THRESHOLDS = {
  "lcp_ms": (2500.0, 4000.0),
  "cls": (0.1, 0.25),
  "long_task_ms": (200.0, 600.0),
}
ANON_REDIRECT_PATHS = {
  "/machine/": "search",
  "/machine/jobs/": "jobList",
  "/machine/admin_monitor/": "adminMonitor",
}
NO_JOBS_TEXT = "No jobs match these filters."
PLOT_UNAVAILABLE_TEXT = "Unavailable — Data not available."
PUB_EMPTY_TEXT = "No histogram data for this grouping yet."
TEST_LOGIN_DISABLED_TEXT = "Test login is not available on this site."
KEY_MINTING_VIEWS = ("pageApiKey",)
KEY_IDENTITY_ROLES = ("operator", "nonstaff")
VIEW_API_PATHS = {
  "jobMonitor": r"/api/job_monitor/",
  "powerEfficiency": r"/api/power_efficiency/",
  "pubClusterDashboard": r"/api/pub/cluster-dashboard/",
}
STAFF_DENIED_VIEWS = {
  "adminMonitor": None,
  "jobMonitor": None,
  "powerEfficiency": r"/api/power_efficiency/",
}
POWER_EFFICIENCY_SECTIONS = (
  "energy_efficiency",
  "machine_use",
  "precision",
  "indicators",
)
POWER_EFFICIENCY_CARDS = 9
STAFF_VIEW_REASON = "staff view; browsing as non-staff"
MINT_KEY_REASON = "would mint an API key; needs --allow-writes"
BROWSER_SIDE_EFFECT = (
  "browser page loads refresh the session rows of the browsing roles"
)
ADMIN_SECTIONS = (
  "host-time",
  "xalt-coverage",
  "rabbit-host-time",
  "timescaledb-stats",
  "cache-stats",
  "rabbitmq-stats",
  "telemetry-health",
  "ingest-coverage",
  "data-quality",
)
ADMIN_H8_SECTION = "data-quality"
ADMIN_SECTION_API = {
  "host-time": "hosts",
  "xalt-coverage": "xalt",
  "rabbit-host-time": "rabbitmq_hosts",
  "timescaledb-stats": "timescaledb",
  "cache-stats": "cache",
  "rabbitmq-stats": "rabbitmq",
  "telemetry-health": "telemetry_health",
  "ingest-coverage": "ingest_coverage",
  "data-quality": "data_quality",
}
SETTLED = ("ready", "error")
ADMIN_SECTION_WAIT_MS = {
  section: ADMIN_SECTION_SERVER_BOUND_MS[api] + SECTION_SETTLE_MARGIN_MS
  for section, api in ADMIN_SECTION_API.items()
  if api in ADMIN_SECTION_SERVER_BOUND_MS
}

JOB_LIST_JS = (
  """() => {
  const main = document.getElementById('main-content')
    || document.querySelector('main') || document.body;
  const h1s = [...document.querySelectorAll('h1')].map((h) => h.innerText.trim());
  const total = main.querySelector('[data-testid=job-list-total][data-nj]');
  if (total) {
    const body = main.querySelector('[data-testid=job-list-rows]');
    const rows = body ? body.querySelectorAll('[data-testid=job-list-row]') : [];
    const empty = !!main.querySelector('[data-testid=job-list-empty]');
    if (!rows.length && !empty) return null;
    const jid = main.querySelector('[data-testid=job-row-jid]');
    return {
      h1s, nj: Number(total.getAttribute('data-nj')), rows: rows.length,
      firstJid: jid ? jid.innerText.trim() : null, empty, source: 'testid',
    };
  }
  const heading = [...main.querySelectorAll('h2')].map((h) => h.innerText)
    .find((t) => /^\\s*Jobs\\s*=/.test(t)) || '';
  const m = heading.match(/(\\d[\\d,]*)\\s*$/);
  const table = [...main.querySelectorAll('table')].find((t) =>
    (t.querySelector('caption')?.innerText || '').startsWith('Job list for'));
  const rows = table ? [...table.querySelectorAll('tbody tr')]
    .filter((r) => r.querySelector('a[href*="/machine/job/"]')) : [];
  const empty = main.innerText.includes("""
  + repr(NO_JOBS_TEXT)
  + """);
  if (!m || (!rows.length && !empty)) return null;
  const link = rows.length ? rows[0].querySelector('a[href*="/machine/job/"]') : null;
  return {
    h1s, nj: Number(m[1].replace(/,/g, '')), rows: rows.length,
    firstJid: link ? link.innerText.trim() : null, empty, source: 'heuristic',
  };
}"""
)

HOSTS_JS = """() => {
  const main = document.querySelector('main') || document.body;
  if (main.querySelector('[data-testid=job-detail-hosts-empty]')) return [];
  const rows = [...main.querySelectorAll('[data-testid=job-detail-hosts-row]')];
  if (rows.length) return rows.map((r) => r.innerText.trim());
  const table = [...main.querySelectorAll('table')].find((t) =>
    (t.querySelector('caption')?.innerText || '')
      .startsWith('Execution hosts for job'));
  if (!table) return null;
  return [...table.querySelectorAll('tbody tr td:first-child')]
    .map((c) => c.innerText.trim());
}"""

JOB_MONITOR_JS = """() => {
  const main = document.querySelector('main') || document.body;
  const rows = main.querySelectorAll('[data-testid=job-monitor-row]').length;
  const empty = !!main.querySelector('[data-testid=job-monitor-empty]');
  return rows || empty ? {rows, empty} : null;
}"""

POWER_EFFICIENCY_JS = """() => {
  const dl = document.querySelector(
    '[data-testid=power-efficiency-summary-cards]');
  if (!dl) return null;
  const pairs = [...dl.querySelectorAll('dt')].map(
    (dt) => [dt.innerText.trim(), dt.nextElementSibling?.innerText.trim()]);
  const jobs = pairs.find((p) => p[0] === 'Jobs');
  return {cards: pairs.length, jobs: jobs ? jobs[1] ?? null : null};
}"""

TEXT_JS = "(id) => document.getElementById(id)?.innerText ?? null"

STAFF_MENU_LABEL = "Staff actions"
STAFF_COMMIT_PREFIX = "Current github commit:"
STAFF_BUILD_JS = """(prefix) => {
  const commit = [...document.querySelectorAll('[role=menuitem]')].find(
    (el) => el.textContent.trim().startsWith(prefix));
  const lines = [...document.querySelectorAll(
    '[data-testid="staff-build-line"]')].map((el) => el.textContent.trim());
  return {commit: commit ? commit.textContent.trim() : null, lines};
}"""
STAFF_VERSION_LINE = re.compile(r"Version (\S+)(?: \+(\d+) (commits?))?")
STAFF_CANDIDATE_LINE = re.compile(r"\S+ candidate")


@dataclass(frozen=True)
class Visit:
  """One page to render and what to expect from it.

  Attributes:
    view (str): page_map view name.
    path (str): Site path.
    role (str): Browser role (``anon`` for pub views).
    expected_h1 (str | None): Exact h1 expected, when knowable up front.
    api_path (str | None): Regex (``fullmatch``) of the API path whose
      response the page renders.
    facts (dict[str, str]): Sample facts (``jid``, ``type``, ``host``).
    allowed (dict[str, tuple[int, ...]]): Path prefix to sub-request
      statuses expected on this page.
  """

  view: str
  path: str
  role: str
  expected_h1: str | None = None
  api_path: str | None = None
  facts: dict[str, str] = field(default_factory=dict)
  allowed: dict[str, tuple[int, ...]] = field(default_factory=dict)


def browse_role(ctx: RunContext) -> str | None:
  """Pick the role the machine pages are browsed as.

  Args:
    ctx (RunContext): Run context (profile, secrets, minted key).

  Returns:
    str | None: ``operator`` under profile full with an operator key,
    otherwise ``nonstaff`` when a test key exists, else None.

  Examples:
    >>> browse_role(ctx)  # doctest: +SKIP
    'operator'
  """
  if ctx.config.profile == "full" and ctx.secrets.operator_key:
    return "operator"
  if ctx.secrets.test_key or ctx.minted_key:
    return "nonstaff"
  return None


def recent_days(date_list: Iterable[Any], limit: int) -> list[str]:
  """Return the newest ``YYYY-MM-DD`` days in ``/api/home/`` ``date_list``.

  Args:
    date_list (Iterable[Any]): ``[[month, [[day, dom], ...]], ...]``.
    limit (int): Days to return.

  Returns:
    list[str]: Up to ``limit`` days, newest first; empty when the list is
    empty or malformed.

  Examples:
    >>> recent_days(
    ...   [["2026-11", [["2026-11-03", "3"], ["2026-11-30", "30"]]]], 1
    ... )
    ['2026-11-30']
    >>> recent_days([], 3)
    []
  """
  days: list[str] = []
  for entry in date_list or []:
    if isinstance(entry, (list, tuple)) and len(entry) == 2:
      for day in entry[1] or []:
        if isinstance(day, (list, tuple)) and day:
          days.append(str(day[0]))
  return sorted(set(days), reverse=True)[:limit]


def derive_samples(
  ctx: RunContext, role: str, notes: list[str] | None = None
) -> Samples | None:
  """Build a one-job sample through the API as ``role``.

  Used when the sampler produced nothing or no sampled job has schema types,
  and for the non-staff role (whose visible jobs differ from the DB-wide
  sample). The newest ``DERIVE_DAYS``
  days are tried in turn: of each day's first ``DERIVE_DETAIL_MAX`` jobs
  the first with host_data schema types is taken (typeDetail needs one),
  and only when no tried day has one, the first job listed (the newest
  day's jobs often have no schema yet). The job detail API serves a schema
  only from a fingerprint-current detail artifact, so right after an
  artifact contract bump it can find none while DB truth has some.

  Args:
    ctx (RunContext): Run context.
    role (str): Role whose client asks.
    notes (list[str] | None): Gets one line saying what was read (days,
      job detail statuses, whether a schema was found), for skip messages.

  Returns:
    Samples | None: One day and its first job, None without data.

  Examples:
    >>> derive_samples(ctx, "operator").jobs[0].jid  # doctest: +SKIP
    '1234567'
  """
  client = ctx.client_for(role)
  notes = [] if notes is None else notes
  home = client.get("/api/home/", expensive=True)
  if home.status != 200:
    notes.append(f"API derive as {role}: /api/home/ HTTP {home.status}")
    return None
  picked = None
  days = recent_days(home.json().get("date_list") or [], DERIVE_DAYS)
  statuses: dict[int, int] = {}
  for listed_day in days:
    listing = client.get(
      "/api/jobs/", params={"end_time__date": listed_day}, expensive=True
    )
    rows = listing.json().get("job_list") or [] if listing.status == 200 else []
    for row in rows[:DERIVE_DETAIL_MAX]:
      detail = client.get(f"/api/jobs/{row.get('jid')}/", expensive=True)
      statuses[detail.status] = statuses.get(detail.status, 0) + 1
      body = detail.json() if detail.status == 200 else {}
      schema = body.get("schema")
      schema = schema if isinstance(schema, dict) else {}
      if picked is None or schema:
        picked = (listed_day, row, body, schema)
      if schema:
        break
    if picked and picked[3]:
      break
  read = ", ".join(f"{code} x{n}" for code, n in sorted(statuses.items()))
  found = "one" if picked and picked[3] else "none"
  notes.append(
    f"API derive as {role}: days {', '.join(days) or 'none'}, "
    f"{sum(statuses.values())} job details"
    + (f" (HTTP {read})" if read else "")
    + f", {found} with schema types"
  )
  if picked is None:
    return None
  day, row, body, schema = picked
  jid = str(row.get("jid"))
  job = JobSample(
    jid=jid,
    day=day,
    kind="first",
    user=str(row.get("username") or ""),
    account=str(row.get("account") or ""),
    queue=str(row.get("queue") or ""),
    hosts=[str(h) for h in body.get("host_list") or row.get("host_list") or []],
    schema_types=sorted(schema),
  )
  return Samples(
    seed=ctx.config.seed,
    days=[day],
    random_days=[],
    month=day[:7],
    year=day[:4],
    jobs=[job],
    users=[job.user] if job.user else [],
    accounts=[job.account] if job.account else [],
    queues=[job.queue] if job.queue else [],
  )


def plan_visits(
  page_map: Mapping[str, Any],
  samples: Samples | None,
  *,
  tier: str,
  role: str,
  staff: bool,
  allow_writes: bool = False,
) -> tuple[list[Visit], dict[str, str], list[str]]:
  """Turn the page map and the sample into the list of pages to render.

  Args:
    page_map (Mapping[str, Any]): Parsed ``page_map.json``.
    samples (Samples | None): Sample to fan out over; job-bound views are
      left out without one.
    tier (str): ``smoke`` (one page per view) or ``deep``.
    role (str): Role for machine pages.
    staff (bool): Whether ``role`` is staff; staff-only views are left out
      otherwise.
    allow_writes (bool): ``--allow-writes``; without it a view in
      ``KEY_MINTING_VIEWS`` is planned only for a role in
      ``KEY_IDENTITY_ROLES`` (whose key already exists, so the page's
      ``GET /api/user-api-key/`` mints nothing).

  Returns:
    tuple[list[Visit], dict[str, str], list[str]]: Visits, views left out
    as not applicable with the reason (``STAFF_VIEW_REASON`` or
    ``MINT_KEY_REASON``), and job-bound views left out for lack of a
    sample.

  Examples:
    >>> from site_smoke.config import load_page_map
    >>> visits, na, nosample = plan_visits(
    ...   load_page_map(), None, tier="smoke", role="nonstaff", staff=False
    ... )
    >>> sorted(na), "jobDetail" in nosample
    (['adminMonitor', 'jobMonitor', 'powerEfficiency'], True)
    >>> "pageApiKey" in plan_visits(
    ...   load_page_map(), None, tier="smoke", role="oauth", staff=False
    ... )[1]
    True
  """
  views = page_map["views"]
  deep = tier == "deep"
  sampled = list(samples.jobs if samples else [])
  limit = DEEP_MAX_JOBS if deep else 1
  jobs = sampled[:limit]
  typed = [j for j in sampled if j.schema_types][:limit]
  visits: list[Visit] = []
  not_applicable: dict[str, str] = {}

  def add(view: str, path: str, **kw: Any) -> None:
    """Append a visit with the page_map's fixed h1 unless one is given.

    Args:
      view (str): View name.
      path (str): Site path.
      **kw (Any): Extra ``Visit`` fields (``expected_h1``, ``api_path``,
        ``facts``, ``allowed``, ``role``).

    Returns:
      None

    Examples:
      >>> add("search", "/machine/")  # doctest: +SKIP
    """
    kw.setdefault("expected_h1", views[view].get("expected_h1"))
    kw.setdefault("role", "anon" if views[view].get("auth") == "anon" else role)
    visits.append(Visit(view=view, path=path, **kw))

  for view, cfg in views.items():
    if cfg.get("staff_only") and not staff:
      not_applicable[view] = STAFF_VIEW_REASON
    elif (
      view in KEY_MINTING_VIEWS
      and role not in KEY_IDENTITY_ROLES
      and not allow_writes
    ):
      not_applicable[view] = MINT_KEY_REASON
    elif view not in ("jobList", "jobDetail", "typeDetail", "hostDetail"):
      allowed = (
        {"/api/test-login/": (403, 404)} if view == "pageTestLogin" else {}
      )
      add(
        view, cfg["example"], allowed=allowed, api_path=VIEW_API_PATHS.get(view)
      )
  days = list(samples.days if samples else [])[: DEEP_MAX_DAYS if deep else 1]
  if deep and samples:
    days += list(samples.random_days[:1])
  for day in days:
    add("jobList", f"/machine/date/{day}/", api_path=r"/api/jobs/")
  if deep and samples and jobs:
    first = jobs[0]
    for segment, value in (
      ("username", first.user),
      ("account", first.account),
      ("queue", first.queue),
      ("host", first.hosts[0] if first.hosts else ""),
      ("year", samples.year or ""),
    ):
      if value:
        add("jobList", f"/machine/{segment}/{value}/", api_path=r"/api/jobs/")
  for job in jobs:
    jid_re = re.escape(job.jid)
    add(
      "jobDetail",
      f"/machine/job/{job.jid}/",
      api_path=rf"/api/jobs/{jid_re}/",
      facts={"jid": job.jid},
    )
  for job in typed:
    type_name = job.schema_types[0]
    add(
      "typeDetail",
      f"/machine/job/{job.jid}/{type_name}/",
      expected_h1=f"Job {job.jid} / Type {type_name}",
      api_path=rf"/api/jobs/{re.escape(job.jid)}/{re.escape(type_name)}/",
      facts={"jid": job.jid, "type": type_name},
    )
  if jobs and jobs[0].hosts:
    host = jobs[0].hosts[0]
    suffix = views["hostDetail"].get("expected_h1_suffix") or ""
    add(
      "hostDetail",
      f"/machine/host/{host}/plot/",
      expected_h1=f"{host}{suffix}",
      api_path=r"/api/host_plot/",
      facts={"host": host},
    )
  planned = {v.view for v in visits}
  missing = sorted(
    v
    for v in ("jobList", "jobDetail", "typeDetail", "hostDetail")
    if v not in planned
  )
  return visits, not_applicable, missing


def _norm(text: str | None) -> str:
  """Collapse whitespace for text comparisons.

  Args:
    text (str | None): Text to normalise.

  Returns:
    str: Single-spaced, stripped text.

  Examples:
    >>> _norm("  Job  1\\n/ Type cpu ")
    'Job 1 / Type cpu'
  """
  return " ".join((text or "").split())


def h1_problem(
  h1s: Iterable[str],
  *,
  expected: str | None,
  expect: str,
  page_map: Mapping[str, Any],
) -> str | None:
  """Judge a page's h1 elements.

  Args:
    h1s (Iterable[str]): h1 texts on the page.
    expected (str | None): Exact h1 expected, None when free.
    expect (str): View ``expect`` (``render``, ``page_not_found`` or
      ``disabled_in_production``).
    page_map (Mapping[str, Any]): Page map (``error_h1``,
      ``not_found_h1``).

  Returns:
    str | None: Problem description, None when the h1 is right.

  Examples:
    >>> pm = {"error_h1": ["Page error"], "not_found_h1": "Page not found"}
    >>> h1_problem(["Page error"], expected=None, expect="render", page_map=pm)
    "error boundary h1 'Page error'"
    >>> h1_problem(
    ...   ["Page not found"], expected=None, expect="render", page_map=pm
    ... )
    "h1 'Page not found' on a routed view"
    >>> h1_problem(
    ...   ["Dashboard"], expected="Dashboard", expect="render", page_map=pm
    ... ) is None
    True
  """
  texts = [_norm(t) for t in h1s]
  not_found = _norm(page_map.get("not_found_h1"))
  for text in texts:
    if text in {_norm(e) for e in page_map.get("error_h1", [])}:
      return f"error boundary h1 {text!r}"
  if expect == "page_not_found":
    return None if not_found in texts else f"expected h1 {not_found!r}"
  if not_found in texts:
    return f"h1 {not_found!r} on a routed view"
  if expected is not None and _norm(expected) not in texts:
    return f"h1 {texts} is not {expected!r}"
  return None


def mismatch(field_name: str, page: Any, api: Any) -> dict:
  """Describe one rendered-vs-API difference.

  Args:
    field_name (str): Compared fact.
    page (Any): Value on the page.
    api (Any): Value in the API response.

  Returns:
    dict: ``{"field", "page", "api"}``.

  Examples:
    >>> mismatch("nj", 3, 4)
    {'field': 'nj', 'page': 3, 'api': 4}
  """
  return {"field": field_name, "page": page, "api": api}


def compare_job_list(
  rendered: Mapping[str, Any] | None, api: Mapping[str, Any]
) -> list[dict]:
  """Compare the rendered job list with its ``/api/jobs/`` response.

  Args:
    rendered (Mapping[str, Any] | None): ``JOB_LIST_JS`` result; None when
      the list never rendered.
    api (Mapping[str, Any]): API JSON (``qname``, ``nj``, ``job_list``).

  Returns:
    list[dict]: Mismatches (h1 vs ``qname``, ``nj``, row count, first-row
    jid, empty state); empty when the page agrees.

  Examples:
    >>> api = {"qname": "Q", "nj": 2, "job_list": [{"jid": "7"}, {"jid": "8"}]}
    >>> compare_job_list(
    ...   {"h1s": ["Q"], "nj": 2, "rows": 2, "firstJid": "7", "empty": False},
    ...   api,
    ... )
    []
    >>> [
    ...   m["field"]
    ...   for m in compare_job_list(
    ...     {"h1s": ["Q"], "nj": 3, "rows": 1, "firstJid": "8", "empty": False},
    ...     api,
    ...   )
    ... ]
    ['nj', 'rows', 'first_jid']
  """
  rows = list(api.get("job_list") or [])
  if rendered is None:
    return [
      mismatch("rendered", None, {"nj": api.get("nj"), "rows": len(rows)})
    ]
  out: list[dict] = []
  qname = api.get("qname")
  h1s = [_norm(t) for t in rendered.get("h1s") or []]
  if qname and _norm(str(qname)) not in h1s:
    out.append(mismatch("h1", h1s, qname))
  if rendered.get("nj") != api.get("nj"):
    out.append(mismatch("nj", rendered.get("nj"), api.get("nj")))
  if rendered.get("rows") != len(rows):
    out.append(mismatch("rows", rendered.get("rows"), len(rows)))
  first = str(rows[0].get("jid")) if rows else None
  if rows and rendered.get("firstJid") != first:
    out.append(mismatch("first_jid", rendered.get("firstJid"), first))
  if bool(rendered.get("empty")) != (not rows):
    out.append(mismatch("empty", bool(rendered.get("empty")), not rows))
  return out


def compare_hosts(
  rendered: list[str] | None, api_hosts: list[Any]
) -> list[dict]:
  """Compare the Hosts table with the API ``host_list``.

  Args:
    rendered (list[str] | None): Host cells; None when no table rendered.
    api_hosts (list[Any]): ``host_list`` from ``/api/jobs/<jid>/``.

  Returns:
    list[dict]: One ``hosts`` mismatch, or empty when equal (no table is
    right for an empty ``host_list``).

  Examples:
    >>> compare_hosts(["c1", "c2"], ["c1", "c2"])
    []
    >>> compare_hosts(None, [])
    []
    >>> compare_hosts(["c1"], ["c1", "c2"])[0]["field"]
    'hosts'
  """
  want = [str(h) for h in api_hosts or []]
  got = list(rendered or [])
  return [] if got == want else [mismatch("hosts", got, want)]


def compare_plot(
  api: Mapping[str, Any],
  item_key: str,
  reason_key: str,
  plot_state: str,
  main_text: str,
) -> list[dict]:
  """Compare plot availability on the page with the API's verdict.

  The page shows only a generic placeholder for an unavailable plot, so
  the comparison is availability, not the reason text.

  Args:
    api (Mapping[str, Any]): API JSON.
    item_key (str): Plot payload key (``tplot_item``, ``plot_item``).
    reason_key (str): Reason key (``tplot_unavailable_reason``, ...).
    plot_state (str): ``browser.combine_plot_states`` result.
    main_text (str): ``main`` text (used when H7 plot states are absent).

  Returns:
    list[dict]: One ``plot_available`` mismatch, or empty.

  Examples:
    >>> compare_plot(
    ...   {"plot_item": None, "plot_unavailable_reason": "no data"},
    ...   "plot_item",
    ...   "plot_unavailable_reason",
    ...   "unavailable",
    ...   "",
    ... )
    []
    >>> compare_plot(
    ...   {"plot_item": {"doc": 1}},
    ...   "plot_item",
    ...   "plot_unavailable_reason",
    ...   "none",
    ...   PLOT_UNAVAILABLE_TEXT,
    ... )[0]["field"]
    'plot_available'
  """
  api_available = bool(api.get(item_key)) and not api.get(reason_key)
  if plot_state == "none":
    page_available = PLOT_UNAVAILABLE_TEXT not in main_text
  else:
    page_available = plot_state == "rendered"
  if page_available == api_available:
    return []
  return [
    mismatch(
      "plot_available",
      page_available,
      {"available": api_available, "reason": api.get(reason_key)},
    )
  ]


def pub_period_keys(bundle: Mapping[str, Any], grouping: str) -> list[str]:
  """Return the pub dashboard period keys the page lists for a grouping.

  Mirrors ``periodKeysForGrouping`` in ``PageClusterDashboard.tsx``.

  Args:
    bundle (Mapping[str, Any]): ``/api/pub/cluster-dashboard/`` JSON.
    grouping (str): ``yearly`` or ``monthly``.

  Returns:
    list[str]: Period keys, newest first.

  Examples:
    >>> pub_period_keys(
    ...   {
    ...     "sections": {
    ...       "expansion_factor": {
    ...         "yearly_weekly_histograms": {"2025": {}, "2026": {}}
    ...       }
    ...     }
    ...   },
    ...   "yearly",
    ... )
    ['2026', '2025']
  """
  sections = bundle.get("sections") if isinstance(bundle, Mapping) else None
  section = (sections or {}).get("expansion_factor") or {}
  explicit = section.get(f"{grouping}_period_keys")
  if isinstance(explicit, list) and explicit:
    keys = [k for k in explicit if isinstance(k, str)]
  else:
    table = (
      "yearly_weekly_histograms"
      if grouping == "yearly"
      else ("monthly_daily_histograms")
    )
    keys = list((section.get(table) or {}).keys())
  return sorted(keys, reverse=True)


def compare_pub_grouping(
  grouping: str, keys: list[str], container_text: str | None
) -> list[dict]:
  """Compare one pub grouping's rendered list with the API's period keys.

  Args:
    grouping (str): ``yearly`` or ``monthly``.
    keys (list[str]): ``pub_period_keys`` result.
    container_text (str | None): Text of ``#pub-dashboard-<grouping>``;
      None when the container is missing.

  Returns:
    list[dict]: Mismatch on presence of data, or empty.

  Examples:
    >>> compare_pub_grouping("monthly", [], PUB_EMPTY_TEXT)
    []
    >>> compare_pub_grouping("yearly", ["2026"], PUB_EMPTY_TEXT)[0]["field"]
    'yearly'
  """
  if container_text is None:
    return [mismatch(grouping, None, keys[:3])]
  page_has_data = PUB_EMPTY_TEXT not in container_text
  if page_has_data == bool(keys):
    return []
  return [mismatch(grouping, page_has_data, keys[:3])]


def test_login_disabled(main_text: str, api_status: int | None) -> bool:
  """Say whether PageTestLogin shows the production-disabled state.

  Args:
    main_text (str): Page text.
    api_status (int | None): Status of ``/api/test-login/user/``.

  Returns:
    bool: True when the API refused (403/404) or the disabled banner shows.

  Examples:
    >>> test_login_disabled("", 404)
    True
    >>> test_login_disabled("Create test user", 200)
    False
  """
  return api_status in (403, 404) or TEST_LOGIN_DISABLED_TEXT in main_text


def login_redirect_ok(path: str, search: str, original: str) -> bool:
  """Say whether an anonymous visit ended on ``/login_prompt`` for it.

  Args:
    path (str): Final ``location.pathname``.
    search (str): Final ``location.search``.
    original (str): Path first requested.

  Returns:
    bool: True on ``/login_prompt`` with ``next`` naming the original
    path (or no ``next`` at all).

  Examples:
    >>> login_redirect_ok(
    ...   "/login_prompt", "?next=%2Fmachine%2Fjobs%2F", "/machine/jobs/"
    ... )
    True
    >>> login_redirect_ok("/machine/", "", "/machine/")
    False
  """
  from urllib.parse import parse_qs

  if path.rstrip("/") != "/login_prompt":
    return False
  nxt = parse_qs(search.lstrip("?")).get("next")
  return not nxt or nxt[0].startswith(original.rstrip("/"))


def denied_visible(
  observed: Mapping[str, Any],
  api_statuses: list[int],
  *,
  client_gated: bool = False,
) -> bool:
  """Say whether a non-staff visit to a staff page shows a denied state.

  Args:
    observed (Mapping[str, Any]): ``PageRecorder.observe`` result.
    api_statuses (list[int]): Statuses of the page's ``/api/`` responses
      (for a client-gated page, only those of its own API path).
    client_gated (bool): The page refuses non-staff in the client and
      may send no request; then no 2xx answer counts as refused.

  Returns:
    bool: True when the API refused (403, or no 2xx on a client-gated
    page) and the page shows it (H7 ``error`` state or a visible alert).

  Examples:
    >>> denied_visible({"pageStates": ["error"], "alerts": []}, [200, 403])
    True
    >>> denied_visible({"pageStates": ["ready"], "alerts": []}, [200])
    False
    >>> err = {"pageStates": ["error"], "alerts": []}
    >>> denied_visible(err, [], client_gated=True)
    True
    >>> denied_visible(err, [200], client_gated=True)
    False
  """
  refused = 403 in api_statuses or (
    client_gated and not any(200 <= s < 300 for s in api_statuses)
  )
  shown = "error" in (observed.get("pageStates") or []) or bool(
    observed.get("alerts")
  )
  return refused and shown


def vital_class(metric: str, value: float | None) -> str:
  """Classify one web vital against ``WEB_VITAL_THRESHOLDS``.

  Args:
    metric (str): ``lcp_ms``, ``cls`` or ``long_task_ms``.
    value (float | None): Measured value; None when not measured.

  Returns:
    str: ``good``, ``needs-improvement``, ``poor`` or ``unknown``.

  Examples:
    >>> vital_class("lcp_ms", 1200), vital_class("cls", 0.2)
    ('good', 'needs-improvement')
    >>> vital_class("long_task_ms", 900), vital_class("lcp_ms", None)
    ('poor', 'unknown')
  """
  if value is None:
    return "unknown"
  good, ni = WEB_VITAL_THRESHOLDS[metric]
  if value <= good:
    return "good"
  return "needs-improvement" if value <= ni else "poor"


def vitals_from_record(record: Mapping[str, Any]) -> dict[str, float | None]:
  """Pick the web vitals out of the init-script record.

  Args:
    record (Mapping[str, Any]): ``PageRecorder.collect`` result.

  Returns:
    dict[str, float | None]: ``lcp_ms``, ``cls``, ``long_task_ms`` and
    ``long_tasks``.

  Examples:
    >>> vitals_from_record(
    ...   {"lcp": 812.4, "cls": 0.01, "longTaskMs": 0, "longTasks": 0}
    ... )["lcp_ms"]
    812.4
  """
  lcp = record.get("lcp")
  return {
    "lcp_ms": round(float(lcp), 1) if lcp is not None else None,
    "cls": round(float(record.get("cls") or 0.0), 4),
    "long_task_ms": round(float(record.get("longTaskMs") or 0.0), 1),
    "long_tasks": float(record.get("longTasks") or 0),
  }


def vitals_finding(
  vitals: Mapping[str, float | None], *, record_only_on: bool
) -> tuple[str, list[str], dict[str, str]] | None:
  """Turn web vitals into a severity when any is not ``good``.

  Args:
    vitals (Mapping[str, float | None]): ``vitals_from_record`` result.
    record_only_on (bool): ``budgets.json`` ``record_only``.

  Returns:
    tuple[str, list[str], dict[str, str]] | None: ``(severity, tags,
    classes)`` (``poor`` -> fail, ``needs-improvement`` -> warn, then
    record-only downgrade), or None when all are good or unknown.

  Examples:
    >>> vitals_finding(
    ...   {"lcp_ms": 5000.0, "cls": 0.0, "long_task_ms": 0.0},
    ...   record_only_on=True,
    ... )[:2]
    ('info', ['record-only'])
    >>> vitals_finding(
    ...   {"lcp_ms": 100.0, "cls": 0.0, "long_task_ms": 0.0},
    ...   record_only_on=False,
    ... ) is None
    True
  """
  classes = {m: vital_class(m, vitals.get(m)) for m in WEB_VITAL_THRESHOLDS}
  worst = (
    "fail"
    if "poor" in classes.values()
    else "warn"
    if "needs-improvement" in classes.values()
    else None
  )
  if worst is None:
    return None
  severity, tags = record_only(worst, record_only_on)
  return severity, list(tags), classes


def suspect_files_for(
  page_map: Mapping[str, Any], view: str, *, api: bool = False
) -> list[str]:
  """Return the checkout files to suspect for a defect on a view.

  Args:
    page_map (Mapping[str, Any]): Page map with per-view ``suspect_files``.
    view (str): View name.
    api (bool): Put the API module first (a sub-request failed).

  Returns:
    list[str]: Unique paths, page_map order (API module first when
    ``api``).

  Examples:
    >>> from site_smoke.config import load_page_map
    >>> suspect_files_for(load_page_map(), "jobDetail", api=True)[0]
    'hpcperfstats/site/lib/machine/api.py'
  """
  files = list(page_map["views"].get(view, {}).get("suspect_files") or [])
  if api:
    files = ["hpcperfstats/site/lib/machine/api.py", *files]
  return list(dict.fromkeys(files))


def record_findings(
  records: Mapping[str, Any],
  origin_host: str,
  allowed: Mapping[str, Iterable[int]],
) -> list[tuple[str, str, str, Any]]:
  """Turn a page's recorded runtime events into problems.

  Args:
    records (Mapping[str, Any]): ``requests``, ``console_errors``,
      ``refused``, ``page_errors`` and ``csp`` (init-script violations).
    origin_host (str): Site hostname.
    allowed (Mapping[str, Iterable[int]]): Expected sub-request statuses.

  Returns:
    list[tuple[str, str, str, Any]]: ``(finding id, severity, message,
    evidence)`` per problem class. Unexpected sub-request failures fail
    when any is a 5xx or a network failure and warn when all are 4xx.

  Examples:
    >>> record_findings(
    ...   {
    ...     "requests": [],
    ...     "console_errors": [],
    ...     "refused": ["Refused to execute inline script"],
    ...     "page_errors": [],
    ...     "csp": [],
    ...   },
    ...   "h",
    ...   {},
    ... )[0][:2]
    ('BROWSER-CSP-VIOLATION', 'fail')
  """
  out: list[tuple[str, str, str, Any]] = []
  violations = list(records.get("csp") or [])
  refused = list(records.get("refused") or [])
  enforced = [v for v in violations if v.get("disposition") != "report"]
  if enforced or refused:
    out.append(
      (
        "BROWSER-CSP-VIOLATION",
        "fail",
        f"{len(enforced)} CSP violation event(s), {len(refused)} refused line(s)",
        {"violations": enforced[:10], "refused": refused[:10]},
      )
    )
  elif violations:
    out.append(
      (
        "BROWSER-CSP-REPORT-ONLY",
        "warn",
        f"{len(violations)} report-only CSP violation(s)",
        violations[:10],
      )
    )
  problems = smoke_browser.subrequest_problems(
    records.get("requests") or [], origin_host, allowed
  )
  third = [p for p in problems if p["problem"] == "third-party"]
  broken = [p for p in problems if p["problem"] != "third-party"]
  if third:
    out.append(
      (
        "BROWSER-THIRD-PARTY",
        "fail",
        f"{len(third)} request(s) left the site (no CDN in production)",
        [p["url"] for p in third[:10]],
      )
    )
  if broken:
    sample = ", ".join(
      f"{p['status'] or p['failure']} {p['url']}" for p in broken[:3]
    )
    only_4xx = all(p["problem"] == "http-4xx" for p in broken)
    out.append(
      (
        "BROWSER-SUBREQUEST",
        "warn" if only_4xx else "fail",
        f"{len(broken)} failed sub-request(s): {sample}",
        broken[:20],
      )
    )
  if records.get("page_errors"):
    out.append(
      (
        "BROWSER-PAGE-ERROR",
        "fail",
        f"{len(records['page_errors'])} uncaught page exception(s)",
        list(records["page_errors"])[:10],
      )
    )
  if records.get("console_errors"):
    out.append(
      (
        "BROWSER-CONSOLE-ERROR",
        "warn",
        f"{len(records['console_errors'])} console error(s) outside the "
        "allow-list",
        list(records["console_errors"])[:10],
      )
    )
  return out


def first_request_id(evidence: Any) -> str | None:
  """Return the first ``X-Request-ID`` among recorded sub-requests.

  Args:
    evidence (Any): ``record_findings`` evidence: a list of request dicts
      for sub-request problems, anything else otherwise.

  Returns:
    str | None: The first non-empty ``request_id``, else None.

  Examples:
    >>> first_request_id([{"request_id": None}, {"request_id": "ab12"}])
    'ab12'
    >>> first_request_id(["Refused to ..."]) is None
    True
  """
  if not isinstance(evidence, list):
    return None
  return next(
    (
      r["request_id"]
      for r in evidence
      if isinstance(r, dict) and r.get("request_id")
    ),
    None,
  )


class VisitRun:
  """Collects the findings of one rendered page.

  Attributes:
    ctx (RunContext): Run context.
    rec (PageRecorder): Open page.
    visit (Visit): What was rendered.
    findings (list[Finding]): Findings so far.
  """

  def __init__(self, ctx: RunContext, rec: PageRecorder, visit: Visit) -> None:
    """Start an empty finding list for a visit.

    Args:
      ctx (RunContext): Run context.
      rec (PageRecorder): Open page.
      visit (Visit): Visit being run.

    Returns:
      None

    Examples:
      >>> VisitRun(ctx, rec, visit)  # doctest: +SKIP
    """
    self.ctx = ctx
    self.rec = rec
    self.visit = visit
    self.findings: list[Finding] = []

  def add(
    self,
    finding_id: str,
    severity: str,
    message: str,
    *,
    layer: str = "browser",
    api: bool = False,
    **kw: Any,
  ) -> Finding:
    """Record a finding for this visit with url, role, files and window.

    Args:
      finding_id (str): Finding id.
      severity (str): Severity.
      message (str): Message.
      layer (str): Finding layer.
      api (bool): Suspect the API module first.
      **kw (Any): Extra ``Finding`` fields (``expected``, ``actual``,
        ``truth``, ``fault_layer``, ``request_id``, ``timing_ms``,
        ``tags``, ``why_live``).

    Returns:
      Finding: The appended finding.

    Examples:
      >>> run.add("BROWSER-H1", "fail", "wrong h1")  # doctest: +SKIP
    """
    kw.setdefault("why_live", "browser-runtime")
    finding = Finding(
      id=finding_id,
      severity=severity,
      layer=layer,
      message=f"{self.visit.view}: {message}",
      url=self.rec.session.url_for(self.visit.path),
      role=self.visit.role,
      suspect_files=suspect_files_for(
        self.ctx.page_map, self.visit.view, api=api
      ),
      covers=[self.visit.view],
      **kw,
    )
    if severity in ("fail", "warn"):
      finding.log_window = log_window_around(
        self.rec.started_at, datetime.now(UTC)
      )
    self.findings.append(finding)
    return finding

  def compare(self, mismatches: list[dict], api_url: str | None) -> None:
    """Record a rendered-vs-API mismatch finding (``fault_layer=frontend``).

    Args:
      mismatches (list[dict]): ``mismatch`` dicts; nothing recorded when
        empty.
      api_url (str | None): API response the page rendered.

    Returns:
      None

    Examples:
      >>> run.compare([], None)  # doctest: +SKIP
    """
    if not mismatches:
      return
    self.add(
      "BROWSER-RENDERED-API",
      "fail",
      "page differs from the API response it rendered: "
      + ", ".join(m["field"] for m in mismatches),
      layer="data",
      why_live="cross-layer",
      expected={m["field"]: m["api"] for m in mismatches},
      actual={m["field"]: m["page"] for m in mismatches},
      truth={"api": api_url, "page": mismatches},
      fault_layer="frontend",
    )

  def finish(self) -> None:
    """Attach a failure screenshot to every fail/warn finding of the visit.

    Returns:
      None

    Examples:
      >>> run.finish()  # doctest: +SKIP
    """
    bad = [f for f in self.findings if f.severity in ("fail", "warn")]
    if not bad:
      return
    shot = self.rec.screenshot(
      self.visit.role, self.visit.view, "failure", str(len(self.rec.artifacts))
    )
    for finding in bad:
      if shot and shot not in finding.artifacts:
        finding.artifacts.append(shot)


def _api(rec: PageRecorder, visit: Visit, *, first: bool = False) -> tuple:
  """Return ``(url, status, json)`` of the API response a visit renders.

  Args:
    rec (PageRecorder): Open page.
    visit (Visit): Visit with ``api_path``.
    first (bool): Take the first matching response instead of the last.

  Returns:
    tuple: ``(url, status, json)`` or ``(None, None, None)``.

  Examples:
    >>> _api(rec, visit)  # doctest: +SKIP
  """
  if not visit.api_path:
    return None, None, None
  return rec.api_json(visit.api_path, first=first) or (None, None, None)


def _job_list(run: VisitRun) -> None:
  """Compare the rendered job list with ``/api/jobs/``.

  Args:
    run (VisitRun): Visit in progress.

  Returns:
    None

  Examples:
    >>> _job_list(run)  # doctest: +SKIP
  """
  rendered = smoke_browser.wait_js(
    run.rec.page, JOB_LIST_JS, None, smoke_browser.SETTLE_TIMEOUT_MS
  )
  url, status, body = _api(run.rec, run.visit)
  if status == 200 and isinstance(body, dict):
    run.compare(compare_job_list(rendered, body), url)


def _plot_state(run: VisitRun, where: str, skip: Iterable[str] = ()) -> str:
  """Settle the page and report plot errors or plots still loading.

  Args:
    run (VisitRun): Visit in progress.
    where (str): Label for messages (view or tab).
    skip (Iterable[str]): ``data-testid`` of sections already reported as
      stuck; what loads inside them is not a plot timeout.

  Returns:
    str: Combined plot state after settling.

  Examples:
    >>> _plot_state(run, "typeDetail")  # doctest: +SKIP
    'rendered'
  """
  skip = list(skip)
  settled = run.rec.settle(skip=skip)
  observed = run.rec.observe()
  state = smoke_browser.combine_plot_states(observed.get("plotStates") or [])
  if state == "error":
    run.add("BROWSER-PLOT-ERROR", "fail", f"{where}: a plot reported error")
  elif not settled or (state == "loading" and not skip):
    run.add("BROWSER-PLOT-TIMEOUT", "warn", f"{where}: plot still loading")
  if "error" in (observed.get("pageStates") or []):
    run.add("BROWSER-PAGE-STATE", "fail", f"{where}: data-page-state=error")
  return state


def _job_detail(run: VisitRun) -> None:
  """Click every Job Detail tab; compare the Hosts table with the API.

  Args:
    run (VisitRun): Visit in progress.

  Returns:
    None

  Examples:
    >>> _job_detail(run)  # doctest: +SKIP
  """
  url, status, body = _api(run.rec, run.visit)
  tabs: list[str] = []
  for name, settled in smoke_browser.iter_tabs(run.rec):
    tabs.append(name)
    if not settled:
      run.add("BROWSER-TAB", "warn", f"tab {name!r} still loading")
    _plot_state(run, f"tab {name!r}")
    if "host" in name.lower() and status == 200 and isinstance(body, dict):
      hosts = run.rec.page.evaluate(HOSTS_JS)
      run.compare(compare_hosts(hosts, body.get("host_list") or []), url)
  if not tabs:
    run.add("BROWSER-TAB", "fail", "no tabs found in main")


def _plot_view(item_key: str, reason_key: str) -> Any:
  """Build the handler comparing a single-plot view with its API.

  Args:
    item_key (str): Plot payload key.
    reason_key (str): Unavailable-reason key.

  Returns:
    Callable[[VisitRun], None]: Handler for ``VIEW_HANDLERS``.

  Examples:
    >>> callable(_plot_view("plot_item", "plot_unavailable_reason"))
    True
  """

  def handle(run: VisitRun) -> None:
    """Settle plots and compare availability with the API response.

    Args:
      run (VisitRun): Visit in progress.

    Returns:
      None

    Examples:
      >>> handle(run)  # doctest: +SKIP
    """
    state = _plot_state(run, run.visit.view)
    url, status, body = _api(run.rec, run.visit)
    if status == 200 and isinstance(body, dict):
      text = run.rec.observe().get("mainText") or ""
      run.compare(compare_plot(body, item_key, reason_key, state, text), url)

  return handle


def admin_section_problems(
  states: Mapping[str, smoke_browser.SectionSettle],
) -> list[tuple[str, str, str]]:
  """Judge the Admin Monitor sections after they were expanded.

  Args:
    states (Mapping[str, smoke_browser.SectionSettle]): Section
      ``data-testid`` to its settle outcome.

  Returns:
    list[tuple[str, str, str]]: ``(finding id, severity, message)``:
    ``H8-ABSENT`` (info) when only the data-quality section is missing,
    ``BROWSER-ADMIN-SECTIONS`` fail for any other missing section, warn for
    a section in ``error`` or still ``loading`` / ``collapsed`` past its
    wait.

  Examples:
    >>> done = smoke_browser.SectionSettle("ready", 900, 30_000)
    >>> ok = {f"admin-monitor-{s}-section": done for s in ADMIN_SECTIONS}
    >>> admin_section_problems(ok)
    []
    >>> del ok["admin-monitor-data-quality-section"]
    >>> admin_section_problems(ok)[0][:2]
    ('H8-ABSENT', 'info')
  """
  out: list[tuple[str, str, str]] = []
  missing = [
    s for s in ADMIN_SECTIONS if f"admin-monitor-{s}-section" not in states
  ]
  if ADMIN_H8_SECTION in missing:
    missing.remove(ADMIN_H8_SECTION)
    out.append(("H8-ABSENT", "info", "no data-quality section"))
  return out + section_state_problems("BROWSER-ADMIN-SECTIONS", missing, states)


def section_state_problems(
  fid: str,
  missing: list[str],
  states: Mapping[str, smoke_browser.SectionSettle],
) -> list[tuple[str, str, str]]:
  """Judge expanded ``data-section-state`` sections.

  Args:
    fid (str): Finding id for every problem.
    missing (list[str]): Expected sections the page did not render.
    states (Mapping[str, smoke_browser.SectionSettle]): Section
      ``data-testid`` to its settle outcome.

  Returns:
    list[tuple[str, str, str]]: ``(fid, severity, message)``: fail when
    sections are missing, warn for a section in ``error`` or still
    ``loading`` / ``collapsed`` when its wait ran out; each warn names the
    section's elapsed time and bound.

  Examples:
    >>> err = smoke_browser.SectionSettle("error", 1200, 30_000)
    >>> section_state_problems("X", [], {"a-section": err})
    [('X', 'warn', 'a-section shows an error after 1200 ms')]
  """
  out: list[tuple[str, str, str]] = []
  if missing:
    out.append((fid, "fail", f"sections missing: {missing}"))
  for testid, done in sorted(states.items()):
    if done.state == "error":
      out.append(
        (fid, "warn", f"{testid} shows an error after {done.elapsed_ms} ms")
      )
    elif done.state != "ready":
      out.append(
        (
          fid,
          "warn",
          f"{testid} still {done.state} after {done.elapsed_ms} ms"
          f" (bound {done.bound_ms} ms)",
        )
      )
  return out


def section_detail(
  states: Mapping[str, smoke_browser.SectionSettle],
) -> dict[str, dict[str, Any]]:
  """Return each section's state, settle time and bound for a finding.

  Args:
    states (Mapping[str, smoke_browser.SectionSettle]): Section
      ``data-testid`` to its settle outcome.

  Returns:
    dict[str, dict[str, Any]]: ``{testid: {"state", "settle_ms",
    "bound_ms"}}``.

  Examples:
    >>> done = smoke_browser.SectionSettle("ready", 900, 30_000)
    >>> section_detail({"a-section": done})
    {'a-section': {'state': 'ready', 'settle_ms': 900, 'bound_ms': 30000}}
  """
  return {
    testid: {
      "state": done.state,
      "settle_ms": done.elapsed_ms,
      "bound_ms": done.bound_ms,
    }
    for testid, done in states.items()
  }


def admin_scan_incomplete_problems(
  responses: Iterable[Any],
) -> list[tuple[str, str, str]]:
  """Find Admin Monitor section answers that report a partial scan.

  Args:
    responses (Iterable[Any]): Recorded ``/api/`` responses (``url`` and
      ``json()``), as ``PageRecorder.api_responses`` holds them.

  Returns:
    list[tuple[str, str, str]]: One ``BROWSER-ADMIN-SCAN-INCOMPLETE`` warn
    per section whose body has ``<section>.scan_incomplete`` true, naming
    the section and its note.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> body = {"telemetry_health": {"scan_incomplete": True}}
    >>> admin_scan_incomplete_problems(
    ...   [NS(url="/api/admin_monitor/?section=telemetry_health",
    ...       json=lambda: body)]
    ... )[0][:2]
    ('BROWSER-ADMIN-SCAN-INCOMPLETE', 'warn')
  """
  out: list[tuple[str, str, str]] = []
  for resp in responses:
    parts = urlsplit(resp.url)
    sections = parse_qs(parts.query).get("section")
    if parts.path != f"/{ADMIN_ROUTE}" or not sections:
      continue
    try:
      data = (resp.json() or {}).get(sections[0])
    except Exception:  # body gone or not JSON; the section check reports it
      continue
    if isinstance(data, dict) and data.get("scan_incomplete"):
      note = data.get("scan_incomplete_note") or "no note"
      out.append(
        (
          "BROWSER-ADMIN-SCAN-INCOMPLETE",
          "warn",
          f"section={sections[0]} answered with a partial scan: {note}",
        )
      )
  return out


def _admin_monitor(run: VisitRun) -> None:
  """Expand every Admin Monitor section and judge each section's state.

  Every section is opened at once and waited on up to its own
  ``ADMIN_SECTION_WAIT_MS`` bound. A section still pending after its wait
  is reported once, by ``BROWSER-ADMIN-SECTIONS``, and left out of the plot
  settle. Each settled section's time is graded against its
  ``api/admin_monitor/?section=<name>`` route budget, and a section whose
  answer reports a partial scan (``scan_incomplete``) warns
  ``BROWSER-ADMIN-SCAN-INCOMPLETE``.

  Args:
    run (VisitRun): Visit in progress.

  Returns:
    None

  Examples:
    >>> _admin_monitor(run)  # doctest: +SKIP
  """
  states = smoke_browser.expand_sections(
    run.rec,
    {
      f"admin-monitor-{s}-section": ms
      for s, ms in ADMIN_SECTION_WAIT_MS.items()
    },
  )
  stuck = [t for t, done in states.items() if done.state not in SETTLED]
  _plot_state(run, "sections", skip=stuck)
  detail = section_detail(states)
  for fid, severity, message in admin_section_problems(
    states
  ) + admin_scan_incomplete_problems(run.rec.api_responses):
    run.add(fid, severity, message, actual=detail)
  run.add(
    "BROWSER-ADMIN-SECTIONS",
    "info",
    f"{len(states)} section(s) expanded",
    actual=detail,
  )
  for section, api in ADMIN_SECTION_API.items():
    done = states.get(f"admin-monitor-{section}-section")
    if done is None or done.state not in SETTLED:
      continue
    budget = budget_finding(
      run.ctx.budgets,
      "routes",
      admin_section_route(api),
      done.elapsed_ms,
      url=run.rec.session.url_for(run.visit.path),
      role=run.visit.role,
    )
    if budget is not None:
      run.findings.append(budget)


def compare_job_monitor(
  rendered: Mapping[str, Any] | None, api: Mapping[str, Any]
) -> list[dict]:
  """Compare the Job Monitor table with ``/api/job_monitor/`` ``results``.

  Args:
    rendered (Mapping[str, Any] | None): ``JOB_MONITOR_JS`` result.
    api (Mapping[str, Any]): API JSON.

  Returns:
    list[dict]: Row-count or empty-state mismatches.

  Examples:
    >>> compare_job_monitor({"rows": 2, "empty": False}, {"results": [{}, {}]})
    []
    >>> compare_job_monitor({"rows": 0, "empty": True}, {"results": [{}]})[0][
    ...   "field"
    ... ]
    'rows'
  """
  results = list(api.get("results") or [])
  if rendered is None:
    return [mismatch("rendered", None, {"rows": len(results)})]
  out: list[dict] = []
  if rendered.get("rows") != len(results):
    out.append(mismatch("rows", rendered.get("rows"), len(results)))
  if bool(rendered.get("empty")) != (not results):
    out.append(mismatch("empty", bool(rendered.get("empty")), not results))
  return out


def _job_monitor(run: VisitRun) -> None:
  """Compare the Job Monitor rows with ``/api/job_monitor/``.

  Args:
    run (VisitRun): Visit in progress.

  Returns:
    None

  Examples:
    >>> _job_monitor(run)  # doctest: +SKIP
  """
  rendered = smoke_browser.wait_js(
    run.rec.page, JOB_MONITOR_JS, None, smoke_browser.SETTLE_TIMEOUT_MS
  )
  url, status, body = _api(run.rec, run.visit)
  if status == 200 and isinstance(body, dict):
    run.compare(compare_job_monitor(rendered, body), url)


def compare_power_efficiency(
  rendered: Mapping[str, Any] | None, api: Mapping[str, Any]
) -> list[dict]:
  """Compare the summary cards with ``/api/power_efficiency/`` summary.

  Args:
    rendered (Mapping[str, Any] | None): ``POWER_EFFICIENCY_JS`` result.
    api (Mapping[str, Any]): Summary section JSON (``totals``).

  Returns:
    list[dict]: Card-count or ``Jobs`` mismatches.

  Examples:
    >>> compare_power_efficiency(
    ...   {"cards": 9, "jobs": "1,204"}, {"totals": {"jobs": 1204}}
    ... )
    []
    >>> compare_power_efficiency(
    ...   {"cards": 9, "jobs": "12"}, {"totals": {"jobs": 1204}}
    ... )[0]["field"]
    'jobs'
  """
  jobs = (api.get("totals") or {}).get("jobs")
  if rendered is None:
    return [mismatch("rendered", None, {"jobs": jobs})]
  out: list[dict] = []
  if rendered.get("cards") != POWER_EFFICIENCY_CARDS:
    out.append(mismatch("cards", rendered.get("cards"), POWER_EFFICIENCY_CARDS))
  digits = re.sub(r"\D", "", str(rendered.get("jobs") or ""))
  if (int(digits) if digits else None) != jobs:
    out.append(mismatch("jobs", rendered.get("jobs"), jobs))
  return out


def power_efficiency_summary(rec: PageRecorder) -> tuple:
  """Return ``(url, status, json)`` of the page's summary-section request.

  Args:
    rec (PageRecorder): Open page.

  Returns:
    tuple: Last ``/api/power_efficiency/?section=summary`` response, or
    ``(None, None, None)``.

  Examples:
    >>> power_efficiency_summary(rec)  # doctest: +SKIP
  """
  for resp in reversed(rec.api_responses):
    parts = urlsplit(resp.url)
    if parts.path != "/api/power_efficiency/":
      continue
    if parse_qs(parts.query).get("section") != ["summary"]:
      continue
    try:
      return resp.url, resp.status, resp.json()
    except Exception:  # body gone or not JSON; the status still counts
      return resp.url, resp.status, None
  return None, None, None


def _power_efficiency(run: VisitRun) -> None:
  """Expand every chart section and compare the summary with the API.

  Args:
    run (VisitRun): Visit in progress.

  Returns:
    None

  Examples:
    >>> _power_efficiency(run)  # doctest: +SKIP
  """
  states = smoke_browser.expand_sections(run.rec)
  _plot_state(run, "sections")
  missing = [
    s
    for s in POWER_EFFICIENCY_SECTIONS
    if f"power-efficiency-{s}-section" not in states
  ]
  for fid, severity, message in section_state_problems(
    "BROWSER-POWER-EFFICIENCY-SECTIONS", missing, states
  ):
    run.add(fid, severity, message, actual=section_detail(states))
  rendered = run.rec.page.evaluate(POWER_EFFICIENCY_JS)
  url, status, body = power_efficiency_summary(run.rec)
  if status == 200 and isinstance(body, dict):
    run.compare(compare_power_efficiency(rendered, body), url)


def _pub_dashboard(run: VisitRun) -> None:
  """Show one yearly and one monthly period and compare with the API.

  Args:
    run (VisitRun): Visit in progress.

  Returns:
    None

  Examples:
    >>> _pub_dashboard(run)  # doctest: +SKIP
  """
  url, status, body = _api(run.rec, run.visit, first=True)
  if status != 200 or not isinstance(body, dict):
    seen = "not observed" if status is None else f"HTTP {status}, unreadable"
    run.add("BROWSER-PUB-PERIOD", "warn", f"dashboard API response {seen}")
    return
  if body.get("status") != "ready":
    run.add(
      "BROWSER-PUB-PERIOD",
      "info",
      f"dashboard not ready ({body.get('detail')}); periods not compared",
    )
    return
  page = run.rec.page
  for grouping in ("yearly", "monthly"):
    if grouping == "monthly":
      page.locator("#pub-dashboard-yearly").get_by_role(
        "button", name="Monthly", exact=True
      ).click()
    container = page.locator(f"#pub-dashboard-{grouping}")
    if container.count():
      container.scroll_into_view_if_needed()
    _plot_state(run, f"{grouping} period")
    text = page.evaluate(TEXT_JS, f"pub-dashboard-{grouping}")
    run.compare(
      compare_pub_grouping(grouping, pub_period_keys(body, grouping), text), url
    )


def _test_login(run: VisitRun) -> None:
  """Fail when PageTestLogin is usable (it must be off in production).

  Args:
    run (VisitRun): Visit in progress.

  Returns:
    None

  Examples:
    >>> _test_login(run)  # doctest: +SKIP
  """
  hit = run.rec.api_json(r"/api/test-login/user/")
  status = hit[1] if hit else None
  text = run.rec.observe().get("mainText") or ""
  if not test_login_disabled(text, status):
    run.add(
      "BROWSER-TEST-LOGIN-ENABLED",
      "fail",
      "test login is reachable in production",
      layer="access",
      why_live="real-auth",
      expected="403/404 or the disabled banner",
      actual=status,
      http_status=status,
    )


def staff_build_line_problems(
  commit: str | None, lines: list[str]
) -> list[tuple[str, str]]:
  """Grade the build lines under the staff menu commit link.

  The SPA shows ``Version <tag>`` (with `` +<N> commit(s)`` past the tag)
  whenever a version tag was baked, then optionally ``<version> candidate``.
  A commit link with no version line means the build lost its tags.

  Args:
    commit (str | None): Commit link text, or None when the menu has none.
    lines (list[str]): ``staff-build-line`` texts in DOM order.

  Returns:
    list[tuple[str, str]]: ``(severity, message)`` per problem; empty when
    the lines are well formed.

  Examples:
    >>> staff_build_line_problems(
    ...   "Current github commit: abc1234",
    ...   ["Version 2.4 +3 commits", "3.0 candidate"],
    ... )
    []
    >>> staff_build_line_problems("Current github commit: abc1234", [])
    [('fail', 'commit link shown with no Version line under it')]
  """
  if commit is None:
    return (
      [("fail", "build lines shown without a commit link")] if lines else []
    )
  if not lines:
    return [("fail", "commit link shown with no Version line under it")]
  out = []
  version = STAFF_VERSION_LINE.fullmatch(lines[0])
  if version is None:
    out.append(
      ("fail", f"first build line is not 'Version <tag>': {lines[0]!r}")
    )
  elif version.group(2) is not None:
    n, noun = int(version.group(2)), version.group(3)
    if n == 0 or noun != ("commit" if n == 1 else "commits"):
      out.append(("fail", f"malformed commit count: {lines[0]!r}"))
  rest = lines[1:]
  if len(rest) > 1 or (rest and not STAFF_CANDIDATE_LINE.fullmatch(rest[0])):
    out.append(("fail", f"unexpected build lines after the version: {rest!r}"))
  return out


def _staff_build_lines(run: VisitRun) -> None:
  """Open the staff menu as the operator and grade its build lines.

  Args:
    run (VisitRun): Visit in progress (the search view).

  Returns:
    None

  Examples:
    >>> _staff_build_lines(run)  # doctest: +SKIP
  """
  if run.visit.role != "operator":
    return
  page = run.rec.page
  button = page.get_by_role("button", name=STAFF_MENU_LABEL)
  if not button.count():
    run.add(
      "BROWSER-STAFF-BUILD-LINES",
      "warn",
      f"no {STAFF_MENU_LABEL!r} menu for the operator",
    )
    return
  button.first.click()
  page.wait_for_selector(
    "[role=menuitem]", timeout=smoke_browser.SETTLE_TIMEOUT_MS
  )
  menu = page.evaluate(STAFF_BUILD_JS, STAFF_COMMIT_PREFIX)
  page.keyboard.press("Escape")
  problems = staff_build_line_problems(menu["commit"], menu["lines"])
  for severity, message in problems:
    run.add(
      "BROWSER-STAFF-BUILD-LINES",
      severity,
      message,
      expected="Version <tag>[ +N commit(s)], then optional <version> candidate",
      actual=menu,
    )
  if not problems:
    run.add(
      "BROWSER-STAFF-BUILD-LINES",
      "info",
      "staff menu build lines: " + (" | ".join(menu["lines"]) or "none"),
      actual=menu,
    )


VIEW_HANDLERS = {
  "search": _staff_build_lines,
  "jobList": _job_list,
  "jobDetail": _job_detail,
  "typeDetail": _plot_view("tplot_item", "tplot_unavailable_reason"),
  "hostDetail": _plot_view("plot_item", "plot_unavailable_reason"),
  "adminMonitor": _admin_monitor,
  "jobMonitor": _job_monitor,
  "powerEfficiency": _power_efficiency,
  "pubClusterDashboard": _pub_dashboard,
  "pageTestLogin": _test_login,
}


def _is_tls_error(exc: Exception) -> bool:
  """Say whether a navigation error is a TLS certificate or handshake error.

  Args:
    exc (Exception): Playwright error.

  Returns:
    bool: True for ``net::ERR_CERT_*`` and ``net::ERR_SSL_*``.

  Examples:
    >>> _is_tls_error(Exception("net::ERR_CERT_AUTHORITY_INVALID at x"))
    True
  """
  return bool(re.search(r"ERR_(CERT|SSL)_", str(exc)))


def error_line(exc: Exception) -> str:
  """Return the first line of an error message, capped for a finding.

  Args:
    exc (Exception): Playwright error.

  Returns:
    str: First line of ``str(exc)``, at most 300 characters.

  Examples:
    >>> error_line(Exception("Timeout exceeded.\\nCall log: ..."))
    'Timeout exceeded.'
  """
  return str(exc).splitlines()[0][:300]


def render_visit(
  ctx: RunContext,
  sess: BrowserSession,
  visit: Visit,
  *,
  screenshot: bool,
  h7_absent: set[str],
) -> list[Finding]:
  """Render one page and return every finding about it.

  Args:
    ctx (RunContext): Run context.
    sess (BrowserSession): Browser session.
    visit (Visit): Page to render.
    screenshot (bool): Take the per-view screenshot (first sample).
    h7_absent (set[str]): Views without H7 so far; updated in place.

  Returns:
    list[Finding]: Findings, ending with one ``BROWSER-PAGE`` info record.

  Raises:
    CapExceeded: When the page's requests exceed the request cap.

  Examples:
    >>> render_visit(ctx, sess, visit, screenshot=True, h7_absent=set())
    ... # doctest: +SKIP
  """
  from playwright.sync_api import Error as PlaywrightError

  cfg = ctx.page_map["views"][visit.view]
  with sess.open_page(visit.role, visit.view) as rec:
    run = VisitRun(ctx, rec, visit)
    try:
      status = rec.goto(visit.path)
    except PlaywrightError as exc:
      tls = _is_tls_error(exc)
      run.add(
        "BROWSER-TLS-ERROR" if tls else "BROWSER-NAVIGATION",
        "fail",
        f"navigation failed: {error_line(exc)}",
        why_live="edge" if tls else "browser-runtime",
      )
      run.finish()
      return run.findings
    ready = rec.wait_ready(ctx.page_map, visit.view)
    if ready.h7_absent:
      h7_absent.add(visit.view)
    if ready.mode == "timeout":
      run.add(
        "BROWSER-READY-TIMEOUT",
        "fail",
        "no ready signal before the hang timeout",
        timing_ms=ready.elapsed_ms,
      )
    elif ready.page_state == "error" and cfg.get("expect") == "render":
      run.add("BROWSER-PAGE-STATE", "fail", "data-page-state=error")
    observed = rec.observe()
    problem = h1_problem(
      observed.get("h1s") or [],
      expected=visit.expected_h1,
      expect=cfg.get("expect", "render"),
      page_map=ctx.page_map,
    )
    if problem:
      run.add(
        "BROWSER-H1",
        "fail",
        problem,
        expected=visit.expected_h1,
        actual=observed.get("h1s"),
      )
    handler = VIEW_HANDLERS.get(visit.view)
    if handler is not None and ready.mode != "timeout":
      try:
        handler(run)
      except PlaywrightError as exc:
        run.add(
          "BROWSER-INTERACTION",
          "fail",
          f"interaction failed: {error_line(exc)}",
        )
    record = rec.collect()
    records = {
      "requests": rec.requests,
      "console_errors": rec.console_errors,
      "refused": rec.refused,
      "page_errors": rec.page_errors,
      "csp": record.get("csp") or [],
    }
    for fid, severity, message, evidence in record_findings(
      records, ctx.config.hostname, visit.allowed
    ):
      run.add(
        fid,
        severity,
        message,
        api=fid == "BROWSER-SUBREQUEST",
        actual=evidence,
        request_id=first_request_id(evidence),
      )
    vitals = vitals_from_record(record)
    graded = vitals_finding(
      vitals, record_only_on=bool(ctx.budgets.get("record_only"))
    )
    if graded is not None:
      severity, tags, classes = graded
      run.add(
        "LOAD-WEB-VITALS",
        severity,
        f"web vitals {classes}",
        layer="load",
        why_live="real-data",
        expected=WEB_VITAL_THRESHOLDS,
        actual=vitals,
        tags=tags,
      )
    budget = budget_finding(
      ctx.budgets,
      "views",
      visit.view,
      ready.elapsed_ms,
      url=sess.url_for(visit.path),
      role=visit.role,
    )
    if budget is not None:
      run.findings.append(budget)
    run.finish()
    if screenshot:
      rec.screenshot(visit.role, visit.view)
    run.add(
      "BROWSER-PAGE",
      "info",
      f"ready via {ready.mode} in {ready.elapsed_ms:.0f} ms",
      actual={
        "status": status,
        "ready": ready.mode,
        "page_state": ready.page_state,
        "network_requests": rec.network_count(),
        "vitals": vitals,
      },
      timing_ms=ready.elapsed_ms,
      artifacts=list(rec.artifacts),
    )
  return run.findings


def _gap(view: str, severity: str, message: str) -> Finding:
  """Build the finding for a view that was not rendered.

  Args:
    view (str): View name.
    severity (str): ``n/a`` or ``skipped``.
    message (str): Reason.

  Returns:
    Finding: ``BROWSER-PAGES`` finding covering the view.

  Examples:
    >>> _gap("adminMonitor", "n/a", "staff view").severity
    'n/a'
  """
  return Finding(
    id="BROWSER-PAGES",
    severity=severity,
    layer="browser",
    why_live="browser-runtime",
    message=f"{view}: {message}",
    covers=[view],
  )


def note_side_effect(ctx: RunContext, effect: str) -> None:
  """Add a write this run performs to the report header, once.

  Args:
    ctx (RunContext): Run context (``side_effects``).
    effect (str): Description of the write.

  Returns:
    None

  Examples:
    >>> note_side_effect(ctx, BROWSER_SIDE_EFFECT)  # doctest: +SKIP
  """
  if effect not in ctx.side_effects:
    ctx.side_effects.append(effect)


def visit_plan(ctx: RunContext) -> tuple[list[Visit], list[Finding]]:
  """Choose the role and sample, and plan this run's page visits.

  Args:
    ctx (RunContext): Run context.

  Returns:
    tuple[list[Visit], list[Finding]]: Visits, plus ``n/a`` / ``skipped``
    findings for views that will not be rendered. Without a usable key or
    session only the anonymous pub views are rendered; staff views are
    ``n/a`` under profile non-staff and ``skipped`` otherwise. A typeDetail
    gap for sampled jobs without schema types names what was tried (the DB
    sample and the API derive) and is graded like the staff views: ``n/a``
    under profile non-staff, whose typeDetail coverage is the operator
    pass, ``skipped`` otherwise. Views with no sample at all stay
    ``skipped``.

  Examples:
    >>> visit_plan(ctx)  # doctest: +SKIP
  """
  role = browse_role(ctx)
  unusable = None
  if role is None:
    unusable = "no operator or test key"
  elif not smoke_browser.session(ctx).has_session_cookie(role):
    unusable = f"{role} jar has no session cookie"
  if unusable is not None:
    visits, _, _ = plan_visits(
      ctx.page_map, None, tier=ctx.config.tier, role="anon", staff=False
    )
    views = ctx.page_map["views"]
    public = {v for v, cfg in views.items() if cfg.get("auth") == "anon"}
    gaps = [_gap(v, "skipped", unusable) for v in sorted(set(views) - public)]
    return [v for v in visits if v.view in public], gaps
  samples = None
  tried: list[str] = []
  if role == "operator":
    samples = ctx.samples if ctx.samples and ctx.samples.jobs else None
  if samples is not None:
    tried.append(
      "DB sample "
      + ", ".join(f"{j.jid} {j.kind}" for j in samples.jobs)
      + f"; DB has no typed job among the first {TYPED_SCAN_ROWS} jobs with"
      f" samples of {', '.join(samples.days)}"
    )
  if samples is None or not any(j.schema_types for j in samples.jobs):
    derived = derive_samples(ctx, role, tried)
    if samples is None:
      samples = derived
    elif derived and derived.jobs[0].schema_types:
      samples = replace(samples, jobs=[*samples.jobs, derived.jobs[0]])
  visits, na, nosample = plan_visits(
    ctx.page_map,
    samples,
    tier=ctx.config.tier,
    role=role,
    staff=role == "operator",
    allow_writes=ctx.config.allow_writes,
  )
  staff_gap = "n/a" if ctx.config.profile == "non-staff" else "skipped"
  gaps = [
    _gap(v, staff_gap if why == STAFF_VIEW_REASON else "n/a", why)
    for v, why in na.items()
  ]
  untyped = (
    f"covered by the operator pass; no job visible to {role}"
    if staff_gap == "n/a"
    else "no sampled job"
  )
  gaps += [
    _gap(
      v,
      staff_gap,
      f"{untyped} has host_data schema types ({'; '.join(tried)})",
    )
    if v == "typeDetail" and samples
    else _gap(v, "skipped", "no sampled job to render")
    for v in nosample
  ]
  return visits, gaps


@check(
  "BROWSER-PAGES",
  layer="browser",
  why_live="browser-runtime",
  covers_views=BROWSER_VIEWS,
  order=300,
)
def browser_pages(ctx: RunContext) -> Iterator[Finding]:
  """Render every page_map view per sample and check each page.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: Per-page findings, ``H7-ABSENT`` per view without ready
    signals, and gaps for views not rendered.

  Examples:
    >>> list(browser_pages(ctx))  # doctest: +SKIP
  """
  unhandled = sorted(set(ctx.page_map["views"]) - set(BROWSER_VIEWS))
  for view in unhandled:
    yield Finding(
      id="BROWSER-VIEW-UNHANDLED",
      severity="fail",
      layer="coverage",
      why_live="deploy-skew",
      message=f"page_map view {view!r} has no browser handler",
      covers=[view],
      suspect_files=["tests/site_smoke/checks/browser.py"],
    )
  sess = smoke_browser.session(ctx)
  note_side_effect(ctx, BROWSER_SIDE_EFFECT)
  visits, gaps = visit_plan(ctx)
  yield from gaps
  h7_absent: set[str] = set()
  shot_views: set[str] = set()
  for visit in visits:
    if visit.view in unhandled:
      continue
    yield from render_visit(
      ctx,
      sess,
      visit,
      screenshot=visit.view not in shot_views,
      h7_absent=h7_absent,
    )
    shot_views.add(visit.view)
  for view in sorted(h7_absent):
    yield Finding(
      id="H7-ABSENT",
      severity="info",
      layer="browser",
      why_live="deploy-skew",
      message=f"{view}: no data-page-state; used the page_map fallback",
      covers=[view],
      suspect_files=suspect_files_for(ctx.page_map, view),
    )


@check(
  "ACCESS-PAGE-MATRIX",
  layer="access",
  why_live="real-auth",
  tiers=("deep",),
  covers_routes=("login_prompt",),
  covers_views=(
    "search",
    "jobList",
    *STAFF_DENIED_VIEWS,
    "pubClusterDashboard",
  ),
  order=310,
)
def access_page_matrix(ctx: RunContext) -> Iterator[Finding]:
  """Check what anonymous and non-staff visitors see in the browser.

  Anonymous ``/machine/*`` must land on ``/login_prompt``; ``/pub/`` must
  render for them; a non-staff user must see a visible denied state on the
  staff pages.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One finding per path checked.

  Examples:
    >>> list(access_page_matrix(ctx))  # doctest: +SKIP
  """
  from playwright.sync_api import TimeoutError as PlaywrightTimeout

  sess = smoke_browser.session(ctx)
  note_side_effect(ctx, BROWSER_SIDE_EFFECT)
  views = ctx.page_map["views"]

  def finding(
    fid: str, ok: bool, path: str, role: str, msg: str, **kw: Any
  ) -> Finding:
    """Build one matrix finding.

    Args:
      fid (str): Finding id.
      ok (bool): Whether the expectation held.
      path (str): Path visited.
      role (str): Role.
      msg (str): Message.
      **kw (Any): Extra ``Finding`` fields (``expected``, ``actual``,
        ``covers``, ``suspect_files``, ``artifacts``).

    Returns:
      Finding: ``info`` when ok, else ``fail`` with a log window.

    Examples:
      >>> finding("X", True, "/", "anon", "ok")  # doctest: +SKIP
    """
    now = datetime.now(UTC)
    return Finding(
      id=fid,
      severity="info" if ok else "fail",
      layer="access",
      why_live="real-auth",
      message=msg,
      url=sess.url_for(path),
      role=role,
      log_window=None if ok else log_window_around(now),
      **kw,
    )

  for path in ANON_REDIRECT_PATHS:
    with sess.open_page("anon", "anon-redirect") as rec:
      rec.goto(path)
      with contextlib.suppress(PlaywrightTimeout):
        rec.page.wait_for_url(
          re.compile(r".*/login_prompt.*"),
          timeout=smoke_browser.READY_TIMEOUT_MS,
        )
      seen = rec.observe()
      ok = login_redirect_ok(seen["path"], seen["search"], path)
      shot = None if ok else rec.screenshot("anon", "redirect", path)
    yield finding(
      "ACCESS-PAGE-ANON-REDIRECT",
      ok,
      path,
      "anon",
      f"anonymous {path} -> {seen['path']}{seen['search']}",
      expected="/login_prompt?next=<path>",
      actual=f"{seen['path']}{seen['search']}",
      covers=["login_prompt", ANON_REDIRECT_PATHS[path]],
      artifacts=[shot] if shot else [],
    )
  pub = views["pubClusterDashboard"]
  for path in pub.get("url_patterns", []):
    with sess.open_page("anon", "anon-pub") as rec:
      rec.goto(path)
      ready = rec.wait_ready(ctx.page_map, "pubClusterDashboard")
      seen = rec.observe()
    problem = h1_problem(
      seen.get("h1s") or [],
      expected=pub.get("expected_h1"),
      expect="render",
      page_map=ctx.page_map,
    )
    ok = ready.ok and problem is None and seen["path"].startswith("/pub/")
    yield finding(
      "ACCESS-PAGE-ANON-PUB",
      ok,
      path,
      "anon",
      f"anonymous {path}: ready={ready.mode} h1={seen.get('h1s')}",
      expected={"path": "/pub/...", "h1": pub.get("expected_h1")},
      actual={"path": seen["path"], "h1s": seen.get("h1s")},
      covers=["pubClusterDashboard"],
      suspect_files=suspect_files_for(ctx.page_map, "pubClusterDashboard"),
    )
  if not (ctx.secrets.test_key or ctx.minted_key):
    yield Finding(
      id="ACCESS-PAGE-NONSTAFF-DENIED",
      severity="skipped",
      layer="access",
      why_live="real-auth",
      message="no non-staff test key; staff pages not checked as non-staff",
      covers=list(STAFF_DENIED_VIEWS),
    )
    return
  if not sess.has_session_cookie("nonstaff"):
    yield Finding(
      id="ACCESS-PAGE-NONSTAFF-DENIED",
      severity="skipped",
      layer="access",
      why_live="real-auth",
      message="non-staff jar has no session cookie",
      covers=list(STAFF_DENIED_VIEWS),
    )
    return
  for view, gate_re in STAFF_DENIED_VIEWS.items():
    path = views[view]["example"]
    with sess.open_page("nonstaff", f"nonstaff-{view}") as rec:
      rec.goto(path)
      rec.wait_ready(ctx.page_map, view)
      rec.settle()
      seen = rec.observe()
      statuses = [r.status for r in rec.api_responses]
      gated = [
        r.status
        for r in rec.api_responses
        if gate_re and re.fullmatch(gate_re, urlsplit(r.url).path)
      ]
      ok = (
        denied_visible(seen, gated, client_gated=True)
        if gate_re
        else denied_visible(seen, statuses)
      )
      shot = rec.screenshot("nonstaff", view, "denied")
    alerts = list(seen.get("alerts") or [])
    yield finding(
      "ACCESS-PAGE-NONSTAFF-DENIED",
      ok,
      path,
      "nonstaff",
      f"non-staff {view}: api {statuses}, alerts {alerts[:2]}",
      expected="API 403 and a visible denied state",
      actual={
        "api_statuses": statuses,
        "page_states": seen.get("pageStates"),
        "alerts": alerts[:5],
      },
      covers=[view],
      suspect_files=suspect_files_for(ctx.page_map, view),
      artifacts=[shot] if shot else [],
    )

"""Access control: cross-role page cache, object scope, staff routes.

``CACHE-CROSS-ROLE`` warms each ``dynamic_cache_page`` view as staff on a
URL carrying a unique nonce parameter (part of the cache key, ignored by the
view), then requests the same URL as anonymous, non-staff and from a
logged-out jar. ``ACCESS-OBJECT-SCOPE`` requests a job outside the
non-staff identity's accounts. ``ACCESS-STAFF-403`` sends every staff route
as non-staff.

Every cached view reads only named query parameters (job list filters go
through ``partition_job_list_acct_filters``, which drops unknown keys), so
the nonce never changes the payload; ``CACHED_ROUTES`` records the
parameter used per route so a view that starts rejecting unknown keys can
switch to varying an allowed one.

Attributes:
  NONCE_PARAM (str): Query parameter carrying the nonce (must not start
    with ``metrics``, which the job list treats as a metric filter).
  CACHED_ROUTES (dict[str, str]): Template of every ``@dynamic_cache_page``
    view in ``api.py`` to the query parameter varied for the nonce.
  SCOPE_TEMPLATES (tuple[str, ...]): Job routes that must answer 403 for a
    job outside the identity's accounts (``host_plot`` is open to every
    signed-in user and excluded).
  STAFF_POSTS (dict[str, Any]): Staff POST routes sent as non-staff, with
    their bodies.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from site_smoke import auth
from site_smoke.checks import api
from site_smoke.client import SmokeResponse
from site_smoke.config import RunContext
from site_smoke.fault_layer import CACHE_IDENTITY_HEADER
from site_smoke.finding import Finding, log_window_around
from site_smoke.registry import check

NONCE_PARAM = "smoke_nonce"
CACHED_ROUTES = {
  "api/home/": NONCE_PARAM,
  "api/jobs/": NONCE_PARAM,
  "api/jobs/filter_options/": NONCE_PARAM,
  "api/jobs/histograms/": NONCE_PARAM,
  "api/jobs/histograms/batch/": NONCE_PARAM,
  "api/jobs/<str:jid>/<str:type_name>/": NONCE_PARAM,
  "api/host_plot/": NONCE_PARAM,
  "api/job_monitor/": NONCE_PARAM,
}
SCOPE_TEMPLATES = (
  "api/jobs/<str:pk>/",
  "api/jobs/<str:jid>/<str:type_name>/",
  "api/jobs/<str:pk>/plots/",
)
STAFF_POSTS = {
  "api/session/drop-staff/": None,
  "api/cache/invalidate-page/": {"page_path": "/machine/"},
}


def nonce_path(path: str, param: str, nonce: str) -> str:
  """Add (or replace) the nonce query parameter on a site path.

  Args:
    path (str): Site path, possibly with a query.
    param (str): Parameter name.
    nonce (str): Unique value.

  Returns:
    str: Path with ``param=nonce`` appended after the existing query.

  Examples:
    >>> nonce_path("/api/jobs/histograms/?group=metric", "smoke_nonce", "n1")
    '/api/jobs/histograms/?group=metric&smoke_nonce=n1'
  """
  parts = urlsplit(path)
  query = [(k, v) for k, v in parse_qsl(parts.query) if k != param]
  query.append((param, nonce))
  return urlunsplit(parts._replace(query=urlencode(query)))


def varies_on_identity(headers: Any) -> bool:
  """Say whether ``Vary`` names the page-cache identity header.

  Args:
    headers (Any): Case-insensitive response headers.

  Returns:
    bool: True when ``Vary`` contains ``X-Hpc-Cache-Identity``.

  Examples:
    >>> varies_on_identity({"Vary": "Cookie, x-hpc-cache-identity"})
    True
    >>> varies_on_identity({"Vary": "Cookie"})
    False
  """
  vary = headers.get("Vary") or ""
  names = {v.strip().lower() for v in vary.split(",")}
  return CACHE_IDENTITY_HEADER.lower() in names


def cross_role_problems(
  template: str,
  target: api.Target,
  staff: SmokeResponse,
  anon: SmokeResponse,
  nonstaff: SmokeResponse,
  logged_out: SmokeResponse,
) -> list[str]:
  """Judge the four answers to one nonce URL.

  Args:
    template (str): Cached route template.
    target (api.Target): Sampled job (type route may 404 on a guessed type).
    staff (SmokeResponse): Staff warm-up answer.
    anon (SmokeResponse): Anonymous answer (expect 401).
    nonstaff (SmokeResponse): Non-staff answer (403 on staff routes,
      otherwise a non-staff payload that did not come from cache).
    logged_out (SmokeResponse): Logged-out jar answer (expect 401).

  Returns:
    list[str]: Problems; empty when the cache kept the roles apart.

  Examples:
    >>> r = lambda s, **h: SmokeResponse(
    ...   s, h, "{}", "/", 1.0, None, False, None
    ... )
    >>> cross_role_problems(
    ...   "api/home/",
    ...   api.PLACEHOLDER,
    ...   r(200, Vary="X-Hpc-Cache-Identity"),
    ...   r(401),
    ...   r(200),
    ...   r(401),
    ... )
    []
  """
  problems = []
  staff_ok = api._expected_ok(template, "operator", target) - {503}
  if staff.status not in staff_ok:
    problems.append(f"staff warm-up HTTP {staff.status}")
  elif not varies_on_identity(staff.headers):
    problems.append(
      f"Vary lacks {CACHE_IDENTITY_HEADER}: S5 cache fix not deployed"
    )
  if anon.status != 401:
    problems.append(f"anonymous got HTTP {anon.status} (expected 401)")
  if logged_out.status != 401:
    problems.append(
      f"logged-out jar got HTTP {logged_out.status} (expected 401)"
    )
  if api.ROUTE_ACCESS[template] == "staff":
    if nonstaff.status != 403:
      problems.append(f"non-staff got HTTP {nonstaff.status} (expected 403)")
  else:
    allowed = api._expected_ok(template, "nonstaff", target)
    if nonstaff.status not in allowed:
      problems.append(f"non-staff got HTTP {nonstaff.status}")
    leaked = api.find_staff_keys(auth.json_or_none(nonstaff))
    if leaked:
      problems.append(f"non-staff payload carries staff-only keys {leaked}")
  for name, resp in (("non-staff", nonstaff), ("anonymous", anon)):
    if resp.cache == "hit":
      problems.append(f"{name} answer was a cache hit on the staff-warmed URL")
  return problems


def logged_out_client(ctx: RunContext) -> Any:
  """Return a throwaway jar that held a non-staff session and logged out.

  Args:
    ctx (RunContext): Run context.

  Returns:
    RoleClient: Client whose session was flushed by ``/logout/``.

  Raises:
    HarnessError: When the non-staff key no longer opens a session.

  Examples:
    >>> logged_out_client(ctx)  # doctest: +SKIP
  """
  client = auth.fresh_client(ctx, "logged-out")
  auth.key_session(
    client,
    auth.key_for_role(ctx, "nonstaff"),
    want_staff=False,
    error_id="AUTH-REBOOTSTRAP",
    what="non-staff key",
  )
  client.get(auth.LOGOUT_PATH)
  return client


@check(
  "CACHE-CROSS-ROLE",
  layer="access",
  why_live="cross-layer",
  needs_roles=("operator", "nonstaff"),
  staff_only=True,
  covers_routes=tuple(CACHED_ROUTES),
  order=40,
)
def cache_cross_role(ctx: RunContext) -> Iterator[Finding]:
  """A staff-warmed cached URL must never leak to other roles.

  Per cached route: staff GET of the nonce URL, then anonymous, non-staff
  and logged-out GETs of the same URL, in that order.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict per cached route; ``skipped`` for job routes
    without a sampled job.

  Examples:
    >>> list(cache_cross_role(ctx))  # doctest: +SKIP
  """
  target = api.sample_target(ctx, "operator")
  paths = api.concrete_paths(target or api.PLACEHOLDER)
  nonce = f"{ctx.config.seed}-{secrets.token_hex(6)}"
  gone = logged_out_client(ctx)
  for template, param in CACHED_ROUTES.items():
    if target is None and template in api.JOB_TEMPLATES:
      yield api._no_target("CACHE-CROSS-ROLE", [template])
      continue
    path = nonce_path(paths[template], param, nonce)
    expensive = template in api.EXPENSIVE_TEMPLATES
    staff = auth.request_as(ctx, "operator", "GET", path, expensive=expensive)
    anon = ctx.client_for("anon").get(path, expensive=expensive)
    nonstaff = auth.request_as(
      ctx, "nonstaff", "GET", path, expensive=expensive
    )
    logged_out = gone.get(path, expensive=expensive)
    problems = cross_role_problems(
      template, target or api.PLACEHOLDER, staff, anon, nonstaff, logged_out
    )
    finding = Finding(
      id="CACHE-CROSS-ROLE",
      severity="fail" if problems else "info",
      layer="access",
      why_live="cross-layer",
      message="; ".join(problems) or "roles kept apart on the warmed URL",
      url=staff.url,
      role="operator",
      expected={
        "operator": 200,
        "anon": 401,
        "nonstaff": 403 if api.ROUTE_ACCESS[template] == "staff" else 200,
        "logged_out": 401,
        "vary": CACHE_IDENTITY_HEADER,
      },
      actual={
        "operator": staff.status,
        "anon": anon.status,
        "nonstaff": nonstaff.status,
        "logged_out": logged_out.status,
        "vary": staff.headers.get("Vary"),
        "nonstaff_cache": nonstaff.cache,
      },
      http_status=nonstaff.status,
      request_id=nonstaff.request_id,
      repro=api.repro_curl("GET", staff.url, "nonstaff"),
      covers=[template],
      suspect_files=["hpcperfstats/site/lib/machine/cache_middleware.py"],
    )
    if problems and nonstaff.started_at is not None:
      finding.log_window = log_window_around(
        staff.started_at or nonstaff.started_at, nonstaff.started_at
      )
    yield finding


def outside_jid(ctx: RunContext, username: str) -> str | None:
  """Ask DB truth for a job outside ``username``'s accounts.

  Args:
    ctx (RunContext): Run context (``ctx.truth`` from ``truth_db``).
    username (str): Non-staff identity's user.

  Returns:
    str | None: Job id, or None when truth is absent or has no such job.

  Examples:
    >>> outside_jid(ctx, "alice")  # doctest: +SKIP
  """
  finder = getattr(ctx.truth, "jid_outside_accounts", None)
  if not callable(finder):
    return None
  found = finder(username)
  if isinstance(found, dict):
    found = found.get("jid")
  elif found is not None and not isinstance(found, str | int):
    found = getattr(found, "jid", None)
  return str(found) if found not in (None, "") else None


def _scope_skip(message: str, severity: str = "skipped") -> Finding:
  """Build the single non-verdict finding of ``ACCESS-OBJECT-SCOPE``.

  Args:
    message (str): Why the scope check could not judge.
    severity (str): ``skipped`` or ``warn``.

  Returns:
    Finding: ``ACCESS-OBJECT-SCOPE`` finding.

  Examples:
    >>> _scope_skip("no truth").severity
    'skipped'
  """
  return Finding(
    id="ACCESS-OBJECT-SCOPE",
    severity=severity,
    layer="access",
    why_live="real-data",
    message=message,
    role="nonstaff",
  )


def scope_verdict(status: int) -> tuple[str, str]:
  """Classify a non-staff answer for a job outside its accounts.

  Args:
    status (int): HTTP status.

  Returns:
    tuple[str, str]: ``(severity, message)``: 403 info; 200/202 fail
    (object-level leak); 404 warn (truth and API disagree); else fail.

  Examples:
    >>> scope_verdict(403)[0], scope_verdict(200)[0], scope_verdict(404)[0]
    ('info', 'fail', 'warn')
  """
  if status == 403:
    return "info", "outside-account job refused with 403"
  if status in (200, 202):
    return "fail", "non-staff can read a job outside its accounts"
  if status == 404:
    return "warn", "job from DB truth not found by the API"
  return "fail", f"unexpected HTTP {status} for an outside-account job"


@check(
  "ACCESS-OBJECT-SCOPE",
  layer="access",
  why_live="real-data",
  needs_roles=("nonstaff",),
  covers_routes=SCOPE_TEMPLATES,
  order=41,
)
def access_object_scope(ctx: RunContext) -> Iterator[Finding]:
  """Non-staff must get 403 for job, type and plots outside its accounts.

  ``host_plot`` is excluded: it is open to every signed-in user.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``warn`` when the identity sees no jobs (coverage vacuous),
    ``skipped`` without DB truth or an outside job, else one verdict per
    job route.

  Examples:
    >>> list(access_object_scope(ctx))  # doctest: +SKIP
  """
  identity = (ctx.session_identity or {}).get("nonstaff") or {}
  username = str(identity.get("username") or "")
  own = auth.request_as(ctx, "nonstaff", "GET", "/api/jobs/", expensive=True)
  body = auth.json_or_none(own)
  if own.status == 200 and isinstance(body, dict) and not body.get("nj"):
    yield _scope_skip(
      f"{username!r} sees no jobs: non-staff coverage vacuous", "warn"
    )
  if ctx.truth is None:
    yield _scope_skip("DB truth not open; no outside-account job chosen")
    return
  try:
    jid = outside_jid(ctx, username)
  except Exception as exc:  # a truth timeout or error must not crash the run
    yield _scope_skip(f"DB truth query failed: {type(exc).__name__}: {exc}")
    return
  if jid is None:
    yield _scope_skip("DB truth found no job outside the identity's accounts")
    return
  target = api.Target(jid, username, "none.invalid", "2000-01-01")
  paths = api.concrete_paths(target)
  for template in SCOPE_TEMPLATES:
    resp = auth.request_as(
      ctx, "nonstaff", "GET", paths[template], expensive=True
    )
    severity, message = scope_verdict(resp.status)
    finding = api.http_finding(
      "ACCESS-OBJECT-SCOPE",
      resp,
      role="nonstaff",
      ok=severity == "info",
      message=f"{template}: {message}",
      expected=403,
      layer="access",
      why_live="real-data",
      bad=severity,
    )
    finding.covers = [template]
    yield finding


def staff_route_probes(paths: dict[str, str]) -> list[api.Probe]:
  """Build the non-staff probes of every staff route (all expect 403).

  Args:
    paths (dict[str, str]): ``api.concrete_paths`` output.

  Returns:
    list[api.Probe]: GET probes of staff GET routes plus CSRF-carrying
    POSTs of the staff POST routes.

  Examples:
    >>> sorted(
    ...   p.template
    ...   for p in staff_route_probes(api.concrete_paths(api.PLACEHOLDER))
    ... )[0]
    'api/admin_monitor/'
  """
  probes = [
    api.Probe(template, "GET", paths[template], frozenset({403}))
    for template, access in api.ROUTE_ACCESS.items()
    if access == "staff"
  ]
  probes.extend(
    api.Probe(
      template, "POST", "/" + template, frozenset({403}), body=body, csrf=True
    )
    for template, body in STAFF_POSTS.items()
  )
  return probes


@check(
  "ACCESS-STAFF-403",
  layer="access",
  why_live="real-auth",
  needs_roles=("nonstaff",),
  covers_routes=(
    *(t for t, a in api.ROUTE_ACCESS.items() if a == "staff"),
    *STAFF_POSTS,
  ),
  order=42,
)
def access_staff_403(ctx: RunContext) -> Iterator[Finding]:
  """Every staff route answers 403 to the non-staff identity.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict per route.

  Examples:
    >>> list(access_staff_403(ctx))  # doctest: +SKIP
  """
  target = api.sample_target(ctx, "nonstaff") or api.PLACEHOLDER
  yield from api.run_matrix(
    ctx,
    "ACCESS-STAFF-403",
    "nonstaff",
    staff_route_probes(api.concrete_paths(target)),
    layer="access",
  )

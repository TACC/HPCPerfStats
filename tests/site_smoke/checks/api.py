"""API layer: every route template x role, shapes, edge statuses, side effects.

Concrete paths come from the bind-mounted route catalog
(``build_pipeline_http_endpoint_specs``) fed with one sampled job; the
expected status per role comes from ``ROUTE_ACCESS``. Every JSON answer is
validated against the response schema extracted from the deployed
``openapi.yaml`` (``$ref`` resolved, OpenAPI ``nullable`` mapped to JSON
Schema). Staff routes requested as non-staff live in
``site_smoke.checks.access`` (``ACCESS-STAFF-403``).

Attributes:
  ROUTE_ACCESS (dict[str, str]): GET API template to ``public``, ``auth``
    or ``staff``.
  ROOT_REDIRECTS (dict[str, str]): Root redirect template to the path its
    ``Location`` must name.
  POST_ROUTES (tuple[str, ...]): POST-only API templates (anonymous probe
    must be refused; authenticated calls only with ``--allow-writes``).
  JOB_TEMPLATES (frozenset[str]): Templates that need a sampled job.
  EXPENSIVE_TEMPLATES (frozenset[str]): Templates under the expensive-read
    throttle (limited to ``RunConfig.expensive_rps``).
  PATH_OVERRIDES (dict[str, str]): Cheaper concrete paths than the
    catalog's (full ``admin_monitor`` runs every section).
  LOGIN_URL (str): ``login_url`` every 401 JSON must carry.
  STAFF_ONLY_KEYS (frozenset[str]): Payload keys a non-staff answer must
    not contain.
  CLIENT_ERROR_REPORT (dict): Well-formed ``/api/client-error/`` body.
  MISSING_JID (str): Job id that cannot exist.
  R_POWER (str): Route template of the staff Power Usage and Efficiency
    of Computation endpoint.
  POWER_EFFICIENCY_SECTIONS (tuple[str, ...]): Every ``section`` value
    ``api_power_efficiency.SECTIONS`` accepts (parity test).
  POWER_EFFICIENCY_DAYS (int): ``days`` window of the section probes.
  PLACEHOLDER (Target): Stand-in job for paths whose answer does not depend
    on the job (anonymous 401s).
  _CTX_CACHE (weakref.WeakKeyDictionary): Per-run memo (sampled target,
    ``/api/home/`` JSON).
"""

from __future__ import annotations

import functools
import importlib.util
import re
import weakref
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from site_smoke import auth, helpers
from site_smoke.client import SmokeResponse
from site_smoke.config import RunContext
from site_smoke.finding import BODY_EXCERPT_MAX, Finding, log_window_around
from site_smoke.policy import (
  admin_section_budget_finding,
  apply_flake_policy,
  budget_finding,
)
from site_smoke.registry import check

ROUTE_ACCESS = {
  "api/schema/": "public",
  "api/pub/cluster-dashboard/": "public",
  "api/session/": "auth",
  "api/user-api-key/": "auth",
  "api/home/": "auth",
  "api/jobs/": "auth",
  "api/jobs/filter_options/": "auth",
  "api/jobs/histograms/": "auth",
  "api/jobs/histograms/batch/": "auth",
  "api/jobs/<str:pk>/": "auth",
  "api/jobs/<str:pk>/plots/": "auth",
  "api/jobs/<str:jid>/<str:type_name>/": "auth",
  "api/host_plot/": "auth",
  "api/admin_monitor/": "staff",
  "api/job_monitor/": "staff",
  "api/job_monitor/gpu/": "staff",
  "api/power_efficiency/": "staff",
  "api/health/ready/": "staff",
}
ROOT_REDIRECTS = {
  "": "/machine/",
  "admin_monitor/": "/machine/admin_monitor/",
  "api-key/": "/machine/api-key",
}
POST_ROUTES = (
  "api/cache/invalidate-page/",
  "api/client-error/",
  "api/session/drop-staff/",
  "api/user-api-key/rotate/",
)
JOB_TEMPLATES = frozenset(
  {
    "api/jobs/<str:pk>/",
    "api/jobs/<str:pk>/plots/",
    "api/jobs/<str:jid>/<str:type_name>/",
    "api/host_plot/",
    "api/job_monitor/gpu/",
  }
)
EXPENSIVE_TEMPLATES = frozenset(
  {
    "api/jobs/",
    "api/jobs/filter_options/",
    "api/jobs/histograms/",
    "api/jobs/histograms/batch/",
    "api/jobs/<str:pk>/",
    "api/jobs/<str:pk>/plots/",
    "api/jobs/<str:jid>/<str:type_name>/",
    "api/host_plot/",
    "api/admin_monitor/",
    "api/job_monitor/",
    "api/job_monitor/gpu/",
    "api/power_efficiency/",
  }
)
PATH_OVERRIDES = {"api/admin_monitor/": "/api/admin_monitor/?section=cache"}
LOGIN_URL = "/login_prompt"
STAFF_ONLY_KEYS = frozenset({"sample_count", "queue_wait_mean_hours"})
CLIENT_ERROR_REPORT = {
  "message": "site_smoke probe",
  "digest": None,
  "path": "/machine/",
  "request_id": None,
}
MISSING_JID = "site-smoke-missing-job"
R_POWER = "api/power_efficiency/"
POWER_EFFICIENCY_SECTIONS = (
  "summary",
  "energy_efficiency",
  "machine_use",
  "precision",
  "indicators",
)
POWER_EFFICIENCY_DAYS = 7
_CTX_CACHE: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


@dataclass(frozen=True)
class Target:
  """The sampled job every job-scoped concrete path is built from.

  Attributes:
    jid (str): Job id.
    username (str): Job user.
    fqdn (str): First host of the job.
    day (str): ``YYYY-MM-DD`` end day.
    type_name (str): Schema type for the type-detail route.
    type_known (bool): ``type_name`` came from the sample's schema types
      (otherwise ``cpu`` is a guess and 404 is acceptable).
  """

  jid: str
  username: str
  fqdn: str
  day: str
  type_name: str = "cpu"
  type_known: bool = False


PLACEHOLDER = Target("0", "nobody", "none.invalid", "2000-01-01")


@dataclass(frozen=True)
class Probe:
  """One request of a role matrix and what its answer must look like.

  Attributes:
    template (str): Route template exercised.
    method (str): HTTP method.
    path (str): Concrete site path (query included).
    expect (frozenset[int]): Acceptable statuses.
    json_body (bool): The answer must be JSON (``application/json``).
    login_url (bool): A 401 must carry ``login_url``.
    location (str | None): Required ``Location`` path of a redirect.
    expensive (bool): Take an expensive-read token.
    body (Any): JSON request body for POSTs.
    csrf (bool): Send the jar's CSRF header.
  """

  template: str
  method: str
  path: str
  expect: frozenset[int]
  json_body: bool = True
  login_url: bool = False
  location: str | None = None
  expensive: bool = False
  body: Any = None
  csrf: bool = False


@dataclass
class Outcome:
  """Evaluation of one probe answer.

  Attributes:
    ok (bool): Every expectation held.
    problems (list[str]): Human reasons it did not.
    info (list[Finding]): Side findings (``H1-ABSENT``, shape issues).
  """

  ok: bool = True
  problems: list[str] = field(default_factory=list)
  info: list[Finding] = field(default_factory=list)

  def fail(self, reason: str) -> None:
    """Record one failed expectation.

    Args:
      reason (str): Why it failed.

    Returns:
      None

    Examples:
      >>> o = Outcome()
      >>> o.fail("x")
      >>> o.ok
      False
    """
    self.ok = False
    self.problems.append(reason)


def repro_curl(method: str, url: str, role: str | None) -> str:
  """Return a curl command reproducing a request (key from the env).

  Args:
    method (str): HTTP method.
    url (str): Absolute URL.
    role (str | None): Role; anonymous and throwaway jars send no key.

  Returns:
    str: Shell command using ``$HPCPERFSTATS_API_KEY`` for key roles.

  Examples:
    >>> print(repro_curl("GET", "https://h/api/home/", "nonstaff"))
    curl -sS -i -H "X-API-Key: $HPCPERFSTATS_API_KEY" 'https://h/api/home/'
    >>> repro_curl("POST", "https://h/", "anon")
    "curl -sS -i -X POST 'https://h/'"
  """
  parts = ["curl -sS -i"]
  if method.upper() != "GET":
    parts.append(f"-X {method.upper()}")
  if role in ("operator", "nonstaff", "oauth"):
    parts.append('-H "X-API-Key: $HPCPERFSTATS_API_KEY"')
  parts.append("'" + url.replace("'", "%27") + "'")
  return " ".join(parts)


def http_finding(
  check_id: str,
  resp: SmokeResponse,
  *,
  role: str | None,
  ok: bool,
  message: str,
  expected: Any,
  method: str = "GET",
  layer: str = "api",
  why_live: str = "real-auth",
  bad: str = "fail",
  excerpt: bool = True,
) -> Finding:
  """Build a finding for one HTTP answer, with repro and log window.

  A failing answer gets a body excerpt (unless ``excerpt`` is off, for
  bodies that may hold a raw key), a log window and, for 5xx,
  ``fault_layer=api_error``. The flake policy is applied last.

  Args:
    check_id (str): Finding id.
    resp (SmokeResponse): Answer.
    role (str | None): Role that sent it.
    ok (bool): Expectations held.
    message (str): Human summary.
    expected (Any): What was expected.
    method (str): HTTP method (for the repro).
    layer (str): Finding layer.
    why_live (str): Finding ``why_live``.
    bad (str): Severity when not ok.
    excerpt (bool): Keep a body excerpt on failure.

  Returns:
    Finding: ``info`` when ok, else ``bad``.

  Examples:
    >>> http_finding(
    ...   "X",
    ...   SmokeResponse(200, {}, "", "https://h/", 1.0, None, False, None),
    ...   role="anon",
    ...   ok=True,
    ...   message="m",
    ...   expected=200,
    ... ).severity
    'info'
  """
  finding = Finding(
    id=check_id,
    severity="info" if ok else bad,
    layer=layer,
    why_live=why_live,
    message=message,
    url=resp.url,
    role=role,
    expected=expected,
    actual=resp.status,
    http_status=resp.status,
    timing_ms=resp.elapsed_ms,
    request_id=resp.request_id,
    repro=repro_curl(method, resp.url, role),
  )
  if not ok:
    if excerpt:
      finding.body_excerpt = resp.text[:BODY_EXCERPT_MAX]
    if resp.started_at is not None:
      finding.log_window = log_window_around(resp.started_at)
    if resp.status >= 500:
      finding.fault_layer = "api_error"
  return apply_flake_policy(finding, resp.retried, resp.first_attempt)


def is_nginx_404(resp: SmokeResponse) -> bool:
  """Say whether a 404 came from nginx (HTML) rather than Django (JSON).

  Args:
    resp (SmokeResponse): Answer.

  Returns:
    bool: Status 404 with a non-JSON content type.

  Examples:
    >>> is_nginx_404(
    ...   SmokeResponse(
    ...     404, {"Content-Type": "text/html"}, "", "/", 1.0, None, False, None
    ...   )
    ... )
    True
  """
  content_type = resp.headers.get("Content-Type", "")
  return resp.status == 404 and "json" not in content_type.lower()


def find_staff_keys(value: Any) -> list[str]:
  """List staff-only keys anywhere in a JSON value.

  Args:
    value (Any): Parsed JSON.

  Returns:
    list[str]: Sorted ``STAFF_ONLY_KEYS`` members present at any depth.

  Examples:
    >>> find_staff_keys({"job_list": [{"jid": "1", "sample_count": 3}]})
    ['sample_count']
    >>> find_staff_keys([1, {"a": None}])
    []
  """
  found: set[str] = set()
  stack = [value]
  while stack:
    item = stack.pop()
    if isinstance(item, dict):
      found.update(k for k in item if k in STAFF_ONLY_KEYS)
      stack.extend(item.values())
    elif isinstance(item, list):
      stack.extend(item)
  return sorted(found)


def openapi_path() -> Path:
  """Locate ``openapi.yaml`` of the installed (deployed) product package.

  In the container this is the image's site-packages copy, so shapes are
  checked against the deployed contract, not the checkout.

  Returns:
    Path: ``<hpcperfstats.site package>/openapi/openapi.yaml``.

  Raises:
    FileNotFoundError: When the package or file is missing.

  Examples:
    >>> openapi_path().name
    'openapi.yaml'
  """
  spec = importlib.util.find_spec("hpcperfstats.site")
  locations = list(spec.submodule_search_locations or []) if spec else []
  for location in locations:
    candidate = Path(location) / "openapi" / "openapi.yaml"
    if candidate.is_file():
      return candidate
  raise FileNotFoundError("hpcperfstats/site/openapi/openapi.yaml not found")


@functools.lru_cache(maxsize=2)
def load_openapi(path: Path | None = None) -> dict:
  """Parse ``openapi.yaml`` once per process.

  Args:
    path (Path | None): File to read; ``openapi_path()`` when None.

  Returns:
    dict: Parsed OpenAPI document.

  Raises:
    FileNotFoundError: When the file is missing.
    ImportError: When PyYAML is not installed.

  Examples:
    >>> sorted(load_openapi())[:2]
    ['components', 'info']
  """
  import yaml

  return yaml.safe_load((path or openapi_path()).read_text(encoding="utf-8"))


def _normal_path(path: str) -> str:
  """Map a template or OpenAPI path to a parameter-blind key.

  Args:
    path (str): ``api/jobs/<str:pk>/`` or ``/api/jobs/{id}/``.

  Returns:
    str: ``/api/jobs/{}/``.

  Examples:
    >>> _normal_path("api/jobs/<str:pk>/") == _normal_path("/api/jobs/{id}/")
    True
  """
  path = "/" + path.lstrip("/")
  return re.sub(r"\{[^}]*\}", "{}", re.sub(r"<[^>]*>", "{}", path))


def to_json_schema(node: Any, doc: dict, _stack: tuple[str, ...] = ()) -> Any:
  """Inline ``$ref`` targets and map OpenAPI 3.0 ``nullable`` to JSON Schema.

  Args:
    node (Any): OpenAPI schema fragment.
    doc (dict): Whole OpenAPI document (``$ref`` targets).
    _stack (tuple[str, ...]): ``$ref`` chain being expanded; a cycle
      becomes the accept-anything schema ``{}``.

  Returns:
    Any: Plain JSON Schema fragment.

  Examples:
    >>> to_json_schema({"type": "string", "nullable": True}, {})
    {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
  """
  if isinstance(node, list):
    return [to_json_schema(item, doc, _stack) for item in node]
  if not isinstance(node, dict):
    return node
  if "$ref" in node:
    ref = node["$ref"]
    if ref in _stack:
      return {}
    target: Any = doc
    for part in ref.lstrip("#/").split("/"):
      target = target[part]
    resolved = to_json_schema(target, doc, (*_stack, ref))
    rest = {k: v for k, v in node.items() if k != "$ref"}
    if not rest:
      return resolved
    return to_json_schema({"allOf": [resolved], **rest}, doc, _stack)
  out = {
    k: to_json_schema(v, doc, _stack)
    for k, v in node.items()
    if k != "nullable"
  }
  if node.get("nullable"):
    return {"anyOf": [out, {"type": "null"}]}
  return out


def response_schema(doc: dict, template: str, method: str, status: int) -> Any:
  """Return the JSON Schema of one documented response, if any.

  Args:
    doc (dict): OpenAPI document.
    template (str): Route template.
    method (str): HTTP method.
    status (int): Response status.

  Returns:
    Any: JSON Schema, or None when the path, method, status or JSON content
    is undocumented.

  Examples:
    >>> response_schema(load_openapi(), "api/session/", "GET", 200)["type"]
    'object'
  """
  want = _normal_path(template)
  for path, item in (doc.get("paths") or {}).items():
    if _normal_path(path) != want:
      continue
    responses = (item.get(method.lower()) or {}).get("responses") or {}
    content = (responses.get(str(status)) or {}).get("content") or {}
    media = content.get("application/json") or {}
    if "schema" in media:
      return to_json_schema(media["schema"], doc)
  return None


def schema_errors(schema: Any, body: Any, limit: int = 5) -> list[str]:
  """Validate ``body`` against ``schema`` and return readable errors.

  Args:
    schema (Any): JSON Schema.
    body (Any): Parsed JSON body.
    limit (int): Maximum messages returned.

  Returns:
    list[str]: ``<json path>: <message>`` strings; empty when valid.

  Examples:
    >>> schema_errors({"type": "object", "required": ["a"]}, {})
    ["$: 'a' is a required property"]
  """
  import jsonschema

  validator = jsonschema.Draft7Validator(schema)
  errors = sorted(validator.iter_errors(body), key=lambda e: list(e.path))
  return [f"{e.json_path}: {e.message}" for e in errors[:limit]]


def concrete_paths(target: Target) -> dict[str, str]:
  """Return one concrete GET path per template from the route catalog.

  Args:
    target (Target): Sampled job (or ``PLACEHOLDER`` for anonymous).

  Returns:
    dict[str, str]: Template to path (first GET spec per template), with
    ``PATH_OVERRIDES`` and the sampled schema type applied.

  Examples:
    >>> concrete_paths(PLACEHOLDER)["api/jobs/<str:pk>/"]
    '/api/jobs/0/'
  """
  specs = helpers.route_catalog().build_pipeline_http_endpoint_specs(
    jid=target.jid,
    username=target.username,
    fqdn=target.fqdn,
    time_gte_iso=f"{target.day}T00:00:00",
    time_lte_iso=f"{target.day}T23:59:59",
  )
  paths: dict[str, str] = {}
  for spec in specs:
    if spec.method == "GET":
      paths.setdefault(spec.route_template, spec.path)
  paths.update(PATH_OVERRIDES)
  paths["api/jobs/<str:jid>/<str:type_name>/"] = (
    f"/api/jobs/{target.jid}/{target.type_name}/"
  )
  return paths


def _expected_ok(template: str, role: str, target: Target) -> frozenset[int]:
  """Return the acceptable statuses of an allowed GET for ``role``.

  Args:
    template (str): Route template.
    role (str): ``nonstaff`` or ``operator``.
    target (Target): Sampled job.

  Returns:
    frozenset[int]: Acceptable statuses. Non-staff may get 403 on a job
    outside its accounts (strict scope is ``ACCESS-OBJECT-SCOPE``); plots
    may still be generating (202); readiness may be 503.

  Examples:
    >>> sorted(_expected_ok("api/jobs/<str:pk>/", "nonstaff", PLACEHOLDER))
    [200, 403]
  """
  ok = {200}
  if template == "api/jobs/<str:pk>/plots/":
    ok.add(202)
  if (
    template == "api/jobs/<str:jid>/<str:type_name>/" and not target.type_known
  ):
    ok.add(404)
  if template == "api/health/ready/":
    ok.add(503)
  if role == "nonstaff" and template in (
    "api/jobs/<str:pk>/",
    "api/jobs/<str:pk>/plots/",
    "api/jobs/<str:jid>/<str:type_name>/",
  ):
    ok.add(403)
  return frozenset(ok)


def anon_probes(paths: dict[str, str]) -> list[Probe]:
  """Build the anonymous matrix: every API template plus root redirects.

  Args:
    paths (dict[str, str]): ``concrete_paths`` output.

  Returns:
    list[Probe]: Public routes 200; authenticated and staff routes 401
    with ``login_url``; root redirects 302 to their SPA path; POST routes
    refused (401/403) before any side effect.

  Examples:
    >>> [
    ...   p.expect
    ...   for p in anon_probes(concrete_paths(PLACEHOLDER))
    ...   if p.template == "api/home/"
    ... ]
    [frozenset({401})]
  """
  probes = []
  for template, access in ROUTE_ACCESS.items():
    public = access == "public"
    probes.append(
      Probe(
        template,
        "GET",
        paths[template],
        frozenset({200} if public else {401}),
        json_body=template != "api/schema/",
        login_url=not public,
      )
    )
  for template, location in ROOT_REDIRECTS.items():
    probes.append(
      Probe(
        template,
        "GET",
        "/" + template,
        frozenset({301, 302}),
        json_body=False,
        location=location,
      )
    )
  for template in POST_ROUTES:
    body = CLIENT_ERROR_REPORT if template == "api/client-error/" else None
    probes.append(
      Probe(
        template,
        "POST",
        "/" + template,
        frozenset({401, 403}),
        body=body,
      )
    )
  return probes


def role_probes(
  paths: dict[str, str], role: str, target: Target, levels: frozenset[str]
) -> list[Probe]:
  """Build the allowed-GET matrix of a signed-in role.

  Args:
    paths (dict[str, str]): ``concrete_paths`` output.
    role (str): ``nonstaff`` or ``operator``.
    target (Target): Sampled job.
    levels (frozenset[str]): ``ROUTE_ACCESS`` levels the role may read.

  Returns:
    list[Probe]: One probe per template in ``levels``.

  Examples:
    >>> len(
    ...   role_probes(
    ...     concrete_paths(PLACEHOLDER),
    ...     "nonstaff",
    ...     PLACEHOLDER,
    ...     frozenset({"public", "auth"}),
    ...   )
    ... )
    13
  """
  return [
    Probe(
      template,
      "GET",
      paths[template],
      _expected_ok(template, role, target),
      json_body=template != "api/schema/",
      expensive=template in EXPENSIVE_TEMPLATES,
    )
    for template, access in ROUTE_ACCESS.items()
    if access in levels
  ]


def route_specific(
  template: str, role: str, status: int, body: Any
) -> tuple[list[str], list[Finding]]:
  """Apply the per-route payload assertions beyond status and shape.

  Args:
    template (str): Route template.
    role (str): Role.
    status (int): Status.
    body (Any): Parsed JSON body (None when not JSON).

  Returns:
    tuple[list[str], list[Finding]]: ``(problems, side findings)``:
    non-staff ``/api/session/`` must not carry ``build`` and staff without
    it gives ``H1-ABSENT``; ``/api/user-api-key/`` must not mint
    (``raw_key`` null); readiness carries a ``checks`` list and a 503
    gives ``API-HEALTH-READY`` (warn) naming the failing checks; non-staff
    payloads carry no staff-only keys.

  Examples:
    >>> route_specific("api/session/", "nonstaff", 200, {"build": {}})[0]
    ['non-staff /api/session/ exposes build identity']
  """
  problems: list[str] = []
  side: list[Finding] = []
  if not isinstance(body, dict):
    return problems, side
  if template == "api/health/ready/" and status in (200, 503):
    checks = body.get("checks")
    if not isinstance(checks, list):
      problems.append("readiness body has no checks list")
    elif status == 503:
      down = [
        str(c.get("name"))
        for c in checks
        if isinstance(c, dict) and not c.get("ok")
      ]
      side.append(
        Finding(
          id="API-HEALTH-READY",
          severity="warn",
          layer="api",
          why_live="edge",
          message=f"readiness 503: failing checks {down}",
          http_status=503,
          actual=checks,
        )
      )
  if status >= 300:
    return problems, side
  if template == "api/session/":
    if role == "nonstaff" and "build" in body:
      problems.append("non-staff /api/session/ exposes build identity")
    if role == "operator" and "build" not in body:
      side.append(
        Finding(
          id="H1-ABSENT",
          severity="info",
          layer="deploy",
          why_live="deploy-skew",
          message="staff /api/session/ has no build block (H1 not deployed)",
        )
      )
  if template == "api/user-api-key/" and body.get("raw_key"):
    problems.append("GET /api/user-api-key/ minted a new key (raw_key set)")
  if role == "nonstaff":
    leaked = find_staff_keys(body)
    if leaked:
      problems.append(f"non-staff payload carries staff-only keys {leaked}")
  return problems, side


def evaluate(
  probe: Probe, role: str, resp: SmokeResponse, doc: dict | None
) -> Outcome:
  """Check one answer against its probe, the OpenAPI shape and route rules.

  Args:
    probe (Probe): What was expected.
    role (str): Role that sent it.
    resp (SmokeResponse): Answer.
    doc (dict | None): OpenAPI document; shape checks are skipped when None.

  Returns:
    Outcome: Verdict, reasons and side findings.

  Examples:
    >>> evaluate(
    ...   Probe("x", "GET", "/x", frozenset({200}), json_body=False),
    ...   "anon",
    ...   SmokeResponse(200, {}, "", "/x", 1.0, None, False, None),
    ...   None,
    ... ).ok
    True
  """
  out = Outcome()
  if resp.status not in probe.expect:
    out.fail(f"HTTP {resp.status} not in {sorted(probe.expect)}")
  body = auth.json_or_none(resp)
  content_type = resp.headers.get("Content-Type", "").lower()
  if probe.json_body and resp.status not in (204, 301, 302):
    if "application/json" not in content_type:
      out.fail(f"content type {content_type!r} is not application/json")
  if probe.location is not None:
    got = re.sub(r"^https?://[^/]+", "", resp.headers.get("Location", ""))
    if got.split("?")[0] != probe.location:
      out.fail(f"Location {got!r} is not {probe.location!r}")
  if probe.login_url and resp.status == 401:
    if not isinstance(body, dict) or body.get("login_url") != LOGIN_URL:
      out.fail(f"401 body lacks login_url {LOGIN_URL!r}")
  if doc is not None and body is not None and resp.status != 204:
    schema = response_schema(doc, probe.template, probe.method, resp.status)
    if schema is not None:
      for err in schema_errors(schema, body):
        out.fail(f"shape: {err}")
  problems, side = route_specific(probe.template, role, resp.status, body)
  for problem in problems:
    out.fail(problem)
  out.info.extend(side)
  return out


def send_probe(ctx: RunContext, role: str, probe: Probe) -> SmokeResponse:
  """Send one probe as ``role`` (session-expiry aware for key roles).

  Args:
    ctx (RunContext): Run context.
    role (str): Role.
    probe (Probe): Request to send.

  Returns:
    SmokeResponse: The answer.

  Examples:
    >>> send_probe(ctx, "anon", anon_probes(paths)[0])  # doctest: +SKIP
  """
  headers = auth.csrf_headers(ctx.client_for(role)) if probe.csrf else None
  return auth.request_as(
    ctx,
    role,
    probe.method,
    probe.path,
    headers=headers,
    json=probe.body,
    expensive=probe.expensive,
  )


def run_matrix(
  ctx: RunContext,
  check_id: str,
  role: str,
  probes: list[Probe],
  *,
  layer: str = "api",
) -> Iterator[Finding]:
  """Send every probe and yield one finding per probe plus side findings.

  Args:
    ctx (RunContext): Run context.
    check_id (str): Finding id.
    role (str): Role.
    probes (list[Probe]): Matrix.
    layer (str): Layer of the per-probe findings.

  Yields:
    Finding: Per-probe verdicts (``info``/``fail``), side findings, a
    ``LOAD-BUDGET-ROUTE`` for an Admin Monitor section answer past its
    section budget, and one ``API-SHAPE`` ``skipped`` when the OpenAPI
    document cannot be loaded.

  Examples:
    >>> list(run_matrix(ctx, "API-ANON-MATRIX", "anon", []))  # doctest: +SKIP
  """
  doc = shape_doc()
  if doc is None:
    yield Finding(
      id="API-SHAPE",
      severity="skipped",
      layer="api",
      why_live="deploy-skew",
      message="openapi.yaml or jsonschema unavailable; shapes not checked",
    )
  for probe in probes:
    resp = send_probe(ctx, role, probe)
    out = evaluate(probe, role, resp, doc)
    finding = http_finding(
      check_id,
      resp,
      role=role,
      ok=out.ok,
      message=(
        f"{probe.method} {probe.template or '/'}: "
        + ("; ".join(out.problems) if out.problems else "as expected")
      ),
      expected=sorted(probe.expect),
      method=probe.method,
      layer=layer,
      excerpt=probe.template != "api/user-api-key/",
    )
    finding.covers = [probe.template]
    yield finding
    yield from out.info
    budget = admin_section_budget_finding(
      ctx.budgets, resp.url, resp.elapsed_ms, role
    )
    if budget is not None:
      yield budget


def shape_doc() -> dict | None:
  """Return the OpenAPI document, or None when shapes cannot be checked.

  Returns:
    dict | None: Parsed document; None when the file, PyYAML or jsonschema
    is missing.

  Examples:
    >>> isinstance(shape_doc(), dict)
    True
  """
  try:
    import jsonschema  # noqa: F401

    return load_openapi()
  except ImportError, OSError:
    return None


def _memo(ctx: RunContext) -> dict:
  """Return the per-run memo dict.

  Args:
    ctx (RunContext): Run context.

  Returns:
    dict: Memo for this context (dropped with it).

  Examples:
    >>> _memo(ctx)  # doctest: +SKIP
    {}
  """
  return _CTX_CACHE.setdefault(ctx, {})


def home_payload(ctx: RunContext, role: str) -> dict | None:
  """Fetch ``/api/home/`` once per run.

  Args:
    ctx (RunContext): Run context.
    role (str): Signed-in role to ask as.

  Returns:
    dict | None: Home JSON, or None when it did not answer 200 JSON.

  Examples:
    >>> home_payload(ctx, "nonstaff")  # doctest: +SKIP
  """
  memo = _memo(ctx)
  if "home" not in memo:
    resp = auth.request_as(ctx, role, "GET", "/api/home/")
    body = auth.json_or_none(resp)
    memo["home"] = (
      body if resp.status == 200 and isinstance(body, dict) else None
    )
  return memo["home"]


def known_days(home: dict | None) -> list[str]:
  """Flatten ``date_list`` of ``/api/home/`` into days, newest first.

  Args:
    home (dict | None): Home JSON (``date_list`` is
      ``[[YYYY-MM, [[YYYY-MM-DD, D], ...]], ...]``, months newest first).

  Returns:
    list[str]: ``YYYY-MM-DD`` strings, newest first.

  Examples:
    >>> known_days(
    ...   {
    ...     "date_list": [
    ...       ["2026-11", [["2026-11-01", "1"], ["2026-11-29", "29"]]],
    ...       ["2026-10", [["2026-10-05", "5"]]],
    ...     ]
    ...   }
    ... )
    ['2026-11-29', '2026-11-01', '2026-10-05']
  """
  days = []
  for entry in (home or {}).get("date_list") or []:
    if isinstance(entry, list | tuple) and len(entry) == 2:
      days.extend(
        str(d[0]) for d in entry[1] if isinstance(d, list | tuple) and d
      )
  return sorted(set(days), reverse=True)


def sample_target(ctx: RunContext, role: str) -> Target | None:
  """Return the sampled job for job-scoped paths, deriving one if needed.

  Uses the sampler's first job; without samples, asks ``/api/home/`` for
  the newest day and takes the first job of ``/api/jobs/`` on that day.

  Args:
    ctx (RunContext): Run context.
    role (str): Signed-in role used to derive the job.

  Returns:
    Target | None: Job target, or None when no job could be found.

  Examples:
    >>> sample_target(ctx, "operator")  # doctest: +SKIP
  """
  memo = _memo(ctx)
  if ("target", role) in memo:
    return memo[("target", role)]
  target = None
  jobs = ctx.samples.jobs if ctx.samples is not None else []
  if jobs:
    job = jobs[0]
    target = Target(
      job.jid,
      job.user,
      job.hosts[0] if job.hosts else "none.invalid",
      job.day,
      job.schema_types[0] if job.schema_types else "cpu",
      bool(job.schema_types),
    )
  else:
    days = known_days(home_payload(ctx, role))
    if days:
      resp = auth.request_as(
        ctx,
        role,
        "GET",
        "/api/jobs/",
        params={"end_time__date": days[0]},
        expensive=True,
      )
      body = auth.json_or_none(resp)
      rows = body.get("job_list") if isinstance(body, dict) else None
      if resp.status == 200 and rows:
        row = rows[0]
        hosts = row.get("host_list") or []
        target = Target(
          str(row.get("jid")),
          str(row.get("username") or ""),
          str(hosts[0]) if hosts else "none.invalid",
          days[0],
        )
  memo[("target", role)] = target
  return target


def _no_target(check_id: str, templates: list[str]) -> Finding:
  """Build the ``skipped`` finding for job routes with no sampled job.

  Args:
    check_id (str): Finding id.
    templates (list[str]): Templates not exercised.

  Returns:
    Finding: ``skipped`` finding covering them.

  Examples:
    >>> _no_target("X", ["api/host_plot/"]).severity
    'skipped'
  """
  return Finding(
    id=check_id,
    severity="skipped",
    layer="api",
    why_live="real-data",
    message="no sampled job; job-scoped routes not exercised",
    covers=list(templates),
  )


def signed_in_matrix(
  ctx: RunContext, check_id: str, role: str, levels: frozenset[str]
) -> Iterator[Finding]:
  """Run the allowed-GET matrix of a signed-in role.

  Args:
    ctx (RunContext): Run context.
    check_id (str): Finding id.
    role (str): ``nonstaff`` or ``operator``.
    levels (frozenset[str]): Access levels the role may read.

  Yields:
    Finding: Matrix findings; one ``skipped`` for job routes without a
    sampled job.

  Examples:
    >>> list(
    ...   signed_in_matrix(ctx, "X", "nonstaff", frozenset({"auth"}))
    ... )  # doctest: +SKIP
  """
  target = sample_target(ctx, role)
  probes = role_probes(
    concrete_paths(target or PLACEHOLDER), role, target or PLACEHOLDER, levels
  )
  if target is None:
    skipped = [p.template for p in probes if p.template in JOB_TEMPLATES]
    probes = [p for p in probes if p.template not in JOB_TEMPLATES]
    yield _no_target(check_id, skipped)
  yield from run_matrix(ctx, check_id, role, probes)


@check(
  "API-ANON-MATRIX",
  layer="api",
  why_live="real-auth",
  covers_routes=(*ROUTE_ACCESS, *ROOT_REDIRECTS, *POST_ROUTES),
  order=20,
)
def api_anon_matrix(ctx: RunContext) -> Iterator[Finding]:
  """Every API template, root redirect and POST route as anonymous.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict per request.

  Examples:
    >>> list(api_anon_matrix(ctx))  # doctest: +SKIP
  """
  yield from run_matrix(
    ctx, "API-ANON-MATRIX", "anon", anon_probes(concrete_paths(PLACEHOLDER))
  )


@check(
  "API-NONSTAFF-MATRIX",
  layer="api",
  why_live="real-auth",
  needs_roles=("nonstaff",),
  covers_routes=tuple(
    t for t, a in ROUTE_ACCESS.items() if a in ("public", "auth")
  ),
  order=21,
)
def api_nonstaff_matrix(ctx: RunContext) -> Iterator[Finding]:
  """Public and authenticated GET routes as the non-staff identity.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict per request.

  Examples:
    >>> list(api_nonstaff_matrix(ctx))  # doctest: +SKIP
  """
  yield from signed_in_matrix(
    ctx, "API-NONSTAFF-MATRIX", "nonstaff", frozenset({"public", "auth"})
  )


@check(
  "API-STAFF-MATRIX",
  layer="api",
  why_live="real-auth",
  needs_roles=("operator",),
  staff_only=True,
  covers_routes=tuple(ROUTE_ACCESS),
  order=22,
)
def api_staff_matrix(ctx: RunContext) -> Iterator[Finding]:
  """Every GET API route as the staff operator.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict per request.

  Examples:
    >>> list(api_staff_matrix(ctx))  # doctest: +SKIP
  """
  yield from signed_in_matrix(
    ctx, "API-STAFF-MATRIX", "operator", frozenset({"public", "auth", "staff"})
  )


def power_efficiency_probes() -> list[Probe]:
  """Build one staff GET per ``/api/power_efficiency/`` section.

  Returns:
    list[Probe]: ``POWER_EFFICIENCY_SECTIONS`` over the last
    ``POWER_EFFICIENCY_DAYS`` days, each expecting 200 under the
    expensive-read throttle.

  Examples:
    >>> power_efficiency_probes()[1].path
    '/api/power_efficiency/?days=7&section=energy_efficiency'
  """
  return [
    Probe(
      R_POWER,
      "GET",
      f"/{R_POWER}?days={POWER_EFFICIENCY_DAYS}&section={section}",
      frozenset({200}),
      expensive=True,
    )
    for section in POWER_EFFICIENCY_SECTIONS
  ]


@check(
  "API-POWER-EFFICIENCY-SECTIONS",
  layer="api",
  why_live="real-data",
  needs_roles=("operator",),
  staff_only=True,
  covers_routes=(R_POWER,),
  order=33,
)
def api_power_efficiency_sections(ctx: RunContext) -> Iterator[Finding]:
  """Every Power Usage and Efficiency section as staff: 200, shape, budget.

  Each section body is validated against the deployed OpenAPI schema; a
  response slower than the ``api/power_efficiency/`` budget adds
  ``LOAD-BUDGET-ROUTE``.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict per section plus budget findings.

  Examples:
    >>> list(api_power_efficiency_sections(ctx))  # doctest: +SKIP
  """
  check_id = "API-POWER-EFFICIENCY-SECTIONS"
  probes = power_efficiency_probes()
  for finding in run_matrix(ctx, check_id, "operator", probes):
    yield finding
    if finding.id == check_id and finding.timing_ms is not None:
      budget = budget_finding(
        ctx.budgets,
        "routes",
        R_POWER,
        finding.timing_ms,
        url=finding.url,
        role="operator",
      )
      if budget is not None:
        yield budget


@check(
  "API-400-HOST-PLOT",
  layer="api",
  why_live="real-auth",
  needs_roles=("nonstaff",),
  covers_routes=("api/host_plot/",),
  order=23,
)
def api_400_host_plot(ctx: RunContext) -> Iterator[Finding]:
  """``host_plot`` without ``host`` must answer 400 JSON.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(api_400_host_plot(ctx))  # doctest: +SKIP
  """
  resp = auth.request_as(ctx, "nonstaff", "GET", "/api/host_plot/")
  body = auth.json_or_none(resp)
  ok = resp.status == 400 and isinstance(body, dict) and "error" in body
  yield http_finding(
    "API-400-HOST-PLOT",
    resp,
    role="nonstaff",
    ok=ok,
    message="host_plot without host answers 400 with an error",
    expected=400,
  )


@check(
  "API-405-EDGE",
  layer="api",
  why_live="edge",
  covers_routes=("",),
  order=24,
)
def api_405_edge(ctx: RunContext) -> Iterator[Finding]:
  """A POST to the GET-only root must get the nginx 405.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(api_405_edge(ctx))  # doctest: +SKIP
  """
  resp = ctx.client_for("anon").request("POST", "/")
  yield http_finding(
    "API-405-EDGE",
    resp,
    role="anon",
    ok=resp.status == 405,
    message="POST / is refused at the edge with 405",
    expected=405,
    method="POST",
    why_live="edge",
  )


@check("API-NGINX-404", layer="api", why_live="edge", order=25)
def api_nginx_404(ctx: RunContext) -> Iterator[Finding]:
  """An unknown ``/api/`` path must get the nginx 404 (allowlist).

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(api_nginx_404(ctx))  # doctest: +SKIP
  """
  resp = ctx.client_for("anon").get("/api/nope/")
  yield http_finding(
    "API-NGINX-404",
    resp,
    role="anon",
    ok=is_nginx_404(resp),
    message="unknown /api/ path is stopped by the nginx allowlist (non-JSON "
    "404)",
    expected="404 from nginx",
    why_live="edge",
  )


@check(
  "API-JOB-404",
  layer="api",
  why_live="real-data",
  needs_roles=("nonstaff",),
  covers_routes=("api/jobs/<str:pk>/",),
  order=26,
)
def api_job_404(ctx: RunContext) -> Iterator[Finding]:
  """A missing job id must answer the Django JSON 404.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(api_job_404(ctx))  # doctest: +SKIP
  """
  resp = auth.request_as(
    ctx, "nonstaff", "GET", f"/api/jobs/{MISSING_JID}/", expensive=True
  )
  body = auth.json_or_none(resp)
  yield http_finding(
    "API-JOB-404",
    resp,
    role="nonstaff",
    ok=resp.status == 404 and isinstance(body, dict),
    message="missing job answers JSON 404",
    expected=404,
    why_live="real-data",
  )


def _job_list_for_day(ctx: RunContext, day: str) -> SmokeResponse:
  """Request the job list of one day as non-staff.

  Args:
    ctx (RunContext): Run context.
    day (str): ``YYYY-MM-DD``.

  Returns:
    SmokeResponse: The answer.

  Examples:
    >>> _job_list_for_day(ctx, "2026-11-29")  # doctest: +SKIP
  """
  return auth.request_as(
    ctx,
    "nonstaff",
    "GET",
    "/api/jobs/",
    params={"end_time__date": day},
    expensive=True,
  )


@check(
  "API-JOBLIST-503",
  layer="api",
  why_live="real-data",
  needs_roles=("nonstaff",),
  covers_routes=("api/jobs/",),
  order=27,
)
def api_joblist_503(ctx: RunContext) -> Iterator[Finding]:
  """The newest day's job list must not answer 503 (count failed).

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict, or ``skipped`` without a known day.

  Examples:
    >>> list(api_joblist_503(ctx))  # doctest: +SKIP
  """
  days = known_days(home_payload(ctx, "nonstaff"))
  if not days:
    yield Finding(
      id="API-JOBLIST-503",
      severity="skipped",
      layer="api",
      why_live="real-data",
      message="/api/home/ lists no days",
    )
    return
  resp = _job_list_for_day(ctx, days[0])
  yield http_finding(
    "API-JOBLIST-503",
    resp,
    role="nonstaff",
    ok=resp.status != 503,
    message="job list count succeeded (503 means the DB count failed; "
    "correlate with DB truth)",
    expected="not 503",
    why_live="real-data",
  )


@check(
  "API-JOBLIST-404-KNOWN-DATE",
  layer="api",
  why_live="real-data",
  needs_roles=("nonstaff",),
  covers_routes=("api/jobs/",),
  order=28,
)
def api_joblist_404_known_date(ctx: RunContext) -> Iterator[Finding]:
  """A day listed in ``date_list`` must never answer 404.

  Uses the sampler's days when present, else the oldest known day.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict per day, or ``skipped`` without a known day.

  Examples:
    >>> list(api_joblist_404_known_date(ctx))  # doctest: +SKIP
  """
  known = known_days(home_payload(ctx, "nonstaff"))
  sampled = list(ctx.samples.days) if ctx.samples is not None else []
  days = [d for d in sampled if d in known][:3] or known[-1:]
  if not days:
    yield Finding(
      id="API-JOBLIST-404-KNOWN-DATE",
      severity="skipped",
      layer="api",
      why_live="real-data",
      message="/api/home/ lists no days",
    )
  for day in days:
    resp = _job_list_for_day(ctx, day)
    yield http_finding(
      "API-JOBLIST-404-KNOWN-DATE",
      resp,
      role="nonstaff",
      ok=resp.status != 404,
      message=f"job list for known day {day} does not 404",
      expected="not 404",
      why_live="real-data",
    )


@check(
  "API-HEALTHZ-HIDDEN",
  layer="api",
  why_live="edge",
  covers_routes=("healthz",),
  order=29,
)
def api_healthz_hidden(ctx: RunContext) -> Iterator[Finding]:
  """``/healthz`` is internal-only: through nginx it gets the catch-all 404.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict.

  Examples:
    >>> list(api_healthz_hidden(ctx))  # doctest: +SKIP
  """
  resp = ctx.client_for("anon").get("/healthz")
  yield http_finding(
    "API-HEALTHZ-HIDDEN",
    resp,
    role="anon",
    ok=is_nginx_404(resp),
    message="/healthz is not reachable through the proxy",
    expected="404 from nginx",
    why_live="edge",
  )


def separate_test_login_on() -> bool:
  """Read ``separate_test_login`` from the image INI.

  Returns:
    bool: True when the test-login pages are on (not production).

  Examples:
    >>> separate_test_login_on()  # doctest: +SKIP
    False
  """
  import hpcperfstats.dbload.lib.conf_parser as cfg

  return bool(cfg.get_separate_test_login())


@check(
  "API-TEST-LOGIN-HIDDEN",
  layer="api",
  why_live="real-auth",
  covers_routes=("test-login/", "api/test-login/user/"),
  order=30,
)
def api_test_login_hidden(ctx: RunContext) -> Iterator[Finding]:
  """Test-login routes answer 404 while ``separate_test_login`` is off.

  Only GETs are sent; test-login is never used to sign in.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: One verdict per route, or one ``n/a`` when the flag is on.

  Examples:
    >>> list(api_test_login_hidden(ctx))  # doctest: +SKIP
  """
  if separate_test_login_on():
    yield Finding(
      id="API-TEST-LOGIN-HIDDEN",
      severity="n/a",
      layer="api",
      why_live="real-auth",
      message="separate_test_login is on (not a production INI)",
    )
    return
  for path in ("/test-login/", "/api/test-login/user/"):
    resp = ctx.client_for("anon").get(path)
    yield http_finding(
      "API-TEST-LOGIN-HIDDEN",
      resp,
      role="anon",
      ok=resp.status == 404,
      message=f"{path} is hidden in production",
      expected=404,
    )


@check(
  "API-CSP-REPORT",
  layer="api",
  why_live="edge",
  covers_routes=("csp-report/",),
  order=31,
)
def api_csp_report(ctx: RunContext) -> Iterator[Finding]:
  """``/csp-report/`` refuses GET (405) and accepts an empty report (204).

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: Two verdicts.

  Examples:
    >>> list(api_csp_report(ctx))  # doctest: +SKIP
  """
  client = ctx.client_for("anon")
  resp = client.get("/csp-report/")
  yield http_finding(
    "API-CSP-REPORT",
    resp,
    role="anon",
    ok=resp.status == 405,
    message="GET /csp-report/ answers 405",
    expected=405,
    why_live="edge",
  )
  resp = client.request(
    "POST",
    "/csp-report/",
    data="{}",
    headers={"Content-Type": "application/csp-report"},
  )
  yield http_finding(
    "API-CSP-REPORT",
    resp,
    role="anon",
    ok=resp.status == 204,
    message="POST /csp-report/ answers 204",
    expected=204,
    method="POST",
    why_live="edge",
  )


@check(
  "API-SACCT-INGEST-NEVER",
  layer="api",
  why_live="real-auth",
  covers_routes=("api/sacct/ingest/",),
  order=32,
)
def api_sacct_ingest_never(ctx: RunContext) -> Iterator[Finding]:
  """Record that ``api/sacct/ingest/`` is deliberately never called.

  Args:
    ctx (RunContext): Run context (unused; the route writes accounting
      data, so the harness never sends it a request).

  Yields:
    Finding: One ``n/a``.

  Examples:
    >>> next(api_sacct_ingest_never(None)).severity
    'n/a'
  """
  yield Finding(
    id="API-SACCT-INGEST-NEVER",
    severity="n/a",
    layer="api",
    why_live="real-auth",
    message="api/sacct/ingest/ writes accounting data; never called by the "
    "site part (the tools part covers its refusal paths: "
    "TOOLS-SACCT-GEN-NONSTAFF, TOOLS-SACCT-GEN-BAD-KEY)",
  )


@check(
  "API-SIDE-EFFECTS",
  layer="api",
  why_live="real-auth",
  needs_roles=("operator", "nonstaff"),
  staff_only=True,
  covers_routes=(
    "api/cache/invalidate-page/",
    "api/client-error/",
    "api/user-api-key/rotate/",
    "api/admin_monitor/",
  ),
  order=90,
)
def api_side_effects(ctx: RunContext) -> Iterator[Finding]:
  """Side-effect routes, only with ``--allow-writes``.

  Cache invalidation and ``refresh=1`` as staff, one well-formed client
  error report as non-staff. Key rotation is exercised only by
  ``--remint`` (the single ``minted-key`` hand-back per run).

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: ``n/a`` without ``--allow-writes``; else one verdict per call,
    plus a ``LOAD-BUDGET-ROUTE`` when the Admin Monitor refresh is past its
    section budget.

  Examples:
    >>> list(api_side_effects(ctx))  # doctest: +SKIP
  """
  if not ctx.config.allow_writes:
    yield Finding(
      id="API-SIDE-EFFECTS",
      severity="n/a",
      layer="api",
      why_live="real-auth",
      message="side-effect routes need --allow-writes",
    )
    return
  calls = [
    (
      "operator",
      Probe(
        "api/cache/invalidate-page/",
        "POST",
        "/api/cache/invalidate-page/",
        frozenset({200}),
        body={"page_path": "/machine/"},
        csrf=True,
      ),
      "invalidated the /machine/ page cache",
    ),
    (
      "operator",
      Probe(
        "api/admin_monitor/",
        "GET",
        "/api/admin_monitor/?section=cache&refresh=1",
        frozenset({200}),
        expensive=True,
      ),
      "refreshed the admin_monitor cache section",
    ),
    (
      "nonstaff",
      Probe(
        "api/client-error/",
        "POST",
        "/api/client-error/",
        frozenset({204}),
        body=CLIENT_ERROR_REPORT,
        csrf=True,
      ),
      "posted one client-error report",
    ),
  ]
  doc = shape_doc()
  for role, probe, effect in calls:
    ctx.side_effects.append(effect)
    resp = send_probe(ctx, role, probe)
    out = evaluate(probe, role, resp, doc)
    finding = http_finding(
      "API-SIDE-EFFECTS",
      resp,
      role=role,
      ok=out.ok,
      message=f"{probe.method} {probe.template}: "
      + ("; ".join(out.problems) or "as expected"),
      expected=sorted(probe.expect),
      method=probe.method,
    )
    finding.covers = [probe.template]
    yield finding
    budget = admin_section_budget_finding(
      ctx.budgets, resp.url, resp.elapsed_ms, role
    )
    if budget is not None:
      yield budget
  yield Finding(
    id="API-SIDE-EFFECTS",
    severity="info" if ctx.config.remint else "n/a",
    layer="api",
    why_live="real-auth",
    message=(
      "key rotation exercised by --remint in auth bootstrap"
      if ctx.config.remint
      else "key rotation runs only with --remint"
    ),
    covers=["api/user-api-key/rotate/"],
  )

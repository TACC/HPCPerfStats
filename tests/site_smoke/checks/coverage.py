"""Fail-closed coverage gate, route snapshot drift and the image verdict.

Every route template of the deployed urlconf and every ``page_map.json``
view must be covered by at least one registered check; otherwise the run
stops with exit 3 and one ``COVERAGE-UNCOVERED-<x>`` finding per gap.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from site_smoke import helpers
from site_smoke.finding import Finding, HarnessError

if TYPE_CHECKING:
  from site_smoke.config import RunContext
  from site_smoke.registry import Check


def finding_token(name: str) -> str:
  """Turn a route template or view name into an UPPER-KEBAB id token.

  Args:
    name (str): Route template (``api/jobs/<str:pk>/``) or view name.

  Returns:
    str: Upper-case token; ``ROOT`` for the empty template.

  Examples:
    >>> finding_token("api/jobs/<str:pk>/")
    'API-JOBS-STR-PK'
    >>> finding_token("jobList")
    'JOBLIST'
    >>> finding_token("")
    'ROOT'
  """
  token = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").upper()
  return token or "ROOT"


def coverage_gaps(
  route_templates: Iterable[str],
  view_names: Iterable[str],
  checks: Iterable[Check],
) -> tuple[list[str], list[str]]:
  """Return the routes and views no registered check covers.

  Args:
    route_templates (Iterable[str]): Live route templates.
    view_names (Iterable[str]): ``page_map.json`` view names.
    checks (Iterable[Check]): Registered checks.

  Returns:
    tuple[list[str], list[str]]: Sorted uncovered routes and views.

  Examples:
    >>> coverage_gaps(["api/home/"], ["search"], [])
    (['api/home/'], ['search'])
  """
  covered_routes: set[str] = set()
  covered_views: set[str] = set()
  for chk in checks:
    covered_routes.update(chk.covers_routes)
    covered_views.update(chk.covers_views)
  return (
    sorted(set(route_templates) - covered_routes),
    sorted(set(view_names) - covered_views),
  )


def drift_finding(
  live: Iterable[str], expected: Iterable[str]
) -> Finding | None:
  """Return ``ROUTE-SNAPSHOT-DRIFT`` when live and snapshot templates differ.

  Args:
    live (Iterable[str]): Templates of the deployed (image) urlconf.
    expected (Iterable[str]): Checkout ``EXPECTED_ROUTE_TEMPLATES``.

  Returns:
    Finding | None: ``warn`` finding listing both differences, or None.

  Examples:
    >>> drift_finding(["a/"], ["a/"]) is None
    True
    >>> drift_finding(["a/", "b/"], ["a/"]).actual
    {'only_deployed': ['b/'], 'only_checkout': []}
  """
  live_set, expected_set = set(live), set(expected)
  if live_set == expected_set:
    return None
  only_deployed = sorted(live_set - expected_set)
  only_checkout = sorted(expected_set - live_set)
  return Finding(
    id="ROUTE-SNAPSHOT-DRIFT",
    severity="warn",
    layer="deploy",
    why_live="deploy-skew",
    message=(
      "deployed urlconf differs from the checkout snapshot: "
      f"{len(only_deployed)} only deployed, {len(only_checkout)} only in "
      "the checkout"
    ),
    expected=sorted(expected_set),
    actual={"only_deployed": only_deployed, "only_checkout": only_checkout},
    suspect_files=["hpcperfstats/tests/urlconf_route_catalog.py"],
  )


def deploy_image_finding(
  image_match: str, web_image_id: str, containers: Mapping[str, str]
) -> Finding:
  """Return ``DEPLOY-IMAGE`` from the wrapper's smoke-image label verdict.

  Args:
    image_match (str): ``match``, ``mismatch`` or ``unknown``.
    web_image_id (str): Running web container image ID.
    containers (Mapping[str, str]): Discovered container names.

  Returns:
    Finding: ``info`` on match, ``fail`` on mismatch, ``warn`` when unknown.

  Raises:
    ValueError: For any other ``image_match`` value.

  Examples:
    >>> deploy_image_finding("mismatch", "ace83d3d2014ff", {}).severity
    'fail'
  """
  severity = {"match": "info", "mismatch": "fail", "unknown": "warn"}.get(
    image_match
  )
  if severity is None:
    raise ValueError(f"unknown image_match {image_match!r}")
  short = (web_image_id or "unknown")[:12]
  message = {
    "match": f"smoke image built from the running web image {short}",
    "mismatch": (
      f"smoke image label differs from the running web image {short}; "
      "results may not describe the deployed code"
    ),
    "unknown": "wrapper could not compare the smoke and web images",
  }[image_match]
  return Finding(
    id="DEPLOY-IMAGE",
    severity=severity,
    layer="deploy",
    why_live="deploy-skew",
    message=message,
    expected=short,
    actual={"image_match": image_match, "web": containers.get("web")},
  )


def live_route_templates() -> list[str]:
  """Collect route templates from the urlconf of the running Django.

  Returns:
    list[str]: Sorted templates of the image (deployed) urlconf.

  Examples:
    >>> live_route_templates()  # doctest: +SKIP
  """
  return helpers.route_catalog().collect_route_templates()


def coverage_findings(
  ctx: RunContext,
  checks: Mapping[str, Check] | Iterable[Check],
  *,
  live_templates: Iterable[str] | None = None,
) -> list[Finding]:
  """Run the coverage gate and return the drift and image findings.

  Uncovered routes and views are emitted into ``ctx`` as ``fail``
  findings (one per gap) before the gate raises.

  Args:
    ctx (RunContext): Run context (page map, config, emit).
    checks (Mapping[str, Check] | Iterable[Check]): Registered checks.
    live_templates (Iterable[str] | None): Route templates to gate on;
      ``live_route_templates()`` when None.

  Returns:
    list[Finding]: ``ROUTE-SNAPSHOT-DRIFT`` (when drifted) and
    ``DEPLOY-IMAGE``.

  Raises:
    HarnessError: ``COVERAGE-UNCOVERED-<x>`` for the first gap when any
      route or view is uncovered.

  Examples:
    >>> coverage_findings(ctx, load_all_checks())  # doctest: +SKIP
  """
  check_list = list(checks.values() if isinstance(checks, Mapping) else checks)
  live = sorted(
    live_route_templates() if live_templates is None else live_templates
  )
  views = sorted(ctx.page_map.get("views", {}))
  missing_routes, missing_views = coverage_gaps(live, views, check_list)
  gaps = [
    (f"COVERAGE-UNCOVERED-{finding_token(r)}", "route", r)
    for r in missing_routes
  ] + [
    (f"COVERAGE-UNCOVERED-VIEW-{finding_token(v)}", "view", v)
    for v in missing_views
  ]
  for finding_id, kind, name in gaps:
    ctx.emit(
      Finding(
        id=finding_id,
        severity="fail",
        layer="coverage",
        why_live="deploy-skew",
        message=f"no registered check covers {kind} {name!r}",
        expected=f"at least one check with covers_{kind}s containing it",
        actual=None,
        covers=[name],
        suspect_files=["tests/site_smoke/checks"],
      )
    )
  if gaps:
    raise HarnessError(
      gaps[0][0],
      f"{len(gaps)} uncovered: "
      + ", ".join(f"{kind} {name!r}" for _, kind, name in gaps),
    )
  out: list[Finding] = []
  drift = drift_finding(live, helpers.route_catalog().EXPECTED_ROUTE_TEMPLATES)
  if drift is not None:
    out.append(drift)
  cfg = ctx.config
  out.append(
    deploy_image_finding(cfg.image_match, cfg.web_image_id, cfg.containers)
  )
  return out

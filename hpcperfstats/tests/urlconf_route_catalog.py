"""Canonical URL route templates + helpers for drift-safe HTTP smoke tests.

``EXPECTED_ROUTE_TEMPLATES`` must match Django's root URLconf (see
``test_endpoint_route_snapshot``). Pipeline E2E builds concrete requests from
this set so new routes fail CI until the matrix is updated.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote, urlencode

from django.urls import URLPattern, URLResolver, get_resolver

# Snapshot of collect_route_templates(); update when adding URL patterns.
EXPECTED_ROUTE_TEMPLATES: frozenset[str] = frozenset(
  {
    "",
    "admin_monitor/",
    "api-key/",
    "api/admin_monitor/",
    "api/cache/invalidate-page/",
    "api/client-error/",
    "api/health/ready/",
    "api/home/",
    "api/host_plot/",
    "api/job_monitor/",
    "api/job_monitor/gpu/",
    "api/jobs/",
    "api/jobs/<str:jid>/<str:type_name>/",
    "api/jobs/<str:pk>/",
    "api/jobs/<str:pk>/plots/",
    "api/jobs/filter_options/",
    "api/jobs/histograms/",
    "api/jobs/histograms/batch/",
    "api/power_efficiency/",
    "api/pub/cluster-dashboard/",
    "api/sacct/ingest/",
    "api/schema/",
    "api/session/",
    "api/session/drop-staff/",
    "api/test-login/user/",
    "api/user-api-key/",
    "api/user-api-key/rotate/",
    "csp-report/",
    "healthz",
    "login/",
    "login_prompt",
    "test-login/",
    "logout/",
    "oauth_callback/",
  }
)


def collect_route_templates(urlpatterns=None, prefix=""):
  if urlpatterns is None:
    urlpatterns = get_resolver().url_patterns
  out = []
  for p in urlpatterns:
    if isinstance(p, URLResolver):
      out.extend(
        collect_route_templates(
          p.url_patterns,
          prefix + str(p.pattern),
        )
      )
    elif isinstance(p, URLPattern):
      out.append(prefix + str(p.pattern))
  return sorted(set(out))


@dataclass(frozen=True)
class PipelineHttpEndpointSpec:
  """One HTTP check derived from a resolver template."""

  route_template: str
  method: str
  path: str
  ok_status_min: int
  ok_status_max: int
  content_type_substring: str | None
  use_playwright_page_goto: bool
  csrf_post: bool = False
  post_data: str | None = None
  extra_headers: dict | None = None


def build_pipeline_http_endpoint_specs(
  *,
  jid: str,
  username: str,
  fqdn: str,
  time_gte_iso: str,
  time_lte_iso: str,
) -> list[PipelineHttpEndpointSpec]:
  """Concrete URLs for every entry in ``EXPECTED_ROUTE_TEMPLATES``.

  Raises ``ValueError`` if a template is not mapped - forces matrix updates
  when the URLconf gains patterns.
  """
  host_q = urlencode(
    {
      "host": fqdn,
      "end_time__gte": time_gte_iso,
      "end_time__lte": time_lte_iso,
    }
  )
  user_q = quote(username, safe="")

  specs: list[PipelineHttpEndpointSpec] = []
  by_template: dict[str, list[PipelineHttpEndpointSpec]] = {}

  def add(spec: PipelineHttpEndpointSpec):
    by_template.setdefault(spec.route_template, []).append(spec)
    specs.append(spec)

  # Playwright page navigation (HTML / redirects)
  add(PipelineHttpEndpointSpec("", "GET", "/", 200, 399, None, True))
  add(
    PipelineHttpEndpointSpec(
      "admin_monitor/",
      "GET",
      "/admin_monitor/",
      200,
      399,
      "text/html",
      True,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api-key/", "GET", "/api-key/", 200, 399, "text/html", True
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "csp-report/", "GET", "/csp-report/", 405, 405, None, True
    )
  )
  # Internal liveness probe: no nginx location, so through the proxy (the
  # matrix base URL) the catch-all answers 404. In-container clients get 200.
  add(
    PipelineHttpEndpointSpec("healthz", "GET", "/healthz", 404, 404, None, True)
  )
  add(
    PipelineHttpEndpointSpec("login/", "GET", "/login/", 200, 499, None, True)
  )
  add(
    PipelineHttpEndpointSpec(
      "test-login/", "GET", "/test-login/", 404, 404, None, True
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "login_prompt", "GET", "/login_prompt", 200, 499, None, True
    )
  )
  add(
    PipelineHttpEndpointSpec("logout/", "GET", "/logout/", 200, 399, None, True)
  )
  add(
    PipelineHttpEndpointSpec(
      "oauth_callback/", "GET", "/oauth_callback/", 200, 399, None, True
    )
  )

  # APIRequestContext (JSON / API)
  add(
    PipelineHttpEndpointSpec(
      "api/home/",
      "GET",
      "/api/home/",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/jobs/",
      "GET",
      "/api/jobs/",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/jobs/filter_options/",
      "GET",
      "/api/jobs/filter_options/",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/jobs/histograms/",
      "GET",
      "/api/jobs/histograms/?group=metric&metric=runtime",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/jobs/histograms/batch/",
      "GET",
      "/api/jobs/histograms/batch/?metrics=runtime",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/schema/", "GET", "/api/schema/", 200, 299, None, False
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/pub/cluster-dashboard/",
      "GET",
      "/api/pub/cluster-dashboard/",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/jobs/<str:pk>/",
      "GET",
      f"/api/jobs/{jid}/",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/jobs/<str:pk>/plots/",
      "GET",
      f"/api/jobs/{jid}/plots/?plot=summary_plot",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/jobs/<str:jid>/<str:type_name>/",
      "GET",
      f"/api/jobs/{jid}/cpu/",
      200,
      499,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/host_plot/",
      "GET",
      "/api/host_plot/?" + host_q,
      200,
      499,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/admin_monitor/",
      "GET",
      "/api/admin_monitor/",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/job_monitor/",
      "GET",
      "/api/job_monitor/",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/job_monitor/gpu/",
      "GET",
      f"/api/job_monitor/gpu/?username={user_q}",
      200,
      299,
      "application/json",
      False,
    )
  )
  # section is required (400 without it); the smallest valid query.
  add(
    PipelineHttpEndpointSpec(
      "api/power_efficiency/",
      "GET",
      "/api/power_efficiency/?days=7&section=summary",
      200,
      299,
      "application/json",
      False,
    )
  )
  # Staff readiness: 503 is a valid answer when a dependency is down.
  add(
    PipelineHttpEndpointSpec(
      "api/health/ready/",
      "GET",
      "/api/health/ready/",
      200,
      503,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/session/",
      "GET",
      "/api/session/",
      200,
      299,
      "application/json",
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/test-login/user/",
      "GET",
      "/api/test-login/user/",
      404,
      404,
      None,
      False,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/user-api-key/",
      "GET",
      "/api/user-api-key/",
      200,
      299,
      "application/json",
      False,
    )
  )

  add(
    PipelineHttpEndpointSpec(
      "csp-report/",
      "POST",
      "/csp-report/",
      204,
      204,
      None,
      False,
      csrf_post=False,
      post_data="{}",
      extra_headers={"Content-Type": "application/json"},
    )
  )

  add(
    PipelineHttpEndpointSpec(
      "api/cache/invalidate-page/",
      "POST",
      "/api/cache/invalidate-page/",
      200,
      299,
      "application/json",
      False,
      csrf_post=True,
      post_data='{"page_path":"/machine/"}',
      extra_headers={"Content-Type": "application/json"},
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/sacct/ingest/",
      "POST",
      "/api/sacct/ingest/?date=2020-01-01",
      200,
      299,
      "application/json",
      False,
      csrf_post=True,
      post_data="",
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/client-error/",
      "POST",
      "/api/client-error/",
      204,
      204,
      None,
      False,
      csrf_post=True,
      post_data=(
        '{"message":"pipeline matrix probe","digest":null,'
        '"path":"/machine/","request_id":null}'
      ),
      extra_headers={"Content-Type": "application/json"},
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/session/drop-staff/",
      "POST",
      "/api/session/drop-staff/",
      200,
      299,
      "application/json",
      False,
      csrf_post=True,
    )
  )
  add(
    PipelineHttpEndpointSpec(
      "api/user-api-key/rotate/",
      "POST",
      "/api/user-api-key/rotate/",
      200,
      299,
      "application/json",
      False,
      csrf_post=True,
    )
  )

  covered = frozenset(by_template.keys())
  if covered != EXPECTED_ROUTE_TEMPLATES:
    raise ValueError(
      "Pipeline HTTP matrix out of sync with EXPECTED_ROUTE_TEMPLATES.\n"
      f"Missing templates (add specs): {sorted(EXPECTED_ROUTE_TEMPLATES - covered)}\n"
      f"Extra templates (remove from EXPECTED or add routes): {sorted(covered - EXPECTED_ROUTE_TEMPLATES)}"
    )
  return specs

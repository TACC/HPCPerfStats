"""Drift guard: root URLconf route templates vs expected set (update when adding paths)."""

from django.urls import get_resolver

from hpcperfstats.tests.urlconf_route_catalog import (
  EXPECTED_ROUTE_TEMPLATES,
  build_pipeline_http_endpoint_specs,
  collect_route_templates,
)


def test_root_urlconf_matches_expected_route_templates():
  live = frozenset(collect_route_templates(get_resolver().url_patterns))
  assert live == EXPECTED_ROUTE_TEMPLATES, (
    "URLconf changed; update EXPECTED_ROUTE_TEMPLATES in "
    "hpcperfstats/tests/urlconf_route_catalog.py and pipeline E2E matrix.\n"
    f"Missing from snapshot: {sorted(live - EXPECTED_ROUTE_TEMPLATES)}\nExtra in snapshot: {sorted(EXPECTED_ROUTE_TEMPLATES - live)}"
  )


def test_pipeline_http_matrix_covers_all_expected_templates():
  """Builder must list every template or raise; used by pipeline Playwright tests."""
  specs = build_pipeline_http_endpoint_specs(
    jid="jid_matrix_smoke",
    username="u",
    fqdn="h.example.com",
    time_gte_iso="2020-01-01T00:00:00+00:00",
    time_lte_iso="2020-01-02T00:00:00+00:00",
  )
  templates = frozenset(s.route_template for s in specs)
  assert templates == EXPECTED_ROUTE_TEMPLATES
  assert specs[-1].path == "/api/user-api-key/rotate/"


def test_internal_and_new_h_routes_have_contract_specs():
  """healthz is hidden at the edge; ready may 503; the beacon returns 204."""
  specs = build_pipeline_http_endpoint_specs(
    jid="j",
    username="u",
    fqdn="h.example.com",
    time_gte_iso="2020-01-01T00:00:00+00:00",
    time_lte_iso="2020-01-02T00:00:00+00:00",
  )
  by_template = {s.route_template: s for s in specs}
  healthz = by_template["healthz"]
  assert (healthz.ok_status_min, healthz.ok_status_max) == (404, 404)
  ready = by_template["api/health/ready/"]
  assert (ready.ok_status_min, ready.ok_status_max) == (200, 503)
  beacon = by_template["api/client-error/"]
  assert beacon.method == "POST" and beacon.csrf_post
  assert (beacon.ok_status_min, beacon.ok_status_max) == (204, 204)
  # The beacon must run while the session is still authenticated, before
  # drop-staff and key rotation change it.
  paths = [s.path for s in specs]
  assert paths.index("/api/client-error/") < paths.index(
    "/api/session/drop-staff/"
  )

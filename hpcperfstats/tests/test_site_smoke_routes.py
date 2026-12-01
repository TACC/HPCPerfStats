"""site_smoke coverage gate, route snapshot drift, DEPLOY-IMAGE, settings."""

from __future__ import annotations

import pytest
from django.urls import path

from hpcperfstats.tests.site_smoke_import import make_ctx
from hpcperfstats.tests.urlconf_route_catalog import (
  EXPECTED_ROUTE_TEMPLATES,
  collect_route_templates,
)

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import helpers, registry
from site_smoke.checks import coverage
from site_smoke.finding import HarnessError
from site_smoke.smoke_settings import (
  POSTGRES_ENGINE,
  READ_ONLY_PG_OPTIONS,
  with_read_only_options,
)
# isort: on


def _covering_registry(routes, views):
  reg: dict = {}
  registry.check(
    "ALL-COVER",
    layer="api",
    why_live="real-data",
    covers_routes=tuple(routes),
    covers_views=tuple(views),
    registry=reg,
  )(lambda ctx: [])
  return reg


def _view(request):
  return None


def test_fake_route_fails_coverage_gate(tmp_path):
  ctx = make_ctx(tmp_path)
  views = list(ctx.page_map["views"])
  reg = _covering_registry(EXPECTED_ROUTE_TEMPLATES, views)
  fake_urlconf = [path("api/smoke-fake/<str:x>/", _view)]
  live = sorted(EXPECTED_ROUTE_TEMPLATES) + collect_route_templates(
    fake_urlconf
  )
  with pytest.raises(HarnessError) as err:
    coverage.coverage_findings(ctx, reg, live_templates=live)
  assert err.value.finding_id == "COVERAGE-UNCOVERED-API-SMOKE-FAKE-STR-X"
  gap = [f for f in ctx.findings if f.layer == "coverage"]
  assert [(f.id, f.severity, f.covers) for f in gap] == [
    (
      "COVERAGE-UNCOVERED-API-SMOKE-FAKE-STR-X",
      "fail",
      ["api/smoke-fake/<str:x>/"],
    )
  ]


def test_uncovered_view_fails_gate(tmp_path):
  ctx = make_ctx(tmp_path)
  views = [v for v in ctx.page_map["views"] if v != "hostDetail"]
  reg = _covering_registry(EXPECTED_ROUTE_TEMPLATES, views)
  with pytest.raises(HarnessError) as err:
    coverage.coverage_findings(
      ctx, reg, live_templates=EXPECTED_ROUTE_TEMPLATES
    )
  assert err.value.finding_id == "COVERAGE-UNCOVERED-VIEW-HOSTDETAIL"


def test_full_coverage_with_live_urlconf_returns_image_finding(tmp_path):
  ctx = make_ctx(tmp_path)
  live = coverage.live_route_templates()
  reg = _covering_registry(live, ctx.page_map["views"])
  out = coverage.coverage_findings(ctx, reg)
  ids = [f.id for f in out]
  assert ids[-1] == "DEPLOY-IMAGE"
  assert ("ROUTE-SNAPSHOT-DRIFT" in ids) == (
    set(live) != set(EXPECTED_ROUTE_TEMPLATES)
  )
  assert not [f for f in ctx.findings if f.layer == "coverage"]


def test_route_snapshot_drift_warns_with_both_sides(tmp_path):
  ctx = make_ctx(tmp_path)
  live = (set(EXPECTED_ROUTE_TEMPLATES) - {"csp-report/"}) | {"api/new/"}
  reg = _covering_registry(live, ctx.page_map["views"])
  out = coverage.coverage_findings(ctx, reg, live_templates=live)
  drift = next(f for f in out if f.id == "ROUTE-SNAPSHOT-DRIFT")
  assert drift.severity == "warn" and drift.why_live == "deploy-skew"
  assert drift.actual == {
    "only_deployed": ["api/new/"],
    "only_checkout": ["csp-report/"],
  }


@pytest.mark.parametrize(
  ("match", "severity"),
  [("match", "info"), ("mismatch", "fail"), ("unknown", "warn")],
)
def test_deploy_image_severity(tmp_path, match, severity):
  ctx = make_ctx(tmp_path, image_match=match)
  reg = _covering_registry(EXPECTED_ROUTE_TEMPLATES, ctx.page_map["views"])
  out = coverage.coverage_findings(
    ctx, reg, live_templates=EXPECTED_ROUTE_TEMPLATES
  )
  image = out[-1]
  assert (image.id, image.severity, image.layer) == (
    "DEPLOY-IMAGE",
    severity,
    "deploy",
  )
  assert image.expected == "ace83d3d2014"


def test_deploy_image_rejects_unknown_verdict():
  with pytest.raises(ValueError):
    coverage.deploy_image_finding("maybe", "x", {})


def test_helpers_fall_back_to_host_package():
  catalog = helpers.route_catalog()
  assert catalog.__name__ == "hpcperfstats.tests.urlconf_route_catalog"
  with pytest.raises(ModuleNotFoundError):
    helpers.import_helper("no_such_helper_module_xyz")


def test_read_only_options_appended_or_created():
  dbs = {
    "default": {
      "ENGINE": POSTGRES_ENGINE,
      "OPTIONS": {
        "application_name": "a",
        "options": "-c statement_timeout=5000",
      },
    },
    "bare": {"ENGINE": POSTGRES_ENGINE},
    "empty_opts": {
      "ENGINE": POSTGRES_ENGINE,
      "OPTIONS": {"application_name": "b"},
    },
    "other": {"ENGINE": "django.db.backends.sqlite3"},
  }
  out = with_read_only_options(dbs)
  assert out["default"]["OPTIONS"]["options"] == (
    f"-c statement_timeout=5000 {READ_ONLY_PG_OPTIONS}"
  )
  assert out["default"]["OPTIONS"]["application_name"] == "a"
  assert out["bare"]["OPTIONS"]["options"] == READ_ONLY_PG_OPTIONS
  assert out["empty_opts"]["OPTIONS"]["options"] == READ_ONLY_PG_OPTIONS
  assert "OPTIONS" not in out["other"]
  assert dbs["default"]["OPTIONS"]["options"] == "-c statement_timeout=5000"
  assert "OPTIONS" not in dbs["bare"]


def test_smoke_settings_module_applies_overlay():
  from site_smoke import smoke_settings

  from hpcperfstats.site.hpcperfstats_site import settings as product

  default = smoke_settings.DATABASES["default"]
  if default["ENGINE"] == POSTGRES_ENGINE:
    assert default["OPTIONS"]["options"].endswith(READ_ONLY_PG_OPTIONS)
  assert smoke_settings.ROOT_URLCONF == product.ROOT_URLCONF
  product_options = product.DATABASES["default"].get("OPTIONS", {})
  assert "default_transaction_read_only" not in product_options.get(
    "options", ""
  )

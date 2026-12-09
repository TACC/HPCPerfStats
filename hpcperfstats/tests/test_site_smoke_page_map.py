"""Drift guard: site_smoke page_map.json views vs the SPA routers."""

from __future__ import annotations

import re

from hpcperfstats.tests.site_smoke_import import CHECKOUT_ROOT

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke.config import load_page_map
# isort: on

FRONTEND = CHECKOUT_ROOT / "hpcperfstats" / "site" / "frontend"
ROUTE_PARAMS_TS = FRONTEND / "src" / "utils" / "machine-route-params.ts"
PUB_ROUTE_TSX = (
  FRONTEND / "app" / "pub" / "[[...slug]]" / "pub-route-client.tsx"
)
PUB_VIEWS = {"pubClusterDashboard": "/pub/cluster-dashboard/"}


def _machine_views_from_ts() -> tuple[set[str], set[str]]:
  source = ROUTE_PARAMS_TS.read_text(encoding="utf-8")
  union = re.search(
    r"export type MachineRouteView\s*=(.*?);", source, re.DOTALL
  )
  assert union, "MachineRouteView union not found"
  declared = set(re.findall(r'"([A-Za-z]+)"', union.group(1)))
  body = source[source.index("export function parseMachineSlug") :]
  body = body[: body.index("\n}\n")]
  returned = set(
    re.findall(r'view(?::\s*MachineRouteView)?\s*=\s*"([A-Za-z]+)"', body)
  )
  return declared, returned


def test_ts_parser_extraction_sees_known_views():
  declared, returned = _machine_views_from_ts()
  assert {"search", "jobList", "notFound", "hostDetail"} <= returned
  assert returned == declared


def test_page_map_views_equal_machine_router_views_plus_pub():
  _, returned = _machine_views_from_ts()
  views = load_page_map()["views"]
  machine = {name for name, v in views.items() if v["router"] == "machine"}
  pub = {name for name, v in views.items() if v["router"] == "pub"}
  assert machine == returned
  assert pub == set(PUB_VIEWS)


def test_pub_view_url_matches_pub_router_source():
  source = PUB_ROUTE_TSX.read_text(encoding="utf-8")
  views = load_page_map()["views"]
  for name, path in PUB_VIEWS.items():
    assert path in source
    assert views[name]["example"] == path
    assert views[name]["auth"] == "anon"


def test_every_view_entry_is_complete():
  page_map = load_page_map()
  assert page_map["ready_signal"]["selector"] == "[data-page-state]"
  for name, view in page_map["views"].items():
    assert view["url_patterns"], name
    prefix = "/machine/" if view["router"] == "machine" else "/pub/"
    assert all(p.startswith(prefix) for p in view["url_patterns"]), name
    assert view["example"].startswith(prefix), name
    assert isinstance(view["staff_only"], bool), name
    assert view["expect"] in (
      "render",
      "page_not_found",
      "disabled_in_production",
    ), name
    assert view["ready"]["fallback_selector"], name
    assert view["expected_h1"] is None or isinstance(view["expected_h1"], str)
    assert view["suspect_files"], name
    for rel in view["suspect_files"]:
      assert (CHECKOUT_ROOT / rel).exists(), f"{name}: {rel}"


def test_url_patterns_route_to_their_view_per_parser_rules():
  views = load_page_map()["views"]
  first_segment = {
    "jobs": "jobList",
    "admin_monitor": "adminMonitor",
    "job_monitor": "jobMonitor",
    "power_efficiency": "powerEfficiency",
    "api-key": "pageApiKey",
    "test-login": "pageTestLogin",
  }
  source = ROUTE_PARAMS_TS.read_text(encoding="utf-8")
  for segment, view in first_segment.items():
    assert f'head === "{segment}") view = "{view}"' in source
    assert f"/machine/{segment}/" in views[view]["url_patterns"]
  assert views["notFound"]["expected_h1"] == "Page not found"
  assert views["adminMonitor"]["staff_only"] is True
  assert views["powerEfficiency"]["staff_only"] is True
  assert views["powerEfficiency"]["expected_h1"] == (
    "Power Usage and Efficiency of Computation"
  )

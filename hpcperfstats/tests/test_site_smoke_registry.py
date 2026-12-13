"""site_smoke check registry: decorator, selection, run loop, module loading."""

from __future__ import annotations

import pytest
import requests

from hpcperfstats.tests.site_smoke_import import make_ctx

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import registry
from site_smoke.client import CapExceeded
from site_smoke.config import Secrets
from site_smoke.finding import Finding, HarnessError
# isort: on


def _info(check_id: str) -> Finding:
  return Finding(check_id, "info", "api", "edge", message="ok")


def test_duplicate_check_id_raises_value_error():
  reg: dict = {}
  registry.check("DUP-ONE", layer="api", why_live="edge", registry=reg)(
    lambda ctx: []
  )
  with pytest.raises(ValueError, match="duplicate"):
    registry.check("DUP-ONE", layer="api", why_live="edge", registry=reg)(
      lambda ctx: []
    )


@pytest.mark.parametrize(
  "kwargs",
  [
    {"layer": "nope", "why_live": "edge"},
    {"layer": "api", "why_live": "nope"},
    {"layer": "api", "why_live": "edge", "tiers": ("weekly",)},
    {"layer": "api", "why_live": "edge", "needs_roles": ("root",)},
  ],
)
def test_check_rejects_unknown_enumerations(kwargs):
  with pytest.raises(ValueError):
    registry.check("BAD-ENUM", registry={}, **kwargs)


def test_select_checks_filters_tier_and_sorts_by_order_then_id():
  reg: dict = {}
  registry.check("B", layer="api", why_live="edge", order=5, registry=reg)(
    lambda ctx: []
  )
  registry.check("A", layer="api", why_live="edge", order=5, registry=reg)(
    lambda ctx: []
  )
  registry.check(
    "DEEP-ONLY",
    layer="api",
    why_live="edge",
    tiers=("deep",),
    order=1,
    registry=reg,
  )(lambda ctx: [])
  assert [c.id for c in registry.select_checks(reg, "smoke")] == ["A", "B"]
  assert [c.id for c in registry.select_checks(reg, "deep")] == [
    "DEEP-ONLY",
    "A",
    "B",
  ]


def test_staff_only_is_na_under_non_staff_profile_and_body_not_called(
  tmp_path,
):
  reg: dict = {}
  called = []
  registry.check(
    "STAFF-X",
    layer="access",
    why_live="real-auth",
    staff_only=True,
    registry=reg,
  )(lambda ctx: called.append(1) or [])
  registry.check(
    "OPERATOR-X",
    layer="api",
    why_live="real-auth",
    needs_roles=("operator",),
    registry=reg,
  )(lambda ctx: called.append(2) or [])
  ctx = make_ctx(
    tmp_path, profile="non-staff", secrets=Secrets(operator_key="k")
  )
  registry.run_checks(ctx, reg)
  assert called == []
  assert [(f.id, f.severity) for f in ctx.findings] == [
    ("OPERATOR-X", "n/a"),
    ("STAFF-X", "n/a"),
  ]


def test_staff_only_runs_under_full_profile(tmp_path):
  reg: dict = {}
  registry.check(
    "STAFF-X",
    layer="access",
    why_live="real-auth",
    staff_only=True,
    registry=reg,
  )(lambda ctx: [_info("STAFF-X")])
  ctx = make_ctx(tmp_path)
  registry.run_checks(ctx, reg)
  assert [(f.id, f.severity) for f in ctx.findings] == [("STAFF-X", "info")]


def test_missing_credentials_skip_but_disabled_oauth_is_na(tmp_path):
  reg: dict = {}
  for check_id, role in (
    ("NEED-OP", "operator"),
    ("NEED-NS", "nonstaff"),
    ("NEED-OAUTH", "oauth"),
  ):
    registry.check(
      check_id,
      layer="auth",
      why_live="real-auth",
      needs_roles=(role,),
      registry=reg,
    )(lambda ctx: [])
  ctx = make_ctx(tmp_path)
  registry.run_checks(ctx, reg)
  assert {f.id: f.severity for f in ctx.findings} == {
    "NEED-OP": "skipped",
    "NEED-NS": "skipped",
    "NEED-OAUTH": "skipped",
  }
  ctx = make_ctx(tmp_path, no_oauth=True)
  ctx.minted_key = "m"
  registry.run_checks(ctx, reg)
  severities = {f.id: f.severity for f in ctx.findings}
  assert severities["NEED-OAUTH"] == "n/a"
  assert severities["NEED-NS"] == "info"


def test_run_checks_maps_errors_and_inherits_covers(tmp_path):
  reg: dict = {}

  def network(ctx):
    raise requests.ConnectionError("refused")

  def crash(ctx):
    raise KeyError("boom")

  def capped(ctx):
    raise CapExceeded("cap")

  registry.check(
    "C1-NET",
    layer="api",
    why_live="edge",
    order=1,
    covers_routes=("api/home/",),
    registry=reg,
  )(network)
  registry.check(
    "C2-CRASH", layer="api", why_live="edge", order=2, registry=reg
  )(crash)
  registry.check("C3-CAP", layer="api", why_live="edge", order=3, registry=reg)(
    capped
  )
  registry.check(
    "C4-AFTER", layer="api", why_live="edge", order=4, registry=reg
  )(lambda ctx: [_info("C4-AFTER")])
  ctx = make_ctx(tmp_path)
  registry.run_checks(ctx, reg)
  by_id = {f.id: f for f in ctx.findings}
  assert by_id["C1-NET-NETWORK"].severity == "fail"
  assert by_id["C1-NET-NETWORK"].fault_layer == "api_error"
  assert by_id["C1-NET-NETWORK"].covers == ["api/home/"]
  assert by_id["C2-CRASH-CRASH"].layer == "harness"
  assert by_id["C3-CAP"].severity == "skipped"
  assert by_id["C4-AFTER"].severity == "skipped"
  assert [t["name"] for t in ctx.timings] == ["C1-NET", "C2-CRASH", "C3-CAP"]


def test_harness_error_in_check_propagates(tmp_path):
  reg: dict = {}

  def fatal(ctx):
    raise HarnessError("AUTH-BOOT", "no session")

  registry.check("FATAL", layer="auth", why_live="real-auth", registry=reg)(
    fatal
  )
  with pytest.raises(HarnessError):
    registry.run_checks(make_ctx(tmp_path), reg)


def test_empty_check_records_info_finding(tmp_path):
  reg: dict = {}
  registry.check(
    "QUIET",
    layer="edge",
    why_live="edge",
    covers_views=("search",),
    registry=reg,
  )(lambda ctx: [])
  ctx = make_ctx(tmp_path)
  registry.run_checks(ctx, reg)
  assert [(f.id, f.severity, f.covers) for f in ctx.findings] == [
    ("QUIET", "info", ["search"])
  ]


def test_load_all_checks_fails_closed_on_missing_module(monkeypatch):
  import site_smoke.checks as checks_pkg

  monkeypatch.setattr(checks_pkg, "CHECK_MODULES", ("no_such_module_xyz",))
  with pytest.raises(HarnessError) as err:
    registry.load_all_checks()
  assert err.value.finding_id == "HARNESS-CHECK-MODULE-MISSING"
  assert "site_smoke.checks.no_such_module_xyz" in err.value.message


def test_load_all_checks_imports_listed_modules(monkeypatch):
  import site_smoke.checks as checks_pkg

  monkeypatch.setattr(checks_pkg, "CHECK_MODULES", ("coverage",))
  assert registry.load_all_checks() == registry.REGISTRY


def test_check_modules_contract_list():
  import site_smoke.checks as checks_pkg

  assert checks_pkg.CHECK_MODULES == (
    "auth",
    "api",
    "access",
    "consistency",
    "deploy",
    "quality",
    "browser",
    "a11y",
    "edge",
    "tools",
  )


def test_tools_layer_is_a_finding_and_schema_layer():
  import json

  from site_smoke.finding import LAYERS
  from site_smoke.report import SCHEMA_PATH

  schema = json.loads(SCHEMA_PATH.read_text())
  layer_enum = schema["$defs"]["finding"]["properties"]["layer"]["enum"]
  assert "tools" in LAYERS
  assert list(LAYERS) == layer_enum


def test_every_tools_check_is_in_layer_tools_and_only_those():
  checks = registry.load_all_checks()
  tools_ids = {cid for cid, c in checks.items() if c.layer == "tools"}
  assert tools_ids == {cid for cid in checks if cid.startswith("TOOLS-")}
  assert tools_ids == {
    "TOOLS-INSTALL",
    "TOOLS-JOBSTATS-CPU-JOB",
    "TOOLS-JOBSTATS-GPU-JOB",
    "TOOLS-JOBSTATS-UNKNOWN-JOB",
    "TOOLS-JOBSTATS-BAD-KEY",
    "TOOLS-SACCT-GEN-NONSTAFF",
    "TOOLS-SACCT-GEN-BAD-KEY",
    "TOOLS-SACCT-GEN-FILE",
    "TOOLS-NO-KEY-CACHE",
  }


def test_ids_must_be_upper_kebab():
  with pytest.raises(ValueError, match="UPPER-KEBAB"):
    registry.check("lower-id", layer="api", why_live="edge", registry={})
  with pytest.raises(ValueError, match="UPPER-KEBAB"):
    Finding("bad id", "info", "api", "edge").validate()


def test_invalid_finding_from_check_becomes_crash_finding(tmp_path):
  reg: dict = {}
  registry.check("EMITS-BAD", layer="api", why_live="edge", registry=reg)(
    lambda ctx: [Finding("EMITS-BAD", "pass", "api", "edge")]
  )
  ctx = make_ctx(tmp_path)
  registry.run_checks(ctx, reg)
  assert [(f.id, f.severity, f.layer) for f in ctx.findings] == [
    ("EMITS-BAD-CRASH", "fail", "harness")
  ]


def test_timings_record_the_requests_each_check_spent(tmp_path):
  """Per-check request counts make a cap overrun traceable to its checks."""
  reg: dict = {}

  def spend(n):
    def fn(ctx):
      ctx.limiter.charge(n)
      return []

    return fn

  registry.check("SPEND-THREE", layer="api", why_live="edge", registry=reg)(
    spend(3)
  )
  registry.check("SPEND-NONE", layer="edge", why_live="edge", registry=reg)(
    spend(0)
  )
  ctx = make_ctx(tmp_path)
  registry.run_checks(ctx, reg)
  assert {t["name"]: t["requests"] for t in ctx.timings} == {
    "SPEND-THREE": 3,
    "SPEND-NONE": 0,
  }


def test_network_finding_names_the_request_that_timed_out(tmp_path):
  # Live T0 (hpcperfstats01/03): a ReadTimeout gave a NETWORK finding with
  # url, role and timing_ms all null, so nobody could tell which request hung.
  reg: dict = {}
  url = "https://stats.example/api/jobs/42/?scope=all"

  def timed_out(ctx):
    raise requests.ReadTimeout(
      "Read timed out. (read timeout=60.0)",
      request=requests.Request("POST", url).prepare(),
    )

  registry.check("T-TIMEOUT", layer="api", why_live="edge", registry=reg)(
    timed_out
  )
  ctx = make_ctx(tmp_path)
  registry.run_checks(ctx, reg)
  (finding,) = ctx.findings
  assert finding.id == "T-TIMEOUT-NETWORK"
  assert finding.severity == "fail"
  assert finding.url == url
  assert "POST" in finding.message
  assert url in finding.message
  assert finding.repro == f"curl -sS -i -X POST '{url}'"
  assert finding.role is None
  assert finding.http_status is None


def test_network_finding_from_role_client_has_role_and_timing(tmp_path):
  from hpcperfstats.tests.site_smoke_import import FakeAdapter

  url = "https://stats.example/api/home/"
  timeout = requests.ReadTimeout(
    "Read timed out.", request=requests.Request("GET", url).prepare()
  )
  reg: dict = {}

  def hangs(ctx):
    ctx.client_for("nonstaff").get("/api/home/", retry=False)
    return []

  registry.check(
    "T-ROLE",
    layer="api",
    why_live="edge",
    needs_roles=("nonstaff",),
    registry=reg,
  )(hangs)
  ctx = make_ctx(
    tmp_path,
    secrets=Secrets(test_key="k" * 40),
    adapter_factory=lambda: FakeAdapter([timeout]),
  )
  registry.run_checks(ctx, reg)
  (finding,) = ctx.findings
  assert finding.id == "T-ROLE-NETWORK"
  assert finding.url == url
  assert finding.role == "nonstaff"
  assert isinstance(finding.timing_ms, float)
  assert finding.timing_ms >= 0.0
  assert finding.repro == (
    f"curl -sS -i -H \"X-API-Key: $HPCPERFSTATS_API_KEY\" '{url}'"
  )

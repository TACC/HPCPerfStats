"""metrics_smoke components.py: code mirrors, check wiring, coverage gate.

The registry mirrors ``UPDATE_METRICS_THREAD_ROLES`` and
``UPDATE_METRICS_ACTION_REQUIRED_KINDS`` (read from ``update_metrics.py``
by AST: the module imports Django), and ``CENSUS_TOTAL_KEYS`` mirrors the
``_ProcessCensus`` ``totals=`` group. Every component names checks that
exist and evaluate it, or an ``n/a:`` reason; a required component no
finding covers is ``METRICS-COVERAGE-<component>`` (harness fail, exit 3).
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from hpcperfstats.tests.sync_smoke_import import CHECKOUT_ROOT

# isort: off
# metrics_smoke resolves only after sync_smoke_import put it on sys.path.
from site_smoke.finding import Finding
from site_smoke.report import compute_exit
from smoke_core import registry as R
from smoke_core.checks import select_checks, selected_ids
from metrics_smoke import analyze as A, checks as K, components as C
from metrics_smoke.profile import PROFILE
# isort: on

_METRICS = CHECKOUT_ROOT / "hpcperfstats" / "analysis" / "metrics"
_UPDATE_METRICS = _METRICS / "update_metrics.py"
_ROLE_MODULES = (
  _UPDATE_METRICS,
  _METRICS / "lib" / "metrics.py",
  _METRICS / "lib" / "performance_rank_refresher.py",
)
_ROLE_CALL = re.compile(
  r'(?:set_thread_role\(\s*|note_thread_start\(\s*|thread_role=)"([^"]+)"'
)

# One component per update_metrics scheduler step, in order.
STEP_ROWS = (
  "step:boot",
  "step:pool-budget",
  "step:thread-roles",
  "step:fresh-listing",
  "step:candidate-rescan",
  "step:readiness-producer",
  "step:memory-admission",
  "step:compute",
  "step:persist",
  "step:prewarm-artifacts",
  "step:completion-reporter",
  "step:failure-backoff",
  "step:phase-b",
  "step:backfill-lane",
  "step:quiescence-partial-final",
  "step:late-data",
  "step:public-ef",
  "step:window-rollover",
  "step:pass-census",
  "step:gc-memory",
  "step:stall-exit-shutdown",
  "step:errors",
)


def _code_assign(name: str, path: Path = _UPDATE_METRICS) -> ast.expr:
  tree = ast.parse(path.read_text(encoding="utf-8"))
  for node in tree.body:
    if isinstance(node, ast.Assign | ast.AnnAssign):
      targets = node.targets if isinstance(node, ast.Assign) else [node.target]
      if any(isinstance(t, ast.Name) and t.id == name for t in targets):
        return node.value
  raise AssertionError(f"{name} not in {path.name}")


def _required(tier: str) -> list[str]:
  return R.required_components(
    selected_ids(select_checks(K.CHECKS, tier)), PROFILE
  )


def test_registry_roles_mirror_update_metrics_thread_roles():
  code = tuple(ast.literal_eval(_code_assign("UPDATE_METRICS_THREAD_ROLES")))
  assert code == C.UPDATE_METRICS_THREAD_ROLES
  roles = [c.name.removeprefix("role:") for c in C.REGISTRY if c.kind == "role"]
  assert roles == list(C.UPDATE_METRICS_THREAD_ROLES)


def test_role_call_sites_use_only_listed_roles():
  used = {
    m[1]
    for path in _ROLE_MODULES
    for m in _ROLE_CALL.finditer(path.read_text(encoding="utf-8"))
  }
  assert used <= set(C.UPDATE_METRICS_THREAD_ROLES), sorted(used)
  assert set(C.UPDATE_METRICS_THREAD_ROLES) - used == set()


def test_action_required_kinds_mirror_update_metrics():
  node = _code_assign("UPDATE_METRICS_ACTION_REQUIRED_KINDS")
  assert tuple(ast.literal_eval(node)) == C.UPDATE_METRICS_ACTION_REQUIRED_KINDS


def test_rank_progress_interval_mirrors_the_refresher():
  node = _code_assign("PROGRESS_LOG_INTERVAL_S", _ROLE_MODULES[2])
  assert ast.literal_eval(node) == C.RANK_PROGRESS_LOG_INTERVAL_S


def test_min_runtime_mirrors_cache_utils():
  """update_metrics skips jobs below the floor; the smoke counts the same."""
  cache_utils = CHECKOUT_ROOT / "hpcperfstats/site/lib/machine/cache_utils.py"
  node = _code_assign("METRICS_MIN_RUNTIME_S", cache_utils)
  assert ast.literal_eval(node) == C.METRICS_MIN_RUNTIME_S


def test_backfill_db_refresh_mirrors_update_metrics():
  node = _code_assign("BACKFILL_CENSUS_INTERVAL_S")
  assert ast.literal_eval(node) == C.BACKFILL_DB_REFRESH_S


def test_census_total_keys_mirror_process_census():
  fields = ast.literal_eval(_code_assign("_CENSUS_TOTAL_FIELDS"))
  names = [name for name, _ in fields]
  source = _UPDATE_METRICS.read_text(encoding="utf-8")
  extra = re.findall(
    r'\+ \[\("(\w+)", \w+\(\)\)\],\s*\),\s*\)\s*\)', source, re.S
  )
  assert list(C.CENSUS_TOTAL_KEYS) == [*names, *extra]
  assert "prewarm_worker_replaced" in extra


def test_required_and_pool_roles_partition_the_thread_roles():
  covered = {*C.REQUIRED_ROLES, *C.POOL_ROLES, "completion-reporter"}
  assert covered == set(C.UPDATE_METRICS_THREAD_ROLES)
  assert not set(C.REQUIRED_ROLES) & set(C.POOL_ROLES)


def test_every_step_matrix_row_is_a_component():
  names = [c.name for c in C.REGISTRY]
  assert [n for n in STEP_ROWS if n not in names] == []
  assert len(names) == len(set(names))
  assert {c.kind for c in C.REGISTRY} <= set(C.COMPONENT_KINDS)


@pytest.mark.parametrize("comp", C.REGISTRY, ids=lambda c: c.name)
def test_every_component_has_checks_or_na_reasons(comp):
  for value in (comp.progress, comp.stall, comp.incorrect):
    if isinstance(value, str):
      assert value.startswith(R.NA_PREFIX) and len(value) > len(R.NA_PREFIX)
    else:
      assert value and set(value) <= set(K.CHECK_IDS), (comp.name, value)


@pytest.mark.parametrize("comp", C.REGISTRY, ids=lambda c: c.name)
def test_every_component_check_evaluates_it_on_empty_input(comp):
  for check_id in comp.check_ids:
    spec = next(s for s in K.CHECKS if s.id == check_id)
    ctx = K.TierContext(spec.tiers[0], [], None, 0.0, 3600.0)
    findings = spec.fn(ctx)
    R.attach_covers(findings, PROFILE)
    assert any(comp.name in f.covers for f in findings), (comp.name, check_id)


def test_every_check_covers_a_component_or_says_why():
  watched = {i for c in C.REGISTRY for i in c.check_ids}
  assert set(K.CHECK_IDS) - watched == {
    "METRICS-LOG-WINDOW",
    "METRICS-TELEMETRY",
  }


def test_coverage_gate_silent_component_is_exit_3():
  required = _required("t0")
  assert "role:readiness-producer" in required and "step:boot" in required
  gaps = R.coverage_findings([], required, PROFILE)
  assert "METRICS-COVERAGE-ROLE-READINESS-PRODUCER" in {f.id for f in gaps}
  assert all(f.layer == "harness" and f.severity == "fail" for f in gaps)
  assert compute_exit(gaps, harness_error=bool(gaps)) == 3


def test_coverage_gate_counts_na_and_skipped():
  na = Finding("METRICS-X", "n/a", "data", "real-data", covers=["step:boot"])
  sk = Finding(
    "METRICS-Y", "skipped", "data", "real-data", covers=["step:compute"]
  )
  required = ["step:boot", "step:compute"]
  assert R.coverage_findings([na, sk], required, PROFILE) == []


def test_too_early_turns_gaps_into_skipped():
  early = A.too_early(K.TierContext("t0", [], None, 0.0, 30.0))
  gaps = R.coverage_findings([], _required("t0"), PROFILE, too_early=early)
  assert gaps and all(f.severity == "skipped" for f in gaps)
  assert all(R.TOO_EARLY_TAG in f.tags for f in gaps)
  assert A.too_early(K.TierContext("t0", [], None, 0.0, 3600.0)) == {}


def test_t0_only_components_leave_t1():
  assert "step:boot" in _required("t0")
  assert "step:phase-b" not in _required("t0")
  assert "step:phase-b" in _required("t1")


def test_no_known_issues_and_empty_acknowledged_list():
  assert C.KNOWN_ISSUES == ()
  doc = json.loads(C.ACKNOWLEDGED_PATH.read_text())
  assert doc == {"schema_version": 1, "items": []}
  assert R.load_acknowledged(C.ACKNOWLEDGED_PATH) == ()

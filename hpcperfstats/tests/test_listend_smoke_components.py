"""listend_smoke components.py: code mirrors, check wiring, coverage gate.

The registry mirrors ``LISTEND_THREAD_ROLES`` and
``LISTEND_ACTION_REQUIRED_KINDS`` (read from ``listend.py`` by AST: the
module imports pika, Valkey and Django). Every component names checks that
exist and evaluate it, or an ``n/a:`` reason; a required component no
finding covers is ``LISTEND-COVERAGE-<component>`` (harness fail, exit 3).
"""

from __future__ import annotations

import ast
import json

import pytest

from hpcperfstats.tests.sync_smoke_import import CHECKOUT_ROOT

# isort: off
# listend_smoke resolves only after sync_smoke_import put it on sys.path.
from site_smoke.finding import Finding
from site_smoke.report import compute_exit
from smoke_core import registry as R
from smoke_core.checks import select_checks, selected_ids
from listend_smoke import checks as K, components as C
from listend_smoke.profile import PROFILE
# isort: on

# One subsystem component per step of the listend message path.
STEP_ROWS = (
  "subsystem:boot",
  "subsystem:config",
  "subsystem:thread-roles",
  "subsystem:archive-pool",
  "subsystem:live-db-pool",
  "subsystem:amqp-connect",
  "subsystem:consume-start",
  "subsystem:receive",
  "subsystem:archive-enqueue",
  "subsystem:archive-append",
  "subsystem:ack",
  "subsystem:nack",
  "subsystem:rotation",
  "subsystem:valkey-keys",
  "subsystem:live-db-submit",
  "subsystem:live-db-write",
  "subsystem:backpressure",
  "subsystem:census",
  "subsystem:reconnect",
  "subsystem:broker-memory",
  "subsystem:broker-boot",
  "subsystem:shutdown",
  "subsystem:errors",
)


def _code_tuple(name: str) -> tuple[str, ...]:
  tree = ast.parse((CHECKOUT_ROOT / "hpcperfstats" / "listend.py").read_text())
  for node in tree.body:
    if isinstance(node, ast.Assign | ast.AnnAssign):
      targets = node.targets if isinstance(node, ast.Assign) else [node.target]
      if any(isinstance(t, ast.Name) and t.id == name for t in targets):
        return tuple(ast.literal_eval(node.value))
  raise AssertionError(f"{name} not in listend.py")


def test_registry_roles_mirror_listend_thread_roles():
  assert _code_tuple("LISTEND_THREAD_ROLES") == C.LISTEND_THREAD_ROLES
  roles = [c.name.removeprefix("role:") for c in C.REGISTRY if c.kind == "role"]
  assert roles == list(C.LISTEND_THREAD_ROLES)


def test_action_required_kinds_mirror_listend():
  assert (
    _code_tuple("LISTEND_ACTION_REQUIRED_KINDS")
    == C.LISTEND_ACTION_REQUIRED_KINDS
  )


def test_campaign_queue_suffix_mirrors_monitor_rmq_cleanup():
  path = CHECKOUT_ROOT / "monitor/measurement/lib/rmq_cleanup.py"
  for node in ast.parse(path.read_text()).body:
    if isinstance(node, ast.Assign) and any(
      getattr(t, "id", None) == "MEASURE_SUFFIX" for t in node.targets
    ):
      assert ast.literal_eval(node.value) == C.CAMPAIGN_QUEUE_SUFFIX
      return
  pytest.fail("MEASURE_SUFFIX not found in rmq_cleanup.py")


def test_required_roles_exclude_live_db_roles_only():
  assert set(C.REQUIRED_ROLES) | set(C.DB_ROLES) == set(C.LISTEND_THREAD_ROLES)
  assert not set(C.REQUIRED_ROLES) & set(C.DB_ROLES)


def test_every_step_matrix_row_is_a_component():
  names = [c.name for c in C.REGISTRY]
  assert len(STEP_ROWS) == 23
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
    ctx = K.ListendContext(spec.tiers[0], [], None, 0.0, 3600.0)
    findings = spec.fn(ctx)
    R.attach_covers(findings, PROFILE)
    assert any(comp.name in f.covers for f in findings), (comp.name, check_id)


def test_every_check_covers_a_component_or_says_why():
  watched = {i for c in C.REGISTRY for i in c.check_ids}
  assert set(K.CHECK_IDS) - watched == {"LISTEND-LOG-WINDOW-SHORT"}


def _required(tier: str) -> list[str]:
  return R.required_components(
    selected_ids(select_checks(K.CHECKS, tier)), PROFILE
  )


def test_coverage_gate_silent_component_is_exit_3():
  required = _required("t0")
  assert "role:amqp-consumer-N" in required and "subsystem:boot" in required
  gaps = R.coverage_findings([], required, PROFILE)
  assert "LISTEND-COVERAGE-ROLE-AMQP-CONSUMER-N" in {f.id for f in gaps}
  assert all(f.layer == "harness" and f.severity == "fail" for f in gaps)
  assert compute_exit(gaps, harness_error=bool(gaps)) == 3


def test_coverage_gate_counts_na_and_skipped():
  na = Finding(
    "LISTEND-X", "n/a", "data", "real-data", covers=["role:archive-N"]
  )
  sk = Finding(
    "LISTEND-Y", "skipped", "data", "real-data", covers=["subsystem:boot"]
  )
  required = ["role:archive-N", "subsystem:boot"]
  assert R.coverage_findings([na, sk], required, PROFILE) == []


def test_too_early_turns_gaps_into_skipped():
  ctx = K.ListendContext("t0", [], None, 0.0, 30.0)
  early = K.too_early(ctx)
  gaps = R.coverage_findings([], _required("t0"), PROFILE, too_early=early)
  assert gaps and all(f.severity == "skipped" for f in gaps)
  assert all(R.TOO_EARLY_TAG in f.tags for f in gaps)


def test_t0_only_components_leave_t1():
  assert "subsystem:config" in _required("t0")
  assert "subsystem:config" not in _required("t1")
  assert "subsystem:rotation" in _required("t1")


def test_no_known_issues_and_empty_acknowledged_list():
  assert C.KNOWN_ISSUES == ()
  doc = json.loads(C.ACKNOWLEDGED_PATH.read_text())
  assert doc == {"schema_version": 1, "items": []}
  assert R.load_acknowledged(C.ACKNOWLEDGED_PATH) == ()

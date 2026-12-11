"""sync_smoke components.py: registry drift, check wiring, coverage gate.

The registry mirrors the code constants (thread roles, external roles,
day_close stages, ``JOB_KINDS_ALL``); every component names check ids that
exist and that really evaluate it; a component no finding covers is
``SYNC-COVERAGE-<component>`` (exit 3) while n/a and skipped count; known
issues downgrade to info only until their expiry date.
"""

from __future__ import annotations

import doctest
import importlib
from dataclasses import replace
from datetime import date

import pytest

from hpcperfstats.dbload.lib import sync_timedb_roles as roles
from hpcperfstats.dbload.lib.sync_timedb_job_store import JOB_KINDS_ALL
from hpcperfstats.tests.test_sync_smoke_tiers import make_ctx

# isort: off
# sync_smoke resolves only after sync_smoke_import put it on sys.path.
from site_smoke.finding import Finding
from site_smoke.report import compute_exit
from smoke_core import registry as R
from smoke_core.checks import CheckSpec, select_checks, selected_ids
from sync_smoke import components as C
from sync_smoke.profile import PROFILE
from sync_smoke import tiers as T
from sync_smoke.invariants import INVARIANT_IDS
from sync_smoke.signatures import SIGNATURES
# isort: on


def test_registry_mirrors_code_constants():
  assert roles.SYNC_TIMEDB_THREAD_ROLES == C.SYNC_TIMEDB_THREAD_ROLES
  assert roles.EXTERNAL_THREAD_ROLES == C.EXTERNAL_THREAD_ROLES
  assert roles.DAY_CLOSE_STAGES == C.DAY_CLOSE_STAGES
  assert tuple(JOB_KINDS_ALL) == C.JOB_KINDS
  consts, err = C.live_constants()
  assert err is None and C.registry_drift(consts) == []


def test_registry_has_every_role_kind_and_stage():
  names = set(C.COMPONENTS)
  assert len(names) == len(C.REGISTRY)
  for role in C.SYNC_TIMEDB_THREAD_ROLES:
    assert C.COMPONENTS[f"role:{role}"].kind == "role"
  for role in C.EXTERNAL_THREAD_ROLES:
    assert C.COMPONENTS[f"role:{role}"].kind == "external_role"
  for kind in C.JOB_KINDS:
    assert f"kind:{kind}" in names
  for stage in C.DAY_CLOSE_STAGES:
    assert f"stage:{stage}" in names
  assert {c.kind for c in C.REGISTRY} <= set(C.COMPONENT_KINDS)
  assert any(c.kind == "subsystem" for c in C.REGISTRY)


def test_registry_drift_reports_a_mismatch():
  consts = {
    "roles": (*C.SYNC_TIMEDB_THREAD_ROLES, "new-role"),
    "external_roles": C.EXTERNAL_THREAD_ROLES,
    "stages": C.DAY_CLOSE_STAGES,
  }
  assert [d.split(":")[0] for d in C.registry_drift(consts)] == ["roles"]


def test_required_roles_are_boot_roles():
  assert set(C.REQUIRED_ROLES) <= set(C.SYNC_TIMEDB_THREAD_ROLES)
  assert "sealed-archive-pool" not in C.REQUIRED_ROLES
  for load_only in ("ingest-pool", "archive-pool", "day-close"):
    assert load_only not in C.REQUIRED_ROLES


@pytest.mark.parametrize("comp", C.REGISTRY, ids=lambda c: c.name)
def test_every_component_has_checks_or_na_reasons(comp):
  known = set(T.CHECK_IDS) | set(INVARIANT_IDS)
  for field in ("progress", "stall", "incorrect"):
    value = getattr(comp, field)
    if isinstance(value, str):
      assert value.startswith(R.NA_PREFIX) and len(value) > len(R.NA_PREFIX)
    else:
      assert value, f"{comp.name}.{field} is empty"
      assert set(value) <= known, f"{comp.name}: no check function {value}"
  assert comp.check_ids


def _spec_for(check_id: str) -> CheckSpec:
  if check_id in INVARIANT_IDS:
    return next(s for s in T.CHECKS if s.id == "SYNC-INVARIANT")
  return next(s for s in T.CHECKS if s.id == check_id)


@pytest.mark.parametrize("comp", C.REGISTRY, ids=lambda c: c.name)
def test_every_component_check_evaluates_it_on_empty_input(comp):
  for check_id in comp.check_ids:
    spec = _spec_for(check_id)
    findings = spec.fn(make_ctx(tier=spec.tiers[0]))
    R.attach_covers(findings, PROFILE)
    assert any(comp.name in f.covers for f in findings), (comp.name, check_id)


def test_signature_stalls_and_forbidden_lines_have_checks():
  for sig in SIGNATURES:
    if sig.kind in ("stall", "forbidden"):
      assert f"SYNC-{sig.id}" in T.CHECK_IDS


def _required(tier: str) -> list[str]:
  ids = selected_ids(select_checks(T.CHECKS, tier))
  return R.required_components(ids, PROFILE)


def test_coverage_gate_silent_component_is_exit_3():
  required = _required("t0")
  assert "role:main" in required and "kind:append" in required
  gaps = R.coverage_findings([], required, PROFILE)
  assert {f.id for f in gaps} >= {"SYNC-COVERAGE-ROLE-MAIN"}
  assert all(f.layer == "harness" and f.severity == "fail" for f in gaps)
  assert compute_exit(gaps, harness_error=bool(gaps)) == 3


def test_coverage_gate_counts_na_and_skipped():
  na = Finding("SYNC-X", "n/a", "data", "real-data", covers=["role:main"])
  sk = Finding("SYNC-Y", "skipped", "data", "real-data", covers=["stage:seal"])
  required = ["role:main", "stage:seal"]
  assert R.coverage_findings([na, sk], required, PROFILE) == []
  assert compute_exit([na], harness_error=False) == 0


def test_required_components_follow_the_tier_selection():
  t0 = set(_required("t0"))
  t1 = set(_required("t1"))
  assert "subsystem:shutdown-drain" in t0
  assert "subsystem:shutdown-drain" not in t1
  assert "subsystem:quarantine" in t1


def test_known_issue_downgrades_until_expiry():
  issue = C.KNOWN_ISSUES[0]
  assert issue.expires == date(2027, 1, 31)
  assert "TODO.md item 4" in issue.reason
  f = Finding(
    "SYNC-CODON",
    "warn",
    "data",
    "real-data",
    message="codon parse_file failed x3",
  )
  (before,) = R.apply_known_issues([f], date(2027, 1, 31), C.KNOWN_ISSUES)
  assert before.severity == "info" and R.KNOWN_ISSUE_TAG in before.tags
  (after,) = R.apply_known_issues([f], date(2027, 2, 1), C.KNOWN_ISSUES)
  assert after.severity == "warn" and R.KNOWN_ISSUE_EXPIRED_TAG in after.tags
  other = Finding("SYNC-CODON", "warn", "data", "real-data", message="respawn")
  day = date(2026, 12, 1)
  assert R.apply_known_issues([other], day, C.KNOWN_ISSUES) == [other]


def _ack(**kw: object) -> R.Acknowledgement:
  base = {
    "host": "hpcperfstats01",
    "finding_id": "SYNC-INTEGRITY",
    "item": "2026-07-06",
    "reason": "no copy left",
    "expires": date(2027, 1, 31),
  }
  return R.Acknowledgement(**{**base, **kw})


def _integrity(days: list[str]) -> Finding:
  return Finding(
    "SYNC-INTEGRITY",
    "fail",
    "data",
    "real-data",
    message="operator_restore_needed: " + ", ".join(days),
    actual=days,
  )


def test_acknowledged_items_only_downgrade_until_expiry():
  acks = (_ack(), _ack(item="2026-07-21"))
  f = _integrity(["2026-07-06", "2026-07-21"])
  (g,) = R.apply_acknowledged([f], "hpcperfstats01", date(2027, 1, 31), acks)
  assert g.severity == "info" and R.ACKNOWLEDGED_TAG in g.tags
  assert "2026-07-06 until 2027-01-31: no copy left" in g.message
  (h,) = R.apply_acknowledged([f], "hpcperfstats01", date(2027, 2, 1), acks)
  assert h.severity == "fail" and R.ACKNOWLEDGED_EXPIRED_TAG in h.tags
  assert h.actual == ["2026-07-06", "2026-07-21"]


def test_unacknowledged_item_keeps_the_finding_failing():
  f = _integrity(["2026-07-06", "2026-09-01"])
  day = date(2026, 12, 2)
  (g,) = R.apply_acknowledged([f], "hpcperfstats01", day, (_ack(),))
  assert g.severity == "fail" and g.actual == ["2026-09-01"]
  assert "acknowledged: 2026-07-06" in g.message


def test_partly_expired_acknowledgement_keeps_the_expired_tag():
  acks = (_ack(), _ack(item="2026-07-21", expires=date(2026, 12, 1)))
  f = _integrity(["2026-07-06", "2026-07-21"])
  (g,) = R.apply_acknowledged([f], "hpcperfstats01", date(2026, 12, 2), acks)
  assert g.severity == "fail" and g.actual == ["2026-07-21"]
  assert R.ACKNOWLEDGED_EXPIRED_TAG in g.tags


def test_live_acknowledgement_of_an_absent_item_does_not_mask_expiry():
  acks = (_ack(), _ack(item="2026-07-21", expires=date(2026, 12, 1)))
  f = _integrity(["2026-07-21"])
  (g,) = R.apply_acknowledged([f], "hpcperfstats01", date(2026, 12, 2), acks)
  assert g.severity == "fail" and g.message == f.message
  assert R.ACKNOWLEDGED_EXPIRED_TAG in g.tags


@pytest.mark.parametrize(
  ("host", "fid"),
  [
    ("hpcperfstats02", "SYNC-INTEGRITY"),
    (None, "SYNC-INTEGRITY"),
    ("hpcperfstats01", "SYNC-INVARIANT-MEMBERS-SHARD-FLAGGED"),
  ],
)
def test_acknowledgement_needs_its_host_and_finding(host, fid):
  f = replace(_integrity(["2026-07-06"]), id=fid)
  assert R.apply_acknowledged([f], host, date(2026, 12, 2), (_ack(),)) == [f]


def test_acknowledgement_matches_shard_rows_by_day_and_fqdn_host():
  row = {"day": "2023-05-08", "degraded": True, "day_skip_kind": None}
  f = Finding(
    "SYNC-INVARIANT-MEMBERS-SHARD-FLAGGED",
    "warn",
    "data",
    "real-data",
    message="1 members shard(s) flagged: 2023-05-08:degraded",
    actual=[row],
  )
  ack = _ack(
    host="hpcperfstats02",
    finding_id="SYNC-INVARIANT-MEMBERS-SHARD-FLAGGED",
    item="2023-05-08",
  )
  host = "hpcperfstats02.tacc.utexas.edu"
  (g,) = R.apply_acknowledged([f], host, date(2026, 12, 2), (ack,))
  assert g.severity == "info"


def test_committed_acknowledged_file_loads_and_is_sorted():
  acks = R.load_acknowledged(C.ACKNOWLEDGED_PATH)
  assert acks, "seeded with the pre-existing operator-action items"
  keys = [(a.host, a.finding_id, a.item) for a in acks]
  assert keys == sorted(set(keys))
  assert all(a.reason.strip() for a in acks)


@pytest.mark.parametrize(
  "doc",
  [
    "[]",
    '{"schema_version": 1, "items": [{"host": "h"}]}',
    '{"schema_version": 1, "items": [{"host": "h", "finding_id": "X",'
    ' "item": "d", "reason": "r", "expires": "soon"}]}',
    '{"schema_version": 1, "items": [{"host": "h", "finding_id": "X",'
    ' "item": "d", "reason": " ", "expires": "2027-01-01"}]}',
  ],
)
def test_malformed_acknowledged_file_raises(tmp_path, doc):
  path = tmp_path / "acknowledged.json"
  path.write_text(doc)
  with pytest.raises(ValueError, match="acknowledged"):
    R.load_acknowledged(path)


def test_known_issue_matches_excerpt_of_codon_lines():
  lines = [
    "2026-12-01T08:11:07Z ERROR:hpcperfstats.dbload.lib."
    "sync_timedb_codon_bridge:codon parse_file failed (fail-hard)"
  ]
  ctx = make_ctx(lines)
  (f,) = T.check_codon(ctx)
  assert f.severity == "warn"
  (g,) = R.apply_known_issues([f], date(2026, 12, 1), C.KNOWN_ISSUES)
  assert g.severity == "info"


@pytest.mark.parametrize(
  ("role", "want"),
  [
    ("main", "role:main"),
    ("worker:ingest", "role:worker"),
    ("ingest-write-3", "role:ingest-write-pool"),
    ("day-close_2", "role:day-close"),
    (
      "sidecar-persist-zero_host_ingest_mark",
      "role:sidecar-persist-zero_host_ingest_mark",
    ),
    ("listend-db-1", None),
    (None, None),
  ],
)
def test_component_for_role(role, want):
  assert C.component_for_role(role) == want


def test_normalize_id_matches_finding_pattern():
  for comp in C.REGISTRY:
    Finding(
      f"SYNC-COVERAGE-{comp.finding_suffix}", "fail", "harness", "real-data"
    ).validate()


DOCTEST_MODULES = (
  "components",
  "signatures",
  "tiers",
  "invariants",
  "suite",
  "analyze",
)


@pytest.mark.parametrize("name", DOCTEST_MODULES)
def test_harness_docstring_examples_pass(name):
  module = importlib.import_module(f"sync_smoke.{name}")
  result = doctest.testmod(module, report=False)
  assert result.failed == 0, f"sync_smoke.{name}: {result}"


def test_seal_quiet_days_fall_back_to_facts_seal_wait():
  """Without an E4 status the open days absent from seal_wait count."""
  ctx = make_ctx(
    facts={
      "daily_archive": {"days_open": ["2020-01-01", "2020-01-02"]},
      "seal_wait": {"waiting": {"2020-01-02": "append_pending"}},
    },
  )
  assert ctx.seal_quiet_days == (1, "facts days_open not in seal_wait")


def test_seal_quiet_days_unknown_without_seal_wait_facts():
  ctx = make_ctx(facts={"daily_archive": {"days_open": ["2020-01-01"]}})
  assert ctx.seal_quiet_days[0] is None

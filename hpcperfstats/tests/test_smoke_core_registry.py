"""smoke_core coverage gate: silent, too-early and not-scheduled outcomes.

A required component no finding covers fails the harness (exit 3) unless
the daemon says it is too early to show it (``skipped``, exit 1, with the
reason); checks a deploy kind never schedules are reported once as
``info`` (``<PREFIX>-COVERAGE-NOT-SCHEDULED``) instead of passing silently.
"""

from __future__ import annotations

from hpcperfstats.tests.test_smoke_core_logparse import FAKE

# isort: off
# smoke_core resolves only after sync_smoke_import put tests/ on sys.path.
from site_smoke.finding import Finding
from site_smoke.report import compute_exit
from smoke_core.registry import (
  NOT_SCHEDULED_TAG,
  TOO_EARLY_TAG,
  attach_covers,
  components_for_check,
  coverage_findings,
  required_components,
)
# isort: on


def _exit(findings: list[Finding]) -> int:
  harness = any(f.layer == "harness" and f.severity == "fail" for f in findings)
  return compute_exit(findings, harness_error=harness)


def test_registry_lookups_use_the_profile():
  assert components_for_check("FAKE-LATE", FAKE) == ["role:late"]
  assert required_components(["FAKE-ALIVE", "FAKE-X"], FAKE) == ["role:main"]
  f = Finding("FAKE-ALIVE", "info", "data", "real-data")
  attach_covers([f], FAKE)
  assert f.covers == ["role:main"]


def test_silent_component_fails_the_harness():
  (gap,) = coverage_findings([], ["role:late"], FAKE)
  assert (gap.id, gap.severity, gap.layer) == (
    "FAKE-COVERAGE-ROLE-LATE",
    "fail",
    "harness",
  )
  assert TOO_EARLY_TAG not in gap.tags
  assert _exit([gap]) == 3


def test_too_early_component_is_skipped_with_reason():
  early = {"role:late": "first heartbeat after 600s"}
  (gap,) = coverage_findings([], ["role:late"], FAKE, too_early=early)
  assert gap.severity == "skipped" and gap.tags == [TOO_EARLY_TAG]
  assert "first heartbeat after 600s" in gap.message
  assert _exit([gap]) == 1


def test_too_early_names_only_its_component_others_still_fail():
  early = {"role:late": "not yet"}
  out = coverage_findings([], ["role:main", "role:late"], FAKE, too_early=early)
  assert {f.id: f.severity for f in out} == {
    "FAKE-COVERAGE-ROLE-MAIN": "fail",
    "FAKE-COVERAGE-ROLE-LATE": "skipped",
  }
  assert _exit(out) == 3


def test_covered_component_ignores_too_early():
  f = Finding("FAKE-LATE", "n/a", "data", "real-data", covers=["role:late"])
  early = {"role:late": "not yet"}
  assert coverage_findings([f], ["role:late"], FAKE, too_early=early) == []


def test_not_scheduled_checks_are_one_info_finding():
  f = Finding("FAKE-ALIVE", "info", "data", "real-data", covers=["role:main"])
  out = coverage_findings(
    [f],
    ["role:main"],
    FAKE,
    not_scheduled=["FAKE-T2"],
    deploy_kind="pool",
  )
  (info,) = out
  assert (info.id, info.severity, info.tags) == (
    "FAKE-COVERAGE-NOT-SCHEDULED",
    "info",
    [NOT_SCHEDULED_TAG],
  )
  assert info.actual == {"checks": ["FAKE-T2"], "components": ["role:t2only"]}
  assert "pool" in info.message and info.covers == []
  assert _exit(out) == 0


def test_not_scheduled_does_not_hide_a_silent_required_component():
  out = coverage_findings(
    [], ["role:main"], FAKE, not_scheduled=["FAKE-T2"], deploy_kind="pool"
  )
  assert [(f.id, f.severity) for f in out] == [
    ("FAKE-COVERAGE-ROLE-MAIN", "fail"),
    ("FAKE-COVERAGE-NOT-SCHEDULED", "info"),
  ]
  assert _exit(out) == 3


def test_no_not_scheduled_finding_on_a_full_schedule():
  f = Finding("FAKE-ALIVE", "info", "data", "real-data", covers=["role:main"])
  assert coverage_findings([f], ["role:main"], FAKE) == []

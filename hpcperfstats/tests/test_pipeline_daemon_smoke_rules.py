"""Rules about listend / update_metrics smoke telemetry load on their files."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / ".claude" / "hooks"))

import hook_rules  # noqa: E402

SIGNATURES_RULE = "pipeline-daemon-smoke-signatures"


def _rules(path: str) -> set[str]:
  return {r.name for r in hook_rules.rules_for_path(REPO_ROOT, path)}


@pytest.mark.parametrize(
  ("rule", "path"),
  [
    (SIGNATURES_RULE, "hpcperfstats/listend.py"),
    (SIGNATURES_RULE, "hpcperfstats/dbload/lib/listend_db_ingest.py"),
    (SIGNATURES_RULE, "hpcperfstats/dbload/lib/daemon_telemetry.py"),
    (SIGNATURES_RULE, "hpcperfstats/analysis/metrics/update_metrics.py"),
    (SIGNATURES_RULE, "hpcperfstats/analysis/metrics/lib/metrics.py"),
    (SIGNATURES_RULE, "tests/smoke_core/report.py"),
    (SIGNATURES_RULE, "tests/listend_smoke/signatures.py"),
    (SIGNATURES_RULE, "tests/metrics_smoke/signatures.py"),
    (SIGNATURES_RULE, "tests/check_deploy_smoke.sh"),
    ("listend-live-db-ingest-contract", "hpcperfstats/listend.py"),
    (
      "update-metrics-batch-resilience",
      "hpcperfstats/analysis/metrics/update_metrics.py",
    ),
    (
      "process-title-and-pool-labels",
      "hpcperfstats/dbload/lib/daemon_telemetry.py",
    ),
    (
      "sync-timedb-change-regression-gate",
      "hpcperfstats/dbload/lib/daemon_last_exit.py",
    ),
  ],
)
def test_rule_loads_for_governed_path(rule: str, path: str) -> None:
  assert rule in _rules(path)


@pytest.mark.parametrize(
  "path",
  [
    "tests/sync_smoke/tiers.py",
    "hpcperfstats/dbload/lib/sync_timedb_liveness.py",
    "docs/reference/listend-state-machine.md",
  ],
)
def test_signatures_rule_does_not_load_elsewhere(path: str) -> None:
  assert SIGNATURES_RULE not in _rules(path)

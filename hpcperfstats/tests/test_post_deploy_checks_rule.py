"""The post-deploy-checks-in-smoke rule loads where post-deploy checks start."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / ".claude" / "hooks"))

import hook_rules  # noqa: E402

RULE = "post-deploy-checks-in-smoke"


@pytest.mark.parametrize(
  "path",
  [
    ".plans/seal-slot-oldest-day-first.plan.md",
    "hpcperfstats/dbload/lib/sync_timedb_queue_orchestrator.py",
    "services-conf/pipeline.Dockerfile",
    "tests/sync_smoke/tiers.py",
    "tests/site_smoke/client.py",
  ],
)
def test_rule_loads_for_governed_paths(path: str) -> None:
  names = {r.name for r in hook_rules.rules_for_path(REPO_ROOT, path)}
  assert RULE in names


@pytest.mark.parametrize(
  "path", ["docs/reference/sync-timedb-state-machine.md", "monitor/src/a.c"]
)
def test_rule_does_not_load_elsewhere(path: str) -> None:
  names = {r.name for r in hook_rules.rules_for_path(REPO_ROOT, path)}
  assert RULE not in names

"""The post-deploy-checks-in-smoke rule loads where post-deploy checks start."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

import hpcperfstats.tests.sync_smoke_import  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / ".claude" / "hooks"))

# isort: off
# sync_smoke resolves only after sync_smoke_import put tests/ on sys.path.
import hook_rules  # noqa: E402
from sync_smoke import invariants, tiers  # noqa: E402
# isort: on

RULE = "post-deploy-checks-in-smoke"


@pytest.mark.parametrize(
  "path",
  [
    ".plans/seal-slot-oldest-day-first.plan.md",
    "hpcperfstats/dbload/lib/sync_timedb_queue_orchestrator.py",
    "services-conf/pipeline.Dockerfile",
    "tests/sync_smoke/tiers.py",
    "tests/site_smoke/client.py",
    "tests/smoke_core/logparse.py",
    "tests/listend_smoke/checks.py",
    "tests/metrics_smoke/checks.py",
    "tests/run_daemon_smoke.sh",
    "tests/check_deploy_smoke.sh",
    "hpcperfstats/tests/test_listend_smoke_checks.py",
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


def test_check_ids_the_rule_names_exist() -> None:
  text = (REPO_ROOT / ".claude" / "rules" / f"{RULE}.md").read_text()
  named = set(re.findall(r"SYNC-[A-Z0-9-]+[A-Z0-9]", text))
  assert named
  assert named <= set(tiers.CHECK_IDS) | set(invariants.INVARIANT_IDS)

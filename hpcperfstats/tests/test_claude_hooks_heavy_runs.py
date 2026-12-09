"""Tests for ``.claude/hooks/hook_heavy_runs.py``: heavy verification gate.

Subagents may not launch full compose workflows, the full host suite or a
Codon bake; the main session may launch each full class once per session
unless it states ``HPCPERFSTATS_RERUN_REASON``. Each test uses a throwaway
project dir under ``tmp_path`` and the real hook script from the checkout.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
HOOK = CHECKOUT / ".claude" / "hooks" / "hook_heavy_runs.py"
sys.path.insert(0, str(HOOK.parent))

import hook_heavy_runs  # noqa: E402

HEAVY = [
  ("tests/run_db_pytest_workflow.sh", ("db_pytest", False)),
  ("bash tests/run_db_pytest_workflow.sh --skip-build", ("db_pytest", False)),
  ("tests/run_pipeline_e2e_workflow.sh", ("pipeline_e2e", False)),
  ("cd /x && ./tests/run_web_e2e_workflow.sh", ("web_e2e", False)),
  (
    "nohup tests/run_all_compose_workflows.sh > l 2>&1 &",
    ("all_compose", False),
  ),
  (
    "../.venv/bin/python3 scripts/run_tests.py --no-django",
    ("run_tests", False),
  ),
  ("python3 scripts/run_tests.py", ("run_tests", False)),
  ("python3 scripts/run_tests.py --doctest", ("run_tests", False)),
  (
    "podman build -f services-conf/pipeline_web.Dockerfile "
    "--target codon-build -t x .",
    ("codon_bake", False),
  ),
  ("podman build --target=codon-build .", ("codon_bake", False)),
  (
    "HPCPERFSTATS_RERUN_REASON=x timeout 3h tests/run_db_pytest_workflow.sh",
    ("db_pytest", False),
  ),
  ("bash -c 'tests/run_pipeline_e2e_workflow.sh'", ("pipeline_e2e", False)),
  ("echo start\ntests/run_pipeline_e2e_workflow.sh", ("pipeline_e2e", False)),
  (
    "if true; then tests/run_pipeline_e2e_workflow.sh; fi",
    ("pipeline_e2e", False),
  ),
  (
    "tests/run_db_pytest_workflow.sh -- hpcperfstats/tests/test_api.py",
    ("db_pytest", True),
  ),
  (
    "tests/run_web_e2e_workflow.sh -- "
    "hpcperfstats/x/tests/test_web_pages_e2e.py::test_home",
    ("web_e2e", True),
  ),
  (
    "tests/run_pipeline_e2e_workflow.sh -- hpcperfstats/tests/test_api.py",
    ("pipeline_e2e", False),
  ),
  ("tests/run_db_pytest_workflow.sh -- -k api", ("db_pytest", False)),
]

LIGHT = [
  "grep run_tests.py docs/how-to/develop/run-tests.md",
  "grep -n run_db_pytest_workflow.sh tests/*.sh",
  "cat tests/run_pipeline_e2e_workflow.sh",
  "sed -n 1,20p scripts/run_tests.py",
  "../.venv/bin/python3 scripts/run_tests.py hpcperfstats/tests/test_api.py",
  "python3 scripts/run_tests.py --no-django hpcperfstats/tests/test_x.py::t",
  "../.venv/bin/python3 -m pytest -q hpcperfstats/tests/test_claude_hooks.py",
  "tests/run_db_pytest_workflow.sh --help",
  "tests/run_valkey_cache_pytest_workflow.sh",
  "podman build -t hpcperfstats-db:guard1 -f services-conf/db.Dockerfile .",
  "podman images --filter label=codon-build",
  "git log --grep run_tests.py",
  "echo 'unterminated",
]


@pytest.mark.parametrize(("command", "expected"), HEAVY)
def test_classify_heavy_commands(command: str, expected: tuple) -> None:
  assert hook_heavy_runs.classify(command) == expected


@pytest.mark.parametrize("command", LIGHT)
def test_classify_light_commands(command: str) -> None:
  assert hook_heavy_runs.classify(command) is None


def _run(project: Path, command: str, agent_id: str = "", sid: str = "s1"):
  payload = {
    "session_id": sid,
    "cwd": str(project),
    "hook_event_name": "PreToolUse",
    "tool_name": "Bash",
    "tool_input": {"command": command},
  }
  if agent_id:
    payload["agent_id"] = agent_id
  proc = subprocess.run(
    [sys.executable, str(HOOK)],
    input=json.dumps(payload),
    capture_output=True,
    text=True,
    env={"CLAUDE_PROJECT_DIR": str(project), "PATH": "/usr/bin:/bin"},
    timeout=30,
    check=True,
  )
  return json.loads(proc.stdout) if proc.stdout.strip() else None


def _denied(out) -> str:
  assert out is not None
  spec = out["hookSpecificOutput"]
  assert spec["hookEventName"] == "PreToolUse"
  assert spec["permissionDecision"] == "deny"
  return spec["permissionDecisionReason"]


def test_subagent_full_workflow_denied(tmp_path: Path) -> None:
  reason = _denied(
    _run(tmp_path, "tests/run_pipeline_e2e_workflow.sh", agent_id="a1")
  )
  assert "subagents do not run full verification" in reason
  assert "report" in reason
  assert not (tmp_path / ".claude" / "state").exists()


def test_subagent_codon_bake_denied(tmp_path: Path) -> None:
  cmd = "podman build --target codon-build -t x ."
  assert "codon_bake" in _denied(_run(tmp_path, cmd, agent_id="a1"))


def test_subagent_targeted_db_run_allowed(tmp_path: Path) -> None:
  cmd = "tests/run_db_pytest_workflow.sh -- hpcperfstats/tests/test_api.py"
  assert _run(tmp_path, cmd, agent_id="a1") is None
  assert _run(tmp_path, cmd, agent_id="a1") is None


def test_subagent_light_command_allowed(tmp_path: Path) -> None:
  assert _run(tmp_path, "grep run_tests.py README.md", agent_id="a1") is None


def test_main_second_full_run_of_same_class_denied(tmp_path: Path) -> None:
  cmd = "tests/run_pipeline_e2e_workflow.sh --skip-build"
  assert _run(tmp_path, cmd) is None
  reason = _denied(_run(tmp_path, cmd))
  assert "pipeline_e2e already ran in this session" in reason
  assert "Collect every open user decision" in reason
  assert "re-run only the gates that fix touches" in reason
  assert "HPCPERFSTATS_RERUN_REASON" in reason
  ledger = tmp_path / ".claude" / "state" / "s1" / "heavy_runs.json"
  runs = json.loads(ledger.read_text())
  assert [r["class"] for r in runs] == ["pipeline_e2e"]


def test_main_other_class_and_other_session_allowed(tmp_path: Path) -> None:
  assert _run(tmp_path, "tests/run_pipeline_e2e_workflow.sh") is None
  assert _run(tmp_path, "tests/run_db_pytest_workflow.sh") is None
  assert _run(tmp_path, "tests/run_pipeline_e2e_workflow.sh", sid="s2") is None


def test_main_rerun_reason_allows_second_run(tmp_path: Path) -> None:
  cmd = "tests/run_pipeline_e2e_workflow.sh"
  assert _run(tmp_path, cmd) is None
  why = "HPCPERFSTATS_RERUN_REASON='seed fix 3f2a' " + cmd
  assert _run(tmp_path, why) is None
  empty = "HPCPERFSTATS_RERUN_REASON= " + cmd
  assert _denied(_run(tmp_path, empty))
  ledger = tmp_path / ".claude" / "state" / "s1" / "heavy_runs.json"
  runs = json.loads(ledger.read_text())
  assert runs[1]["rerun_reason"] == "seed fix 3f2a"


def test_main_targeted_runs_are_not_counted(tmp_path: Path) -> None:
  cmd = "tests/run_db_pytest_workflow.sh -- hpcperfstats/tests/test_api.py"
  assert _run(tmp_path, cmd) is None
  assert _run(tmp_path, cmd) is None
  assert _run(tmp_path, "tests/run_db_pytest_workflow.sh") is None


def test_bad_payload_fails_open(tmp_path: Path) -> None:
  proc = subprocess.run(
    [sys.executable, str(HOOK)],
    input="not json",
    capture_output=True,
    text=True,
    timeout=30,
  )
  assert proc.returncode == 0
  assert proc.stdout == ""


def test_settings_wire_heavy_runs_beside_pre_bash() -> None:
  settings = json.loads((CHECKOUT / ".claude" / "settings.json").read_text())
  bash_hooks = [
    h
    for g in settings["hooks"]["PreToolUse"]
    if g.get("matcher") == "Bash"
    for h in g["hooks"]
  ]
  args = [h["args"] for h in bash_hooks]
  assert ["${CLAUDE_PROJECT_DIR}/.claude/hooks/hook_heavy_runs.py"] in args
  assert [
    "${CLAUDE_PROJECT_DIR}/.claude/hooks/hpc_claude_hooks.py",
    "pre-bash",
  ] in args
  (heavy,) = [h for h in bash_hooks if "hook_heavy_runs.py" in h["args"][0]]
  assert heavy["command"] == "python3"
  assert heavy["timeout"] == 10

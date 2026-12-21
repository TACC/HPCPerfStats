"""Tests for the staged Claude Code project hooks (.claude/hooks).

Each hook test builds a throwaway project (``.claude/rules``, a monitor rule,
skills, the hook modules copied into ``.claude/hooks``) and runs the entry
script as a subprocess under the system ``python3`` with JSON on stdin, the
way Claude Code does.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

CHECKOUT = Path(__file__).resolve().parents[2]
STAGED = CHECKOUT / ".claude"
HOOKS_SRC = STAGED / "hooks"
C1_MODULES = (
  "hpc_claude_hooks",
  "hook_rules",
  "hook_ledger",
  "hook_gate",
  "hook_compact",
)
SYSTEM_PY = "/usr/bin/python3"
HOOK_PY = SYSTEM_PY if os.path.exists(SYSTEM_PY) else sys.executable
SID = "sess-1"


def _load_module(name: str):
  spec = importlib.util.spec_from_file_location(
    "staged_" + name, HOOKS_SRC / (name + ".py")
  )
  module = importlib.util.module_from_spec(spec)
  sys.path.insert(0, str(HOOKS_SRC))
  try:
    spec.loader.exec_module(module)
  finally:
    sys.path.remove(str(HOOKS_SRC))
  return module


hook_rules = _load_module("hook_rules")
hook_gate = _load_module("hook_gate")


def _write(path: Path, text: str) -> Path:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(text, encoding="utf-8")
  return path


def _rule(paths: list | None, body: str = "Body.\n") -> str:
  if paths is None:
    return "# Always\n\n" + body
  items = "".join(f'  - "{p}"\n' for p in paths)
  return f"---\npaths:\n{items}---\n\n# Rule\n\n{body}"


PLAN_CHECKS_STUB = (
  "def plan_write_issues(rel_path, new_text):\n"
  "  return ['BAD marker in ' + rel_path] if 'BAD' in new_text else []\n"
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
  """A project dir with rules, a monitor rule, skills and the hooks."""
  root = tmp_path / "proj"
  rules = root / ".claude" / "rules"
  _write(rules / "always.md", _rule(None))
  _write(
    rules / "py-rule.md",
    _rule(
      ["hpcperfstats/**/*.py"], "See @../../docs/ref.md for the contract.\n"
    ),
  )
  _write(
    rules / "hooks-rule.md",
    _rule([".claude/hooks/**", ".claude/settings.json"]),
  )
  _write(rules / "plan-creation-contract.md", _rule([".plans/**"]))
  _write(rules / "unlazy-scope-lifecycle.md", _rule([".unlazy/**"]))
  _write(
    rules / "surgical-bug-fix-mandate.md", _rule(["services-conf/never/**"])
  )
  _write(rules / "monitor" / "mon-rule.md", _rule(["monitor/**"]))
  _write(root / "docs" / "ref.md", "Reference doc.\n")
  skills = root / ".claude" / "skills"
  _write(
    skills / "fe-skill" / "SKILL.md",
    '---\nname: fe-skill\ndescription: "frontend"\npaths:\n'
    '  - "hpcperfstats/site/frontend/**"\n---\n\nFrontend.\n',
  )
  _write(
    skills / "operator-commands" / "SKILL.md",
    "---\nname: operator-commands\ndescription: ops\n---\n\nLaws.\n",
  )
  _write(
    skills / "operator-commands" / "reference" / "db.md",
    "".join(f"line {i}\n" for i in range(20)),
  )
  hooks = root / ".claude" / "hooks"
  hooks.mkdir(parents=True)
  for name in C1_MODULES:
    shutil.copy(HOOKS_SRC / (name + ".py"), hooks / (name + ".py"))
  _write(hooks / "hook_plan_checks.py", PLAN_CHECKS_STUB)
  return root


def run_hook(
  project_dir: Path, event: str, payload: dict | str, env: dict | None = None
) -> dict | None:
  """Run the entry script; return its JSON output (None when silent)."""
  full_env = {
    k: v for k, v in os.environ.items() if k != "HPCPERFSTATS_AGENT_PROFILE"
  }
  full_env["CLAUDE_PROJECT_DIR"] = str(project_dir)
  full_env.update(env or {})
  data = payload if isinstance(payload, str) else json.dumps(payload)
  proc = subprocess.run(
    [
      HOOK_PY,
      str(project_dir / ".claude" / "hooks" / "hpc_claude_hooks.py"),
      event,
    ],
    input=data,
    capture_output=True,
    text=True,
    env=full_env,
    timeout=30,
    check=False,
  )
  assert proc.returncode == 0, proc.stderr
  return json.loads(proc.stdout) if proc.stdout.strip() else None


def edit(
  project_dir: Path,
  rel: str,
  agent: str | None = None,
  agent_type: str | None = None,
  **extra,
) -> dict | None:
  env = extra.pop("env", None)
  payload = {
    "session_id": SID,
    "cwd": str(project_dir),
    "tool_name": extra.pop("tool_name", "Edit"),
    "tool_input": {"file_path": str(project_dir / rel), **extra},
  }
  if agent:
    payload["agent_id"] = agent
  if agent_type:
    payload["agent_type"] = agent_type
  return run_hook(project_dir, "pre-edit", payload, env)


MON_AGENT = {"agent": "mon1", "agent_type": "monitor"}
DUAL = {"HPCPERFSTATS_AGENT_PROFILE": "dual"}


def mon_edit(project_dir: Path, rel: str, **extra) -> dict | None:
  """An edit by the `monitor` agent `mon1`."""
  return edit(project_dir, rel, **MON_AGENT, **extra)


def read(project_dir: Path, rel: str, agent: str | None = None, **ti) -> None:
  payload = {
    "session_id": SID,
    "cwd": str(project_dir),
    "tool_name": "Read",
    "tool_input": {"file_path": str(project_dir / rel), **ti},
  }
  if agent:
    payload["agent_id"] = agent
  assert run_hook(project_dir, "post-tool", payload) is None


def decision(out: dict | None) -> str:
  if out is None:
    return "allow"
  return out["hookSpecificOutput"]["permissionDecision"]


def reason(out: dict | None) -> str:
  return (
    "" if out is None else out["hookSpecificOutput"]["permissionDecisionReason"]
  )


def ledger(project_dir: Path, agent: str = "main") -> list:
  path = project_dir / ".claude" / "state" / SID / (agent + ".jsonl")
  return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def test_pre_edit_denies_until_rules_loaded(project: Path) -> None:
  out = edit(project, "hpcperfstats/x.py")
  assert decision(out) == "deny"
  assert str(project / ".claude/rules/py-rule.md") in reason(out)
  assert "always.md" not in reason(out)
  read(project, ".claude/rules/py-rule.md")
  run_hook(
    project,
    "instructions-loaded",
    {
      "session_id": SID,
      "file_path": str(project / "docs/ref.md"),
      "load_reason": "include",
    },
  )
  assert edit(project, "hpcperfstats/x.py") is None
  assert edit(project, "README.md") is None


def test_pre_edit_requires_imported_docs(project: Path) -> None:
  read(project, ".claude/rules/py-rule.md")
  out = edit(project, "hpcperfstats/x.py")
  assert decision(out) == "deny"
  assert str(project / "docs/ref.md") in reason(out)
  assert "imported by .claude/rules/py-rule.md" in reason(out)
  assert f"Read {project / '.claude/rules/py-rule.md'} [" not in reason(out)
  read(project, "docs/ref.md")
  assert edit(project, "hpcperfstats/x.py") is None


def test_pre_edit_requires_skill(project: Path) -> None:
  out = edit(project, "hpcperfstats/site/frontend/src/a.ts")
  assert decision(out) == "deny"
  assert "skill `fe-skill`" in reason(out)
  run_hook(
    project,
    "post-tool",
    {
      "session_id": SID,
      "tool_name": "Skill",
      "tool_input": {"skill": "fe-skill"},
    },
  )
  assert edit(project, "hpcperfstats/site/frontend/src/a.ts") is None
  out = edit(project, "docs/how-to/operate/run.md")
  assert "skill `operator-commands`" in reason(out)
  read(project, ".claude/skills/operator-commands/SKILL.md")
  assert edit(project, "docs/how-to/operate/run.md") is None


def test_required_reading_marker_gates_the_doc(project: Path) -> None:
  """Regression: an `@` import in a path rule loaded a 143 KB doc into
  every session at startup (Group K probe P2).

  The rule names the doc in a ``required-reading`` marker instead: Claude
  does not load it, the gate denies the edit until the doc was Read.
  """
  _write(
    project / ".claude" / "rules" / "doc-rule.md",
    _rule(["services-conf/x/**"], "<!-- required-reading: docs/ref.md -->\n"),
  )
  read(project, ".claude/rules/doc-rule.md")
  out = edit(project, "services-conf/x/a.py")
  assert decision(out) == "deny"
  assert str(project / "docs/ref.md") in reason(out)
  read(project, "docs/ref.md")
  assert edit(project, "services-conf/x/a.py") is None


PLAN_IN_PROGRESS = (
  "# P\n\n## Operator discovery\n\n**Status:** `in progress`\n\n"
  "### Pending commands\n\n#### db\n\n```bash\n"
  "podman-compose -p hpcperfstats exec -T db psql -h localhost -c 'select 1'\n"
  "```\n\n## 1. Problem\n"
)


def _plan_with_block(block: str) -> str:
  return (
    "# P\n\n## Operator discovery\n\n**Status:** `in progress`\n\n"
    f"### Pending commands\n\n```bash\n{block}\n```\n\n## 1. Problem\n"
  )


@pytest.mark.parametrize(
  ("block", "files"),
  [
    (
      "podman exec hpcperfstats_db_1 psql -h localhost -c 'select 1'",
      ["db.md"],
    ),
    ("nvidia-smi -q", ["gpu.md"]),
    (
      "podman-compose -p hpcperfstats logs pipeline 2>&1 | grep -c x",
      ["pipeline-logs.md", "podman-compose.md"],
    ),
    ("frobnicate --now", ["db.md", "gpu.md", "host.md"]),
  ],
)
def test_operator_reference_files_follow_pending_blocks(block, files) -> None:
  """Regression: the gate demanded every reference file (operator 2026-12-04).

  Only the area files a Pending block touches are required; a block the
  gate cannot place still requires every file.
  """
  available = [
    "db.md",
    "gpu.md",
    "host.md",
    "pipeline-logs.md",
    "podman-compose.md",
  ]
  if block == "frobnicate --now":
    files = available
  assert (
    hook_gate.operator_reference_files(_plan_with_block(block), available)
    == files
  )


def test_operator_reference_files_none_without_blocks() -> None:
  plan = (
    PLAN_IN_PROGRESS.split("### Pending")[0] + "### Pending commands\n\nnone\n"
  )
  assert hook_gate.operator_reference_files(plan, ["db.md", "gpu.md"]) == []


def _load_plan_rules(project: Path) -> None:
  read(project, ".claude/rules/plan-creation-contract.md")
  read(project, ".claude/skills/operator-commands/SKILL.md")


def test_partial_read_rules(project: Path) -> None:
  read(project, ".claude/rules/py-rule.md", offset=10, limit=5)
  read(project, "docs/ref.md", limit=1)
  assert edit(project, "hpcperfstats/x.py") is None
  _load_plan_rules(project)
  ref = ".claude/skills/operator-commands/reference/db.md"
  read(project, ref, offset=5, limit=3)
  plan = ".plans/p.plan.md"
  out = edit(project, plan, tool_name="Write", content=PLAN_IN_PROGRESS)
  assert decision(out) == "deny"
  assert str(project / ref) + " in FULL" in reason(out)
  read(project, ref, limit=10)
  assert (
    decision(edit(project, plan, tool_name="Write", content=PLAN_IN_PROGRESS))
    == "deny"
  )
  read(project, ref, limit=2000)
  assert (
    edit(project, plan, tool_name="Write", content=PLAN_IN_PROGRESS) is None
  )
  done = PLAN_IN_PROGRESS.replace("in progress", "complete")
  assert (
    edit(project, ".plans/q.plan.md", tool_name="Write", content=done) is None
  )


def test_full_read_without_limit_counts(project: Path) -> None:
  _load_plan_rules(project)
  read(project, ".claude/skills/operator-commands/reference/db.md")
  out = edit(
    project, ".plans/p.plan.md", tool_name="Write", content=PLAN_IN_PROGRESS
  )
  assert out is None


def test_ledger_scoped_per_agent(project: Path) -> None:
  read(project, ".claude/rules/py-rule.md")
  read(project, "docs/ref.md")
  assert edit(project, "hpcperfstats/x.py") is None
  out = edit(project, "hpcperfstats/x.py", agent="sub1")
  assert decision(out) == "deny"
  assert "agent `sub1`" in reason(out)
  read(project, ".claude/rules/py-rule.md", agent="sub1")
  read(project, "docs/ref.md", agent="sub1")
  assert edit(project, "hpcperfstats/x.py", agent="sub1") is None
  assert {r["kind"] for r in ledger(project, "sub1")} == {"read"}


def test_ledger_resets_on_compact(project: Path) -> None:
  read(project, ".claude/rules/py-rule.md")
  read(project, "docs/ref.md")
  assert edit(project, "hpcperfstats/x.py") is None
  run_hook(project, "session-start", {"session_id": SID, "source": "compact"})
  assert decision(edit(project, "hpcperfstats/x.py")) == "deny"
  read(project, ".claude/rules/py-rule.md")
  read(project, "docs/ref.md")
  assert edit(project, "hpcperfstats/x.py") is None
  run_hook(project, "session-start", {"session_id": SID, "source": "startup"})
  assert edit(project, "hpcperfstats/x.py") is None


def test_compact_instructions_loaded_starts_epoch(project: Path) -> None:
  read(project, "docs/ref.md")
  for rel in (".claude/rules/py-rule.md", ".claude/rules/hooks-rule.md"):
    run_hook(
      project,
      "instructions-loaded",
      {
        "session_id": SID,
        "file_path": str(project / rel),
        "load_reason": "compact",
      },
    )
  kinds = [r["kind"] for r in ledger(project)]
  assert kinds == ["read", "epoch", "loaded", "loaded"]
  out = edit(project, "hpcperfstats/x.py")
  assert str(project / "docs/ref.md") in reason(out)
  assert f"Read {project / '.claude/rules/py-rule.md'} [" not in reason(out)


def _transcript(tmp_path: Path, project: Path, kept: dict, when: float) -> Path:
  """A transcript whose last compaction kept the Read calls in ``kept``.

  ``kept`` maps a checkout-relative path to whether its tool_result was kept.
  """
  rows, uuids = [], []
  for i, (rel, with_result) in enumerate(kept.items()):
    use = {
      "uuid": f"use{i}",
      "cwd": str(project),
      "message": {
        "content": [
          {
            "type": "tool_use",
            "id": f"t{i}",
            "name": "Read",
            "input": {"file_path": str(project / rel)},
          }
        ]
      },
    }
    res = {
      "uuid": f"res{i}",
      "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}"}]},
    }
    rows += [use, res]
    uuids += [use["uuid"]] + ([res["uuid"]] if with_result else [])
  stamp = datetime.fromtimestamp(when, UTC).isoformat()
  rows.append(
    {
      "type": "system",
      "subtype": "compact_boundary",
      "uuid": "b1",
      "timestamp": stamp.replace("+00:00", "Z"),
      "compactMetadata": {"preservedMessages": {"uuids": uuids}},
    }
  )
  path = tmp_path / "t.jsonl"
  path.write_text("".join(json.dumps(r) + "\n" for r in rows))
  return path


def _edit_with_transcript(
  project: Path, transcript: Path, agent: str | None = None
) -> dict | None:
  payload = {
    "session_id": SID,
    "cwd": str(project),
    "transcript_path": str(transcript),
    "tool_name": "Edit",
    "tool_input": {"file_path": str(project / "hpcperfstats/x.py")},
  }
  if agent:
    payload["agent_id"] = agent
  return run_hook(project, "pre-edit", payload)


BOTH_KEPT = {".claude/rules/py-rule.md": True, "docs/ref.md": True}


def test_compaction_keeps_reads_it_preserved(
  project: Path, tmp_path: Path
) -> None:
  """Regression: the gate asked again for rules a compaction kept in context.

  A compaction keeps its last messages verbatim, Read results included, but
  the new epoch dropped their ledger rows (2026-12-05: four rules read at
  09:11 were still in context after the 09:12:53 compaction). The boundary
  row lands after the epoch starts, so the next hook call carries them, once.
  """
  read(project, ".claude/rules/py-rule.md")
  read(project, "docs/ref.md")
  run_hook(project, "session-start", {"session_id": SID, "source": "compact"})
  transcript = _transcript(tmp_path, project, BOTH_KEPT, time.time())
  assert _edit_with_transcript(project, transcript) is None
  carried = {r["path"] for r in ledger(project) if r.get("carried")}
  assert carried == set(BOTH_KEPT)
  assert _edit_with_transcript(project, transcript) is None
  assert [r["kind"] for r in ledger(project)].count("carried") == 1


def test_compaction_carry_needs_the_kept_result(
  project: Path, tmp_path: Path
) -> None:
  run_hook(project, "session-start", {"session_id": SID, "source": "compact"})
  kept = {".claude/rules/py-rule.md": True, "docs/ref.md": False}
  out = _edit_with_transcript(
    project, _transcript(tmp_path, project, kept, time.time())
  )
  assert str(project / "docs/ref.md") in reason(out)
  assert f"Read {project / '.claude/rules/py-rule.md'} [" not in reason(out)


def test_compaction_carry_waits_for_this_epochs_boundary(
  project: Path, tmp_path: Path
) -> None:
  """An earlier compaction's boundary is not this epoch's: nothing carries."""
  run_hook(project, "session-start", {"session_id": SID, "source": "compact"})
  old = _transcript(tmp_path, project, BOTH_KEPT, time.time() - 3600)
  assert decision(_edit_with_transcript(project, old)) == "deny"
  assert "carried" not in [r["kind"] for r in ledger(project)]


def test_compaction_carry_is_main_agent_only(
  project: Path, tmp_path: Path
) -> None:
  run_hook(
    project,
    "session-start",
    {"session_id": SID, "source": "compact", "agent_id": "sub1"},
  )
  transcript = _transcript(tmp_path, project, BOTH_KEPT, time.time())
  out = _edit_with_transcript(project, transcript, "sub1")
  assert decision(out) == "deny"


def test_gate_uses_ledger_not_transcript(project: Path, tmp_path: Path) -> None:
  transcript = tmp_path / "t.jsonl"
  row = {
    "type": "assistant",
    "message": {
      "content": [
        {
          "type": "tool_use",
          "name": "Read",
          "input": {"file_path": str(project / ".claude/rules/py-rule.md")},
        }
      ]
    },
  }
  transcript.write_text(json.dumps(row) + "\n")
  payload = {
    "session_id": SID,
    "transcript_path": str(transcript),
    "tool_name": "Edit",
    "tool_input": {"file_path": str(project / "hpcperfstats/x.py")},
  }
  out = run_hook(project, "pre-edit", payload)
  assert "py-rule.md" in reason(out)


def test_gate_exception_denies(project: Path) -> None:
  out = run_hook(project, "pre-edit", "{not json")
  assert decision(out) == "deny"
  assert "JSONDecodeError" in reason(out)
  (project / ".claude/hooks/hook_plan_checks.py").unlink()
  _load_plan_rules(project)
  out = edit(project, ".plans/p.plan.md", tool_name="Write", content="# P\n")
  assert decision(out) == "deny"
  assert "hook_plan_checks" in reason(out)
  stop = {"session_id": SID, "last_assistant_message": "done"}
  assert run_hook(project, "stop", stop) is None


def test_stop_delegates_to_hook_stop(project: Path) -> None:
  _write(
    project / ".claude/hooks/hook_stop.py",
    "def run_stop(payload, project_dir):\n"
    "  return {'decision': 'block', 'reason': str(project_dir)}\n",
  )
  out = run_hook(project, "stop", {"session_id": SID})
  assert out == {"decision": "block", "reason": str(project)}


def test_plan_dir_gated(project: Path) -> None:
  out = edit(project, ".plans/p.plan.md", tool_name="Write", content="# P\n")
  assert decision(out) == "deny"
  assert "plan-creation-contract.md" in reason(out)
  assert "skill `operator-commands`" in reason(out)
  _load_plan_rules(project)
  assert (
    edit(project, ".plans/p.plan.md", tool_name="Write", content="# P\n")
    is None
  )
  out = edit(project, ".plans/p.plan.md", tool_name="Write", content="BAD\n")
  assert "BAD marker in .plans/p.plan.md" in reason(out)
  _write(project / ".plans/p.plan.md", "# P\nok\n")
  out = edit(project, ".plans/p.plan.md", old_string="ok", new_string="BAD")
  assert decision(out) == "deny"
  out = edit(project, ".unlazy/s/PLAN.md")
  assert "unlazy-scope-lifecycle.md" in reason(out)


def test_hooks_dir_gated(project: Path) -> None:
  for rel in (".claude/hooks/hook_gate.py", ".claude/settings.json"):
    assert "hooks-rule.md" in reason(edit(project, rel))
  read(project, ".claude/rules/hooks-rule.md")
  assert (
    edit(project, ".claude/hooks/new.py", tool_name="Write", content="") is None
  )


def test_excluded_paths_never_gated(project: Path) -> None:
  _write(project / ".claude/rules/everything.md", _rule(["**"]))
  assert decision(edit(project, "anything.txt")) == "deny"
  for rel in (
    ".claude/state/x/main.jsonl",
    ".claude/settings.local.json",
    "test_runs/a/b.log",
  ):
    assert edit(project, rel) is None
  assert (
    run_hook(
      project,
      "pre-edit",
      {"session_id": SID, "tool_input": {"file_path": "/elsewhere/x.py"}},
    )
    is None
  )


def test_profile_container_monitor_dual(project: Path) -> None:
  read(project, ".claude/rules/monitor/mon-rule.md", agent="mon1")
  read(project, ".claude/rules/py-rule.md")
  read(project, "docs/ref.md")
  mon, cont = "monitor/src/a.c", "hpcperfstats/x.py"

  def prof(value: str | None, rel: str) -> dict | None:
    env = {} if value is None else {"HPCPERFSTATS_AGENT_PROFILE": value}
    if hook_rules.is_monitor_path(rel):
      return mon_edit(project, rel, env=env)
    return edit(project, rel, env=env)

  out = prof(None, mon)
  assert decision(out) == "ask"
  assert "`container`" in reason(out)
  assert decision(prof("container", mon)) == "ask"
  assert prof("container", cont) is None
  assert prof("monitor", mon) is None
  out = prof("monitor", cont)
  assert decision(out) == "ask"
  assert "`monitor`" in reason(out)
  assert prof("dual", mon) is None
  assert prof("dual", cont) is None
  out = prof("bogus", cont)
  assert decision(out) == "deny"
  assert "bogus" in reason(out)


def test_monitor_rule_required_on_monitor_paths(project: Path) -> None:
  out = mon_edit(project, "monitor/src/a.c", env=DUAL)
  assert ".claude/rules/monitor/mon-rule.md" in reason(out)
  assert "py-rule" not in reason(out)


def test_only_the_monitor_agent_edits_monitor(project: Path) -> None:
  read(project, ".claude/rules/monitor/mon-rule.md", agent="mon1")
  _load_py_rule(project)
  read(project, ".claude/rules/py-rule.md", agent="gp1")
  read(project, "docs/ref.md", agent="gp1")
  mon, cont = "monitor/src/a.c", "hpcperfstats/x.py"
  for who in (
    {},
    {"agent": "gp1", "agent_type": "general-purpose"},
    {"agent": "fk1", "agent_type": "fork"},
  ):
    out = edit(project, mon, env=DUAL, **who)
    assert decision(out) == "deny", who
    assert 'subagent_type "monitor"' in reason(out)
  assert mon_edit(project, mon, env=DUAL) is None
  out = mon_edit(project, cont, env=DUAL)
  assert decision(out) == "deny"
  assert "edits only monitor/" in reason(out)
  assert edit(project, cont, env=DUAL) is None
  assert edit(project, cont, env=DUAL, agent="gp1") is None


def test_monitor_agent_type_falls_back_to_subagent_start_row(
  project: Path,
) -> None:
  run_hook(
    project,
    "subagent-start",
    {"session_id": SID, "agent_id": "mon1", "agent_type": "monitor"},
  )
  read(project, ".claude/rules/monitor/mon-rule.md", agent="mon1")
  assert edit(project, "monitor/src/a.c", agent="mon1", env=DUAL) is None


def test_neutral_paths_take_either_agent(project: Path) -> None:
  for rel in (
    ".plans/notes.md",
    "CLAUDE.md",
    ".unlazy/s/GATES.md",
    "hpcperfstats/tests/test_claude_hooks.py",
    "hpcperfstats/tests/test_dev_setup_layout.py",
  ):
    assert hook_rules.path_stack(rel) is None, rel
  assert hook_rules.path_stack("hpcperfstats/tests/test_x.py") == "container"
  assert hook_rules.path_stack("monitor/src/a.c") == "monitor"
  read(project, ".claude/rules/hooks-rule.md", agent="mon1")
  assert mon_edit(project, ".claude/hooks/x.py", env=DUAL) is None
  read(project, ".claude/rules/hooks-rule.md")
  assert edit(project, ".claude/hooks/x.py", env=DUAL) is None


def test_other_stack_rule_load_locks_the_agent_out(project: Path) -> None:
  _write(
    project / ".claude/rules/claude-config-layout.md", _rule([".claude/**"])
  )
  read(project, ".claude/rules/monitor/mon-rule.md", agent="mon1")
  read(project, ".claude/rules/claude-config-layout.md", agent="mon1")
  assert mon_edit(project, "monitor/src/a.c", env=DUAL) is None
  read(project, ".claude/rules/py-rule.md", agent="mon1")
  out = mon_edit(project, "monitor/src/a.c", env=DUAL)
  assert decision(out) == "deny"
  assert ".claude/rules/py-rule.md" in reason(out)
  assert "fresh monitor agent" in reason(out)
  _load_py_rule(project)
  assert edit(project, "hpcperfstats/x.py", env=DUAL) is None
  run_hook(
    project,
    "instructions-loaded",
    {
      "session_id": SID,
      "cwd": str(project),
      "file_path": str(project / ".claude/rules/monitor/mon-rule.md"),
      "load_reason": "path_glob_match",
    },
  )
  out = edit(project, "hpcperfstats/x.py", env=DUAL)
  assert decision(out) == "deny"
  assert "loaded monitor rules" in reason(out)


def _glob_load(project: Path, rule: str, trigger: str | None, agent: str):
  payload = {
    "session_id": SID,
    "cwd": str(project),
    "agent_id": agent,
    "file_path": str(project / rule),
    "load_reason": "path_glob_match",
  }
  if trigger is not None:
    payload["trigger_file_path"] = trigger
  run_hook(project, "instructions-loaded", payload)


@pytest.mark.parametrize(
  ("trigger", "locked"),
  [
    (".plans/p.plan.md", False),
    (".claude/rules/claude-config-layout.md", False),
    ("docs/plans/PLAN_TEMPLATE.md", False),
    ("hpcperfstats/x.py", True),
    (None, True),
  ],
)
def test_neutral_triggered_glob_load_does_not_cross_stacks(
  project: Path, trigger: str | None, locked: bool
) -> None:
  """A container rule Claude Code attaches because a monitor agent read a
  neutral file is disregarded by the stack check; a load triggered by a
  container file, or one with no trigger recorded, still locks it out."""
  read(project, ".claude/rules/monitor/mon-rule.md", agent="mon1")
  abs_trigger = None if trigger is None else str(project / trigger)
  _glob_load(project, ".claude/rules/py-rule.md", abs_trigger, "mon1")
  out = mon_edit(project, "monitor/src/a.c", env=DUAL)
  assert (decision(out) == "deny") is locked
  if locked:
    assert ".claude/rules/py-rule.md" in reason(out)


def test_relative_neutral_trigger_is_disregarded(project: Path) -> None:
  read(project, ".claude/rules/monitor/mon-rule.md", agent="mon1")
  _glob_load(project, ".claude/rules/py-rule.md", ".plans/p.plan.md", "mon1")
  assert mon_edit(project, "monitor/src/a.c", env=DUAL) is None


def test_read_of_other_stack_rule_still_locks_after_neutral_load(
  project: Path,
) -> None:
  read(project, ".claude/rules/monitor/mon-rule.md", agent="mon1")
  _glob_load(
    project, ".claude/rules/py-rule.md", str(project / ".plans/p.md"), "mon1"
  )
  read(project, ".claude/rules/py-rule.md", agent="mon1")
  assert decision(mon_edit(project, "monitor/src/a.c", env=DUAL)) == "deny"


def test_claude_md_counts_as_a_container_rule(project: Path) -> None:
  _write(project / "CLAUDE.md", "# Project\n")
  read(project, ".claude/rules/monitor/mon-rule.md", agent="mon1")
  read(project, "CLAUDE.md", agent="mon1")
  out = mon_edit(project, "monitor/src/a.c", env=DUAL)
  assert decision(out) == "deny"
  assert "CLAUDE.md" in reason(out)


def test_cross_stack_globs_do_not_require_other_stack_rules(
  project: Path,
) -> None:
  _write(project / ".claude/rules/readme-rule.md", _rule(["**/README.md"]))
  read(project, ".claude/rules/monitor/mon-rule.md", agent="mon1")
  assert mon_edit(project, "monitor/README.md", env=DUAL) is None
  out = edit(project, "README.md", env=DUAL)
  assert ".claude/rules/readme-rule.md" in reason(out)


def test_monitor_agent_needs_the_shared_always_on_rules(project: Path) -> None:
  _write(project / ".claude/rules/shared/general.md", _rule(None))
  read(project, ".claude/rules/monitor/mon-rule.md", agent="mon1")
  out = mon_edit(project, "monitor/src/a.c", env=DUAL)
  assert decision(out) == "deny"
  assert ".claude/rules/shared/general.md" in reason(out)
  read(project, ".claude/rules/shared/general.md", agent="mon1")
  assert mon_edit(project, "monitor/src/a.c", env=DUAL) is None
  _load_py_rule(project)
  assert edit(project, "hpcperfstats/x.py", env=DUAL) is None


def test_bash_writes_follow_the_stack_law(project: Path) -> None:
  (project / "monitor").mkdir()
  out = bash(project, "echo x > monitor/a.c", project)
  assert decision(out) == "deny"
  assert 'subagent_type "monitor"' in reason(out)
  assert bash(project, 'echo x > "$S/old.md"', project) is None


def test_prompt_keyword_extras(project: Path) -> None:
  out = run_hook(
    project, "prompt", {"session_id": SID, "prompt": "fix the bug in x"}
  )
  ctx = out["hookSpecificOutput"]["additionalContext"]
  assert ".claude/rules/" in ctx
  assert ".plans/" in ctx
  assert ".claude/rules/surgical-bug-fix-mandate.md" in ctx
  assert ".cursor" not in ctx
  row = ledger(project)[-1]
  assert row["kind"] == "prompt"
  assert row["keywords"] == ["bug", "monitor-bug"]
  assert "surgical-bug-fix-mandate" in row["rules"]
  read(project, ".claude/rules/py-rule.md")
  read(project, "docs/ref.md")
  out = edit(project, "hpcperfstats/x.py")
  assert "surgical-bug-fix-mandate.md" in reason(out)
  assert "prompt keyword: Bug/stall/timeout" in reason(out)
  assert edit(project, "README.md") is None
  run_hook(project, "prompt", {"session_id": SID, "prompt": "add a column"})
  assert edit(project, "hpcperfstats/x.py") is None


def test_post_tool_ledger_rows(project: Path) -> None:
  base = {"session_id": SID, "cwd": str(project)}
  calls = (
    (
      "Read",
      {"file_path": str(project / "docs/ref.md"), "offset": 3, "limit": 4},
    ),
    ("Skill", {"skill": "fe-skill"}),
    ("Bash", {"command": "ls"}),
    ("Write", {"file_path": str(project / "a.txt"), "content": ""}),
    ("NotebookEdit", {"notebook_path": str(project / "n.ipynb")}),
    ("Grep", {"pattern": "x"}),
  )
  for tool, ti in calls:
    run_hook(
      project, "post-tool", {**base, "tool_name": tool, "tool_input": ti}
    )
  rows = [{k: v for k, v in r.items() if k != "ts"} for r in ledger(project)]
  assert rows == [
    {"kind": "read", "path": "docs/ref.md", "offset": 3, "limit": 4},
    {"kind": "skill", "name": "fe-skill"},
    {"kind": "bash", "command": "ls"},
    {"kind": "edit", "path": "a.txt"},
    {"kind": "edit", "path": "n.ipynb"},
  ]


def test_subagent_lifecycle_rows(project: Path) -> None:
  base = {"session_id": SID, "cwd": str(project), "agent_type": "general"}
  run_hook(project, "subagent-start", {**base, "agent_id": "a1"})
  run_hook(project, "subagent-stop", {**base, "agent_id": "a1"})
  run_hook(project, "subagent-stop", base)  # no agent_id: nothing recorded
  rows = [
    {k: v for k, v in r.items() if k != "ts"} for r in ledger(project, "a1")
  ]
  assert rows == [
    {"kind": "subagent_start", "agent_type": "general"},
    {"kind": "subagent_stop", "agent_type": "general"},
  ]
  assert not (project / ".claude" / "state" / SID / "main.jsonl").exists()


def _tool_result(**fields) -> str:
  return json.dumps({"type": "user", "toolUseResult": fields}) + "\n"


@pytest.mark.parametrize(
  ("live_ids", "transcript", "background"),
  [
    # Its own backgrounded Bash (or Monitor, or async agent) is still live.
    (["b-own"], _tool_result(backgroundTaskId="b-own"), True),
    (["m-own"], _tool_result(taskId="m-own", persistent=False), True),
    (
      ["a-child"],
      _tool_result(isAsync=True, status="async_launched", agentId="a-child"),
      True,
    ),
    # Live work of the session that this agent did not start.
    (["b-sibling", "a1"], _tool_result(backgroundTaskId="b-own"), False),
    # Its own background work already ended.
    ([], _tool_result(backgroundTaskId="b-own"), False),
    # Unreadable transcript lines or no transcript: unknown, so finished.
    (["b-own"], "not json\n", False),
    (["b-own"], None, False),
  ],
)
def test_subagent_stop_marks_live_own_background_work(
  project: Path, tmp_path: Path, live_ids, transcript, background
) -> None:
  """SubagentStop ``background_tasks`` lists live work of the whole session;
  the stop is a pause only when one of them was started by this agent (an id
  in its own transcript's tool results)."""
  payload = {
    "session_id": SID,
    "cwd": str(project),
    "agent_id": "a1",
    "agent_type": "general",
    "background_tasks": [
      {"id": i, "type": "shell", "status": "running"} for i in live_ids
    ],
  }
  if transcript is not None:
    path = tmp_path / "agent-a1.jsonl"
    path.write_text(transcript)
    payload["agent_transcript_path"] = str(path)
  run_hook(project, "subagent-stop", payload)
  (row,) = ledger(project, "a1")
  assert row.get("background", False) is background


def test_settings_wire_subagent_lifecycle() -> None:
  settings = json.loads((STAGED / "settings.json").read_text())
  for event, arg in (
    ("SubagentStart", "subagent-start"),
    ("SubagentStop", "subagent-stop"),
  ):
    args = [h["args"] for g in settings["hooks"][event] for h in g["hooks"]]
    assert [
      "${CLAUDE_PROJECT_DIR}/.claude/hooks/hpc_claude_hooks.py",
      arg,
    ] in args


def _git(repo: Path, *args: str) -> None:
  subprocess.run(
    [
      "git",
      "-C",
      str(repo),
      "-c",
      "user.name=t",
      "-c",
      "user.email=t@t",
      *args,
    ],
    check=True,
    capture_output=True,
  )


def bash(project: Path, command: str, cwd: Path) -> dict | None:
  payload = {
    "session_id": SID,
    "cwd": str(cwd),
    "tool_name": "Bash",
    "tool_input": {"command": command},
  }
  return run_hook(project, "pre-bash", payload)


def test_stash_guard_bash_hook(project: Path, tmp_path: Path) -> None:
  repo = tmp_path / "repo"
  repo.mkdir()
  _git(repo, "init", "-q")
  _write(repo / "a.txt", "a\n")
  _write(repo / "b.txt", "b\n")
  _git(repo, "add", "a.txt", "b.txt")
  _git(repo, "commit", "-q", "-m", "init")
  hook = _write(repo / ".git" / "hooks" / "pre-commit", "#!/bin/sh\nexit 0\n")
  hook.chmod(0o755)
  _write(repo / "b.txt", "other session's work\n")
  r = str(repo)
  for cmd in (
    f"git -C {r} commit -m x",
    f"cd {r} && git commit -m x",
    "git commit -m x",
    f"bash -c 'git -C {r} commit -m x'",
    f"git -C {r} -c core.editor=true commit -m x",
  ):
    out = bash(project, cmd, repo)
    assert decision(out) == "deny", cmd
    assert "COMMIT WOULD STASH" in reason(out)
  for cmd in (
    f"ISOLATED_COMMIT_BYPASS=1 git -C {r} commit -m x",
    "export ISOLATED_COMMIT_BYPASS=1; git commit -m x",
    "git isolated-commit -m x -- a.txt",
    "git status && git diff",
    "cat <<EOF\ngit add -A\nEOF",
    "git add a.txt",
    "echo git commit",
  ):
    assert bash(project, cmd, repo) is None, cmd
  _git(repo, "checkout", "--", "b.txt")
  assert bash(project, "git commit -m nope", repo) is None
  for cmd, needle in (
    ("git commit --no-verify -m x", "--no-verify"),
    ("git commit -nm x", "skips the git hooks"),
    ("git push --no-verify", "--no-verify"),
    ("git -c core.hooksPath=/dev/null commit -m x", "core.hooksPath"),
    ("git add -A", "git add -A"),
    ("git add --all", "git add --all"),
    ("git add .", "git add ."),
    ("git -C x add -Av", "git add -Av"),
  ):
    out = bash(project, cmd, repo)
    assert decision(out) == "deny", cmd
    assert needle in reason(out), cmd
  assert bash(project, "git commit -m 'no n here'", repo) is None


BASH_WRITES_TO_GATED_FILE = (
  "echo x > hpcperfstats/x.py",
  "echo x >>hpcperfstats/x.py",
  "echo x &> hpcperfstats/x.py",
  "sed -i 's/a/b/' hpcperfstats/x.py",
  "sed -i.bak -e s/a/b/ -e s/c/d/ hpcperfstats/x.py",
  "sed --in-place s/a/b/ hpcperfstats/x.py",
  "perl -pi -e 's/a/b/' hpcperfstats/x.py",
  "printf x | tee -a hpcperfstats/x.py",
  "cp /tmp/a hpcperfstats/x.py",
  "mv -f /tmp/x.py hpcperfstats",
  "install -m 644 /tmp/a hpcperfstats/x.py",
  "dd if=/tmp/a of=hpcperfstats/x.py",
  "truncate -s 0 hpcperfstats/x.py",
  "cd hpcperfstats && sed -i s/a/b/ x.py",
  "bash -c 'echo x > hpcperfstats/x.py'",
  "sudo tee hpcperfstats/x.py < /tmp/a",
  "python3 -c \"open('hpcperfstats/x.py', 'w').write('x')\"",
  'python3 -c "import pathlib; '
  "pathlib.Path('hpcperfstats/x.py').write_text('x')\"",
  "python3 - <<'EOF'\np = 'hpcperfstats/x.py'\nopen(p, 'a').write('x')\nEOF",
  "python3 -c \"import os; os.replace('/tmp/a', 'hpcperfstats/x.py')\"",
  "node -e \"require('fs').writeFileSync('hpcperfstats/x.py', 'x')\"",
)


def _load_py_rule(project: Path) -> None:
  read(project, ".claude/rules/py-rule.md")
  read(project, "docs/ref.md")


@pytest.mark.parametrize("command", BASH_WRITES_TO_GATED_FILE)
def test_bash_write_to_gated_file_needs_its_rules(
  project: Path, command: str
) -> None:
  (project / "hpcperfstats").mkdir()
  out = bash(project, command, project)
  assert decision(out) == "deny", command
  assert "hpcperfstats/x.py" in reason(out)
  assert str(project / ".claude/rules/py-rule.md") in reason(out)
  _load_py_rule(project)
  assert bash(project, command, project) is None, command


@pytest.mark.parametrize(
  "command",
  (
    "echo x > /tmp/y",
    "ls > /dev/null 2>&1",
    "sed -n 1p hpcperfstats/x.py",
    "sed 's/a/b/' hpcperfstats/x.py > /tmp/y",
    "cat hpcperfstats/x.py | tee /tmp/y",
    "cp hpcperfstats/x.py /tmp/y",
    "make check 2>&1 | tail -n 5",
    "echo x > README.md",
    "pytest -q 2>&1 | tee test_runs/x.log",
    "python3 -c \"print(open('hpcperfstats/x.py').read())\"",
    "python3 -c \"open('/tmp/y', 'w').write(open('hpcperfstats/x.py').read())\"",
    "grep -E 'a|>' hpcperfstats/x.py",
    "cat <<EOF\necho x > hpcperfstats/x.py\nEOF",
  ),
)
def test_bash_reads_and_ungated_writes_pass(
  project: Path, command: str
) -> None:
  assert bash(project, command, project) is None, command


def test_bash_write_to_live_plan_is_refused_even_with_rules_loaded(
  project: Path,
) -> None:
  _load_plan_rules(project)
  out = bash(project, "sed -i s/a/b/ .plans/a.plan.md", project)
  assert decision(out) == "deny"
  assert "Edit or Write" in reason(out)


def test_post_tool_records_bash_write_targets_as_edits(project: Path) -> None:
  command = "cd hpcperfstats && sed -i s/a/b/ x.py > /tmp/log"
  run_hook(
    project,
    "post-tool",
    {
      "session_id": SID,
      "cwd": str(project),
      "tool_name": "Bash",
      "tool_input": {"command": command},
    },
  )
  rows = [{k: v for k, v in r.items() if k != "ts"} for r in ledger(project)]
  assert rows == [
    {"kind": "bash", "command": command},
    {"kind": "edit", "path": "hpcperfstats/x.py"},
  ]


GLOB_CASES = (
  ("hpcperfstats/*.py", "hpcperfstats/a.py", True),
  ("hpcperfstats/*.py", "hpcperfstats/sub/a.py", False),
  ("hpcperfstats/**/*.py", "hpcperfstats/a.py", True),
  ("hpcperfstats/**/*.py", "hpcperfstats/a/b/c.py", True),
  ("hpcperfstats/**", "hpcperfstats", False),
  ("hpcperfstats/**", "hpcperfstats/a/b", True),
  ("**/*.md", "README.md", True),
  ("**/*.md", "docs/a/b.md", True),
  ("**", "a/b/c", True),
  ("*.md", "README.md", True),
  ("*.md", "docs/a.md", False),
  ("docs/*", "docs/a.md", True),
  ("docs/*", "docs/a/b.md", False),
  ("a/**/b.py", "a/b.py", True),
  ("a/**/b.py", "a/x/y/b.py", True),
  ("a/**/b.py", "ab.py", False),
  ("file?.txt", "file1.txt", True),
  ("file?.txt", "file12.txt", False),
  ("file?.txt", "file/.txt", False),
  ("[ab].py", "a.py", True),
  ("[ab].py", "c.py", False),
  ("[!ab].py", "c.py", True),
  ("[!ab].py", "a.py", False),
  ("[a-c]x", "bx", True),
  ("[ab.py", "[ab.py", False),
  ("[ab.py", "a.py", False),
  ("docs/", "docs/x.md", True),
  ("/docs/x.md", "docs/x.md", True),
  ("./docs/x.md", "docs/x.md", True),
  ("x.py", "sub/x.py", False),
  (".plans/*.plan.md", ".plans/a.plan.md", True),
  (".plans/*.plan.md", ".plans/old/a.plan.md", False),
  ("a.b", "axb", False),
  ("a\\*b", "a*b", True),
  ("a\\*b", "axb", False),
  # Brace sets, which Claude's paths: expands (regression: the gate treated
  # them literally, so a rule Claude loaded was never required).
  ("services-conf/**/*.{py,yaml,yml,conf}", "services-conf/a/b.yaml", True),
  ("services-conf/**/*.{py,yaml,yml,conf}", "services-conf/x.conf", True),
  ("services-conf/**/*.{py,yaml,yml,conf}", "services-conf/x.txt", False),
  ("*.{py,md}", "README.md", True),
  ("*.{py,md}", "a/README.md", False),
  ("a.{b,{c,d}}", "a.d", True),
  ("a.{b,{c,d}}", "a.e", False),
  ("{docs,tests}/**", "tests/x/y.py", True),
  ("x.{py}", "x.py", True),
  ("a\\{b,c\\}", "a{b,c}", True),
)


@pytest.mark.parametrize(("pattern", "path", "expected"), GLOB_CASES)
def test_glob_semantics(pattern: str, path: str, expected: bool) -> None:
  assert hook_rules.glob_match(pattern, path) is expected


FRONTMATTER_VARIANTS = {
  "block-double": '---\npaths:\n  - "a/**"\n  - "b/*.py"\n---\nx\n',
  "block-single": "---\npaths:\n  - 'a/**'\n  - 'it''s/x'\n---\nx\n",
  "block-plain": "---\npaths:\n  - a/**\n  - b/c.py # comment\n---\nx\n",
  "block-flush": '---\npaths:\n- "a/**"\n- b\nname: z\n---\nx\n',
  "flow": '---\npaths: ["a/**", "b/{x,y}.py"]\n---\nx\n',
  "flow-multiline": '---\npaths: [\n  "a/**",\n  "b"\n]\n---\nx\n',
  "scalar": '---\npaths: "only/**"\n---\nx\n',
  "escaped": '---\npaths:\n  - "a\\"b"\n  - "tab\\tx"\n---\nx\n',
  "no-paths": '---\ndescription: "a: b"\n---\nx\n',
  "no-frontmatter": "# Title\n\npaths:\n  - a\n",
  "comment-lines": '---\n# c\npaths:\n  # inner\n  - "a"\n\n  - "b"\n---\n',
  "other-keys-first": '---\nname: s\ndescription: d\npaths:\n  - "x/**"\n---\n',
}


def _yaml_paths(text: str):
  lines = text.splitlines()
  if not lines or lines[0].strip() != "---":
    return None
  try:
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
  except StopIteration:
    return None
  data = yaml.safe_load("\n".join(lines[1:end])) or {}
  value = data.get("paths") if isinstance(data, dict) else None
  if value is None:
    return None
  return (value,) if isinstance(value, str) else tuple(value)


def test_hook_frontmatter_parser_matches_yaml(tmp_path: Path) -> None:
  tree = tmp_path / ".claude" / "rules"
  for name, text in FRONTMATTER_VARIANTS.items():
    _write(tree / (name + ".md"), text)
  for f in sorted(tree.glob("*.md")):
    text = f.read_text()
    assert hook_rules.parse_frontmatter_paths(text) == _yaml_paths(text), f.name


def test_hook_frontmatter_parser_matches_yaml_staged_tree() -> None:
  rules = sorted((STAGED / "rules").rglob("*.md"))
  if not rules:
    pytest.skip("staged rules tree not generated yet (converter output)")
  staged = rules + sorted((STAGED / "skills").glob("*/SKILL.md"))
  for f in staged:
    text = f.read_text(encoding="utf-8")
    try:
      expected = _yaml_paths(text)
    except yaml.YAMLError:
      continue  # test_frontmatter_yaml_parses owns unparseable headers
    assert hook_rules.parse_frontmatter_paths(text) == expected, f


def test_keyword_tables_name_real_rules() -> None:
  # Only .claude/ counts: a name with no rule or skill file there is a dead
  # trigger.
  for row in hook_rules.KEYWORD_ROWS:
    for name in row.rules:
      if name == hook_rules.OPERATOR_SKILL:
        continue
      cands = [
        STAGED / "rules" / (name + ".md"),
        STAGED / "skills" / name.split("/")[-1] / "SKILL.md",
      ]
      assert any(c.is_file() for c in cands), (row.key, name)


def _tracked_files() -> list:
  out = subprocess.run(
    ["git", "-C", str(CHECKOUT), "ls-files"],
    capture_output=True,
    text=True,
    check=True,
  )
  return out.stdout.split()


@pytest.mark.parametrize(
  "rel",
  [
    "hpcperfstats-tools/hpcperfstats_tools/jobstats_cli.py",
    "hpcperfstats-tools/hpcperfstats_tools/sacct_gen.py",
    "hpcperfstats-tools/pyproject.toml",
    "tests/site_smoke/checks/tools.py",
  ],
)
def test_tools_changes_load_the_post_deploy_smoke_rule(rel: str) -> None:
  # A change to an hpcperfstats-tools CLI updates the deploy smoke tools
  # part in the same commit (post-deploy-checks-in-smoke.md law 7), so the
  # rule must load for the tools package files.
  names = {r.rel_path for r in hook_rules.rules_for_path(CHECKOUT, rel)}
  assert ".claude/rules/post-deploy-checks-in-smoke.md" in names


@pytest.mark.parametrize(
  "rel",
  [
    "hpcperfstats/analysis/metrics/lib/sentinel_profile.py",
    "hpcperfstats/analysis/metrics/update_metrics.py",
    "hpcperfstats/dbload/codon/feed_collapse.py",
    "hpcperfstats/dbload/lib/listend_db_ingest.py",
    "hpcperfstats/dbload/lib/sync_timedb_parsing.py",
    "hpcperfstats/dbload/sync_timedb.py",
    "hpcperfstats/listend.py",
  ],
)
def test_ingest_and_metrics_files_load_the_real_values_rule(rel: str) -> None:
  # Ingest writes only real readings to host_data and update_metrics does
  # the inference, so the rule must load on both sides of that boundary.
  names = {r.rel_path for r in hook_rules.rules_for_path(CHECKOUT, rel)}
  assert ".claude/rules/host-data-real-values-only.md" in names


@pytest.mark.parametrize(
  ("rel", "debug_logging"),
  [
    ("monitor/src/opa_source.c", True),
    ("monitor/src/opa_source.h", False),
    ("monitor/src/opa_umad.c", True),
    ("monitor/src/opa_umad_dyn.c", True),
    ("monitor/src/opa_stl_pma.c", False),
    ("monitor/src/opa_stl_pma.h", False),
  ],
)
def test_opa_umad_backend_files_load_the_opa_rules(
  rel: str, debug_logging: bool
) -> None:
  # The host_opa per-port source latch, the libibumad path and the shared
  # STL PMA codec follow the host_opa source law; the files that log at
  # begin or on MAD failure also follow the release logging law.
  names = {r.rel_path for r in hook_rules.rules_for_path(CHECKOUT, rel)}
  assert ".claude/rules/monitor/monitor-ib-sysfs-parsing.md" in names
  debug_rule = ".claude/rules/monitor/monitor-debug-vs-symbols.md"
  assert (debug_rule in names) is debug_logging


@pytest.mark.parametrize(
  ("rel", "governed"),
  [
    ("monitor/measurement/bin/campaign_joint_node.sh", True),
    ("monitor/measurement/bin/campaign_post_node.sh", True),
    ("monitor/measurement/bin/run_overhead_profile.sh", True),
    ("monitor/measurement/lib/remove_package.sh", True),
    ("monitor/measurement/tests/test_remove_package.py", True),
    ("monitor/measurement/tests/test_campaign_joint_node.py", True),
    ("monitor/measurement/RUNBOOK.md", True),
    ("monitor/scripts/campaign_pin_gate.sh", True),
    ("monitor/scripts/campaign_verify_node.sh", True),
    ("monitor/scripts/rpm_debug_shm_verify.sh", True),
    ("monitor/docs/how-to/run-correctness-campaign.md", True),
    ("monitor/src/monitor.c", False),
    ("monitor/scripts/build_static_bundle.sh", False),
    ("hpcperfstats/listend.py", False),
  ],
)
def test_campaign_harness_files_load_the_operator_node_testing_rule(
  rel: str, governed: bool
) -> None:
  # Every operator harness that installs hpcperfstatsd on a node must hand
  # the node back without the package (rpm -e and conf removal), so the rule
  # loads on the visit scripts, their helpers, tests and runbook docs only.
  names = {r.rel_path for r in hook_rules.rules_for_path(CHECKOUT, rel)}
  rule = ".claude/rules/monitor/monitor-operator-node-testing.md"
  assert (rule in names) is governed


def test_stack_rule_globs_stay_in_their_stack() -> None:
  # One agent per stack: Claude auto-loads a rule whose paths: match a read
  # file, so no rule glob may reach a tracked file of the other stack.
  files = _tracked_files()
  crossing = {}
  for rule in hook_rules.load_rules(CHECKOUT):
    stack = hook_rules.rule_stack(rule.rel_path)
    if not rule.paths or stack is None:
      continue
    hits = [
      f
      for f in files
      if hook_rules.path_stack(f) not in (None, stack)
      and hook_rules.matches_any(rule.paths, f)
    ]
    if hits:
      crossing[rule.rel_path] = hits[:3]
  assert not crossing


def test_no_rule_glob_reaches_another_stacks_rule_files() -> None:
  # The monitor agent must Read the shared rules and its monitor rules; a
  # container rule whose paths: match one of those files is auto-loaded with
  # it and the stack gate then denies every monitor edit (2026-12-07: four
  # container rules listed .claude/rules/monitor/** or shared/ files).
  files = [
    p.relative_to(CHECKOUT).as_posix()
    for p in (CHECKOUT / ".claude" / "rules").rglob("*.md")
  ]
  crossing = {}
  for rule in hook_rules.load_rules(CHECKOUT):
    stack = hook_rules.rule_stack(rule.rel_path)
    if not rule.paths or stack is None:
      continue
    hits = [
      f
      for f in files
      if (
        hook_rules.rule_stack(f) not in (None, stack)
        or f.startswith(hook_rules.SHARED_RULES_PREFIX)
      )
      and hook_rules.matches_any(rule.paths, f)
    ]
    if hits:
      crossing[rule.rel_path] = hits[:3]
  assert not crossing


def test_container_rule_globs_are_anchored() -> None:
  # Claude auto-loads rules with gitignore matching, where a glob with no slash
  # matches at any depth: `README.md` caught monitor/README.md and
  # `*.{py,yaml,yml,conf}` caught every monitor .py file, so a monitor agent
  # that read one was locked out of monitor edits (2026-12-07). Root files are
  # written `/README.md`.
  loose = {}
  for rule in hook_rules.load_rules(CHECKOUT):
    if rule.paths and hook_rules.rule_stack(rule.rel_path) == "container":
      bad = [p for p in rule.paths if "/" not in p.rstrip("/")]
      if bad:
        loose[rule.rel_path] = bad
  assert not loose


def test_shared_rules_are_always_on_and_stackless() -> None:
  shared = sorted((STAGED / "rules" / "shared").glob("*.md"))
  assert {f.stem for f in shared} >= {
    "agent-conduct",
    "engineering-laws",
    "no-silent-utility-removal",
    "operator-shell-blocks",
  }
  for f in shared:
    assert hook_rules.parse_frontmatter_paths(f.read_text()) is None, f
    rel = f.relative_to(CHECKOUT).as_posix()
    assert hook_rules.rule_stack(rel) is None, rel
  names = {r.rel_path for r in hook_rules.shared_always_on(CHECKOUT)}
  assert names == {f.relative_to(CHECKOUT).as_posix() for f in shared}


def test_monitor_agent_definition_starts_without_container_context() -> None:
  text = (STAGED / "agents" / "monitor.md").read_text(encoding="utf-8")
  head = yaml.safe_load(text.split("---")[1])
  assert head["name"] == hook_gate.MONITOR_AGENT_TYPE
  assert head["omitClaudeMd"] is True
  assert ".claude/rules/shared/" in text
  assert ".claude/rules/monitor/agent-discipline-core.md" in text


def _hook_files() -> list:
  return sorted(HOOKS_SRC.glob("*.py"))


def test_hooks_stdlib_only() -> None:
  files = _hook_files()
  assert {f.stem for f in files} >= set(C1_MODULES)
  allowed = (
    set(sys.stdlib_module_names) | {f.stem for f in files} | {"__future__"}
  )
  for f in files:
    tree = ast.parse(f.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
      if isinstance(node, ast.Import):
        names = [a.name for a in node.names]
      elif isinstance(node, ast.ImportFrom) and node.level == 0:
        names = [node.module or ""]
      else:
        continue
      for name in names:
        assert name.split(".")[0] in allowed, (f.name, name)


def test_hook_parses_on_system_python39() -> None:
  if not os.path.exists(SYSTEM_PY):
    pytest.skip("no /usr/bin/python3 on this host")
  code = (
    "import sys, ast\n"
    "for p in sys.argv[1:]:\n"
    "  compile(open(p).read(), p, 'exec')\n"
    "print(sys.version_info[:2])\n"
  )
  proc = subprocess.run(
    [SYSTEM_PY, "-I", "-c", code, *map(str, _hook_files())],
    capture_output=True,
    text=True,
    check=False,
  )
  assert proc.returncode == 0, proc.stderr


def test_hook_runs_fast(project: Path) -> None:
  import time

  read(project, ".claude/rules/py-rule.md")
  read(project, "docs/ref.md")
  start = time.monotonic()
  assert edit(project, "hpcperfstats/x.py") is None
  assert time.monotonic() - start < 1.0

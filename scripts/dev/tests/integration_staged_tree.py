"""Integration check of the staged Claude Code tree (scripts/dev/claude-tree).

Run once the staged tree is complete; prints ``INTEGRATION-OK`` only when
every check passes:

1. Every hook command in ``dot-claude/settings.json`` names a script that
   exists in ``dot-claude/hooks/``.
2. The skill index in ``CLAUDE.md.staged`` names exactly the staged skills
   (plus ``operator-commands``, which is not staged in this tree).
3. End to end through the real entry script under the system python3: in a
   temp project holding a copy of ``dot-claude/`` as ``.claude/``, an Edit of
   ``docs/plans/PLAN_TEMPLATE.md`` is denied naming a matching rule; after a
   PostToolUse Read of every rule that matches the path (and its imports) the
   same Edit is no longer denied.

Not collected by pytest (no ``test_`` prefix): it needs the whole staged tree.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_TREE = Path(__file__).resolve().parents[1] / "claude-tree"
_DOT = _TREE / "dot-claude"
_SYSTEM_PY = "/usr/bin/python3"
_TARGET = "docs/plans/PLAN_TEMPLATE.md"


def _hook_scripts() -> list[str]:
  """Return the basenames of every hook script settings.json runs."""
  settings = json.loads((_DOT / "settings.json").read_text())
  names = []
  for matchers in settings["hooks"].values():
    for matcher in matchers:
      for hook in matcher["hooks"]:
        names.append(Path(hook["args"][0]).name)
  return names


def check_settings_scripts_exist() -> list[str]:
  """Return one problem per settings.json hook script missing on disk."""
  return [
    f"settings.json runs missing hook script {name}"
    for name in sorted(set(_hook_scripts()))
    if not (_DOT / "hooks" / name).is_file()
  ]


def check_skill_index() -> list[str]:
  """Return problems when CLAUDE.md.staged and the skills dir disagree."""
  staged = {p.parent.name for p in (_DOT / "skills").glob("*/SKILL.md")}
  staged.add("operator-commands")
  text = (_TREE / "CLAUDE.md.staged").read_text()
  missing = sorted(n for n in staged if f"`{n}`" not in text)
  named = set(re.findall(r"`([a-z0-9-]+)`", text))
  unknown_dirs = sorted(
    n for n in named - staged if (_DOT / "skills" / n).exists()
  )
  problems = [f"CLAUDE.md.staged does not index skill {n}" for n in missing]
  problems += [
    f"index names a skill dir without SKILL.md: {n}" for n in unknown_dirs
  ]
  return problems


def _run_hook(project: Path, event: str, payload: dict) -> str:
  """Run the staged entry script for ``event`` and return its stdout."""
  proc = subprocess.run(
    (_SYSTEM_PY, str(project / ".claude/hooks/hpc_claude_hooks.py"), event),
    input=json.dumps(payload),
    capture_output=True,
    text=True,
    check=False,
    env={"CLAUDE_PROJECT_DIR": str(project), "PATH": "/usr/bin:/bin"},
    timeout=30,
  )
  return proc.stdout


def check_gate_end_to_end() -> list[str]:
  """Return problems from a deny-then-allow pre-edit run in a temp project."""
  with tempfile.TemporaryDirectory() as tmp:
    project = Path(tmp)
    shutil.copytree(_DOT, project / ".claude")
    target = project / _TARGET
    target.parent.mkdir(parents=True)
    target.write_text("# x\n")
    base = {"session_id": "integration", "cwd": str(project)}
    edit = dict(
      base,
      hook_event_name="PreToolUse",
      tool_name="Edit",
      tool_input={
        "file_path": str(target),
        "old_string": "x",
        "new_string": "y",
      },
    )
    first = _run_hook(project, "pre-edit", edit)
    if '"deny"' not in first:
      return [f"first Edit of {_TARGET} was not denied: {first[:300]!r}"]
    sys.path.insert(0, str(project / ".claude/hooks"))
    try:
      import hook_rules

      rules = hook_rules.rules_for_path(project, _TARGET)
    finally:
      sys.path.pop(0)
    if not rules:
      return [f"no staged rule matches {_TARGET}"]
    if not any(r.name in first for r in rules):
      return [f"deny names none of {[r.name for r in rules]}: {first[:300]!r}"]
    for rel in sorted(
      {r.rel_path for r in rules} | {i for r in rules for i in r.imports}
    ):
      read = dict(
        base,
        hook_event_name="PostToolUse",
        tool_name="Read",
        tool_input={"file_path": str(project / rel)},
        tool_response={},
      )
      _run_hook(project, "post-tool", read)
    second = _run_hook(project, "pre-edit", edit)
    if '"deny"' in second:
      return [f"Edit still denied after reading the rules: {second[:300]!r}"]
  return []


def main() -> int:
  """Run every check, print problems, and print INTEGRATION-OK when clean."""
  problems = check_settings_scripts_exist() + check_skill_index()
  if not problems:
    problems = check_gate_end_to_end()
  for problem in problems:
    print("FAIL", problem)
  if problems:
    return 1
  print("INTEGRATION-OK")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())

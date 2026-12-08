"""Rule ``paths:`` globs must stay inside their own stack the way Claude Code matches them.

Claude Code attaches a rule when a file it reads or edits matches the rule's ``paths:``, and it
matches a glob without a leading ``/`` at any depth: ``scripts/**`` also caught
``monitor/scripts/lib/live_spot_check.py`` (2026-12-07), so a monitor agent picked up container
rules after its edit and the one-agent-per-stack gate would deny its next monitor edit. The hook
itself anchors every glob at the checkout root (``hook_rules.glob_match`` strips a leading
``/``), so ``/scripts/**`` keeps the hook's meaning and only stops the any-depth match.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CHECKOUT / ".claude" / "hooks"))

import hook_rules  # noqa: E402


def _claude_match(pattern: str, rel_path: str) -> bool:
  """Claude Code's reading of a ``paths:`` glob: anchored with a leading ``/``, else any depth."""
  if pattern.startswith("/"):
    return hook_rules.glob_match(pattern, rel_path)
  segs = rel_path.split("/")
  return any(
    hook_rules.glob_match(pattern, "/".join(segs[i:])) for i in range(len(segs))
  )


def _tracked_files() -> list[str]:
  out = subprocess.run(
    ["git", "ls-files"],
    cwd=CHECKOUT,
    capture_output=True,
    text=True,
    check=True,
  ).stdout.split()
  assert any(f.startswith("monitor/") for f in out), (
    "git ls-files found no monitor files"
  )
  return out


def test_claude_match_models_any_depth_and_anchoring() -> None:
  assert _claude_match("scripts/**", "monitor/scripts/lib/live_spot_check.py")
  assert not _claude_match(
    "/scripts/**", "monitor/scripts/lib/live_spot_check.py"
  )
  assert _claude_match("/scripts/**", "scripts/dev/isolated_commit.py")
  assert hook_rules.glob_match("/scripts/**", "scripts/dev/isolated_commit.py")
  assert hook_rules.glob_match("scripts/**", "scripts/dev/isolated_commit.py")


def test_no_rule_glob_reaches_the_other_stacks_files() -> None:
  files = _tracked_files()
  other = {
    "container": [f for f in files if f.startswith("monitor/")],
    "monitor": [f for f in files if not f.startswith(("monitor/", ".claude/"))],
  }
  reach = {}
  for rule in hook_rules.load_rules(CHECKOUT):
    stack = hook_rules.rule_stack(rule.rel_path)
    if not rule.paths or stack not in other:
      continue
    for pat in rule.paths:
      hit = next((f for f in other[stack] if _claude_match(pat, f)), None)
      if hit:
        reach.setdefault(rule.rel_path, []).append(f"{pat} -> {hit}")
  assert not reach

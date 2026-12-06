"""Tests for ``.claude/hooks/hook_compact.py``: the Stop compaction advisor and PreCompact text.

Each test builds a throwaway project under ``tmp_path`` with ledger rows
(``.claude/state/<sid>/<agent>.jsonl``), the Stop gate state file and a JSONL transcript written
in the documented formats; the hook modules are the real ones from the checkout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
HOOKS = CHECKOUT / ".claude" / "hooks"
sys.path.insert(0, str(HOOKS))

import hook_compact  # noqa: E402

SID = "sess-c"
BIG = hook_compact.ADVISE_TOKENS + 12_000


def _assistant(tokens: int, sidechain: bool = False) -> dict:
  return {
    "type": "assistant",
    "isSidechain": sidechain,
    "message": {
      "usage": {
        "input_tokens": 2,
        "cache_creation_input_tokens": 1000,
        "cache_read_input_tokens": tokens - 1102,
        "output_tokens": 100,
      }
    },
  }


def _plan_edit(path: Path) -> dict:
  return {
    "type": "assistant",
    "message": {
      "content": [
        {"type": "tool_use", "name": "Edit", "input": {"file_path": str(path)}},
      ]
    },
  }


class Project:
  """A project dir with a transcript, a main ledger and the Stop gate state."""

  def __init__(self, root: Path):
    self.root = root
    self.transcript = root / "transcript.jsonl"
    self.transcript.write_text("")
    self.t = time.time() - 1000.0

  def say(self, *rows: dict) -> None:
    with self.transcript.open("a") as fh:
      for row in rows:
        fh.write(json.dumps(row) + "\n")

  def ledger(self, kind: str, **fields) -> None:
    self.t += 1.0
    path = self.root / ".claude" / "state" / SID / "main.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
      fh.write(json.dumps(dict(fields, kind=kind, ts=self.t)) + "\n")

  def close_passed(self) -> None:
    self.t += 1.0
    path = self.root / ".claude" / "state" / SID / "stop_blocks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"blocks": 0, "last_close_ts": self.t}))

  def payload(self, **extra) -> dict:
    return dict(
      {
        "session_id": SID,
        "transcript_path": str(self.transcript),
        "cwd": str(self.root),
      },
      **extra,
    )

  def advice(self):
    return hook_compact.advice(self.payload(), self.root)


@pytest.fixture
def proj(tmp_path):
  return Project(tmp_path)


def test_context_tokens_reads_latest_main_response(proj):
  proj.say(
    _assistant(300_000), _assistant(410_000), _assistant(90_000, sidechain=True)
  )
  proj.say({"type": "user", "message": {"content": "next"}})
  assert hook_compact.context_tokens(str(proj.transcript)) == 410_000
  assert hook_compact.context_tokens(str(proj.root / "missing.jsonl")) == 0


def test_no_advice_below_threshold(proj):
  proj.say(_assistant(hook_compact.ADVISE_TOKENS - 1))
  assert proj.advice() is None


def test_advice_at_boundary_then_only_after_more_growth(proj):
  proj.ledger("edit", path="hpcperfstats/x.py")
  proj.close_passed()
  proj.say(_assistant(BIG))
  msg = proj.advice()["systemMessage"]
  assert "/compact" in msg and f"{BIG // 1000}K" in msg
  assert proj.advice() is None
  proj.say(_assistant(BIG + hook_compact.READVISE_STEP_TOKENS))
  assert "/compact" in proj.advice()["systemMessage"]


def test_advice_again_after_context_shrank(proj):
  proj.say(_assistant(BIG + 50_000))
  assert proj.advice() is not None
  proj.say(_assistant(BIG))
  assert proj.advice() is not None


def test_no_advice_mid_edit_until_close_or_commit(proj):
  proj.close_passed()
  proj.ledger("edit", path="hpcperfstats/x.py")
  proj.say(_assistant(BIG))
  assert proj.advice() is None
  proj.ledger("bash", command="git isolated-commit -m fix -- hpcperfstats/x.py")
  assert proj.advice() is not None


def test_ungated_edits_do_not_block_advice(proj):
  proj.ledger("edit", path="test_runs/run1/log.txt")
  proj.say(_assistant(BIG))
  assert proj.advice() is not None


def test_no_advice_while_session_plan_has_open_todo(proj):
  plan = proj.root / ".plans" / "work.plan.md"
  plan.parent.mkdir()
  plan.write_text(
    "---\ntodos:\n  - id: step-a\n    status: in_progress\n---\n# Plan\n"
  )
  proj.say(_plan_edit(plan), _assistant(BIG))
  assert proj.advice() is None
  plan.write_text(
    "---\ntodos:\n  - id: step-a\n    status: completed\n---\n# Plan\n"
  )
  assert proj.advice() is not None


def test_advice_fails_open(proj, monkeypatch):
  def boom(_path):
    raise RuntimeError("bad transcript")

  monkeypatch.setattr(hook_compact, "context_tokens", boom)
  assert proj.advice() is None


def test_summary_instructions_name_plans_edits_and_rules(proj):
  plan = proj.root / ".plans" / "work.plan.md"
  plan.parent.mkdir()
  plan.write_text("---\ntodos:\n  - id: step-b\n    status: pending\n---\n")
  proj.say(_plan_edit(plan))
  proj.ledger("edit", path="hpcperfstats/old.py")
  proj.ledger("epoch")
  proj.ledger("read", path=".claude/rules/py-style.md")
  proj.ledger("read", path="hpcperfstats/x.py")
  for rel in ("hpcperfstats/x.py", "hpcperfstats/old.py", "test_runs/a.log"):
    (proj.root / rel).parent.mkdir(parents=True, exist_ok=True)
    (proj.root / rel).write_text("")
  proj.ledger("edit", path="hpcperfstats/x.py")
  proj.ledger("edit", path="test_runs/a.log")
  proj.ledger("edit", path="  return apply_flake_policy(finding)/n")
  proj.ledger("edit", path="hpcperfstats/deleted_or_misparsed.py")
  text = hook_compact.summary_instructions(
    proj.payload(custom_instructions="the listend stall"), proj.root
  )
  assert text.startswith("User focus for this compaction: the listend stall")
  assert "word for word" in text
  assert f"{plan}: step-b" in text
  edited = next(
    line for line in text.splitlines() if line.startswith("Files edited")
  )
  assert "hpcperfstats/x.py" in edited
  assert "old.py" not in edited and "test_runs" not in edited
  assert "apply_flake_policy" not in edited and "misparsed" not in edited
  rules = next(
    line for line in text.splitlines() if line.startswith("Rules and skills")
  )
  assert (
    ".claude/rules/py-style.md" in rules and "hpcperfstats/x.py" not in rules
  )


def test_summary_instructions_capped(proj):
  for i in range(200):
    proj.ledger("read", path=f".claude/rules/rule-{i:03d}-{'x' * 80}.md")
  text = hook_compact.summary_instructions(proj.payload(), proj.root)
  assert len(text) <= hook_compact.MAX_INSTRUCTIONS_CHARS
  assert "(and 160 more)" in text


def _run(proj, event: str, payload: dict) -> str:
  env = dict(os.environ, CLAUDE_PROJECT_DIR=str(proj.root))
  proc = subprocess.run(
    [sys.executable, str(HOOKS / "hpc_claude_hooks.py"), event],
    input=json.dumps(payload),
    capture_output=True,
    text=True,
    env=env,
    timeout=30,
    check=False,
  )
  assert proc.returncode == 0, proc.stderr
  return proc.stdout


def test_entry_point_pre_compact_prints_plain_instructions(proj):
  out = _run(
    proj, "pre-compact", proj.payload(trigger="auto", custom_instructions=None)
  )
  assert out.startswith("Compaction instructions (project PreCompact hook):")


def test_entry_point_stop_adds_advice_when_close_gate_allows(proj):
  proj.say(_assistant(BIG))
  out = json.loads(
    _run(proj, "stop", proj.payload(last_assistant_message="Answer."))
  )
  assert "/compact" in out["systemMessage"]


def test_settings_wire_pre_compact_for_manual_and_auto():
  settings = json.loads((CHECKOUT / ".claude" / "settings.json").read_text())
  groups = settings["hooks"]["PreCompact"]
  assert all("matcher" not in g for g in groups)
  args = [h["args"] for g in groups for h in g["hooks"]]
  assert [
    "${CLAUDE_PROJECT_DIR}/.claude/hooks/hpc_claude_hooks.py",
    "pre-compact",
  ] in args

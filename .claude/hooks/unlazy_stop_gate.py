#!/usr/bin/env python3
"""Stop hook: the unlazy gate, minus the cases that only the user or running work can clear.

The unlazy Stop hook blocks while the session's bound ``.unlazy/`` scope has unmet gates or
open dispatch waves. It cannot tell "the agent can still do something" from "the next step is
the user's" or "a background job has to finish first", so on its own it makes the agent loop or
re-ask the user. This wrapper runs it unchanged and, only when it would block, allows the stop
when the final assistant message shows the remaining work does not depend on the agent:

- the message ends by asking the user something (last non-empty line ends with ``?``); or
- it has a ``## Waiting on`` section whose every bullet is ``- you: <what>`` or
  ``- running: <what>``, and each ``running:`` claim is backed by a background task or agent
  that the transcript shows as launched and not yet finished.

Otherwise the block stands, with guidance appended.

When the unlazy hook does not block, the wrapper blocks on its own while a live plan
(``.plans/*.plan.md``) that this session edited (Edit / Write in the transcript) still has a
frontmatter todo at ``pending`` or ``in_progress``, under the same two exceptions. It blocks once
per stop (not while ``stop_hook_active``), so a plan waiting on the user cannot loop the agent.
stdlib only (system python3), like
``hpc_claude_hooks.py``. ``UNLAZY_STOP_HOOK`` overrides the unlazy hook path (tests).

``.unlazy/`` is resolved from the project dir (``CLAUDE_PROJECT_DIR``, else the checkout root
that holds this ``.claude/hooks/`` dir): the payload ``cwd`` handed to the unlazy hook is
replaced with it, so a session whose shell moved into a subdirectory still finds its scope.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

UNLAZY_HOOK_REL = Path(".claude") / "skills" / "unlazy" / "scripts" / "stop-hook.mjs"
WAITING_HEADING = re.compile(r"^#{2,3}\s+Waiting on\s*$", re.IGNORECASE)
WAITING_ITEM = re.compile(r"^\s*[-*]\s+(you|running)\s*:\s*\S", re.IGNORECASE)
BULLET = re.compile(r"^\s*[-*]\s+\S")
BG_BASH = re.compile(r"running in background with ID: ([A-Za-z0-9_-]+)")
BG_AGENT = re.compile(r"agentId: ([A-Za-z0-9_-]+)")
NOTIFY = re.compile(
  r"<task-id>([A-Za-z0-9_-]+)</task-id>.*?<status>([a-z_]+)</status>(.*?)</task-notification>",
  re.S,
)
HANDBACK = re.compile(r'<agent-message from="([A-Za-z0-9_-]+)">')
STILL_WORKING = "waiting on its own background work"
PLAN_FILE = re.compile(r"(^|/)\.plans/[^/]+\.plan\.md$")
TODO_ID = re.compile(r"^\s*-\s+id:\s*(\S+)")
TODO_STATUS = re.compile(r"^\s+status:\s*(\S+)")
OPEN_STATUSES = ("pending", "in_progress")
PLAN_EDIT_TOOLS = ("Edit", "Write", "MultiEdit")
GUIDANCE = (
  " Keep going on anything you can still do yourself. If every remaining item needs the user"
  " (a decision, an operator step, a commit) or running background work, end the final message"
  " with a '## Waiting on' section listing each item as '- you: <what>' or"
  " '- running: <what>', or end by asking the user the question you need answered."
)


def read_rows(path: str) -> list:
  rows = []
  try:
    with open(path, encoding="utf-8") as fh:
      for line in fh:
        line = line.strip()
        if line:
          try:
            rows.append(json.loads(line))
          except ValueError:
            pass
  except OSError:
    pass
  return rows


def row_texts(row: dict) -> list:
  """Every text string in a transcript row, tool results included."""
  content = (row.get("message") or {}).get("content")
  if isinstance(content, str):
    return [content]
  out = []
  for b in content or []:
    if not isinstance(b, dict):
      continue
    if b.get("type") == "text":
      out.append(b.get("text", ""))
    elif b.get("type") == "tool_result":
      inner = b.get("content")
      if isinstance(inner, str):
        out.append(inner)
      else:
        out.extend(x.get("text", "") for x in inner or [] if isinstance(x, dict))
  return out


def running_tasks(rows: list) -> set:
  """Background Bash tasks and agents launched in the transcript and not yet finished."""
  launched, finished = set(), set()
  for row in rows:
    for text in row_texts(row):
      if row.get("type") == "user" and "<task-notification>" in text:
        for tid, status, rest in NOTIFY.findall(text):
          if status != "completed" or STILL_WORKING not in rest:
            finished.add(tid)
      elif row.get("type") == "user":
        launched.update(BG_BASH.findall(text))
        if "Async agent launched" in text:
          launched.update(BG_AGENT.findall(text))
      finished.update(HANDBACK.findall(text))
  return launched - finished


def final_message(payload: dict, rows: list) -> str:
  msg = str(payload.get("last_assistant_message") or "")
  if msg:
    return msg
  for row in reversed(rows):
    if row.get("type") == "assistant":
      texts = [t for t in row_texts(row) if t.strip()]
      if texts:
        return texts[-1]
  return ""


def waiting_items(text: str) -> list | None:
  """Bullets of the ``## Waiting on`` section, or None when there is no such section."""
  lines = text.splitlines()
  for i, line in enumerate(lines):
    if WAITING_HEADING.match(line):
      items = []
      for nxt in lines[i + 1 :]:
        if nxt.startswith("#"):
          break
        if BULLET.match(nxt):
          items.append(nxt.strip())
      return items
  return None


def asks_user(text: str) -> bool:
  last = next((ln.strip() for ln in reversed(text.splitlines()) if ln.strip()), "")
  return last.endswith("?")


def verdict(text: str, running: set) -> tuple:
  """(allow, note) for a stop the unlazy hook wanted to block."""
  items = waiting_items(text)
  if items is not None:
    bad = [it for it in items if not WAITING_ITEM.match(it)]
    if not items or bad:
      return False, (
        " The '## Waiting on' section must list only '- you: ...' or '- running: ...' items"
        + (f"; not: {bad[0][:80]}" if bad else "")
        + "."
      )
    if any(it.lower().lstrip("-* ").startswith("running") for it in items) and not running:
      return False, (
        " The '## Waiting on' section names running work, but no background task or agent is"
        " running in this session; continue with that work instead."
      )
    return True, "waiting on: " + "; ".join(it.lstrip("-* ") for it in items)[:400]
  if asks_user(text):
    return True, "waiting on the user's answer"
  return False, ""


def edited_plans(rows: list) -> list:
  """Live plan files this session edited with Edit / Write, in first-edit order."""
  seen = []
  for row in rows:
    if row.get("type") != "assistant":
      continue
    for b in (row.get("message") or {}).get("content") or []:
      if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in PLAN_EDIT_TOOLS:
        path = str((b.get("input") or {}).get("file_path") or "")
        if PLAN_FILE.search(path) and path not in seen:
          seen.append(path)
  return seen


def open_todos(path: str) -> list:
  """Frontmatter todo ids still ``pending`` / ``in_progress``; none when unreadable."""
  try:
    text = Path(path).read_text(encoding="utf-8")
  except OSError:
    return []
  if not text.startswith("---"):
    return []
  out, todo = [], None
  for line in text[3:].split("\n---", 1)[0].splitlines():
    m = TODO_ID.match(line)
    if m:
      todo = m.group(1)
    elif todo and (m := TODO_STATUS.match(line)):
      if m.group(1) in OPEN_STATUSES:
        out.append(todo)
      todo = None
  return out


def plan_block_reason(rows: list) -> str:
  """Why to keep going on this session's plans, or empty when none has open todos."""
  parts = [
    f"{Path(p).name}: {', '.join(ids)}" for p in edited_plans(rows) if (ids := open_todos(p))
  ]
  if not parts:
    return ""
  return "Plan todos still open (" + "; ".join(parts) + ")."


def project_dir() -> Path:
  """Checkout root: ``CLAUDE_PROJECT_DIR``, else two levels above this hooks dir."""
  env = os.environ.get("CLAUDE_PROJECT_DIR")
  return Path(env).resolve() if env else Path(__file__).resolve().parents[2]


def run_unlazy(raw: str) -> dict:
  hook = Path(os.environ.get("UNLAZY_STOP_HOOK") or project_dir() / UNLAZY_HOOK_REL)
  node = shutil.which("node") or "/usr/bin/node"
  if not hook.is_file():
    return {}
  cmd = [node, str(hook), "--unlazy-hook-v2"] if hook.suffix == ".mjs" else [str(hook)]
  try:
    res = subprocess.run(cmd, input=raw, capture_output=True, text=True, timeout=18)
  except (OSError, subprocess.TimeoutExpired):
    return {}
  try:
    return json.loads(res.stdout.strip() or "{}")
  except ValueError:
    return {}


def main() -> int:
  raw = sys.stdin.read()
  try:
    payload = json.loads(raw or "{}")
  except ValueError:
    payload = {}
  if not isinstance(payload, dict):
    payload = {}
  payload["cwd"] = str(project_dir())
  out = run_unlazy(json.dumps(payload))
  rows = read_rows(str(payload.get("transcript_path") or ""))
  if out.get("decision") != "block":
    reason = "" if payload.get("stop_hook_active") else plan_block_reason(rows)
    if reason:
      allow, note = verdict(final_message(payload, rows), running_tasks(rows))
      if not allow:
        print(json.dumps({"decision": "block", "reason": reason + note + GUIDANCE}))
        return 0
    if out:
      print(json.dumps(out))
    return 0
  allow, note = verdict(final_message(payload, rows), running_tasks(rows))
  if allow:
    print(json.dumps({"systemMessage": "unlazy gates still open; stop allowed, " + note}))
  else:
    out["reason"] = str(out.get("reason", "")) + note + GUIDANCE
    print(json.dumps(out))
  return 0


if __name__ == "__main__":
  sys.exit(main())

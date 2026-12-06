"""Compaction at task boundaries: a Stop advisor and PreCompact summary instructions.

Claude Code compacts on its own when the context reaches the auto-compact window, wherever the
task stands. With that window raised (``/autocompact 1M``) it is only a backstop, and these two
hooks move normal compaction to task boundaries:

- ``advice`` (Stop, run by ``hpc_claude_hooks.py stop`` after the close gate allowed the stop):
  a ``systemMessage`` that suggests ``/compact`` once the main context holds at least
  ``ADVISE_TOKENS`` and the session sits at a boundary: no gated edit after the last passing
  close or the last commit, and no open frontmatter todo in a live plan this session edited. A
  hook cannot start a compaction, so the user runs it. The advice repeats only after
  ``READVISE_STEP_TOKENS`` more context, or after a compaction shrank it.
- ``summary_instructions`` (PreCompact, manual and auto): plain text Claude Code uses as
  instructions for the compaction summary, at most ``MAX_INSTRUCTIONS_CHARS``: what to keep
  word for word, the session's open plans, the files edited and the rules loaded this epoch.

Both fail open. Stdlib only (python 3.9).
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ADVISE_TOKENS = 500_000
READVISE_STEP_TOKENS = 100_000
MAX_INSTRUCTIONS_CHARS = 10_000
MAX_LISTED = 40
STATE_FILE = "compact_advice.json"
USAGE_KEYS = (
  "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens",
)
COMMIT_RE = re.compile(r"\bgit\b[^\n|;&]*\b(?:isolated-commit|commit)\b")

KEEP_TEXT = (
  "Compaction instructions (project PreCompact hook):\n"
  "- Keep word for word: the user's latest request, and every decision or answer of the "
  "user that is still in force.\n"
  "- Keep any debugging in flight: the current hypothesis and what ruled out the others, exact "
  "error signatures and failing test ids, the last failing command with its key output lines, "
  "and the next step.\n"
  "- Keep each open task's state: done, next, blocked and on whom (the user, an operator "
  "command, a running background task).\n"
  "- Drop full file contents and tool output that exist on disk (name the path instead) and "
  "superseded attempts."
)


def transcript_lines_newest_first(path: str):
  """Raw non-empty lines of a JSONL transcript, last line first, read in 1 MiB blocks."""
  with open(path, "rb") as fh:
    fh.seek(0, 2)
    pos, rest = fh.tell(), b""
    while pos > 0:
      step = min(1 << 20, pos)
      pos -= step
      fh.seek(pos)
      parts = (fh.read(step) + rest).split(b"\n")
      rest = parts.pop(0)
      for line in reversed(parts):
        if line.strip():
          yield line
    if rest.strip():
      yield rest


def context_tokens(transcript_path: str) -> int:
  """Context size of the main conversation's latest response (0 when unknown)."""
  if not os.path.isfile(transcript_path):
    return 0
  for raw in transcript_lines_newest_first(transcript_path):
    if b'"usage"' not in raw:
      continue
    try:
      row = json.loads(raw)
    except ValueError:
      continue
    if not isinstance(row, dict) or row.get("type") != "assistant" or row.get("isSidechain"):
      continue
    usage = (row.get("message") or {}).get("usage")
    if isinstance(usage, dict):
      return sum(int(usage.get(k) or 0) for k in USAGE_KEYS)
  return 0


def open_plans(transcript_path: str) -> list:
  """(plan path, open todo ids) for each live plan this session edited that has open todos."""
  import unlazy_stop_gate

  rows = unlazy_stop_gate.read_rows(transcript_path)
  out = []
  for plan in unlazy_stop_gate.edited_plans(rows):
    ids = unlazy_stop_gate.open_todos(plan)
    if ids:
      out.append((plan, ids))
  return out


def at_boundary(project_dir: Path, sid: str) -> bool:
  """True when no gated edit of the session came after its last passing close or commit."""
  import hook_ledger
  import hook_stop

  commits = [
    float(r.get("ts") or 0.0)
    for r in hook_ledger.session_rows_since(project_dir, sid, 0.0, "bash")
    if COMMIT_RE.search(str(r.get("command") or ""))
  ]
  since = max([hook_stop.last_close_ts(project_dir, sid)] + commits)
  return not hook_stop.gated_edit_rows(
    hook_ledger.session_rows_since(project_dir, sid, since, "edit"), project_dir
  )


def advice(payload: dict, project_dir: Path) -> dict | None:
  """Stop JSON with a ``systemMessage`` suggesting ``/compact``, or None (fail-open)."""
  try:
    return _advice(payload or {}, Path(project_dir))
  except Exception as exc:
    print(f"[hook_compact] advice skipped: {exc!r}", file=sys.stderr)
    return None


def _advice(payload: dict, project_dir: Path) -> dict | None:
  sid = str(payload.get("session_id") or "unknown")
  transcript = str(payload.get("transcript_path") or "")
  tokens = context_tokens(transcript)
  if tokens < ADVISE_TOKENS:
    return None
  state_path = project_dir / ".claude" / "state" / sid / STATE_FILE
  try:
    last = int(json.loads(state_path.read_text(encoding="utf-8")).get("advised_tokens") or 0)
  except (OSError, ValueError, AttributeError):
    last = 0
  if last and last <= tokens < last + READVISE_STEP_TOKENS:
    return None
  if not at_boundary(project_dir, sid) or open_plans(transcript):
    return None
  state_path.parent.mkdir(parents=True, exist_ok=True)
  state_path.write_text(json.dumps({"advised_tokens": tokens}), encoding="utf-8")
  return {
    "systemMessage": (
      f"Context is at about {tokens // 1000}K tokens and the work is at a task boundary (no "
      "edits since the last close or commit, no open plan todos). Run /compact now to start "
      "the next task on a small context; the PreCompact hook keeps the decisions, plans and "
      "rules to re-read."
    )
  }


def _listed(label: str, items: list) -> str:
  shown = items[:MAX_LISTED]
  more = f" (and {len(items) - len(shown)} more)" if len(items) > len(shown) else ""
  return f"{label}: " + ", ".join(shown) + more


def summary_instructions(payload: dict, project_dir: Path) -> str:
  """PreCompact stdout: instructions for the compaction summary."""
  import hook_ledger
  import hook_stop

  sid = str(payload.get("session_id") or "unknown")
  parts = []
  focus = str(payload.get("custom_instructions") or "").strip()
  if focus:
    parts.append("User focus for this compaction: " + focus)
  parts.append(KEEP_TEXT)
  plans = open_plans(str(payload.get("transcript_path") or ""))
  if plans:
    parts.append(
      "Live plans with open todos (the disk file is the authority; re-read it after "
      "compaction): " + "; ".join(f"{p}: {', '.join(ids)}" for p, ids in plans)
    )
  main_rows = hook_ledger.rows(project_dir, sid, hook_ledger.MAIN_AGENT, since_epoch=False)
  epoch_ts = max(
    [float(r.get("ts") or 0.0) for r in main_rows if r.get("kind") == "epoch"] or [0.0]
  )
  # Bash write-target parsing can record code fragments as paths; list only real files.
  edited = sorted({
    r["path"] for r in hook_stop.gated_edit_rows(
      hook_ledger.session_rows_since(project_dir, sid, epoch_ts, "edit"), project_dir
    )
    if (project_dir / r["path"]).is_file()
  })
  if edited:
    parts.append(_listed("Files edited since the last compaction (keep why each changed)", edited))
  rules = sorted(
    p for p in hook_ledger.loaded_paths(project_dir, sid, hook_ledger.MAIN_AGENT)
    if p.startswith((".claude/rules/", ".claude/skills/"))
  )
  if rules:
    parts.append(_listed(
      "Rules and skills loaded before this compaction; the edit gate needs them read again "
      "after it, so name the ones the next edit needs", rules,
    ))
  return "\n\n".join(parts)[:MAX_INSTRUCTIONS_CHARS]

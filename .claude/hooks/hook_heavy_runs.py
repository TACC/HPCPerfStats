#!/usr/bin/env python3
"""PreToolUse Bash hook: one full verification run per class and session.

Heavy commands are the full compose workflows, the full host suite and the
Codon image bake (``classify``). A subagent (payload ``agent_id``) may not
run them: the driving session runs heavy verification once, and a subagent
reports what it needs run. Only ``tests/run_db_pytest_workflow.sh`` and
``tests/run_web_e2e_workflow.sh`` with explicit test files after ``--`` are
targeted runs and allowed (``tests/lib/compose_project_lock.sh`` keeps them
from colliding on the compose project).

In the main session each full heavy launch is recorded (class and time) in
``.claude/state/<session_id>/heavy_runs.json``; a second launch of the same
class in that session is denied unless the command sets a non-empty
``HPCPERFSTATS_RERUN_REASON=``.

Stdlib only; runs on the system python3 (3.9), like ``hpc_claude_hooks.py``.
Fails open: a payload or ledger error allows the command.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

STATE_DIR = ".claude/state"
LEDGER_NAME = "heavy_runs.json"
RERUN_VAR = "HPCPERFSTATS_RERUN_REASON"

WORKFLOW_CLASSES = {
  "run_db_pytest_workflow.sh": "db_pytest",
  "run_pipeline_e2e_workflow.sh": "pipeline_e2e",
  "run_web_e2e_workflow.sh": "web_e2e",
  "run_all_compose_workflows.sh": "all_compose",
}
# Workflows whose pytest arguments after ``--`` make a targeted run.
TARGETABLE = frozenset({"db_pytest", "web_e2e"})
RUN_TESTS = "run_tests.py"

_TEST_FILE = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.py(::\S*)?$")
_CODON_TARGET = re.compile(r"--target(=|\s+)codon-build(\s|$)")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PYTHON = re.compile(r"^python3?(\.\d+t?)?$")
_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "|&", "(", ")"})
# Wrappers that run the command that follows their own options.
_WRAPPERS = frozenset(
  {"env", "nohup", "time", "nice", "setsid", "stdbuf", "exec", "command"}
)
_SHELLS = frozenset({"bash", "sh"})
# Shell keywords that can precede a command in a compound statement.
_KEYWORDS = frozenset({"then", "do", "else", "elif", "if", "while", "!", "{", "}"})

SUBAGENT_DENY = (
  "BLOCKED by hook_heavy_runs.py: subagents do not run full verification "
  "({cls}; full compose workflows, the full scripts/run_tests.py suite and "
  "Codon bakes). The driving session runs the full chain once per "
  "candidate tree. Finish your edits and targeted tests, then report "
  "exactly what must be run and why. Targeted compose runs are allowed: "
  "tests/run_db_pytest_workflow.sh -- <test files>."
)
RERUN_DENY = (
  "BLOCKED by hook_heavy_runs.py: {cls} already ran in this session "
  "(started {when}). Collect every open user decision and review finding "
  "and fix them first, then run the full chain once; after a later fix, "
  "re-run only the gates that fix touches. If a second full run is really "
  "needed, prefix the command with {var}='<why>'."
)


def _tokens(command: str) -> list:
  # A newline ends a command like ``;``; a backslash-newline continues it.
  command = command.replace("\\\n", " ").replace("\n", ";")
  lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
  lexer.whitespace_split = True
  lexer.commenters = ""
  return list(lexer)


def _segments(tokens: list) -> list:
  out, cur = [], []
  for tok in tokens:
    if tok in _SEPARATORS:
      out.append(cur)
      cur = []
    else:
      cur.append(tok)
  out.append(cur)
  return [seg for seg in out if seg]


def _strip_prefix(seg: list) -> list:
  """Drop env assignments and wrapper commands before the real program."""
  i = 0
  while i < len(seg):
    base = os.path.basename(seg[i])
    if _ASSIGNMENT.match(seg[i]) or seg[i] in _KEYWORDS:
      i += 1
      continue
    if base not in _WRAPPERS and base != "timeout":
      break
    i += 1
    while i < len(seg) and seg[i].startswith("-"):
      i += 1
    if base == "timeout":
      i += 1
  return seg[i:]


def _is_test_file(tok: str) -> bool:
  return bool(_TEST_FILE.search(tok))


def _classify_argv(argv: list) -> tuple | None:
  """``(class, targeted)`` for one simple command, or None when light."""
  if not argv:
    return None
  prog = os.path.basename(argv[0])
  args = argv[1:]
  if prog in _SHELLS:
    if "-c" in args:
      inner = args[args.index("-c") + 1 :]
      return classify(inner[0]) if inner else None
    return _classify_argv([a for a in args if not a.startswith("-")])
  if _PYTHON.match(prog):
    flags = []
    while args and args[0].startswith("-"):
      flags.append(args.pop(0))
    return None if "-m" in flags or "-c" in flags else _classify_argv(args)
  if "-h" in args or "--help" in args:
    return None
  if prog in WORKFLOW_CLASSES:
    cls = WORKFLOW_CLASSES[prog]
    after = args[args.index("--") + 1 :] if "--" in args else []
    targeted = cls in TARGETABLE and any(_is_test_file(a) for a in after)
    return cls, targeted
  if prog == RUN_TESTS:
    if any(_is_test_file(a) for a in args):
      return None
    return "run_tests", False
  if prog == "podman" and "build" in args:
    if _CODON_TARGET.search(" ".join(args)):
      return "codon_bake", False
  return None


def classify(command: str) -> tuple | None:
  """First heavy ``(class, targeted)`` in a shell command, or None.

  Examples:
    >>> classify("tests/run_pipeline_e2e_workflow.sh --skip-build")
    ('pipeline_e2e', False)
    >>> classify("grep -n run_tests.py docs/how-to/develop/run-tests.md")
  """
  try:
    tokens = _tokens(command)
  except ValueError:
    return None
  for seg in _segments(tokens):
    hit = _classify_argv(_strip_prefix(seg))
    if hit:
      return hit
  return None


def rerun_reason(command: str) -> str:
  """The non-empty ``HPCPERFSTATS_RERUN_REASON=`` value in a command."""
  try:
    tokens = _tokens(command)
  except ValueError:
    return ""
  for tok in tokens:
    if tok.startswith(RERUN_VAR + "="):
      value = tok.split("=", 1)[1].strip()
      if value:
        return value
  return ""


def deny(reason: str) -> dict:
  return {
    "hookSpecificOutput": {
      "hookEventName": "PreToolUse",
      "permissionDecision": "deny",
      "permissionDecisionReason": reason,
    }
  }


def ledger_path(project_dir: Path, session_id: str) -> Path:
  safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id).lstrip(".") or "unknown"
  return Path(project_dir) / STATE_DIR / safe / LEDGER_NAME


def record_or_deny(path: Path, cls: str, reason: str) -> dict | None:
  """Under a file lock: deny a repeat launch, else append it to the ledger."""
  path.parent.mkdir(parents=True, exist_ok=True)
  with open(path, "a+", encoding="utf-8") as fh:
    fcntl.flock(fh, fcntl.LOCK_EX)
    fh.seek(0)
    text = fh.read()
    runs = json.loads(text) if text.strip() else []
    earlier = [r for r in runs if r.get("class") == cls]
    if earlier and not reason:
      when = time.strftime(
        "%Y-%m-%d %H:%M:%S %Z", time.localtime(float(earlier[0]["ts"]))
      )
      return deny(RERUN_DENY.format(cls=cls, when=when, var=RERUN_VAR))
    row = {"class": cls, "ts": time.time()}
    if reason:
      row["rerun_reason"] = reason
    runs.append(row)
    fh.seek(0)
    fh.truncate()
    fh.write(json.dumps(runs, sort_keys=True))
  return None


def decide(payload: dict, project_dir: Path) -> dict | None:
  """PreToolUse Bash decision (None = allow)."""
  command = str((payload.get("tool_input") or {}).get("command") or "")
  hit = classify(command)
  if not hit:
    return None
  cls, targeted = hit
  if targeted:
    return None
  if payload.get("agent_id"):
    return deny(SUBAGENT_DENY.format(cls=cls))
  sid = str(payload.get("session_id") or "unknown")
  path = ledger_path(project_dir, sid)
  return record_or_deny(path, cls, rerun_reason(command))


def main() -> int:
  try:
    payload = json.loads(sys.stdin.read() or "{}")
    if not isinstance(payload, dict):
      return 0
    project_dir = Path(
      os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd()
    )
    out = decide(payload, project_dir)
  except Exception:  # noqa: BLE001 - a broken hook must not block Bash
    return 0
  if out:
    sys.stdout.write(json.dumps(out))
  return 0


if __name__ == "__main__":
  sys.exit(main())

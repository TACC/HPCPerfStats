#!/usr/bin/env python3
"""Project hook entry point: ``python3 hpc_claude_hooks.py <event>``.

Events (Claude Code hook in parentheses):
  prompt               (UserPromptSubmit)  ledger prompt row; reminder and
                                           keyword hints as additionalContext
  pre-edit             (PreToolUse Edit|Write|MultiEdit|NotebookEdit)
                                           read-before-edit gate, profile,
                                           plan-file checks; fails CLOSED
  pre-bash             (PreToolUse Bash)   git stash-safety, --no-verify,
                                           git add -A / .
  post-tool            (PostToolUse)       ledger rows for Read, Skill, Bash
                                           and edits
  instructions-loaded  (InstructionsLoaded) ledger ``loaded`` row (``compact``
                                           also starts a new epoch)
  session-start        (SessionStart)      ``compact`` starts a new epoch
  stop                 (Stop)              ``hook_stop.run_stop``; fails open

Stdlib only; runs on the system python3 (3.9). The project dir is
``CLAUDE_PROJECT_DIR``, else the payload ``cwd``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HOOK_DIR = os.path.dirname(os.path.abspath(__file__))
if HOOK_DIR not in sys.path:
  sys.path.insert(0, HOOK_DIR)

import hook_gate  # noqa: E402
import hook_ledger  # noqa: E402
import hook_rules  # noqa: E402

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")

REMINDER = (
  "Project discipline (enforced by hooks): before editing a file, every rule in "
  ".claude/rules/ whose `paths:` match it, the rule's @ imports and any "
  "required skill (operator-commands for .plans/ and docs/how-to/operate/) "
  "must be loaded for this agent since the last compaction (Read, auto-load "
  "or Skill); the PreToolUse gate denies otherwise and names what to Read. "
  "Live plans go to .plans/<name>.plan.md (disk is the authority). Every fix "
  "needs a regression test. Close every turn that edited files with "
  "`## Agent rule dispatch` (each matched rule as `<rule>.md`), "
  "`## Final code review (senior engineer pass)` (with a `Code cleanup pass:` "
  "line) and `## Post-implementation review` (`### Why it works`, "
  "`### Edge cases` with >=3 bullets, `### Convention check`). Commit only "
  "with `git isolated-commit -m MSG -- PATHS` when asked; never `--no-verify` "
  "or `git add -A`. Operator bash blocks: no heredoc, no line over 68 chars."
)
PROFILE_TEXT = {
  "container": "Profile `container`: monitor/ is read-only (edits there ask "
  "the user).",
  "monitor": "Profile `monitor`: edits outside monitor/ need the user's "
  "authorization.",
  "dual": "Profile `dual`: container and monitor edits, each path under its "
  "own rules (.claude/rules/monitor/ for monitor/).",
}


def load_payload() -> dict:
  data = json.loads(sys.stdin.read() or "{}")
  return data if isinstance(data, dict) else {}


def project_dir_of(payload: dict) -> Path:
  return Path(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd())


def emit(obj) -> None:
  if obj:
    sys.stdout.write(json.dumps(obj))


def session_of(payload: dict) -> str:
  return str(payload.get("session_id") or "unknown")


def prompt_context(project_dir: Path, keys: list) -> str:
  """Reminder plus one hint line per matched keyword row."""
  profile = os.environ.get(hook_gate.PROFILE_ENV, "").strip().lower()
  lines = [REMINDER + " " + PROFILE_TEXT.get(profile or hook_gate.DEFAULT_PROFILE, "")]
  for key in keys:
    row = hook_rules.KEYWORD_BY_KEY[key]
    shown = []
    for name in row.rules:
      rule = hook_rules.resolve_name(project_dir, name)
      if rule is None:
        continue
      shown.append(
        f"skill `{rule.name}`" if rule.kind == "skill" else rule.rel_path
      )
    if not shown:
      continue
    scope = ", ".join(s or "any non-monitor path" for s in row.scope)
    lines.append(
      "{} task: before editing {} load: {}".format(row.label, scope, ", ".join(shown))
    )
    if key == "plan":
      lines.append(
        "Plan task: write the live plan to .plans/<name>.plan.md first and "
        "follow docs/plans/PLAN_TEMPLATE.md."
      )
  return "\n".join(lines)


def cmd_prompt(payload: dict, project_dir: Path) -> None:
  prompt = str(payload.get("prompt") or "")
  keys = hook_rules.keyword_keys(prompt)
  hook_ledger.append(
    project_dir, session_of(payload), hook_ledger.agent_of(payload),
    {"kind": "prompt", "keywords": keys, "rules": hook_rules.keyword_names(keys)},
  )
  emit({
    "hookSpecificOutput": {
      "hookEventName": "UserPromptSubmit",
      "additionalContext": prompt_context(project_dir, keys),
    }
  })


def cmd_pre_edit(payload: dict, project_dir: Path) -> None:
  emit(hook_gate.pre_edit(payload, project_dir))


def cmd_pre_bash(payload: dict, project_dir: Path) -> None:
  emit(hook_gate.bash_check(payload, project_dir))


def _int_or_none(value):
  try:
    return None if value is None else int(value)
  except (TypeError, ValueError):
    return None


def ledger_row_for_tool(payload: dict, project_dir: Path):
  """The ledger row a PostToolUse payload produces, or None."""
  tool = str(payload.get("tool_name") or "")
  ti = payload.get("tool_input") or {}
  cwd = str(payload.get("cwd") or "")
  if tool == "Read":
    fp = str(ti.get("file_path") or "")
    rel = hook_rules.rel_path(project_dir, fp, cwd) or fp
    return {"kind": "read", "path": rel, "offset": _int_or_none(ti.get("offset")),
            "limit": _int_or_none(ti.get("limit"))}
  if tool == "Skill":
    return {"kind": "skill", "name": str(ti.get("skill") or ti.get("name") or "")}
  if tool == "Bash":
    return {"kind": "bash", "command": str(ti.get("command") or "")}
  if tool in EDIT_TOOLS:
    fp = hook_gate.edit_target(ti)
    return {"kind": "edit", "path": hook_rules.rel_path(project_dir, fp, cwd) or fp}
  return None


def cmd_post_tool(payload: dict, project_dir: Path) -> None:
  row = ledger_row_for_tool(payload, project_dir)
  if row:
    hook_ledger.append(
      project_dir, session_of(payload), hook_ledger.agent_of(payload), row
    )


def cmd_instructions_loaded(payload: dict, project_dir: Path) -> None:
  sid, agent = session_of(payload), hook_ledger.agent_of(payload)
  reason = str(payload.get("load_reason") or "")
  if reason == "compact":
    hook_ledger.add_epoch(project_dir, sid, agent)
  fp = str(payload.get("file_path") or "")
  rel = hook_rules.rel_path(project_dir, fp, str(payload.get("cwd") or "")) or fp
  if rel:
    hook_ledger.append(project_dir, sid, agent, {"kind": "loaded", "path": rel, "reason": reason})


def cmd_session_start(payload: dict, project_dir: Path) -> None:
  if str(payload.get("source") or payload.get("matcher") or "") == "compact":
    hook_ledger.add_epoch(project_dir, session_of(payload), hook_ledger.agent_of(payload))


def cmd_stop(payload: dict, project_dir: Path) -> None:
  import hook_stop

  emit(hook_stop.run_stop(payload, project_dir))


COMMANDS = {
  "prompt": cmd_prompt,
  "pre-edit": cmd_pre_edit,
  "pre-bash": cmd_pre_bash,
  "post-tool": cmd_post_tool,
  "instructions-loaded": cmd_instructions_loaded,
  "session-start": cmd_session_start,
  "stop": cmd_stop,
}


def main(argv=None) -> int:
  argv = sys.argv[1:] if argv is None else argv
  event = argv[0] if argv else ""
  fn = COMMANDS.get(event)
  if fn is None:
    print(f"[hpc_claude_hooks] unknown event: {event!r}", file=sys.stderr)
    return 0
  raw_payload = {}
  try:
    raw_payload = load_payload()
    fn(raw_payload, project_dir_of(raw_payload))
  except Exception as exc:
    msg = f"{type(exc).__name__}: {exc}"
    print(f"[hpc_claude_hooks:{event}] error: {msg}", file=sys.stderr)
    command = str((raw_payload.get("tool_input") or {}).get("command") or "")
    if event == "pre-edit" or (event == "pre-bash" and "git" in command):
      emit(hook_gate.deny(
        f"Project {event} hook failed internally, so the call is denied (fail "
        f"closed): {msg}"
      ))
  return 0


if __name__ == "__main__":
  raise SystemExit(main())

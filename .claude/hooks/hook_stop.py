"""Stop hook: close gate for edit turns and paste-safety for every final message.

Called by ``hpc_claude_hooks.py stop`` as ``run_stop(payload, project_dir)``; returns the Stop
JSON (``{"decision": "block", "reason": ...}``) or None to allow the stop. stdlib only, runs on
system python3 3.9, and fails OPEN: any internal error allows the stop and prints one stderr line
(Claude Code ignores ``onFailure`` on Stop, so a crash must never trap the session).

Which turns are gated: every edit row on a gated path since the last user prompt
(``counted_edit_rows``) written by the main agent or by a finished subagent of the session. A
subagent with a ``subagent_start`` row and no later ``subagent_stop`` row, or whose last stop
row has ``background: true`` (it waits on background work it started), is still running: its
edits do not count until it stops for good, and then every edit it made since the last allowed
stop counts (also those from before the last prompt). An agent without lifecycle rows counts from
the last prompt like the main agent (fail closed). Completion words ("done",
"fixed", "complete", "ready") in a final message on a turn without edits add the gate back when
earlier turns edited gated paths after the last passing close; they never remove a requirement.

Close requirements, all in the final message
(``last_assistant_message``), in this order:

1. ``## Agent rule dispatch`` listing every rule the edited paths match as ``<name>.md``
   (monitor rules ``monitor/<name>.md``); ``N/A`` plus a reason only when no rule matched.
2. ``## Final code review (senior engineer pass)`` with a ``Code cleanup pass:`` line.
3. ``## Post-implementation review`` with ``### Why it works``, ``### Edge cases`` (>= 3
   bullets) and ``### Convention check``.

Every matched or listed rule (always-on rules excepted) and each of its ``@`` imports must be
loaded in the session ledger (any agent, current epoch). An edit to a sync_timedb path needs the
regression battery (``tests/run_sync_timedb_regression_battery.sh``) in the Bash ledger since
the last prompt.

Every turn: shell fences have no heredoc and no line over ``PASTE_LINE_MAX`` characters, and a
fence that runs an operator command or names a fleet host needs the ``operator-commands`` skill
loaded. A ``- you:`` bullet under ``## Waiting on`` that asks to run, paste or execute something
needs a shell fence in the same message, and no bullet may point to an earlier message.

Blocks are capped at ``MAX_STOP_BLOCKS`` per session in ``.claude/state/<sid>/stop_blocks.json``
(the built-in 8-block override resets on tool calls; this cap does not). The counter resets when
a stop passes. ``stop_hook_active`` does not bypass the gate; only the cap ends a block loop.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

MAX_STOP_BLOCKS = 3
STATE_FILE = "stop_blocks.json"
OPERATOR_SKILL = "operator-commands"

H2_DISPATCH = re.compile(r"^##\s*Agent rule dispatch\b.*$", re.I | re.M)
H2_REVIEW = re.compile(r"^##\s*Final code review\s*\(senior engineer pass\).*$", re.I | re.M)
H2_POST = re.compile(r"^##\s*Post-implementation review\b.*$", re.I | re.M)
H3_POST = ("Why it works", "Edge cases", "Convention check")
NEXT_H2 = re.compile(r"^##\s", re.M)
CLEANUP_LINE = re.compile(r"Code cleanup pass\s*:", re.I)
BULLET = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+\S", re.M)
# hpc_hook_lib.dispatch_is_na
DISPATCH_NA = re.compile(r"\bN/A\b|none triggered|no (?:domain |triggered )?rules\b", re.I)
DISPATCH_NAME = re.compile(r"([\w./-]+?)\.md\b", re.I)

# hpc_hook_lib.COMPLETION_RE, narrowed to the words the close law names.
COMPLETION_RE = re.compile(r"\b(done|fixed|complete|completed|ready)\b", re.I)

# hpc_hook_lib.SYNC_TIMEDB_BATTERY_PATH_MARKERS / sync_timedb_regression_battery_issues
SYNC_TIMEDB_PATH_MARKERS = ("sync_timedb", "run_sync_timedb_regression_battery")
SYNC_TIMEDB_BATTERY_RE = re.compile(r"run_sync_timedb_regression_battery\.sh\b")

# Copying a block out of the Claude Code TUI indents every line by 2 spaces, so a heredoc
# terminator never matches, and copy/paste hard-wraps long lines; PASTE_LINE_MAX plus that
# indent fits a 70-column paste.
SHELL_FENCE_RE = re.compile(
  r"^[ \t]*```(?:bash|sh|shell|console|zsh)[ \t]*\n(.*?)^[ \t]*```", re.M | re.S
)
HEREDOC_RE = re.compile(r"(?<!<)<<-?[ \t]*['\"]?[A-Za-z_]\w*")  # `<<<` here-strings pass
PASTE_LINE_MAX = 68
# operator-shell-blocks.md "Waiting on a block": a run/paste request in `## Waiting on` must
# print its block in the same message; the user cannot find blocks in earlier messages.
WAITING_ON_RE = re.compile(r"^##[ \t]+Waiting on[ \t]*\n(.*?)(?=^##[ \t]|\Z)", re.M | re.S | re.I)
WAITING_YOU_RE = re.compile(r"^[ \t]*[-*][ \t]+you:[ \t]*(.+)$", re.M | re.I)
WAITING_RUN_RE = re.compile(r"\b(?:run|paste|execute)\b", re.I)
WAITING_ELSEWHERE_RE = re.compile(
  r"\b(?:earlier|previous|prior|last)[ \t]+(?:message|reply|turn)\b", re.I
)
OPERATOR_CMD_RE = re.compile(
  r"(?<![\w-])(?:podman-compose|podman|docker[ \t]+compose|docker-compose|compose|psql|"
  r"valkey-cli)(?![\w-])"
  r"|\bhpcperfstats0[1-4]\b|\bc\d{3}-\d{3}\b|\bvista\b",
  re.I,
)

CLOSE_LAWS = (
  "Close sequence (plan-completion-gate, agent-discipline-core), all in the same final "
  "message: (1) code cleanup pass: run the awesome-code-cleanup skill over the diff, re-run "
  "the tests, report a `Code cleanup pass:` line; (2) `## Final code review (senior engineer "
  "pass)` of the full diff and every workflow touched; (3) `## Post-implementation review` "
  "with `### Why it works`, `### Edge cases` (>= 3 bullets) and `### Convention check`; "
  "`## Agent rule dispatch` lists every rule the edits matched. Never say done, fixed, "
  "complete or ready without these sections."
)


def run_stop(payload: dict, project_dir: Path) -> dict | None:
  """Stop JSON that blocks the stop, or None to allow it (fail-open)."""
  try:
    return _run_stop(payload or {}, Path(project_dir))
  except Exception as exc:  # fail open: Stop must never trap the session
    print(f"[hook_stop] internal error, stop allowed: {exc!r}", file=sys.stderr)
    return None


def _run_stop(payload: dict, project_dir: Path) -> dict | None:
  import hook_ledger

  sid = str(payload.get("session_id") or "unknown")
  text = str(payload.get("last_assistant_message") or "")
  state = _load_state(project_dir, sid)
  since = hook_ledger.last_prompt_ts(project_dir, sid)
  lifecycle = hook_ledger.subagent_states(project_dir, sid)
  charged = state.get("subagents_charged") or {}
  finished_since = {
    a: float(charged.get(a, 0.0)) for a, s in lifecycle.items() if s == "finished"
  }
  running = {a for a, s in lifecycle.items() if s == "running"}
  edits = counted_edit_rows(project_dir, sid, since, running, finished_since)
  if not edits and COMPLETION_RE.search(text):
    earlier_ts = float(state.get("last_close_ts", 0.0))
    edits = counted_edit_rows(project_dir, sid, earlier_ts, running, finished_since)
  edited = sorted({row["path"] for row in edits})

  issues = []
  if edited:
    issues += close_issues(text, edited, project_dir, sid)
    # A finished subagent's deferred edits may predate the prompt; a battery
    # run after the first counted edit still covers them.
    bash_since = min(
      [since] + [float(r.get("ts") or 0.0) for r in edits if r["agent"] in finished_since]
    )
    bash_rows = hook_ledger.session_rows_since(project_dir, sid, bash_since, "bash")
    issues += sync_timedb_battery_issues(edited, [str(r.get("command") or "") for r in bash_rows])
  issues += shell_block_issues(text)
  issues += waiting_on_issues(text)
  if any(OPERATOR_CMD_RE.search(body) for body in shell_fences(text)):
    if not _operator_skill_loaded(project_dir, sid):
      issues.append(
        "a shell block runs an operator command or names a fleet host; load the "
        f"`{OPERATOR_SKILL}` skill (Skill call or Read of .claude/skills/{OPERATOR_SKILL}/SKILL.md) "
        "and check the block against it"
      )

  # An allowed stop (passing close or block cap) settles the finished
  # subagents' edits up to now, as it does for the main agent's turn.
  settled = dict(charged, **{a: time.time() for a in finished_since})
  if not issues:
    state["blocks"] = 0
    state["subagents_charged"] = settled
    if edited:
      state["last_close_ts"] = time.time()
    _save_state(project_dir, sid, state)
    return None
  blocks = int(state.get("blocks", 0))
  if blocks >= MAX_STOP_BLOCKS:
    state["blocks"] = 0
    state["subagents_charged"] = settled
    _save_state(project_dir, sid, state)
    print(f"[hook_stop] {MAX_STOP_BLOCKS}-block cap reached, stop allowed", file=sys.stderr)
    return None
  state["blocks"] = blocks + 1
  _save_state(project_dir, sid, state)
  head = (
    "Close gate incomplete. Edited (main agent or finished subagents): "
    + ", ".join(edited) + "."
    if edited
    else "Shell blocks in the final message are not paste-safe."
  )
  reason = head + " Fix and re-send the full final message:\n- " + "\n- ".join(issues)
  if edited:
    reason += "\n" + CLOSE_LAWS
  return {"decision": "block", "reason": reason}


def section_body(text: str, match: re.Match) -> str:
  """Text after a ``##`` heading match up to the next ``##`` heading."""
  rest = text[match.end() :]
  nxt = NEXT_H2.search(rest)
  return rest[: nxt.start()] if nxt else rest


def subsection_body(body: str, heading: str) -> str | None:
  """Text under ``### <heading>`` up to the next ``###``/``##`` heading, or None if absent."""
  match = re.search(rf"^###\s*{re.escape(heading)}\b.*$", body, re.I | re.M)
  if not match:
    return None
  rest = body[match.end() :]
  nxt = re.search(r"^#{2,3}\s", rest, re.M)
  return rest[: nxt.start()] if nxt else rest


def close_issues(text: str, edited: list, project_dir: Path, sid: str) -> list:
  """Issues with the close sections of ``text`` for edits to ``edited`` (checkout-relative)."""
  import hook_rules

  issues = []
  heads = []
  for label, rx in (
    ("## Agent rule dispatch", H2_DISPATCH),
    ("## Final code review (senior engineer pass)", H2_REVIEW),
    ("## Post-implementation review", H2_POST),
  ):
    found = list(rx.finditer(text))
    if not found:
      issues.append(f"missing heading `{label}`")
    heads.append(found[-1] if found else None)
  starts = [m.start() for m in heads if m is not None]
  if starts != sorted(starts):
    issues.append(
      "close sections out of order (need `## Agent rule dispatch` -> `## Final code review "
      "(senior engineer pass)` -> `## Post-implementation review`)"
    )
  dispatch, review, post = heads

  matched = {}
  for rel in edited:
    for rule in hook_rules.rules_for_path(project_dir, rel):
      matched.setdefault(rule.name, rule)
  listed = set()
  if dispatch is not None:
    body = section_body(text, dispatch)
    listed = dispatch_listed_names(body)
    if matched:
      absent = sorted(n for n in matched if n.lower() not in listed)
      if absent:
        issues.append(
          "`## Agent rule dispatch` must list every rule the edited paths match (N/A is "
          "invalid when rules matched); not listed: " + ", ".join(n + ".md" for n in absent)
        )
    elif not listed and not _na_with_reason(body):
      issues.append("`## Agent rule dispatch` must list the matched rules or say N/A with a reason")
  if review is not None and not CLEANUP_LINE.search(section_body(text, review)):
    issues.append("`## Final code review (senior engineer pass)` needs a `Code cleanup pass:` line")
  if post is not None:
    body = section_body(text, post)
    for sub in H3_POST:
      sub_body = subsection_body(body, sub)
      if sub_body is None:
        issues.append(f"`## Post-implementation review` needs `### {sub}`")
      elif sub == "Edge cases" and len(BULLET.findall(sub_body)) < 3:
        issues.append("`### Edge cases` needs >= 3 bulleted or numbered items")

  issues += ledger_issues(matched, listed, project_dir, sid)
  return issues


def dispatch_listed_names(body: str) -> set:
  """Lowercased rule names listed in a dispatch body (``x.md``, ``monitor/x.md``, full paths)."""
  out = set()
  for token in DISPATCH_NAME.findall(body or ""):
    token = _norm(token.lower())
    if "rules/" in token:
      token = token.rsplit("rules/", 1)[1]
    elif "skills/" in token:
      token = token.rsplit("skills/", 1)[1]
      if token.endswith("/skill"):
        token = token[: -len("/skill")]
    out.add(token)
  return out


def _na_with_reason(body: str) -> bool:
  if not DISPATCH_NA.search(body or ""):
    return False
  return len(re.findall(r"[A-Za-z]{2,}", DISPATCH_NA.sub("", body))) >= 2


def session_agents(project_dir: Path, sid: str) -> list:
  """Agent ids with a ledger file in this session (``main`` first)."""
  sdir = project_dir / ".claude" / "state" / sid
  names = {p.stem for p in sdir.glob("*.jsonl")} if sdir.is_dir() else set()
  return sorted(names | {"main"}, key=lambda n: (n != "main", n))


def session_loaded(project_dir: Path, sid: str) -> tuple:
  """(loaded paths, loaded skill names) over every agent of the session, current epoch each."""
  import hook_ledger

  paths, skills = set(), set()
  for agent in session_agents(project_dir, sid):
    paths |= {_norm(p) for p in hook_ledger.loaded_paths(project_dir, sid, agent)}
    skills |= set(hook_ledger.skills_loaded(project_dir, sid, agent))
  return paths, skills


def ledger_issues(matched: dict, listed: set, project_dir: Path, sid: str) -> list:
  """Matched or listed rules (and their imports) that no agent of the session loaded."""
  import hook_rules

  always = {r.name.lower() for r in hook_rules.always_on(project_dir)}
  known = {r.name.lower(): r for r in hook_rules.load_rules(project_dir)}
  need = {n.lower(): r for n, r in matched.items()}
  for name in listed:
    if name in known:
      need.setdefault(name, known[name])
  need = {n: r for n, r in need.items() if n not in always}
  if not need:
    return []
  paths, skills = session_loaded(project_dir, sid)
  missing = set()
  for rule in need.values():
    if _norm(rule.rel_path) not in paths and not (rule.kind == "skill" and rule.name in skills):
      missing.add(_norm(rule.rel_path))
    missing |= {_norm(i) for i in rule.imports if _norm(i) not in paths}
  if not missing:
    return []
  return [
    "rules or imported docs matched/listed but never loaded by any agent this epoch "
    "(Read them, then re-send): " + ", ".join(sorted(missing))
  ]


def _operator_skill_loaded(project_dir: Path, sid: str) -> bool:
  paths, skills = session_loaded(project_dir, sid)
  return OPERATOR_SKILL in skills or f".claude/skills/{OPERATOR_SKILL}/SKILL.md" in paths


def sync_timedb_battery_issues(edited: list, bash_commands: list) -> list:
  """Missing battery run when a sync_timedb path was edited (sync-timedb regression gate)."""
  if not any(m in p.lower() for p in edited for m in SYNC_TIMEDB_PATH_MARKERS):
    return []
  if any(SYNC_TIMEDB_BATTERY_RE.search(c) for c in bash_commands):
    return []
  return [
    "sync_timedb paths changed: run tests/run_sync_timedb_regression_battery.sh this turn "
    "(sync-timedb-change-regression-gate)"
  ]


def shell_fences(text: str) -> list:
  """Bodies of the shell fences in one message."""
  return [m.group(1) for m in SHELL_FENCE_RE.finditer(text or "")]


def shell_block_issues(text: str) -> list:
  """Paste-safety issues in the shell fences of one message (empty when all are safe)."""
  issues = []
  for i, body in enumerate(shell_fences(text), 1):
    if HEREDOC_RE.search(body):
      issues.append(
        f"shell block {i} uses a heredoc (`<<`); the TUI copy indents every line by 2 spaces "
        "so the terminator never matches. Build a quoted variable from short lines and use "
        "`psql -c \"$Q\"` (operator-commands skill, heredoc anti-pattern)"
      )
    long_lines = [n for n, line in enumerate(body.splitlines(), 1) if len(line) > PASTE_LINE_MAX]
    if long_lines:
      issues.append(
        f"shell block {i} has lines over {PASTE_LINE_MAX} chars (block lines "
        f"{', '.join(map(str, long_lines[:8]))}); copy/paste hard-wraps them. Split them"
      )
  return issues


def waiting_on_issues(text: str) -> list:
  """``- you:`` bullets in ``## Waiting on`` that ask for a block not printed in this message."""
  section = WAITING_ON_RE.search(text or "")
  if not section:
    return []
  has_fence = bool(shell_fences(text))
  issues = []
  for bullet in WAITING_YOU_RE.findall(section.group(1)):
    if WAITING_ELSEWHERE_RE.search(bullet) or (WAITING_RUN_RE.search(bullet) and not has_fence):
      issues.append(
        f"`## Waiting on` asks you to run or paste something not printed here ({bullet.strip()}); "
        "reprint the complete block in this message, never point to an earlier message or a "
        "block by name (operator-shell-blocks.md, Waiting on a block)"
      )
  return issues


def _norm(path: str) -> str:
  path = str(path or "").replace("\\", "/")
  while path.startswith("./"):
    path = path[2:]
  return path


def is_gated(rel: str) -> bool:
  """True when an edit to checkout-relative ``rel`` needs a close (hook_rules.EXCLUDED_GLOBS
  lists the paths that never do: hook state, local settings, run logs)."""
  import hook_rules

  rel = _norm(rel)
  if not rel or rel.startswith("../") or os.path.isabs(rel):
    return False
  return not hook_rules.is_excluded(rel)


def counted_edit_rows(
  project_dir: Path, sid: str, since: float, running: set, finished_since: dict
) -> list:
  """Gated edit rows from ``since`` that count against the main agent's Stop.

  A running subagent's rows never count. A finished subagent's rows count from
  ``finished_since[agent]`` (the last allowed stop while it was finished, 0.0
  before one) when that is earlier, so edits it made while running count once it has
  finished. Every other agent (main, or no lifecycle rows) counts from ``since``.
  """
  import hook_ledger

  start = min([since] + list(finished_since.values()))
  rows = [
    r
    for r in hook_ledger.session_rows_since(project_dir, sid, start, "edit")
    if r["agent"] not in running
    and float(r.get("ts") or 0.0) >= min(since, finished_since.get(r["agent"], since))
  ]
  return gated_edit_rows(rows, project_dir)


def gated_edit_rows(rows: list, project_dir: Path) -> list:
  """Edit rows on gated paths, each ``path`` made checkout-relative."""
  out = []
  for row in rows:
    path = _norm(row.get("path") or "")
    if os.path.isabs(path):
      try:
        path = Path(path).resolve().relative_to(project_dir.resolve()).as_posix()
      except (OSError, ValueError):
        continue
    if is_gated(path):
      out.append(dict(row, path=path))
  return out


def _state_path(project_dir: Path, sid: str) -> Path:
  return project_dir / ".claude" / "state" / sid / STATE_FILE


def _load_state(project_dir: Path, sid: str) -> dict:
  try:
    data = json.loads(_state_path(project_dir, sid).read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}
  except (OSError, ValueError):
    return {}


def last_close_ts(project_dir: Path, sid: str) -> float:
  """When a stop last passed the close gate for edits (0.0 if never)."""
  return float(_load_state(project_dir, sid).get("last_close_ts", 0.0))


def _save_state(project_dir: Path, sid: str, state: dict) -> None:
  path = _state_path(project_dir, sid)
  try:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(str(tmp), str(path))
  except OSError as exc:
    print(f"[hook_stop] could not save {path}: {exc}", file=sys.stderr)

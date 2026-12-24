"""Read-before-edit gate, workspace profile and git safety checks.

``pre_edit`` (PreToolUse Edit|Write|MultiEdit|NotebookEdit) denies an edit
until every rule whose ``paths:`` match the file, its ``@`` imports, prompt
keyword extras and required skills are in the calling agent's ledger for the
current epoch. ``bash_check`` (PreToolUse Bash) denies a plain ``git commit``
that would let pre-commit stash other files' unstaged work, ``--no-verify``
and ``git add -A`` / ``git add .``, and applies the same read-before-edit gate
to the files a command writes (``bash_write_targets``); a Bash write to a live
plan is always denied so the plan checks run. Stdlib only (python 3.9).
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from pathlib import Path

import hook_ledger
import hook_rules

PROFILE_ENV = "HPCPERFSTATS_AGENT_PROFILE"
PROFILES = ("container", "monitor", "dual")
DEFAULT_PROFILE = "container"
MONITOR_AGENT_TYPE = "monitor"
STACK_LAW = "BLOCKED by one agent per stack (workspace-guardrails.md)"
# InstructionsLoaded is async: on a miss, re-read the ledger for this long.
RETRY_WINDOW_S = 0.3
RETRY_STEP_S = 0.05

OPERATOR_REFERENCE_DIR = hook_rules.SKILLS_DIR + "/" + hook_rules.OPERATOR_SKILL + "/reference"
_OD_HEADING = re.compile(r"^##\s*Operator discovery\b.*$", re.I | re.M)
_OD_STATUS = re.compile(
  r"\*\*Status:\*\*\s*`?(not needed|in progress|complete)`?", re.I
)
_PENDING = re.compile(r"^###\s*Pending commands\b(.*?)(?=^##?#?\s|\Z)", re.I | re.M | re.S)


def deny(reason: str) -> dict:
  return {
    "hookSpecificOutput": {
      "hookEventName": "PreToolUse",
      "permissionDecision": "deny",
      "permissionDecisionReason": reason,
    }
  }


def ask(reason: str) -> dict:
  return {
    "hookSpecificOutput": {
      "hookEventName": "PreToolUse",
      "permissionDecision": "ask",
      "permissionDecisionReason": reason,
    }
  }


def edit_target(tool_input: dict) -> str:
  return str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")


def new_text_for(project_dir: Path, rel: str, tool_name: str, tool_input: dict) -> str:
  """File text after the edit (best effort for Edit/MultiEdit)."""
  if "content" in tool_input and tool_name != "Edit":
    return str(tool_input.get("content") or "")
  try:
    text = (Path(project_dir) / rel).read_text(encoding="utf-8", errors="replace")
  except OSError:
    text = ""
  edits = tool_input.get("edits")
  if not isinstance(edits, list):
    edits = [tool_input]
  for e in edits:
    if not isinstance(e, dict):
      continue
    old, new = str(e.get("old_string") or ""), str(e.get("new_string") or "")
    if old and old in text:
      text = text.replace(old, new) if e.get("replace_all") else text.replace(old, new, 1)
    elif not old:
      text = new + text
  return text


_BASH_BLOCK = re.compile(r"```(?:bash|sh)\b(.*?)```", re.I | re.S)
_PIPELINE = r"(?:exec|run)\s+(?:-\S+\s+)*pipeline\b|hpcperfstats_pipeline_1"
# Reference file -> pattern of a Pending block that needs it (operator decision
# 2026-12-04: read the area files the blocks touch, not every reference file).
OPERATOR_AREAS = (
  ("db.md", re.compile(r"(?:exec|run)\s+(?:-\S+\s+)*db\b|hpcperfstats_db_1|\bpsql\b|\bpg_dump\b")),
  ("pipeline-logs.md", re.compile(r"\blogs\s+(?:-\S+\s+)*(?:pipeline|hpcperfstats_pipeline_1)\b")),
  ("pipeline-python.md", re.compile(r"(?:" + _PIPELINE + r").*\bpython3?\b")),
  ("pipeline-processes.md", re.compile(r"(?:" + _PIPELINE + r").*(?:\bps\b|py-spy|/proc/|\btop\b|pidstat)")),
  ("valkey-rabbitmq.md", re.compile(r"valkey|rabbitmq")),
  ("gpu.md", re.compile(r"\bdcgmi\b|nvidia-smi|xpumcli")),
  ("monitor-nodes.md", re.compile(r"\bssh\b|\brpm\s+-q|\bsystemctl\b|hpcperfstats_monitor")),
  ("podman-compose.md", re.compile(r"podman-compose")),
  ("host.md", re.compile(r"\bpodman\s+(?:inspect|ps)\b|\bdf\b|iostat|/proc/diskstats|journalctl|openssl|\bmount\b")),
)


def _operator_discovery_section(plan_text: str) -> str | None:
  m = _OD_HEADING.search(plan_text or "")
  if not m:
    return None
  rest = plan_text[m.end() :]
  nxt = re.search(r"^##\s", rest, re.M)
  return rest[: nxt.start()] if nxt else rest


def operator_discovery_in_progress(plan_text: str) -> bool:
  """True when ``## Operator discovery`` is in progress or has pending bash."""
  section = _operator_discovery_section(plan_text)
  if section is None:
    return False
  pending = _PENDING.search(section)
  if pending and _BASH_BLOCK.search(pending.group(1)):
    return True
  st = _OD_STATUS.search(section)
  return bool(st) and st.group(1).lower() == "in progress"


def operator_reference_files(plan_text: str, available: list) -> list:
  """Reference files the Pending blocks need; every file for an unknown block."""
  section = _operator_discovery_section(plan_text) or ""
  pending = _PENDING.search(section)
  need = set()
  for block in _BASH_BLOCK.findall(pending.group(1) if pending else ""):
    text = " ".join(block.split()).lower()
    hits = {name for name, pat in OPERATOR_AREAS if pat.search(text)}
    need |= hits or set(available)
  return sorted(n for n in available if n in need)


def _add(reqs: list, req: dict) -> None:
  if all(r["key"] != req["key"] for r in reqs):
    reqs.append(req)


def _add_rule(reqs: list, rule, why: str) -> None:
  if rule.kind == "skill":
    _add(reqs, {"key": "skill:" + rule.name, "kind": "skill", "name": rule.name,
                "path": rule.rel_path, "why": why})
  else:
    _add(reqs, {"key": "file:" + rule.rel_path, "kind": "file", "name": rule.name,
                "path": rule.rel_path, "why": why})
  for imp in rule.imports:
    _add(reqs, {"key": "file:" + imp, "kind": "file", "name": imp, "path": imp,
                "why": "imported by " + rule.rel_path})


def requirements(
  project_dir: Path,
  rel: str,
  session_id: str,
  plan_text: str | None = None,
  monitor_agent: bool = False,
) -> list:
  """Everything an edit of ``rel`` needs loaded, as requirement dicts.

  Keys: ``kind`` (``file`` | ``skill`` | ``full``), ``name``, ``path``
  (checkout-relative), ``why``. The monitor agent starts without always-on
  rules, so its edits also need every always-on shared rule.
  """
  reqs = []
  if monitor_agent:
    for rule in hook_rules.shared_always_on(project_dir):
      _add_rule(reqs, rule, "shared always-on rule (monitor agent)")
  for rule in hook_rules.rules_for_path(project_dir, rel):
    _add_rule(reqs, rule, "paths: match")
  names = []
  prompt = hook_ledger.last_prompt_row(project_dir, session_id)
  for key in prompt.get("keywords") or ():
    row = hook_rules.KEYWORD_BY_KEY.get(key)
    if row and hook_rules.row_applies(row, rel):
      names += [(n, "prompt keyword: " + row.label) for n in row.rules]
  if hook_rules.glob_match(hook_rules.PLANS_GLOB, rel):
    names += [(n, "plan file") for n in hook_rules.PLAN_RULES]
  if hook_rules.matches_any(hook_rules.OPERATOR_SKILL_GLOBS, rel):
    names.append((hook_rules.OPERATOR_SKILL, "plans and operator docs"))
  for name, why in names:
    rule = hook_rules.resolve_name(project_dir, name)
    if rule is not None:
      _add_rule(reqs, rule, why)
  if (
    plan_text is not None
    and hook_rules.glob_match(hook_rules.PLAN_FILE_GLOB, rel)
    and operator_discovery_in_progress(plan_text)
  ):
    ref_dir = Path(project_dir) / OPERATOR_REFERENCE_DIR
    available = sorted(f.name for f in ref_dir.glob("*.md")) if ref_dir.is_dir() else []
    for name in operator_reference_files(plan_text, available):
      p = OPERATOR_REFERENCE_DIR + "/" + name
      _add(reqs, {"key": "full:" + p, "kind": "full", "name": p, "path": p,
                  "why": "a Pending block needs this area: read in FULL"})
  return reqs


def _line_count(path: Path) -> int:
  try:
    with open(str(path), "rb") as fh:
      return sum(1 for _ in fh)
  except OSError:
    return 0


def _is_full_read(row: dict, lines: int) -> bool:
  if row.get("offset") not in (None, 0, 1):
    return False
  limit = row.get("limit")
  return limit is None or (isinstance(limit, int) and limit >= lines)


def missing(project_dir: Path, session_id: str, agent: str, reqs: list) -> list:
  """Requirements not satisfied by the agent's current-epoch ledger."""
  if not reqs:
    return []
  rows = hook_ledger.rows(project_dir, session_id, agent)
  have = {
    str(r.get("path")) for r in rows
    if r.get("kind") in ("read", "loaded") and r.get("path")
  }
  skills = hook_ledger.skills_loaded(project_dir, session_id, agent)
  out = []
  for req in reqs:
    if req["kind"] == "skill":
      ok = req["name"] in skills or req["path"] in have
    elif req["kind"] == "full":
      lines = _line_count(Path(project_dir) / req["path"])
      ok = any(
        r.get("kind") == "read" and r.get("path") == req["path"]
        and _is_full_read(r, lines)
        for r in rows
      )
    else:
      ok = req["path"] in have
    if not ok:
      out.append(req)
  return out


def missing_with_retry(project_dir: Path, session_id: str, agent: str, reqs: list) -> list:
  """``missing`` re-checked for RETRY_WINDOW_S (async InstructionsLoaded)."""
  deadline = time.monotonic() + RETRY_WINDOW_S
  gaps = missing(project_dir, session_id, agent, reqs)
  while gaps and time.monotonic() < deadline:
    time.sleep(RETRY_STEP_S)
    gaps = missing(project_dir, session_id, agent, reqs)
  return gaps


def profile_decision(rel: str) -> dict | None:
  """Deny (unknown profile) / ask (outside the profile) / None (allowed)."""
  raw = os.environ.get(PROFILE_ENV, "")
  profile = raw.strip().lower() or DEFAULT_PROFILE
  if profile not in PROFILES:
    return deny(
      "Unknown {}={!r}; use one of {} (set it in .claude/settings.local.json "
      "env).".format(PROFILE_ENV, raw, ", ".join(PROFILES))
    )
  monitor = hook_rules.is_monitor_path(rel)
  if profile == "container" and monitor:
    return ask(
      f"Workspace profile `container` ({PROFILE_ENV}): monitor/ is read-only; editing "
      f"`{rel}` needs the user's confirmation."
    )
  if profile == "monitor" and not monitor:
    return ask(
      f"Workspace profile `monitor` ({PROFILE_ENV}): edits outside monitor/ need the "
      f"user's authorization; editing `{rel}`."
    )
  return None


def is_monitor_agent(payload: dict, project_dir: Path, session_id: str, agent: str) -> bool:
  """The payload's ``agent_type`` (else the agent's last SubagentStart row)
  is MONITOR_AGENT_TYPE."""
  given = str(payload.get("agent_type") or "")
  if not given and agent != hook_ledger.MAIN_AGENT:
    for r in reversed(hook_ledger.rows(project_dir, session_id, agent, since_epoch=False)):
      if r.get("kind") == "subagent_start":
        given = str(r.get("agent_type") or "")
        break
  return given == MONITOR_AGENT_TYPE


def stack_decision(payload: dict, project_dir: Path, rel: str) -> dict | None:
  """Deny an edit that would mix the container and monitor stacks.

  Only an agent of type MONITOR_AGENT_TYPE edits ``monitor/``, and it edits
  nothing of the container stack; an agent that ever loaded (Read or
  auto-load, compactions included) a rule of the other stack, or
  ``CLAUDE.md`` for a monitor edit, may not edit its own stack's files.
  Neutral paths (``hook_rules.NEUTRAL_GLOBS``) pass. A glob load that a
  neutral file triggered (``hook_rules.NEUTRAL_TRIGGER_GLOBS``, for example
  the container plan rules on a read of ``.plans/``) does not count: the
  agent disregards those rules; a load with no recorded trigger counts.
  """
  stack = hook_rules.path_stack(rel)
  if stack is None:
    return None
  session_id = str(payload.get("session_id") or "unknown")
  agent = hook_ledger.agent_of(payload)
  monitor_agent = is_monitor_agent(payload, project_dir, session_id, agent)
  if stack == "monitor" and not monitor_agent:
    return deny(
      f"{STACK_LAW}: only a `{MONITOR_AGENT_TYPE}` agent edits monitor/. Hand the "
      f"`{rel}` work to a fresh agent with subagent_type \"{MONITOR_AGENT_TYPE}\" "
      "(.claude/agents/monitor.md); this agent, a fork and other agent types "
      "never edit monitor/."
    )
  if stack == "container" and monitor_agent:
    return deny(
      f"{STACK_LAW}: the `{MONITOR_AGENT_TYPE}` agent edits only monitor/; "
      f"`{rel}` is container code. Report the needed change back to the session "
      "(the consumer plan in monitor-consumer-side-plan.md); a container agent "
      "makes it."
    )
  other = "container" if stack == "monitor" else "monitor"
  crossed = sorted({
    str(r.get("path")) for r in hook_ledger.rows(
      project_dir, session_id, agent, since_epoch=False
    )
    if r.get("kind") in ("read", "loaded")
    and hook_rules.rule_stack(str(r.get("path") or "")) == other
    and not (
      r.get("kind") == "loaded"
      and r.get("reason") == "path_glob_match"
      and r.get("trigger")
      and hook_rules.matches_any(hook_rules.NEUTRAL_TRIGGER_GLOBS, str(r["trigger"]))
    )
  })
  if crossed:
    return deny(
      f"{STACK_LAW}: agent `{agent}` loaded {other} rules ({', '.join(crossed[:6])}"
      f"{', ...' if len(crossed) > 6 else ''}), so it may not edit {stack} files "
      f"such as `{rel}`. Start a fresh {stack} agent for this work; inspect the "
      "other stack's code with Bash (grep, sed -n), which loads no rules."
    )
  return None


def _missing_text(project_dir: Path, gaps: list) -> str:
  lines = []
  for req in gaps:
    abs_path = str(Path(project_dir) / req["path"])
    if req["kind"] == "skill":
      lines.append(
        "  - invoke skill `{}` (or Read {}) [{}]".format(req["name"], abs_path, req["why"])
      )
    elif req["kind"] == "full":
      lines.append(
        "  - Read {} in FULL (no offset/limit) [{}]".format(abs_path, req["why"])
      )
    else:
      lines.append("  - Read {} [{}]".format(abs_path, req["why"]))
  return "\n".join(lines)


def plan_issues(rel: str, new_text: str) -> list:
  """``hook_plan_checks`` issues; raises when that module cannot be imported."""
  import hook_plan_checks

  return list(hook_plan_checks.plan_write_issues(rel, new_text))


def pre_edit(payload: dict, project_dir: Path) -> dict | None:
  """Gate decision for one edit payload (None = allow)."""
  tool_input = payload.get("tool_input") or {}
  fp = edit_target(tool_input)
  rel = hook_rules.rel_path(project_dir, fp, str(payload.get("cwd") or ""))
  if rel is None or hook_rules.is_excluded(rel):
    return None
  prof = profile_decision(rel)
  if prof is not None and prof["hookSpecificOutput"]["permissionDecision"] == "deny":
    return prof
  stack = stack_decision(payload, project_dir, rel)
  if stack is not None:
    return stack
  session_id = str(payload.get("session_id") or "unknown")
  agent = hook_ledger.agent_of(payload)
  is_plan = hook_rules.glob_match(hook_rules.PLAN_FILE_GLOB, rel)
  new_text = (
    new_text_for(project_dir, rel, str(payload.get("tool_name") or ""), tool_input)
    if is_plan else None
  )
  reqs = requirements(
    project_dir, rel, session_id, new_text,
    is_monitor_agent(payload, project_dir, session_id, agent),
  )
  gaps = missing_with_retry(project_dir, session_id, agent, reqs)
  issues = plan_issues(rel, new_text or "") if is_plan else []
  if gaps or issues:
    parts = [f"BLOCKED by the project edit gate: editing `{rel}`."]
    if gaps:
      parts.append(
        f"Load these first (agent `{agent}`, since the last compaction; a partial "
        f"Read counts unless FULL is stated):\n{_missing_text(project_dir, gaps)}"
      )
    if issues:
      parts.append(
        "Plan file checks failed:\n" + "\n".join("  - " + i for i in issues)
      )
    parts.append("Then list the rules under `## Agent rule dispatch` and retry.")
    return deny("\n".join(parts))
  return prof


_OPS = {"&&", "||", ";", "|", "&", "(", ")", "\n", ";;", "|&", ";&"}
_WRAPPERS = {"sudo", "env", "time", "nice", "ionice", "nohup", "command", "exec",
             "stdbuf", "setsid", "chrt", "taskset", "unbuffer", "builtin", "xargs"}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_HEREDOC = re.compile(
  r"<<-?\s*([\"']?)([A-Za-z_][\w-]*)\1[^\n]*\n.*?\n[ \t]*\2[ \t]*(?=\n|$)", re.S
)
_GIT_OPTS_WITH_ARG = {"-c", "--namespace", "--exec-path", "--config-env",
                      "--super-prefix"}
# git commit short options that take an argument (the rest of a cluster).
_COMMIT_ARG_SHORTS = "mFCctSu"


def _tokens(cmd: str) -> list:
  lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()\n")
  lex.whitespace = " \t\r"
  lex.whitespace_split = True
  lex.commenters = "#"
  try:
    return list(lex)
  except ValueError:
    return re.split(r"[ \t\r]+|(?=[;&|\n])|(?<=[;&|\n])", cmd)


def segments(cmd: str) -> list:
  """Simple-command token lists of a shell line (heredoc bodies dropped)."""
  def first_line(m):
    return re.sub(r"^<<-?\s*([\"']?)[A-Za-z_][\w-]*\1", "", m.group(0).split("\n", 1)[0])

  seg, out = [], []
  for t in _tokens(_HEREDOC.sub(first_line, cmd or "")):
    if not t:
      continue
    if t in _OPS or set(t) <= set(";&|\n()"):
      if seg:
        out.append(seg)
      seg = []
    else:
      seg.append(t)
  if seg:
    out.append(seg)
  return out


def _abspath(p: str, cwd: str) -> str:
  p = os.path.expanduser(p)
  return os.path.normpath(p if os.path.isabs(p) else os.path.join(cwd, p))


def git_toplevel(path: str) -> str:
  d = path
  while d and not os.path.isdir(d):
    d = os.path.dirname(d)
  try:
    r = subprocess.run(
      ["git", "-C", d or "/", "rev-parse", "--show-toplevel"],
      capture_output=True, text=True, timeout=3, check=False,
    )
    if r.returncode == 0 and r.stdout.strip():
      return os.path.realpath(r.stdout.strip())
  except (OSError, subprocess.SubprocessError):
    pass
  return ""


def commit_would_stash(top: str) -> bool:
  """True when a pre-commit hook is installed and tracked files have
  unstaged changes: pre-commit stashes them while hooks run, and an edit
  saved in that window can be lost on restore."""
  if not top:
    return False
  try:
    hook = subprocess.run(
      ["git", "-C", top, "rev-parse", "--path-format=absolute", "--git-path",
       "hooks/pre-commit"],
      capture_output=True, text=True, timeout=3, check=False,
    ).stdout.strip()
    if not hook or not os.access(hook, os.X_OK):
      return False
    r = subprocess.run(
      ["git", "-C", top, "diff", "--quiet"], capture_output=True, timeout=20,
      check=False,
    )
    return r.returncode == 1
  except (OSError, subprocess.SubprocessError):
    return False


STASH_REASON = (
  "COMMIT WOULD STASH: {top} has unstaged changes (possibly another "
  "session's or the user's in-progress work). Its pre-commit hook stashes them "
  "while hooks run, and an edit saved in that window can be lost on restore. "
  "Commit with `git isolated-commit -m MSG -- PATH...` instead (do not stage "
  "first; name the paths). Only if the user explicitly asks for a plain "
  "commit, prefix it with ISOLATED_COMMIT_BYPASS=1."
)
NO_VERIFY_REASON = (
  "`{what}` skips the git hooks. Never bypass hooks without the user asking; "
  "fix what the hook reports instead."
)
ADD_ALL_REASON = (
  "`git add {arg}` stages every change in the shared checkout, including other "
  "sessions' work. Stage only the files you changed, by explicit path (or use "
  "`git isolated-commit -m MSG -- PATH...`)."
)


def _git_issues(args: list, env: dict, cwd: str) -> list:
  d, i, configs = cwd, 0, []
  while i < len(args) and args[i].startswith("-"):
    a = args[i]
    if a == "-C" and i + 1 < len(args):
      d = _abspath(args[i + 1], d)
      i += 2
      continue
    if a in ("--git-dir", "--work-tree") and i + 1 < len(args):
      d = _abspath(args[i + 1], d)
      i += 2
      continue
    if a.startswith(("--git-dir=", "--work-tree=")):
      d = _abspath(a.split("=", 1)[1], d)
    elif a in _GIT_OPTS_WITH_ARG and i + 1 < len(args):
      if a == "-c":
        configs.append(args[i + 1])
      i += 2
      continue
    elif a.startswith("-c") and len(a) > 2:
      configs.append(a[2:])
    i += 1
  if i >= len(args):
    return []
  sub, rest = args[i], args[i + 1 :]
  issues = []
  if "--no-verify" in rest:
    issues.append(NO_VERIFY_REASON.format(what="git " + sub + " --no-verify"))
  if sub == "commit":
    for a in rest:
      if a == "--":
        break
      if a.startswith("-") and not a.startswith("--"):
        for ch in a[1:]:
          if ch == "n":
            issues.append(NO_VERIFY_REASON.format(what="git commit " + a))
            break
          if ch in _COMMIT_ARG_SHORTS:
            break
    if any(c.lower().startswith("core.hookspath") for c in configs):
      issues.append(NO_VERIFY_REASON.format(what="git -c core.hooksPath=... commit"))
    if env.get("ISOLATED_COMMIT_BYPASS") != "1":
      top = git_toplevel(d)
      if commit_would_stash(top):
        issues.append(STASH_REASON.format(top=top))
  if sub == "add":
    for a in rest:
      short_all = a.startswith("-") and not a.startswith("--") and "A" in a[1:]
      if a in ("-A", "--all", ".", ":/", "./") or short_all:
        issues.append(ADD_ALL_REASON.format(arg=a))
        break
  return issues


def _strip_wrappers(seg: list, env: dict) -> list:
  i = 0
  while i < len(seg):
    t = seg[i]
    if _ASSIGN.match(t):
      k, val = t.split("=", 1)
      env[k] = val
      i += 1
      continue
    b = os.path.basename(t)
    if b in _WRAPPERS:
      i += 1
      while i < len(seg) and seg[i].startswith("-"):
        i += 1
      continue
    if b == "timeout":
      i += 1
      while i < len(seg) and seg[i].startswith("-"):
        i += 1
      i += 1
      continue
    break
  return seg[i:]


_REDIRECT = re.compile(r"^(?:\d*|&)(>>?\|?|<<<|<>|<)(.*)$")


def _split_redirects(seg: list) -> tuple:
  """``(words, write_targets)``: a segment's words without its redirections,
  and the files its ``>`` / ``>>`` / ``&>`` redirections write."""
  words, targets, i = [], [], 0
  while i < len(seg):
    m = _REDIRECT.match(seg[i])
    if not m:
      words.append(seg[i])
      i += 1
      continue
    target = m.group(2)
    if not target and i + 1 < len(seg):
      i += 1
      target = seg[i]
    if ">" in m.group(1) and target and not target.startswith("&"):
      targets.append(target)
    i += 1
  return words, targets


def _simple_commands(cmd: str, cwd: str, env: dict | None = None, depth: int = 0):
  """Yield ``(argv, redirect_targets, env, cwd)`` per simple command, following
  ``cd``, ``export``, ``sh -c`` and ``eval``."""
  state_env = dict(env or {})
  for seg in segments(cmd):
    words, redirects = _split_redirects(seg)
    seg_env = dict(state_env)
    argv = _strip_wrappers(words, seg_env)
    yield argv, redirects, seg_env, cwd
    if not argv:
      state_env.update(seg_env)
      continue
    exe, args = os.path.basename(argv[0]), argv[1:]
    if exe in ("cd", "pushd"):
      if args and args[0] != "-":
        cwd = _abspath(args[0], cwd)
    elif exe == "export":
      for a in args:
        if _ASSIGN.match(a):
          k, val = a.split("=", 1)
          state_env[k] = val
    elif exe in ("bash", "sh", "zsh", "dash") and "-c" in args and depth < 3:
      j = args.index("-c")
      if j + 1 < len(args):
        yield from _simple_commands(args[j + 1], cwd, seg_env, depth + 1)
    elif exe == "eval" and depth < 3:
      yield from _simple_commands(" ".join(args), cwd, seg_env, depth + 1)


def command_issues(cmd: str, cwd: str, env: dict | None = None) -> list:
  """Reasons to deny a Bash command (empty list = allow)."""
  issues = []
  for argv, _, seg_env, seg_cwd in _simple_commands(cmd, cwd, env):
    if argv and os.path.basename(argv[0]) == "git":
      issues += _git_issues(argv[1:], seg_env, seg_cwd)
  return issues


def _positionals(args: list, arg_opts: str) -> tuple:
  """``(positionals, option_values)`` of ``args``. A short option in
  ``arg_opts`` takes the rest of its word or else the next word; ``--name=v``
  is stored under ``name``; flags map to ``""``."""
  pos, values, i = [], {}, 0
  while i < len(args):
    a = args[i]
    if a == "--":
      return pos + args[i + 1 :], values
    if a.startswith("--"):
      name, _, val = a[2:].partition("=")
      values[name] = val
    elif a.startswith("-") and len(a) > 1:
      for k, ch in enumerate(a[1:], 1):
        if ch in arg_opts:
          val = a[k + 1 :]
          if not val and i + 1 < len(args):
            i += 1
            val = args[i]
          values[ch] = val
          break
        values[ch] = ""
    else:
      pos.append(a)
    i += 1
  return pos, values


def _inplace_files(args: list, script_opts: str) -> list:
  """Files a ``sed -i`` / ``perl -i`` edits in place (empty without ``-i``).
  The ``-i`` backup suffix is attached; without ``-e``/``-f`` the first
  positional is the script."""
  inplace = scripts = False
  pos, i = [], 0
  while i < len(args):
    a = args[i]
    if a.startswith("--in-place"):
      inplace = True
    elif a.startswith(("--expression", "--file")):
      scripts = True
      i += "=" not in a
    elif a.startswith("-") and len(a) > 1 and not a.startswith("--"):
      for k, ch in enumerate(a[1:], 1):
        if ch == "i":
          inplace = True
          break
        if ch in script_opts:
          scripts = True
          i += k == len(a) - 1
          break
    elif not a.startswith("--"):
      pos.append(a)
    i += 1
  if not inplace:
    return []
  return pos if scripts else pos[1:]


_COPY_ARG_OPTS = {"cp": "St", "mv": "St", "ln": "St", "install": "mogSt"}


def _argv_write_targets(argv: list, cwd: str) -> list:
  """Files one simple command writes, judged by its program and options."""
  exe, args = os.path.basename(argv[0]), argv[1:]
  if exe == "tee":
    return _positionals(args, "")[0]
  if exe == "sed":
    return _inplace_files(args, "ef")
  if exe == "perl":
    return _inplace_files(args, "eE")
  if exe == "dd":
    return [a[3:] for a in args if a.startswith("of=")]
  if exe == "truncate":
    return _positionals(args, "sr")[0]
  if exe in _COPY_ARG_OPTS:
    pos, values = _positionals(args, _COPY_ARG_OPTS[exe])
    target_dir = values.get("t") or values.get("target-directory") or None
    if target_dir is None:
      if len(pos) < 2:
        return []
      dest, pos = pos[-1], pos[:-1]
      if not (dest.endswith("/") or os.path.isdir(_abspath(dest, cwd))):
        return [dest]
      target_dir = dest
    return [os.path.join(target_dir, os.path.basename(src.rstrip("/"))) for src in pos]
  return []


_INTERPRETER = re.compile(r"^(python[\d.]*t?|node|ruby|perl)$")
_LIT = r"(['\"])([^'\"\n]+)\{q}"
_WRITE_MODE = r"\s*,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]"
_LITERAL_WRITES = tuple(
  re.compile(p.format(lit=_LIT.format(q=n), n=n))
  for p, n in (
    (r"\bopen\(\s*{lit}" + _WRITE_MODE, 1),
    (r"Path\(\s*{lit}\s*\)\s*\.\s*write_(?:text|bytes)\(", 1),
    (r"\b(?:replace|rename|copy|copy2|copyfile|move|symlink|link)\([^,()]+,\s*{lit}", 1),
    (r"\b(?:write|append)File(?:Sync)?\(\s*{lit}", 1),
  )
)
_ASSIGNED_LITERAL = re.compile(r"\b(\w+)\s*=\s*(?:[\w.]*Path\(\s*)?" + _LIT.format(q=2))


def _interpreter_write_targets(code: str) -> list:
  """String-literal paths a Python / Node / Ruby / Perl script writes:
  ``open(LIT, 'w')``, ``Path(LIT).write_text``, ``os.replace(x, LIT)``,
  ``writeFileSync(LIT)``, and a literal bound to a name that one of those
  write forms uses."""
  out = [m.group(2) for rx in _LITERAL_WRITES for m in rx.finditer(code)]
  for m in _ASSIGNED_LITERAL.finditer(code):
    name = re.escape(m.group(1))
    if re.search(
      r"\bopen\(\s*" + name + _WRITE_MODE + "|\\b" + name + r"\s*\.\s*write_(?:text|bytes)\(",
      code,
    ):
      out.append(m.group(3))
  return out


def bash_write_targets(cmd: str, cwd: str) -> list:
  """Absolute paths a Bash command writes (redirections, ``tee``, in-place
  ``sed``/``perl``, ``cp``/``mv``/``install``/``ln``, ``dd of=``,
  ``truncate``, and literal paths an inline interpreter script writes).
  Paths a program computes at runtime are not seen."""
  out = []
  for argv, redirects, _, seg_cwd in _simple_commands(cmd, cwd):
    found = list(redirects)
    if argv:
      found += _argv_write_targets(argv, seg_cwd)
      if _INTERPRETER.match(os.path.basename(argv[0])):
        found += _interpreter_write_targets(cmd)
    for p in found:
      path = _abspath(p, seg_cwd)
      if not path.startswith("/dev/") and path not in out:
        out.append(path)
  return out


PLAN_BASH_REASON = (
  "BLOCKED by the project edit gate: this Bash command writes the live plan "
  "`{rel}`. Edit live plans with the Edit or Write tool so the plan checks run."
)


def _bash_write_gate(payload: dict, project_dir: Path, cmd: str, cwd: str) -> dict | None:
  """The edit gate for files a Bash command writes (None = allow)."""
  session_id = str(payload.get("session_id") or "unknown")
  agent = hook_ledger.agent_of(payload)
  blocked, prof = [], None
  for target in bash_write_targets(cmd, cwd):
    rel = hook_rules.rel_path(project_dir, target, cwd)
    if rel is None or hook_rules.is_excluded(rel):
      continue
    if hook_rules.glob_match(hook_rules.PLAN_FILE_GLOB, rel):
      return deny(PLAN_BASH_REASON.format(rel=rel))
    decision = profile_decision(rel)
    if decision is not None and decision["hookSpecificOutput"]["permissionDecision"] == "deny":
      return decision
    # An unexpanded `$VAR` target is no knowable checkout path.
    stack = None if "$" in target else stack_decision(payload, project_dir, rel)
    if stack is not None:
      return stack
    prof = prof or decision
    gaps = missing_with_retry(
      project_dir, session_id, agent,
      requirements(
        project_dir, rel, session_id, None,
        is_monitor_agent(payload, project_dir, session_id, agent),
      ),
    )
    if gaps:
      blocked.append(f"`{rel}`:\n{_missing_text(project_dir, gaps)}")
  if not blocked:
    return prof
  return deny(
    "BLOCKED by the project edit gate: this Bash command writes gated files. "
    f"Load these first (agent `{agent}`, since the last compaction):\n"
    + "\n".join(blocked)
    + "\nPrefer the Edit or Write tool for gated files; then list the rules "
    "under `## Agent rule dispatch` and retry."
  )


def bash_check(payload: dict, project_dir: Path) -> dict | None:
  """PreToolUse Bash decision (None = allow)."""
  cmd = str((payload.get("tool_input") or {}).get("command") or "")
  cwd = str(payload.get("cwd") or project_dir)
  issues = command_issues(cmd, cwd)
  if issues:
    return deny(
      "BLOCKED by the project Bash hook:\n" + "\n".join("- " + i for i in issues)
    )
  return _bash_write_gate(payload, project_dir, cmd, cwd)

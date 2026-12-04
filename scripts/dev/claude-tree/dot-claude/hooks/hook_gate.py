"""Read-before-edit gate, workspace profile and git safety checks.

``pre_edit`` (PreToolUse Edit|Write|MultiEdit|NotebookEdit) denies an edit
until every rule whose ``paths:`` match the file, its ``@`` imports, prompt
keyword extras and required skills are in the calling agent's ledger for the
current epoch. ``bash_check`` (PreToolUse Bash) denies a plain ``git commit``
that would let pre-commit stash other files' unstaged work, ``--no-verify``
and ``git add -A`` / ``git add .``. Stdlib only (python 3.9).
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
  project_dir: Path, rel: str, session_id: str, plan_text: str | None = None
) -> list:
  """Everything an edit of ``rel`` needs loaded, as requirement dicts.

  Keys: ``kind`` (``file`` | ``skill`` | ``full``), ``name``, ``path``
  (checkout-relative), ``why``.
  """
  reqs = []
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
  session_id = str(payload.get("session_id") or "unknown")
  agent = hook_ledger.agent_of(payload)
  is_plan = hook_rules.glob_match(hook_rules.PLAN_FILE_GLOB, rel)
  new_text = (
    new_text_for(project_dir, rel, str(payload.get("tool_name") or ""), tool_input)
    if is_plan else None
  )
  reqs = requirements(project_dir, rel, session_id, new_text)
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


def command_issues(cmd: str, cwd: str, env: dict | None = None, depth: int = 0) -> list:
  """Reasons to deny a Bash command (empty list = allow)."""
  state_env = dict(env or {})
  issues = []
  for seg in segments(cmd):
    seg_env = dict(state_env)
    argv = _strip_wrappers(seg, seg_env)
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
        issues += command_issues(args[j + 1], cwd, seg_env, depth + 1)
    elif exe == "eval" and depth < 3:
      issues += command_issues(" ".join(args), cwd, seg_env, depth + 1)
    elif exe == "git":
      issues += _git_issues(args, seg_env, cwd)
  return issues


def bash_check(payload: dict, project_dir: Path) -> dict | None:
  """PreToolUse Bash decision (None = allow)."""
  cmd = str((payload.get("tool_input") or {}).get("command") or "")
  cwd = str(payload.get("cwd") or project_dir)
  issues = command_issues(cmd, cwd)
  if not issues:
    return None
  return deny("BLOCKED by the project Bash hook:\n" + "\n".join("- " + i for i in issues))

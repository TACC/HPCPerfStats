"""Rule matcher for the project hooks: frontmatter, globs, keyword tables.

Stdlib only; runs on the system python3 (3.9). Rules are
``.claude/rules/**/*.md`` (``paths:`` frontmatter, Claude glob semantics) and
skills ``.claude/skills/<name>/SKILL.md`` that carry ``paths:``. All paths are
checkout-relative POSIX strings.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import NamedTuple

RULES_DIR = ".claude/rules"
SKILLS_DIR = ".claude/skills"
OPERATOR_SKILL = "operator-commands"

# Never gated: hook state, the personal settings file, run logs.
EXCLUDED_GLOBS = (
  ".claude/state/**",
  ".claude/settings.local.json",
  "test_runs/**",
)

# Edits here need the operator-commands skill loaded.
OPERATOR_SKILL_GLOBS = (".plans/**", "docs/how-to/operate/**")
PLAN_FILE_GLOB = ".plans/*.plan.md"
PLANS_GLOB = ".plans/**"

PRODUCT_PREFIXES = ("hpcperfstats/", "scripts/", "services-conf/")
MONITOR_PREFIX = "monitor/"
MONITOR_RULES_PREFIX = RULES_DIR + "/monitor/"
# General laws for both stacks; the monitor agent starts without always-on
# rules, so the edit gate makes it Read the always-on ones here.
SHARED_RULES_PREFIX = RULES_DIR + "/shared/"

# One agent per stack (workspace-guardrails.md): config, plans and the tests
# of the .claude/ tree belong to neither stack, so any agent may edit them.
NEUTRAL_GLOBS = (
  ".claude/**",
  "CLAUDE.md",
  "CLAUDE.local.md",
  ".plans/**",
  ".unlazy/**",
  "hpcperfstats/tests/test_claude_hooks*.py",
  "hpcperfstats/tests/test_dev_setup_layout.py",
  "hpcperfstats/tests/dev_setup_layout_known.py",
)
# Files whose read makes Claude Code attach the other stack's rules (plan,
# config and template globs) though every agent reads them: a glob load they
# trigger does not tie an agent to that stack. PLAN_TEMPLATE.md is read by
# both stacks' plan rules.
NEUTRAL_TRIGGER_GLOBS = NEUTRAL_GLOBS + ("docs/plans/PLAN_TEMPLATE.md",)
# Container rules about the rule tree or the unlazy workflow, not about
# container code: loading one does not tie an agent to the container stack.
STACKLESS_RULES = (
  RULES_DIR + "/README.md",
  RULES_DIR + "/claude-config-layout.md",
  RULES_DIR + "/unlazy-scope-lifecycle.md",
)

# agent-discipline-core "Bug form / traceback / stall / timeout" row.
BUG_RE = re.compile(
  r"\b(bug|traceback|stack ?trace|stall(ed|s)?|hang|hung|timeout|"
  r"time(d)? out|crash(es|ed)?|regress(ion)?|exception|fix(es|ed)?|broken|"
  r"wedge[sd]?|deadlock|zombie)\b",
  re.I,
)
BUG_RULES = (
  "bugfix-and-perf-change-playbook",
  "exhaustive-error-path-analysis",
  "logic-change-checklist",
  "surgical-bug-fix-mandate",
  "refactor-dedup-priorities",
  "shared/no-silent-utility-removal",
)
# Monitor agent-discipline-core "Traceback / runtime error / test failure fix".
MONITOR_BUG_RULES = (
  "monitor/traceback-fix-discipline",
  "monitor/logic-change-checklist",
  "monitor/surgical-bug-fix-mandate",
  "monitor/refactor-dedup-priorities",
)
PLAN_RE = re.compile(r"\b(plan|\.plan\.md|create ?plan)\b", re.I)
PLAN_RULES = (
  "plan-creation-contract",
  "plan-live-disk-sync",
  "plan-template-enforcement",
  "compose-operator-terminal-commands",
  "deploy-ini-with-code-no-phase-zero",
  OPERATOR_SKILL,
)
OPERATOR_RE = re.compile(
  r"\boperator\b|paste ?block|run on hpcperfstats0|\bhpcperfstats0[1-9]\b|"
  r"terminal commands?",
  re.I,
)
OPERATOR_RULES = (
  "compose-operator-terminal-commands",
  OPERATOR_SKILL,
)


class KeywordRow(NamedTuple):
  """One prompt-keyword trigger.

  ``scope`` holds checkout-relative path prefixes the extras apply to
  (``""`` = every non-monitor path); ``rules`` holds rule names (file stem,
  ``monitor/<stem>``) or skill names.
  """

  key: str
  label: str
  regex: re.Pattern
  rules: tuple
  scope: tuple


SYNC_SCOPE = ("hpcperfstats/", "scripts/", "tests/")
SITE_SCOPE = ("hpcperfstats/", "services-conf/")

KEYWORD_ROWS = (
  KeywordRow("bug", "Bug/stall/timeout", BUG_RE, BUG_RULES, PRODUCT_PREFIXES),
  KeywordRow(
    "monitor-bug", "Monitor bug/traceback", BUG_RE, MONITOR_BUG_RULES,
    (MONITOR_PREFIX,),
  ),
  KeywordRow("plan", "Plan", PLAN_RE, PLAN_RULES, (".plans/",)),
  KeywordRow(
    "startup-archive-scan", "Startup archive scan",
    re.compile(r"startup (archive )?scan|archive scan", re.I),
    ("sync-timedb-canonical-startup-archive-scan",), SYNC_SCOPE,
  ),
  KeywordRow(
    "ingest-pool", "Ingest pool + sealed archive",
    re.compile(
      r"ingest pool|sealed archive|members store|archive members|"
      r"populate (pool|queue)",
      re.I,
    ),
    (
      "sync-timedb-ingest-pool-io-coordination",
      "sync-timedb-hot-path-janitor-lock-priority",
      "sync-timedb-anti-log-spam",
    ),
    SYNC_SCOPE,
  ),
  KeywordRow(
    "api", "API routes / status bands / auth",
    re.compile(
      r"\bapi routes?\b|\bendpoints?\b|status bands?|"
      r"\bauth(entication|orization)?\b",
      re.I,
    ),
    ("api-breaking-change-contract", "pipeline-endpoint-matrix-drift-guard"),
    SITE_SCOPE,
  ),
  KeywordRow(
    "migrations", "Migrations",
    re.compile(r"\bmigrations?\b|makemigrations|RunPython", re.I),
    (
      "django-migration-numbering",
      "startup-migration-bounded-work",
      "migration-fail-closed-gates",
    ),
    SITE_SCOPE,
  ),
  KeywordRow(
    "job-detail", "Job Detail / Extended Search / metadata",
    re.compile(r"job ?detail|extended search|\bmetadata\b", re.I),
    (
      "search-metric-artifact-sync",
      "variable-metadata-cross-source-sync",
      "variable-metadata-monitor-contract",
      "researcher-job-detail-doc-sync",
      "job-detail-analysis-tab-consistency",
      "gpu-host-data-source-priority",
    ),
    ("hpcperfstats/", "scripts/", "docs/"),
  ),
  KeywordRow(
    "plots", "Plots / Bokeh",
    re.compile(r"\bplots?\b|\bbokeh\b|host_plot", re.I),
    (
      "job-plot-artifacts-caching",
      "host-data-read-boundary",
      "bokeh-layout-surface-split",
      "no-scientific-notation-web",
      "job-detail-bokeh-plot-help",
    ),
    ("hpcperfstats/",),
  ),
  KeywordRow(
    "fonts-csp", "Frontend fonts / CSP",
    re.compile(
      r"\bfonts?\b|\bcsp\b|content[- ]security[- ]policy|asset urls?", re.I
    ),
    ("no-cdn-in-production",),
    ("hpcperfstats/site/", "services-conf/"),
  ),
  KeywordRow(
    "web-pages", "Web-facing pages",
    re.compile(
      r"web[- ]facing|web ?pages?|\bweb ui\b|\bspa (views?|pages?|routes?)\b|"
      r"\bnew (page|view|route)s?\b",
      re.I,
    ),
    ("web-pages-e2e-test-maintenance", "web-pages-full-e2e-completion-gate"),
    ("hpcperfstats/site/", "tests/"),
  ),
  KeywordRow(
    "pre-code-planning", "Pre-code planning",
    re.compile(
      r"pre-code|before (writing|any) code|implementation plan|"
      r"design review|\bapproach\b",
      re.I,
    ),
    ("implementation-review-workflow",),
    ("",),
  ),
  KeywordRow(
    "operator", "Operator must run terminal commands",
    OPERATOR_RE, OPERATOR_RULES, (".plans/", "docs/"),
  ),
)
KEYWORD_BY_KEY = {row.key: row for row in KEYWORD_ROWS}


class Rule(NamedTuple):
  """A rule or skill file and the globs that load it."""

  name: str
  rel_path: str
  paths: tuple
  kind: str
  imports: tuple


def _split_frontmatter(text: str) -> list | None:
  """Lines between the opening and closing ``---``, or None without one."""
  lines = text.splitlines()
  if not lines or lines[0].strip() != "---":
    return None
  for i in range(1, len(lines)):
    if lines[i].strip() in ("---", "..."):
      return lines[1:i]
  return None


def _strip_comment(value: str) -> str:
  """Drop a trailing `` #`` comment outside quotes."""
  quote = ""
  for i, ch in enumerate(value):
    if quote:
      if ch == quote:
        quote = ""
    elif ch in "\"'":
      quote = ch
    elif ch == "#" and (i == 0 or value[i - 1] in " \t"):
      return value[:i].rstrip()
  return value.rstrip()


_DQ_ESCAPES = {
  "n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "/": "/", "0": "\0",
  " ": " ",
}


def _scalar(token: str) -> str:
  """Value of one YAML scalar token (plain, single- or double-quoted)."""
  token = token.strip()
  if len(token) >= 2 and token[0] == token[-1] == "'":
    return token[1:-1].replace("''", "'")
  if len(token) >= 2 and token[0] == token[-1] == '"':
    out, i, body = [], 0, token[1:-1]
    while i < len(body):
      ch = body[i]
      if ch == "\\" and i + 1 < len(body):
        out.append(_DQ_ESCAPES.get(body[i + 1], "\\" + body[i + 1]))
        i += 2
        continue
      out.append(ch)
      i += 1
    return "".join(out)
  return token


def _split_flow(body: str) -> list:
  """Items of a flow sequence body (between ``[`` and ``]``)."""
  items, cur, quote = [], [], ""
  for ch in body:
    if quote:
      cur.append(ch)
      if ch == quote:
        quote = ""
      continue
    if ch in "\"'":
      quote = ch
      cur.append(ch)
    elif ch == ",":
      items.append("".join(cur))
      cur = []
    else:
      cur.append(ch)
  if "".join(cur).strip():
    items.append("".join(cur))
  return [_scalar(i) for i in items if i.strip()]


def parse_frontmatter_paths(text: str) -> tuple | None:
  """``paths:`` of a rule file as a tuple, or None when there is no list.

  Handles a block list (quoted or plain items), a flow list
  (``["a", "b"]``, possibly over several lines) and a single scalar.
  """
  lines = _split_frontmatter(text)
  if lines is None:
    return None
  for idx, line in enumerate(lines):
    m = re.match(r"^paths\s*:(.*)$", line)
    if not m:
      continue
    rest = _strip_comment(m.group(1)).strip()
    if rest.startswith("["):
      buf = rest
      j = idx + 1
      while "]" not in buf and j < len(lines):
        buf += " " + _strip_comment(lines[j]).strip()
        j += 1
      return tuple(_split_flow(buf[1 : buf.rfind("]")]))
    if rest:
      return (_scalar(rest),)
    items = []
    for nxt in lines[idx + 1 :]:
      if not nxt.strip() or nxt.lstrip().startswith("#"):
        continue
      im = re.match(r"^\s*-(?:\s+(.*))?$", nxt)
      if not im:
        break
      items.append(_scalar(_strip_comment(im.group(1) or "")))
    return tuple(items) if items else None
  return None


def frontmatter_body(text: str) -> str:
  """Text after the frontmatter block (the whole text when there is none)."""
  front = _split_frontmatter(text)
  if front is None:
    return text
  return "\n".join(text.splitlines()[len(front) + 2 :])


_GLOB_CACHE = {}


def _segment_regex(seg: str) -> str | None:
  """Regex for one path segment without ``/``; None for a bad ``[``."""
  out, i = [], 0
  while i < len(seg):
    ch = seg[i]
    if ch == "\\" and i + 1 < len(seg):
      out.append(re.escape(seg[i + 1]))
      i += 2
      continue
    if ch == "*":
      while i < len(seg) and seg[i] == "*":
        i += 1
      out.append("[^/]*")
      continue
    if ch == "?":
      out.append("[^/]")
    elif ch == "[":
      j = i + 1
      if j < len(seg) and seg[j] in "!^":
        j += 1
      if j < len(seg) and seg[j] == "]":
        j += 1
      while j < len(seg) and seg[j] != "]":
        j += 1
      if j >= len(seg):
        return None
      body = seg[i + 1 : j]
      neg = body[:1] in ("!", "^")
      if neg:
        body = body[1:]
      body = body.replace("\\", "\\\\")
      out.append("[" + ("^/" if neg else "") + body + "]")
      i = j
    else:
      out.append(re.escape(ch))
    i += 1
  return "".join(out)


def _compile_glob(pattern: str) -> re.Pattern | None:
  pat = pattern.strip()
  if pat.startswith("./"):
    pat = pat[2:]
  pat = pat.lstrip("/")
  if pat.endswith("/"):
    pat += "**"
  if not pat:
    return None
  segs = pat.split("/")
  parts = []
  for n, seg in enumerate(segs):
    last = n == len(segs) - 1
    if seg == "**":
      # Trailing ``a/**`` needs at least one more segment (inside ``a``).
      parts.append("[^/].*" if last and n else (".*" if last else "(?:[^/]+/)*"))
      continue
    rx = _segment_regex(seg)
    if rx is None:
      return None
    parts.append(rx if last else rx + "/")
  return re.compile(r"\A" + "".join(parts) + r"\Z", re.S)


def _expand_braces(pattern: str) -> list:
  """Expand ``{a,b}`` sets (nested allowed); ``\\{`` stays literal."""
  depth, start, i = 0, -1, 0
  while i < len(pattern):
    ch = pattern[i]
    if ch == "\\":
      i += 2
      continue
    if ch == "{":
      if depth == 0:
        start = i
      depth += 1
    elif ch == "}" and depth:
      depth -= 1
      if depth == 0:
        inner, parts, level, last, j = pattern[start + 1 : i], [], 0, 0, 0
        while j < len(inner):
          c = inner[j]
          if c == "\\":
            j += 2
            continue
          if c == "{":
            level += 1
          elif c == "}":
            level -= 1
          elif c == "," and level == 0:
            parts.append(inner[last:j])
            last = j + 1
          j += 1
        parts.append(inner[last:])
        head, tail = pattern[:start], pattern[i + 1 :]
        out = []
        for part in parts:
          out.extend(_expand_braces(head + part + tail))
        return out
    i += 1
  return [pattern]


def glob_match(pattern: str, rel_path: str) -> bool:
  """True when a checkout-relative path matches a Claude ``paths:`` glob.

  Gitignore-like, anchored at the checkout root: ``*`` never crosses ``/``,
  ``**`` as a whole segment matches zero or more segments, ``?`` one
  character, ``[...]`` a class (``!``/``^`` negates), ``{a,b}`` either
  alternative (nested sets expand too); an unterminated ``[`` makes the
  pattern match nothing; a trailing ``/`` means everything below.
  """
  if pattern not in _GLOB_CACHE:
    _GLOB_CACHE[pattern] = [_compile_glob(p) for p in _expand_braces(pattern)]
  path = rel_path.lstrip("/")
  return any(rx and rx.match(path) for rx in _GLOB_CACHE[pattern])


def matches_any(patterns, rel_path: str) -> bool:
  return any(glob_match(p, rel_path) for p in patterns)


def rel_path(project_dir: Path, file_path: str, cwd: str = "") -> str | None:
  """Checkout-relative POSIX path, or None when outside the checkout."""
  if not file_path:
    return None
  p = file_path
  if not os.path.isabs(p):
    p = os.path.join(cwd or str(project_dir), p)
  root = os.path.abspath(str(project_dir))
  for cand, base in (
    (os.path.abspath(p), root),
    (os.path.realpath(p), os.path.realpath(root)),
  ):
    rel = os.path.relpath(cand, base).replace(os.sep, "/")
    if rel not in (".", "..") and not rel.startswith("../"):
      return rel
  return None


def is_excluded(rel: str) -> bool:
  return matches_any(EXCLUDED_GLOBS, rel)


def is_monitor_path(rel: str) -> bool:
  return rel == "monitor" or rel.startswith(MONITOR_PREFIX)


def path_stack(rel: str) -> str | None:
  """``monitor``, ``container``, or None for a path of neither stack."""
  if matches_any(NEUTRAL_GLOBS, rel):
    return None
  return "monitor" if is_monitor_path(rel) else "container"


def rule_stack(rel: str) -> str | None:
  """Stack whose rule set a loaded file belongs to (None: neither).

  ``CLAUDE.md`` and every container rule count as container, always-on ones
  included; ``.claude/rules/shared/`` and STACKLESS_RULES count as neither.
  """
  if rel.startswith(MONITOR_RULES_PREFIX):
    return "monitor"
  if rel == "CLAUDE.md" or (
    rel.startswith(RULES_DIR + "/")
    and not rel.startswith(SHARED_RULES_PREFIX)
    and rel not in STACKLESS_RULES
  ):
    return "container"
  return None


_IMPORT_RE = re.compile(r"(?<![\w`@])@((?:\.{1,2}/|/)?[\w.-]+(?:/[\w.-]+)*)")
_FENCE_RE = re.compile(r"^(```|~~~).*?^\1", re.M | re.S)
_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")
_REQUIRED_RE = re.compile(r"<!--\s*required-reading:\s*([\w./-]+)\s*-->")
MAX_IMPORT_HOPS = 4


def _import_targets(project_dir: Path, rel_file: str, text: str) -> list:
  """Checkout-relative paths of existing ``@`` imports in one file."""
  body = _CODE_SPAN_RE.sub("", _FENCE_RE.sub("", frontmatter_body(text)))
  base = os.path.dirname(rel_file)
  out = []
  for m in _IMPORT_RE.finditer(body):
    ref = m.group(1).rstrip(".")
    if "/" not in ref and "." not in ref:
      continue
    joined = ref.lstrip("/") if ref.startswith("/") else os.path.join(base, ref)
    norm = os.path.normpath(joined).replace(os.sep, "/")
    if norm == ".." or norm.startswith("../"):
      continue
    if (project_dir / norm).is_file() and norm not in out:
      out.append(norm)
  # A doc the gate requires without Claude loading it into every session
  # (an `@` import in a path rule loads at session start).
  for m in _REQUIRED_RE.finditer(text):
    norm = os.path.normpath(m.group(1)).replace(os.sep, "/")
    if (project_dir / norm).is_file() and norm not in out:
      out.append(norm)
  return out


def _read(path: Path) -> str:
  try:
    return path.read_text(encoding="utf-8", errors="replace")
  except OSError:
    return ""


def _imports(project_dir: Path, rel_file: str, text: str) -> tuple:
  """Imports of a rule, followed up to MAX_IMPORT_HOPS hops."""
  seen, frontier = [], [(rel_file, text)]
  for _hop in range(MAX_IMPORT_HOPS):
    nxt = []
    for src, src_text in frontier:
      for target in _import_targets(project_dir, src, src_text):
        if target not in seen and target != rel_file:
          seen.append(target)
          nxt.append((target, _read(project_dir / target)))
    frontier = nxt
    if not frontier:
      break
  return tuple(seen)


def _rule_from_file(project_dir: Path, rel: str, name: str, kind: str) -> Rule:
  text = _read(project_dir / rel)
  return Rule(
    name, rel, parse_frontmatter_paths(text) or (), kind,
    _imports(project_dir, rel, text),
  )


def load_rules(project_dir: Path) -> list:
  """All ``.claude/rules/**/*.md`` (always-on ones with empty ``paths``) and
  every skill whose SKILL.md has ``paths:``."""
  project_dir = Path(project_dir)
  out = []
  rules_root = project_dir / RULES_DIR
  if rules_root.is_dir():
    for f in sorted(rules_root.rglob("*.md")):
      if f.is_file():
        name = f.relative_to(rules_root).with_suffix("").as_posix()
        rel = f.relative_to(project_dir).as_posix()
        out.append(_rule_from_file(project_dir, rel, name, "rule"))
  skills_root = project_dir / SKILLS_DIR
  if skills_root.is_dir():
    for f in sorted(skills_root.glob("*/SKILL.md")):
      rel = f.relative_to(project_dir).as_posix()
      rule = _rule_from_file(project_dir, rel, f.parent.name, "skill")
      if rule.paths:
        out.append(rule)
  return out


def rules_for_path(project_dir: Path, rel: str) -> list:
  """Rules and skills whose ``paths:`` match ``rel`` (always-on excluded).

  A stack path never gets a rule of the other stack's tree, even if a glob
  of that tree were to reach across (``test_stack_rule_globs_stay_in_their_stack``).
  """
  stack = path_stack(rel)
  return [
    r for r in load_rules(project_dir)
    if r.paths and matches_any(r.paths, rel)
    and (stack is None or rule_stack(r.rel_path) in (None, stack))
  ]


def always_on(project_dir: Path) -> list:
  """Rules without ``paths:`` (loaded every session)."""
  return [r for r in load_rules(project_dir) if r.kind == "rule" and not r.paths]


def shared_always_on(project_dir: Path) -> list:
  """Always-on rules of ``.claude/rules/shared/`` (both stacks)."""
  return [
    r for r in always_on(project_dir) if r.rel_path.startswith(SHARED_RULES_PREFIX)
  ]


def resolve_name(project_dir: Path, name: str) -> Rule | None:
  """Rule or skill for a table name (``stem``, ``monitor/<stem>``, skill).

  A monitor name tries ``rules/monitor/<stem>.md``, then skill
  ``monitor-<stem>``; a container name tries ``rules/<stem>.md``, then skill
  ``<stem>``. None when neither exists.
  """
  project_dir = Path(project_dir)
  if name.startswith("monitor/"):
    stem = name[len("monitor/") :]
    cands = (
      ("rule", name, RULES_DIR + "/" + name + ".md"),
      ("skill", "monitor-" + stem, SKILLS_DIR + "/monitor-" + stem + "/SKILL.md"),
    )
  else:
    cands = (
      ("rule", name, RULES_DIR + "/" + name + ".md"),
      ("skill", name, SKILLS_DIR + "/" + name + "/SKILL.md"),
    )
  for kind, rname, rel in cands:
    if (project_dir / rel).is_file():
      return _rule_from_file(project_dir, rel, rname, kind)
  return None


def keyword_keys(prompt: str) -> list:
  """Keys of KEYWORD_ROWS whose regex matches the prompt."""
  return [row.key for row in KEYWORD_ROWS if row.regex.search(prompt or "")]


def keyword_names(keys) -> list:
  """Rule/skill names of the given keyword rows, in table order."""
  out = []
  for key in keys:
    row = KEYWORD_BY_KEY.get(key)
    for n in row.rules if row else ():
      if n not in out:
        out.append(n)
  return out


def row_applies(row: KeywordRow, rel: str) -> bool:
  """True when a keyword row's extras apply to an edit of ``rel``."""
  if is_monitor_path(rel) != (row.scope == (MONITOR_PREFIX,)):
    return False
  return any(rel.startswith(prefix) for prefix in row.scope)

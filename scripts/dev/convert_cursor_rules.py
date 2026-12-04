#!/usr/bin/env python3
"""Convert the Cursor ``.mdc`` rule trees into staged Claude Code rules.

One-shot, re-runnable and deterministic. Reads
``hpcperfstats/cursor-rules/*.mdc`` (container) and
``monitor/cursor-rules/*.mdc`` (monitor) plus the Cursor hook router
(``cursor-hooks/hook_task_router.py``) and writes:

- ``<out>/rules/<name>.md`` per container rule and
  ``<out>/rules/monitor/<name>.md`` per monitor rule, with a ``paths:``
  frontmatter list (Claude glob semantics, checkout-relative);
- ``<out>/skills/<name>/SKILL.md`` per rule that has no globs, no router
  entry and is not always-on;
- a review report of every rule whose path set differs from the plain
  union of its ``.mdc`` globs and router patterns.

Path semantics. Router patterns were matched with ``fnmatch`` (``*``
crosses ``/``) plus a basename fallback; Claude globs are gitignore-like
(``*`` stays inside one segment). Router patterns are widened so the new
set matches every path the old matcher did. Patterns are pooled by rule
name across both routers, as the Cursor hook resolved them. Container
rules never load on ``monitor/**``; monitor rules load only under
``monitor/`` (and on their own rule files).

Attributes:
  CHECKOUT (Path): Git checkout root (two levels above this script).
  DEFAULT_OUT (Path): Staged ``.claude`` tree the converter writes into.
  DEFAULT_REPORT (Path): Review report path under ``test_runs/``.
  CONTAINER_SRC (str): Checkout-relative container rule tree.
  MONITOR_SRC (str): Checkout-relative monitor rule tree.
  ROUTER_DIR (str): Checkout-relative directory of the Cursor router.
  CONTAINER (str): Tree label for container rules.
  MONITOR (str): Tree label for monitor rules.
  MONITOR_SCOPE (str): Path glob for monitor always-on and fallback rules.
  MONITOR_PREFIXES (tuple[str, ...]): Path prefixes a monitor rule may use.
  PRODUCT_FALLBACK (tuple[str, ...]): Scope for a container rule whose only
    router hits are monitor paths (the old hook's bug-rule product
    prefixes, ``PRODUCT_PREFIXES`` in ``hpc_claude_hooks.py``).
  SYNTHETIC_TOP_DIRS (tuple[str, ...]): Untracked top-level dirs that the
    monitor-exclusion rewrite also lists.
  DROPPED_TOP_DIRS (frozenset[str]): Tracked top-level dirs the rewrite
    never lists (monitor itself, the relocated hook tree).
  SKILL_DESC_LIMIT (int): Maximum skill description length (characters).
  SKILL_COLLISION_PREFIX (str): Prefix for a monitor skill whose name
    collides with a container skill.
  RELOCATIONS (tuple[tuple[str, str, str], ...]): ``(tree, old_prefix,
    new_prefix)`` path relocations, first match wins; tree ``*`` applies
    to both trees.
  _SENTINEL_PATHS (tuple[str, ...]): Sentinel-handling files the
    agent-discipline-core ingest table routed to codon parity.
  _API (str): Machine API module path shared by two table-only triggers.
  _DOCKERIGNORE_TEST (str): Dockerignore drift test shared by two triggers.
  _DEPLOY_DOCS (str): Deploy doc glob shared by three INI rules.
  TABLE_ONLY_TRIGGERS (dict[str, tuple[str, ...]]): Rule -> paths that
    only the agent-discipline-core path tables named (no ``.mdc`` glob, no
    router entry); merged into the router index so those rules keep
    loading on them after the tables are removed.
  RULE_DIR_TARGET (str): Relocated prefix that holds rule files (``.mdc``
    becomes ``.md`` there).
  MIGRATION_MAP (str): Checkout-relative clause map whose reviewed rows
    mark triaged outputs (see :func:`triaged_outputs`).
  _spec (ModuleSpec): Import spec of ``semantic_reduce.py``.
  semantic_reduce (ModuleType): ``semantic_reduce.py`` beside this script;
    its ``reduce`` is applied to every written file.
"""

from __future__ import annotations

import argparse
import csv
import functools
import importlib.util
import itertools
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = CHECKOUT / "scripts" / "dev" / "claude-tree" / "dot-claude"
DEFAULT_REPORT = (
  CHECKOUT / "test_runs" / "claude-only-dev-install" / "converter-report.md"
)
CONTAINER_SRC = "hpcperfstats/cursor-rules"
MONITOR_SRC = "monitor/cursor-rules"
ROUTER_DIR = "cursor-hooks"
CONTAINER = "container"
MONITOR = "monitor"
MONITOR_SCOPE = "monitor/**"
MONITOR_PREFIXES = ("monitor/", ".claude/rules/monitor/")
PRODUCT_FALLBACK = ("hpcperfstats/**", "scripts/**", "services-conf/**")
SYNTHETIC_TOP_DIRS = (".plans", ".unlazy", ".unlazy-retired")
DROPPED_TOP_DIRS = frozenset({"monitor", "cursor-hooks"})
SKILL_DESC_LIMIT = 1536
SKILL_COLLISION_PREFIX = "monitor-"
RELOCATIONS = (
  ("*", ".cursor/plans/", ".plans/"),
  ("*", ".cursor/hooks.json", ".claude/settings.json"),
  ("*", "cursor-hooks/hooks.json", ".claude/settings.json"),
  ("*", ".cursor/hooks/", ".claude/hooks/"),
  ("*", "cursor-hooks/", ".claude/hooks/"),
  (CONTAINER, ".cursor/rules/", ".claude/rules/"),
  (MONITOR, ".cursor/rules/", ".claude/rules/monitor/"),
  ("*", "hpcperfstats/cursor-rules/", ".claude/rules/"),
  ("*", "monitor/cursor-rules/", ".claude/rules/monitor/"),
  ("*", "cursor-rules/", ".claude/rules/**/"),
  ("*", ".cursor/", ".claude/"),
)
_SENTINEL_PATHS = (
  "hpcperfstats/lib/monitor_sentinel.py",
  "hpcperfstats/dbload/lib/sync_timedb_parsing.py",
  "hpcperfstats/dbload/codon/feed_collapse.py",
  "hpcperfstats/dbload/codon/feed_collapse_capi.py",
  "hpcperfstats/dbload/codon/pyext_ft_init.c",
  "hpcperfstats/dbload/lib/monitor_mark_side_ingest.py",
  "hpcperfstats/dbload/lib/ingest_coverage.py",
  "hpcperfstats/dbload/lib/host_data_jstamp_delta_repair.py",
  "hpcperfstats/analysis/metrics/lib/columnar/jobframe.py",
  "hpcperfstats/analysis/metrics/lib/sentinel_*.py",
  "hpcperfstats/analysis/metrics/lib/metrics.py",
  "hpcperfstats/site/lib/machine/admin_monitor_telemetry_health.py",
  "hpcperfstats/tests/test_host_data_value_reader_sentinel_gate.py",
  "hpcperfstats/tests/test_sentinel_parse_delta.py",
)
_API = "hpcperfstats/site/lib/machine/api.py"
_DOCKERIGNORE_TEST = "hpcperfstats/tests/test_dockerignore_test_artifacts.py"
_DEPLOY_DOCS = "docs/DEPLOY*.md"
TABLE_ONLY_TRIGGERS: dict[str, tuple[str, ...]] = {
  "codon-python-parity-contract.mdc": _SENTINEL_PATHS,
  "api-breaking-change-contract.mdc": (_API,),
  "openapi-spa-wire-validation-contract.mdc": (_API,),
  "no-cdn-in-production.mdc": (
    "hpcperfstats/analysis/metrics/tests/test_bokeh*.py",
  ),
  "python-image-interpreter-contract.mdc": (_DOCKERIGNORE_TEST,),
  "frontend-prod-test-build-boundary.mdc": (_DOCKERIGNORE_TEST,),
  "dockerignore-test-artifacts-sync.mdc": (
    "hpcperfstats/tests/test_dockerfile_jemalloc_cpython.py",
    "hpcperfstats/tests/test_dockerfile_python_deps_cache.py",
    "hpcperfstats/tests/test_dockerfile_mkl_source_stack.py",
  ),
  "no-production-env-for-ini-config.mdc": ("docker-compose.yaml.example",),
  "immutable-image-ini-policy.mdc": (
    "docker-compose.yaml.example",
    _DEPLOY_DOCS,
  ),
  "docker-compose-settings-example-sync.mdc": (
    "services-conf/resolve_proxy_ssl_certs_dir.py",
  ),
  "docs-current-state-only.mdc": (
    "monitor/docs/{how-to,explanation,reference}/**",
  ),
  "deploy-ini-with-code-no-phase-zero.mdc": (_DEPLOY_DOCS,),
  "hpcperfstats-ini-format.mdc": (_DEPLOY_DOCS,),
}
RULE_DIR_TARGET = ".claude/rules/"
MIGRATION_MAP = "docs/history/cursor-rule-migration-map.tsv"
_spec = importlib.util.spec_from_file_location(
  "semantic_reduce", Path(__file__).resolve().parent / "semantic_reduce.py"
)
semantic_reduce = sys.modules.setdefault(
  "semantic_reduce", importlib.util.module_from_spec(_spec)
)
if not hasattr(semantic_reduce, "reduce"):
  _spec.loader.exec_module(semantic_reduce)


@dataclass
class Source:
  """One parsed ``.mdc`` rule file.

  Attributes:
    name (str): File stem (``agent-discipline-core``).
    tree (str): ``container`` or ``monitor``.
    rel_path (str): Checkout-relative source path.
    title (str): H1 text, or a title made from the name.
    description (str): Frontmatter description (one line).
    description_derived (bool): True when the file had no description and
      it was taken from the first body paragraph.
    globs (list[str]): Raw frontmatter globs.
    always_on (bool): ``alwaysApply: true``.
    body (str): Body after the frontmatter with the H1 line removed.
  """

  name: str
  tree: str
  rel_path: str
  title: str
  description: str
  description_derived: bool
  globs: list[str]
  always_on: bool
  body: str


@dataclass
class Converted:
  """Conversion result for one rule.

  Attributes:
    source (Source): The parsed rule.
    kind (str): ``rule`` or ``skill``.
    dest (str): Path relative to the staged ``.claude`` dir.
    paths (list[str]): Sorted Claude globs (empty for always-on / skills).
    raw_patterns (list[str]): Sorted plain union of the ``.mdc`` globs and
      router patterns (``HPCPerfStats/`` stripped).
    imports (list[str]): ``@`` import targets relative to ``dest``.
    tags (list[str]): Sorted change tags (``widened``, ``relocated``, ...).
    notes (list[str]): Review notes per transformed pattern.
  """

  source: Source
  kind: str
  dest: str
  paths: list[str] = field(default_factory=list)
  raw_patterns: list[str] = field(default_factory=list)
  imports: list[str] = field(default_factory=list)
  tags: list[str] = field(default_factory=list)
  notes: list[str] = field(default_factory=list)


def split_globs(raw: str) -> list[str]:
  """Split a Cursor comma glob list, keeping commas inside ``{a,b}``.

  Args:
    raw (str): Comma-separated globs as written in ``globs:``.

  Returns:
    list[str]: Stripped, unquoted, non-empty globs in source order.

  Examples:
    >>> split_globs("a/*.py, src/{x,y}.c,")
    ['a/*.py', 'src/{x,y}.c']
  """
  out: list[str] = []
  depth = 0
  cur = ""
  for ch in raw:
    if ch == "{":
      depth += 1
    elif ch == "}":
      depth -= 1
    if ch == "," and depth == 0:
      out.append(cur)
      cur = ""
    else:
      cur += ch
  out.append(cur)
  cleaned = (g.strip().strip("\"'") for g in out)
  return [g for g in cleaned if g]


def parse_mdc(text: str) -> tuple[dict[str, str], list[str], str]:
  """Parse the loose ``.mdc`` frontmatter (not strict YAML).

  Handles ``key: value`` lines, YAML list values (``- item`` lines) and a
  closing ``---`` with trailing spaces. Files without frontmatter return
  empty values and the whole text as body.

  Args:
    text (str): Full ``.mdc`` file text.

  Returns:
    tuple[dict[str, str], list[str], str]: Scalar keys, the globs list and
    the body text after the frontmatter.

  Examples:
    >>> parse_mdc("---\\nglobs: **/m/*.py\\n---\\nB\\n")
    ({'globs': '**/m/*.py'}, ['**/m/*.py'], 'B\\n')
  """
  lines = text.splitlines(keepends=True)
  if not lines or lines[0].strip() != "---":
    return {}, [], text
  scalars: dict[str, str] = {}
  globs: list[str] = []
  key = ""
  end = len(lines)
  for i, line in enumerate(lines[1:], start=1):
    if line.strip() == "---":
      end = i
      break
    m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line.rstrip("\n"))
    if m:
      key = m.group(1)
      scalars[key] = m.group(2).strip().strip("\"'")
      if key == "globs":
        globs.extend(split_globs(scalars[key]))
      continue
    item = re.match(r"^\s+-\s+(.*)$", line.rstrip("\n"))
    if item and key == "globs":
      globs.extend(split_globs(item.group(1)))
  return scalars, globs, "".join(lines[end + 1 :])


def split_title(body: str, name: str) -> tuple[str, str]:
  """Return the first H1 outside code fences and the body without it.

  Args:
    body (str): Rule body text.
    name (str): Rule name, used for the title when there is no H1.

  Returns:
    tuple[str, str]: ``(title, body)``; leading blank lines are dropped,
    and so is one blank line after the removed H1.

  Examples:
    >>> split_title("\\n# My Rule\\n\\nText\\n", "my-rule")
    ('My Rule', 'Text\\n')
    >>> split_title("Text\\n", "react-js-rule")
    ('React Js Rule', 'Text\\n')
  """
  lines = body.splitlines(keepends=True)
  fence = False
  for i, line in enumerate(lines):
    if re.match(r"^\s*(```|~~~)", line):
      fence = not fence
      continue
    if not fence and re.match(r"^# \S", line):
      rest = lines[:i] + lines[i + 1 :]
      if i < len(rest) and not rest[i].strip():
        del rest[i]
      return line[2:].strip(), "".join(rest).lstrip("\n")
  return name.replace("-", " ").title(), body.lstrip("\n")


def first_paragraph(body: str) -> str:
  """Return the first prose paragraph of a body as one line.

  Args:
    body (str): Rule body without its H1.

  Returns:
    str: Whitespace-collapsed first paragraph, or ``""``.

  Examples:
    >>> first_paragraph("When X\\nthen Y.\\n\\n## Next\\n")
    'When X then Y.'
  """
  para: list[str] = []
  for line in body.splitlines():
    if not line.strip() or line.startswith("#"):
      if para:
        break
      continue
    para.append(line.strip())
  return " ".join(" ".join(para).split())


def backtick_at_tokens(text: str) -> str:
  """Wrap bare ``@token`` words in prose in backticks.

  Claude Code treats ``@path`` in memory files as an import; code spans
  and fenced blocks are not evaluated, so only prose tokens are wrapped.
  E-mail style ``a@b`` is left alone.

  Args:
    text (str): Markdown text.

  Returns:
    str: Text with every bare prose ``@token`` inside backticks.

  Examples:
    >>> backtick_at_tokens("Pin @bokeh/bokehjs, not `@x`.")
    'Pin `@bokeh/bokehjs`, not `@x`.'
  """
  out: list[str] = []
  fence = False
  for line in text.splitlines(keepends=True):
    if re.match(r"^\s*(```|~~~)", line):
      fence = not fence
    if fence or line.lstrip().startswith(("```", "~~~")):
      out.append(line)
      continue
    parts = re.split(r"(`+[^`]*?`+)", line)
    for i in range(0, len(parts), 2):
      parts[i] = re.sub(
        r"(?<![\w`@])@[^\s`]*[^\s`.,;:!?)\]]",
        lambda m: f"`{m.group(0)}`",
        parts[i],
      )
    out.append("".join(parts))
  return "".join(out)


def strip_prefix(glob: str) -> str:
  """Drop the workspace-relative ``HPCPerfStats/`` prefix of a glob.

  Args:
    glob (str): Router or ``.mdc`` glob.

  Returns:
    str: Checkout-relative glob.

  Examples:
    >>> strip_prefix("HPCPerfStats/monitor/src/**")
    'monitor/src/**'
  """
  return glob.removeprefix("HPCPerfStats/")


def relocate(value: str, tree: str) -> str:
  """Apply the Cursor-to-Claude relocation map to a path or glob.

  A leading ``**/`` is dropped when the rest names a relocated tree (the
  new location is anchored at the checkout root). ``.mdc`` becomes
  ``.md`` inside the rule tree, and ``test_cursor_hooks.py`` becomes
  ``test_claude_hooks.py``.

  Args:
    value (str): Checkout-relative path or glob.
    tree (str): ``container`` or ``monitor`` (``.cursor/rules`` maps to the
      tree's own rule dir).

  Returns:
    str: Relocated path or glob (unchanged when nothing applies).

  Examples:
    >>> relocate(".cursor/plans/*", "container")
    '.plans/*'
    >>> relocate("**/hpcperfstats/cursor-rules/no-cdn*.mdc", "container")
    '.claude/rules/no-cdn*.md'
    >>> relocate(".cursor/rules/x.mdc", "monitor")
    '.claude/rules/monitor/x.md'
  """
  rest = value
  while rest.startswith("**/"):
    rest = rest[3:]
  out = value
  for rel_tree, old, new in RELOCATIONS:
    if rel_tree in ("*", tree) and (rest + "/").startswith(old):
      out = new + rest[len(old) :]
      break
  if out.startswith(RULE_DIR_TARGET) and out.endswith(".mdc"):
    out = out[: -len(".mdc")] + ".md"
  return out.replace("test_cursor_hooks.py", "test_claude_hooks.py")


def widen_fnmatch(pattern: str, basename: bool = True) -> list[str]:
  """Cover an ``fnmatch`` router pattern with Claude (gitignore) globs.

  Under ``fnmatch`` every ``*`` run also crosses ``/``, and a pattern with
  no ``/`` also matches the basename. Each star becomes ``**`` (a whole
  segment), ``**/*`` (segment start), or the pair ``*`` / ``*/**`` (end)
  or ``*`` / ``*/**/*`` (middle), so the union matches every path the old
  matcher did.

  Args:
    pattern (str): Checkout-relative ``fnmatch`` pattern.
    basename (bool): Apply the basename fallback to a pattern with no
      ``/`` (False when the source pattern was ``HPCPerfStats/<name>``,
      which had a ``/`` and so no fallback).

  Returns:
    list[str]: Sorted, deduplicated Claude globs.

  Examples:
    >>> widen_fnmatch("README.md", basename=False)
    ['README.md']
    >>> widen_fnmatch("hpcperfstats/*.py")
    ['hpcperfstats/**/*.py']
    >>> widen_fnmatch("listend.py")
    ['**/listend.py']
    >>> widen_fnmatch("docs/plans/*")
    ['docs/plans/**']
    >>> widen_fnmatch("src/stats*")
    ['src/stats*', 'src/stats*/**']
  """
  chunks = re.split(r"\*+", pattern)
  last = len(chunks) - 1
  choices: list[list[str]] = []
  for i in range(last):
    before, after = chunks[i], chunks[i + 1]
    seg_start = before.endswith("/") or (i == 0 and before == "")
    seg_end = after.startswith("/") or (i + 1 == last and after == "")
    if seg_start and seg_end:
      choices.append(["**"])
    elif seg_start:
      choices.append(["**/*"])
    elif seg_end:
      choices.append(["*", "*/**"])
    else:
      choices.append(["*", "*/**/*"])
  out: set[str] = set()
  for combo in itertools.product(*choices):
    parts = [chunks[0]]
    for star, chunk in zip(combo, chunks[1:], strict=True):
      parts += [star, chunk]
    out.add("".join(parts))
  if basename and "/" not in pattern and pattern.strip("*"):
    out.add("**/" + re.sub(r"\*+", "*", pattern))
  return sorted(g for g in out if "/" in g or "**/" + g not in out)


def mdc_glob_to_claude(glob: str, anchored: bool = False) -> list[str]:
  """Turn one ``.mdc`` glob (prefix-stripped, relocated) into Claude globs.

  Cursor globs already use glob semantics; a bare glob with no ``/``
  matched by basename, so it gets a ``**/`` prefix.

  Args:
    glob (str): Checkout-relative Cursor glob.
    anchored (bool): The source glob was ``HPCPerfStats/<name>`` (a
      checkout-root file, never a basename).

  Returns:
    list[str]: One Claude glob.

  Examples:
    >>> mdc_glob_to_claude("docker-compose*.yaml")
    ['**/docker-compose*.yaml']
    >>> mdc_glob_to_claude("README.md", anchored=True)
    ['README.md']
  """
  if anchored or "/" in glob or glob.startswith("**"):
    return [glob]
  return ["**/" + glob]


@functools.cache
def _glob_regex(pattern: str) -> re.Pattern[str]:
  """Compile a Claude glob to an anchored regex (cached).

  Args:
    pattern (str): Checkout-relative Claude glob.

  Returns:
    re.Pattern[str]: Regex for ``fullmatch`` against a relative path.

  Examples:
    >>> bool(_glob_regex("a/**/*.py").fullmatch("a/b/c.py"))
    True
  """
  out = ""
  i = 0
  while i < len(pattern):
    if pattern.startswith("**/", i) and (i == 0 or pattern[i - 1] == "/"):
      out += "(?:.*/)?"
      i += 3
    elif pattern.startswith("**", i):
      out += ".*"
      i += 2
    elif pattern[i] == "*":
      out += "[^/]*"
      i += 1
    elif pattern[i] == "?":
      out += "[^/]"
      i += 1
    elif pattern[i] == "{" and "}" in pattern[i:]:
      j = pattern.index("}", i)
      alts = pattern[i + 1 : j].split(",")
      out += "(?:" + "|".join(re.escape(a) for a in alts) + ")"
      i = j + 1
    else:
      out += re.escape(pattern[i])
      i += 1
  return re.compile(out)


def glob_match(pattern: str, rel_path: str) -> bool:
  """Match a checkout-relative path with Claude (gitignore-like) globs.

  ``*`` and ``?`` stay inside one segment, ``**`` spans segments, ``{a,b}``
  alternates, and the pattern is anchored at the checkout root (a pattern
  with no ``/`` is root-only, stricter than gitignore).

  Args:
    pattern (str): Claude glob.
    rel_path (str): Checkout-relative path.

  Returns:
    bool: True when the path matches.

  Examples:
    >>> glob_match("hpcperfstats/*.py", "hpcperfstats/a/b.py")
    False
    >>> glob_match("**/README.md", "README.md")
    True
  """
  return bool(_glob_regex(pattern).fullmatch(rel_path))


def tracked_files(checkout: Path) -> list[str]:
  """List tracked files of the checkout (``git ls-files``).

  Files under ``scripts/dev/claude-tree/`` are left out: that is this
  converter's own staged output and must not feed back into the path sets
  it is built from.

  Args:
    checkout (Path): Git checkout root.

  Returns:
    list[str]: Sorted checkout-relative paths.

  Raises:
    subprocess.CalledProcessError: When ``git ls-files`` fails.

  Examples:
    >>> "pyproject.toml" in tracked_files(CHECKOUT)
    True
  """
  out = subprocess.run(
    ["git", "-C", str(checkout), "ls-files"],
    check=True,
    capture_output=True,
    text=True,
  ).stdout
  staged = "scripts/dev/claude-tree/"
  return sorted(p for p in out.splitlines() if p and not p.startswith(staged))


def top_dirs(files: list[str]) -> list[str]:
  """Top-level dirs a monitor-excluded container glob is listed under.

  Args:
    files (list[str]): Tracked checkout-relative paths.

  Returns:
    list[str]: Sorted tracked top-level dirs except ``monitor`` and the
    relocated hook tree, plus the untracked planning dirs.

  Examples:
    >>> top_dirs(["a/x", "monitor/y", "z"])
    ['.plans', '.unlazy', '.unlazy-retired', 'a']
  """
  dirs = {f.split("/", 1)[0] for f in files if "/" in f}
  return sorted((dirs - DROPPED_TOP_DIRS) | set(SYNTHETIC_TOP_DIRS))


def load_router(checkout: Path) -> dict[str, dict[str, list[str]]]:
  """Pool router patterns and docs by rule file name across both routers.

  The Cursor hook merged rule names from both router lists and resolved
  each name in the tree of the edited path, so a rule gets every pattern
  that names it in either list (the tree split happens in
  :func:`restrict`). The ``readme_install`` entry
  (``is_workspace_root_readme``) adds the exact path ``README.md`` and the
  pattern ``**/README.md``.

  Args:
    checkout (Path): Git checkout root (holds ``cursor-hooks/``).

  Returns:
    dict[str, dict[str, list[str]]]: Lower-case ``<name>.mdc`` ->
    ``{"patterns", "exact", "monitor_patterns", "docs"}`` lists;
    ``exact`` holds ``exact_paths`` (compared by equality, so never
    widened); ``monitor_patterns`` is the subset of patterns and exact
    paths from the monitor router (which may be monitor-relative).

  Examples:
    >>> idx = load_router(CHECKOUT)
    >>> "docs/reference/sync-timedb-state-machine.md" in idx[
    ...   "sync-timedb-state-machine-contract.mdc"
    ... ]["docs"]
    True
  """
  sys.path.insert(0, str(checkout / ROUTER_DIR))
  try:
    import hook_task_router as router
  finally:
    sys.path.pop(0)
  index: dict[str, dict[str, list[str]]] = {}
  lists = (
    (False, router.HPCPERFSTATS_ROUTER_ENTRIES),
    (True, router.MONITOR_ROUTER_ENTRIES),
  )
  for from_monitor, entries in lists:
    for entry in entries:
      pats = list(entry["patterns"])
      exact = list(entry.get("exact_paths") or [])
      if entry["id"] == "readme_install":
        exact.append("README.md")
        pats.append("**/README.md")
      for rule in entry["rules"]:
        slot = index.setdefault(
          rule.lower(),
          {"patterns": [], "exact": [], "monitor_patterns": [], "docs": []},
        )
        for key, values in (
          ("patterns", pats),
          ("exact", exact),
          ("monitor_patterns", pats + exact if from_monitor else []),
          ("docs", entry.get("docs") or []),
        ):
          slot[key] += [v for v in values if v not in slot[key]]
  for rule, globs in TABLE_ONLY_TRIGGERS.items():
    slot = index.setdefault(
      rule,
      {"patterns": [], "exact": [], "monitor_patterns": [], "docs": []},
    )
    for glob in globs:
      key = "patterns" if any(c in glob for c in "*?[{") else "exact"
      slot[key] += [] if glob in slot[key] else [glob]
  return index


def restrict(
  glob: str,
  tree: str,
  monitor_world: bool,
  files: list[str],
  dirs: list[str],
  keep_monitor: bool = False,
) -> tuple[list[str], str]:
  """Keep a Claude glob on its tree's side of the container/monitor split.

  Container: with ``keep_monitor`` (the monitor tree has no same-named
  rule, so the old dual-workspace hook fell back to the container copy for
  monitor paths) every glob stays as is. Otherwise globs under
  ``monitor/`` are dropped and a ``**/x`` glob that matches a tracked
  ``monitor/`` file is rewritten to explicit top-level dirs. Monitor: globs under ``monitor/`` (or the monitor rule dir) stay;
  ``**`` becomes ``monitor/**`` and ``**/x`` becomes ``monitor/**/x``; a
  monitor-relative glob (monitor router or monitor ``.mdc``) is rebased
  under ``monitor/`` when that matches a tracked file; anything else is
  dropped.

  Args:
    glob (str): Claude glob after relocation and widening.
    tree (str): ``container`` or ``monitor``.
    monitor_world (bool): The glob came from the monitor router or a
      monitor ``.mdc`` without an ``HPCPerfStats/`` prefix (it may be
      monitor-relative).
    files (list[str]): Tracked checkout-relative paths.
    dirs (list[str]): Top-level dirs for the container rewrite.
    keep_monitor (bool): Container rule with no monitor copy; its globs
      keep matching ``monitor/``.

  Returns:
    tuple[list[str], str]: Resulting globs and a change tag (``""`` when
    the glob is kept as is).

  Examples:
    >>> restrict("monitor/src/**", "container", False, [], [])
    ([], 'monitor-excluded')
    >>> restrict("monitor/docs/**", "container", False, [], [], True)
    (['monitor/docs/**'], '')
    >>> restrict("**/x.py", "container", False, ["monitor/x.py"], [], True)
    (['**/x.py'], '')
    >>> restrict("**/x.c", "monitor", True, [], [])
    (['monitor/**/x.c'], 'restricted-to-monitor')
  """
  if tree == CONTAINER:
    if keep_monitor:
      return [glob], ""
    if glob.startswith("monitor/"):
      return [], "monitor-excluded"
    if glob.startswith("**/") and any(
      glob_match(glob, f) for f in files if f.startswith("monitor/")
    ):
      tail = glob[3:]
      return [tail] + [f"{d}/**/{tail}" for d in dirs], "monitor-excluded"
    return [glob], ""
  if glob.startswith(MONITOR_PREFIXES):
    return [glob], ""
  if glob == "**" or glob.startswith("**/"):
    return ["monitor/" + glob], "restricted-to-monitor"
  rebased = "monitor/" + glob
  if monitor_world and any(glob_match(rebased, f) for f in files):
    return [rebased], "rebased-under-monitor"
  return [], "monitor-excluded"


def read_source(checkout: Path, rel_path: str, tree: str) -> Source:
  """Parse one ``.mdc`` file into a :class:`Source`.

  Args:
    checkout (Path): Git checkout root.
    rel_path (str): Checkout-relative ``.mdc`` path.
    tree (str): ``container`` or ``monitor``.

  Returns:
    Source: Parsed rule.

  Examples:
    >>> s = read_source(
    ...   CHECKOUT,
    ...   "hpcperfstats/cursor-rules/plan-completion-gate.mdc",
    ...   "container",
    ... )
    >>> s.always_on
    True
  """
  text = (checkout / rel_path).read_text(encoding="utf-8")
  scalars, globs, body = parse_mdc(text)
  name = Path(rel_path).stem
  title, body = split_title(body, name)
  desc = " ".join(scalars.get("description", "").split())
  derived = not desc
  return Source(
    name=name,
    tree=tree,
    rel_path=rel_path,
    title=title,
    description=(first_paragraph(body) or title) if derived else desc,
    description_derived=derived,
    globs=globs,
    always_on=scalars.get("alwaysApply", "").lower() == "true",
    body=body,
  )


def convert_paths(
  src: Source,
  slot: dict[str, list[str]],
  files: list[str],
  dirs: list[str],
  keep_monitor: bool = False,
) -> tuple[list[str], list[str], list[str], list[str]]:
  """Compute a rule's Claude ``paths:`` from its globs and router patterns.

  Each pattern is prefix-stripped, relocated, widened (router patterns
  only; bare ``.mdc`` basenames get ``**/``; exact paths and
  ``HPCPerfStats/<name>`` stay anchored) and restricted to its tree.

  Args:
    src (Source): Parsed rule.
    slot (dict[str, list[str]]): The rule's :func:`load_router` entry
      (empty dict when unrouted).
    files (list[str]): Tracked checkout-relative paths.
    dirs (list[str]): Top-level dirs for the container rewrite.
    keep_monitor (bool): Passed to :func:`restrict`.

  Returns:
    tuple[list[str], list[str], list[str], list[str]]: Sorted paths, the
    sorted plain union of raw patterns, sorted change tags and per-pattern
    review notes.

  Examples:
    >>> src = Source(
    ...   "x",
    ...   "container",
    ...   "x.mdc",
    ...   "X",
    ...   "d",
    ...   False,
    ...   [".cursor/plans/**"],
    ...   False,
    ...   "",
    ... )
    >>> convert_paths(src, {}, [], [])[:3]
    (['.plans/**'], ['.cursor/plans/**'], ['relocated'])
  """
  items = [("mdc", g) for g in src.globs]
  items += [("router", p) for p in slot.get("patterns", [])]
  items += [("exact", p) for p in slot.get("exact", [])]
  mon_router = set(slot.get("monitor_patterns", []))
  paths: set[str] = set()
  tags: set[str] = set()
  notes: list[str] = []
  for origin, raw in items:
    stripped = strip_prefix(raw)
    moved = relocate(stripped, src.tree)
    ptags = {"relocated"} if moved != stripped else set()
    anchored = raw.startswith("HPCPerfStats/")
    if origin == "router":
      widened = widen_fnmatch(moved, basename=not anchored)
    elif origin == "exact":
      widened = [moved]
    else:
      widened = mdc_glob_to_claude(moved, anchored)
    if widened != [moved]:
      ptags.add("widened")
    world = (
      src.tree == MONITOR
      and not anchored
      and (origin == "mdc" or raw in mon_router)
    )
    out: list[str] = []
    for g in widened:
      kept, tag = restrict(g, src.tree, world, files, dirs, keep_monitor)
      out += kept
      ptags |= {tag} - {""}
    paths.update(out)
    if ptags:
      tags |= ptags
      shown = ", ".join(f"`{g}`" for g in sorted(set(out))) or "(dropped)"
      notes.append(f"{origin} `{raw}` -> {shown} [{', '.join(sorted(ptags))}]")
  raw_union = sorted({strip_prefix(g) for _, g in items})
  return sorted(paths), raw_union, sorted(tags), notes


def import_lines(docs: list[str], dest: str) -> list[str]:
  """Build ``@`` import lines relative to the staged rule's final location.

  Args:
    docs (list[str]): Checkout-relative doc paths.
    dest (str): Rule path relative to ``.claude/`` (``rules/x.md``).

  Returns:
    list[str]: Sorted ``@../../docs/...`` style import lines.

  Examples:
    >>> import_lines(["docs/a.md"], "rules/monitor/x.md")
    ['@../../../docs/a.md']
  """
  return sorted("@" + "../" * (dest.count("/") + 1) + d for d in docs)


def render(conv: Converted, reduced: bool = True) -> str:
  """Render a converted rule or skill file.

  Args:
    conv (Converted): Conversion result.
    reduced (bool): Apply ``semantic_reduce.reduce`` (presentation-only
      token reduction) to the text; false gives the plain conversion.

  Returns:
    str: File text (frontmatter, ``# Title``, description paragraph, body,
    import lines).

  Examples:
    >>> s = Source(
    ...   "a-b",
    ...   "container",
    ...   "a-b.mdc",
    ...   "A B",
    ...   "Desc.",
    ...   False,
    ...   [],
    ...   False,
    ...   "Body\\n",
    ... )
    >>> render(Converted(s, "rule", "rules/a-b.md", paths=["x/**"]))
    '---\\npaths:\\n  - "x/**"\\n---\\n# A B\\n\\nDesc.\\n\\nBody\\n'
    >>> s.body = "**Body**\\n"
    >>> render(Converted(s, "skill", "skills/a-b/SKILL.md"))[-5:]
    'Body\\n'
  """
  src = conv.source
  head = ""
  if conv.kind == "skill":
    desc = json.dumps(src.description, ensure_ascii=False)
    head = (
      f"---\nname: {Path(conv.dest).parent.name}\ndescription: {desc}\n---\n"
    )
  elif conv.paths:
    items = "".join(f"  - {json.dumps(p)}\n" for p in conv.paths)
    head = f"---\npaths:\n{items}---\n"
  parts = [f"# {src.title}\n"]
  if not src.description_derived:
    parts.append(backtick_at_tokens(src.description) + "\n")
  body = backtick_at_tokens(src.body).rstrip("\n")
  if body:
    parts.append(body + "\n")
  if conv.imports:
    parts.append("".join(f"{line}\n" for line in conv.imports))
  text = head + "\n".join(parts)
  return semantic_reduce.reduce(text) if reduced else text


def convert(checkout: Path, files: list[str] | None = None) -> list[Converted]:
  """Convert every rule of both trees (no file writes).

  Always-on container rules get no ``paths:``; monitor always-on rules get
  ``monitor/**`` plus their (monitor-side) router patterns. A rule with no
  globs and no router entry becomes a skill. A rule whose patterns all
  fall on the other side of the container/monitor split gets a fallback
  scope (``monitor/**`` or :data:`PRODUCT_FALLBACK`), tagged
  ``fallback-scope`` for review.

  Args:
    checkout (Path): Git checkout root.
    files (list[str] | None): Tracked paths; ``None`` runs ``git ls-files``.

  Returns:
    list[Converted]: One result per ``.mdc``, container tree first, each
    tree sorted by file name.

  Raises:
    ValueError: When a skill description is over
      :data:`SKILL_DESC_LIMIT` or two results share a destination.

  Examples:
    >>> len(convert(CHECKOUT)) > 180
    True
  """
  files = tracked_files(checkout) if files is None else files
  dirs = top_dirs(files)
  router = load_router(checkout)
  container_skills: set[str] = set()
  results: list[Converted] = []
  for tree, base in ((CONTAINER, CONTAINER_SRC), (MONITOR, MONITOR_SRC)):
    for mdc in sorted((checkout / base).glob("*.mdc")):
      src = read_source(checkout, f"{base}/{mdc.name}", tree)
      sub = "rules/monitor/" if tree == MONITOR else "rules/"
      slot = router.get(mdc.name.lower(), {})
      conv = Converted(src, "rule", f"{sub}{src.name}.md")
      if src.always_on and tree == CONTAINER:
        conv.tags = ["always-on"]
      elif src.always_on:
        paths, raw, tags, notes = convert_paths(src, slot, files, dirs)
        conv.paths, conv.raw_patterns = sorted({MONITOR_SCOPE, *paths}), raw
        conv.tags = sorted({*tags, "monitor-always-on"})
        conv.notes = notes
      elif not src.globs and not (slot.get("patterns") or slot.get("exact")):
        skill = src.name
        if tree == MONITOR and skill in container_skills:
          skill = SKILL_COLLISION_PREFIX + skill
        container_skills |= {skill} if tree == CONTAINER else set()
        if len(src.description) > SKILL_DESC_LIMIT:
          raise ValueError(f"{src.rel_path}: description over limit")
        conv = Converted(src, "skill", f"skills/{skill}/SKILL.md")
        conv.tags = ["skill"]
      else:
        keep = not (checkout / MONITOR_SRC / mdc.name).is_file()
        paths, raw, tags, notes = convert_paths(src, slot, files, dirs, keep)
        if not paths:
          paths = [MONITOR_SCOPE] if tree == MONITOR else [*PRODUCT_FALLBACK]
          tags = sorted({*tags, "fallback-scope"})
        conv.paths, conv.raw_patterns = paths, raw
        conv.tags, conv.notes = tags, notes
      conv.imports = import_lines(slot.get("docs", []), conv.dest)
      results.append(conv)
  dests = [r.dest for r in results]
  if len(set(dests)) != len(dests):
    raise ValueError("duplicate destinations")
  return results


def write_tree(
  results: list[Converted],
  out: Path,
  skip: frozenset[str] = frozenset(),
  reduced: bool = True,
) -> None:
  """Write rule and skill files, removing stale converter output first.

  Removes every ``rules/**/*.md`` except ``README.md`` and each skill dir
  this run writes, so reruns are exact. Paths in ``skip`` (relative to
  ``out``) are neither removed nor written, so triaged files survive.

  Args:
    results (list[Converted]): Output of :func:`convert`.
    out (Path): Staged ``.claude`` directory (``dot-claude``).
    skip (frozenset[str]): Output paths to leave untouched
      (:func:`triaged_outputs`).
    reduced (bool): Write reduced text (see :func:`render`).

  Returns:
    None

  Examples:
    >>> import tempfile
    >>> d = Path(tempfile.mkdtemp())
    >>> write_tree(convert(CHECKOUT), d)
    >>> (d / "rules" / "plan-completion-gate.md").is_file()
    True
  """
  rules = out / "rules"
  if rules.is_dir():
    for f in rules.rglob("*.md"):
      if f.name != "README.md" and str(f.relative_to(out)) not in skip:
        f.unlink()
  for conv in results:
    if conv.dest in skip:
      continue
    path = out / conv.dest
    if conv.kind == "skill" and path.parent.is_dir():
      shutil.rmtree(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(conv, reduced), encoding="utf-8")


def triaged_outputs(checkout: Path) -> frozenset[str]:
  """Staged files whose source has a reviewed destination in the clause map.

  Triage rewrites (or merges away) those files on purpose, so only the
  untriaged rest must still equal a fresh conversion. Triage may also
  create a file with no converter source of its own (a ``dest_ref``).

  Args:
    checkout (Path): Git checkout root.

  Returns:
    frozenset[str]: Paths relative to the staged ``.claude`` dir.

  Examples:
    >>> import tempfile
    >>> root = Path(tempfile.mkdtemp())
    >>> (root / MIGRATION_MAP).parent.mkdir(parents=True)
    >>> _ = (root / MIGRATION_MAP).write_text(
    ...   "source\\tdestination\\tdest_ref\\n"
    ...   f"{CONTAINER_SRC}/x.mdc\\trule\\t.claude/rules/y.md\\n"
    ... )
    >>> sorted(triaged_outputs(root))
    ['rules/x.md', 'rules/y.md', 'skills/x/SKILL.md']
  """
  with (checkout / MIGRATION_MAP).open(newline="", encoding="utf-8") as fh:
    rows = list(csv.DictReader(fh, delimiter="\t"))
  sources = {r["source"] for r in rows if r["destination"] != "pending"}
  out = {
    r["dest_ref"].split("#", 1)[0].removeprefix(".claude/")
    for r in rows
    if r["destination"] in {"rule", "skill"}
    and r["dest_ref"].startswith(".claude/")
  }
  for src in sources:
    stem = src.rsplit("/", 1)[-1].removesuffix(".mdc")
    if src.startswith(f"{CONTAINER_SRC}/"):
      out |= {f"rules/{stem}.md", f"skills/{stem}/SKILL.md"}
    elif src.startswith(f"{MONITOR_SRC}/"):
      out |= {
        f"rules/monitor/{stem}.md",
        f"skills/{SKILL_COLLISION_PREFIX}{stem}/SKILL.md",
      }
  return frozenset(out)


def changed(results: list[Converted]) -> list[Converted]:
  """Rules whose Claude path set differs from the plain pattern union.

  Args:
    results (list[Converted]): Output of :func:`convert`.

  Returns:
    list[Converted]: Path rules with a non-empty raw union that differs
    from their final ``paths``.

  Examples:
    >>> changed([])
    []
  """
  return [
    r
    for r in results
    if r.kind == "rule" and r.raw_patterns and r.paths != r.raw_patterns
  ]


def report(results: list[Converted]) -> str:
  """Build the Markdown review report.

  Args:
    results (list[Converted]): Output of :func:`convert`.

  Returns:
    str: Report text (counts, always-on and skill lists, fallback scopes,
    and old -> new patterns per rule whose path set changed).

  Examples:
    >>> report([]).splitlines()[0]
    '# Cursor rule converter report'
  """
  rules = [r for r in results if r.kind == "rule"]
  skills = [r for r in results if r.kind == "skill"]
  n_mon = sum(r.source.tree == MONITOR for r in rules)
  diff = changed(results)
  by_tag = {
    t: [r for r in diff if t in r.tags]
    for t in (
      "widened",
      "relocated",
      "monitor-excluded",
      "restricted-to-monitor",
      "rebased-under-monitor",
    )
  }
  lines = [
    "# Cursor rule converter report",
    "",
    "Generated by `scripts/dev/convert_cursor_rules.py` (review before",
    "commit 4). Paths are checkout-relative Claude globs. Router patterns",
    "are pooled by rule name across both routers, as the Cursor hook",
    "resolved them, then split: container rules never load on `monitor/`,",
    "monitor rules only load under `monitor/` (and `.claude/rules/monitor/`).",
    "",
    "## Counts",
    "",
    f"- sources: {len(results)}",
    f"- path rules: {len(rules)} (container {len(rules) - n_mon}, "
    f"monitor {n_mon})",
    f"- skills: {len(skills)}",
    f"- rules whose path set differs from the plain union: {len(diff)}",
  ]
  lines += [f"- rules tagged {t}: {len(v)}" for t, v in by_tag.items()]
  lines += ["", "## Always-on (container: no frontmatter)", ""]
  lines += [f"- `{r.dest}`" for r in rules if "always-on" in r.tags]
  lines += ["", "## Monitor always-on (`monitor/**` + router patterns)", ""]
  for r in rules:
    if "monitor-always-on" in r.tags:
      note = ""
      if r.source.name == "out-of-monitor-hpcperfstats-rules":
        note = ": folds into workspace-guardrails (D13), pending triage"
      lines.append(f"- `{r.dest}`{note}")
  lines += ["", "## Skills (no globs, no router entry, not always-on)", ""]
  lines += [f"- `{r.dest}` <- `{r.source.rel_path}`" for r in skills]
  lines += ["", "## Descriptions taken from the first body paragraph", ""]
  lines += [
    f"- `{r.source.rel_path}`" for r in results if r.source.description_derived
  ]
  lines += [
    "",
    "## Fallback scopes (pending triage)",
    "",
    "Every glob and router pattern of these rules fell on the other side of",
    "the container/monitor split. Monitor rules get `monitor/**`; a",
    "container rule gets the old hook's bug-rule `PRODUCT_PREFIXES`.",
    "",
  ]
  lines += [
    f"- `{r.dest}` -> {', '.join(f'`{p}`' for p in r.paths)}"
    for r in rules
    if "fallback-scope" in r.tags
  ]
  lines += ["", "## Changed path sets", ""]
  for r in diff:
    lines += [
      f"### `{r.dest}` [{', '.join(r.tags)}]",
      "",
      "Old: " + ", ".join(f"`{p}`" for p in r.raw_patterns),
      "",
      "New: " + ", ".join(f"`{p}`" for p in r.paths),
      "",
      *[f"- {n}" for n in r.notes],
      "",
    ]
  return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
  """Run the converter: write the staged tree and the report.

  Args:
    argv (list[str] | None): CLI arguments (``--out``, ``--report``,
      ``--skip-triaged`` to leave :func:`triaged_outputs` untouched);
      ``None`` reads ``sys.argv``.

  Returns:
    int: Process exit code (0 on success).

  Examples:
    >>> # ../.venv/bin/python3 scripts/dev/convert_cursor_rules.py
    >>> import tempfile
    >>> d = Path(tempfile.mkdtemp())
    >>> main(
    ...   ["--out", str(d), "--report", str(d / "r.md")]
    ... )  # doctest: +ELLIPSIS
    converted ...
    0
  """
  ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
  ap.add_argument("--report", type=Path, default=DEFAULT_REPORT)
  ap.add_argument("--skip-triaged", action="store_true")
  args = ap.parse_args(argv)
  results = convert(CHECKOUT)
  skip = triaged_outputs(CHECKOUT) if args.skip_triaged else frozenset()
  write_tree(results, args.out, skip)
  args.report.parent.mkdir(parents=True, exist_ok=True)
  args.report.write_text(report(results), encoding="utf-8")
  diff = changed(results)
  skills = sum(r.kind == "skill" for r in results)
  print(
    f"converted {len(results)} rules ({skills} skills); "
    f"{len(diff)} path sets changed; report: {args.report}"
  )
  return 0


if __name__ == "__main__":
  raise SystemExit(main())

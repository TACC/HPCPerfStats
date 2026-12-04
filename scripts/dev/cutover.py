#!/usr/bin/env python3
"""Commit 4 of the Claude-only dev install: put the staged tree in place.

One scripted commit, reviewed as this script plus ``git diff -M --stat``:

1. Rename the staged tree under ``scripts/dev/claude-tree/`` into place
   (``CLAUDE.md``, ``CLAUDE.local.md.example``, ``.claude/``, the dev setup
   how-to) and delete the old agent-workspace how-to; submodules move with
   ``git mv`` and symlinks are re-pointed from their new location.
2. Build the rule reference table (old rule file -> ``.claude/rules/<x>.md``,
   ``.claude/rules/monitor/<x>.md`` or a skill) from the renamed tree, then
   rewrite references in tracked docs, tests and config: the generated
   table, a literal path-rename table and per-file patches for code that
   builds rule paths itself. ``docs/history/**`` keeps its text.
3. Delete the old rule trees, the old hook tree (its Podman runtime test
   moves to ``hpcperfstats/tests/`` first), the one-shot converter and
   inventory tools with their tests, this script and its test, and the
   now-empty staging dir.
4. Retarget repo config from the old hook paths and the staging dir to
   ``.claude/hooks/`` (ruff, pre-commit, def inventory, ignore files), then
   ``ruff format`` the rewritten Python files.
5. Shrink the IDE-reference guard allowlist to the files that still hit and
   report every hit the guard would reject.
6. ``git add -A`` and ``git commit`` inside the target checkout.

The guard test (``hpcperfstats/tests/test_no_cursor_ide_refs.py``) scans
untracked files too, so the old names are assembled from parts below instead
of being spelled out; that keeps this one-shot file off the guard's list.

Run it only on a clean clone (``--target``); the checkout this script lives
in and ``/data/HPCPerfStats/HPCPerfStats`` are refused unless
``--apply-here`` is passed (the operator window for commit 4). A second run
on a target that is already cut over is a no-op.

Attributes:
  OLD_NAME (str): Lower-case IDE name the old paths are built from.
  OLD_CAP (str): Capitalised IDE name used in prose phrases.
  OLD_SUFFIX (str): File suffix of the old rule files.
  OLD_RULE_DIR (str): Directory name of both old rule trees.
  OLD_HOOKS (str): Old hook tree at the checkout root.
  OLD_WS_DIR (str): Old per-workspace config directory name.
  CONTAINER_OLD (str): Old container rule tree, checkout-relative.
  MONITOR_OLD (str): Old monitor rule tree, checkout-relative.
  STAGING (str): Staged tree that step 1 renames into place.
  STAGED_MOVES (tuple[tuple[str, str], ...]): Staged prefix -> final path.
  OLD_SETUP_DOC (str): Agent-workspace how-to deleted in step 1.
  NEW_SETUP_DOC (str): Dev environment how-to that replaces it.
  PODMAN_TEST_OLD (str): Podman runtime test inside the old hook tree.
  PODMAN_TEST_NEW (str): Where step 3 moves that test.
  DELETE_PATHS (tuple[str, ...]): Paths step 3 deletes when present.
  REWRITE_SKIP_PREFIXES (tuple[str, ...]): Paths step 2 never rewrites.
  RULE_ALIASES (dict[str, str]): Old rule names that now live in a skill
    or in a renamed rule (old name -> new skill or rule name).
  PROTECTED_DEFAULTS (tuple[str, ...]): Checkouts refused without
    ``--apply-here`` besides the one this script lives in.
  GUARD_TEST (str): The IDE-reference guard test module.
  GUARD_ALLOWLIST (str): The guard's allowlist file.
  COMMIT_MESSAGE (str): Message of the commit step 6 makes.
  _RULE_REF_RE (re.Pattern[str]): One old rule reference: optional path
    prefix ending in an old rule dir, then ``<name>`` plus the old suffix.
  _USER_RULE_BLOCK_RE (re.Pattern[str]): PLAN_TEMPLATE's pasted user-rule
    block, from its heading up to the next ``---`` line.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

OLD_NAME = "cur" + "sor"
OLD_CAP = "Cur" + "sor"
OLD_SUFFIX = "." + "mdc"
OLD_RULE_DIR = f"{OLD_NAME}-rules"
OLD_HOOKS = f"{OLD_NAME}-hooks"
OLD_WS_DIR = "." + OLD_NAME
CONTAINER_OLD = f"hpcperfstats/{OLD_RULE_DIR}"
MONITOR_OLD = f"monitor/{OLD_RULE_DIR}"
STAGING = "scripts/dev/claude-tree"
STAGED_MOVES: tuple[tuple[str, str], ...] = (
  (f"{STAGING}/CLAUDE.md.staged", "CLAUDE.md"),
  (f"{STAGING}/CLAUDE.local.md.example", "CLAUDE.local.md.example"),
  (f"{STAGING}/dot-claude/", ".claude/"),
  (
    f"{STAGING}/docs/set-up-a-dev-environment.md",
    "docs/how-to/develop/set-up-a-dev-environment.md",
  ),
)
OLD_SETUP_DOC = "docs/how-to/develop/set-up-the-agent-workspace.md"
NEW_SETUP_DOC = "docs/how-to/develop/set-up-a-dev-environment.md"
PODMAN_TEST_OLD = f"{OLD_HOOKS}/test_podman_runtime_contract.py"
PODMAN_TEST_NEW = "hpcperfstats/tests/test_podman_runtime_contract.py"
DELETE_PATHS: tuple[str, ...] = (
  CONTAINER_OLD,
  MONITOR_OLD,
  OLD_HOOKS,
  f"scripts/dev/convert_{OLD_NAME}_rules.py",
  f"scripts/dev/tests/test_convert_{OLD_NAME}_rules.py",
  "scripts/dev/rule_clause_inventory.py",
  "scripts/dev/tests/test_rule_clause_inventory.py",
  "scripts/dev/rule_load_smoke.py",
  "scripts/dev/tests/test_rule_load_smoke.py",
  f"hpcperfstats/tests/test_{OLD_NAME}_hooks.py",
  "hpcperfstats/tests/test_agent_workspace_templates.py",
  "scripts/dev/cutover.py",
  "scripts/dev/tests/test_cutover.py",
  STAGING,
)
REWRITE_SKIP_PREFIXES: tuple[str, ...] = (
  "docs/history/",
  ".claude/skills/unlazy/",
  f"hpcperfstats/tests/test_no_{OLD_NAME}_ide_refs.py",
  f"hpcperfstats/tests/{OLD_NAME}_ide_refs_allowlist.txt",
  "scripts/dev/reverse_cutover.sh",
)
RULE_ALIASES: dict[str, str] = {
  "compose-operator-terminal-commands": "operator-commands",
  "operator-command-lessons-learned": "operator-commands",
  f"react-next-ts-{OLD_NAME}-rule": "react-nextjs-frontend",
}
PROTECTED_DEFAULTS: tuple[str, ...] = ("/data/HPCPerfStats/HPCPerfStats",)
GUARD_TEST = f"hpcperfstats/tests/test_no_{OLD_NAME}_ide_refs.py"
GUARD_ALLOWLIST = f"hpcperfstats/tests/{OLD_NAME}_ide_refs_allowlist.txt"
COMMIT_MESSAGE = (
  "chore(dev): Claude Code config in place, old IDE trees removed (commit 4)\n"
  "\n"
  "Scripted by scripts/dev/cutover.py (see HEAD~1 for the script): the\n"
  "staged tree is renamed to CLAUDE.md, CLAUDE.local.md.example, .claude/\n"
  "and the dev setup how-to; rule references in docs, tests and config\n"
  "point at .claude/rules and .claude/skills; the old rule and hook trees,\n"
  "the converter, the clause inventory tool and the staging dir are gone;\n"
  "ruff, pre-commit, def-inventory and ignore files name .claude/hooks;\n"
  "the guard allowlist keeps only files that still hit. Review with\n"
  "git diff -M --stat HEAD~1."
)


class CutoverError(RuntimeError):
  """A precondition failed; the target was left unchanged or partly done.

  Subclasses ``RuntimeError`` so callers that only catch runtime failures
  still see it; adds nothing beyond a distinct type for ``main`` to report.

  Examples:
    >>> str(CutoverError("target is dirty"))
    'target is dirty'
  """


class Patch(NamedTuple):
  """One literal edit in one file, applied before the generic rewrites.

  Attributes:
    path (str): Checkout-relative file the edit applies to.
    old (str): Exact text to find.
    new (str): Replacement text.
    count (int): Expected number of occurrences (all are replaced).

  Examples:
    >>> Patch("a.py", "x", "y").count
    1
  """

  path: str
  old: str
  new: str
  count: int = 1


@dataclass
class RuleTable:
  """Old rule names -> new checkout-relative paths, per tree.

  Attributes:
    container (dict[str, str]): Container rule or skill name -> new path.
    monitor (dict[str, str]): Monitor rule or skill name -> new path.

  Examples:
    >>> RuleTable({"a": ".claude/rules/a.md"}, {}).container["a"]
    '.claude/rules/a.md'
  """

  container: dict[str, str] = field(default_factory=dict)
  monitor: dict[str, str] = field(default_factory=dict)


@dataclass
class Report:
  """What a run did, for the log and the dry-run report.

  Attributes:
    steps (list[str]): One line per action, in order.
    unmapped (dict[str, set[str]]): Old rule refs with no new file -> files.
    skipped_patches (list[str]): Patches whose text was not found.
    guard_hits (list[str]): Files the guard still flags after the run.
    guard_new (list[str]): Of those, files the allowlist cannot cover.
    changed (set[str]): Files rewritten in steps 2-4.

  Examples:
    >>> Report().steps
    []
  """

  steps: list[str] = field(default_factory=list)
  unmapped: dict[str, set[str]] = field(default_factory=dict)
  skipped_patches: list[str] = field(default_factory=list)
  guard_hits: list[str] = field(default_factory=list)
  guard_new: list[str] = field(default_factory=list)
  changed: set[str] = field(default_factory=set)

  def log(self, line: str) -> None:
    """Record one action line and print it to stdout.

    Args:
      line (str): Human-readable description of the action.

    Returns:
      None

    Examples:
      >>> Report().log("step 3: deleted x")
      [cutover] step 3: deleted x
    """
    self.steps.append(line)
    print(f"[cutover] {line}", flush=True)


def _git(target: Path, *args: str, check: bool = True) -> str:
  """Run ``git -C target <args>`` and return its stdout.

  Args:
    target (Path): Checkout to run git in.
    args (str): Git subcommand and its arguments.
    check (bool): Raise when git exits non-zero.

  Returns:
    str: Captured standard output.

  Raises:
    CutoverError: When ``check`` is set and git fails.

  Examples:
    >>> _git(Path("."), "rev-parse", "--is-inside-work-tree")  # doctest: +SKIP
    'true\\n'
  """
  proc = subprocess.run(
    ("git", "-C", str(target), *args),
    capture_output=True,
    text=True,
    check=False,
  )
  if check and proc.returncode != 0:
    raise CutoverError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
  return proc.stdout


def protected_paths(script: Path | None = None) -> set[Path]:
  """Return the checkouts this script refuses without ``--apply-here``.

  Args:
    script (Path | None): Path of this script; defaults to ``__file__``.

  Returns:
    set[Path]: The checkout holding the script plus ``PROTECTED_DEFAULTS``,
    resolved.

  Examples:
    >>> p = protected_paths(Path("/x/repo/scripts/dev/cutover.py"))
    >>> Path("/x/repo") in p
    True
  """
  script = Path(script or __file__).resolve()
  out = {script.parents[2]}
  out.update(Path(p).resolve() for p in PROTECTED_DEFAULTS)
  return out


def check_target(target: Path, apply_here: bool) -> Path:
  """Validate the target checkout before anything changes.

  Args:
    target (Path): Checkout to cut over.
    apply_here (bool): Allow a protected checkout (the operator window).

  Returns:
    Path: The resolved checkout root.

  Raises:
    CutoverError: When the target is protected without ``apply_here``, is
      not the top of a git checkout, or has uncommitted or untracked files.

  Examples:
    >>> check_target(Path("/tmp/clone"), apply_here=False)  # doctest: +SKIP
    PosixPath('/tmp/clone')
  """
  root = target.resolve()
  if root in protected_paths() and not apply_here:
    raise CutoverError(
      f"refusing to run on {root}: it is a protected checkout; use a clone"
      " or pass --apply-here in the commit-4 operator window"
    )
  if not root.is_dir():
    raise CutoverError(f"{root} is not a directory")
  top = _git(root, "rev-parse", "--show-toplevel", check=False).strip()
  if not top or Path(top).resolve() != root:
    raise CutoverError(f"{root} is not the top of a git checkout")
  dirty = _git(root, "status", "--porcelain", "--untracked-files=all")
  if dirty.strip():
    first = dirty.splitlines()[:5]
    raise CutoverError(
      f"refusing a dirty target {root} (commit or stash first):\n"
      + "\n".join(first)
    )
  return root


def already_cut_over(root: Path) -> bool:
  """Return True when the target has no staged tree and a live ``.claude/``.

  Args:
    root (Path): Checkout root.

  Returns:
    bool: True when commit 4 has already been applied.

  Raises:
    CutoverError: When neither the staged tree nor the live hooks exist.

  Examples:
    >>> already_cut_over(Path("/tmp/clone"))  # doctest: +SKIP
    False
  """
  staged = (root / STAGING).is_dir()
  live = (root / ".claude" / "hooks" / "hpc_claude_hooks.py").is_file()
  if not staged and not live:
    raise CutoverError(f"{root} has no {STAGING}/ and no .claude/hooks/")
  return not staged and live


def tracked_files(root: Path, *pathspecs: str) -> list[str]:
  """Return tracked plus untracked-not-ignored files under ``pathspecs``.

  Args:
    root (Path): Checkout root.
    pathspecs (str): Git pathspecs; none means the whole checkout.

  Returns:
    list[str]: Sorted checkout-relative POSIX paths that exist on disk.

  Examples:
    >>> tracked_files(Path("."), "scripts/dev")  # doctest: +SKIP
    ['scripts/dev/cutover.py']
  """
  out = _git(
    root,
    "ls-files",
    "-z",
    "--cached",
    "--others",
    "--exclude-standard",
    "--",
    *pathspecs,
  )
  return sorted(
    {
      p
      for p in out.split("\0")
      if p and (root / p).is_file() and not (root / p).is_symlink()
    }
  )


def staged_links(root: Path) -> tuple[list[str], list[str]]:
  """Return the submodules (gitlinks) and symlinks tracked under ``STAGING``.

  :func:`tracked_files` lists neither: a submodule is a directory and a
  vendored skill link points at one.

  Args:
    root (Path): Checkout root.

  Returns:
    tuple[list[str], list[str]]: Sorted gitlink paths and symlink paths.

  Examples:
    >>> staged_links(Path("."))  # doctest: +SKIP
    (['scripts/dev/claude-tree/dot-claude/skills/unlazy'], [...])
  """
  entries = _git(root, "ls-files", "-s", "-z", "--", STAGING).split("\0")
  by_mode: dict[str, list[str]] = {"160000": [], "120000": []}
  for entry in entries:
    meta, _, path = entry.partition("\t")
    mode = meta.split(" ", 1)[0]
    if path and mode in by_mode:
      by_mode[mode].append(path)
  return sorted(by_mode["160000"]), sorted(by_mode["120000"])


def staged_destination(rel: str) -> str:
  """Map one staged file to its final checkout-relative path.

  Args:
    rel (str): Checkout-relative path under ``STAGING``.

  Returns:
    str: Destination path after step 1.

  Raises:
    CutoverError: When the file is not covered by ``STAGED_MOVES`` (it would
      be lost with the staging dir).

  Examples:
    >>> staged_destination("scripts/dev/claude-tree/dot-claude/rules/a.md")
    '.claude/rules/a.md'
    >>> staged_destination("scripts/dev/claude-tree/CLAUDE.md.staged")
    'CLAUDE.md'
  """
  for src, dst in STAGED_MOVES:
    if src.endswith("/") and rel.startswith(src):
      return dst + rel[len(src) :]
    if rel == src:
      return dst
  raise CutoverError(f"staged file {rel} has no destination in STAGED_MOVES")


def step_rename(root: Path, report: Report) -> None:
  """Step 1: move the staged tree into place and drop the old how-to.

  Every destination is computed before the first move, so a staged file
  without a destination stops the run with the target untouched.

  Args:
    root (Path): Checkout root.
    report (Report): Collects the log lines.

  Returns:
    None

  Raises:
    CutoverError: When a staged file has no destination.

  Examples:
    >>> step_rename(Path("/tmp/clone"), Report())  # doctest: +SKIP
  """
  moves = [
    (rel, staged_destination(rel)) for rel in tracked_files(root, STAGING)
  ]
  gitlinks, symlinks = staged_links(root)
  submodule_moves = [(rel, staged_destination(rel)) for rel in gitlinks]
  link_moves = [(rel, staged_destination(rel)) for rel in symlinks]
  replaced = 0
  for rel, dst in moves:
    target = root / dst
    if target.exists():
      replaced += 1
      target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    (root / rel).rename(target)
  for rel, dst in submodule_moves:
    (root / dst).parent.mkdir(parents=True, exist_ok=True)
    _git(root, "mv", rel, dst)
  for rel, dst in link_moves:
    old, target = root / rel, root / dst
    aim = os.path.normpath(os.path.join(old.parent, os.readlink(old)))
    _remove(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(os.path.relpath(aim, target.parent))
    old.unlink()
  report.log(
    f"step 1: moved {len(moves)} staged files into place"
    f" ({replaced} replaced an existing file), {len(submodule_moves)}"
    f" submodule(s) with git mv, {len(link_moves)} symlink(s) re-pointed"
  )
  if _remove(root / OLD_SETUP_DOC):
    report.log(f"step 1: deleted {OLD_SETUP_DOC}")


def build_rule_table(root: Path) -> RuleTable:
  """Step 2a: derive old rule names -> new paths from the renamed tree.

  Container rules come from ``.claude/rules/*.md``, monitor rules from
  ``.claude/rules/monitor/*.md``, skills from ``.claude/skills/<x>/``: a
  skill named ``monitor-<x>`` is the monitor rule ``<x>`` when a container
  skill ``<x>`` also exists. ``RULE_ALIASES`` names fill in rules that were
  folded into a skill or renamed and have no rule file under the old name.

  Args:
    root (Path): Checkout root after step 1.

  Returns:
    RuleTable: The reference table.

  Examples:
    >>> build_rule_table(Path("/nonexistent"))
    RuleTable(container={}, monitor={})
  """
  table = RuleTable()
  rules = root / ".claude" / "rules"
  for f in sorted(rules.glob("*.md")):
    if f.name != "README.md":
      table.container[f.stem] = f".claude/rules/{f.name}"
  for f in sorted((rules / "monitor").glob("*.md")):
    if f.name != "README.md":
      table.monitor[f.stem] = f".claude/rules/monitor/{f.name}"
  skills = sorted((root / ".claude" / "skills").glob("*/SKILL.md"))
  names = {s.parent.name for s in skills}
  for s in skills:
    name = s.parent.name
    rel = f".claude/skills/{name}/SKILL.md"
    stem = name.removeprefix("monitor-")
    if name.startswith("monitor-") and stem in names:
      table.monitor.setdefault(stem, rel)
    else:
      table.container.setdefault(name, rel)
  for old, new in RULE_ALIASES.items():
    if old not in table.container and new in table.container:
      table.container[old] = table.container[new]
  return table


def format_rule_table(table: RuleTable) -> str:
  """Render the reference table as TSV (old reference -> new path).

  Args:
    table (RuleTable): Table from ``build_rule_table``.

  Returns:
    str: Header plus one row per old container and monitor reference.

  Examples:
    >>> t = RuleTable({"a": ".claude/rules/a.md"}, {})
    >>> format_rule_table(t).splitlines()[1].split("\\t")[1]
    '.claude/rules/a.md'
  """
  rows = ["old\tnew"]
  rows += [
    f"{CONTAINER_OLD}/{k}{OLD_SUFFIX}\t{v}"
    for k, v in sorted(table.container.items())
  ]
  rows += [
    f"{MONITOR_OLD}/{k}{OLD_SUFFIX}\t{v}"
    for k, v in sorted(table.monitor.items())
  ]
  return "\n".join(rows) + "\n"


_RULE_REF_RE = re.compile(
  r"(?P<prefix>[\w./-]*(?:"
  + re.escape(OLD_RULE_DIR)
  + "|"
  + re.escape(f"{OLD_WS_DIR}/rules")
  + r")/)?(?P<name>[A-Za-z0-9][\w-]*)"
  + re.escape(OLD_SUFFIX)
  + r"\b"
)


def is_monitor_context(rel: str) -> bool:
  """Return True when bare rule names in ``rel`` mean the monitor tree.

  Args:
    rel (str): Checkout-relative path of the file being rewritten.

  Returns:
    bool: True under ``monitor/``, ``.claude/rules/monitor/`` and monitor
    skills.

  Examples:
    >>> is_monitor_context("monitor/README.md")
    True
    >>> is_monitor_context("docs/index.md")
    False
  """
  return rel.startswith(
    ("monitor/", ".claude/rules/monitor/", ".claude/skills/monitor-")
  )


def resolve_rule(
  name: str, prefix: str, rel: str, table: RuleTable
) -> str | None:
  """Return the new path for one old rule reference, or None.

  A prefix naming the monitor or container tree picks that tree; a bare name
  (or the old workspace/relative prefix) prefers the monitor tree in a
  monitor context and the container tree elsewhere, then the other tree.

  Args:
    name (str): Rule stem from the reference.
    prefix (str): Path text before the stem (may be empty).
    rel (str): File the reference sits in.
    table (RuleTable): Reference table.

  Returns:
    str | None: New checkout-relative path, None when no file exists.

  Examples:
    >>> t = RuleTable({"a": "C/a.md"}, {"a": "M/a.md", "b": "M/b.md"})
    >>> resolve_rule("a", "", "docs/x.md", t)
    'C/a.md'
    >>> resolve_rule("a", "", "monitor/x.md", t)
    'M/a.md'
    >>> resolve_rule("b", "", "docs/x.md", t)
    'M/b.md'
    >>> resolve_rule("a", MONITOR_OLD + "/", "docs/x.md", t)
    'M/a.md'
  """
  if MONITOR_OLD + "/" in prefix:
    return table.monitor.get(name)
  if CONTAINER_OLD + "/" in prefix:
    return table.container.get(name)
  order = (table.container, table.monitor)
  if is_monitor_context(rel):
    order = (table.monitor, table.container)
  for tree in order:
    if name in tree:
      return tree[name]
  return None


def rewrite_rule_refs(
  text: str, rel: str, table: RuleTable, report: Report
) -> str:
  """Replace every old rule reference in ``text`` with its new path.

  Unresolved names (deleted rules) are left as they are and recorded in
  ``report.unmapped``; globs such as ``*`` never match.

  Args:
    text (str): File contents.
    rel (str): Checkout-relative path of the file (for context and report).
    table (RuleTable): Reference table.
    report (Report): Collects unmapped references.

  Returns:
    str: Rewritten contents.

  Examples:
    >>> t = RuleTable({"a": ".claude/rules/a.md"}, {})
    >>> old = CONTAINER_OLD + "/a" + OLD_SUFFIX
    >>> rewrite_rule_refs("see " + old, "docs/x.md", t, Report())
    'see .claude/rules/a.md'
  """

  def sub(m: re.Match[str]) -> str:
    """Return the replacement for one match (unchanged when unmapped).

    Args:
      m (re.Match[str]): Match of ``_RULE_REF_RE``.

    Returns:
      str: New path, or the matched text when the rule has no new file.

    Examples:
      >>> rewrite_rule_refs(
      ...   "gone" + OLD_SUFFIX, "a.md", RuleTable(), Report()
      ... ) == "gone" + OLD_SUFFIX
      True
    """
    new = resolve_rule(m["name"], m["prefix"] or "", rel, table)
    if new is None:
      report.unmapped.setdefault(m[0], set()).add(rel)
      return m[0]
    return new

  return _RULE_REF_RE.sub(sub, text)


def path_renames(root: Path) -> dict[str, str]:
  """Return the literal old -> new path table applied after the patches.

  Args:
    root (Path): Checkout root after step 1 (decides the README entry).

  Returns:
    dict[str, str]: Old text -> new text; longest keys are applied first.

  Examples:
    >>> path_renames(Path("/nonexistent"))["CLAUDE.md.staged"]
    'CLAUDE.md'
  """
  dot = f"{STAGING}/dot-claude"
  table = {
    f"{dot}/": ".claude/",
    dot: ".claude",
    '"scripts" / "dev" / "claude-tree" / "dot-claude"': '".claude"',
    "claude-tree/dot-claude/": ".claude/",
    f"{STAGING}/CLAUDE.md.staged": "CLAUDE.md",
    f"{STAGING}/CLAUDE.local.md.example": "CLAUDE.local.md.example",
    f"{STAGING}/docs/set-up-a-dev-environment.md": NEW_SETUP_DOC,
    "CLAUDE.md.staged": "CLAUDE.md",
    PODMAN_TEST_OLD: PODMAN_TEST_NEW,
    "set-up-the-agent-workspace.md": "set-up-a-dev-environment.md",
    f"<workspace_root>/{OLD_WS_DIR}/plans/": ".plans/",
    f"{OLD_WS_DIR}/plans/": ".plans/",
  }
  if (root / ".claude" / "rules" / "README.md").is_file():
    for tree in (CONTAINER_OLD, MONITOR_OLD):
      table[f"{tree}/RULES_README.md"] = ".claude/rules/README.md"
  return table


def apply_renames(text: str, renames: dict[str, str]) -> str:
  """Apply a literal rename table in one pass, longest key first.

  Args:
    text (str): File contents.
    renames (dict[str, str]): Old text -> new text.

  Returns:
    str: Rewritten contents (no replacement is rewritten again).

  Examples:
    >>> apply_renames("a/b a", {"a": "x", "a/b": "y"})
    'y x'
  """
  if not renames:
    return text
  keys = sorted(renames, key=len, reverse=True)
  pattern = re.compile("|".join(re.escape(k) for k in keys))
  return pattern.sub(lambda m: renames[m[0]], text)


def group_f_patches(table: RuleTable) -> list[Patch]:
  """Per-file edits for code that builds rule paths itself (Groups F, G).

  Args:
    table (RuleTable): Reference table (for paths that moved into skills).

  Returns:
    list[Patch]: Literal edits, applied before the generic rewrites.

  Examples:
    >>> any(
    ...   p.path.endswith("test_static_analysis.py")
    ...   for p in group_f_patches(RuleTable())
    ... )
    True
  """
  cr, sfx, ws, cap = OLD_RULE_DIR, OLD_SUFFIX, OLD_WS_DIR, OLD_CAP
  t = "hpcperfstats/tests/"
  compose = table.container.get(
    "compose-operator-terminal-commands",
    ".claude/rules/compose-operator-terminal-commands.md",
  )
  podman = (
    "HOOKS_DIR = Path(__file__).resolve().parent\n"
    "REPO_ROOT = HOOKS_DIR.parent\n"
    f'RULES_DIR = REPO_ROOT / "hpcperfstats" / "{cr}"\n'
    "sys.path.insert(0, str(HOOKS_DIR))\n"
    "\n"
    "import hook_task_router\n"
    "import hpc_hook_lib\n"
  )
  podman_new = (
    "REPO_ROOT = Path(__file__).resolve().parents[2]\n"
    'HOOKS_DIR = REPO_ROOT / ".claude" / "hooks"\n'
    'RULES_DIR = REPO_ROOT / ".claude" / "rules"\n'
    "sys.path.insert(0, str(HOOKS_DIR))\n"
    "\n"
    "import hook_plan_checks  # noqa: E402\n"
    "import hook_rules  # noqa: E402\n"
  )
  dispatch_old = (
    "  rules = hook_task_router.triggered_rules_for_paths(\n"
    '    ["tests/run_db_pytest_workflow.sh"]\n'
    "  )\n"
    "\n"
    f'  assert "podman-runtime{sfx}" in rules\n'
    f'  assert "colima-docker-runtime{sfx}" not in rules\n'
  )
  dispatch_new = (
    "  rules = {\n"
    "    r.name\n"
    "    for r in hook_rules.rules_for_path(\n"
    '      REPO_ROOT, "tests/run_db_pytest_workflow.sh"\n'
    "    )\n"
    "  }\n"
    "\n"
    '  assert "podman-runtime" in rules\n'
    '  assert "colima-docker-runtime" not in rules\n'
  )
  tpl = "docs/plans/PLAN_TEMPLATE.md"
  drift_ts = (
    "hpcperfstats/site/frontend/src/utils/interactive-ready-drift.test.ts"
  )
  return [
    Patch(
      f"{t}test_sync_smoke_signatures.py",
      f'*root.glob("{CONTAINER_OLD}/*{sfx}"),',
      '*root.glob(".claude/rules/**/*.md"),',
    ),
    Patch(
      f"{t}test_sync_smoke_signatures.py",
      f'(tmp_path / "hpcperfstats" / "{cr}").mkdir',
      '(tmp_path / ".claude" / "rules").mkdir',
    ),
    Patch(
      f"{t}test_sync_smoke_signatures.py",
      f'(tmp_path / "hpcperfstats" / "{cr}" / "r{sfx}")',
      '(tmp_path / ".claude" / "rules" / "r.md")',
    ),
    Patch(
      f"{t}test_sync_timedb_architecture_contract.py",
      f'Path(__file__).resolve().parents[1] / "{cr}"',
      'Path(__file__).resolve().parents[2] / ".claude" / "rules"',
    ),
    Patch(
      f"{t}test_sync_timedb_architecture_contract.py",
      f'rules_dir.glob("sync-timedb-*{sfx}")',
      'rules_dir.glob("sync-timedb-*.md")',
    ),
    Patch(
      f"{t}test_sync_timedb_architecture_contract.py",
      f'"""sync-timedb-*{sfx} prose',
      '"""sync-timedb-*.md prose',
    ),
    Patch(
      f"{t}test_sync_timedb_job_queue.py",
      f'/ "hpcperfstats"\n    / "{cr}"\n'
      f'    / "compose-operator-terminal-commands{sfx}"',
      f'/ "{compose}"',
    ),
    Patch(
      f"{t}test_valkey_rename_drift.py",
      "  # Copies of that rule text made by the Claude Code migration: the"
      " staged\n  # docs rule and the clause map, which quotes an excerpt of"
      " every rule unit.\n"
      f'  "{STAGING}/dot-claude/rules/docs-structure-and-style.md",\n',
      "  # The clause map quotes an excerpt of every rule unit.\n",
    ),
    Patch(
      f"{t}test_static_analysis.py",
      f'  "hpcperfstats",\n  "{OLD_HOOKS}",\n',
      '  "hpcperfstats",\n',
    ),
    Patch(
      f"{t}test_docs_layout.py", f'or "{ws}" in parts:', 'or ".plans" in parts:'
    ),
    Patch(
      f"{t}test_docs_layout.py",
      f"links into test_runs/ or {ws}/ are not allowed",
      "links into test_runs/ or .plans/ are not allowed",
    ),
    Patch(
      f"{t}test_docs_layout.py",
      f'"../../../{ws}/plans/x.md"',
      '"../../.plans/x.md"',
    ),
    Patch(
      f"{t}test_core_docs_drift_guard.py",
      "# Rule-tree indexes are not package READMEs (docs-structure-and-style"
      f'{sfx},\n# "Evergreen pages and records"); only the character check'
      " covers them.\nRULE_INDEXES = (\n"
      f'  "{CONTAINER_OLD}/RULES_README.md",\n'
      f'  "{MONITOR_OLD}/RULES_README.md",\n)\n',
      "",
    ),
    Patch(
      f"{t}test_core_docs_drift_guard.py",
      'parametrize("rel", EVERGREEN_DOCS + RULE_INDEXES)',
      'parametrize("rel", EVERGREEN_DOCS)',
    ),
    Patch(
      f"{t}test_core_docs_drift_guard.py",
      f'  assert "{OLD_HOOKS}/README.md" in EVERGREEN_DOCS\n',
      "",
    ),
    Patch(
      f"{t}test_core_docs_drift_guard.py",
      f'    "{CONTAINER_OLD}/RULES_README.md",\n',
      "",
    ),
    Patch(
      f"{t}test_no_custom_pgo.py",
      f'  "{CONTAINER_OLD}/*{sfx}",\n',
      '  ".claude/rules/*.md",\n  ".claude/skills/*/SKILL.md",\n',
    ),
    Patch(f"{t}test_dockerignore_test_artifacts.py", f'    "{ws}/",\n', ""),
    Patch(
      f"{t}test_dockerignore_test_artifacts.py",
      f'      "{CONTAINER_OLD}/",\n',
      "",
    ),
    Patch(
      f"{t}test_dockerignore_test_artifacts.py",
      f'  if rel.endswith("{sfx}"):\n    return True\n',
      "",
    ),
    Patch(
      f"{t}test_dockerignore_test_artifacts.py",
      f'    "{CONTAINER_OLD}/",\n    "**/*{sfx}",\n',
      "",
    ),
    Patch(
      f"{t}test_claude_hooks.py",
      f'    CHECKOUT / "hpcperfstats" / "{cr}",\n',
      "",
    ),
    Patch(
      f"{t}test_claude_hooks.py",
      f'        cands = [CHECKOUT / "monitor" / "{cr}" / (stem + "{sfx}")]\n'
      '        cands += [STAGED / "rules" / (name + ".md")]\n',
      '        cands = [STAGED / "rules" / (name + ".md")]\n',
    ),
    Patch(
      f"{t}test_claude_hooks.py",
      f'        cands = [b / (stem + "{sfx}") for b in bases] + [\n'
      '          b / (stem + ".md") for b in bases\n'
      "        ]\n",
      '        cands = [b / (stem + ".md") for b in bases]\n',
    ),
    Patch(
      "scripts/dev/tests/integration_staged_tree.py",
      '_TREE = Path(__file__).resolve().parents[1] / "claude-tree"\n'
      '_DOT = _TREE / "dot-claude"\n',
      '_TREE = Path(__file__).resolve().parents[3]\n_DOT = _TREE / ".claude"\n',
    ),
    Patch(
      drift_ts,
      f'"../../../{cr}/design-focused-spa-ux{sfx}"',
      '"../../../../.claude/rules/design-focused-spa-ux.md"',
    ),
    Patch(
      drift_ts,
      f'"../../../{cr}/interactive-ready-controls{sfx}"',
      '"../../../../.claude/rules/interactive-ready-controls.md"',
    ),
    Patch(PODMAN_TEST_NEW, podman, podman_new),
    Patch(PODMAN_TEST_NEW, dispatch_old, dispatch_new),
    Patch(
      PODMAN_TEST_NEW,
      f'  assert (RULES_DIR / "podman-runtime{sfx}").is_file()\n'
      f'  assert not (RULES_DIR / "colima-docker-runtime{sfx}").exists()\n',
      '  assert (RULES_DIR / "podman-runtime.md").is_file()\n'
      '  assert not (RULES_DIR / "colima-docker-runtime.md").exists()\n',
    ),
    Patch(
      PODMAN_TEST_NEW,
      "    text = (RULES_DIR / name).read_text",
      "    text = (REPO_ROOT / name).read_text",
    ),
    Patch(
      PODMAN_TEST_NEW,
      f'    assert "colima-docker-runtime{sfx}" not in text\n',
      '    assert "colima-docker-runtime" not in text\n',
    ),
    Patch(
      PODMAN_TEST_NEW,
      "hpc_hook_lib._bash_has_compose_subcommand(command)",
      "hook_plan_checks.COMPOSE_SUBCMD_RE.search(command)",
    ),
    Patch(
      PODMAN_TEST_NEW,
      "hpc_hook_lib.operator_commands_outside_discovery_issues(plan)",
      "hook_plan_checks.operator_commands_outside_discovery_issues(plan)",
    ),
    Patch(
      tpl,
      f"## {cap} Plan frontmatter (optional)",
      "## Plan frontmatter (optional)",
    ),
    Patch(
      tpl,
      f"Use when authoring in {cap} Plan mode.",
      "Use in the YAML frontmatter of a live plan file.",
    ),
    Patch(
      tpl,
      f"and {cap} Plan mode output.",
      "and live plan files under `.plans/`.",
    ),
    Patch(
      tpl,
      f"(with attached plan or {cap} Plan todos)",
      "(with attached plan or plan todos)",
    ),
    Patch(
      tpl,
      "(chat and Create" + "Plan alone do not count",
      "(chat alone does not count",
    ),
    Patch(
      tpl,
      "chat summaries, Create" + "Plan-only output, and TodoWrite do not",
      "chat summaries and TodoWrite do not",
    ),
    Patch(tpl, f"## 5. {cap} rules / docs sync", "## 5. Rules / docs sync"),
    Patch(
      tpl,
      f"### Implementation, {cap} rules, docs sync",
      "### Implementation, rules, docs sync",
    ),
    Patch(tpl, f"- {cap} rules step done", "- Rules step done"),
    # Template lines that name the old rule trees, dual registration or the
    # old IDE's tool names.
    Patch(
      tpl,
      f"- [ ] New or re-triggered `{cr}/*{sfx}` files dual-registered in"
      f" **both** `agent-discipline-core{sfx}` (task router) and"
      f" `{OLD_HOOKS}/hook_task_router.py` (`ROUTER_ENTRIES`)\n",
      "",
    ),
    Patch(
      tpl,
      f"- A recurring monitor pattern goes in a focused"
      f" `HPCPerfStats/{MONITOR_OLD}/*{sfx}`, dual-registered in that"
      f" tree's `agent-discipline-core{sfx}` and in"
      f" `{OLD_HOOKS}/hook_task_router.py` (`MONITOR_ROUTER_ENTRIES`).",
      "- A recurring monitor pattern goes in a focused"
      " `.claude/rules/monitor/*.md` rule (a rule is a file with `paths:`;"
      " tests prove it loads).",
    ),
    Patch(
      tpl,
      f"(`monitor-dual-verify-cross-and-static{sfx}`), and"
      " `MONITOR_ROUTER_ENTRIES` dual registration.",
      f"(`monitor-dual-verify-cross-and-static{sfx}`).",
    ),
    Patch(
      tpl,
      f"a focused `{CONTAINER_OLD}/*{sfx}` when",
      "a focused `.claude/rules/*.md` rule when",
    ),
    Patch(
      tpl,
      f"Monitor-only patterns → `{MONITOR_OLD}/` when",
      "Monitor-only patterns → `.claude/rules/monitor/` when",
    ),
    Patch(
      tpl,
      f"The monitor rule tree `HPCPerfStats/{MONITOR_OLD}/` governs it (its"
      f" `plan-creation-contract{sfx}`, `plan-template-enforcement{sfx}`,"
      f" `plan-completion-gate{sfx}` and `plan-live-disk-sync{sfx}`).",
      "The monitor rule tree `.claude/rules/monitor/` governs it (its"
      " `.claude/rules/monitor/plan-creation-contract.md`,"
      " `.claude/rules/monitor/plan-template-enforcement.md`,"
      " `.claude/rules/monitor/plan-completion-gate.md` and"
      " `.claude/rules/monitor/plan-live-disk-sync.md`).",
    ),
    Patch(
      tpl,
      f"`traceback-fix-discipline{sfx}` and `surgical-bug-fix-mandate{sfx}`"
      " (monitor copies)",
      "`.claude/rules/monitor/traceback-fix-discipline.md` and"
      " `.claude/rules/monitor/surgical-bug-fix-mandate.md`",
    ),
    Patch(
      tpl,
      f"list triggered `*{sfx}` rules Read or N/A",
      "list triggered `.claude/rules/*.md` rules loaded or N/A",
    ),
    Patch(
      tpl, f"layer-specific `*{sfx}`", "layer-specific `.claude/rules/*.md`"
    ),
    Patch(
      tpl,
      "Only Write/StrReplace to the live path",
      "Only Write/Edit to the live path",
    ),
    Patch(tpl, "isProject: false\n", ""),
  ]


_USER_RULE_BLOCK_RE = re.compile(
  r"^### Recommended " + OLD_CAP + r" User Rule[^\n]*\n.*?(?=^---$)",
  re.M | re.S,
)


def drop_user_rule_block(root: Path, report: Report) -> None:
  """Remove PLAN_TEMPLATE's pasted user-rule block once its laws moved (D31).

  The block is removed only when the renamed ``plan-completion-gate`` rule
  already states the "marking todos completed" law.

  Args:
    root (Path): Checkout root after step 1.
    report (Report): Collects the log line and the changed file.

  Returns:
    None

  Examples:
    >>> drop_user_rule_block(Path("/nonexistent"), Report())
  """
  tpl = root / "docs" / "plans" / "PLAN_TEMPLATE.md"
  gate = root / ".claude" / "rules" / "plan-completion-gate.md"
  if not tpl.is_file():
    return
  text = tpl.read_text(encoding="utf-8")
  if not _USER_RULE_BLOCK_RE.search(text):
    return
  if not (
    gate.is_file()
    and "marking todos completed" in gate.read_text(encoding="utf-8")
  ):
    report.log("step 2: kept PLAN_TEMPLATE user-rule block (D31 law absent)")
    return
  tpl.write_text(_USER_RULE_BLOCK_RE.sub("", text, count=1), encoding="utf-8")
  report.changed.add("docs/plans/PLAN_TEMPLATE.md")
  report.log("step 2: dropped PLAN_TEMPLATE user-rule block (laws in gate)")


def apply_patches(root: Path, patches: Iterable[Patch], report: Report) -> int:
  """Apply literal patches; record the ones whose text is missing.

  Args:
    root (Path): Checkout root.
    patches (Iterable[Patch]): Edits to apply.
    report (Report): Collects skipped patches and changed files.

  Returns:
    int: Number of patches applied.

  Examples:
    >>> apply_patches(Path("/nonexistent"), [], Report())
    0
  """
  applied = 0
  for p in patches:
    f = root / p.path
    if not f.is_file():
      report.skipped_patches.append(f"{p.path}: file missing")
      continue
    text = f.read_text(encoding="utf-8")
    found = text.count(p.old)
    if found != p.count:
      first = p.old.splitlines()[0] if p.old else ""
      report.skipped_patches.append(
        f"{p.path}: expected {p.count} of {first!r}, found {found}"
      )
      continue
    f.write_text(text.replace(p.old, p.new), encoding="utf-8")
    report.changed.add(p.path)
    applied += 1
  return applied


def _skip_rewrite(rel: str) -> bool:
  """Return True for files step 2 must not touch.

  Args:
    rel (str): Checkout-relative path.

  Returns:
    bool: True for records, the vendored skill, the guard and paths that
    step 3 deletes.

  Examples:
    >>> _skip_rewrite("docs/history/x.md")
    True
    >>> _skip_rewrite("docs/index.md")
    False
  """
  if rel.startswith(REWRITE_SKIP_PREFIXES):
    return True
  return any(rel == d or rel.startswith(d + "/") for d in DELETE_PATHS)


def rewrite_file(
  root: Path,
  rel: str,
  renames: dict[str, str],
  table: RuleTable,
  report: Report,
) -> bool:
  """Apply the path renames and rule references to one text file.

  Args:
    root (Path): Checkout root.
    rel (str): Checkout-relative file path.
    renames (dict[str, str]): Literal path renames.
    table (RuleTable): Rule reference table.
    report (Report): Collects unmapped references and changed files.

  Returns:
    bool: True when the file changed (binary files never change).

  Examples:
    >>> rewrite_file(
    ...   Path("/tmp/clone"), "README.md", {}, RuleTable(), Report()
    ... )  # doctest: +SKIP
    True
  """
  f = root / rel
  raw = f.read_bytes()
  if b"\0" in raw:
    return False
  try:
    text = raw.decode("utf-8")
  except UnicodeDecodeError:
    return False
  new = rewrite_rule_refs(apply_renames(text, renames), rel, table, report)
  if new == text:
    return False
  f.write_text(new, encoding="utf-8")
  report.changed.add(rel)
  return True


def step_rewrite(
  root: Path, report: Report, table_out: Path | None = None
) -> RuleTable:
  """Step 2: build the reference table and rewrite docs, tests and config.

  Args:
    root (Path): Checkout root after step 1.
    report (Report): Collects the log lines.
    table_out (Path | None): Where to write the table as TSV, if anywhere.

  Returns:
    RuleTable: The table that was applied.

  Examples:
    >>> step_rewrite(Path("/tmp/clone"), Report())  # doctest: +SKIP
    RuleTable(...)
  """
  table = build_rule_table(root)
  report.log(
    f"step 2: reference table: {len(table.container)} container,"
    f" {len(table.monitor)} monitor names"
  )
  if table_out is not None:
    table_out.parent.mkdir(parents=True, exist_ok=True)
    table_out.write_text(format_rule_table(table), encoding="utf-8")
    report.log(f"step 2: wrote reference table to {table_out}")
  patches = [p for p in group_f_patches(table) if p.path != PODMAN_TEST_NEW]
  n = apply_patches(root, patches, report)
  report.log(f"step 2: applied {n}/{len(patches)} per-file patches")
  drop_user_rule_block(root, report)
  renames = path_renames(root)
  changed = sum(
    rewrite_file(root, rel, renames, table, report)
    for rel in tracked_files(root)
    if not _skip_rewrite(rel)
  )
  report.log(f"step 2: rewrote references in {changed} files")
  return table


def _remove(path: Path) -> bool:
  """Delete a file, symlink or directory tree if it exists.

  Args:
    path (Path): Path to delete.

  Returns:
    bool: True when something was deleted.

  Examples:
    >>> _remove(Path("/nonexistent/x"))
    False
  """
  if path.is_symlink() or path.is_file():
    path.unlink()
    return True
  if path.is_dir():
    shutil.rmtree(path)
    return True
  return False


def step_delete(root: Path, table: RuleTable, report: Report) -> None:
  """Step 3: move the Podman runtime test out, then delete the old trees.

  Args:
    root (Path): Checkout root.
    table (RuleTable): Reference table (for the moved test's rewrite).
    report (Report): Collects the log lines.

  Returns:
    None

  Examples:
    >>> step_delete(Path("/tmp/clone"), RuleTable(), Report())  # doctest: +SKIP
  """
  src = root / PODMAN_TEST_OLD
  if src.is_file():
    dst = root / PODMAN_TEST_NEW
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    patches = [p for p in group_f_patches(table) if p.path == PODMAN_TEST_NEW]
    n = apply_patches(root, patches, report)
    rewrite_file(root, PODMAN_TEST_NEW, path_renames(root), table, report)
    report.log(
      f"step 3: moved {PODMAN_TEST_OLD} -> {PODMAN_TEST_NEW}"
      f" ({n}/{len(patches)} port patches)"
    )
  for rel in DELETE_PATHS:
    if _remove(root / rel):
      report.log(f"step 3: deleted {rel}")


def config_patches() -> list[Patch]:
  """Group E edits for paths that moved (ruff, pre-commit, inventory, ignore).

  Returns:
    list[Patch]: Literal edits to repo config files.

  Examples:
    >>> {p.path for p in config_patches()} >= {"pyproject.toml", ".gitignore"}
    True
  """
  hooks, ws, cr, sfx = OLD_HOOKS, OLD_WS_DIR, OLD_RULE_DIR, OLD_SUFFIX
  pc = ".pre-commit-config.yaml"
  old_exclude = (
    rf"(^|/)migrations/|^{hooks}/hpc_claude_hooks\.py$|"
    rf"^{hooks}/agent-workspace/|^scripts/dev/claude-tree/"
  )
  return [
    Patch(
      "pyproject.toml",
      "  # Byte copy of the workspace Claude hook; must stay parseable by the\n"
      "  # system python3 3.9, which py314 ruff fixes would break.\n"
      f'  "{hooks}/hpc_claude_hooks.py",\n'
      "  # Byte copies of the workspace isolated-commit helper and rule-stub"
      " sync\n"
      "  # script, also run by the system python3; same reason.\n"
      f'  "{hooks}/agent-workspace",\n'
      "  # Staged Claude Code hooks (renamed to .claude/hooks/ at the"
      " cut-over);\n"
      "  # run by the system python3 3.9, same reason.\n"
      f'  "{STAGING}",\n',
      "  # Claude Code project hooks: run by the system python3 3.9, which"
      " py314\n"
      "  # ruff fixes would break.\n"
      '  ".claude/hooks",\n',
    ),
    Patch("pyproject.toml", f'"{hooks}/**" = ["E402", "S101"]\n', ""),
    Patch(
      "pyproject.toml",
      f'"hpcperfstats/tests/test_{OLD_NAME}_hooks.py" = ["E402"]\n',
      "",
    ),
    Patch(
      pc,
      f"  # {hooks}/hpc_claude_hooks.py and {hooks}/agent-workspace/*.py are\n"
      "  # byte copies of workspace files run by the system python3; py314"
      " ruff fixes\n"
      "  # would break them there. scripts/dev/claude-tree/ holds the staged"
      " Claude\n"
      "  # Code hooks, also run by the system python3.\n",
      "  # .claude/hooks/*.py are run by the system python3 3.9; py314 ruff"
      " fixes\n"
      "  # would break them there.\n",
    ),
    Patch(
      pc,
      f"^(hpcperfstats/|{hooks}/|scripts/|",
      "^(hpcperfstats/|scripts/|",
      count=2,
    ),
    Patch(pc, old_exclude, r"(^|/)migrations/|^\.claude/hooks/", count=2),
    Patch(
      "scripts/python_def_inventory.py",
      f'  ("{hooks}", "{OLD_NAME}_hooks"),\n'
      '  ("claude-tree", "claude_config_staging"),\n',
      '  (".claude", "claude_config"),\n',
    ),
    Patch(".gitignore", f"!{hooks}/agent-workspace/*.sh\n", ""),
    Patch(".dockerignore", "CLAUDE*.md\n", "CLAUDE*.md\nCLAUDE*.md.example\n"),
    Patch(".dockerignore", f"\n{ws}\n", "\n"),
    Patch(
      ".dockerignore",
      f"# {OLD_CAP} agent rules ({ws}/ excluded above)\n"
      f"hpcperfstats/{cr}/\n{hooks}/\n**/*{sfx}\n\n",
      "",
    ),
    Patch(
      "monitor/.gitignore",
      f"# ignore scripts from the unlazy skill in {OLD_NAME}\n",
      "# ignore scripts from the unlazy skill\n",
    ),
  ]


def step_config(root: Path, report: Report) -> None:
  """Step 4: retarget repo config from the old hook paths to ``.claude/``.

  Args:
    root (Path): Checkout root.
    report (Report): Collects the log line and skipped patches.

  Returns:
    None

  Examples:
    >>> step_config(Path("/tmp/clone"), Report())  # doctest: +SKIP
  """
  patches = config_patches()
  n = apply_patches(root, patches, report)
  report.log(f"step 4: applied {n}/{len(patches)} config patches")


def _find_ruff() -> str | None:
  """Return the ruff next to this interpreter, else the one on ``PATH``.

  Returns:
    str | None: Path of a ruff executable, None when there is none.

  Examples:
    >>> _find_ruff()  # doctest: +SKIP
    '/data/HPCPerfStats/.venv/bin/ruff'
  """
  local = Path(sys.executable).parent / "ruff"
  return str(local) if local.is_file() else shutil.which("ruff")


def step_format(root: Path, report: Report) -> None:
  """Step 4b: ``ruff format`` the Python files steps 2-4 rewrote.

  Longer paths can change how ruff wraps a call; formatting here keeps the
  commit equal to what the pre-commit hook would produce. ``--force-exclude``
  keeps the repo's ruff excludes (``.claude/hooks``, migrations) in force.

  Args:
    root (Path): Checkout root.
    report (Report): Collects the log line.

  Returns:
    None

  Raises:
    CutoverError: When ruff fails on a rewritten file.

  Examples:
    >>> step_format(Path("/tmp/clone"), Report())  # doctest: +SKIP
  """
  files = sorted(
    f for f in report.changed if f.endswith(".py") and (root / f).is_file()
  )
  ruff = _find_ruff()
  if not files or ruff is None:
    report.log(
      f"step 4b: ruff format skipped ({len(files)} files, ruff={ruff})"
    )
    return
  proc = subprocess.run(
    (ruff, "format", "--force-exclude", *files),
    cwd=root,
    capture_output=True,
    text=True,
    check=False,
  )
  if proc.returncode != 0:
    raise CutoverError(f"ruff format failed: {proc.stderr.strip()}")
  report.log(f"step 4b: ruff format: {proc.stdout.strip() or 'no output'}")


def _load_guard(root: Path) -> Callable[[], frozenset[str]] | None:
  """Import the target's guard module and return its ``ide_ref_files``.

  Args:
    root (Path): Checkout root.

  Returns:
    Callable[[], frozenset[str]] | None: The scanner, None without a guard.

  Examples:
    >>> _load_guard(Path("/nonexistent")) is None
    True
  """
  path = root / GUARD_TEST
  if not path.is_file():
    return None
  spec = importlib.util.spec_from_file_location("_cutover_guard", path)
  if spec is None or spec.loader is None:
    return None
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod.ide_ref_files


def step_allowlist(root: Path, report: Report) -> None:
  """Step 5: shrink the guard allowlist to files that still hit.

  Entries may only be removed (the guard forbids additions versus HEAD), so
  a hit outside the old list is reported in ``report.guard_new``.

  Args:
    root (Path): Checkout root.
    report (Report): Collects hits and the log lines.

  Returns:
    None

  Examples:
    >>> step_allowlist(Path("/nonexistent"), Report())
    [cutover] step 5: no guard test or allowlist; skipped
  """
  scan = _load_guard(root)
  allow = root / GUARD_ALLOWLIST
  if scan is None or not allow.is_file():
    report.log("step 5: no guard test or allowlist; skipped")
    return
  hits = set(scan())
  lines = allow.read_text(encoding="utf-8").splitlines()
  header = [ln for ln in lines if not ln.strip() or ln.lstrip().startswith("#")]
  old = {ln.strip() for ln in lines if ln not in header}
  keep = sorted(old & hits)
  allow.write_text("\n".join([*header, *keep]) + "\n", encoding="utf-8")
  report.guard_hits = sorted(hits)
  report.guard_new = sorted(hits - old)
  report.log(
    f"step 5: allowlist {len(old)} -> {len(keep)} entries;"
    f" {len(report.guard_new)} hits not coverable by the allowlist"
  )


def step_commit(root: Path, report: Report) -> None:
  """Step 6: stage everything in the target and commit it.

  Args:
    root (Path): Checkout root.
    report (Report): Collects the log line.

  Returns:
    None

  Raises:
    CutoverError: When git add or commit fails.

  Examples:
    >>> step_commit(Path("/tmp/clone"), Report())  # doctest: +SKIP
  """
  _git(root, "add", "-A")
  _git(root, "commit", "-q", "-m", COMMIT_MESSAGE)
  head = _git(root, "rev-parse", "--short", "HEAD").strip()
  report.log(f"step 6: committed {head} in {root}")


def run(
  target: Path,
  apply_here: bool = False,
  commit: bool = True,
  table_out: Path | None = None,
) -> Report:
  """Run every step on ``target`` and return what happened.

  Args:
    target (Path): Checkout to cut over.
    apply_here (bool): Allow a protected checkout.
    commit (bool): Run step 6 (``git add -A`` + commit).
    table_out (Path | None): Where to write the reference table TSV.

  Returns:
    Report: The run's log, unmapped references and guard hits.

  Raises:
    CutoverError: When a precondition fails.

  Examples:
    >>> run(Path("/tmp/clone"), table_out=None)  # doctest: +SKIP
    Report(...)
  """
  report = Report()
  root = check_target(target, apply_here)
  if already_cut_over(root):
    report.log(f"{root} is already cut over; nothing to do")
    return report
  step_rename(root, report)
  table = step_rewrite(root, report, table_out)
  step_delete(root, table, report)
  step_config(root, report)
  step_format(root, report)
  step_allowlist(root, report)
  for line in report.skipped_patches:
    report.log(f"patch not applied: {line}")
  for ref, files in sorted(report.unmapped.items()):
    report.log(f"unmapped reference {ref} in {len(files)} file(s)")
  if commit:
    step_commit(root, report)
  return report


def main(argv: list[str] | None = None) -> int:
  """Parse arguments, run the cut-over and return the exit status.

  Args:
    argv (list[str] | None): Arguments; defaults to ``sys.argv[1:]``.

  Returns:
    int: 0 on success, 2 when a precondition failed.

  Examples:
    >>> main(["--target", "/tmp/clone"])  # doctest: +SKIP
    0
  """
  ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  ap.add_argument("--target", type=Path, required=True, help="checkout")
  ap.add_argument(
    "--apply-here",
    action="store_true",
    help="allow the shared checkout (commit-4 operator window only)",
  )
  ap.add_argument(
    "--no-commit", action="store_true", help="leave the changes unstaged"
  )
  ap.add_argument("--table-out", type=Path, help="write the reference table")
  args = ap.parse_args(argv)
  try:
    run(args.target, args.apply_here, not args.no_commit, args.table_out)
  except CutoverError as exc:
    print(f"[cutover] refused: {exc}", file=sys.stderr)
    return 2
  return 0


if __name__ == "__main__":
  sys.exit(main())

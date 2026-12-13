"""Layout and safety guards for the Claude Code config tree (plan Group I).

The checks run against one config root, picked by ``config_root``: the
staged tree ``.claude`` (with
``CLAUDE.md``) while that staging directory
exists, else ``.claude/`` and ``CLAUDE.md`` at the checkout root. Paths in
messages and in ``dev_setup_layout_known.py`` are final checkout-relative
locations (``.claude/rules/<name>.md``), so the same tests and known sets
work before and after the cut-over.

Each check is a function taking a ``ConfigRoot`` so the negative control can
run it on a planted temp tree. Items that fail today are listed in
``dev_setup_layout_known.py``; those sets may only shrink.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import NamedTuple

import pytest
import yaml

from hpcperfstats.tests import dev_setup_layout_known as known

_CHECKOUT = Path(__file__).resolve().parents[2]
STAGED_REL = "scripts/dev/claude-tree"
STAGED_DOCS_FINAL = "docs/how-to/develop"
RULE_SIZE_LIMIT = 20480
# Per-machine runtime files under .claude/ that stay gitignored on purpose.
CLAUDE_RUNTIME_LOCAL = ("settings.local.json", "state", "scheduled_tasks.lock")
SKILL_MAX_LINES = 500
SKILL_DESC_MAX = 1536
ALWAYS_ON_RULES = frozenset(
  {
    "agent-discipline-core",
    "every-error-regression-test",
    "plan-completion-gate",
    "shared/agent-conduct",
    "shared/engineering-laws",
    "shared/no-silent-utility-removal",
    "shared/operator-shell-blocks",
    "workspace-guardrails",
    "workspace-layout-and-python-env",
  }
)
# Gitignored glob targets that no tracked file can match.
SYNTHETIC_PATHS = (
  ".plans/x.plan.md",
  ".unlazy/x",
  "hpcperfstats.ini",
  "hpcperfstats.ini.example",
  "test_runs/x",
)
# Reference prefixes that are gitignored, per-host or outside the checkout.
UNCHECKED_REF_PREFIXES = (
  ".plans/",
  ".unlazy/",
  ".unlazy-retired/",
  "test_runs/",
  ".venv/",
  ".build/",
  "node_modules/",
  ".claude/state/",
)
REFERENCE_BASES = (
  "monitor",
  "hpcperfstats",
  "hpcperfstats/site",
  "hpcperfstats/site/frontend",
)
HOOK_ARG_PREFIX = "${CLAUDE_PROJECT_DIR}/.claude/hooks/"
FORBIDDEN_SETTINGS = ("env", "apiKeyHelper", "disableAllHooks")
_FENCE_RE = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.M | re.S)
_SPAN_RE = re.compile(r"`([^`\n]+)`")
_REF_RE = re.compile(r"[\w.-]+(?:/[\w.@+-]+)*/(?:[\w.@+-]*\.[A-Za-z0-9]+)?")
_LINE_SUFFIX_RE = re.compile(r"(?::\d+(?:-\d+)?(?:,\d+)*|::\w+|#[\w-]+)$")
_IMPORT_LINE_RE = re.compile(r"^\s*@(\S+)\s*$", re.M)


class ConfigRoot(NamedTuple):
  """Where the Claude config lives and how its files map to final paths.

  Attributes:
    checkout: Git checkout root (``CLAUDE_PROJECT_DIR``).
    claude_dir: Directory that is (or becomes) ``.claude/``.
    claude_md: File that is (or becomes) ``CLAUDE.md``.
    staged: The staging directory before the cut-over, else None.
  """

  checkout: Path
  claude_dir: Path
  claude_md: Path
  staged: Path | None


def config_root(checkout: Path = _CHECKOUT) -> ConfigRoot:
  """Return the staged tree while it exists, else the live config.

  Args:
    checkout (Path): Git checkout root.

  Returns:
    ConfigRoot: The config root the layout tests check.
  """
  staged = checkout / STAGED_REL
  if staged.is_dir():
    return ConfigRoot(
      checkout, staged / "dot-claude", staged / "CLAUDE.md", staged
    )
  return ConfigRoot(
    checkout, checkout / ".claude", checkout / "CLAUDE.md", None
  )


def final_rel(root: ConfigRoot, path: Path) -> str:
  """Checkout-relative path a config file has after the cut-over.

  Args:
    root (ConfigRoot): Config root.
    path (Path): A file under the config root or the checkout.

  Returns:
    str: Final checkout-relative POSIX path.
  """
  if path == root.claude_md:
    return "CLAUDE.md"
  if path.is_relative_to(root.claude_dir):
    return ".claude/" + path.relative_to(root.claude_dir).as_posix()
  if root.staged is not None and path.is_relative_to(root.staged):
    rel = path.relative_to(root.staged).as_posix()
    if rel.startswith("docs/"):
      return STAGED_DOCS_FINAL + "/" + rel[len("docs/") :]
    return rel
  return path.relative_to(root.checkout).as_posix()


def final_files(root: ConfigRoot) -> dict[str, Path]:
  """Map every config file's final path to its current source file.

  Args:
    root (ConfigRoot): Config root.

  Returns:
    dict[str, Path]: Final checkout-relative path -> file on disk.
  """
  base = root.staged if root.staged is not None else root.claude_dir
  out = {}
  if base.is_dir():
    for path in base.rglob("*"):
      if path.is_file() and "__pycache__" not in path.parts:
        out[final_rel(root, path)] = path
  if root.claude_md.is_file():
    out["CLAUDE.md"] = root.claude_md
  return out


def final_exists(root: ConfigRoot, rel: str, finals: dict[str, Path]) -> bool:
  """True when a final checkout-relative file or directory will exist.

  Before the cut-over, ``.claude/`` and ``CLAUDE.md`` resolve only in the
  staged tree (the old live copies are replaced); other paths resolve in
  the staged tree or the checkout.

  Args:
    rel (str): Checkout-relative path (a trailing ``/`` names a directory).
    root (ConfigRoot): Config root.
    finals (dict[str, Path]): Result of ``final_files``.

  Returns:
    bool: Whether the path exists at its final location.
  """
  rel = rel.rstrip("/")
  if rel in finals or any(k.startswith(rel + "/") for k in finals):
    return True
  if root.staged is not None and (
    rel in (".claude", "CLAUDE.md") or rel.startswith(".claude/")
  ):
    return False
  tracked = _tracked_paths(root.checkout)
  return rel in tracked or any(p.startswith(rel + "/") for p in tracked)


@functools.cache
def _tracked_paths(checkout: Path) -> frozenset[str]:
  """Paths git tracks in the checkout (untracked leftovers do not count).

  A reference must resolve the same way in every clone, so a file that
  only exists in one working tree (an empty build dir, a local scratch
  file) is not evidence that the path exists.
  """
  out = subprocess.run(
    ("git", "ls-files"),
    cwd=checkout,
    capture_output=True,
    text=True,
    check=False,
  ).stdout
  return frozenset(out.splitlines())  # outside a git repo: nothing is tracked


def rule_files(root: ConfigRoot) -> list[Path]:
  """Rule files under ``rules/`` (container and ``monitor/``)."""
  rules = root.claude_dir / "rules"
  return sorted(p for p in rules.rglob("*.md") if p.name != "README.md")


def skill_files(root: ConfigRoot) -> list[Path]:
  """``SKILL.md`` of every skill directory."""
  return sorted((root.claude_dir / "skills").glob("*/SKILL.md"))


def split_frontmatter(text: str) -> tuple[str | None, str]:
  """Split a Markdown file into raw frontmatter and body.

  Args:
    text (str): File text.

  Returns:
    tuple[str | None, str]: Frontmatter text (None when absent) and body.
  """
  lines = text.splitlines(keepends=True)
  if not lines or lines[0].strip() != "---":
    return None, text
  for i in range(1, len(lines)):
    if lines[i].strip() == "---":
      return "".join(lines[1:i]), "".join(lines[i + 1 :])
  return "".join(lines[1:]), ""


def parse_frontmatter(path: Path) -> tuple[dict | None, str | None]:
  """Frontmatter of a file as a dict, or an error description.

  Returns:
    tuple[dict | None, str | None]: ``(data, None)`` on success (``{}``
    without frontmatter), ``(None, error)`` when YAML fails or is not a map.
  """
  raw, _body = split_frontmatter(path.read_text(encoding="utf-8"))
  if raw is None:
    return {}, None
  try:
    data = yaml.safe_load(raw)
  except yaml.YAMLError as exc:
    return None, "unparseable YAML: " + str(exc).splitlines()[0]
  if data is None:
    return {}, None
  if not isinstance(data, dict):
    return None, f"frontmatter is {type(data).__name__}, not a mapping"
  return data, None


def rule_name(root: ConfigRoot, path: Path) -> str:
  """Rule name: file stem, ``monitor/<stem>`` for monitor rules."""
  rel = path.relative_to(root.claude_dir / "rules").with_suffix("")
  return rel.as_posix()


def frontmatter_issues(root: ConfigRoot) -> dict[str, str]:
  """Rules whose frontmatter is not ``yaml.safe_load``-able ``paths`` only.

  Skills must parse too and carry a string ``name`` and ``description``.

  Returns:
    dict[str, str]: Final path -> problem.
  """
  out = {}
  for path in rule_files(root):
    data, err = parse_frontmatter(path)
    if err is None and set(data) - {"paths"}:
      err = f"keys other than paths: {sorted(set(data) - {'paths'})}"
    if err is None and "paths" in data:
      paths = data["paths"]
      if not (isinstance(paths, list) and paths) or not all(
        isinstance(p, str) and p for p in paths
      ):
        err = "paths is not a non-empty list of strings"
    if err:
      out[final_rel(root, path)] = err
  for path in skill_files(root):
    data, err = parse_frontmatter(path)
    if err is None and not all(
      isinstance(data.get(k), str) and data.get(k)
      for k in ("name", "description")
    ):
      err = "skill frontmatter needs string name and description"
    if err:
      out[final_rel(root, path)] = err
  return out


def rules_without_paths(root: ConfigRoot) -> set[str]:
  """Names of rules Claude loads every session.

  A rule with unparseable frontmatter counts, as Claude loads it always.
  """
  out = set()
  for path in rule_files(root):
    data, _err = parse_frontmatter(path)
    if not (data or {}).get("paths"):
      out.add(rule_name(root, path))
  return out


@cache
def _load_module(path: Path) -> ModuleType:
  """Import a stdlib-only module (the hook matcher) from a file path."""
  name = "_layout_" + re.sub(r"\W", "_", str(path))
  spec = importlib.util.spec_from_file_location(name, path)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def glob_paths(root: ConfigRoot) -> dict[str, list[str]]:
  """``paths:`` globs of every rule and skill with parseable frontmatter."""
  out = {}
  for path in rule_files(root) + skill_files(root):
    data, _err = parse_frontmatter(path)
    paths = (data or {}).get("paths")
    if isinstance(paths, list):
      out[final_rel(root, path)] = [p for p in paths if isinstance(p, str)]
  return out


def candidate_files(root: ConfigRoot) -> set[str]:
  """Paths a glob may match: git-visible files, final config, synthetics.

  Files ``git ls-files --cached --others --exclude-standard`` lists count
  (new files are covered before they are committed). Before the cut-over
  the live ``.claude/`` and ``CLAUDE.md`` are replaced by the staged final
  paths.
  """
  proc = subprocess.run(
    ("git", "ls-files", "--cached", "--others", "--exclude-standard"),
    cwd=root.checkout,
    capture_output=True,
    text=True,
    check=True,
  )
  files = set(proc.stdout.splitlines())
  if root.staged is not None:
    files = {
      f for f in files if f != "CLAUDE.md" and not f.startswith(".claude/")
    }
  return files | set(final_files(root)) | set(SYNTHETIC_PATHS)


def glob_issues(root: ConfigRoot, files: Iterable[str]) -> dict[str, str]:
  """Globs that match no candidate file under Claude glob semantics.

  Uses ``glob_match`` from the config root's own ``hooks/hook_rules.py``.

  Args:
    root (ConfigRoot): Config root.
    files (Iterable[str]): Candidate checkout-relative paths.

  Returns:
    dict[str, str]: ``"<file> :: <glob>"`` -> problem.
  """
  glob_match = _load_module(
    root.claude_dir / "hooks" / "hook_rules.py"
  ).glob_match
  files = sorted(set(files))
  out = {}
  for rel, patterns in glob_paths(root).items():
    for pattern in patterns:
      if not any(glob_match(pattern, f) for f in files):
        out[f"{rel} :: {pattern}"] = "glob matches no file"
  return out


def _doc_files(root: ConfigRoot) -> list[Path]:
  """CLAUDE.md, rules and skill Markdown files."""
  skills = sorted((root.claude_dir / "skills").rglob("*.md"))
  docs = [root.claude_md] if root.claude_md.is_file() else []
  return docs + rule_files(root) + skills


def reference_candidates(text: str) -> list[str]:
  """Backticked spans that look like checkout-relative repo paths.

  A candidate contains ``/`` and ends in a file extension or ``/``; spans
  with placeholders, globs, spaces, absolute or parent paths, URLs or
  home-relative paths are not exist-checkable and are skipped. Line
  suffixes (``:12``, ``:12-20``), pytest ids (``::test``) and anchors are
  dropped.

  Args:
    text (str): Markdown body (fenced blocks are ignored).

  Returns:
    list[str]: Unique candidate paths in order.
  """
  out = []
  for span in _SPAN_RE.findall(_FENCE_RE.sub("", text)):
    ref = span.strip()
    while _LINE_SUFFIX_RE.search(ref):
      ref = _LINE_SUFFIX_RE.sub("", ref)
    if ref.startswith("./"):
      ref = ref[2:]
    if not _REF_RE.fullmatch(ref) or ref.startswith(("../", ".../")):
      continue
    if "/" not in ref or ref.startswith(UNCHECKED_REF_PREFIXES):
      continue
    if ref not in out:
      out.append(ref)
  return out


def reference_issues(root: ConfigRoot) -> dict[str, str]:
  """Backticked repo paths in config Markdown that do not exist.

  Rule prose often names paths relative to a package directory, so a
  reference resolves against the checkout root, the referring file's final
  directory, or one of ``REFERENCE_BASES``; a leading ``HPCPerfStats/``
  (the checkout's own name) is dropped.

  Returns:
    dict[str, str]: ``"<file> :: <ref>"`` -> problem.
  """
  finals = final_files(root)
  missing: dict[str, list[str]] = {}
  for path in _doc_files(root):
    rel = final_rel(root, path)
    _raw, body = split_frontmatter(path.read_text(encoding="utf-8"))
    bases = ("", os.path.dirname(rel), *REFERENCE_BASES)
    for ref in reference_candidates(body):
      local = ref.removeprefix("HPCPerfStats/")
      tries = [os.path.normpath(os.path.join(b, local)) for b in bases]
      if not any(final_exists(root, t, finals) for t in tries):
        missing[f"{rel} :: {ref}"] = tries
  # A gitignored path (build output, per-developer file) may be absent,
  # as it is in every fresh clone.
  ignored = _gitignored(
    root.checkout, {t for ts in missing.values() for t in ts}
  )
  return {
    key: "referenced path does not exist"
    for key, tries in missing.items()
    if not ignored & set(tries)
  }


def _gitignored(checkout: Path, rels: set[str]) -> set[str]:
  """The subset of ``rels`` that the checkout's ignore rules match.

  Each path is also asked with a trailing ``/``: a directory pattern such
  as ``out/`` only matches a path git knows is a directory, and an absent
  build directory is exactly what is being asked about.
  """
  if not rels:
    return set()
  proc = subprocess.run(
    (
      "git",
      "-c",
      "core.ignorecase=false",
      "check-ignore",
      "--no-index",
      "--stdin",
    ),
    cwd=checkout,
    input="\n".join(sorted(rels | {r + "/" for r in rels})),
    capture_output=True,
    text=True,
    check=False,
  )
  return {p.rstrip("/") for p in proc.stdout.split()} & rels


def import_issues(root: ConfigRoot) -> dict[str, str]:
  """``@`` import lines that do not resolve from the file's final location.

  Returns:
    dict[str, str]: ``"<file> :: @<import>"`` -> problem.
  """
  finals = final_files(root)
  out = {}
  for path in _doc_files(root):
    rel = final_rel(root, path)
    _raw, body = split_frontmatter(path.read_text(encoding="utf-8"))
    for ref in _IMPORT_LINE_RE.findall(_FENCE_RE.sub("", body)):
      if ref.startswith(("/", "~")):
        ok = Path(os.path.expanduser(ref)).is_file()
      else:
        target = os.path.normpath(os.path.join(os.path.dirname(rel), ref))
        ok = not target.startswith("../") and final_exists(root, target, finals)
      if not ok:
        out[f"{rel} :: @{ref}"] = "import does not resolve"
  return out


def submodule_dirs(checkout: Path) -> list[Path]:
  """Absolute paths of the submodules listed in ``.gitmodules``."""
  proc = subprocess.run(
    ("git", "config", "-f", ".gitmodules", "--get-regexp", r"\.path$"),
    cwd=checkout,
    capture_output=True,
    text=True,
    check=False,
  )
  return [
    checkout / line.split(None, 1)[1] for line in proc.stdout.splitlines()
  ]


def _inside(path: Path, dirs: list[Path]) -> bool:
  return any(path == d or d in path.parents for d in dirs)


def symlink_issues(root: ConfigRoot) -> list[str]:
  """Symlinks at or under the config directory, except links into a submodule.

  A vendored skill is a submodule under ``.claude/vendor/`` plus a relative
  link from ``.claude/skills/<name>`` to its skill folder (Claude Code loads
  only ``.claude/skills/<name>/SKILL.md``).
  """
  subs = submodule_dirs(root.checkout)
  out = [str(root.claude_dir)] if root.claude_dir.is_symlink() else []
  for dirpath, dirnames, filenames in os.walk(root.claude_dir):
    for name in dirnames + filenames:
      p = Path(dirpath, name)
      if p.is_symlink() and not _inside(p.resolve(), subs):
        out.append(str(p))
  return sorted(out)


def single_dir_issues(root: ConfigRoot) -> list[str]:
  """Problems with "one ``.claude/`` and ``CLAUDE.md``, at the checkout root".

  Returns:
    list[str]: Extra or missing config locations.
  """
  out = []
  if not (root.checkout / ".claude").is_dir():
    out.append(".claude/ missing at the checkout root")
  if not (root.checkout / "CLAUDE.md").is_file():
    out.append("CLAUDE.md missing at the checkout root")
  proc = subprocess.run(
    ("git", "ls-files", "--cached", "--others", "--exclude-standard"),
    cwd=root.checkout,
    capture_output=True,
    text=True,
    check=True,
  )
  for rel in proc.stdout.splitlines():
    parts = rel.split("/")
    if "/" in rel and (parts[-1] == "CLAUDE.md" or ".claude" in parts[1:-1]):
      out.append(f"nested config: {rel}")
  ws = root.checkout.parent
  out += [
    f"workspace root has {n}"
    for n in (".claude", "CLAUDE.md")
    if (ws / n).exists()
  ]
  return out


def _bad_allow(entry: str) -> bool:
  """True for a wildcard, shell-wide or network ``permissions.allow`` rule."""
  if re.fullmatch(r"(\*|Bash|WebFetch|WebSearch)(\(\*?\))?", entry):
    return True
  if entry.startswith(("WebFetch", "WebSearch", "Bash(*")):
    return True
  return bool(re.search(r"\b(curl|wget|sh -c|bash -c|eval)\b", entry))


def settings_issues(root: ConfigRoot) -> list[str]:
  """Unsafe content in the project ``settings.json``.

  Forbidden: ``env``, ``apiKeyHelper``, ``disableAllHooks``, wildcard or
  network ``allow`` rules, and any hook that is not exec-form ``python3``
  on a file in ``.claude/hooks/``.

  Returns:
    list[str]: One line per problem.
  """
  settings_path = root.claude_dir / "settings.json"
  data = json.loads(settings_path.read_text(encoding="utf-8"))
  out = [f"forbidden key {k}" for k in FORBIDDEN_SETTINGS if k in data]
  for entry in data.get("permissions", {}).get("allow", []):
    if _bad_allow(entry):
      out.append(f"unsafe allow rule {entry!r}")
  for event, groups in data.get("hooks", {}).items():
    for group in groups:
      for hook in group.get("hooks", []):
        args = hook.get("args") or []
        script = args[0] if args else ""
        name = script[len(HOOK_ARG_PREFIX) :]
        ok = (
          hook.get("type") == "command"
          and hook.get("command") == "python3"
          and script.startswith(HOOK_ARG_PREFIX)
          and "/" not in name
          and (root.claude_dir / "hooks" / name).is_file()
        )
        if not ok:
          out.append(
            f"{event}: hook not exec-form python3 on a hook file: {hook}"
          )
  return out


def hook_import_issues(root: ConfigRoot) -> list[str]:
  """Imports in ``hooks/*.py`` outside the stdlib and sibling modules."""
  hooks = sorted((root.claude_dir / "hooks").glob("*.py"))
  allowed = set(sys.stdlib_module_names) | {p.stem for p in hooks}
  out = []
  for path in hooks:
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    for node in ast.walk(tree):
      if isinstance(node, ast.Import):
        names = [a.name for a in node.names]
      elif isinstance(node, ast.ImportFrom):
        names = ["." * node.level + (node.module or "")]
      else:
        continue
      out += [
        f"{path.name}:{node.lineno} imports {n}"
        for n in names
        if n.split(".")[0] not in allowed
      ]
  return out


def always_on_lines(root: ConfigRoot) -> int:
  """Lines of ``CLAUDE.md`` plus every rule without ``paths:``."""
  paths = [root.claude_md] + [
    p
    for p in rule_files(root)
    if rule_name(root, p) in rules_without_paths(root)
  ]
  return sum(len(p.read_text(encoding="utf-8").splitlines()) for p in paths)


def large_rules(root: ConfigRoot) -> dict[str, int]:
  """Rules over ``RULE_SIZE_LIMIT`` bytes, final path -> size."""
  sizes = {final_rel(root, p): p.stat().st_size for p in rule_files(root)}
  return {rel: n for rel, n in sizes.items() if n > RULE_SIZE_LIMIT}


def skill_issues(root: ConfigRoot) -> dict[str, str]:
  """Skills over the line limit or the description + when_to_use limit."""
  out = {}
  for path in skill_files(root):
    text = path.read_text(encoding="utf-8")
    problems = []
    if len(text.splitlines()) > SKILL_MAX_LINES:
      problems.append(f"{len(text.splitlines())} lines > {SKILL_MAX_LINES}")
    data, _err = parse_frontmatter(path)
    data = data or {}
    desc = len(str(data.get("description") or "")) + len(
      str(data.get("when_to_use") or "")
    )
    if desc > SKILL_DESC_MAX:
      problems.append(f"description+when_to_use {desc} > {SKILL_DESC_MAX}")
    if problems:
      out[final_rel(root, path)] = "; ".join(problems)
  return out


def _unexpected(found: Iterable[str], allowed: Iterable[str]) -> list[str]:
  """Items found that are not in the known/allowed set, sorted."""
  return sorted(set(found) - set(allowed))


@pytest.fixture(scope="module")
def root() -> ConfigRoot:
  """The config root the tests check."""
  return config_root()


@pytest.fixture(scope="module")
def globs_now(root: ConfigRoot) -> dict[str, str]:
  """Glob issues of the config root, computed once (the scan is slow)."""
  return glob_issues(root, candidate_files(root))


def test_frontmatter_yaml_parses(root: ConfigRoot) -> None:
  """Rule frontmatter parses with ``yaml.safe_load`` and holds only paths."""
  bad = frontmatter_issues(root)
  new = _unexpected(bad, known.KNOWN_FRONTMATTER)
  assert not new, {k: bad[k] for k in new}


def test_no_paths_only_for_always_on_list(root: ConfigRoot) -> None:
  """Rules without ``paths:`` are exactly the container always-on rules."""
  assert rules_without_paths(root) == ALWAYS_ON_RULES


def test_rule_paths_match_files(globs_now: dict[str, str]) -> None:
  """Every ``paths:`` glob matches a git-visible file or synthetic path."""
  assert not _unexpected(globs_now, known.KNOWN_GLOBS)


def test_rule_references_exist(root: ConfigRoot) -> None:
  """Backticked repo paths in CLAUDE.md, rules and skills exist."""
  assert not _unexpected(reference_issues(root), known.KNOWN_REFERENCES)


def test_rule_imports_resolve(root: ConfigRoot) -> None:
  """Every ``@`` import resolves from the importing file's final location."""
  assert not _unexpected(import_issues(root), known.KNOWN_IMPORTS)


def test_no_symlinks_under_claude(root: ConfigRoot) -> None:
  """The config directory is real directories and files only."""
  assert not symlink_issues(root)


def test_gitignored_reference_may_be_absent(tmp_path: Path) -> None:
  """Regression: rule references to build outputs failed in a fresh clone.

  ``out/``, the static frontend build and per-developer files exist only
  after a build or local setup; a gitignored path counts as resolvable,
  a tracked-but-missing path still does not.
  """
  subprocess.run(("git", "init", "-q"), cwd=tmp_path, check=True)
  (tmp_path / ".gitignore").write_text("out/\n.claude/settings.local.json\n")
  got = _gitignored(
    tmp_path, {"out", "out/x.js", ".claude/settings.local.json", "src/a.ts"}
  )
  assert got == {"out", "out/x.js", ".claude/settings.local.json"}


def test_symlink_allowed_only_into_submodule(tmp_path: Path) -> None:
  """Regression: vendored multi-skill repos are a submodule plus a skill link.

  A link into a ``.gitmodules`` path is allowed; any other link under the
  config dir is still reported.
  """
  subprocess.run(("git", "init", "-q"), cwd=tmp_path, check=True)
  (tmp_path / ".gitmodules").write_text(
    '[submodule "v"]\n\tpath = vendor/v\n\turl = https://example.invalid/v\n'
  )
  (tmp_path / "vendor/v/skills/s").mkdir(parents=True)
  (tmp_path / "elsewhere").mkdir()
  skills = tmp_path / ".claude/skills"
  skills.mkdir(parents=True)
  (skills / "s").symlink_to("../../vendor/v/skills/s")
  (skills / "bad").symlink_to("../../elsewhere")
  fake = SimpleNamespace(checkout=tmp_path, claude_dir=tmp_path / ".claude")
  assert symlink_issues(fake) == [str(skills / "bad")]


def test_submodules_live_under_claude_vendor(root: ConfigRoot) -> None:
  """Regression: a submodule under ``.claude/skills/`` loaded as a plugin.

  ``awesome-agent-skills`` ships ``.claude-plugin/plugin.json``; placed under
  ``.claude/skills/`` it made Claude Code load all of its ~45 skills in every
  session. Dev-environment submodules live in ``.claude/vendor/`` and reach
  ``.claude/skills/<name>`` only through a link.
  """
  vendor = root.checkout / ".claude" / "vendor"
  subs = submodule_dirs(root.checkout)
  assert subs
  assert [d for d in subs if d.parent != vendor] == []


def test_config_files_not_gitignored(root: ConfigRoot) -> None:
  """Every config file on disk is committable (no ``.gitignore`` hit).

  Regression: the repo-wide ``lib/`` ignore silently dropped the vendored
  unlazy skill's ``scripts/lib/*.mjs`` from the commit, so every clone got
  the skill without its library. The per-developer settings, the hook
  ledger (``.claude/state/``) and Claude Code's scheduler lock
  (``scheduled_tasks.lock``, held by a live session that created a cron) are
  gitignored on purpose and stay out.
  """
  subs = submodule_dirs(root.checkout)
  local = tuple(root.claude_dir / name for name in CLAUDE_RUNTIME_LOCAL)
  files = [
    p.relative_to(root.checkout).as_posix()
    for p in root.claude_dir.rglob("*")
    if p.is_file()
    and not {"__pycache__", ".ruff_cache"} & set(p.parts)
    and not _inside(p, subs)
    and not any(p.is_relative_to(q) for q in local)
  ]
  proc = subprocess.run(
    ["git", "check-ignore", "--no-index", "--stdin"],
    cwd=root.checkout,
    input="\n".join(files),
    capture_output=True,
    text=True,
    check=False,
  )
  assert not proc.stdout.split(), proc.stdout


def test_claude_runtime_local_files_are_gitignored() -> None:
  """Every runtime path the config check exempts is gitignored by the repo.

  An exemption for a path the repo would commit would hide a real config
  file, so each one must stay ignored.
  """
  paths = [f".claude/{name}" for name in CLAUDE_RUNTIME_LOCAL]
  proc = subprocess.run(
    ["git", "check-ignore", "--no-index", "--stdin"],
    cwd=_CHECKOUT,
    input="\n".join(paths),
    capture_output=True,
    text=True,
    check=False,
  )
  assert sorted(proc.stdout.split()) == sorted(paths), proc.stdout


def test_single_claude_dir(root: ConfigRoot) -> None:
  """After the cut-over: one ``.claude/`` and ``CLAUDE.md``, at the root."""
  if root.staged is not None:
    pytest.skip("before the cut-over: the staged tree is not in place yet")
  assert not single_dir_issues(root)


def test_project_settings_safe(root: ConfigRoot) -> None:
  """Project settings hold no secrets hooks and no broad allow rules."""
  assert not settings_issues(root)


def test_hooks_stdlib_only(root: ConfigRoot) -> None:
  """Hook scripts import only the stdlib and each other."""
  assert not hook_import_issues(root)


def test_always_on_report(root: ConfigRoot) -> None:
  """Report always-on lines; fail only above an operator-set ceiling."""
  lines = always_on_lines(root)
  print(f"always-on lines (CLAUDE.md + rules without paths): {lines}")
  if known.ALWAYS_ON_CEILING is not None:
    assert lines <= known.ALWAYS_ON_CEILING


def test_rule_size_exceptions(root: ConfigRoot) -> None:
  """Rules over 20480 bytes are approved or known exceptions."""
  allowed = set(known.APPROVED_LARGE_RULES) | set(known.KNOWN_LARGE_RULES)
  big = large_rules(root)
  new = _unexpected(big, allowed)
  assert not new, {k: big[k] for k in new}


def test_skill_size_and_description(root: ConfigRoot) -> None:
  """SKILL.md within 500 lines and 1536 description characters."""
  bad = skill_issues(root)
  new = _unexpected(bad, known.KNOWN_SKILLS)
  assert not new, {k: bad[k] for k in new}


def test_known_sets_only_shrink(
  root: ConfigRoot, globs_now: dict[str, str]
) -> None:
  """Every known entry still fails; a fixed entry must be deleted."""
  current = {
    "KNOWN_LARGE_RULES": large_rules(root),
    "KNOWN_FRONTMATTER": frontmatter_issues(root),
    "KNOWN_GLOBS": globs_now,
    "KNOWN_REFERENCES": reference_issues(root),
    "KNOWN_IMPORTS": import_issues(root),
    "KNOWN_SKILLS": skill_issues(root),
  }
  stale = {
    name: sorted(set(getattr(known, name)) - set(found))
    for name, found in current.items()
  }
  assert not any(stale.values()), {k: v for k, v in stale.items() if v}
  for name in current:
    assert all(getattr(known, name).values()), f"{name}: empty reason"


def test_layout_negative_control(tmp_path: Path) -> None:
  """A planted bad rule is reported by the checker functions."""
  claude = tmp_path / ".claude"
  (claude / "rules").mkdir(parents=True)
  (claude / "hooks").mkdir()
  hook_rules = config_root().claude_dir / "hooks" / "hook_rules.py"
  (claude / "hooks" / "hook_rules.py").write_text(hook_rules.read_text())
  (claude / "rules" / "bad-yaml.md").write_text(
    '---\npaths: ["src/**\n---\n# Bad\n\nSee `src/missing.py`.\n'
  )
  (claude / "rules" / "no-match.md").write_text(
    '---\npaths:\n  - "nothing/**/*.zzz"\n---\n# No match\n\n@../../gone.md\n'
  )
  (claude / "rules" / "good.md").write_text(
    '---\npaths:\n  - "src/*.py"\n---\n# Good\n\nSee `src/a.py`.\n'
  )
  (tmp_path / "src").mkdir()
  (tmp_path / "src" / "a.py").write_text("")
  (tmp_path / "CLAUDE.md").write_text("# Planted\n")
  subprocess.run(("git", "init", "-q"), cwd=tmp_path, check=True)
  subprocess.run(("git", "add", "src/a.py"), cwd=tmp_path, check=True)
  planted = ConfigRoot(tmp_path, claude, tmp_path / "CLAUDE.md", None)

  bad_front = frontmatter_issues(planted)
  assert set(bad_front) == {".claude/rules/bad-yaml.md"}
  assert "unparseable" in bad_front[".claude/rules/bad-yaml.md"]
  assert rules_without_paths(planted) == {"bad-yaml"}
  assert set(glob_issues(planted, ["src/a.py"])) == {
    ".claude/rules/no-match.md :: nothing/**/*.zzz"
  }
  assert set(reference_issues(planted)) == {
    ".claude/rules/bad-yaml.md :: src/missing.py"
  }
  assert set(import_issues(planted)) == {
    ".claude/rules/no-match.md :: @../../gone.md"
  }


def test_chat_times_rule_names_the_local_timezone_source() -> None:
  """User directive 2026-12-07: chat times in the local timezone only.

  The always-on rule names no zone (the repo is public); it points at the
  ``## Local timezone`` section of the gitignored ``CLAUDE.local.md``,
  which the tracked example shows.
  """
  checkout = Path(__file__).resolve().parents[2]
  conduct = checkout / ".claude" / "rules" / "shared" / "agent-conduct.md"
  text = conduct.read_text(encoding="utf-8")
  assert "Times in chat are local" in text
  assert "`## Local timezone`" in text
  example = (checkout / "CLAUDE.local.md.example").read_text(encoding="utf-8")
  assert "## Local timezone (example)" in example

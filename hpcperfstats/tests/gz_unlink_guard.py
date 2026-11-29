"""Gate invariant helpers: no daily ``.tar.gz`` is removed outside the gate.

Every legacy daily ``YYYY-MM-DD.tar.gz`` may be the last copy of its members,
so exactly one function may remove one: ``unlink_legacy_gz_verified`` in
``sync_timedb_archive_helpers.py``. This module holds the two checks the gate
invariant tests share:

- ``scan_destructive_calls`` walks the package AST and lists every call that
  can remove, rename over or move a file, plus every subprocess argv literal
  that deletes (``rm``, ``zstd --rm``, ``find -delete``).
- ``install_runtime_guard`` patches the destructive ``os`` / ``shutil`` /
  ``pathlib`` functions so a call from package code whose target is a daily
  ``.tar.gz`` fails unless the gate is on the call stack.

Attributes:
  GATE_FUNCTION: Name of the only function allowed to unlink a daily gz.
  DAILY_GZ_RE: Basename pattern of a daily legacy gzip archive.
  PACKAGE_ROOT: ``hpcperfstats/`` package directory.
  DESTRUCTIVE_CALLS: Attribute call names the static scan records.
  SUBPROCESS_CALLS: Call names whose first argument is an argv.
  DELETE_ARGV_TOKENS: Argv tokens that delete a file.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

GATE_FUNCTION = "unlink_legacy_gz_verified"
DAILY_GZ_RE = re.compile(r"(^|/)\d{4}-\d{2}-\d{2}\.tar\.gz$")
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
DESTRUCTIVE_CALLS = {
  "os.remove",
  "os.unlink",
  "os.rename",
  "os.replace",
  "shutil.move",
  "shutil.rmtree",
  ".unlink",
}
SUBPROCESS_CALLS = {
  "subprocess.run",
  "subprocess.Popen",
  "subprocess.call",
  "subprocess.check_call",
  "subprocess.check_output",
  "run_subprocess_with_progress",
  "Popen",
}
DELETE_ARGV_TOKENS = {"rm", "--rm", "-delete", "unlink", "shred"}


class CallSite(NamedTuple):
  """One destructive call found by the static scan."""

  path: str
  function: str
  call: str
  target: str


def _call_name(func: ast.expr) -> str:
  if isinstance(func, ast.Attribute):
    if isinstance(func.value, ast.Name):
      return f"{func.value.id}.{func.attr}"
    return f".{func.attr}"
  if isinstance(func, ast.Name):
    return func.id
  return ""


def _suffix_is_not_gz(node: ast.expr) -> bool:
  """True when the expression is a string that provably ends in a non-gz name.

  ``f"{x}.tmp"``, ``x + ".lock"`` and ``"name.json"`` cannot name a daily
  ``.tar.gz``; anything else needs an allowlist entry.
  """
  if isinstance(node, ast.Constant) and isinstance(node.value, str):
    return not node.value.endswith(".gz")
  if isinstance(node, ast.JoinedStr) and node.values:
    last = node.values[-1]
    return (
      isinstance(last, ast.Constant)
      and isinstance(last.value, str)
      and bool(last.value)
      and not last.value.endswith(".gz")
    )
  if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
    return _suffix_is_not_gz(node.right)
  return False


def _targets(call: ast.Call, name: str) -> list[ast.expr]:
  if name == ".unlink":
    func = call.func
    return [func.value] if isinstance(func, ast.Attribute) else []
  if name in ("os.rename", "os.replace", "shutil.move"):
    return list(call.args[:2])
  return list(call.args[:1])


def _iter_package_files() -> Iterator[Path]:
  for path in sorted(PACKAGE_ROOT.rglob("*.py")):
    rel = path.relative_to(PACKAGE_ROOT).as_posix()
    if rel.startswith(("tests/", "site/frontend/")) or "/migrations/" in rel:
      continue
    if "/tests/" in rel or path.name == "conftest.py":
      continue
    yield path


def _walk_with_function(
  tree: ast.AST,
) -> Iterator[tuple[ast.AST, str]]:
  stack: list[tuple[ast.AST, str]] = [(tree, "<module>")]
  while stack:
    node, owner = stack.pop()
    for child in ast.iter_child_nodes(node):
      name = owner
      if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
        name = child.name if owner == "<module>" else f"{owner}.{child.name}"
      stack.append((child, name))
      yield child, name


def scan_destructive_calls() -> list[CallSite]:
  """List every destructive call in the package whose target may be a gz.

  Calls whose target provably ends in a non-gz suffix are left out.

  Returns:
    list[CallSite]: One row per call, sorted.
  """
  out: set[CallSite] = set()
  for path in _iter_package_files():
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    rel = path.relative_to(PACKAGE_ROOT).as_posix()
    for node, owner in _walk_with_function(tree):
      if not isinstance(node, ast.Call):
        continue
      name = _call_name(node.func)
      if name not in DESTRUCTIVE_CALLS:
        continue
      for target in _targets(node, name):
        if _suffix_is_not_gz(target):
          continue
        out.add(CallSite(rel, owner, name, ast.unparse(target)))
  return sorted(out)


def _argv_tokens(node: ast.expr) -> list[str]:
  if isinstance(node, (ast.List, ast.Tuple)):
    return [
      elt.value
      for elt in node.elts
      if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
    ]
  if isinstance(node, ast.Constant) and isinstance(node.value, str):
    return node.value.split()
  return []


def scan_delete_argv(source: str, filename: str = "<src>") -> list[str]:
  """Return ``file:line`` of subprocess argv literals that delete a file.

  Args:
    source (str): Python source text.
    filename (str): Label for the result rows.

  Returns:
    list[str]: Offending call locations.
  """
  hits = []
  for node in ast.walk(ast.parse(source, filename=filename)):
    if not isinstance(node, ast.Call) or not node.args:
      continue
    if _call_name(node.func) not in SUBPROCESS_CALLS:
      continue
    if DELETE_ARGV_TOKENS & set(_argv_tokens(node.args[0])):
      hits.append(f"{filename}:{node.lineno}")
  return hits


def scan_package_delete_argv() -> list[str]:
  """Run ``scan_delete_argv`` over every package module.

  Returns:
    list[str]: Offending call locations.
  """
  hits: list[str] = []
  for path in _iter_package_files():
    rel = path.relative_to(PACKAGE_ROOT).as_posix()
    hits.extend(scan_delete_argv(path.read_text(encoding="utf-8"), rel))
  return hits


def _is_daily_gz(target: Any) -> bool:
  try:
    text = os.fspath(target)
  except TypeError:
    return False
  if isinstance(text, bytes):
    text = text.decode(errors="replace")
  return bool(DAILY_GZ_RE.search(str(text)))


def _caller_is_package_code(frame: Any) -> bool:
  path = Path(frame.f_code.co_filename)
  try:
    rel = path.resolve().relative_to(PACKAGE_ROOT).as_posix()
  except ValueError:
    return False
  return not (rel.startswith("tests/") or "/tests/" in rel)


def _gate_on_stack(frame: Any) -> bool:
  while frame is not None:
    if frame.f_code.co_name == GATE_FUNCTION:
      return True
    frame = frame.f_back
  return False


def install_runtime_guard(
  monkeypatch: Any, violations: list[str]
) -> Callable[[], None]:
  """Patch destructive file functions to refuse an ungated daily gz target.

  Args:
    monkeypatch (Any): pytest ``monkeypatch`` fixture.
    violations (list[str]): Receives one row per refused call.

  Returns:
    Callable[[], None]: No-op placeholder (patches undo with monkeypatch).
  """

  def wrap(fn: Callable[..., Any], label: str, nargs: int) -> Callable:
    def guarded(*args: Any, **kwargs: Any) -> Any:
      caller = sys._getframe(1)
      targets = args[:nargs]
      if (
        any(_is_daily_gz(t) for t in targets)
        and _caller_is_package_code(caller)
        and not _gate_on_stack(caller)
      ):
        row = (
          f"{label}({', '.join(map(str, targets))}) from "
          f"{caller.f_code.co_filename}:{caller.f_lineno}"
        )
        violations.append(row)
        raise AssertionError(f"daily .tar.gz removed outside the gate: {row}")
      return fn(*args, **kwargs)

    return guarded

  for mod, attr, nargs in (
    (os, "remove", 1),
    (os, "unlink", 1),
    (os, "rename", 2),
    (os, "replace", 2),
    (shutil, "move", 2),
    (shutil, "rmtree", 1),
  ):
    monkeypatch.setattr(
      mod, attr, wrap(getattr(mod, attr), f"{mod.__name__}.{attr}", nargs)
    )
  orig_unlink = Path.unlink

  def path_unlink(self: Path, *args: Any, **kwargs: Any) -> Any:
    caller = sys._getframe(1)
    if (
      _is_daily_gz(self)
      and _caller_is_package_code(caller)
      and not _gate_on_stack(caller)
    ):
      row = f"Path.unlink({self}) from {caller.f_code.co_filename}"
      violations.append(row)
      raise AssertionError(f"daily .tar.gz removed outside the gate: {row}")
    return orig_unlink(self, *args, **kwargs)

  monkeypatch.setattr(Path, "unlink", path_unlink)
  return lambda: None

"""smoke_core collector_base.py and the facts collector stdin bundles.

The sync, listend and metrics facts collectors run in the pipeline container
as one stdin program each: ``facts_bundle <part>`` in
``tests/lib/deploy_smoke_common.sh`` joins ``collector_base.py`` (and, for
listend and metrics, ``readonly_db.py``) before the collector. These tests pin the
shared error sink, skip shape and capped JSON sidecar read, and that each
bundle is one valid program: no redefined names, no undefined names, its
doctests pass. The collectors' own tests load their bundle through
``bundle_source`` / ``load_bundle`` here, so the file list has one source.

Attributes:
  CHECKOUT (Path): Git checkout root.
  LIB (Path): The shared deploy smoke shell lib (``facts_bundle``).
  PARTS (tuple[str, ...]): Collector names ``facts_bundle`` accepts.
"""

from __future__ import annotations

import ast
import doctest
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from hpcperfstats.tests.sync_smoke_import import CHECKOUT_ROOT as CHECKOUT

# isort: off
# smoke_core resolves only after sync_smoke_import put tests/ on sys.path.
from smoke_core import collector_base as cb
# isort: on

LIB = CHECKOUT / "tests" / "lib" / "deploy_smoke_common.sh"
PARTS = ("sync", "listend", "metrics")


def _lib(script: str, part: str) -> subprocess.CompletedProcess:
  """Source the lib in bash from the checkout and run ``script`` with $1."""
  return subprocess.run(
    ["bash", "-c", f'source "{LIB}"\n{script}', "lib", part],
    cwd=CHECKOUT,
    capture_output=True,
    timeout=60,
    check=False,
  )


def bundle_files(part: str) -> list[Path]:
  """Return the files ``facts_bundle_files`` joins for ``part``, in order."""
  res = _lib(
    'facts_bundle_files "$1"\nprintf "%s\\n" "${FACTS_BUNDLE[@]}"', part
  )
  assert res.returncode == 0, res.stderr
  return [CHECKOUT / line for line in res.stdout.decode().splitlines()]


def bundle_source(part: str) -> bytes:
  """Return the exact stdin program the wrapper streams for ``part``."""
  res = _lib('facts_bundle "$1"', part)
  assert res.returncode == 0, res.stderr
  return res.stdout


def load_bundle(part: str) -> types.ModuleType:
  """Exec the ``part`` bundle as a module (the ``__main__`` guard not taken)."""
  module = types.ModuleType(f"{part}_facts_bundle")
  code = compile(bundle_source(part), f"<{part} facts bundle>", "exec")
  exec(code, module.__dict__)
  return module


def _top_level_bindings(tree: ast.Module) -> dict[str, str]:
  """Map each top-level name to its binding (``import mod:attr`` or kind)."""
  out: dict[str, str] = {}
  for node in tree.body:
    if isinstance(node, ast.Import):
      for alias in node.names:
        out[alias.asname or alias.name] = f"import {alias.name}"
    elif isinstance(node, ast.ImportFrom):
      for alias in node.names:
        out[alias.asname or alias.name] = f"import {node.module}:{alias.name}"
    elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
      out[node.name] = "def"
    elif isinstance(node, (ast.Assign, ast.AnnAssign)):
      targets = node.targets if isinstance(node, ast.Assign) else [node.target]
      for target in targets:
        if isinstance(target, ast.Name):
          out[target.id] = "assign"
  return out


def test_note_dedups_and_cuts_the_text() -> None:
  col = cb._Collector()
  col.note("a", "x" * 600)
  col.note("a", "x" * 700)
  col.note("b", ValueError("boom"))
  col.note("b", ValueError("boom"))
  assert col.errors == [
    {"section": "a", "error": "x" * 500},
    {"section": "b", "error": "ValueError: boom"},
  ]


def test_guard_returns_the_builder_result() -> None:
  col = cb._Collector()
  assert col.guard("a", lambda x, y: x + y, 1, 2) == 3
  assert col.errors == []


def test_guard_turns_an_error_into_a_noted_skip() -> None:
  col = cb._Collector()

  def boom() -> None:
    raise KeyError("k")

  assert col.guard("a", boom) == {"skipped": "error: KeyError"}
  assert col.errors == [{"section": "a", "error": "KeyError: 'k'"}]


def test_guard_turns_section_skipped_into_a_skip_without_error() -> None:
  col = cb._Collector()

  def stop() -> None:
    raise cb.SectionSkipped("db down")

  assert col.guard("a", stop) == {"skipped": "db down"}
  assert col.errors == []


def test_skipped_shape() -> None:
  assert cb._skipped("why") == {"skipped": "why"}


def test_read_capped_json_absent(tmp_path: Path) -> None:
  assert cb.read_capped_json(str(tmp_path / "x.json"), 10) == {
    "present": False,
    "mtime": None,
    "size": None,
    "record": None,
    "invalid": None,
  }


def test_read_capped_json_valid_up_to_the_cap(tmp_path: Path) -> None:
  path = tmp_path / "x.json"
  data = json.dumps({"state": "exited"})
  path.write_text(data)
  os.utime(path, (1796100000, 1796100000))
  assert cb.read_capped_json(str(path), len(data)) == {
    "present": True,
    "mtime": 1796100000.0,
    "size": len(data),
    "record": {"state": "exited"},
    "invalid": None,
  }


@pytest.mark.parametrize(
  ("data", "invalid"),
  [
    (b" " * 11, "over_cap size=11 cap=10"),
    (b"[1, 2]", "not_an_object"),
    (b"{nope", "unreadable: JSONDecodeError"),
    (b"\xff\xfe", "unreadable: UnicodeDecodeError"),
  ],
  ids=["over_cap", "not_an_object", "bad_json", "bad_utf8"],
)
def test_read_capped_json_invalid(
  tmp_path: Path, data: bytes, invalid: str
) -> None:
  path = tmp_path / "x.json"
  path.write_bytes(data)
  got = cb.read_capped_json(str(path), 10)
  assert got["present"] is True
  assert got["size"] == len(data)
  assert got["record"] is None
  assert got["invalid"] == invalid


def test_read_capped_json_unreadable_path(tmp_path: Path) -> None:
  got = cb.read_capped_json(str(tmp_path), 1 << 20)
  assert got["invalid"] == "unreadable: IsADirectoryError"


def test_facts_bundle_files_per_part() -> None:
  base = CHECKOUT / "tests" / "smoke_core" / "collector_base.py"
  readonly = CHECKOUT / "tests" / "smoke_core" / "readonly_db.py"

  def collector(part: str) -> Path:
    return CHECKOUT / "tests" / f"{part}_smoke" / "collect_facts.py"

  assert bundle_files("sync") == [base, collector("sync")]
  assert bundle_files("listend") == [base, readonly, collector("listend")]
  assert bundle_files("metrics") == [base, readonly, collector("metrics")]


def test_facts_bundle_refuses_another_part() -> None:
  assert _lib('facts_bundle_files "$1"', "site").returncode == 1
  res = _lib('facts_bundle "$1"', "site")
  assert res.returncode == 1
  assert res.stdout == b""


@pytest.mark.parametrize("part", PARTS)
def test_facts_bundle_streams_the_files_in_order(part: str) -> None:
  files = bundle_files(part)
  assert bundle_source(part) == b"".join(p.read_bytes() for p in files)
  assert all(p.read_bytes().endswith(b"\n") for p in files)


@pytest.mark.parametrize("part", PARTS)
def test_bundle_is_one_program_without_redefined_names(part: str) -> None:
  """Shared parts: stdlib-only imports, no __future__, no __main__ guard; a
  name bound in two files is the same import; the collector ends it."""
  files = bundle_files(part)
  seen: dict[str, tuple[str, str]] = {}
  for index, path in enumerate(files):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    last = index == len(files) - 1
    for node in tree.body:
      if isinstance(node, ast.ImportFrom):
        assert node.module != "__future__", path.name
        assert node.level == 0, path.name
        assert node.module.split(".")[0] in sys.stdlib_module_names, path
      elif isinstance(node, ast.Import):
        for alias in node.names:
          assert alias.name.split(".")[0] in sys.stdlib_module_names, path
    guards = [n for n in tree.body if isinstance(n, ast.If)]
    if last:
      assert [ast.unparse(g.test) for g in guards] == ["__name__ == '__main__'"]
    else:
      assert guards == [], path.name
    for name, binding in _top_level_bindings(tree).items():
      if name in seen:
        first_file, first = seen[name]
        assert binding.startswith("import ") and binding == first, (
          f"{path.name} redefines {name} of {first_file}"
        )
      else:
        seen[name] = (path.name, binding)
  compile(bundle_source(part), f"<{part} facts bundle>", "exec")


@pytest.mark.parametrize("part", PARTS)
def test_bundle_has_no_undefined_names(part: str) -> None:
  """The collectors' ``noqa: F821`` names all resolve inside the bundle."""
  ruff = shutil.which("ruff", path=os.path.dirname(sys.executable))
  if ruff is None:
    pytest.skip("ruff not installed next to the interpreter")
  res = subprocess.run(
    [ruff, "check", "--isolated", "--select", "F821", "-"],
    input=bundle_source(part),
    capture_output=True,
    cwd=CHECKOUT,
    timeout=60,
    check=False,
  )
  assert res.returncode == 0, res.stdout.decode()


@pytest.mark.parametrize("part", PARTS)
def test_bundle_doctests_pass(part: str) -> None:
  module = load_bundle(part)
  result = doctest.testmod(module, report=False)
  assert result.attempted > 0
  assert result.failed == 0, f"{part} bundle: {result}"


def test_collector_base_doctests_pass() -> None:
  result = doctest.testmod(cb, report=False)
  assert result.failed == 0, result

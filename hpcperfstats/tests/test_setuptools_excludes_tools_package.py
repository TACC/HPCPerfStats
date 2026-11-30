"""Regression: monorepo client package must not join the server distribution.

``hpcperfstats-tools/hpcperfstats_tools`` lives in-tree but remains a separate
installable package. Main ``pyproject.toml`` uses ``include = ["hpcperfstats*"]``
with namespace discovery, which yields ``hpcperfstats-tools`` and
``hpcperfstats-tools.hpcperfstats_tools`` unless excluded.
"""

from __future__ import annotations

import fnmatch
import tomllib
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _candidate_packages(repo_root: Path) -> list[str]:
  """Return top-level import names that look like setuptools packages.

  Args:
    repo_root (Path): Git checkout root containing ``pyproject.toml``.

  Returns:
    list[str]: Dotted package names under ``repo_root`` with ``__init__.py``.

  Examples:
    >>> isinstance(_candidate_packages(_REPO_ROOT), list)
    True
  """
  names: list[str] = []
  for init in repo_root.rglob("__init__.py"):
    rel = init.parent.relative_to(repo_root)
    if any(part.startswith(".") for part in rel.parts):
      continue
    names.append(".".join(rel.parts))
  return names


def _discovered(repo_root: Path) -> list[str]:
  """Return candidate names that pyproject ``packages.find`` keeps.

  Setuptools matches dotted names with ``fnmatchcase``; namespace discovery
  also yields every parent directory, hyphenated ones included.

  Args:
    repo_root (Path): Git checkout root containing ``pyproject.toml``.

  Returns:
    list[str]: Candidate names matching include and no exclude pattern.

  Examples:
    >>> "hpcperfstats" in _discovered(_REPO_ROOT)
    True
  """
  data = tomllib.loads((repo_root / "pyproject.toml").read_text("utf-8"))
  find = data["tool"]["setuptools"]["packages"]["find"]
  names = set()
  for name in _candidate_packages(repo_root):
    parts = name.split(".")
    names.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
  return [
    name
    for name in sorted(names)
    if any(fnmatch.fnmatchcase(name, pat) for pat in find["include"])
    and not any(fnmatch.fnmatchcase(name, pat) for pat in find["exclude"])
  ]


def test_include_glob_matches_the_hyphenated_tools_directory() -> None:
  """Prove the include glob alone would absorb the client tree."""
  tools_pkg = _REPO_ROOT / "hpcperfstats-tools" / "hpcperfstats_tools"
  assert (tools_pkg / "__init__.py").is_file()
  assert fnmatch.fnmatchcase(
    "hpcperfstats-tools.hpcperfstats_tools", "hpcperfstats*"
  )


def test_pyproject_find_omits_the_tools_tree() -> None:
  """Discovery with the pyproject patterns ships nothing from hpcperfstats-tools/."""
  found = _discovered(_REPO_ROOT)
  assert not [name for name in found if name.startswith("hpcperfstats-tools")]
  assert "hpcperfstats" in found

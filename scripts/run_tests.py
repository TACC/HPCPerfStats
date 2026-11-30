#!/usr/bin/env python3
"""
Test runner for hpcperfstats. Runs pytest over the package.

Use --no-django to deselect the ``compose_db`` tests that need the default
PostgreSQL database (marked by ``hpcperfstats/conftest.py``); everything
else, including ``django_db(databases=[])`` mock tests, still runs.

Use --doctest to run the docstring Examples of every in-scope product
module (the ``scripts/python_def_inventory.py`` scope); examples that need
a live database, Valkey or daemon carry ``# doctest: +SKIP``.

Attributes:
  _root: Checkout directory that holds ``pyproject.toml``; the runner
    changes into it so pytest picks up the repo settings.
  DOCTEST_ROOTS: Checkout-relative trees whose in-scope modules the
    --doctest mode collects.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

# Run from directory containing pyproject.toml.
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(_root)
if _root not in sys.path:
  sys.path.insert(0, _root)

DOCTEST_ROOTS = (
  "hpcperfstats",
  "scripts",
  "services-conf",
  "hpcperfstats-tools/hpcperfstats_tools",
)


def doctest_module_paths() -> list[str]:
  """
  List the product modules whose docstring Examples --doctest runs.

  Scope matches the docstring inventory gate: tests, migrations, Codon
  compile units, ``docs`` scratch and vendored trees are left out.

  Returns:
    list[str]: Sorted checkout-relative ``.py`` paths.

  Examples:
    >>> paths = doctest_module_paths()
    >>> "hpcperfstats/dbload/sync_timedb.py" in paths
    True
    >>> any("/migrations/" in p or "/tests/" in p for p in paths)
    False
  """
  spec = importlib.util.spec_from_file_location(
    "python_def_inventory",
    os.path.join(_root, "scripts", "python_def_inventory.py"),
  )
  assert spec and spec.loader
  inventory = importlib.util.module_from_spec(spec)
  # dataclasses resolve annotations through sys.modules[cls.__module__].
  sys.modules[spec.name] = inventory
  spec.loader.exec_module(inventory)
  root = Path(_root)
  paths = []
  for top in DOCTEST_ROOTS:
    base = root / top
    for path in inventory.iter_python_files(base):
      if inventory.exclusion_reason_for_path(path.relative_to(root)) is None:
        paths.append(path.relative_to(root).as_posix())
  return sorted(paths)


def main() -> int:
  """
  Run pytest, optionally deselecting tests that need the default database.

  ``--no-django`` and ``--doctest`` are consumed here; every other
  argument goes to pytest.

  Returns:
    int: pytest exit code.

  Examples:
    >>> main()  # doctest: +SKIP
  """
  import pytest

  args = list(sys.argv[1:])
  if "--doctest" in args:
    args.remove("--doctest")
    # Explicit paths bypass python_files; blank the function and class
    # patterns so product views named test_* are not collected as tests.
    args = [
      "--doctest-modules",
      "-q",
      "-o",
      "python_functions=",
      "-o",
      "python_classes=",
      *args,
      *doctest_module_paths(),
    ]
  elif "--no-django" in args:
    args.remove("--no-django")
    args = ["-m", "not compose_db", "-q"] + (args or ["hpcperfstats"])
  else:
    args = args or ["-v", "hpcperfstats"]
  return pytest.main(args)


if __name__ == "__main__":
  sys.exit(main())

"""Make the smoke harness packages importable from host tests.

The harness lives in ``tests/sync_smoke/`` and the shared core in
``tests/smoke_core/`` (both bind-mounted read-only into the analyzer
container); host tests import this module first so that ``import
sync_smoke`` and ``import smoke_core`` resolve to the checkout copies.

Attributes:
  CHECKOUT_ROOT (Path): Git checkout root.
  HARNESS_PARENT (Path): ``<checkout>/tests``, inserted on ``sys.path``.
  FIXTURES_DIR (Path): ``tests/sync_smoke/fixtures``.
"""

from __future__ import annotations

import sys
from pathlib import Path

CHECKOUT_ROOT = Path(__file__).resolve().parents[2]
HARNESS_PARENT = CHECKOUT_ROOT / "tests"
FIXTURES_DIR = HARNESS_PARENT / "sync_smoke" / "fixtures"

if str(HARNESS_PARENT) not in sys.path:
  sys.path.insert(0, str(HARNESS_PARENT))


def fixture_lines(name: str) -> list[str]:
  """Return the lines of one fixture log under ``FIXTURES_DIR``.

  Args:
    name (str): File name inside ``tests/sync_smoke/fixtures``.

  Returns:
    list[str]: Lines with their line endings kept.

  Examples:
    >>> fixture_lines("hpcperfstats02_window.log")[0][:4]
    '2026'
  """
  with (FIXTURES_DIR / name).open(encoding="utf-8", newline="") as fh:
    return fh.readlines()

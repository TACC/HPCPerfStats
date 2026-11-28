"""
Location of the update_metrics golden corpus (kept outside git).

The golden parity tests, ``scripts/metrics_golden_corpus.py`` and
``tests/run_dev_container_pytest.sh`` share one rule: the
``HPCPERFSTATS_METRICS_GOLDEN_DIR`` environment variable, else
``/data/user/<user>/hpcperfstats-metrics-golden`` for the current user.

Attributes:
  GOLDEN_DIR_ENV: Environment variable that overrides the corpus directory.
"""

from __future__ import annotations

import getpass
import os
from pathlib import Path

GOLDEN_DIR_ENV = "HPCPERFSTATS_METRICS_GOLDEN_DIR"


def metrics_golden_dir() -> Path:
  """
  Resolve the golden corpus directory (not checked or created).

  Returns:
    Path: ``$HPCPERFSTATS_METRICS_GOLDEN_DIR`` when set and non-blank,
    else ``/data/user/<user>/hpcperfstats-metrics-golden``.

  Examples:
    >>> os.environ[GOLDEN_DIR_ENV] = "/tmp/golden"
    >>> str(metrics_golden_dir())
    '/tmp/golden'
    >>> del os.environ[GOLDEN_DIR_ENV]
  """
  env = os.environ.get(GOLDEN_DIR_ENV, "").strip()
  if env:
    return Path(env)
  return Path("/data/user") / getpass.getuser() / "hpcperfstats-metrics-golden"

"""``python3 -m listend_smoke.analyze``: grade one listend smoke tier.

The shared driver (``smoke_core.analyze``) reads ``<tier dir>/pipeline.log``
and ``facts.json`` (plus the previous tier's ``summary.json`` /
``facts.json``), runs the tier's ``LISTEND-*`` checks, applies this host's
acknowledge list (``acknowledged.json``), ``KNOWN_ISSUES`` and the
component coverage gate, and writes ``summary.json``, ``report.json`` and
``report.md``. The last stdout line is
``listend-smoke: exit=<n> report=<tier dir>/report.json``; the process
exits with the same code (0 ok, 1 warn/skipped, 2 fail, 3 harness).

This module binds the check context to the tier dir (``context_for``), so
the checks also read the wrapper's ``rabbitmq_queues.txt`` capture and the
rabbitmq-watcher lines of ``pipeline.log``.

Runs in a one-shot container on the pipeline image (``--network none``,
harness bind-mounted read-only), stdlib only, no Django.

Attributes:
  ANALYZER (DaemonAnalyzer): listend wiring of the shared driver.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
from pathlib import Path

from smoke_core import analyze as core

from listend_smoke import checks as K, components as C
from listend_smoke.profile import PROFILE

ANALYZER = core.DaemonAnalyzer(
  profile=PROFILE,
  prog="python3 -m listend_smoke.analyze",
  checks=K.CHECKS,
  context_class=K.ListendContext,
  restart_slack_s=C.RESTART_START_SLACK_S,
  summary_extra=K.summary_extra,
  too_early=K.too_early,
)


def _tier_dir(argv: list[str]) -> Path | None:
  """Return the ``--tier-dir`` value of ``argv`` without validating the rest.

  Args:
    argv (list[str]): Analyzer arguments.

  Returns:
    Path | None: The tier dir, or None when absent.

  Examples:
    >>> _tier_dir(["--tier", "t0", "--tier-dir", "/d"])
    PosixPath('/d')
  """
  p = argparse.ArgumentParser(add_help=False)
  p.add_argument("--tier-dir", type=Path, default=None)
  return p.parse_known_args(argv)[0].tier_dir


def main(argv: list[str] | None = None) -> int:
  """Grade one listend tier with the shared driver.

  Args:
    argv (list[str] | None): Analyzer arguments; ``sys.argv[1:]`` when None.

  Returns:
    int: Report exit code (0, 1, 2 or 3).

  Examples:
    >>> main(["--tier", "t0", "--tier-dir", "/d"])  # doctest: +SKIP
    3
  """
  args = list(sys.argv[1:] if argv is None else argv)
  tier_dir = _tier_dir(args)
  analyzer = ANALYZER
  if tier_dir is not None:
    analyzer = dataclasses.replace(
      ANALYZER, context_class=K.context_for(tier_dir)
    )
  return core.main(args, analyzer)


if __name__ == "__main__":
  sys.exit(main())

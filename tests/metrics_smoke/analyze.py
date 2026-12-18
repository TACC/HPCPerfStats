"""``python3 -m metrics_smoke.analyze``: grade one update_metrics smoke tier.

The shared driver (``smoke_core.analyze``) reads ``<tier dir>/pipeline.log``
and ``facts.json`` (plus the previous tier's ``summary.json`` /
``facts.json``), runs the tier's ``METRICS-*`` checks, applies
``KNOWN_ISSUES``, this host's acknowledge list and the component coverage
gate, and writes ``summary.json``, ``report.json`` and ``report.md``. The
last stdout line is ``metrics-smoke: exit=<n> report=<tier dir>/report.json``;
the process exits with the same code (0 ok, 1 warn/skipped, 2 fail,
3 harness). This module adds the update_metrics wiring: the summary fields
the next tier reads and the components a short T0 cannot show yet.

Runs in a one-shot container on the pipeline image, stdlib only, no Django.

Attributes:
  ANALYZER (DaemonAnalyzer): update_metrics wiring of the shared driver.
"""

from __future__ import annotations

import sys
from typing import Any

from smoke_core import analyze as core

from metrics_smoke import checks as K, components as C
from metrics_smoke.profile import PROFILE


def summary_extra(ctx: K.TierContext) -> dict[str, Any]:
  """Return the update_metrics fields of ``summary.json``.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    dict[str, Any]: ``telemetry``, ``mode`` and the deploy's ``rollovers``.

  Examples:
    >>> summary_extra(K.TierContext("t0", [], None, 0.0, 1.0))["rollovers"]
    []
  """
  return {
    "telemetry": ctx.telemetry,
    "mode": ctx.mode,
    "rollovers": K.rollovers(ctx),
  }


def too_early(ctx: K.TierContext) -> dict[str, str]:
  """Return every component a T0 window is too short to show.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    dict[str, str]: Component name to the reason; empty once the window
    is long enough.

  Examples:
    >>> len(too_early(K.TierContext("t0", [], None, 0.0, 1.0))) > 0
    True
  """
  why = ctx.too_early
  return dict.fromkeys(C.COMPONENTS, why) if why else {}


def rate_extra(ctx: K.TierContext) -> dict[str, Any]:
  """Return the update_metrics gauges of ``summary.json`` ``rates``.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    dict[str, Any]: ``gauges``: ``fresh_coverage_pct`` and
    ``backfill_remaining`` (``trend_extra``) and ``readiness_not_ready``,
    the newest census ``readiness=`` ``proxy_nr`` plus ``strict_nr`` (None
    without a census or either count).

  Examples:
    >>> rate_extra(K.TierContext("t0", [], None, 0.0, 1.0))["gauges"][
    ...   "readiness_not_ready"
    ... ]
  """
  trend = K.trend_extra(ctx)
  ready = (
    K.kv_list(ctx.census[-1].tokens.get("readiness")) if ctx.census else {}
  )
  counts = [K.num(ready.get(k)) for k in ("proxy_nr", "strict_nr")]
  return {
    "gauges": {
      "fresh_coverage_pct": trend["fresh_coverage_pct"],
      "backfill_remaining": trend["backfill_remaining"],
      "readiness_not_ready": None if None in counts else sum(counts),
    }
  }


ANALYZER = core.DaemonAnalyzer(
  profile=PROFILE,
  prog="python3 -m metrics_smoke.analyze",
  checks=K.CHECKS,
  context_class=K.TierContext,
  restart_slack_s=C.RESTART_START_SLACK_S,
  summary_extra=summary_extra,
  too_early=too_early,
  trend_extra=K.trend_extra,
  rate_extra=rate_extra,
)


def main(argv: list[str] | None = None) -> int:
  """Grade one update_metrics tier with the shared driver.

  Args:
    argv (list[str] | None): Command-line arguments; ``sys.argv[1:]`` when
      None.

  Returns:
    int: Report exit code (0, 1, 2 or 3).

  Examples:
    >>> main(["--help"])  # doctest: +SKIP
    0
  """
  return core.main(argv, ANALYZER)


if __name__ == "__main__":
  sys.exit(main())

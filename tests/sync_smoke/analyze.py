"""``python3 -m sync_smoke analyze``: grade one sync_timedb smoke tier.

The shared driver (``smoke_core.analyze``) reads ``<tier dir>/pipeline.log``
and ``facts.json`` (plus the previous tier's ``summary.json`` /
``facts.json``), runs the tier's Group C checks, applies ``KNOWN_ISSUES``,
this host's acknowledge list (``acknowledged.json``) and the component
coverage gate, and writes ``summary.json``, ``report.json`` and
``report.md``. The last stdout line is
``sync-smoke: exit=<n> report=<tier dir>/report.json``; the process exits
with the same code (0 ok, 1 warn/skipped, 2 fail, 3 harness). This module
adds the sync_timedb wiring: the registry drift harness check and the
Group E summary and meta fields.

Runs in a one-shot container on the pipeline image (``--network none``,
harness bind-mounted read-only), stdlib only, no Django.

Attributes:
  ANALYZER (DaemonAnalyzer): sync_timedb wiring of the shared driver.
"""

from __future__ import annotations

from typing import Any

from site_smoke.finding import Finding
from smoke_core import analyze as core
from smoke_core.baseline import harness_finding

from sync_smoke import components as C, tiers as T
from sync_smoke.profile import PROFILE


def _registry_findings() -> list[Finding]:
  """Compare the registry mirrors with the installed code constants.

  Returns:
    list[Finding]: ``SYNC-HARNESS-REGISTRY`` warn when the module cannot
    be imported or drifted; empty when in sync.

  Examples:
    >>> isinstance(_registry_findings(), list)
    True
  """
  consts, why = C.live_constants()
  if consts is None:
    return [
      harness_finding(
        "SYNC-HARNESS-REGISTRY",
        "warn",
        f"sync_timedb_roles not importable ({why}); registry used as is",
      )
    ]
  drift = C.registry_drift(consts)
  if drift:
    return [
      harness_finding(
        "SYNC-HARNESS-REGISTRY",
        "warn",
        "component registry differs from the image: " + "; ".join(drift),
      )
    ]
  return []


def _summary_extra(ctx: T.TierContext) -> dict[str, Any]:
  """Return the sync fields of ``summary.json`` the next tier reads.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    dict[str, Any]: ``group_e`` and the window ``counts``.

  Examples:
    >>> _summary_extra(T.TierContext("t0", [], None, 0.0, 1.0))["group_e"]
    False
  """
  return {"group_e": ctx.group_e, "counts": T.window_counts(ctx)}


def _meta_extra(ctx: T.TierContext) -> dict[str, Any]:
  """Return the sync keys of the report meta.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    dict[str, Any]: Group E ``indicators`` and ``group_e``.

  Examples:
    >>> _meta_extra(T.TierContext("t0", [], None, 0.0, 1.0))["indicators"]
    {'E1': False, 'E2': False, 'E3': False, 'E4': False, 'E7': False}
  """
  return {"indicators": ctx.indicators, "group_e": ctx.group_e}


ANALYZER = core.DaemonAnalyzer(
  profile=PROFILE,
  prog="python3 -m sync_smoke analyze",
  checks=T.CHECKS,
  context_class=T.TierContext,
  restart_slack_s=C.RESTART_START_SLACK_S,
  harness_findings=_registry_findings,
  summary_extra=_summary_extra,
  meta_extra=_meta_extra,
  rate_extra=T.rate_extra,
  trend_tokens=(
    "total_ingested",
    "total_completed",
    "total_day_complete",
    "total_tar_delete",
    "total_dead_letter",
    "total_gate_skip",
    "total_ingest_handoff",
  ),
)


def main(argv: list[str] | None = None) -> int:
  """Grade one sync tier with the shared driver (``-m sync_smoke analyze``).

  Args:
    argv (list[str] | None): Arguments after ``analyze``.

  Returns:
    int: Report exit code (0, 1, 2 or 3).

  Examples:
    >>> main(
    ...   [
    ...     "--tier",
    ...     "t0",
    ...     "--tier-dir",
    ...     "/d",
    ...     "--deploy-id",
    ...     "x",
    ...     "--started-at",
    ...     "1",
    ...   ]
    ... )  # doctest: +SKIP
    3
  """
  return core.main(argv, ANALYZER)

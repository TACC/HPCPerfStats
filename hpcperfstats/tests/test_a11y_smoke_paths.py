"""Every axe smoke path must route to a real SPA view, not PageNotFound.

A path no view serves makes the compose axe scan audit the "Page not found"
shell instead of a page. This host-only guard checks each smoke path against
the slug heads ``parseMachineSlug`` accepts, parsed from
``machine-route-params.ts``.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.pipeline_e2e.test_a11y_axe_browser import _AXE_SMOKE_PATHS

_CHECKOUT = Path(__file__).resolve().parents[2]
_ROUTE_PARAMS_TS = (
  _CHECKOUT / "hpcperfstats/site/frontend/src/utils/machine-route-params.ts"
)


def _slug_heads(ts_source: str, segment_count: int) -> frozenset[str]:
  """Return the first-segment values ``parseMachineSlug`` maps to a view.

  Args:
    ts_source (str): Source of ``machine-route-params.ts``.
    segment_count (int): Slug length whose branch to read (1 or 2).

  Returns:
    frozenset[str]: Every ``head === "<value>"`` literal in the
    ``parts.length === <segment_count>`` branch.
  """
  branch = re.search(
    rf"parts\.length === {segment_count}\) \{{(.*?)\}} else if \(parts\.length",
    ts_source,
    re.S,
  )
  assert branch, f"parts.length === {segment_count} branch not found"
  return frozenset(re.findall(r'head === "([^"]+)"', branch.group(1)))


def _routes_to_view(path: str, ts_source: str) -> bool:
  """Return whether a ``/machine/...`` path resolves to a non-notFound view.

  Mirrors ``parseMachinePathname`` + ``parseMachineSlug`` for paths of up to
  two segments under ``/machine``.

  Args:
    path (str): Absolute SPA path such as ``/machine/jobs/``.
    ts_source (str): Source of ``machine-route-params.ts``.

  Returns:
    bool: True when the slug matches a view branch.
  """
  assert path.startswith("/machine"), path
  parts = [p for p in path[len("/machine") :].split("/") if p]
  assert len(parts) <= 2, f"extend this guard for 3-segment paths: {path}"
  return not parts or parts[0] in _slug_heads(ts_source, len(parts))


def test_axe_smoke_paths_all_route_to_real_views() -> None:
  """Each curated axe smoke path is served by a real view."""
  ts_source = _ROUTE_PARAMS_TS.read_text(encoding="utf-8")

  bad = [p for p in _AXE_SMOKE_PATHS if not _routes_to_view(p, ts_source)]

  assert not bad, f"smoke paths render PageNotFound: {bad}"
  assert "/machine/job_monitor/" in _AXE_SMOKE_PATHS
  assert "/machine/power_efficiency/" in _AXE_SMOKE_PATHS


def test_route_predicate_rejects_unknown_view_slugs() -> None:
  """Negative control: the predicate rejects ``/machine/home/``."""
  ts_source = _ROUTE_PARAMS_TS.read_text(encoding="utf-8")

  assert not _routes_to_view("/machine/home/", ts_source)
  assert not _routes_to_view("/machine/nope/x", ts_source)
  assert _routes_to_view("/machine/job/123/", ts_source)
  assert _routes_to_view("/machine/api-key", ts_source)

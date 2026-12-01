"""Playwright: load vendored axe-core; collect or assert on violations.

Attributes:
  AXE_MIN_JS (Path): Vendored axe-core bundle injected into pages.
  DEFAULT_AXE_TAGS (tuple[str, ...]): WCAG tag set ``collect_axe_violations``
    runs by default.
  _AXE_RUN_OPTIONS (dict[str, Any]): Default ``axe.run`` options for
    ``assert_no_serious_axe_violations``.
  _SERIOUS_IMPACTS (frozenset[str]): Impacts that fail the assert helper.
  _RUN_AXE_JS (str): Page function that runs ``axe.run`` on the document.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

AXE_MIN_JS = (
  Path(__file__).resolve().parent / "fixtures" / "axe-core" / "axe.min.js"
)

# JSON-serializable options for axe.run (WCAG 2.x + 2.1 AA tag set).
_AXE_RUN_OPTIONS: dict[str, Any] = {
  "runOnly": {
    "type": "tag",
    "values": ["wcag2a", "wcag2aa", "wcag21aa"],
  },
}

_SERIOUS_IMPACTS = frozenset({"critical", "serious"})

DEFAULT_AXE_TAGS: tuple[str, ...] = (
  "wcag2a",
  "wcag2aa",
  "wcag21aa",
  "wcag22aa",
)

_RUN_AXE_JS = """async (opts) => {
    return await axe.run(document, opts);
  }"""


def _has_axe(page) -> bool:
  """Return whether ``window.axe`` is already defined on the page.

  Args:
    page (playwright.sync_api.Page): Page to probe.

  Returns:
    bool: True when axe was injected earlier in this document.
  """
  return page.evaluate("() => typeof window.axe !== 'undefined'")


def _run_axe_violations(page, opts: dict[str, Any]) -> list[dict[str, Any]]:
  """Run ``axe.run`` on the document and return its violations list.

  Args:
    page (playwright.sync_api.Page): Page with axe already injected.
    opts (dict[str, Any]): JSON-serializable ``axe.run`` options.

  Returns:
    list[dict[str, Any]]: axe violation objects (``id``, ``impact``,
    ``help``, ``nodes`` with ``target`` selectors, ...); empty when clean.
  """
  result = page.evaluate(_RUN_AXE_JS, opts)
  return result.get("violations") or []


def collect_axe_violations(
  page,
  tags: tuple[str, ...] = DEFAULT_AXE_TAGS,
) -> list[dict[str, Any]]:
  """Run axe with the given WCAG tags and return every violation.

  Injects the vendored axe bundle by evaluating its source as a script
  through ``page.evaluate``. That goes through the DevTools protocol, so it
  works on pages whose Content-Security-Policy forbids inline scripts and
  ``eval`` (where ``add_script_tag`` is blocked), and the caller does not need
  ``bypass_csp``. Injection is skipped when ``window.axe`` already exists.

  Args:
    page (playwright.sync_api.Page): Loaded page to scan.
    tags (tuple[str, ...]): axe ``runOnly`` tag values; defaults to
      ``DEFAULT_AXE_TAGS``.

  Returns:
    list[dict[str, Any]]: axe violation objects of any impact, each with
    ``id``, ``impact``, ``help`` and ``nodes`` (whose ``target`` lists the
    offending selectors); empty when the page is clean.

  Raises:
    FileNotFoundError: When the vendored axe bundle is missing.

  Examples:
    >>> violations = collect_axe_violations(page)  # doctest: +SKIP
    >>> [v["id"] for v in violations]  # doctest: +SKIP
    ['image-alt']
  """
  if not AXE_MIN_JS.is_file():
    raise FileNotFoundError(f"Missing vendored axe-core: {AXE_MIN_JS}")
  if not _has_axe(page):
    page.evaluate(AXE_MIN_JS.read_text(encoding="utf-8"))
  return _run_axe_violations(
    page,
    {"runOnly": {"type": "tag", "values": list(tags)}},
  )


def inject_axe(page) -> None:
  """Ensure axe is defined on the page (loads vendored script once).

  ``add_script_tag(path=...)`` injects an inline ``<script>`` body. Pages that
  already carry a strict CSP without ``unsafe-inline`` (for example Django HTML
  404 responses) will block that injection. Callers probing synthetic documents
  should navigate to ``about:blank`` (no CSP) before ``set_content`` / inject.
  """
  if not AXE_MIN_JS.is_file():
    raise FileNotFoundError(f"Missing vendored axe-core: {AXE_MIN_JS}")
  if _has_axe(page):
    return
  page.add_script_tag(path=str(AXE_MIN_JS))


def assert_no_serious_axe_violations(
  page,
  *,
  wait_ms: int = 0,
  run_options: dict[str, Any] | None = None,
) -> None:
  """
  Run axe against document and fail pytest if any violation has impact
  serious or critical.
  """
  if wait_ms:
    page.wait_for_timeout(wait_ms)
  inject_axe(page)
  opts = run_options if run_options is not None else _AXE_RUN_OPTIONS
  violations = _run_axe_violations(page, opts)
  bad = [
    v for v in violations if (v.get("impact") or "").lower() in _SERIOUS_IMPACTS
  ]
  if not bad:
    return
  lines = []
  for v in bad:
    rule = v.get("id", "?")
    impact = v.get("impact", "?")
    help_txt = (v.get("help") or "").replace("\n", " ")
    nodes = v.get("nodes") or []
    targets = []
    for n in nodes[:3]:
      t = n.get("target")
      if isinstance(t, list):
        targets.append(", ".join(str(x) for x in t))
      elif t is not None:
        targets.append(str(t))
    tail = "; ".join(targets) if targets else "(no targets)"
    lines.append(f"  [{impact}] {rule} - {help_txt}")
    lines.append(f"    {tail}")
  msg = "axe found {} serious/critical violation(s):\n{}".format(
    len(bad),
    "\n".join(lines),
  )
  raise AssertionError(msg)

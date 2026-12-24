"""collect_axe_violations under an enforced strict CSP (headless Chromium).

The probe page is served by ``page.route`` fulfilment with a
``script-src 'self'`` policy (no ``unsafe-inline`` / ``unsafe-eval``), the
shape the deployed site sends. ``add_script_tag`` injection must be refused
there (positive control that the CSP is enforced) while
``collect_axe_violations`` still injects axe and reports violations,
including a WCAG 2.2 AA-only rule.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

# Django refuses DB work inside the running sync_playwright loop
# (SynchronousOnlyOperation): these tests open no connection, and ``browser``
# runs the session test-DB setup before the loop starts.
pytestmark = pytest.mark.django_db(databases=[])

from hpcperfstats.tests.playwright_axe import (  # noqa: E402
  AXE_MIN_JS,
  collect_axe_violations,
)

_PROBE_URL = "https://csp-probe.test/"
_STRICT_CSP = "script-src 'self'; object-src 'none'; base-uri 'none'"
# img without alt (image-alt), nameless button (button-name), and two
# abutting undersized buttons (target-size, tagged wcag22aa only).
_PROBE_HTML = """<!doctype html>
<html lang="en"><head><title>CSP axe probe</title></head>
<body><main><h1>Probe</h1>
<img src="pixel.png"><button id="nameless"></button>
<div><button class="tiny">a</button><button class="tiny">b</button></div>
</main>
<style>.tiny{width:10px;height:10px;padding:0;margin:0;border:0}</style>
</body></html>"""
_PRE_22_TAGS = ("wcag2a", "wcag2aa", "wcag21aa")


@pytest.fixture(scope="module")
def browser(request) -> Iterator[object]:
  """Launch headless Chromium once; skip when its binary is not installed.

  Args:
    request (pytest.FixtureRequest): Used to run pytest-django's session
      ``django_db_setup`` before the Playwright event loop exists.

  Yields:
    playwright.sync_api.Browser: Running Chromium browser.
  """
  request.getfixturevalue("django_db_setup")
  with sync_api.sync_playwright() as pw:
    try:
      launched = pw.chromium.launch()
    except sync_api.Error as exc:
      if "Executable doesn't exist" in str(exc):
        pytest.skip("Chromium binary missing (playwright install chromium)")
      raise
    yield launched
    launched.close()


@pytest.fixture
def csp_page(browser) -> Iterator[object]:
  """Open the probe page served with a strict CSP response header.

  Args:
    browser (playwright.sync_api.Browser): Module-scoped browser.

  Yields:
    playwright.sync_api.Page: Page loaded from ``_PROBE_URL``.
  """
  context = browser.new_context()
  page = context.new_page()
  # Fulfil every probe-origin request (pixel.png too) so nothing hits DNS.
  page.route(
    f"{_PROBE_URL}**",
    lambda route: route.fulfill(
      status=200,
      content_type="text/html",
      headers={"Content-Security-Policy": _STRICT_CSP},
      body=_PROBE_HTML,
    ),
  )
  resp = page.goto(_PROBE_URL)
  assert resp is not None
  assert resp.headers["content-security-policy"] == _STRICT_CSP
  yield page
  context.close()


def test_add_script_tag_injection_is_blocked_by_strict_csp(csp_page) -> None:
  """The CSP is really enforced: inline script-tag injection is refused."""
  with pytest.raises(sync_api.Error, match="Content Security Policy"):
    csp_page.add_script_tag(path=str(AXE_MIN_JS))
  assert csp_page.evaluate("() => typeof window.axe") == "undefined"


def test_collect_axe_violations_finds_known_violations_under_csp(
  csp_page,
) -> None:
  """axe is injected despite the CSP and reports the seeded violations."""
  violations = collect_axe_violations(csp_page)

  by_id = {v["id"]: v for v in violations}
  assert {"image-alt", "button-name", "target-size"} <= set(by_id)
  assert "wcag22aa" in by_id["target-size"]["tags"]
  assert by_id["image-alt"]["impact"] == "critical"
  assert by_id["image-alt"]["help"]
  assert [n["target"] for n in by_id["image-alt"]["nodes"]] == [["img"]]
  assert ["#nameless"] in [n["target"] for n in by_id["button-name"]["nodes"]]


def test_collect_axe_violations_tags_select_the_rule_set(csp_page) -> None:
  """Dropping wcag22aa drops target-size; axe is not re-injected."""
  assert "target-size" in {v["id"] for v in collect_axe_violations(csp_page)}
  csp_page.evaluate("() => { window.axe.__probeMarker = 1; }")

  ids = {v["id"] for v in collect_axe_violations(csp_page, _PRE_22_TAGS)}

  assert ids == {"image-alt", "button-name"}
  assert csp_page.evaluate("() => window.axe.__probeMarker") == 1

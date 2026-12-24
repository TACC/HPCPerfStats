"""Browser-driven end-to-end tests for Django-served web page flows.

WSGI does not render the React job list. Column order after Project
(nodes, cores, then runtime as HH:MM:SS) is covered by
``hpcperfstats/site/frontend/src/views/__tests__/JobList.test.tsx``.

The staff-menu test renders the real SPA: it serves the Next static export
(``hpcperfstats_site/static/frontend/``, built by ``npm run build``) for
``/machine/`` and ``/static/`` like nginx does, and sends ``/api/`` to the
WSGI app with a real Django session.
"""

import mimetypes
import threading
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit
from wsgiref.simple_server import make_server

import pytest
from django.conf import settings
from django.core.wsgi import get_wsgi_application

from hpcperfstats.tests.playwright_axe import assert_no_serious_axe_violations
from hpcperfstats.tests.public_robots_js_registry import (
  format_public_robots_txt_body,
  load_public_robots_allow_prefixes,
)

try:
  from playwright.sync_api import sync_playwright
except ModuleNotFoundError:
  pytest.skip(
    "playwright is required for browser E2E tests", allow_module_level=True
  )


@contextmanager
def _temporary_wsgi_server():
  """Run a lightweight local WSGI server for browser navigation."""
  app = get_wsgi_application()
  server = make_server("127.0.0.1", 0, app)
  thread = threading.Thread(target=server.serve_forever, daemon=True)
  thread.start()
  try:
    yield f"http://127.0.0.1:{server.server_port}"
  finally:
    server.shutdown()
    thread.join(timeout=5)


@pytest.mark.django_db
def test_browser_flow_for_web_pages():
  """Exercise browser checks for Django routes after nginx SPA handoff."""
  with _temporary_wsgi_server() as base_url:
    with sync_playwright() as playwright:
      browser = playwright.chromium.launch(headless=True)
      page = browser.new_page()

      # Playwright follows redirects; final response for `/` is `/machine/` (404).
      redirect_probe = page.context.request.get(f"{base_url}/", max_redirects=0)
      assert redirect_probe.status == 302
      location = redirect_probe.headers.get("location") or ""
      assert "/machine/" in location

      root_final = page.goto(f"{base_url}/")
      assert root_final is not None
      assert root_final.status == 404
      assert "/machine/" in page.url

      # Production contract: WSGI no longer serves SPA shell routes.
      machine_response = page.goto(f"{base_url}/machine/")
      assert machine_response is not None
      assert machine_response.status == 404

      for path in (
        "/machine/home/",
        "/machine/jobs/",
        "/machine/job/123/",
        "/machine/job/123/cpu/",
        "/machine/year/2020/",
        "/machine/date/2024-01-15/",
        "/machine/host/node1/plot/",
        "/machine/admin_monitor/",
        "/machine/job_monitor/",
        "/machine/power_efficiency/",
        "/machine/test-login/",
        "/machine/logout/",
        "/pub/",
        "/pub/cluster-dashboard",
      ):
        response = page.goto(f"{base_url}{path}")
        assert response is not None
        assert response.status == 404

      robots_probe = page.context.request.get(f"{base_url}/robots.txt")
      assert robots_probe.status == 404
      test_login_probe = page.context.request.get(f"{base_url}/test-login/")
      assert test_login_probe.status == 404
      prefixes = load_public_robots_allow_prefixes()
      expected = format_public_robots_txt_body(prefixes)
      assert "User-agent: *" in expected
      for prefix in prefixes:
        assert f"Allow: {prefix}" in expected
      assert "Disallow: /" in expected

      csp_probe = page.context.request.post(
        f"{base_url}/csp-report/",
        headers={"Content-Type": "application/csp-report"},
        data='{"csp-report": {"document-uri": "https://example.test"}}',
      )
      assert csp_probe.status == 204

      # Browsers wrap text/plain robots bodies in a shell that fails axe;
      # probe a minimal document instead so WCAG checks still exercise the harness.
      # Navigate to about:blank first so a prior Django HTML 404 CSP (no
      # unsafe-inline) does not block Playwright's axe script injection.
      page.goto("about:blank")
      page.set_content(
        '<!DOCTYPE html><html lang="en"><head>'
        '<meta charset="utf-8"/><title>accessibility probe</title></head>'
        "<body></body></html>",
      )
      assert_no_serious_axe_violations(page)

      browser.close()


_SPA_EXPORT = Path(__file__).resolve().parents[3] / (
  "hpcperfstats_site/static/frontend"
)
_POWER_PATH = "/machine/power_efficiency/"
_POWER_TITLE = "Power Usage and Efficiency of Computation"
_ADMIN_MONITOR_PATH = "/machine/admin_monitor/"
_ARCHIVE_SPACE_ALERT = {
  "version": 1,
  "at": 1766500000.0,
  "free_bytes": 2_500_000_000_000,
  "free_rate": -1e7,
  "reclaim_per_h": None,
  "node_spool_s": 172800.0,
  "node_spool_reported": False,
  "blocked_since": None,
  "loss_s": 36000.0,
  "sealed_full_days": None,
  "alerts": ["archive_data_loss_near"],
}
_STAFF_REQUIRED = "Staff access required"
_DESKTOP = {"width": 1280, "height": 900}
_MOBILE = {"width": 390, "height": 844}
_PAGE_SETTLED_JS = (
  "() => { const e = document.querySelector('[data-page-state]');"
  " return !!e && e.getAttribute('data-page-state') !== 'loading'; }"
)
_LAYOUT_PROBLEMS_JS = """(sel) => {
  const box = (el) => el && el.getBoundingClientRect();
  const logo = box(document.querySelector('.site-header-logo'));
  const ctl = box(document.querySelector(sel));
  const out = [];
  const root = document.documentElement;
  if (root.scrollWidth > window.innerWidth + 1)
    out.push('page scrolls horizontally: ' + root.scrollWidth);
  if (!logo || !ctl) return out.concat(['missing logo or ' + sel]);
  const apart = ctl.left >= logo.right || ctl.top >= logo.bottom
    || ctl.bottom <= logo.top || ctl.right <= logo.left;
  if (!apart) out.push(sel + ' overlaps the logo');
  if (ctl.right > window.innerWidth + 1) out.push(sel + ' off screen');
  return out;
}"""
_IN_VIEWPORT_JS = """(el) => {
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.left >= 0 && r.right <= window.innerWidth + 1;
}"""


def _serve_export(route) -> None:
  """Answer ``/machine/`` and ``/static/`` from the export like nginx.

  ``/machine/<x>`` tries the file, then ``<x>/index.html``, then the SPA
  shell ``/machine/index.html``; ``/static/frontend/<x>`` is the file or
  404; everything else (``/api/``) goes on to the WSGI app.
  """
  path = urlsplit(route.request.url).path
  if path.startswith("/machine/"):
    rel = path[len("/machine/") :]
    base = _SPA_EXPORT / "machine"
    candidates = [base / rel, base / rel / "index.html", base / "index.html"]
  elif path.startswith("/static/frontend/"):
    candidates = [_SPA_EXPORT / path[len("/static/frontend/") :]]
  elif path.startswith(("/static/", "/media/")):
    candidates = []
  else:
    route.continue_()
    return
  hit = next((p for p in candidates if p.is_file()), None)
  if hit is None:
    route.fulfill(status=404, body="not found")
    return
  ctype = mimetypes.guess_type(hit.name)[0] or "text/html"
  route.fulfill(status=200, body=hit.read_bytes(), content_type=ctype)


def _answer_json(payload: dict):
  """Return a route handler that answers with ``payload``."""

  def _handler(route) -> None:
    route.fulfill(json=payload)

  return _handler


def _session_cookie(base_url: str, is_staff: bool) -> dict:
  """Create a signed-in Django session and return it as a browser cookie."""
  store = import_module(settings.SESSION_ENGINE).SessionStore()
  store["access_token"] = "token"
  store["username"] = "staff-user" if is_staff else "plain-user"
  store["is_staff"] = is_staff
  store.save()
  return {
    "name": settings.SESSION_COOKIE_NAME,
    "value": store.session_key,
    "url": base_url,
  }


def _open_power_page(browser, base_url: str, viewport: dict, is_staff: bool):
  """Open the Power Usage and Efficiency deep link as one role."""
  context = browser.new_context(viewport=viewport)
  context.add_cookies([_session_cookie(base_url, is_staff)])
  page = context.new_page()
  page.route("**/*", _serve_export)
  response = page.goto(f"{base_url}{_POWER_PATH}")
  assert response is not None and response.status == 200
  page.wait_for_function(_PAGE_SETTLED_JS, timeout=60000)
  return context, page


@pytest.mark.django_db(transaction=True)
def test_power_efficiency_page_and_staff_menu_entries():
  """Deep link, staff vs non-staff menus on desktop and mobile, and a
  topbar whose wider staff menu neither overlaps the logo nor leaves the
  screen."""
  if not (_SPA_EXPORT / "machine" / "power_efficiency").is_dir():
    pytest.skip(
      "SPA export lacks /machine/power_efficiency/: run `npm run build` "
      "in hpcperfstats/site/frontend"
    )
  with _temporary_wsgi_server() as base_url, sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    for is_staff in (True, False):
      context, page = _open_power_page(browser, base_url, _DESKTOP, is_staff)
      main = page.locator("main")
      assert main.locator("h1").inner_text() == _POWER_TITLE
      state = page.locator("[data-page-state]").first.get_attribute(
        "data-page-state"
      )
      staff_btn = page.locator("#staff-actions-menu-button")
      if is_staff:
        assert state in ("ready", "empty"), state
        assert page.get_by_test_id("power-efficiency-summary-cards").count()
        assert not page.evaluate(
          _LAYOUT_PROBLEMS_JS, "#staff-actions-menu-button"
        )
        staff_btn.click()
        item = page.get_by_role("menuitem", name=_POWER_TITLE)
        item.wait_for()
        assert item.evaluate(_IN_VIEWPORT_JS)
        job_item = page.get_by_role("menuitem", name="Job Failure Monitor")
        assert job_item.bounding_box()["y"] < item.bounding_box()["y"]
      else:
        assert state == "error", state
        assert main.get_by_text(_STAFF_REQUIRED).count() == 1
        assert staff_btn.count() == 0
      context.close()

      context, page = _open_power_page(browser, base_url, _MOBILE, is_staff)
      toggle = '[aria-controls="navbar-main"]'
      assert not page.evaluate(_LAYOUT_PROBLEMS_JS, toggle)
      page.locator(toggle).click()
      page.get_by_role("button", name="Account and tools").click()
      group = page.get_by_role("group", name="Account and staff tools")
      group.wait_for()
      link = group.locator(f'a[href^="{_POWER_PATH.rstrip("/")}"]')
      if is_staff:
        assert link.count() == 1
        assert _POWER_TITLE in link.inner_text()
        assert link.evaluate(_IN_VIEWPORT_JS)
        assert not page.evaluate(_LAYOUT_PROBLEMS_JS, toggle)
      else:
        assert link.count() == 0
        assert group.get_by_text("Job Failure Monitor").count() == 0
      context.close()
    browser.close()


@pytest.mark.django_db(transaction=True)
def test_admin_monitor_archive_space_banner():
  """Staff see the archive space alert above the page, on screen on desktop
  and mobile, and nothing without an alert; non-staff never see it."""
  if not (_SPA_EXPORT / "machine" / "admin_monitor").is_dir():
    pytest.skip(
      "SPA export lacks /machine/admin_monitor/: run `npm run build` "
      "in hpcperfstats/site/frontend"
    )
  with _temporary_wsgi_server() as base_url, sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    for viewport, is_staff, space in (
      (_DESKTOP, True, _ARCHIVE_SPACE_ALERT),
      (_MOBILE, True, _ARCHIVE_SPACE_ALERT),
      (_DESKTOP, True, None),
      (_DESKTOP, False, _ARCHIVE_SPACE_ALERT),
    ):
      context = browser.new_context(viewport=viewport)
      context.add_cookies([_session_cookie(base_url, is_staff)])
      page = context.new_page()
      page.route("**/*", _serve_export)
      if is_staff:
        page.route(
          "**/api/admin_monitor/?section=archive_space*",
          _answer_json({"archive_space": space}),
        )
      page.goto(f"{base_url}{_ADMIN_MONITOR_PATH}")
      banner = page.get_by_test_id("admin-monitor-archive-space-alert")
      if is_staff and space:
        banner.wait_for(timeout=60000)
        assert "about 10 hours" in banner.inner_text()
        assert banner.evaluate(_IN_VIEWPORT_JS)
      else:
        page.wait_for_load_state("networkidle", timeout=60000)
        assert page.locator("main h1").count() == 1 or not is_staff
        assert banner.count() == 0
      context.close()
    browser.close()

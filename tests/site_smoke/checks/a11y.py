"""Accessibility checks on the live pages: axe WCAG 2.2 AA plus keyboard.

``A11Y-PAGES`` renders one page per view (CSP enforced; axe is injected
through ``page.evaluate``, which the CSP does not block) and runs axe on
every page state: the loaded view, each Job Detail tab, Extended Search
open and the histogram dialog open. Serious and critical violations fail;
moderate ones warn. Landmark, focus and keyboard predicates (exactly one
``<main>`` and one h1, focus on the heading after an in-app navigation,
Escape closing Extended Search and returning focus, a visible focus
indicator on the first ``TAB_STOPS`` Tab stops) warn.

Attributes:
  TAB_STOPS (int): Tab presses checked for a visible focus indicator.
  AXE_SEVERITY (dict[str, str]): axe impact to finding severity.
  EXTENDED_SEARCH_PANEL (str): Extended Search panel element id.
  FOCUS_JS (str): Page function describing ``document.activeElement``.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from site_smoke import browser as smoke_browser, helpers
from site_smoke.checks.browser import (
  BROWSER_SIDE_EFFECT,
  BROWSER_VIEWS,
  error_line,
  note_side_effect,
  suspect_files_for,
  visit_plan,
)
from site_smoke.finding import Finding, log_window_around
from site_smoke.registry import check

if TYPE_CHECKING:
  from site_smoke.browser import PageRecorder
  from site_smoke.checks.browser import Visit
  from site_smoke.config import RunContext

TAB_STOPS = 50
AXE_SEVERITY = {
  "critical": "fail",
  "serious": "fail",
  "moderate": "warn",
  "minor": "info",
}
EXTENDED_SEARCH_PANEL = "extended-search-collapse"
FOCUS_JS = """() => {
  const e = document.activeElement;
  if (!e || e === document.body || e === document.documentElement) return null;
  const s = getComputedStyle(e);
  const r = e.getBoundingClientRect();
  return {
    tag: e.tagName.toLowerCase(),
    id: e.id || '',
    role: e.getAttribute('role') || '',
    controls: e.getAttribute('aria-controls') || '',
    label: (e.getAttribute('aria-label') || e.innerText || '').trim().slice(0, 60),
    outlineStyle: s.outlineStyle,
    outlineWidth: parseFloat(s.outlineWidth) || 0,
    boxShadow: s.boxShadow,
    width: r.width,
    height: r.height,
  };
}"""


def axe_buckets(violations: Iterable[Mapping[str, Any]]) -> dict[str, list]:
  """Group axe violations by the severity they map to.

  Args:
    violations (Iterable[Mapping[str, Any]]): axe violation objects.

  Returns:
    dict[str, list]: ``fail`` / ``warn`` / ``info`` to ``{"id", "impact",
    "help", "targets"}`` summaries (first three node targets each).

  Examples:
    >>> axe_buckets(
    ...   [
    ...     {
    ...       "id": "image-alt",
    ...       "impact": "critical",
    ...       "help": "h",
    ...       "nodes": [{"target": ["img"]}],
    ...     }
    ...   ]
    ... )["fail"][0]["targets"]
    ['img']
  """
  out: dict[str, list] = {"fail": [], "warn": [], "info": []}
  for violation in violations:
    impact = (violation.get("impact") or "minor").lower()
    targets = []
    for node in (violation.get("nodes") or [])[:3]:
      target = node.get("target")
      targets.append(
        ", ".join(map(str, target)) if isinstance(target, list) else str(target)
      )
    out[AXE_SEVERITY.get(impact, "info")].append(
      {
        "id": violation.get("id"),
        "impact": impact,
        "help": violation.get("help"),
        "targets": targets,
      }
    )
  return out


def landmark_problems(observed: Mapping[str, Any]) -> list[str]:
  """Check for exactly one ``<main>`` and exactly one h1.

  Args:
    observed (Mapping[str, Any]): ``PageRecorder.observe`` result
      (``mains``, ``h1s``).

  Returns:
    list[str]: Problems; empty when both counts are one.

  Examples:
    >>> landmark_problems({"mains": 1, "h1s": ["Dashboard"]})
    []
    >>> landmark_problems({"mains": 2, "h1s": []})
    ['2 <main> elements', '0 h1 elements']
  """
  out: list[str] = []
  if observed.get("mains") != 1:
    out.append(f"{observed.get('mains')} <main> elements")
  h1_count = len(observed.get("h1s") or [])
  if h1_count != 1:
    out.append(f"{h1_count} h1 elements")
  return out


def focus_on_heading(active: Mapping[str, Any] | None) -> bool:
  """Say whether focus sits on the page heading or main after navigation.

  Args:
    active (Mapping[str, Any] | None): ``FOCUS_JS`` result.

  Returns:
    bool: True for an h1/h2, ``main`` or ``#main-content``.

  Examples:
    >>> focus_on_heading({"tag": "h1", "id": "", "role": ""})
    True
    >>> focus_on_heading({"tag": "a", "id": "", "role": ""})
    False
    >>> focus_on_heading(None)
    False
  """
  if not active:
    return False
  return (
    active.get("tag") in ("h1", "h2", "main")
    or active.get("id") == "main-content"
    or active.get("role") == "main"
  )


def focus_returned(active: Mapping[str, Any] | None, panel_id: str) -> bool:
  """Say whether focus went back to the control that opened a panel.

  Args:
    active (Mapping[str, Any] | None): ``FOCUS_JS`` result.
    panel_id (str): Id the opener names in ``aria-controls``.

  Returns:
    bool: True when the focused element controls ``panel_id``.

  Examples:
    >>> focus_returned(
    ...   {"controls": "extended-search-collapse"}, "extended-search-collapse"
    ... )
    True
    >>> focus_returned(None, "x")
    False
  """
  return bool(active) and active.get("controls") == panel_id


def focus_indicator_visible(style: Mapping[str, Any]) -> bool:
  """Say whether a focused element shows a visible focus indicator.

  Args:
    style (Mapping[str, Any]): ``FOCUS_JS`` result.

  Returns:
    bool: True when the element has a size and an outline or box-shadow.

  Examples:
    >>> focus_indicator_visible(
    ...   {
    ...     "outlineStyle": "solid",
    ...     "outlineWidth": 2,
    ...     "boxShadow": "none",
    ...     "width": 10,
    ...     "height": 10,
    ...   }
    ... )
    True
    >>> focus_indicator_visible(
    ...   {
    ...     "outlineStyle": "none",
    ...     "outlineWidth": 0,
    ...     "boxShadow": "none",
    ...     "width": 10,
    ...     "height": 10,
    ...   }
    ... )
    False
  """
  if not style.get("width") or not style.get("height"):
    return False
  outline = (
    style.get("outlineStyle") not in (None, "none", "hidden")
    and (style.get("outlineWidth") or 0) > 0
  )
  shadow = (style.get("boxShadow") or "none") != "none"
  return outline or shadow


class A11yRun:
  """Findings of one view's accessibility pass.

  Attributes:
    ctx (RunContext): Run context.
    rec (PageRecorder): Open page.
    visit (Visit): Page being checked.
    findings (list[Finding]): Findings so far.
  """

  def __init__(self, ctx: RunContext, rec: PageRecorder, visit: Visit) -> None:
    """Start an empty finding list.

    Args:
      ctx (RunContext): Run context.
      rec (PageRecorder): Open page.
      visit (Visit): Page being checked.

    Returns:
      None

    Examples:
      >>> A11yRun(ctx, rec, visit)  # doctest: +SKIP
    """
    self.ctx = ctx
    self.rec = rec
    self.visit = visit
    self.findings: list[Finding] = []

  def add(
    self, finding_id: str, severity: str, state: str, message: str, **kw: Any
  ) -> None:
    """Record a finding for one page state, screenshotting fail/warn.

    Args:
      finding_id (str): Finding id.
      severity (str): Severity.
      state (str): Page state label (``load``, ``tab Metrics``, ...).
      message (str): Message.
      **kw (Any): Extra ``Finding`` fields (``expected``, ``actual``).

    Returns:
      None

    Examples:
      >>> run.add("A11Y-LANDMARKS", "warn", "load", "2 mains")  # doctest: +SKIP
    """
    finding = Finding(
      id=finding_id,
      severity=severity,
      layer="a11y",
      why_live="browser-runtime",
      message=f"{self.visit.view} [{state}]: {message}",
      url=self.rec.session.url_for(self.visit.path),
      role=self.visit.role,
      suspect_files=suspect_files_for(self.ctx.page_map, self.visit.view),
      covers=[self.visit.view],
      **kw,
    )
    if severity in ("fail", "warn"):
      finding.log_window = log_window_around(
        self.rec.started_at, datetime.now(UTC)
      )
      shot = self.rec.screenshot(
        self.visit.role, self.visit.view, "a11y", state
      )
      if shot:
        finding.artifacts.append(shot)
    self.findings.append(finding)

  def axe(self, state: str) -> None:
    """Run axe on the current page state and record the violations.

    Args:
      state (str): Page state label.

    Returns:
      None

    Examples:
      >>> run.axe("load")  # doctest: +SKIP
    """
    violations = helpers.playwright_axe().collect_axe_violations(self.rec.page)
    buckets = axe_buckets(violations)
    for severity, fid in (("fail", "A11Y-AXE"), ("warn", "A11Y-AXE-MODERATE")):
      items = buckets[severity]
      if items:
        self.add(
          fid,
          severity,
          state,
          f"{len(items)} axe violation(s): "
          + ", ".join(sorted({str(v["id"]) for v in items})),
          actual=items,
        )

  def tab_stops(self) -> None:
    """Press Tab ``TAB_STOPS`` times and check each stop is visible.

    Returns:
      None

    Examples:
      >>> run.tab_stops()  # doctest: +SKIP
    """
    page = self.rec.page
    page.evaluate("() => document.activeElement?.blur()")
    hidden: list[dict] = []
    stops = 0
    for _ in range(TAB_STOPS):
      page.keyboard.press("Tab")
      style = page.evaluate(FOCUS_JS)
      if style is None:
        break
      stops += 1
      if not focus_indicator_visible(style):
        hidden.append({k: style.get(k) for k in ("tag", "id", "label")})
    if hidden:
      self.add(
        "A11Y-FOCUS-VISIBLE",
        "warn",
        "keyboard",
        f"{len(hidden)} of {stops} Tab stop(s) without a visible indicator",
        actual=hidden[:10],
      )

  def extended_search(self) -> None:
    """Open Extended Search, scan it, close it with Escape, check focus.

    Returns:
      None

    Examples:
      >>> run.extended_search()  # doctest: +SKIP
    """
    page = self.rec.page
    toggle = page.get_by_role("button", name="Extended search", exact=True)
    if toggle.count() == 0:
      self.add("A11Y-ESCAPE", "warn", "extended search", "toggle not found")
      return
    toggle.first.click()
    panel = page.locator(f"#{EXTENDED_SEARCH_PANEL}")
    panel.wait_for(state="visible", timeout=smoke_browser.SETTLE_TIMEOUT_MS)
    self.rec.settle()
    self.axe("extended search open")
    page.keyboard.press("Escape")
    panel.wait_for(state="hidden", timeout=smoke_browser.SETTLE_TIMEOUT_MS)
    smoke_browser.wait_js(
      page,
      "(id) => document.activeElement?.getAttribute('aria-controls') === id",
      EXTENDED_SEARCH_PANEL,
      2000,
    )
    active = page.evaluate(FOCUS_JS)
    if not focus_returned(active, EXTENDED_SEARCH_PANEL):
      self.add(
        "A11Y-ESCAPE",
        "warn",
        "extended search",
        "Escape closed the panel but focus did not return to its toggle",
        actual=active,
      )

  def histogram_dialog(self) -> None:
    """Open the first histogram enlarge dialog, scan it, close it.

    Returns:
      None

    Examples:
      >>> run.histogram_dialog()  # doctest: +SKIP
    """
    page = self.rec.page
    opener = page.locator('button[aria-label$=": enlarge chart"]')
    if opener.count() == 0:
      self.add(
        "A11Y-PAGES", "info", "histogram dialog", "no histogram to enlarge"
      )
      return
    opener.first.click()
    dialog = page.locator("[data-testid=histogram-enlarge-dialog]")
    dialog.wait_for(state="visible", timeout=smoke_browser.SETTLE_TIMEOUT_MS)
    self.rec.settle()
    self.axe("histogram dialog open")
    page.keyboard.press("Escape")

  def navigation_focus(self) -> None:
    """Follow the first job link in-app and check where focus lands.

    Returns:
      None

    Examples:
      >>> run.navigation_focus()  # doctest: +SKIP
    """
    page = self.rec.page
    link = page.locator('main a[href*="/machine/job/"]')
    if link.count() == 0:
      self.add("A11Y-PAGES", "info", "navigation", "no job link to follow")
      return
    link.first.click()
    page.wait_for_url("**/machine/job/**", timeout=smoke_browser.NAV_TIMEOUT_MS)
    self.rec.wait_ready(self.ctx.page_map, "jobDetail")
    active = page.evaluate(FOCUS_JS)
    if not focus_on_heading(active):
      self.add(
        "A11Y-FOCUS-NAV",
        "warn",
        "navigation",
        "focus did not move to the heading or main after navigating",
        expected="h1/h2 or #main-content",
        actual=active,
      )


def _one_per_view(visits: Iterable[Visit]) -> list[Visit]:
  """Keep the first visit of each view.

  Args:
    visits (Iterable[Visit]): Planned visits.

  Returns:
    list[Visit]: One visit per view, original order.

  Examples:
    >>> _one_per_view([])
    []
  """
  seen: dict[str, Visit] = {}
  for visit in visits:
    seen.setdefault(visit.view, visit)
  return list(seen.values())


@check(
  "A11Y-PAGES",
  layer="a11y",
  why_live="browser-runtime",
  tiers=("deep",),
  covers_views=BROWSER_VIEWS,
  order=320,
)
def a11y_pages(ctx: RunContext) -> Iterator[Finding]:
  """Run axe and the keyboard checks on every view's page states.

  Args:
    ctx (RunContext): Run context.

  Yields:
    Finding: A11Y findings per page state, and gaps for views not checked.

  Examples:
    >>> list(a11y_pages(ctx))  # doctest: +SKIP
  """
  from playwright.sync_api import Error as PlaywrightError

  sess = smoke_browser.session(ctx)
  note_side_effect(ctx, BROWSER_SIDE_EFFECT)
  visits, gaps = visit_plan(ctx)
  for gap in gaps:
    gap.id, gap.layer = "A11Y-PAGES", "a11y"
    yield gap
  for visit in _one_per_view(visits):
    with sess.open_page(visit.role, f"a11y-{visit.view}") as rec:
      run = A11yRun(ctx, rec, visit)
      try:
        scan_view(run)
      except PlaywrightError as exc:
        run.add(
          "A11Y-PAGES",
          "warn",
          "interaction",
          f"scan stopped: {error_line(exc)}",
        )
    yield from run.findings


def scan_view(run: A11yRun) -> None:
  """Load one view and scan each of its page states.

  Args:
    run (A11yRun): View pass with an open page.

  Returns:
    None

  Raises:
    playwright.sync_api.Error: On a navigation or interaction failure.

  Examples:
    >>> scan_view(run)  # doctest: +SKIP
  """
  rec, view = run.rec, run.visit.view
  rec.goto(run.visit.path)
  if rec.wait_ready(run.ctx.page_map, view).mode == "timeout":
    run.add("A11Y-PAGES", "skipped", "load", "page never became ready")
    return
  run.axe("load")
  problems = landmark_problems(rec.observe())
  if problems:
    run.add("A11Y-LANDMARKS", "warn", "load", "; ".join(problems))
  run.tab_stops()
  if view == "jobDetail":
    for name, _settled in smoke_browser.iter_tabs(rec):
      run.axe(f"tab {name}")
  elif view == "jobList":
    run.extended_search()
    run.histogram_dialog()
    run.navigation_focus()
  run.add("A11Y-PAGES", "info", "all", "scanned")

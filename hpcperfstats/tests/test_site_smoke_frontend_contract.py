"""Drift guard: every selector the smoke harness waits on exists in the SPA.

The browser checks (``tests/site_smoke/browser.py``, ``checks/browser.py``,
``checks/a11y.py``) and ``page_map.json`` name ``data-testid`` values,
``data-*`` attributes, element ids, h1 texts and placeholder texts. A rename
in the frontend would otherwise turn a live check into a silent timeout or
a heuristic fallback. Each name must occur in the frontend source under
``src/`` and ``app/`` (tests excluded); a made-up name must be reported
missing by the same function (negative control).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

import pytest

from hpcperfstats.tests.site_smoke_import import CHECKOUT_ROOT, HARNESS_PARENT

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke.checks import browser as checks
# isort: on

FRONTEND = CHECKOUT_ROOT / "hpcperfstats" / "site" / "frontend"
HARNESS = HARNESS_PARENT / "site_smoke"
HARNESS_SOURCES = (
  HARNESS / "browser.py",
  HARNESS / "checks" / "browser.py",
  HARNESS / "checks" / "a11y.py",
)
PAGE_MAP = HARNESS / "page_map.json"
SOURCE_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs"}

_HARNESS_TESTID = re.compile(r"""data-testid=["']?([A-Za-z0-9_-]+)""")
_HARNESS_ATTR = re.compile(
  r"""(?:\[|getAttribute\(\s*['"])(data-[a-z]+(?:-[a-z]+)*)"""
)
_FRONTEND_TESTID = re.compile(r"""data-testid=\{?["'`]([^"'`$]+)["'`]""")
_SELECTOR_ID = re.compile(r"#([A-Za-z][\w-]*)")


def frontend_source() -> str:
  """Concatenate the shipped frontend source (no tests, no fixtures)."""
  parts = []
  for root in (FRONTEND / "src", FRONTEND / "app"):
    for path in sorted(root.rglob("*")):
      if (
        path.suffix in SOURCE_SUFFIXES
        and ".test." not in path.name
        and "test" not in path.relative_to(FRONTEND).parts[:-1]
      ):
        parts.append(path.read_text(encoding="utf-8"))
  return "\n".join(parts)


def harness_source() -> str:
  """Concatenate the harness modules that drive the browser."""
  return "\n".join(p.read_text(encoding="utf-8") for p in HARNESS_SOURCES)


def page_map() -> dict:
  return json.loads(PAGE_MAP.read_text(encoding="utf-8"))


def harness_testids() -> set[str]:
  """Every ``data-testid`` the harness or page_map selects on."""
  text = harness_source() + PAGE_MAP.read_text(encoding="utf-8")
  return set(_HARNESS_TESTID.findall(text))


def harness_attributes() -> set[str]:
  """Every ``data-*`` attribute the harness selects on or reads."""
  text = harness_source()
  names = set(_HARNESS_ATTR.findall(text))
  names.add(page_map()["ready_signal"]["attribute"])
  names.discard("data-testid")
  return names


def harness_h1s() -> set[str]:
  """Every h1 text (or suffix) page_map expects or treats as terminal."""
  pm = page_map()
  texts = {pm["not_found_h1"], *pm["error_h1"]}
  for view in pm["views"].values():
    for key in ("expected_h1", "expected_h1_suffix"):
      if view.get(key):
        texts.add(view[key].strip())
  return texts


def harness_ids() -> set[str]:
  """Element ids in page_map fallback selectors and harness constants."""
  ids = {
    m
    for view in page_map()["views"].values()
    for m in _SELECTOR_ID.findall(view["ready"]["fallback_selector"])
  }
  ids |= {"main-content", "pub-dashboard-yearly", "pub-dashboard-monthly"}
  from site_smoke.checks import a11y

  ids.add(a11y.EXTENDED_SEARCH_PANEL)
  return ids


def missing_from_frontend(
  names: Iterable[str], present: set[str] | str
) -> list[str]:
  """Return the names not found in the frontend.

  Args:
    names: Names the harness relies on.
    present: Exact set of names the frontend defines, or the source text
      the names must occur in.

  Returns:
    Sorted missing names.
  """
  if isinstance(present, str):
    return sorted(n for n in set(names) if n not in present)
  return sorted(set(names) - present)


@pytest.fixture(scope="module")
def source() -> str:
  return frontend_source()


@pytest.fixture(scope="module")
def frontend_testids(source) -> set[str]:
  return set(_FRONTEND_TESTID.findall(source))


def test_harness_references_the_shipped_selector_names():
  testids = harness_testids()
  assert {
    "job-list-total",
    "job-list-rows",
    "job-list-row",
    "job-row-jid",
    "job-list-empty",
    "job-detail-hosts-row",
    "job-detail-hosts-empty",
    "job-monitor-row",
    "job-monitor-empty",
    "histogram-enlarge-dialog",
  } <= testids
  assert {"job-list-nj", "job-detail-host"}.isdisjoint(testids)
  assert {
    "data-page-state",
    "data-plot-state",
    "data-section-state",
    "data-nj",
  } <= harness_attributes()


def test_every_harness_testid_exists_in_the_frontend(frontend_testids):
  assert missing_from_frontend(harness_testids(), frontend_testids) == []


def test_every_harness_data_attribute_exists_in_the_frontend(source):
  attrs = [f"{name}=" for name in harness_attributes()]
  assert missing_from_frontend(attrs, source) == []


def test_every_page_map_h1_exists_in_the_frontend(source):
  assert missing_from_frontend(harness_h1s(), source) == []
  # plan_visits builds the TypeDetail h1 as "Job <jid> / Type <type>".
  assert "Job {jobid} / Type {type_name}" in source


def test_every_harness_element_id_exists_in_the_frontend(source):
  ids = [f'id="{name}"' for name in harness_ids()]
  assert missing_from_frontend(ids, source) == []


def test_every_harness_placeholder_text_exists_in_the_frontend(source):
  texts = [
    checks.NO_JOBS_TEXT,
    checks.PLOT_UNAVAILABLE_TEXT,
    checks.PUB_EMPTY_TEXT,
    checks.TEST_LOGIN_DISABLED_TEXT,
  ]
  assert missing_from_frontend(texts, source) == []


def test_every_admin_monitor_section_exists_in_the_frontend(source):
  panels = [f'panelId="admin-monitor-{s}"' for s in checks.ADMIN_SECTIONS]
  assert missing_from_frontend(panels, source) == []
  assert "data-testid={`${panelId}-section`}" in source


def test_negative_control_made_up_names_are_reported_missing(
  source, frontend_testids
):
  assert missing_from_frontend(
    ["site-smoke-no-such-testid", "job-list-row"], frontend_testids
  ) == ["site-smoke-no-such-testid"]
  assert missing_from_frontend(
    ["data-site-smoke-nope=", "data-page-state="], source
  ) == ["data-site-smoke-nope="]
  assert missing_from_frontend(["Site Smoke No Such Heading"], source) == [
    "Site Smoke No Such Heading"
  ]


def test_frontend_scan_excludes_tests_and_finds_real_files():
  assert (FRONTEND / "src" / "views" / "JobList.tsx").is_file()
  scanned = frontend_source()
  assert "job-list-total" in scanned
  assert not re.search(r"""from ["']vitest["']""", scanned)

"""Cross-layer constant parity for the smoke harness and the request id rule.

The smoke harness reads the page-cache identity header from
``cache_middleware`` (``fault_layer`` imports it; ``checks/access.py`` still
keeps a literal), and the SPA ``REQUEST_ID_RE`` in
``frontend/src/utils/request-id.ts`` restates the backend
``request_id_logging`` token rule, and the harness lists the
``/api/power_efficiency/`` sections it probes. These tests fail when one side is renamed
or changed without the other. The Admin Monitor section waits mirror the
server bounds of the sections they wait on, and name the ``section`` each
SPA panel requests.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from hpcperfstats.site.hpcperfstats_site.request_id_logging import (
  sanitize_request_id,
)
from hpcperfstats.site.lib.machine import (
  admin_monitor_data_quality as dq,
  admin_monitor_telemetry_health as th,
  api as machine_api,
  api_power_efficiency,
  cache_middleware,
)
from hpcperfstats.tests.site_smoke_import import CHECKOUT_ROOT, HARNESS_PARENT

# isort: off
# site_smoke resolves only after site_smoke_import put it on sys.path.
from site_smoke import fault_layer, policy
from site_smoke.checks import access, api
from site_smoke.checks import browser as browser_checks

# isort: on

REQUEST_ID_TS = (
  CHECKOUT_ROOT
  / "hpcperfstats"
  / "site"
  / "frontend"
  / "src"
  / "utils"
  / "request-id.ts"
)
_TS_REQUEST_ID_RE = re.compile(
  r"^const REQUEST_ID_RE = /(?P<source>(?:\\.|[^/\\\n])+)/(?P<flags>[a-z]*);$",
  re.MULTILINE,
)


def test_harness_cache_identity_header_matches_middleware() -> None:
  """Both harness copies name the header ``cache_middleware`` sets."""
  assert (
    fault_layer.CACHE_IDENTITY_HEADER is cache_middleware.CACHE_IDENTITY_HEADER
  )
  assert access.CACHE_IDENTITY_HEADER == cache_middleware.CACHE_IDENTITY_HEADER


def test_harness_power_efficiency_sections_match_endpoint() -> None:
  """``API-POWER-EFFICIENCY-SECTIONS`` probes every section, none extra."""
  assert api.POWER_EFFICIENCY_SECTIONS == api_power_efficiency.SECTIONS


def test_admin_section_bounds_mirror_the_product_server_bounds(
  monkeypatch,
) -> None:
  """The harness runs without Django, so ``policy`` mirrors the product
  constants that bound each slow Admin Monitor section; they must stay
  equal. A telemetry-health scan is bounded by one scan budget (each
  statement's timeout is capped at what is left of it), not by its
  statement count times the per-statement timeout."""
  assert (
    policy.TELEMETRY_HEALTH_SCAN_BUDGET_MS == th.TELEMETRY_HEALTH_SCAN_BUDGET_MS
  )
  assert policy.DATA_QUALITY_STATEMENT_TIMEOUT_MS == dq.STATEMENT_TIMEOUT_MS
  queries = []
  monkeypatch.setattr(dq.connection, "vendor", "postgresql")
  monkeypatch.setattr(dq, "_query", lambda sql, params: queries.append(sql))
  monkeypatch.setattr(dq, "cache", SimpleNamespace(set=lambda *a, **k: None))
  dq.compute_data_quality(force_refresh=True)
  assert len(queries) == policy.DATA_QUALITY_QUERIES
  monkeypatch.setattr(
    machine_api.cfg, "get_db_statement_timeout_ms", lambda: 10**9
  )
  assert (
    machine_api._get_admin_host_stats_statement_timeout_ms()
    == policy.ADMIN_HOST_STATS_TIMEOUT_MAX_MS
  )
  assert {
    "hosts": policy.ADMIN_HOST_STATS_TIMEOUT_MAX_MS,
    "telemetry_health": th.TELEMETRY_HEALTH_SCAN_BUDGET_MS,
    "data_quality": len(queries) * dq.STATEMENT_TIMEOUT_MS,
  } == policy.ADMIN_SECTION_SERVER_BOUND_MS
  margin = policy.SECTION_SETTLE_MARGIN_MS
  assert {
    "host-time": policy.ADMIN_SECTION_SERVER_BOUND_MS["hosts"] + margin,
    "telemetry-health": (
      policy.ADMIN_SECTION_SERVER_BOUND_MS["telemetry_health"] + margin
    ),
    "data-quality": policy.ADMIN_SECTION_SERVER_BOUND_MS["data_quality"]
    + margin,
  } == browser_checks.ADMIN_SECTION_WAIT_MS


def test_admin_section_api_names_match_the_spa_panels() -> None:
  """Every Admin Monitor section maps to a ``section`` an
  ``AdminMonitor.tsx`` panel requests, and every requested one is mapped.

  ``archive_space`` feeds the page banner, not a panel; the
  ``ARCHIVE-SPACE-ALERT`` check reads it."""
  tsx = (
    CHECKOUT_ROOT / "hpcperfstats/site/frontend/src/views/AdminMonitor.tsx"
  ).read_text(encoding="utf-8")
  requested = re.findall(r'^\s+section: "(\w+)",$', tsx, re.MULTILINE)
  api = browser_checks.ADMIN_SECTION_API
  assert list(api) == list(browser_checks.ADMIN_SECTIONS)
  assert sorted([*api.values(), "archive_space"]) == sorted(requested)


def test_fault_layer_import_reads_no_django_settings() -> None:
  """A fresh interpreter imports ``fault_layer`` before any Django setup."""
  code = (
    "import site_smoke.fault_layer\n"
    "from django.conf import settings\n"
    "assert not settings.configured\n"
  )
  env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}
  env["PYTHONPATH"] = os.pathsep.join([str(HARNESS_PARENT), str(CHECKOUT_ROOT)])
  proc = subprocess.run(
    [sys.executable, "-c", code],
    capture_output=True,
    text=True,
    env=env,
    cwd=CHECKOUT_ROOT,
    check=False,
    timeout=60,
  )
  assert proc.returncode == 0, proc.stderr


def _ts_request_id_pattern(text: str) -> re.Pattern[str]:
  """Compile the ``REQUEST_ID_RE`` literal in ``text`` with JS semantics.

  Args:
    text (str): Source of ``request-id.ts``.

  Returns:
    re.Pattern[str]: Pattern whose ``match`` agrees with JS ``test``.

  Raises:
    ValueError: The literal is missing, carries flags, or is not anchored.
  """
  found = _TS_REQUEST_ID_RE.search(text)
  if found is None:
    raise ValueError("REQUEST_ID_RE literal not found in request-id.ts")
  source, flags = found["source"], found["flags"]
  if flags or not (source.startswith("^") and source.endswith("$")):
    raise ValueError(f"unsupported REQUEST_ID_RE /{source}/{flags}")
  # JS ``$`` without the m flag is end of input; Python ``$`` also matches
  # before a final newline, so anchor with ``\Z`` instead.
  return re.compile(f"(?:{source[1:-1]})\\Z")


_REQUEST_ID_CASES = [
  pytest.param("3f2a9c0d4b6e8f1a2c3d4e5f60718293", id="nginx-32-hex"),
  pytest.param("a" * 64, id="64-chars"),
  pytest.param("a" * 65, id="65-chars"),
  pytest.param("-", id="hyphen"),
  pytest.param("abc-DEF-123", id="mixed-case-hyphen"),
  pytest.param("", id="blank"),
  pytest.param(" ", id="space"),
  pytest.param("abc def", id="inner-space"),
  pytest.param("abc\n", id="trailing-newline"),
  pytest.param("abc_def", id="underscore"),
  pytest.param("abc.def", id="dot"),
  pytest.param("id;rm", id="semicolon"),
  pytest.param("\u00e9t\u00e9", id="unicode-letters"),
  pytest.param("\uff11\uff12", id="fullwidth-digits"),
  pytest.param("\u0661\u0662", id="arabic-indic-digits"),
]


@pytest.mark.parametrize("value", _REQUEST_ID_CASES)
def test_frontend_request_id_rule_matches_backend(value: str) -> None:
  """The SPA regex accepts exactly the ids the backend keeps."""
  ts_pattern = _ts_request_id_pattern(REQUEST_ID_TS.read_text(encoding="utf-8"))
  ts_accepts = ts_pattern.match(value) is not None
  assert ts_accepts == (sanitize_request_id(value) is not None)


def test_request_id_cases_cover_accept_and_reject() -> None:
  """The table exercises both outcomes, so agreement is not vacuous."""
  outcomes = {
    sanitize_request_id(p.values[0]) is None for p in _REQUEST_ID_CASES
  }
  assert outcomes == {True, False}


@pytest.mark.parametrize(
  "text",
  [
    pytest.param("const OTHER_RE = /^[a-z]+$/;\n", id="missing"),
    pytest.param("const REQUEST_ID_RE = /^[a-z]+$/i;\n", id="flags"),
    pytest.param("const REQUEST_ID_RE = /[a-z]+/;\n", id="unanchored"),
  ],
)
def test_ts_request_id_extractor_rejects_unusable_literal(text: str) -> None:
  """The extractor fails instead of passing on a missing or changed literal."""
  with pytest.raises(ValueError):
    _ts_request_id_pattern(text)

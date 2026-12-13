"""Run policy: tiers and caps, load budgets, record-only mode and flakes.

Attributes:
  TIER_CAPS (dict[str, int]): Request cap per tier (browser sub-requests
    included).
  TIER_SAMPLING (dict[str, dict[str, int]]): Default sampler sizes per tier.
  BUDGETS_PATH (Path): ``budgets.json`` path.
  BUDGET_KINDS (tuple[str, ...]): Budget tables in ``budgets.json``.
  LOAD_THROTTLED_AFTER (int): 429 count that yields ``LOAD-THROTTLED``.
  ADMIN_ROUTE (str): Route template of the Admin Monitor API.
  TELEMETRY_HEALTH_SCAN_BUDGET_MS (int): Mirror of
    ``admin_monitor_telemetry_health.TELEMETRY_HEALTH_SCAN_BUDGET_MS``
    (one budget for the whole scan).
  ADMIN_HOST_STATS_TIMEOUT_MAX_MS (int): Ceiling of
    ``api._get_admin_host_stats_statement_timeout_ms`` (``section=hosts``).
  DATA_QUALITY_STATEMENT_TIMEOUT_MS (int): Mirror of
    ``admin_monitor_data_quality.STATEMENT_TIMEOUT_MS`` (per check query).
  DATA_QUALITY_QUERIES (int): Sequential check queries (Q1..Q4).
  SECTION_SETTLE_MARGIN_MS (int): Added to a section's server bound for
    render and network time.
  ADMIN_SECTION_SERVER_BOUND_MS (dict[str, int]): Admin Monitor API
    ``section`` to its documented server bound. The mirrors are pinned by a
    parity test against the product modules (the harness runs without
    Django).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from site_smoke.config import HARNESS_DIR
from site_smoke.finding import Finding, HarnessError

TIER_CAPS = {"smoke": 500, "deep": 2000}
TIER_SAMPLING = {
  "smoke": {"max_days": 1, "max_jobs_per_day": 1},
  "deep": {"max_days": 6, "max_jobs_per_day": 5},
}
BUDGETS_PATH = HARNESS_DIR / "budgets.json"
BUDGET_KINDS = ("routes", "views")
LOAD_THROTTLED_AFTER = 2
ADMIN_ROUTE = "api/admin_monitor/"
TELEMETRY_HEALTH_SCAN_BUDGET_MS = 100_000
ADMIN_HOST_STATS_TIMEOUT_MAX_MS = 60_000
DATA_QUALITY_STATEMENT_TIMEOUT_MS = 10_000
DATA_QUALITY_QUERIES = 4
SECTION_SETTLE_MARGIN_MS = 15_000
ADMIN_SECTION_SERVER_BOUND_MS = {
  "hosts": ADMIN_HOST_STATS_TIMEOUT_MAX_MS,
  "telemetry_health": TELEMETRY_HEALTH_SCAN_BUDGET_MS,
  "data_quality": DATA_QUALITY_QUERIES * DATA_QUALITY_STATEMENT_TIMEOUT_MS,
}


def admin_section_route(section: str) -> str:
  """Return the budget key of one Admin Monitor API section.

  Args:
    section (str): ``section`` query value (``telemetry_health``).

  Returns:
    str: ``api/admin_monitor/?section=<section>``.

  Examples:
    >>> admin_section_route("cache")
    'api/admin_monitor/?section=cache'
  """
  return f"{ADMIN_ROUTE}?section={section}"


def cap_for_tier(tier: str) -> int:
  """Return the request cap of a tier.

  Args:
    tier (str): ``smoke`` or ``deep``.

  Returns:
    int: Request cap.

  Raises:
    ValueError: For an unknown tier.

  Examples:
    >>> cap_for_tier("smoke"), cap_for_tier("deep")
    (500, 2000)
  """
  if tier not in TIER_CAPS:
    raise ValueError(f"unknown tier {tier!r}")
  return TIER_CAPS[tier]


def _check_limits(where: str, entry: object) -> None:
  """Validate one ``{"warn_ms", "fail_ms"}`` budget entry.

  Args:
    where (str): Location for the error message.
    entry (object): Parsed JSON value.

  Returns:
    None

  Raises:
    HarnessError: ``HARNESS-BUDGETS`` when the entry is malformed or
      ``warn_ms`` exceeds ``fail_ms``.

  Examples:
    >>> _check_limits("default", {"warn_ms": 1, "fail_ms": 2})
  """
  if not isinstance(entry, dict) or set(entry) != {"warn_ms", "fail_ms"}:
    raise HarnessError("HARNESS-BUDGETS", f"{where}: need warn_ms and fail_ms")
  warn, fail = entry["warn_ms"], entry["fail_ms"]
  if not all(isinstance(v, (int, float)) and v > 0 for v in (warn, fail)):
    raise HarnessError("HARNESS-BUDGETS", f"{where}: limits must be > 0")
  if warn > fail:
    raise HarnessError("HARNESS-BUDGETS", f"{where}: warn_ms > fail_ms")


def load_budgets(path: Path = BUDGETS_PATH) -> dict:
  """Load and validate ``budgets.json``.

  Each Admin Monitor section with a documented server bound gets a route
  entry ``api/admin_monitor/?section=<name>`` whose ``fail_ms`` is that
  bound plus ``SECTION_SETTLE_MARGIN_MS`` and whose ``warn_ms`` is the
  route's; an entry the file lists itself wins. Other sections fall back
  to the route entry in ``classify_timing``.

  Args:
    path (Path): JSON file.

  Returns:
    dict: ``{"record_only": bool, "hang_timeout_s": number,
    "default": {...}, "routes": {...}, "views": {...}}``.

  Raises:
    HarnessError: ``HARNESS-BUDGETS`` when the file is unreadable or
      malformed.

  Examples:
    >>> load_budgets()["record_only"]
    True
  """
  try:
    data = json.loads(path.read_text(encoding="utf-8"))
  except (OSError, ValueError) as exc:
    raise HarnessError("HARNESS-BUDGETS", f"{path}: {exc}") from exc
  if not isinstance(data.get("record_only"), bool):
    raise HarnessError("HARNESS-BUDGETS", "record_only must be a boolean")
  if not isinstance(data.get("hang_timeout_s"), (int, float)):
    raise HarnessError("HARNESS-BUDGETS", "hang_timeout_s must be a number")
  _check_limits("default", data.get("default"))
  for kind in BUDGET_KINDS:
    table = data.get(kind)
    if not isinstance(table, dict):
      raise HarnessError("HARNESS-BUDGETS", f"{kind} must be an object")
    for name, entry in table.items():
      _check_limits(f"{kind}.{name}", entry)
  admin = data["routes"].get(ADMIN_ROUTE) or data["default"]
  for section, bound in ADMIN_SECTION_SERVER_BOUND_MS.items():
    data["routes"].setdefault(
      admin_section_route(section),
      {
        "warn_ms": admin["warn_ms"],
        "fail_ms": bound + SECTION_SETTLE_MARGIN_MS,
      },
    )
  return data


@dataclass(frozen=True)
class BudgetVerdict:
  """Outcome of comparing one timing with its budget.

  Attributes:
    klass (str): ``ok``, ``warn`` or ``fail`` before record-only mode.
    severity (str): Severity to report (``info`` in record-only mode).
    tags (tuple[str, ...]): ``("record-only",)`` when record-only applied.
    warn_ms (float): Warn limit used.
    fail_ms (float): Fail limit used.
  """

  klass: str
  severity: str
  tags: tuple[str, ...]
  warn_ms: float
  fail_ms: float


def record_only(severity: str, enabled: bool) -> tuple[str, tuple[str, ...]]:
  """Downgrade a warn/fail to ``info`` while thresholds are record-only.

  Args:
    severity (str): Severity the threshold would give.
    enabled (bool): Record-only mode on.

  Returns:
    tuple[str, tuple[str, ...]]: ``(severity, tags)``; ``tags`` is
    ``("record-only",)`` when a downgrade happened.

  Examples:
    >>> record_only("fail", True)
    ('info', ('record-only',))
    >>> record_only("warn", False)
    ('warn', ())
  """
  if enabled and severity in ("warn", "fail"):
    return "info", ("record-only",)
  return severity, ()


def classify_timing(
  budgets: dict, kind: str, name: str, timing_ms: float
) -> BudgetVerdict:
  """Compare a route or view timing with its budget.

  Args:
    budgets (dict): Parsed ``budgets.json``.
    kind (str): ``routes`` or ``views``.
    name (str): Route template or page_map view; a route with a query
      (``api/admin_monitor/?section=cache``) not listed falls back to its
      template, anything else not listed to ``default``.
    timing_ms (float): Measured time.

  Returns:
    BudgetVerdict: Class and reported severity.

  Raises:
    ValueError: For an unknown kind.

  Examples:
    >>> b = {
    ...   "record_only": False,
    ...   "default": {"warn_ms": 10, "fail_ms": 20},
    ...   "routes": {},
    ...   "views": {},
    ... }
    >>> classify_timing(b, "routes", "api/home/", 15).severity
    'warn'
  """
  if kind not in BUDGET_KINDS:
    raise ValueError(f"unknown budget kind {kind!r}")
  table = budgets.get(kind, {})
  limits = (
    table.get(name) or table.get(name.split("?", 1)[0]) or budgets["default"]
  )
  warn_ms, fail_ms = float(limits["warn_ms"]), float(limits["fail_ms"])
  if timing_ms >= fail_ms:
    klass = "fail"
  elif timing_ms >= warn_ms:
    klass = "warn"
  else:
    klass = "ok"
  severity, tags = record_only(
    "info" if klass == "ok" else klass, bool(budgets.get("record_only"))
  )
  return BudgetVerdict(klass, severity, tags, warn_ms, fail_ms)


def budget_finding(
  budgets: dict,
  kind: str,
  name: str,
  timing_ms: float,
  *,
  url: str | None = None,
  role: str | None = None,
) -> Finding | None:
  """Return a ``LOAD-BUDGET-*`` finding when a timing exceeds its warn limit.

  Args:
    budgets (dict): Parsed ``budgets.json``.
    kind (str): ``routes`` or ``views``.
    name (str): Route template or view name.
    timing_ms (float): Measured time.
    url (str | None): URL measured.
    role (str | None): Role that measured it.

  Returns:
    Finding | None: Finding (``info`` + ``record-only`` in record-only
    mode), or None when within budget.

  Examples:
    >>> b = {
    ...   "record_only": True,
    ...   "default": {"warn_ms": 10, "fail_ms": 20},
    ...   "routes": {},
    ...   "views": {},
    ... }
    >>> budget_finding(b, "views", "search", 25).tags
    ['record-only']
  """
  verdict = classify_timing(budgets, kind, name, timing_ms)
  if verdict.klass == "ok":
    return None
  return Finding(
    id=f"LOAD-BUDGET-{kind[:-1].upper()}",
    severity=verdict.severity,
    layer="load",
    why_live="real-data",
    message=(
      f"{name} took {timing_ms:.0f} ms ({verdict.klass}: warn "
      f"{verdict.warn_ms:.0f} ms, fail {verdict.fail_ms:.0f} ms)"
    ),
    url=url,
    role=role,
    expected={"warn_ms": verdict.warn_ms, "fail_ms": verdict.fail_ms},
    actual=timing_ms,
    timing_ms=timing_ms,
    tags=list(verdict.tags),
    covers=[name],
  )


def admin_section_budget_finding(
  budgets: dict, url: str, timing_ms: float, role: str | None = None
) -> Finding | None:
  """Grade a direct ``/api/admin_monitor/?section=<name>`` answer.

  The time is compared with the section's own route budget
  (``admin_section_route``), the one ``load_budgets`` derives from the
  section's server bound, as the browser check grades the same section.

  Args:
    budgets (dict): Parsed ``budgets.json``.
    url (str): Requested URL.
    timing_ms (float): Measured time.
    role (str | None): Role that sent the request.

  Returns:
    Finding | None: ``LOAD-BUDGET-ROUTE`` past the warn limit; None within
    budget or for a URL that is not an Admin Monitor section request.

  Examples:
    >>> b = {
    ...   "record_only": False,
    ...   "default": {"warn_ms": 10, "fail_ms": 20},
    ...   "routes": {},
    ...   "views": {},
    ... }
    >>> admin_section_budget_finding(b, "https://h/api/home/", 99) is None
    True
  """
  parts = urlsplit(url)
  sections = parse_qs(parts.query).get("section")
  if parts.path != f"/{ADMIN_ROUTE}" or not sections:
    return None
  return budget_finding(
    budgets,
    "routes",
    admin_section_route(sections[0]),
    timing_ms,
    url=url,
    role=role,
  )


def apply_flake_policy(
  finding: Finding, retried: bool, first_attempt: str | None = None
) -> Finding:
  """Apply the flake policy to a finding whose request was retried.

  A check that passes only on retry becomes ``warn`` tagged ``flaky`` and
  its message says so, naming the first attempt when known; a check that
  still fails keeps ``fail`` and is tagged ``retried``. Other severities
  and non-retried findings are unchanged. Content checks call the client
  with ``retry=False`` and never reach this path.

  Args:
    finding (Finding): Finding to adjust in place.
    retried (bool): ``SmokeResponse.retried`` of the deciding response.
    first_attempt (str | None): ``SmokeResponse.first_attempt`` (None when
      unknown, e.g. several responses decided the finding).

  Returns:
    Finding: The same finding.

  Examples:
    >>> f = apply_flake_policy(
    ...   Finding("X", "info", "api", "edge", "ok"), True, "HTTP 503"
    ... )
    >>> (f.severity, f.tags, f.message)
    ('warn', ['flaky'], 'ok; passed on retry; first attempt: HTTP 503')
  """
  if not retried:
    return finding
  if finding.severity == "info":
    finding.severity = "warn"
    finding.tags.append("flaky")
    finding.message += "; passed on retry" + (
      f"; first attempt: {first_attempt}" if first_attempt else ""
    )
  elif finding.severity == "fail":
    finding.tags.append("retried")
  return finding


def throttle_finding(throttled: int) -> Finding | None:
  """Return ``LOAD-THROTTLED`` when the site answered 429 repeatedly.

  Args:
    throttled (int): ``Limiter.throttled`` at the end of the run.

  Returns:
    Finding | None: ``warn`` finding, or None below
    ``LOAD_THROTTLED_AFTER``.

  Examples:
    >>> throttle_finding(3).id
    'LOAD-THROTTLED'
    >>> throttle_finding(1) is None
    True
  """
  if throttled < LOAD_THROTTLED_AFTER:
    return None
  return Finding(
    id="LOAD-THROTTLED",
    severity="warn",
    layer="load",
    why_live="edge",
    message=f"site answered 429 {throttled} times; limiter slowed down",
    actual=throttled,
  )

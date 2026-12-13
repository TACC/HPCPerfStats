"""Finding model shared by every smoke check, plus the harness error type.

Attributes:
  SEVERITIES (tuple[str, ...]): Allowed ``Finding.severity`` values.
  LAYERS (tuple[str, ...]): Allowed ``Finding.layer`` values.
  WHY_LIVE (tuple[str, ...]): Allowed ``Finding.why_live`` tags (the reason a
    check needs the live site instead of the unit suite).
  FAULT_LAYERS (tuple[str, ...]): Allowed ``Finding.fault_layer`` values.
  BODY_EXCERPT_MAX (int): Maximum characters of ``body_excerpt`` kept.
  ID_PATTERN (re.Pattern[str]): UPPER-KEBAB shape of check and finding ids.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

SEVERITIES = ("fail", "warn", "info", "skipped", "n/a")
LAYERS = (
  "preflight",
  "coverage",
  "auth",
  "api",
  "data",
  "browser",
  "access",
  "a11y",
  "edge",
  "deploy",
  "quality",
  "load",
  "tools",
  "harness",
)
WHY_LIVE = (
  "edge",
  "real-auth",
  "real-data",
  "deploy-skew",
  "cross-layer",
  "browser-runtime",
  "data-quality",
)
FAULT_LAYERS = (
  "data",
  "api",
  "api_stale_cache",
  "frontend",
  "api_error",
  "unknown",
)
BODY_EXCERPT_MAX = 2048
ID_PATTERN = re.compile(r"[A-Z0-9][A-Z0-9-]*")


@dataclass
class Finding:
  """One result of a smoke check, serialised into ``report.json``.

  Attributes:
    id (str): UPPER-KEBAB check or finding id (``AUTH-ANON-401``).
    severity (str): One of ``SEVERITIES``.
    layer (str): One of ``LAYERS``.
    why_live (str): One of ``WHY_LIVE``.
    message (str): Human summary.
    url (str | None): URL exercised, when one applies.
    role (str | None): Client role (``anon``, ``operator``, ``nonstaff``,
      ``oauth``).
    expected (Any): Expected value (JSON-serialisable after conversion).
    actual (Any): Observed value.
    truth (dict | None): ``{"db": ..., "api": ..., "page": ...}`` evidence.
    fault_layer (str | None): One of ``FAULT_LAYERS`` for data mismatches.
    http_status (int | None): HTTP status of the response checked.
    body_excerpt (str | None): Response body excerpt, cut to
      ``BODY_EXCERPT_MAX`` characters on serialisation.
    timing_ms (float | None): Request or page timing.
    request_id (str | None): ``X-Request-ID`` of the response.
    repro (str | None): curl command using ``$HPCPERFSTATS_API_KEY``.
    artifacts (list[str]): Report-relative artifact paths (screenshots).
    suspect_files (list[str]): Checkout paths likely at fault.
    db_queries (list[dict]): SQL templates and parameters that ran.
    log_window (dict | None): ``{"since": iso, "until": iso}`` for log merge.
    log_excerpts (list[str]): Report-relative log files the wrapper fills.
    tags (list[str]): Free tags such as ``flaky`` or ``record-only``.
    covers (list[str]): Route templates or page_map views exercised.
  """

  id: str
  severity: str
  layer: str
  why_live: str
  message: str = ""
  url: str | None = None
  role: str | None = None
  expected: Any = None
  actual: Any = None
  truth: dict | None = None
  fault_layer: str | None = None
  http_status: int | None = None
  body_excerpt: str | None = None
  timing_ms: float | None = None
  request_id: str | None = None
  repro: str | None = None
  artifacts: list[str] = field(default_factory=list)
  suspect_files: list[str] = field(default_factory=list)
  db_queries: list[dict] = field(default_factory=list)
  log_window: dict | None = None
  log_excerpts: list[str] = field(default_factory=list)
  tags: list[str] = field(default_factory=list)
  covers: list[str] = field(default_factory=list)

  def validate(self) -> None:
    """Reject a finding whose enumerated fields hold unknown values.

    Returns:
      None

    Raises:
      ValueError: When ``id`` is not UPPER-KEBAB or ``severity``, ``layer``,
        ``why_live``, ``fault_layer`` or ``log_window`` is invalid.

    Examples:
      >>> Finding("X", "info", "api", "edge").validate()
    """
    if not ID_PATTERN.fullmatch(self.id or ""):
      raise ValueError(f"finding id {self.id!r} is not UPPER-KEBAB")
    for name, value, allowed in (
      ("severity", self.severity, SEVERITIES),
      ("layer", self.layer, LAYERS),
      ("why_live", self.why_live, WHY_LIVE),
    ):
      if value not in allowed:
        raise ValueError(f"{self.id}: {name} {value!r} not in {allowed}")
    if self.fault_layer is not None and self.fault_layer not in FAULT_LAYERS:
      raise ValueError(
        f"{self.id}: fault_layer {self.fault_layer!r} not in {FAULT_LAYERS}"
      )
    if self.log_window is not None and set(self.log_window) != {
      "since",
      "until",
    }:
      raise ValueError(f"{self.id}: log_window needs exactly since/until")

  def to_dict(self) -> dict:
    """Return the validated finding as a plain dict for ``report.json``.

    ``body_excerpt`` is cut to ``BODY_EXCERPT_MAX`` characters; list fields
    are copied so later edits to the finding do not leak into the dict.

    Returns:
      dict: Field name to value; values are not yet JSON-converted or
      redacted (``report.write_report`` does both).

    Raises:
      ValueError: Propagated from ``validate``.

    Examples:
      >>> Finding(
      ...   "X", "warn", "edge", "edge", body_excerpt="a" * 3000
      ... ).to_dict()["body_excerpt"].__len__()
      2048
    """
    self.validate()
    excerpt = self.body_excerpt
    if excerpt is not None and len(excerpt) > BODY_EXCERPT_MAX:
      excerpt = excerpt[:BODY_EXCERPT_MAX]
    return {
      "id": self.id,
      "severity": self.severity,
      "layer": self.layer,
      "why_live": self.why_live,
      "message": self.message,
      "url": self.url,
      "role": self.role,
      "expected": self.expected,
      "actual": self.actual,
      "truth": self.truth,
      "fault_layer": self.fault_layer,
      "http_status": self.http_status,
      "body_excerpt": excerpt,
      "timing_ms": self.timing_ms,
      "request_id": self.request_id,
      "repro": self.repro,
      "artifacts": list(self.artifacts),
      "suspect_files": list(self.suspect_files),
      "db_queries": list(self.db_queries),
      "log_window": dict(self.log_window) if self.log_window else None,
      "log_excerpts": list(self.log_excerpts),
      "tags": list(self.tags),
      "covers": list(self.covers),
    }


class HarnessError(Exception):
  """Blocking harness failure (preflight, login, coverage, DB): exit code 3.

  Subclasses ``Exception``; the CLI turns it into a ``layer="harness"`` fail
  finding named ``finding_id`` unless a finding with that id was already
  emitted.

  Attributes:
    finding_id (str): UPPER-KEBAB id of the finding to record.
    message (str): Human explanation (must not contain secret values).
  """

  def __init__(self, finding_id: str, message: str) -> None:
    """Store the finding id and message and pass both to ``Exception``.

    Args:
      finding_id (str): UPPER-KEBAB id such as ``PREFLIGHT-DB-UNREACHABLE``.
      message (str): Human explanation.

    Returns:
      None

    Examples:
      >>> HarnessError("PREFLIGHT-DB", "down").finding_id
      'PREFLIGHT-DB'
    """
    super().__init__(f"{finding_id}: {message}")
    self.finding_id = finding_id
    self.message = message


def iso_z(moment: datetime) -> str:
  """Format a datetime as second-precision UTC ISO 8601 with a ``Z`` suffix.

  Args:
    moment (datetime): Aware datetime (naive values are taken as UTC).

  Returns:
    str: ``YYYY-MM-DDTHH:MM:SSZ``.

  Examples:
    >>> iso_z(datetime(2026, 11, 30, 15, 0, tzinfo=UTC))
    '2026-11-30T15:00:00Z'
  """
  if moment.tzinfo is None:
    moment = moment.replace(tzinfo=UTC)
  return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def log_window_around(
  start: datetime, end: datetime | None = None, pad_seconds: int = 30
) -> dict:
  """Build a ``Finding.log_window`` padded on both sides of an event.

  Args:
    start (datetime): When the failing request or page load began.
    end (datetime | None): When it ended; ``start`` when ``None``.
    pad_seconds (int): Seconds added before ``start`` and after ``end`` to
      absorb clock skew between the containers.

  Returns:
    dict: ``{"since": iso_z, "until": iso_z}``.

  Examples:
    >>> log_window_around(datetime(2026, 11, 30, 15, 0, tzinfo=UTC))
    {'since': '2026-11-30T14:59:30Z', 'until': '2026-11-30T15:00:30Z'}
  """
  pad = timedelta(seconds=pad_seconds)
  return {
    "since": iso_z(start - pad),
    "until": iso_z((end or start) + pad),
  }

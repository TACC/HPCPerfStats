"""
Staff Admin Monitor telemetry-health scan over recent host_data.

Reports severity-classified findings (actionable core missing/all-zero vs
informational idle zeros), joins Valkey ``monitor_identity`` for sampled hosts,
and authors ``monitor_handoff_markdown`` for monitor-focused agent handoffs.
Scoped to a Valkey ``recent_host`` sample (not a site-wide hypertable GROUP BY).
Excludes names containing ``error`` (case-insensitive). Soft-fails on
PostgreSQL statement timeout or an empty Valkey inventory.

Attributes:
  ACTIONABLE_FINDING_KINDS: Finding kinds shown by default in UI/handoff.
  ALL_ZERO_RESULT_LIMIT: Max all-zero (type, event) rows retained overall.
  EXPECTED_CORE_TYPES: Small always-on CPU-node type list for missing checks.
  HOST_BATCH_SIZE: Hosts per ``host = ANY`` SQL batch.
  HOST_SAMPLE_LIMIT: Max Valkey FQDNs included in the aggregate scan.
  INFORMATIONAL_ALL_ZERO_CAP: Cap for low-severity all-zero findings retained.
  STATEMENT_TIMEOUT_MS: Per-query PostgreSQL statement_timeout (milliseconds).
  TELEMETRY_HEALTH_SCAN_BUDGET_MS: Whole-scan time budget (milliseconds)
    shared by every statement; kept below the nginx ``proxy_read_timeout``.
  TRANSIENT_SENTINEL_CODES: Flapping-source codes behind
    ``transient_sentinel_rate`` (read failed, failure backoff).
  TRANSIENT_SENTINEL_RATE_FRAC: Window share of those codes' runs that raises
    ``transient_sentinel_rate`` for a host's type/event.
  WINDOW_HOURS: Lookback window for the aggregate scan.
  _SENTINEL_CODE_SQL: Per-row sentinel bucket (the negative code, else 0).
  logger: Module logger for soft-fail warnings.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from django.core.cache import cache
from django.db import connection, transaction
from django.utils import timezone as dj_timezone

from hpcperfstats.dbload.lib.monitor_naming.canonical import (
  HOST_BLOCK_TYPE,
  HOST_CPU_TYPE,
  HOST_MEM_TYPE,
  HOST_NET_TYPE,
  HOST_NUMA_TYPE,
)
from hpcperfstats.lib import monitor_sentinel
from hpcperfstats.lib.monitor_identity import load_monitor_identities_for_hosts
from hpcperfstats.site.lib.machine.cache_utils import (
  KEY_ADMIN_TELEMETRY_HEALTH,
  TIMEOUT_ADMIN_STATS,
  get_valkey_client,
)
from hpcperfstats.site.lib.machine.host_data_latest import (
  list_recent_host_fqdns_from_valkey,
)

logger = logging.getLogger(__name__)

# Lookback for post-deploy "is the monitor emitting numbers?" checks.
WINDOW_HOURS = 12

# Bound each statement (aggregate batches and the sentinel run read);
# host-scoped scans should finish well under this.
STATEMENT_TIMEOUT_MS = 45_000

# One budget for the whole scan, below nginx proxy_read_timeout
# (services-conf/nginx-django-proxy-common.inc) so the browser gets the
# partial answer instead of a 504; the headroom covers the Valkey identity
# read and the response.
TELEMETRY_HEALTH_SCAN_BUDGET_MS = 100_000

# Caps response size only (does not reduce aggregate scan cost).
ALL_ZERO_RESULT_LIMIT = 500

# Informational (non-core) all-zero findings retained for optional expand.
INFORMATIONAL_ALL_ZERO_CAP = 50

# Cap Valkey inventory sample (hpcperfstats04 EXPLAIN: 8 hosts ~1.88e6 cost).
HOST_SAMPLE_LIMIT = 16

# Hosts per ``host = ANY`` batch (two batches max at HOST_SAMPLE_LIMIT).
HOST_BATCH_SIZE = 8

# Deliberately small: types expected on every CPU node in this fleet.
EXPECTED_CORE_TYPES: tuple[str, ...] = (
  HOST_CPU_TYPE,
  HOST_MEM_TYPE,
  HOST_BLOCK_TYPE,
  HOST_NET_TYPE,
  HOST_NUMA_TYPE,
)

# host_data ``value < 0`` is a monitor value sentinel, never data.
_SENTINEL_CODE_SQL = "CASE WHEN value < 0 THEN value::int ELSE 0 END"

TRANSIENT_SENTINEL_CODES: frozenset[int] = frozenset(
  c.code
  for c in monitor_sentinel.CATALOG.values()
  if c.slug in ("READ_FAILED", "BACKOFF")
)

TRANSIENT_SENTINEL_RATE_FRAC = 0.05

ACTIONABLE_FINDING_KINDS: frozenset[str] = frozenset(
  {
    "incomplete_scan",
    "missing_core_type",
    "all_zero_core_event",
  }
)


class EmptyRecentHostInventory(Exception):
  """Raised when Valkey has no ``recent_host:*`` FQDNs to sample."""


class ScanBudgetExhausted(Exception):
  """Raised before a statement when the whole-scan budget is spent."""


class ScanBudget:
  """
  One time budget shared by every statement of a telemetry-health scan.

  Each statement runs under ``min(STATEMENT_TIMEOUT_MS, remaining budget)``.
  A statement cancelled under a cap that the remaining budget lowered, or
  one that would start with no budget left, ends the scan: the caller keeps
  what the finished statements returned and reports ``note``.

  Attributes:
    budget_ms (int): Whole-scan budget in milliseconds.
    note (str | None): Operator-facing note once the scan was cut short.
    _clock (Callable[[], float]): Monotonic seconds.
    _start (float): Clock reading when the scan began.
    _cap_ms (int): Timeout given to the latest statement.
  """

  def __init__(
    self,
    budget_ms: int = TELEMETRY_HEALTH_SCAN_BUDGET_MS,
    clock: Callable[[], float] = time.monotonic,
  ) -> None:
    """
    Start the budget clock.

    Args:
      budget_ms (int): Whole-scan budget; tests pass a small one.
      clock (Callable[[], float]): Monotonic seconds; tests pass a fake.

    Returns:
      None

    Examples:
      >>> ScanBudget(1000, clock=lambda: 5.0).budget_ms
      1000
    """
    self.budget_ms = int(budget_ms)
    self.note: str | None = None
    self._clock = clock
    self._start = clock()
    self._cap_ms = STATEMENT_TIMEOUT_MS

  def elapsed_ms(self) -> int:
    """
    Milliseconds since the scan began.

    Returns:
      int: Elapsed time.

    Examples:
      >>> ScanBudget(1000, clock=lambda: 5.0).elapsed_ms()
      0
    """
    return int((self._clock() - self._start) * 1000)

  def statement_timeout_ms(self) -> int:
    """
    Timeout for the next statement: the remaining budget, at most
    ``STATEMENT_TIMEOUT_MS``.

    Returns:
      int: Milliseconds for ``SET LOCAL statement_timeout``.

    Raises:
      ScanBudgetExhausted: When the budget is spent or the scan was
        already cut short.

    Examples:
      >>> ScanBudget(1000, clock=lambda: 5.0).statement_timeout_ms()
      1000
    """
    remaining = self.budget_ms - self.elapsed_ms()
    if self.note is not None or remaining <= 0:
      raise ScanBudgetExhausted("telemetry health scan budget spent")
    self._cap_ms = min(STATEMENT_TIMEOUT_MS, remaining)
    return self._cap_ms

  def cut_short(self, exc: BaseException) -> bool:
    """
    Record the end of the scan when ``exc`` comes from the budget.

    Args:
      exc (BaseException): Error raised while a statement ran or before it
        started.

    Returns:
      bool: True (and ``note`` is set) for ``ScanBudgetExhausted`` or a
      statement timeout under a budget-lowered cap; False for any other
      error, including a timeout at the full ``STATEMENT_TIMEOUT_MS``.

    Examples:
      >>> budget = ScanBudget(1000, clock=lambda: 5.0)
      >>> budget.cut_short(ScanBudgetExhausted()), budget.note is not None
      (True, True)
      >>> ScanBudget(1000).cut_short(RuntimeError("x"))
      False
    """
    budget_capped = self._cap_ms < STATEMENT_TIMEOUT_MS
    if not isinstance(exc, ScanBudgetExhausted) and not (
      budget_capped and _is_statement_timeout(exc)
    ):
      return False
    self.note = self.note or (
      f"Telemetry health scan stopped after {self.elapsed_ms() // 1000} s "
      f"at its {self.budget_ms // 1000} s budget; results are partial "
      "(not a healthy signal)."
    )
    return True


def _finding(
  *,
  kind: str,
  severity: str,
  message: str,
  type_name: str | None = None,
  event_name: str | None = None,
  row_count: int | None = None,
  fqdn: str | None = None,
  sentinel_codes: Mapping[int, int] | None = None,
) -> dict[str, Any]:
  """
  Build one severity-classified finding for the telemetry_health payload.

  Args:
    kind (str): Stable finding kind (e.g. ``missing_core_type``).
    severity (str): ``high``, ``medium``, or ``low``.
    message (str): Operator-facing one-line explanation.
    type_name (str | None): Optional monitor type name.
    event_name (str | None): Optional event name.
    row_count (int | None): Optional row count for all-zero findings.
    fqdn (str | None): Optional host FQDN for per-host findings.
    sentinel_codes (Mapping[int, int] | None): Optional sentinel code ->
      row count, emitted as ``{slug: count}``.

  Returns:
    dict[str, Any]: Finding mapping (omits None optional fields).

  Examples:
    >>> _finding(
    ...   kind="missing_core_type",
    ...   severity="high",
    ...   message="missing",
    ...   type_name="host_mem",
    ... )["kind"]
    'missing_core_type'
  """
  out: dict[str, Any] = {
    "kind": kind,
    "severity": severity,
    "message": message,
  }
  if sentinel_codes:
    out["sentinel_codes"] = {
      monitor_sentinel.lookup(int(c)).slug: int(n)
      for c, n in sorted(sentinel_codes.items(), reverse=True)
    }
  if type_name is not None:
    out["type"] = type_name
  if event_name is not None:
    out["event"] = event_name
  if row_count is not None:
    out["row_count"] = int(row_count)
  if fqdn is not None:
    out["fqdn"] = fqdn
  return out


def _format_monitor_handoff_markdown(
  *,
  computed_at_iso: str,
  window_hours: int,
  hosts_sampled_fqdns: Sequence[str],
  monitor_identities: Sequence[Mapping[str, Any]],
  findings: Sequence[Mapping[str, Any]],
  timed_out: bool,
  error: str | None,
  truncated: bool,
  informational_truncated: bool,
  informational_count: int,
) -> str:
  """
  Author the monitor-focused Markdown handoff report for Admin Copy.

  Args:
    computed_at_iso (str): ISO timestamp of the scan.
    window_hours (int): Lookback hours.
    hosts_sampled_fqdns (Sequence[str]): Sampled Valkey FQDNs.
    monitor_identities (Sequence[Mapping[str, Any]]): Joined identity docs.
    findings (Sequence[Mapping[str, Any]]): Classified findings list.
    timed_out (bool): Incomplete-scan flag.
    error (str | None): Soft-fail error text.
    truncated (bool): Whether actionable all-zeros hit the hard cap.
    informational_truncated (bool): Whether informational zeros were capped.
    informational_count (int): Count of informational all-zero findings.

  Returns:
    str: Markdown report body.

  Examples:
    >>> md = _format_monitor_handoff_markdown(
    ...   computed_at_iso="2024-01-01T00:00:00+00:00",
    ...   window_hours=12,
    ...   hosts_sampled_fqdns=["a.example.com"],
    ...   monitor_identities=[],
    ...   findings=[],
    ...   timed_out=False,
    ...   error=None,
    ...   truncated=False,
    ...   informational_truncated=False,
    ...   informational_count=0,
    ... )
    >>> "Telemetry health handoff" in md
    True
  """
  lines: list[str] = [
    "# Telemetry health handoff (Admin Monitor)",
    "",
    f"- computed_at: `{computed_at_iso}`",
    f"- window_hours: {int(window_hours)}",
    f"- hosts_sampled: {len(hosts_sampled_fqdns)}",
  ]
  if hosts_sampled_fqdns:
    lines.append(
      "- sampled_fqdns: " + ", ".join(f"`{h}`" for h in hosts_sampled_fqdns)
    )
  lines.extend(["", "## Monitor signatures", ""])
  if not monitor_identities:
    lines.append(
      "No `monitor_identity:{fqdn}` Valkey documents for sampled hosts "
      "(slug pending RPM / listend identity not yet written)."
    )
  else:
    for ident in monitor_identities:
      fqdn = str(ident.get("fqdn") or "?")
      ver = ident.get("package_version") or "unknown"
      slug = ident.get("capability_slug")
      slug_txt = slug if slug else "slug pending RPM"
      uname = ident.get("uname") or "-"
      schema = ident.get("schema_types") or []
      schema_note = (
        f"{len(schema)} type(s) in last `!` schema"
        if schema
        else "no `!` schema types stored"
      )
      lines.append(
        f"- `{fqdn}` - version `{ver}`, build `{slug_txt}`, "
        f"uname `{uname}`, {schema_note}"
      )
  lines.extend(["", "## Interpretation", ""])
  if timed_out:
    lines.append(
      "**Incomplete scan - do not conclude healthy or broken.** "
      + (error or "Results are incomplete.")
    )
  else:
    lines.append(
      "Actionable findings below are core missing types and core "
      "all-zero events only. Idle IB/GPU/PMC zeros are informational "
      "and omitted from the primary tables (may be normal)."
    )
    lines.append("")
    lines.append(
      "When a host identity has `schema_types`: type not in last `!` "
      "schema -> not expected from this binary; type in schema but "
      "missing from `host_data` -> emit/ingest gap."
    )
  lines.append("")
  lines.append(
    "Monitor `$build {capability_slug}` emit is a separate "
    "monitor-workspace task; consumer already tolerates a missing slug."
  )

  # Primary handoff tables: actionable kinds + signature_absent.
  primary = [
    f
    for f in findings
    if str(f.get("kind") or "")
    in ACTIONABLE_FINDING_KINDS | {"signature_absent"}
  ]

  lines.extend(["", "## Actionable findings", ""])
  if timed_out:
    lines.append(
      "Scan incomplete - no actionable anomaly tables (do not invent "
      "missing-core from a failed query)."
    )
  elif not primary:
    lines.append("None.")
  else:
    lines.append("| Severity | Kind | Detail |")
    lines.append("|----------|------|--------|")
    for f in primary:
      detail = str(f.get("message") or "")
      type_name = f.get("type")
      event_name = f.get("event")
      if type_name and event_name:
        detail = f"`{type_name}` / `{event_name}` - {detail}"
      elif type_name:
        detail = f"`{type_name}` - {detail}"
      fqdn = f.get("fqdn")
      if fqdn:
        detail = f"`{fqdn}` - {detail}"
      lines.append(f"| {f.get('severity')} | `{f.get('kind')}` | {detail} |")

  if truncated:
    lines.extend(
      [
        "",
        "_Actionable all-zero list truncated at the hard cap._",
      ]
    )
  if informational_count:
    note = (
      f"{informational_count} informational all-zero "
      f"(type, event) pair(s) omitted from primary tables"
    )
    if informational_truncated:
      note += " (list capped)"
    lines.extend(["", f"_{note}._"])

  lines.extend(
    [
      "",
      "## Out of scope / anti-patterns",
      "",
      "- Do **not** run a site-wide `host_data` `GROUP BY type, event`.",
      "- Incomplete scan ≠ healthy; do not treat empty anomaly lists "
      "on timeout as a clean bill of health.",
      "- Do not treat idle IB/GPU/PMC zeros as stuck core telemetry "
      "without schema/identity context.",
      "",
    ]
  )
  return "\n".join(lines)


def build_telemetry_health_payload(
  type_event_rows: Sequence[Mapping[str, Any]],
  *,
  computed_at: datetime | None = None,
  timed_out: bool = False,
  error: str | None = None,
  expected_core_types: Sequence[str] | None = None,
  all_zero_limit: int | None = None,
  hosts_sampled: int | None = None,
  hosts_sampled_fqdns: Sequence[str] | None = None,
  monitor_identities: Sequence[Mapping[str, Any]] | None = None,
  sentinel_run_shares: Sequence[Mapping[str, Any]] | None = None,
  scan_incomplete_note: str | None = None,
) -> dict[str, Any]:
  """
  Build the Admin Monitor ``telemetry_health`` response from aggregate rows.

  Each input row must provide ``type``, ``event``, ``row_count``, and
  ``has_nonzero`` (truthy when any sample had non-zero ``value`` or ``arc``).
  Classifies all-zero pairs into actionable core vs informational other, and
  always authors ``monitor_handoff_markdown``.

  Args:
    type_event_rows (Sequence[Mapping[str, Any]]): Aggregated (type, event)
      rows from the bounded ``host_data`` scan.
    computed_at (datetime | None): ISO timestamp source; defaults to now
      (UTC-aware).
    timed_out (bool): When True, anomaly lists are empty and
      ``timed_out`` is set so the UI cannot show a false healthy signal.
    error (str | None): Operator-facing error/timeout message, or None.
    expected_core_types (Sequence[str] | None): Core types to require; defaults
      to ``EXPECTED_CORE_TYPES``. Tests pass a custom set; production uses
      the default.
    all_zero_limit (int | None): Max actionable all-zero pairs returned;
      defaults to ``ALL_ZERO_RESULT_LIMIT``. Tests pass a small cap;
      production uses the default.
    hosts_sampled (int | None): Count of Valkey FQDNs included in the scan;
      included in ``ok_summary`` when not None.
    hosts_sampled_fqdns (Sequence[str] | None): Sampled FQDN list.
    sentinel_run_shares (Sequence[Mapping[str, Any]] | None): Rows of
      :func:`_fetch_sentinel_run_shares` (``fqdn``, ``type``, ``event``,
      ``code``, ``share``) for the ``persistent_not_updated`` and
      ``transient_sentinel_rate`` findings.
    monitor_identities (Sequence[Mapping[str, Any]] | None): Valkey identity
      documents for sampled hosts.
    scan_incomplete_note (str | None): ``ScanBudget.note`` when the scan
      budget cut the scan short: the rows are partial, an
      ``incomplete_scan`` finding carries the note, and it is the error
      text of a timed-out payload.

  Returns:
    dict[str, Any]: Wire-ready ``telemetry_health`` mapping including
    ``findings``, ``hosts_sampled_fqdns``, ``monitor_identities``,
    ``monitor_handoff_markdown``, ``scan_incomplete`` /
    ``scan_incomplete_note``, plus legacy ``all_zero_events`` /
    ``missing_core_types`` (actionable-only for quiet defaults).

  Examples:
    >>> payload = build_telemetry_health_payload(
    ...   [
    ...     {
    ...       "type": "host_cpu",
    ...       "event": "user",
    ...       "row_count": 10,
    ...       "has_nonzero": False,
    ...     },
    ...     {
    ...       "type": "host_ib",
    ...       "event": "xmit",
    ...       "row_count": 3,
    ...       "has_nonzero": False,
    ...     },
    ...   ],
    ...   computed_at=datetime(2024, 1, 1, tzinfo=UTC),
    ...   hosts_sampled=8,
    ...   hosts_sampled_fqdns=["a.example.com"],
    ...   expected_core_types=("host_cpu", "host_mem"),
    ... )
    >>> payload["all_zero_events"][0]["type"]
    'host_cpu'
    >>> any(f["kind"] == "all_zero_other_event" for f in payload["findings"])
    True
    >>> "Actionable findings" in payload["monitor_handoff_markdown"]
    True
  """
  cores = tuple(expected_core_types or EXPECTED_CORE_TYPES)
  core_set = set(cores)
  limit = (
    ALL_ZERO_RESULT_LIMIT
    if all_zero_limit is None
    else max(0, int(all_zero_limit))
  )
  when = computed_at or dj_timezone.now()
  if when.tzinfo is None:
    when = when.replace(tzinfo=UTC)
  fqdns = [str(h) for h in (hosts_sampled_fqdns or []) if h]
  identities = [dict(m) for m in (monitor_identities or [])]
  identity_by_fqdn = {
    str(m.get("fqdn") or ""): m for m in identities if m.get("fqdn")
  }

  def _ok_summary(
    *,
    nonzero_pairs: int,
    scanned_note: str,
  ) -> dict[str, Any]:
    """
    Build the ``ok_summary`` mapping, optionally including sample size.

    Args:
      nonzero_pairs (int): Count of (type, event) pairs with a non-zero
        sample.
      scanned_note (str): Human-readable scan summary for the panel.

    Returns:
      dict[str, Any]: ``ok_summary`` wire fragment.

    Examples:
      >>> _ok_summary(nonzero_pairs=1, scanned_note="ok")[
      ...   "nonzero_type_event_pairs"
      ... ]
      1
    """
    summary: dict[str, Any] = {
      "nonzero_type_event_pairs": nonzero_pairs,
      "scanned_note": scanned_note,
    }
    if hosts_sampled is not None:
      summary["hosts_sampled"] = int(hosts_sampled)
    elif fqdns:
      summary["hosts_sampled"] = len(fqdns)
    return summary

  incomplete = {
    "scan_incomplete": scan_incomplete_note is not None,
    "scan_incomplete_note": scan_incomplete_note,
  }
  if timed_out:
    err = (
      error
      or scan_incomplete_note
      or (
        "Telemetry health query timed out; results are incomplete "
        "(not a healthy signal)."
      )
    )
    findings = [_finding(kind="incomplete_scan", severity="high", message=err)]
    md = _format_monitor_handoff_markdown(
      computed_at_iso=when.isoformat(),
      window_hours=WINDOW_HOURS,
      hosts_sampled_fqdns=fqdns,
      monitor_identities=identities,
      findings=findings,
      timed_out=True,
      error=err,
      truncated=False,
      informational_truncated=False,
      informational_count=0,
    )
    return {
      "window_hours": WINDOW_HOURS,
      "computed_at": when.isoformat(),
      "timed_out": True,
      "error": err,
      "all_zero_events": [],
      "missing_core_types": [],
      "truncated": False,
      "hosts_sampled_fqdns": fqdns,
      "monitor_identities": identities,
      "findings": findings,
      "monitor_handoff_markdown": md,
      **incomplete,
      "ok_summary": _ok_summary(
        nonzero_pairs=0,
        scanned_note=(
          f"Scan timed out within {WINDOW_HOURS}h window; "
          "expand again or refresh after load eases."
        ),
      ),
    }

  observed_types: set[str] = set()
  actionable_zeros: list[dict[str, Any]] = []
  findings: list[dict[str, Any]] = []
  if scan_incomplete_note is not None:
    findings.append(
      _finding(
        kind="incomplete_scan", severity="high", message=scan_incomplete_note
      )
    )
  nonzero_pairs = 0
  truncated = False
  informational_truncated = False
  informational_count = 0

  # Prefer core all-zeros first so the actionable cap is not wasted on IB/GPU.
  zero_rows: list[Mapping[str, Any]] = []
  for row in type_event_rows:
    type_name = str(row.get("type") or "")
    if type_name:
      observed_types.add(type_name)
    codes = dict(row.get("sentinel_codes") or {})
    if codes and type_name in core_set:
      findings.append(
        _finding(
          kind="sentinel_core_event",
          severity="medium",
          message=(
            "Core type/event has monitor value sentinels (values the "
            "monitor could not read) in the sampled window."
          ),
          type_name=type_name,
          event_name=str(row.get("event") or ""),
          row_count=int(row.get("row_count") or 0),
          sentinel_codes=codes,
        )
      )
    if bool(row.get("has_nonzero")):
      nonzero_pairs += 1
      continue
    # Rows that are all sentinels are unreadable, not all-zero.
    if codes and sum(codes.values()) >= int(row.get("row_count") or 0):
      continue
    zero_rows.append(row)

  def _zero_sort_key(row: Mapping[str, Any]) -> tuple[int, str, str]:
    """
    Sort all-zero rows so core types precede informational ones.

    Args:
      row (Mapping[str, Any]): Aggregate row with ``type`` / ``event``.

    Returns:
      tuple[int, str, str]: Sort key (core first, then type, event).

    Examples:
      >>> _zero_sort_key({"type": "host_cpu", "event": "user"})[0]
      0
    """
    t = str(row.get("type") or "")
    return (0 if t in core_set else 1, t, str(row.get("event") or ""))

  for row in sorted(zero_rows, key=_zero_sort_key):
    type_name = str(row.get("type") or "")
    event_name = str(row.get("event") or "")
    row_count = int(row.get("row_count") or 0)
    if type_name in core_set:
      if len(actionable_zeros) < limit:
        actionable_zeros.append(
          {
            "type": type_name,
            "event": event_name,
            "row_count": row_count,
          }
        )
        findings.append(
          _finding(
            kind="all_zero_core_event",
            severity="high",
            message=(
              "Core type/event is all-zero over the sampled "
              "window (investigation signal)."
            ),
            type_name=type_name,
            event_name=event_name,
            row_count=row_count,
          )
        )
      else:
        truncated = True
    else:
      informational_count += 1
      if informational_count <= INFORMATIONAL_ALL_ZERO_CAP:
        findings.append(
          _finding(
            kind="all_zero_other_event",
            severity="low",
            message=(
              "Non-core type/event is all-zero; may be normal "
              "idle or sparse telemetry."
            ),
            type_name=type_name,
            event_name=event_name,
            row_count=row_count,
          )
        )
      else:
        informational_truncated = True

  missing = [t for t in cores if t not in observed_types]
  for type_name in missing:
    findings.append(
      _finding(
        kind="missing_core_type",
        severity="high",
        message=(
          "Expected core monitor type has zero rows in the sampled window."
        ),
        type_name=type_name,
      )
    )

  for fqdn in fqdns:
    if fqdn not in identity_by_fqdn:
      findings.append(
        _finding(
          kind="signature_absent",
          severity="medium",
          message=(
            "No Valkey monitor_identity for this sampled host "
            "(slug pending / identity not yet written)."
          ),
          fqdn=fqdn,
        )
      )

  findings.extend(sentinel_run_findings(sentinel_run_shares or ()))
  actionable_findings = [
    f for f in findings if str(f.get("kind") or "") in ACTIONABLE_FINDING_KINDS
  ]
  healthy = not actionable_findings and nonzero_pairs > 0
  sample_suffix = ""
  sampled_n = (
    hosts_sampled
    if hosts_sampled is not None
    else (len(fqdns) if fqdns else None)
  )
  if sampled_n is not None:
    sample_suffix = f" Sampled {int(sampled_n)} recently reporting host(s)."
  scanned_note = (
    f"Scanned non-error (type, event) pairs in the last {WINDOW_HOURS} hours; "
    f"{nonzero_pairs} pair(s) had at least one non-zero value or arc."
    f"{sample_suffix}"
  )
  if healthy:
    scanned_note = (
      f"No actionable all-zero or missing-core anomalies in the last "
      f"{WINDOW_HOURS} hours ({nonzero_pairs} non-zero type/event pair(s))."
      f"{sample_suffix}"
    )
    if informational_count:
      scanned_note += (
        f" {informational_count} informational all-zero pair(s) "
        "hidden by default."
      )

  md = _format_monitor_handoff_markdown(
    computed_at_iso=when.isoformat(),
    window_hours=WINDOW_HOURS,
    hosts_sampled_fqdns=fqdns,
    monitor_identities=identities,
    findings=findings,
    timed_out=False,
    error=error,
    truncated=truncated,
    informational_truncated=informational_truncated,
    informational_count=informational_count,
  )

  return {
    "window_hours": WINDOW_HOURS,
    "computed_at": when.isoformat(),
    "timed_out": False,
    "error": error,
    "all_zero_events": actionable_zeros,
    "missing_core_types": missing,
    "truncated": truncated,
    "hosts_sampled_fqdns": fqdns,
    "monitor_identities": identities,
    "findings": findings,
    "monitor_handoff_markdown": md,
    **incomplete,
    "ok_summary": _ok_summary(
      nonzero_pairs=nonzero_pairs,
      scanned_note=scanned_note,
    ),
  }


def sentinel_run_findings(
  shares: Sequence[Mapping[str, Any]],
  *,
  not_updated_frac: float | None = None,
) -> list[dict[str, Any]]:
  """
  Staff findings from ``host_sentinel_summary`` window shares.

  ``persistent_not_updated``: ``NOT_UPDATED`` (-1) runs cover more than
  ``[PORTAL] telemetry_persistent_not_updated_frac`` of the window for a
  host's type/event. Every monitor failure site sets an explicit code, so a
  persistent ``-1`` is an uncovered failure path (a monitor bug); a brief
  ``-1`` (one tick after a restart) is normal. ``transient_sentinel_rate``:
  read-failed / backoff runs cover more than ``TRANSIENT_SENTINEL_RATE_FRAC``,
  which points at flapping hardware or drivers before they fail for good.

  Args:
    shares (Sequence[Mapping[str, Any]]): ``fqdn``, ``type``, ``event``,
      ``code``, ``share`` rows.
    not_updated_frac (float | None): Threshold override; None reads INI.
      Tests pass a fixed threshold; production uses the default.

  Returns:
    list[dict[str, Any]]: Findings, by host, type and event.

  Examples:
    >>> sentinel_run_findings(
    ...   [
    ...     {
    ...       "fqdn": "h",
    ...       "type": "host_ib",
    ...       "event": "rx",
    ...       "code": -1,
    ...       "share": 0.9,
    ...     }
    ...   ],
    ...   not_updated_frac=0.5,
    ... )[0]["kind"]
    'persistent_not_updated'
  """
  if not_updated_frac is None:
    import hpcperfstats.dbload.lib.conf_parser as cfg

    not_updated_frac = cfg.get_telemetry_persistent_not_updated_frac()
  out: list[dict[str, Any]] = []
  flapping: dict[tuple[str, str, str], dict[int, float]] = {}
  for row in shares:
    code, share = int(row["code"]), float(row["share"])
    key = (str(row["fqdn"]), str(row["type"]), str(row["event"]))
    if code == -1 and share > not_updated_frac:
      out.append(
        _finding(
          kind="persistent_not_updated",
          severity="medium",
          message=(
            f"NOT_UPDATED (-1) covers {round(100 * share)}% of the window: "
            "a monitor failure path sets no reason code (instrumentation "
            "gap)."
          ),
          type_name=key[1],
          event_name=key[2],
          fqdn=key[0],
        )
      )
    elif code in TRANSIENT_SENTINEL_CODES:
      flapping.setdefault(key, {})[code] = share
  for (fqdn, type_name, event_name), by_code in sorted(flapping.items()):
    total = sum(by_code.values())
    if total <= TRANSIENT_SENTINEL_RATE_FRAC:
      continue
    out.append(
      _finding(
        kind="transient_sentinel_rate",
        severity="medium",
        message=(
          f"Read failures / backoff cover {round(100 * total)}% of the "
          "window: flapping hardware or driver."
        ),
        type_name=type_name,
        event_name=event_name,
        fqdn=fqdn,
        sentinel_codes={c: round(100 * v) for c, v in by_code.items()},
      )
    )
  return out


def _covered_seconds(intervals: Sequence[tuple[float, float]]) -> float:
  """
  Length of the union of ``[start, end]`` intervals (seconds).

  Archive and live ingest can write overlapping runs, so shares union them.

  Args:
    intervals (Sequence[tuple[float, float]]): Clipped intervals.

  Returns:
    float: Covered seconds.

  Examples:
    >>> _covered_seconds([(0, 10), (5, 20), (30, 31)])
    21.0
  """
  total = 0.0
  cur_lo = cur_hi = None
  for lo, hi in sorted(intervals):
    if cur_hi is None or lo > cur_hi:
      if cur_hi is not None:
        total += cur_hi - cur_lo
      cur_lo, cur_hi = lo, hi
    else:
      cur_hi = max(cur_hi, hi)
  if cur_hi is not None:
    total += cur_hi - cur_lo
  return float(total)


def _fetch_sentinel_run_shares(
  fqdns: Sequence[str],
  *,
  window_hours: int,
  now: datetime,
  budget: ScanBudget | None = None,
) -> list[dict[str, Any]]:
  """
  Window share of each host/type/event/code's sentinel runs.

  Reads only ``host_sentinel_summary`` (runs overlapping the window, host
  batches on its ``(host, start_time, end_time)`` index): share = union of
  run time inside the window / window time. No ``host_data`` scan. The
  batches share one transaction; each runs under the scan budget's
  statement timeout, like the aggregate scan. When the budget cuts the read
  short, the shares of the finished batches are returned.

  Args:
    fqdns (Sequence[str]): Sampled hosts.
    window_hours (int): Lookback hours.
    now (datetime): Window end.
    budget (ScanBudget | None): Scan budget shared with the aggregate scan;
      None starts a fresh one.

  Returns:
    list[dict[str, Any]]: ``fqdn``, ``type``, ``event``, ``code``, ``share``.

  Raises:
    Exception: Propagates DB errors other than a budget cut (including a
      timeout at the full ``STATEMENT_TIMEOUT_MS``) to the caller for
      soft-fail handling.

  Examples:
    >>> _fetch_sentinel_run_shares([], window_hours=12, now=dj_timezone.now())
    []
  """
  from hpcperfstats.site.lib.machine.models import host_sentinel_summary

  window_s = max(1, int(window_hours)) * 3600.0
  hi = now.timestamp()
  lo = hi - window_s
  start = datetime.fromtimestamp(lo, tz=UTC)
  batch = HOST_BATCH_SIZE
  spans: dict[tuple[str, str, str, int], list[tuple[float, float]]] = {}
  hosts = list(fqdns)
  if not hosts:
    return []
  budget = budget or ScanBudget()
  using = getattr(connection, "alias", None) or "default"
  try:
    with transaction.atomic(using=using):
      for i in range(0, len(hosts), batch):
        with connection.cursor() as cursor:
          cursor.execute(
            "SET LOCAL statement_timeout = %s", [budget.statement_timeout_ms()]
          )
        rows = list(
          host_sentinel_summary.objects.filter(
            host__in=hosts[i : i + batch],
            end_time__gte=start,
            start_time__lte=now,
          ).values_list(
            "host", "type", "event", "code", "start_time", "end_time"
          )
        )
        for host, typ, event, code, t0, t1 in rows:
          span = (max(lo, t0.timestamp()), min(hi, t1.timestamp()))
          spans.setdefault((host, typ, event, int(code)), []).append(span)
  except Exception as exc:
    if not budget.cut_short(exc):
      raise
  return [
    {
      "fqdn": host,
      "type": typ,
      "event": event,
      "code": code,
      "share": _covered_seconds(iv) / window_s,
    }
    for (host, typ, event, code), iv in sorted(spans.items())
  ]


def _is_statement_timeout(exc: BaseException) -> bool:
  """
  Return True when ``exc`` looks like a PostgreSQL statement timeout.

  Args:
    exc (BaseException): Exception raised by the DB driver or Django.

  Returns:
    bool: True when the message mentions canceling due to statement timeout.

  Examples:
    >>> class _E(Exception):
    ...   pass
    >>> _is_statement_timeout(
    ...   _E("canceling statement due to statement timeout")
    ... )
    True
    >>> _is_statement_timeout(_E("relation does not exist"))
    False
  """
  text = str(exc).lower()
  return "statement timeout" in text or "canceling statement" in text


def _merge_type_event_batches(
  batches: Sequence[Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
  """
  Merge per-batch (type, event) aggregates: sum counts, OR nonzero, and sum
  per-code sentinel row counts.

  Args:
    batches (Sequence[Sequence[Mapping[str, Any]]]): Rows from each
      ``host = ANY`` batch query.

  Returns:
    list[dict[str, Any]]: Merged rows sorted by ``(type, event)``.

  Examples:
    >>> _merge_type_event_batches(
    ...   [
    ...     [
    ...       {
    ...         "type": "a",
    ...         "event": "e",
    ...         "row_count": 1,
    ...         "has_nonzero": False,
    ...       }
    ...     ],
    ...     [
    ...       {
    ...         "type": "a",
    ...         "event": "e",
    ...         "row_count": 2,
    ...         "has_nonzero": True,
    ...       }
    ...     ],
    ...   ]
    ... )
    [{'type': 'a', 'event': 'e', 'row_count': 3, 'has_nonzero': True, 'sentinel_codes': {}}]
  """
  merged: dict[tuple[str, str], dict[str, Any]] = {}
  for batch in batches:
    for row in batch:
      type_name = str(row.get("type") or "")
      event_name = str(row.get("event") or "")
      key = (type_name, event_name)
      existing = merged.get(key)
      row_count = int(row.get("row_count") or 0)
      has_nonzero = bool(row.get("has_nonzero"))
      codes = dict(row.get("sentinel_codes") or {})
      if existing is None:
        merged[key] = {
          "type": type_name,
          "event": event_name,
          "row_count": row_count,
          "has_nonzero": has_nonzero,
          "sentinel_codes": codes,
        }
      else:
        existing["row_count"] = int(existing["row_count"]) + row_count
        existing["has_nonzero"] = bool(existing["has_nonzero"]) or has_nonzero
        for code, n in codes.items():
          existing["sentinel_codes"][code] = (
            existing["sentinel_codes"].get(code, 0) + n
          )
  return [merged[k] for k in sorted(merged.keys())]


def _fetch_type_event_aggregates(
  *,
  window_hours: int,
  host_sample_limit: int | None = None,
  host_batch_size: int | None = None,
  budget: ScanBudget | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
  """
  Run Valkey-scoped ``host_data`` GROUP BY batches under statement_timeout.

  Reads FQDNs from Valkey ``recent_host:*``, caps the sample, and queries
  ``WHERE host = ANY(%s::text[])`` in batches so Timescale can use
  host+time indexes. Does **not** fall back to a site-wide GROUP BY. Each
  batch runs under the scan budget's statement timeout; when the budget
  cuts the scan short, the finished batches and their hosts are returned.

  Args:
    window_hours (int): Lookback hours for ``time >= now() - interval``.
    host_sample_limit (int | None): Max FQDNs to sample; defaults to
      ``HOST_SAMPLE_LIMIT``. Tests pass a small cap; production uses the
      default.
    host_batch_size (int | None): Hosts per SQL batch; defaults to
      ``HOST_BATCH_SIZE``. Tests pass a small batch to force several
      queries; production uses the default.
    budget (ScanBudget | None): Scan budget shared with the sentinel run
      read; None starts a fresh one.

  Returns:
    tuple[list[dict[str, Any]], list[str]]: Merged rows with ``type``,
    ``event``, ``row_count``, ``has_nonzero``, plus the FQDNs whose batch
    finished (the whole sample unless the budget cut the scan short).

  Raises:
    EmptyRecentHostInventory: When Valkey has no FQDN inventory.
    Exception: Propagates DB errors (including statement timeout) to the
      caller for soft-fail handling.

  Examples:
    >>> _fetch_type_event_aggregates(window_hours=12)  # doctest: +SKIP
    ([{'type': 'host_cpu', 'event': 'user', 'row_count': 1, 'has_nonzero': True}],
    ...  ['a.example.com'])
  """
  hours = max(1, int(window_hours))
  sample_limit = max(
    1,
    int(
      host_sample_limit if host_sample_limit is not None else HOST_SAMPLE_LIMIT
    ),
  )
  batch_size = max(
    1,
    int(host_batch_size if host_batch_size is not None else HOST_BATCH_SIZE),
  )
  fqdns = sorted(set(list_recent_host_fqdns_from_valkey()))
  if not fqdns:
    raise EmptyRecentHostInventory(
      "No recent_host FQDN inventory in Valkey; "
      "telemetry health scan skipped (not a healthy signal)."
    )
  sampled = fqdns[:sample_limit]

  sql = f"""
        SELECT type,
               event,
               {_SENTINEL_CODE_SQL} AS code,
               COUNT(*)::bigint AS row_count,
               BOOL_OR(
                 (value >= 0 AND value <> 0) OR COALESCE(arc, 0) <> 0
               ) AS has_nonzero
        FROM host_data
        WHERE host = ANY(%s::text[])
          AND time >= now() - (%s * INTERVAL '1 hour')
          AND type NOT ILIKE '%%error%%'
          AND event NOT ILIKE '%%error%%'
        GROUP BY type, event, code
        ORDER BY type, event
    """
  budget = budget or ScanBudget()
  batches: list[list[dict[str, Any]]] = []
  scanned: list[str] = []
  using = getattr(connection, "alias", None) or "default"
  try:
    with transaction.atomic(using=using), connection.cursor() as cursor:
      cursor.execute("SET LOCAL max_parallel_workers_per_gather = 0")
      for i in range(0, len(sampled), batch_size):
        chunk = sampled[i : i + batch_size]
        cursor.execute(
          "SET LOCAL statement_timeout = %s", [budget.statement_timeout_ms()]
        )
        cursor.execute(sql, [chunk, hours])
        batches.append(
          [
            {
              "type": type_name,
              "event": event_name,
              "row_count": int(row_count or 0),
              "has_nonzero": bool(has_nonzero),
              "sentinel_codes": (
                {int(code): int(row_count or 0)} if code else {}
              ),
            }
            for type_name, event_name, code, row_count, has_nonzero in (
              cursor.fetchall()
            )
          ]
        )
        scanned.extend(chunk)
  except Exception as exc:
    if not budget.cut_short(exc):
      raise
  return _merge_type_event_batches(batches), scanned


def compute_telemetry_health(*, force_refresh: bool = False) -> dict[str, Any]:
  """
  Compute (and optionally cache) Admin Monitor telemetry health.

  On PostgreSQL timeout, empty Valkey inventory, or other DB failure, returns
  a structured ``timed_out`` / error payload instead of raising (HTTP 200
  soft-fail). Never invents missing-core anomalies from a failed scan.
  Joins Valkey ``monitor_identity:{fqdn}`` for sampled hosts when available.

  Args:
    force_refresh (bool): When True, skip reading the Django cache entry
      (caller should have deleted the key on ``refresh=1``).

  Returns:
    dict[str, Any]: ``telemetry_health`` payload for the API Response.

  Examples:
    >>> compute_telemetry_health(force_refresh=True)  # doctest: +SKIP
    {'window_hours': 12, 'timed_out': False, ...}
  """
  if not force_refresh:
    try:
      cached = cache.get(KEY_ADMIN_TELEMETRY_HEALTH)
      if isinstance(cached, dict):
        return cached
    except Exception:
      pass

  computed_at = dj_timezone.now()
  try:
    if connection.vendor != "postgresql":
      # Unit tests / SQLite: empty scan -> missing cores, not healthy.
      payload = build_telemetry_health_payload(
        [],
        computed_at=computed_at,
        hosts_sampled=0,
        hosts_sampled_fqdns=[],
        monitor_identities=[],
      )
    else:
      budget = ScanBudget()
      aggregates, sampled_fqdns = _fetch_type_event_aggregates(
        window_hours=WINDOW_HOURS, budget=budget
      )
      try:
        identities = load_monitor_identities_for_hosts(
          get_valkey_client(),
          sampled_fqdns,
        )
      except Exception:
        identities = []
      shares = _fetch_sentinel_run_shares(
        sampled_fqdns, window_hours=WINDOW_HOURS, now=computed_at, budget=budget
      )
      if budget.note is not None:
        logger.warning("admin_monitor telemetry_health: %s", budget.note)
      payload = build_telemetry_health_payload(
        aggregates,
        computed_at=computed_at,
        # A budget cut before any host batch finished has nothing to report.
        timed_out=not sampled_fqdns,
        hosts_sampled=len(sampled_fqdns),
        hosts_sampled_fqdns=sampled_fqdns,
        monitor_identities=identities,
        sentinel_run_shares=shares,
        scan_incomplete_note=budget.note,
      )
  except EmptyRecentHostInventory as exc:
    logger.warning("admin_monitor telemetry_health skipped: %s", exc)
    payload = build_telemetry_health_payload(
      [],
      computed_at=computed_at,
      timed_out=True,
      error=(
        "No recent_host FQDN inventory in Valkey; results are "
        "incomplete (not a healthy signal)."
      ),
      hosts_sampled=0,
      hosts_sampled_fqdns=[],
      monitor_identities=[],
    )
  except Exception as exc:
    timed_out = _is_statement_timeout(exc)
    logger.warning(
      "admin_monitor telemetry_health query failed: %s",
      exc,
      exc_info=not timed_out,
    )
    payload = build_telemetry_health_payload(
      [],
      computed_at=computed_at,
      # Soft-fail: never invent missing-core anomalies from a failed scan.
      timed_out=True,
      error=(
        "Telemetry health query timed out; results are incomplete "
        "(not a healthy signal)."
        if timed_out
        else (
          "Telemetry health query failed; results are incomplete "
          "(not a healthy signal)."
        )
      ),
      hosts_sampled_fqdns=[],
      monitor_identities=[],
    )

  with contextlib.suppress(Exception):
    cache.set(KEY_ADMIN_TELEMETRY_HEALTH, payload, timeout=TIMEOUT_ADMIN_STATS)
  return payload

"""Grade one pipeline daemon smoke tier (the driver every daemon shares).

Reads ``<tier dir>/pipeline.log`` once with the profile's line signatures
and ``facts.json`` (plus the previous tier's ``summary.json`` /
``facts.json``), detects a restart since the previous tier, runs the
tier's checks, applies the profile's known issues, this host's acknowledge
list and the component coverage gate (with the not-scheduled and
too-early outcomes), and writes ``summary.json``, ``report.json`` and
``report.md`` (``doc:`` tags from ``CheckSpec.doc_anchor`` and the
signature table; ``summary.trend`` against the previous tier's report). The last stdout line is
``<stdout_tag>: exit=<n> report=<tier dir>/report.json``; ``main``
returns the same code (0 ok, 1 warn/skipped, 2 fail, 3 harness).

A daemon wires itself in with one ``DaemonAnalyzer`` (``sync_smoke/
analyze.py`` for sync_timedb): its profile, checks, context class and the
hooks below. Runs in a one-shot container on the pipeline image
(``--network none``, harness bind-mounted read-only), stdlib only, no
Django.

Attributes:
  FACTS_SCHEMA_VERSION (int): Required ``facts.json`` ``schema_version``.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from site_smoke.finding import Finding

from smoke_core import baseline as B, rates as RT, report as R
from smoke_core.checks import (
  DEPLOY_KINDS,
  CheckSpec,
  TierContext,
  deploy_kind_tiers,
  finding,
  num,
  run_checks,
  select_checks,
  selected_ids,
  ts,
)
from smoke_core.logparse import Record, daemon_records, parse_file
from smoke_core.profile import DaemonProfile
from smoke_core.registry import (
  apply_acknowledged,
  apply_known_issues,
  attach_covers,
  coverage_findings,
  load_acknowledged,
  required_components,
)
from smoke_core.signature import TIERS

FACTS_SCHEMA_VERSION = 1


def _no_findings() -> list[Finding]:
  """Default ``harness_findings`` hook: the daemon has no extra checks.

  Returns:
    list[Finding]: Empty.

  Examples:
    >>> _no_findings()
    []
  """
  return []


def _nothing_early(ctx: TierContext) -> dict[str, str]:
  """Default ``too_early`` hook: no component is too early to grade.

  Args:
    ctx (TierContext): Tier inputs (unused by the default).

  Returns:
    dict[str, str]: Empty.

  Examples:
    >>> _nothing_early(None)
    {}
  """
  return {}


def _no_extra(ctx: TierContext) -> dict[str, Any]:
  """Default ``summary_extra`` / ``meta_extra`` hook: nothing to add.

  Args:
    ctx (TierContext): Tier inputs (unused by the default).

  Returns:
    dict[str, Any]: Empty.

  Examples:
    >>> _no_extra(None)
    {}
  """
  return {}


@dataclass(frozen=True)
class DaemonAnalyzer:
  """One daemon's wiring into the shared tier driver.

  Attributes:
    profile (DaemonProfile): Identity, signatures, registry, known issues.
    prog (str): Command shown in ``--help`` (``python3 -m sync_smoke
      analyze``).
    checks (tuple[CheckSpec, ...]): Every check of the daemon.
    context_class (type[TierContext]): ``TierContext`` or the daemon's
      subclass, built with the ``TierContext`` fields.
    restart_slack_s (float): Main process start drift between tiers that
      still counts as the same process.
    harness_findings (Callable[[], list[Finding]]): Extra harness checks
      (sync: the registry drift against the installed code constants).
    summary_extra (Callable[[TierContext], dict[str, Any]]): Daemon fields
      added to ``summary.json`` (sync: ``group_e``, ``counts``).
    meta_extra (Callable[[TierContext], dict[str, Any]]): Daemon keys added
      to the report meta (each must be in ``report_schema.json``).
    too_early (Callable[[TierContext], dict[str, str]]): Component name to
      the reason the daemon could not have shown it yet in this window.
    trend_tokens (tuple[str, ...]): Census tokens copied into
      ``summary.trend`` besides every ``*_total`` token (``trend_values``).
    trend_extra (Callable[[TierContext], dict[str, Any]]): Daemon values
      added to ``summary.trend`` that no flat census token carries (facts,
      grouped census tokens); None values are dropped.
    rate_extra (Callable[[TierContext], dict[str, Any]]): Daemon window
      ``counts`` and ``gauges`` for ``summary.json`` ``rates``
      (``smoke_core.rates.tier_rates``).
  """

  profile: DaemonProfile
  prog: str
  checks: tuple[CheckSpec, ...]
  context_class: type[TierContext]
  restart_slack_s: float
  harness_findings: Callable[[], list[Finding]] = _no_findings
  summary_extra: Callable[[TierContext], dict[str, Any]] = _no_extra
  meta_extra: Callable[[TierContext], dict[str, Any]] = _no_extra
  too_early: Callable[[TierContext], dict[str, str]] = _nothing_early
  trend_tokens: tuple[str, ...] = ()
  trend_extra: Callable[[TierContext], dict[str, Any]] = _no_extra
  rate_extra: Callable[[TierContext], dict[str, Any]] = _no_extra


def check_anchors(checks: tuple[CheckSpec, ...]) -> dict[str, str]:
  """Map every check id (and sub id) with a ``doc_anchor`` to it.

  Args:
    checks (tuple[CheckSpec, ...]): The daemon's checks.

  Returns:
    dict[str, str]: Check id to doc anchor.

  Examples:
    >>> check_anchors(
    ...   (CheckSpec("D-X", ("t0",), _no_extra, ("D-X-A",), "d.md#x"),)
    ... )
    {'D-X': 'd.md#x', 'D-X-A': 'd.md#x'}
  """
  return {
    cid: spec.doc_anchor
    for spec in checks
    if spec.doc_anchor
    for cid in (spec.id, *spec.sub_ids)
  }


def trend_values(
  ctx: TierContext, tokens: tuple[str, ...] = ()
) -> dict[str, Any]:
  """Return the daemon counters ``summary.trend`` carries for this tier.

  ``restarts`` counts ``boot_ready`` lines after the first in the
  window (each is a daemon start); ``previous_exit`` comes from the
  newest ``boot_ready``; the newest census gives every ``*_total`` token
  and each of ``tokens`` (numbers when they parse, else text).

  Args:
    ctx (TierContext): Tier inputs.
    tokens (tuple[str, ...]): Extra census tokens to copy.

  Returns:
    dict[str, Any]: Flat name -> number or string (None when unknown).

  Examples:
    >>> trend_values(TierContext("t0", [], None, 0.0, 1.0))
    {'restarts': 0, 'previous_exit': None}
  """
  out: dict[str, Any] = {
    "restarts": max(0, len(ctx.of_kind("boot_ready")) - 1),
    "previous_exit": ctx.boot.get("previous_exit"),
  }
  last = ctx.census[-1].tokens if ctx.census else {}
  for key, value in last.items():
    if key.endswith("_total") or key in tokens:
      parsed = num(value)
      out[key] = value if parsed is None else parsed
  return out


def tier_rates(
  ctx: TierContext,
  values: dict[str, Any],
  prev_report: dict | None,
  main_start: float | None,
  analyzer: DaemonAnalyzer,
) -> dict[str, Any]:
  """Return the ``rates`` block of this tier's ``summary.json``.

  The counters run from the previous tier's trend and newest census while
  the process is the same, else from 0 at the main process start (or the
  container ``StartedAt``) to this window's newest census.

  Args:
    ctx (TierContext): Tier inputs.
    values (dict[str, Any]): This tier's ``summary.trend`` values.
    prev_report (dict | None): The previous tier's ``report.json``.
    main_start (float | None): Main process start (unix).
    analyzer (DaemonAnalyzer): Daemon wiring (``rate_extra``).

  Returns:
    dict[str, Any]: ``smoke_core.rates.tier_rates`` result.

  Examples:
    >>> tier_rates(
    ...   TierContext("t0", [], None, 0.0, 1.0), {}, None, None, analyzer
    ... )["per_h"]  # doctest: +SKIP
    {}
  """
  last = (ctx.prev_summary or {}).get("last_census") or {}
  if ctx.tier != "t0" and not ctx.restarted and prev_report and last:
    base = (prev_report.get("summary") or {}).get("trend") or {}
    since = last.get("ts")
  else:
    base, since = None, main_start or ctx.started_at
  counter_s = ts(ctx.census[-1]) - since if ctx.census and since else None
  return RT.tier_rates(
    values,
    base,
    counter_s,
    ctx.end - ctx.window_start,
    analyzer.rate_extra(ctx),
  )


def build_parser(analyzer: DaemonAnalyzer) -> argparse.ArgumentParser:
  """Build the analyzer argument parser (contract argv of the wrapper).

  Args:
    analyzer (DaemonAnalyzer): Daemon wiring (prog, default acknowledge
      list).

  Returns:
    argparse.ArgumentParser: Parser for ``main``.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> a = NS(prog="x", profile=NS(name="d", acknowledged=Path("a.json")))
    >>> build_parser(a).parse_args(
    ...   [
    ...     "--tier",
    ...     "t0",
    ...     "--tier-dir",
    ...     "/d",
    ...     "--deploy-id",
    ...     "x",
    ...     "--started-at",
    ...     "1",
    ...   ]
    ... ).deploy_kind
    'full'
  """
  p = argparse.ArgumentParser(
    prog=analyzer.prog,
    description=f"Grade one {analyzer.profile.name} live smoke tier.",
  )
  p.add_argument("--tier", required=True, choices=TIERS)
  p.add_argument("--tier-dir", required=True, type=Path)
  p.add_argument("--deploy-id", required=True)
  p.add_argument("--started-at", required=True, type=float)
  p.add_argument("--deploy-kind", default="full", choices=tuple(DEPLOY_KINDS))
  p.add_argument("--prev-tier-dir", type=Path, default=None)
  p.add_argument("--web-build", default=None)
  p.add_argument(
    "--host",
    default=None,
    help="this host's name; selects its acknowledge-list entries",
  )
  p.add_argument(
    "--acknowledged", type=Path, default=analyzer.profile.acknowledged
  )
  p.add_argument(
    "--now",
    action="store_true",
    help="the T0 start delay was skipped; timing checks may be skipped",
  )
  return p


def load_facts(
  tier_dir: Path, profile: DaemonProfile
) -> tuple[dict | None, list[Finding]]:
  """Load ``facts.json``; a missing or invalid document is a harness fail.

  Args:
    tier_dir (Path): Tier dir.
    profile (DaemonProfile): Daemon (finding id prefix).

  Returns:
    tuple[dict | None, list[Finding]]: Facts (or None) and harness
    findings (``<PREFIX>-HARNESS-FACTS`` fail, ``-FACTS-ERRORS`` warn).

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> p = NS(harness_id=lambda s: f"D-HARNESS-{s}")
    >>> load_facts(Path("/nonexistent"), p)[1][0].id
    'D-HARNESS-FACTS'
  """
  fid = profile.harness_id("FACTS")
  facts, why = B.read_json(tier_dir / B.FACTS_NAME)
  if facts is None:
    return None, [B.harness_finding(fid, "fail", f"{B.FACTS_NAME} {why}")]
  if facts.get("schema_version") != FACTS_SCHEMA_VERSION:
    return None, [
      B.harness_finding(
        fid,
        "fail",
        f"facts schema_version {facts.get('schema_version')!r}"
        f" != {FACTS_SCHEMA_VERSION}",
      )
    ]
  errors = facts.get("errors") or []
  if errors:
    return facts, [
      B.harness_finding(
        f"{fid}-ERRORS",
        "warn",
        f"collector reported {len(errors)} errors",
        actual=errors[:10],
      )
    ]
  return facts, []


def snap(record: Record | None) -> dict | None:
  """Reduce a record to the ``{"ts", "tokens"}`` a summary keeps.

  Args:
    record (Record | None): Census or status record.

  Returns:
    dict | None: Unix timestamp and tokens, or None.

  Examples:
    >>> snap(None) is None
    True
  """
  if record is None:
    return None
  return {"ts": record.ts.timestamp(), "tokens": dict(record.tokens)}


def analyze(
  args: argparse.Namespace, analyzer: DaemonAnalyzer
) -> tuple[Path, int]:
  """Run one tier analysis and write its outputs.

  Args:
    args (argparse.Namespace): ``build_parser`` result.
    analyzer (DaemonAnalyzer): Daemon wiring.

  Returns:
    tuple[Path, int]: ``report.json`` path and the exit code.

  Raises:
    SystemExit: The tier dir is missing (no report can be written).

  Examples:
    >>> analyze(build_parser(a).parse_args([...]), a)  # doctest: +SKIP
  """
  profile = analyzer.profile
  tier_dir: Path = args.tier_dir
  findings: list[Finding] = []
  if not tier_dir.is_dir():
    raise SystemExit(f"{profile.stdout_tag}: tier dir {tier_dir} missing")
  findings += B.check_deploy_id(args.deploy_id, tier_dir, profile)
  findings += B.check_modes(tier_dir, profile)
  log_path = tier_dir / B.LOG_NAME
  unparsed: list[str] = []
  if log_path.is_file():
    all_records = parse_file(
      log_path, profile.line_signatures, unparsed=unparsed
    )
  else:
    all_records = []
    findings.append(
      B.harness_finding(
        profile.harness_id("LOG"), "fail", f"{B.LOG_NAME} missing"
      )
    )
  records = daemon_records(all_records, profile.name)
  facts, facts_findings = load_facts(tier_dir, profile)
  findings += facts_findings
  prev = B.load_previous(args.prev_tier_dir)
  prev_id = profile.harness_id("PREV")
  if args.tier != "t0" and args.prev_tier_dir is None:
    findings.append(
      B.harness_finding(
        prev_id,
        "warn",
        f"{args.tier} without --prev-tier-dir; diffs use this window only",
      )
    )
  findings += [B.harness_finding(prev_id, "warn", p) for p in prev.problems]
  findings += analyzer.harness_findings()
  capture_end = B.read_capture_end(tier_dir)
  if capture_end is None:
    capture_end = time.time()
  main_start = B.main_start_unix(facts, profile)
  restarted = B.detect_restart(
    tier=args.tier,
    prev_summary=prev.summary,
    started_at=args.started_at,
    main_start=main_start,
    uptimes=[
      float(r.tokens["uptime_s"])
      for r in records
      if r.kind == "census" and num(r.tokens.get("uptime_s")) is not None
    ],
    boot_ready_seen=any(r.kind == "boot_ready" for r in records),
    slack_s=analyzer.restart_slack_s,
    daemon=profile.name,
  )
  ctx = analyzer.context_class(
    tier=args.tier,
    records=records,
    facts=facts,
    started_at=args.started_at,
    end=capture_end,
    deploy_kind=args.deploy_kind,
    deploy_id=args.deploy_id,
    now_flag=args.now,
    web_build=args.web_build,
    prev_summary=prev.summary,
    prev_facts=prev.facts,
    prev_capture_end=prev.capture_end,
    restarted=restarted,
    log_first=all_records[0].ts.timestamp() if all_records else None,
  )
  kind_tiers = deploy_kind_tiers(args.deploy_kind)
  if args.tier not in kind_tiers:
    findings.append(
      finding(
        f"{profile.id_prefix}-DEPLOY-KIND-TIER",
        "n/a",
        f"deploy kind {args.deploy_kind} schedules {', '.join(kind_tiers)};"
        f" {args.tier} ran anyway",
        covers=[],
      )
    )
  specs = select_checks(analyzer.checks, args.tier)
  findings += run_checks(ctx, specs, profile)
  attach_covers(findings, profile)
  today = datetime.fromtimestamp(capture_end, tz=UTC).date()
  findings = apply_known_issues(findings, today, profile.known_issues)
  try:
    acks = load_acknowledged(args.acknowledged)
  except ValueError as exc:
    acks = ()
    findings.append(
      B.harness_finding(profile.harness_id("ACKNOWLEDGED"), "fail", str(exc))
    )
  findings = apply_acknowledged(findings, args.host, today, acks)
  required = required_components(selected_ids(specs), profile)
  idle = (
    [s.id for s in analyzer.checks if not set(s.tiers) & set(kind_tiers)]
    if args.tier == kind_tiers[-1]
    else []
  )
  findings += coverage_findings(
    findings,
    required,
    profile,
    too_early=analyzer.too_early(ctx),
    not_scheduled=idle,
    deploy_kind=args.deploy_kind,
  )
  values = {
    **trend_values(ctx, analyzer.trend_tokens),
    **analyzer.trend_extra(ctx),
  }
  prev_report = R.load_report(args.prev_tier_dir)
  summary = B.build_summary(
    tier=args.tier,
    deploy_id=args.deploy_id,
    started_at=args.started_at,
    capture_end=capture_end,
    main_start=main_start,
    restarted=restarted,
    log_first=ctx.log_first,
    log_last=all_records[-1].ts.timestamp() if all_records else None,
    first_census=snap(ctx.census[0] if ctx.census else None),
    last_census=snap(ctx.census[-1] if ctx.census else None),
    last_status=snap(ctx.status[-1] if ctx.status else None),
    boot=ctx.boot or None,
    rates=tier_rates(ctx, values, prev_report, main_start, analyzer),
    **analyzer.summary_extra(ctx),
  )
  B.write_summary(tier_dir, summary)
  meta = {
    "tier": args.tier,
    "deploy_id": args.deploy_id,
    "deploy_kind": args.deploy_kind,
    "deploy_kind_tiers": list(kind_tiers),
    "started_at": R.utc_iso(args.started_at),
    "capture_end": R.utc_iso(capture_end),
    "analyzed_at": R.utc_iso(time.time()),
    "now_flag": bool(args.now),
    "web_build": args.web_build,
    "pipeline_build": ctx.boot.get("build"),
    "tier_dir": str(tier_dir),
    "prev_tier_dir": str(args.prev_tier_dir) if args.prev_tier_dir else None,
    "log_lines": len(all_records) + len(unparsed),
    f"{profile.part}_lines": len(records),
    "unparsed_lines": len(unparsed),
    "log_first": R.utc_iso(summary["log_first"]),
    "log_last": R.utc_iso(summary["log_last"]),
    "restarted": restarted,
    "checks_run": [s.id for s in specs],
    **analyzer.meta_extra(ctx),
  }
  trend = R.build_trend(findings, prev_report, values)
  return R.write_report(
    tier_dir,
    findings,
    meta,
    required,
    profile,
    records,
    check_anchors=check_anchors(analyzer.checks),
    trend=trend,
  )


def main(argv: list[str] | None, analyzer: DaemonAnalyzer) -> int:
  """Parse ``argv``, analyze the tier and print the contract last line.

  Args:
    argv (list[str] | None): Arguments after ``analyze``; ``sys.argv[1:]``
      when None.
    analyzer (DaemonAnalyzer): Daemon wiring.

  Returns:
    int: Report exit code (0, 1, 2 or 3); 3 when the analysis itself
    failed (the contract line still names the report path).

  Examples:
    >>> main(
    ...   [
    ...     "--tier",
    ...     "t0",
    ...     "--tier-dir",
    ...     "/nonexistent",
    ...     "--deploy-id",
    ...     "x",
    ...     "--started-at",
    ...     "1",
    ...   ],
    ...   analyzer,
    ... )  # doctest: +SKIP
    3
  """
  args = build_parser(analyzer).parse_args(argv)
  tag = analyzer.profile.stdout_tag
  try:
    path, code = analyze(args, analyzer)
  except SystemExit as exc:
    print(exc, file=sys.stderr)
    path, code = args.tier_dir / R.REPORT_JSON, 3
  except Exception as exc:
    print(
      f"{tag}: analyzer error {type(exc).__name__}: {exc}",
      file=sys.stderr,
    )
    path, code = args.tier_dir / R.REPORT_JSON, 3
  print(f"Report: {path.with_name(R.REPORT_MD)}")
  print(f"{tag}: exit={code} report={path}")
  return code

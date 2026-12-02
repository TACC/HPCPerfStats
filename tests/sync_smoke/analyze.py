"""``python3 -m sync_smoke analyze``: grade one sync_timedb smoke tier.

Reads ``<tier dir>/pipeline.log`` and ``facts.json`` (plus the previous
tier's ``summary.json`` / ``facts.json``), runs the tier's Group C checks,
applies ``KNOWN_ISSUES``, this host's acknowledge list
(``acknowledged.json``) and the component coverage gate, and writes
``summary.json``, ``report.json`` and ``report.md``. The last stdout line
is ``sync-smoke: exit=<n> report=<tier dir>/report.json``; the process
exits with the same code (0 ok, 1 warn/skipped, 2 fail, 3 harness).

Runs in a one-shot container on the pipeline image (``--network none``,
harness bind-mounted read-only), stdlib only, no Django.

Attributes:
  TIERS (tuple[str, ...]): Valid ``--tier`` values.
  DEPLOY_KIND_NAMES (tuple[str, ...]): Valid ``--deploy-kind`` values.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from site_smoke.finding import Finding

from sync_smoke import baseline as B, components as C, report as R, tiers as T
from sync_smoke.logparse import parse_file

TIERS = ("t0", "t1", "t2")
DEPLOY_KIND_NAMES = tuple(T.DEPLOY_KINDS)


def build_parser() -> argparse.ArgumentParser:
  """Build the analyzer argument parser (contract argv of the wrapper).

  Returns:
    argparse.ArgumentParser: Parser for ``main``.

  Examples:
    >>> build_parser().parse_args(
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
    prog="python3 -m sync_smoke analyze",
    description="Grade one sync_timedb live smoke tier.",
  )
  p.add_argument("--tier", required=True, choices=TIERS)
  p.add_argument("--tier-dir", required=True, type=Path)
  p.add_argument("--deploy-id", required=True)
  p.add_argument("--started-at", required=True, type=float)
  p.add_argument("--deploy-kind", default="full", choices=DEPLOY_KIND_NAMES)
  p.add_argument("--prev-tier-dir", type=Path, default=None)
  p.add_argument("--web-build", default=None)
  p.add_argument(
    "--host",
    default=None,
    help="this host's name; selects its acknowledge-list entries",
  )
  p.add_argument("--acknowledged", type=Path, default=C.ACKNOWLEDGED_PATH)
  p.add_argument(
    "--now",
    action="store_true",
    help="the T0 start delay was skipped; timing checks may be skipped",
  )
  return p


def _load_facts(tier_dir: Path) -> tuple[dict | None, list[Finding]]:
  """Load ``facts.json``; a missing or invalid document is a harness fail.

  Args:
    tier_dir (Path): Tier dir.

  Returns:
    tuple[dict | None, list[Finding]]: Facts (or None) and harness
    findings (``SYNC-HARNESS-FACTS`` fail, ``-ERRORS`` warn).

  Examples:
    >>> _load_facts(Path("/nonexistent"))[1][0].id
    'SYNC-HARNESS-FACTS'
  """
  facts, why = B.read_json(tier_dir / B.FACTS_NAME)
  if facts is None:
    return None, [
      B.harness_finding("SYNC-HARNESS-FACTS", "fail", f"{B.FACTS_NAME} {why}")
    ]
  if facts.get("schema_version") != 1:
    return None, [
      B.harness_finding(
        "SYNC-HARNESS-FACTS",
        "fail",
        f"facts schema_version {facts.get('schema_version')!r} != 1",
      )
    ]
  errors = facts.get("errors") or []
  if errors:
    return facts, [
      B.harness_finding(
        "SYNC-HARNESS-FACTS-ERRORS",
        "warn",
        f"collector reported {len(errors)} errors",
        actual=errors[:10],
      )
    ]
  return facts, []


def _registry_findings() -> list[Finding]:
  """Compare the registry mirrors with the installed code constants.

  Returns:
    list[Finding]: ``SYNC-HARNESS-REGISTRY`` warn when the module cannot
    be imported or drifted; empty when in sync.

  Examples:
    >>> isinstance(_registry_findings(), list)
    True
  """
  consts, why = C.live_constants()
  if consts is None:
    return [
      B.harness_finding(
        "SYNC-HARNESS-REGISTRY",
        "warn",
        f"sync_timedb_roles not importable ({why}); registry used as is",
      )
    ]
  drift = C.registry_drift(consts)
  if drift:
    return [
      B.harness_finding(
        "SYNC-HARNESS-REGISTRY",
        "warn",
        "component registry differs from the image: " + "; ".join(drift),
      )
    ]
  return []


def analyze(args: argparse.Namespace) -> tuple[Path, int]:
  """Run one tier analysis and write its outputs.

  Args:
    args (argparse.Namespace): ``build_parser`` result.

  Returns:
    tuple[Path, int]: ``report.json`` path and the exit code.

  Examples:
    >>> analyze(build_parser().parse_args([...]))  # doctest: +SKIP
  """
  tier_dir: Path = args.tier_dir
  findings: list[Finding] = []
  if not tier_dir.is_dir():
    raise SystemExit(f"sync-smoke: tier dir {tier_dir} missing")
  findings += B.check_deploy_id(args.deploy_id, tier_dir)
  findings += B.check_modes(tier_dir)
  log_path = tier_dir / B.LOG_NAME
  unparsed: list[str] = []
  if log_path.is_file():
    all_records = parse_file(log_path, unparsed=unparsed)
  else:
    all_records = []
    findings.append(
      B.harness_finding("SYNC-HARNESS-LOG", "fail", f"{B.LOG_NAME} missing")
    )
  records = T.sync_records(all_records)
  facts, facts_findings = _load_facts(tier_dir)
  findings += facts_findings
  prev = B.load_previous(args.prev_tier_dir)
  if args.tier != "t0" and args.prev_tier_dir is None:
    findings.append(
      B.harness_finding(
        "SYNC-HARNESS-PREV",
        "warn",
        f"{args.tier} without --prev-tier-dir; diffs use this window only",
      )
    )
  for problem in prev.problems:
    findings.append(B.harness_finding("SYNC-HARNESS-PREV", "warn", problem))
  findings += _registry_findings()
  capture_end = B.read_capture_end(tier_dir)
  if capture_end is None:
    capture_end = time.time()
  boot_seen = any(r.kind == "boot_ready" for r in records)
  uptimes = [
    float(r.tokens["uptime_s"])
    for r in records
    if r.kind == "census" and T.num(r.tokens.get("uptime_s")) is not None
  ]
  main_start = B.main_start_unix(facts)
  restarted = B.detect_restart(
    tier=args.tier,
    prev_summary=prev.summary,
    started_at=args.started_at,
    main_start=main_start,
    uptimes=uptimes,
    boot_ready_seen=boot_seen,
    slack_s=C.RESTART_START_SLACK_S,
  )
  ctx = T.TierContext(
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
  kind_tiers = T.deploy_kind_tiers(args.deploy_kind)
  if args.tier not in kind_tiers:
    findings.append(
      T.finding(
        "SYNC-DEPLOY-KIND-TIER",
        "n/a",
        f"deploy kind {args.deploy_kind} schedules {', '.join(kind_tiers)};"
        f" {args.tier} ran anyway",
        covers=[],
      )
    )
  specs = T.select_checks(args.tier)
  findings += T.run_checks(ctx, specs)
  C.attach_covers(findings)
  today = datetime.fromtimestamp(capture_end, tz=UTC).date()
  findings = C.apply_known_issues(findings, today)
  try:
    acks = C.load_acknowledged(args.acknowledged)
  except ValueError as exc:
    acks = ()
    findings.append(
      B.harness_finding("SYNC-HARNESS-ACKNOWLEDGED", "fail", str(exc))
    )
  findings = C.apply_acknowledged(findings, args.host, today, acks)
  required = C.required_components(T.selected_ids(specs))
  findings += C.coverage_findings(findings, required)
  summary = B.build_summary(
    tier=args.tier,
    deploy_id=args.deploy_id,
    started_at=args.started_at,
    capture_end=capture_end,
    main_start=main_start,
    first_census=_snap(ctx.census[0] if ctx.census else None),
    last_census=_snap(ctx.census[-1] if ctx.census else None),
    last_status=_snap(ctx.status[-1] if ctx.status else None),
    boot=ctx.boot or None,
    group_e=ctx.group_e,
    counts=T.window_counts(ctx),
    restarted=restarted,
    log_first=ctx.log_first,
    log_last=all_records[-1].ts.timestamp() if all_records else None,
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
    "sync_lines": len(records),
    "unparsed_lines": len(unparsed),
    "log_first": R.utc_iso(summary["log_first"]),
    "log_last": R.utc_iso(summary["log_last"]),
    "indicators": ctx.indicators,
    "group_e": ctx.group_e,
    "restarted": restarted,
    "checks_run": [s.id for s in specs],
  }
  return R.write_report(tier_dir, findings, meta, required, records)


def _snap(record: T.Record | None) -> dict | None:
  """Reduce a record to the ``{"ts", "tokens"}`` a summary keeps.

  Args:
    record (Record | None): Census or status record.

  Returns:
    dict | None: Unix timestamp and tokens, or None.

  Examples:
    >>> _snap(None) is None
    True
  """
  if record is None:
    return None
  return {"ts": record.ts.timestamp(), "tokens": dict(record.tokens)}


def main(argv: list[str] | None = None) -> int:
  """Parse ``argv``, analyze the tier and print the contract last line.

  Args:
    argv (list[str] | None): Arguments after ``analyze``.

  Returns:
    int: Report exit code (0, 1, 2 or 3).

  Examples:
    >>> main(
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
    ... )  # doctest: +SKIP
    3
  """
  args = build_parser().parse_args(argv)
  try:
    path, code = analyze(args)
  except SystemExit as exc:
    print(exc, file=sys.stderr)
    path, code = args.tier_dir / R.REPORT_JSON, 3
  except Exception as exc:
    print(
      f"sync-smoke: analyzer error {type(exc).__name__}: {exc}",
      file=sys.stderr,
    )
    path, code = args.tier_dir / R.REPORT_JSON, 3
  print(f"Report: {path.with_name(R.REPORT_MD)}")
  print(f"sync-smoke: exit={code} report={path}")
  return code


if __name__ == "__main__":
  sys.exit(main())

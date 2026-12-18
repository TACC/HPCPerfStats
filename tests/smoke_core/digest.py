"""Deploy smoke digest: every part's tier reports of one deploy, one text.

``tests/check_deploy_smoke.sh`` runs ``python3 -m smoke_core.digest`` in a
one-shot container on the pipeline image (``--network none``, deploy dir
mounted) and prints its output for the operator to paste into Claude. The
renderer has no per-part code: it discovers every ``<part>_t<N>/
report.json`` of the deploy dir (site, tools, sync, listend, metrics or any
later part, all in the shared finding schema) and lists the parts of
``suite.json`` tiers (schema 2 ``parts`` dict, or a schema 1 tier's
``site`` / ``sync`` keys). A part the suite recorded with a report dir but
no readable report, or a report that is not a report document, is a
``DIGEST-REPORT-*`` harness problem (exit 3), never a silent pass.

Sections, in order: header, tier table, scheduler state (tiers not done),
findings (fail, warn and skipped of every part and tier grouped by part
and id across tiers, worst first, with message, actual vs expected,
components, ``doc:`` anchor and a bounded log excerpt; info findings as
counts, except ``threshold-margin`` findings within ``NEAR_MARGIN`` of
their limit), coverage, trends (``summary.trend`` T0 -> T1 -> T2), the
comparison of each part's rates with the previous deploy on this host
(``smoke_core.rates.compare_section``), the container state, then the files
and paste blocks to hand Claude next.
Host facts come from ``digest_host.txt`` that the bash script writes into
the deploy dir (``key=value`` lines, then ``## <Section>`` blocks).

Output is LF only, without ANSI or control characters, each line cut at
``LINE_MAX``. ``digest.md`` in the deploy dir is always complete; stdout is
cut at ``MAX_LINES`` / ``MAX_BYTES`` unless ``--full``. The last stdout
line is ``digest: exit=<n>``: the worst of the suite exit, every report's
exit, 1 for an overdue or running-stale tier or a rate that warns against
the previous deploy, and 3 for a harness problem.
With ``--report-dir`` one report is rendered (nothing written) and the exit
is its ``exit_code``. Stdlib only.

Attributes:
  MAX_LINES (int): Lines printed without ``--full``.
  MAX_BYTES (int): Bytes printed without ``--full``.
  LINE_MAX (int): Characters kept per output line.
  NEAR_MARGIN (float): A ``threshold-margin`` finding whose actual is
    within this fraction of its expected limit is listed.
  EXCERPT_LINES (int): Log excerpt lines shown per finding group.
  PART_ORDER (tuple[str, ...]): Known parts first, in this order.
  SHOWN_SEVERITIES (tuple[str, ...]): Severities listed one by one.
  DIGEST_MD (str): Digest file name in the deploy dir.
  HOST_FACTS (str): Host facts file name in the deploy dir.
  STDOUT_TAG (str): Prefix of the contract last stdout line.
  PART_DIR_RE (re.Pattern[str]): ``<part>_t<N>`` report dir name.
  PREVIOUS_PIPELINE_LOG (str): The old pipeline's last log lines that
    ``scripts/rebuild_full_site.sh`` saves into the deploy dir.
  PREVIOUS_LAST_EXIT_DIR (str): Dir of the old daemons' last-exit records
    saved beside it.
  _ANSI_RE (re.Pattern[str]): ANSI escape sequences.
  _CONTROL_RE (re.Pattern[str]): Control characters other than LF.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sync_smoke.suite import (
  OVERDUE_GRACE_S,
  REPORTS_ROOT,
  SUITE_JSON,
  TIERS,
  iso_z,
  parse_iso,
)

from smoke_core.baseline import write_private
from smoke_core.rates import compare_section
from smoke_core.report import (
  DOC_TAG_PREFIX,
  REPORT_JSON,
  SEVERITY_ORDER,
  THRESHOLD_MARGIN_TAG,
)

MAX_LINES = 400
MAX_BYTES = 40 * 1024
LINE_MAX = 300
NEAR_MARGIN = 0.2
EXCERPT_LINES = 12
PART_ORDER = ("site", "tools", "sync", "listend", "metrics")
SHOWN_SEVERITIES = ("fail", "warn", "skipped")
DIGEST_MD = "digest.md"
HOST_FACTS = "digest_host.txt"
STDOUT_TAG = "digest"
PART_DIR_RE = re.compile(r"^([a-z][a-z0-9]{0,31})_(t[012])$")
PREVIOUS_PIPELINE_LOG = "pipeline_previous.log"
PREVIOUS_LAST_EXIT_DIR = "previous_last_exit"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass
class PartReport:
  """One ``<part>_t<N>`` report of the deploy (or the problem reading it).

  Attributes:
    part (str): Part name (``sync``).
    tier (str): ``t0``, ``t1`` or ``t2``.
    rel_dir (str): Dir relative to the deploy dir (``sync_t1``).
    doc (dict | None): The report document, None when unreadable.
    problem (str | None): Why the report is unusable, else None.
  """

  part: str
  tier: str
  rel_dir: str
  doc: dict | None = None
  problem: str | None = None

  @property
  def exit_code(self) -> int:
    """Return the report's exit, 3 when it is unusable.

    Returns:
      int: ``summary.exit_code`` or 3.

    Examples:
      >>> PartReport("sync", "t0", "sync_t0", problem="x").exit_code
      3
    """
    if self.doc is None:
      return 3
    return int(self.doc["summary"]["exit_code"])


def clean_line(text: str) -> str:
  """Strip ANSI and control characters and cut a line at ``LINE_MAX``.

  Args:
    text (str): One output line.

  Returns:
    str: Printable line, ``[cut]``-marked when shortened.

  Examples:
    >>> clean_line("\\x1b[31mred\\x1b[0m\\tx")
    'red x'
  """
  text = _CONTROL_RE.sub("", _ANSI_RE.sub("", text.replace("\t", " ")))
  if len(text) > LINE_MAX:
    return text[: LINE_MAX - 6] + " [cut]"
  return text


def _part_key(part: str) -> tuple[int, str]:
  """Sort key: known parts in ``PART_ORDER``, then the rest by name.

  Args:
    part (str): Part name.

  Returns:
    tuple[int, str]: Sort key.

  Examples:
    >>> sorted(["zeta", "sync", "site"], key=_part_key)
    ['site', 'sync', 'zeta']
  """
  rank = PART_ORDER.index(part) if part in PART_ORDER else len(PART_ORDER)
  return rank, part


def tier_parts(entry: dict) -> dict[str, dict]:
  """Return a ``suite.json`` tier's parts (schema 2 dict or schema 1 keys).

  Args:
    entry (dict): Tier entry.

  Returns:
    dict[str, dict]: Part name to part entry.

  Examples:
    >>> tier_parts({"site": {"exit": 0}, "sync": {"exit": 1}, "exit": 1})
    {'site': {'exit': 0}, 'sync': {'exit': 1}}
  """
  if isinstance(entry.get("parts"), dict):
    return entry["parts"]
  return {k: v for k, v in entry.items() if k in ("site", "sync") and v}


def read_report(
  deploy_dir: Path, part: str, tier: str, rel: str | None = None
) -> PartReport:
  """Load ``<part>_<tier>/report.json``; record why it is unusable.

  Args:
    deploy_dir (Path): Deploy dir (or the parent of a report dir).
    part (str): Part name.
    tier (str): Tier name.
    rel (str | None): Report dir name when it is not ``<part>_<tier>``.

  Returns:
    PartReport: The report, or one with ``problem`` set.

  Examples:
    >>> read_report(Path("/nonexistent"), "sync", "t0").problem
    'report.json missing'
  """
  rel = rel or f"{part}_{tier}"
  path = deploy_dir / rel / REPORT_JSON
  if not path.is_file():
    return PartReport(part, tier, rel, problem=f"{REPORT_JSON} missing")
  try:
    doc = json.loads(path.read_text(encoding="utf-8"))
  except (OSError, ValueError) as exc:
    return PartReport(part, tier, rel, problem=f"unreadable: {exc}")
  summary = doc.get("summary") if isinstance(doc, dict) else None
  if (
    not isinstance(summary, dict)
    or summary.get("exit_code") not in (0, 1, 2, 3)
    or not isinstance(doc.get("findings"), list)
    or not all(
      isinstance(r, dict)
      and isinstance(r.get("id"), str)
      and isinstance(r.get("severity"), str)
      for r in doc["findings"]
    )
  ):
    return PartReport(part, tier, rel, problem="not a smoke report document")
  return PartReport(part, tier, rel, doc=doc)


def discover(deploy_dir: Path, suite: dict | None) -> list[PartReport]:
  """Find every part report of a deploy dir and every one the suite names.

  Args:
    deploy_dir (Path): Deploy dir.
    suite (dict | None): ``suite.json`` document.

  Returns:
    list[PartReport]: Reports sorted by part, then tier.

  Examples:
    >>> discover(Path("/nonexistent"), None)
    []
  """
  wanted: dict[str, tuple[str, str]] = {}
  if deploy_dir.is_dir():
    for child in deploy_dir.iterdir():
      match = PART_DIR_RE.match(child.name)
      if match and child.is_dir() and not child.is_symlink():
        wanted[child.name] = (match.group(1), match.group(2))
  for tier in TIERS:
    for part, entry in tier_parts((suite or {}).get(tier) or {}).items():
      rel = entry.get("report_dir") if isinstance(entry, dict) else None
      if (
        isinstance(rel, str)
        and rel not in wanted
        and "/" not in rel
        and rel not in (".", "..")
      ):
        match = PART_DIR_RE.match(rel)
        wanted[rel] = match.groups() if match else (part, tier)
  return [
    read_report(deploy_dir, part, tier, rel)
    for rel, (part, tier) in sorted(
      wanted.items(), key=lambda kv: (_part_key(kv[1][0]), kv[1][1], kv[0])
    )
  ]


def parse_host(text: str) -> tuple[dict[str, str], dict[str, list[str]]]:
  """Split ``digest_host.txt`` into its key lines and ``## `` sections.

  Args:
    text (str): File text.

  Returns:
    tuple[dict[str, str], dict[str, list[str]]]: Keys and section lines.

  Examples:
    >>> parse_host("commit=ab\\n## Containers\\np Up\\n")
    ({'commit': 'ab'}, {'Containers': ['p Up']})
  """
  keys: dict[str, str] = {}
  sections: dict[str, list[str]] = {}
  current: list[str] | None = None
  for line in text.splitlines():
    if line.startswith("## "):
      current = sections.setdefault(line[3:].strip(), [])
    elif current is not None:
      current.append(line)
    elif "=" in line:
      key, value = line.split("=", 1)
      keys[key.strip()] = value.strip()
  return keys, sections


def tier_status(entry: dict, now: float, active_units: set[str] | None) -> str:
  """Return a tier's status, ``running-stale`` for a lost running tier.

  A ``running`` tier whose systemd unit is gone (known only when the host
  facts list the active units) and which is past ``due_at`` plus
  ``OVERDUE_GRACE_S`` never finished.

  Args:
    entry (dict): Tier entry.
    now (float): Current unix time.
    active_units (set[str] | None): Active deploy smoke units, or None.

  Returns:
    str: Status text.

  Examples:
    >>> tier_status(
    ...   {"status": "running", "due_at": "2026-12-01T00:00:00Z", "unit": "u"},
    ...   2e9,
    ...   set(),
    ... )
    'running-stale'
  """
  status = str(entry.get("status") or "unknown")
  if (
    status == "running"
    and active_units is not None
    and entry.get("unit") not in active_units
    and entry.get("due_at")
    and now > parse_iso(entry["due_at"]) + OVERDUE_GRACE_S
  ):
    return "running-stale"
  return status


def _near_threshold(row: dict) -> bool:
  """Return True for a ``threshold-margin`` finding near its limit.

  Args:
    row (dict): Finding row.

  Returns:
    bool: Actual within ``NEAR_MARGIN`` of a non-zero numeric expected.

  Examples:
    >>> _near_threshold(
    ...   {"tags": ["threshold-margin"], "actual": 95, "expected": 100}
    ... )
    True
  """
  actual, limit = row.get("actual"), row.get("expected")
  if THRESHOLD_MARGIN_TAG not in (row.get("tags") or []):
    return False
  if not all(
    isinstance(v, (int, float)) and not isinstance(v, bool)
    for v in (actual, limit)
  ):
    return False
  return limit != 0 and abs(actual - limit) <= NEAR_MARGIN * abs(limit)


def _doc_of(row: dict) -> str | None:
  """Return a finding row's ``doc:`` anchor.

  Args:
    row (dict): Finding row.

  Returns:
    str | None: Anchor without the prefix, or None.

  Examples:
    >>> _doc_of({"tags": ["pass", "doc:a.md#b"]})
    'a.md#b'
  """
  for tag in row.get("tags") or []:
    if tag.startswith(DOC_TAG_PREFIX):
      return tag.removeprefix(DOC_TAG_PREFIX)
  return None


def _text(value: Any) -> str:
  """Render a value on one line.

  Args:
    value (Any): Value.

  Returns:
    str: Text (JSON for non-strings).

  Examples:
    >>> _text({"a": 1})
    '{"a": 1}'
  """
  if isinstance(value, str):
    return value.replace("\n", " ")
  return json.dumps(value, default=str, sort_keys=True)


def _rank(severity: str) -> int:
  """Return a severity's rank, worst first.

  Args:
    severity (str): Severity.

  Returns:
    int: Index in ``SEVERITY_ORDER`` (unknown last).

  Examples:
    >>> _rank("fail") < _rank("info")
    True
  """
  if severity in SEVERITY_ORDER:
    return SEVERITY_ORDER.index(severity)
  return len(SEVERITY_ORDER)


def findings_section(
  reports: list[PartReport], base: Path, show: str
) -> tuple[list[str], list[str]]:
  """Render the findings grouped by part and id across tiers.

  Args:
    reports (list[PartReport]): Readable and unreadable reports.
    base (Path): Dir the report dirs live in (excerpts are read there).
    show (str): Display prefix of the report dirs.

  Returns:
    tuple[list[str], list[str]]: Section lines and the paste-block lines
    for the footer.

  Examples:
    >>> findings_section([], Path("/x"), "x")[0]
    ['## Findings', '', 'No fail, warn or skipped findings.']
  """
  groups: dict[tuple[str, str], list[tuple[PartReport, dict]]] = {}
  info: Counter[str] = Counter()
  for rep in reports:
    for row in (rep.doc or {}).get("findings", []):
      sev = row.get("severity")
      if sev in SHOWN_SEVERITIES or _near_threshold(row):
        groups.setdefault((rep.part, row["id"]), []).append((rep, row))
      elif sev == "info":
        info[rep.part] += 1
  lines = ["## Findings"]
  if not groups:
    lines += ["", "No fail, warn or skipped findings."]
  pastes: list[str] = []
  order = sorted(
    groups.items(),
    key=lambda kv: (
      min(_rank(r["severity"]) for _rep, r in kv[1]),
      _part_key(kv[0][0]),
      kv[0][1],
    ),
  )
  for (part, fid), hits in order:
    rep, row = hits[-1]
    worst = min((r["severity"] for _p, r in hits), key=_rank)
    label = "near-threshold" if worst == "info" else worst
    seen = ", ".join(f"{p.tier} {r['severity']}" for p, r in hits)
    lines += ["", f"### {label} {part} {fid} [{seen}]", _text(row["message"])]
    if row.get("expected") is not None or row.get("actual") is not None:
      lines.append(
        f"- expected: {_text(row.get('expected'))}"
        f" | actual: {_text(row.get('actual'))}"
      )
    if row.get("covers"):
      lines.append(f"- components: {', '.join(row['covers'])}")
    if _doc_of(row):
      lines.append(f"- doc: {_doc_of(row)}")
    for rel in (row.get("log_excerpts") or [])[:1]:
      lines.append(f"- excerpt: {show}/{rep.rel_dir}/{rel}")
      path = base / rep.rel_dir / rel
      if path.is_file() and not path.is_symlink():
        body = path.read_text(encoding="utf-8", errors="replace").splitlines()
        lines += [f"  | {x}" for x in body[-EXCERPT_LINES:]]
    if row.get("paste_block"):
      pastes += [f"{part} {rep.tier} {fid}:", "```bash", row["paste_block"]]
      pastes.append("```")
  if info:
    counts = ", ".join(f"{p} {info[p]}" for p in sorted(info, key=_part_key))
    lines += ["", f"Info findings (counts only): {counts}"]
  return lines, pastes


def coverage_section(reports: list[PartReport]) -> list[str]:
  """Render coverage, too-early and not-scheduled counts per report.

  Args:
    reports (list[PartReport]): Reports.

  Returns:
    list[str]: Section lines.

  Examples:
    >>> coverage_section([])
    ['## Coverage', '', 'No reports.']
  """
  lines = ["## Coverage", ""]
  if not reports:
    lines.append("No reports.")
  for rep in reports:
    if rep.doc is None:
      lines.append(f"- {rep.part} {rep.tier}: HARNESS {rep.problem}")
      continue
    cov = rep.doc["summary"].get("coverage")
    tags = Counter(t for r in rep.doc["findings"] for t in r.get("tags") or [])
    text = (
      f"{cov['covered']}/{cov['required']} components"
      + (f"; missing {', '.join(cov['missing'])}" if cov["missing"] else "")
      if cov
      else "no coverage gate"
    )
    lines.append(
      f"- {rep.part} {rep.tier}: {text}; too-early {tags['too-early']};"
      f" not-scheduled {tags['not-scheduled']}"
    )
  return lines


def trend_section(reports: list[PartReport]) -> list[str]:
  """Render each part's ``summary.trend`` across tiers.

  Args:
    reports (list[PartReport]): Reports.

  Returns:
    list[str]: Section lines (``key: t0 v -> t1 v``).

  Examples:
    >>> trend_section([])
    ['## Trends', '', 'No part reports a trend.']
  """
  lines = ["## Trends", ""]
  by_part: dict[str, dict[str, dict[str, Any]]] = {}
  for rep in reports:
    trend = ((rep.doc or {}).get("summary") or {}).get("trend")
    if trend:
      by_part.setdefault(rep.part, {})[rep.tier] = trend
  if not by_part:
    lines.append("No part reports a trend.")
  for part in sorted(by_part, key=_part_key):
    tiers = by_part[part]
    keys = list(dict.fromkeys(k for t in tiers.values() for k in t))
    lines += [f"### {part}", ""]
    for key in keys:
      vals = " -> ".join(
        f"{tier} {_text(tiers[tier].get(key, '-')) or '(none)'}"
        for tier in tiers
      )
      lines.append(f"- {key}: {vals}")
    lines.append("")
  return lines


def render_deploy(
  deploy_dir: Path, now: float, suite_exit: int | None
) -> tuple[str, int]:
  """Render the digest of one deploy dir.

  Args:
    deploy_dir (Path): Deploy dir (``suite.json``, ``<part>_t<N>/``).
    now (float): Current unix time.
    suite_exit (int | None): Suite exit from ``suite status`` (refreshed),
      else None (``suite.json`` ``exit``).

  Returns:
    tuple[str, int]: Digest text and its exit code.

  Examples:
    >>> render_deploy(Path("/nonexistent"), 0.0, None)[1]
    3
  """
  problems: list[str] = []
  suite: dict | None = None
  try:
    suite = json.loads((deploy_dir / SUITE_JSON).read_text(encoding="utf-8"))
  except (OSError, ValueError) as exc:
    problems.append(f"DIGEST-SUITE-UNREADABLE: {SUITE_JSON} {exc}")
  if suite is not None and not isinstance(suite, dict):
    problems.append(f"DIGEST-SUITE-UNREADABLE: {SUITE_JSON} is not an object")
    suite = None
  suite = suite or {}
  host_path = deploy_dir / HOST_FACTS
  host_text = (
    host_path.read_text(encoding="utf-8", errors="replace")
    if host_path.is_file()
    else ""
  )
  keys, sections = parse_host(host_text)
  active = set(keys["active_units"].split()) if "active_units" in keys else None
  reports = discover(deploy_dir, suite)
  problems += [
    f"DIGEST-REPORT-UNUSABLE: {r.rel_dir}/{REPORT_JSON} {r.problem}"
    for r in reports
    if r.problem
  ]
  deploy_id = suite.get("deploy_id") or deploy_dir.name
  show = f"{REPORTS_ROOT}/{deploy_id}"
  statuses = {
    tier: tier_status(suite.get(tier) or {}, now, active) for tier in TIERS
  }
  code = suite_exit if suite_exit is not None else int(suite.get("exit") or 0)
  code = max([code, *(r.exit_code for r in reports)])
  compared, compare_code = compare_section(deploy_dir)
  if {"overdue", "running-stale"} & set(statuses.values()) or compare_code:
    code = max(code, 1)
  if problems:
    code = 3
  lines = [
    f"# Deploy smoke digest {deploy_id}",
    "",
    f"- image: {str(suite.get('pipeline_image') or 'unknown')[:12]}",
    f"- deploy kind: {suite.get('deploy_kind', 'unknown')}",
    f"- pipeline StartedAt: {suite.get('started_at', 'unknown')}",
    "- checkout commit: "
    + str(suite.get("checkout_commit") or keys.get("checkout_commit", "?")),
    f"- digest time: {iso_z(now)}",
    f"- suite exit: {suite.get('exit') if suite_exit is None else suite_exit}",
    f"- digest exit: {code}",
  ]
  if problems:
    lines += ["", "## Harness problems", ""]
    lines += [f"- {p}" for p in problems]
  parts = sorted(
    {p for t in TIERS for p in tier_parts(suite.get(t) or {})}
    | {r.part for r in reports},
    key=_part_key,
  )
  lines += [
    "",
    "## Tiers",
    "",
    "| tier | status | due | " + " | ".join(parts) + " |",
    "| --- | --- | --- | " + " | ".join("---" for _ in parts) + " |",
  ]
  for tier in TIERS:
    entry = suite.get(tier) or {}
    cells = []
    for part in parts:
      pe = tier_parts(entry).get(part) or {}
      if pe.get("skipped_reason"):
        cells.append(f"skipped ({pe['skipped_reason']})")
      elif pe.get("exit") is not None:
        cells.append(f"exit={pe['exit']}")
      else:
        cells.append("-")
    lines.append(
      f"| {tier} | {statuses[tier]} | {entry.get('due_at') or '-'} | "
      + " | ".join(cells)
      + " |"
    )
  if any(s not in ("done", "skipped", "superseded") for s in statuses.values()):
    lines += ["", "## Scheduler", ""]
    lines += sections.get("Scheduler") or ["(no host facts)"]
  body, pastes = findings_section(reports, deploy_dir, show)
  lines += ["", *body, "", *coverage_section(reports), ""]
  lines += trend_section(reports)
  lines += compared
  lines += ["## Containers now", ""]
  lines += sections.get("Containers") or ["(no host facts)"]
  lines += _footer(reports, show, pastes, previous_pipeline_files(deploy_dir))
  return "\n".join(clean_line(x) for x in lines) + "\n", code


def previous_pipeline_files(deploy_dir: Path) -> list[str]:
  """List the saved evidence of the pipeline this deploy replaced.

  Args:
    deploy_dir (Path): Deploy dir.

  Returns:
    list[str]: ``PREVIOUS_PIPELINE_LOG`` and each record under
    ``PREVIOUS_LAST_EXIT_DIR`` that exists, relative to the deploy dir.

  Examples:
    >>> previous_pipeline_files(Path("/nonexistent"))
    []
  """
  found = (
    [PREVIOUS_PIPELINE_LOG]
    if (deploy_dir / PREVIOUS_PIPELINE_LOG).is_file()
    else []
  )
  records = deploy_dir / PREVIOUS_LAST_EXIT_DIR
  if records.is_dir():
    found += sorted(
      f"{PREVIOUS_LAST_EXIT_DIR}/{p.name}" for p in records.glob("*.json")
    )
  return found


def _footer(
  reports: list[PartReport],
  show: str,
  pastes: list[str],
  deploy_files: list[str] | None = None,
) -> list[str]:
  """Render the files to hand Claude next and the reports' paste blocks.

  Args:
    reports (list[PartReport]): Reports.
    show (str): Display prefix of the report dirs.
    pastes (list[str]): Paste-block lines from ``findings_section``.
    deploy_files (list[str] | None): Further files of the deploy dir
      (relative to it) to hand Claude, listed after the reports.

  Returns:
    list[str]: Footer lines.

  Examples:
    >>> _footer([], "x", [])[:2]
    ['', '## Send Claude next']
  """
  lines = ["", "## Send Claude next", ""]
  lines += [f"- {show}/{r.rel_dir}/{REPORT_JSON}" for r in reports]
  for rep in reports:
    for row in (rep.doc or {}).get("findings", []):
      if row.get("severity") in SHOWN_SEVERITIES:
        lines += [
          f"- {show}/{rep.rel_dir}/{x}" for x in row.get("log_excerpts") or []
        ]
  lines += [f"- {show}/{f}" for f in deploy_files or []]
  if pastes:
    lines += ["", "Paste blocks (re-read a finding's window):", "", *pastes]
  return lines


def render_report_dir(report_dir: Path, show: str) -> tuple[str, int]:
  """Render one report dir on its own.

  Args:
    report_dir (Path): Dir holding ``report.json``.
    show (str): Display path of the dir.

  Returns:
    tuple[str, int]: Digest text and the report's exit (3 unusable).

  Examples:
    >>> render_report_dir(Path("/nonexistent/sync_t0"), "x")[1]
    3
  """
  match = PART_DIR_RE.match(report_dir.name)
  part, tier = match.groups() if match else (report_dir.name, "t0")
  rep = read_report(report_dir.parent, part, tier, report_dir.name)
  lines = [f"# Smoke report digest {show}", ""]
  if rep.problem:
    lines.append(f"- HARNESS DIGEST-REPORT-UNUSABLE: {rep.problem}")
  lines.append(f"- exit: {rep.exit_code}")
  body, pastes = findings_section(
    [rep], report_dir.parent, str(Path(show).parent)
  )
  lines += ["", *body, "", *coverage_section([rep]), ""]
  lines += trend_section([rep])
  lines += _footer([rep], str(Path(show).parent), pastes)
  return "\n".join(clean_line(x) for x in lines) + "\n", rep.exit_code


def bound(text: str, full: bool, where: str) -> str:
  """Cut the printed digest at ``MAX_LINES`` lines / ``MAX_BYTES`` bytes.

  Args:
    text (str): Complete digest.
    full (bool): Print everything.
    where (str): Path of the complete digest for the cut marker.

  Returns:
    str: Text to print.

  Examples:
    >>> bound("a\\n", False, "d.md")
    'a\\n'
  """
  if full:
    return text
  lines = text.splitlines()
  kept: list[str] = []
  size = 0
  for line in lines:
    size += len(line.encode("utf-8")) + 1
    if len(kept) >= MAX_LINES - 1 or size > MAX_BYTES - LINE_MAX:
      break
    kept.append(line)
  if len(kept) == len(lines):
    return text
  kept.append(
    f"... cut: {len(lines) - len(kept)} more lines; complete digest {where}"
    " (--full prints everything)"
  )
  return "\n".join(kept) + "\n"


def build_parser() -> argparse.ArgumentParser:
  """Build the renderer's argument parser.

  Returns:
    argparse.ArgumentParser: Parser for ``main``.

  Examples:
    >>> build_parser().parse_args(["--deploy-dir", "/d"]).full
    False
  """
  p = argparse.ArgumentParser(
    prog="python3 -m smoke_core.digest",
    description="Render the deploy smoke digest of one deploy dir.",
  )
  where = p.add_mutually_exclusive_group(required=True)
  where.add_argument("--deploy-dir", type=Path)
  where.add_argument("--report-dir", type=Path)
  p.add_argument("--suite-exit", type=int, choices=(0, 1, 2, 3))
  p.add_argument(
    "--display-path",
    default=None,
    help="path shown for the report dir (--report-dir) or digest.md",
  )
  p.add_argument("--full", action="store_true")
  p.add_argument("--now", type=float, default=None)
  return p


def main(argv: list[str] | None = None) -> int:
  """Render, write ``digest.md`` (deploy mode), print, end with the exit.

  Args:
    argv (list[str] | None): Arguments; ``sys.argv[1:]`` when None.

  Returns:
    int: Digest exit (0-3).

  Examples:
    >>> main(["--report-dir", "/nonexistent/sync_t0"])  # doctest: +SKIP
    3
  """
  args = build_parser().parse_args(argv)
  now = time.time() if args.now is None else args.now
  if args.report_dir is not None:
    show = args.display_path or str(args.report_dir)
    text, code = render_report_dir(args.report_dir, show)
    where = "(not written; --report-dir)"
  else:
    text, code = render_deploy(args.deploy_dir, now, args.suite_exit)
    target = args.deploy_dir / DIGEST_MD
    try:
      write_private(target, text)
      where = args.display_path or str(target)
    except OSError as exc:
      code = 3
      text += clean_line(f"DIGEST-WRITE: {target}: {exc}") + "\n"
      where = "(not written)"
  sys.stdout.write(bound(text, args.full, where))
  print(f"{STDOUT_TAG}: exit={code}")
  return code


if __name__ == "__main__":
  sys.exit(main())

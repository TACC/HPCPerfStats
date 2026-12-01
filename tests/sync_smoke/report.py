"""sync tier report: report.json (own schema), report.md, log excerpts.

The finding definition is site_smoke's (``report_schema.json`` refers to
``site_smoke/report_schema.json#/$defs/finding``); from
``site_smoke.report`` only ``compute_exit``, ``shell_lines`` and
``prepare_report_dir`` are reused. Every fail or warn finding with a
``log_window`` gets ``logs/<n>-pipeline.log`` (the window's sync_timedb
lines of the tier's ``pipeline.log``) and a paste block that re-reads the
window from the live container. Files are written 0600 in a 0700 dir.

Stdlib only at runtime; ``validate_report`` imports ``jsonschema`` lazily
(host unit tests only: the pipeline image has no jsonschema).

Attributes:
  SCHEMA_PATH (Path): This report's schema.
  SITE_SCHEMA_PATH (Path): site_smoke's report schema (finding definition).
  SCHEMA_VERSION (int): ``report.json`` ``schema_version``.
  PIPELINE_CONTAINER (str): Default pipeline container in paste blocks.
  EXCERPT_SEVERITIES (tuple[str, ...]): Severities that get log excerpts.
  EXCERPT_MAX_LINES (int): Lines kept per excerpt file.
  SEVERITY_ORDER (tuple[str, ...]): Severities, worst first.
  REPORT_JSON (str): Report file name.
  REPORT_MD (str): Markdown file name.
"""

from __future__ import annotations

import json
import shlex
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from site_smoke.finding import Finding, iso_z
from site_smoke.report import compute_exit, prepare_report_dir, shell_lines

from sync_smoke import components as C
from sync_smoke.baseline import write_private
from sync_smoke.logparse import Record

SCHEMA_PATH = Path(__file__).resolve().parent / "report_schema.json"
SITE_SCHEMA_PATH = (
  Path(__file__).resolve().parent.parent / "site_smoke" / "report_schema.json"
)
SCHEMA_VERSION = 1
PIPELINE_CONTAINER = "hpcperfstats_pipeline_1"
EXCERPT_SEVERITIES = ("fail", "warn")
EXCERPT_MAX_LINES = 200
SEVERITY_ORDER = ("fail", "warn", "skipped", "info", "n/a")
REPORT_JSON = "report.json"
REPORT_MD = "report.md"


def harness_failed(findings: Iterable[Finding]) -> bool:
  """Return True when a harness-layer finding failed (exit 3).

  Args:
    findings (Iterable[Finding]): Findings of the run.

  Returns:
    bool: True on any ``layer="harness"`` ``fail``.

  Examples:
    >>> harness_failed([Finding("X", "fail", "harness", "real-data")])
    True
  """
  return any(f.layer == "harness" and f.severity == "fail" for f in findings)


def exit_code(findings: list[Finding]) -> int:
  """Map findings to the process exit code via ``compute_exit``.

  Args:
    findings (list[Finding]): Findings of the run.

  Returns:
    int: 3 harness fail, 2 fail, 1 warn or skipped, else 0.

  Examples:
    >>> exit_code([Finding("X", "warn", "data", "real-data")])
    1
  """
  return compute_exit(findings, harness_error=harness_failed(findings))


def _jsonable(value: Any) -> Any:
  """Convert a finding value into JSON-native types.

  Args:
    value (Any): Mapping, sequence, set, datetime, Path or scalar.

  Returns:
    Any: JSON-native equivalent (sets sorted, unknown objects ``str``).

  Examples:
    >>> _jsonable({"a": (1, {2})})
    {'a': [1, [2]]}
  """
  if isinstance(value, dict):
    return {str(k): _jsonable(v) for k, v in value.items()}
  if isinstance(value, (list, tuple)):
    return [_jsonable(v) for v in value]
  if isinstance(value, (set, frozenset)):
    return sorted((_jsonable(v) for v in value), key=repr)
  if isinstance(value, datetime):
    return iso_z(value)
  if value is None or isinstance(value, (str, int, float, bool)):
    return value
  return str(value)


def pipeline_paste_block(window: dict, container: str) -> str | None:
  """Build the command that re-reads a finding's window from the pipeline.

  Args:
    window (dict): ``{"since": iso, "until": iso}``.
    container (str): Pipeline container name.

  Returns:
    str | None: Newline-joined lines within ``PASTE_WIDTH`` (no heredoc),
    or None when a token cannot fit.

  Examples:
    >>> print(pipeline_paste_block({"since": "2026-12-01T08:00:00Z",
    ...   "until": "2026-12-01T08:01:00Z"}, "p"))
    podman logs --timestamps --since 2026-12-01T08:00:00Z --until \\
      2026-12-01T08:01:00Z p 2>&1 | grep -F '[sync_timedb' | tail -n \\
      200
  """
  tokens = [
    "podman",
    "logs",
    "--timestamps",
    "--since",
    shlex.quote(window["since"]),
    "--until",
    shlex.quote(window["until"]),
    shlex.quote(container),
    "2>&1",
    "|",
    "grep",
    "-F",
    shlex.quote("[sync_timedb"),
    "|",
    "tail",
    "-n",
    str(EXCERPT_MAX_LINES),
  ]
  try:
    return "\n".join(shell_lines(tokens))
  except ValueError:
    return None


def write_excerpts(
  report_dir: Path, findings: list[Finding], records: Iterable[Record]
) -> None:
  """Write ``logs/<n>-pipeline.log`` for each fail/warn finding's window.

  Each excerpt keeps the given sync_timedb records inside the finding's
  ``log_window``, at most ``EXCERPT_MAX_LINES``, and sets the finding's
  ``log_excerpts``.

  Args:
    report_dir (Path): Tier dir (``logs/`` must exist).
    findings (list[Finding]): Findings; updated in place.
    records (Iterable[Record]): The tier's parsed sync_timedb records.

  Returns:
    None

  Examples:
    >>> write_excerpts(Path("/tmp/r"), [], [])
  """
  windows = [
    (
      f,
      datetime.fromisoformat(f.log_window["since"]),
      datetime.fromisoformat(f.log_window["until"]),
    )
    for f in findings
    if f.severity in EXCERPT_SEVERITIES and f.log_window is not None
  ]
  if not windows:
    return
  chunks: list[list[str]] = [[] for _ in windows]
  for rec in records:
    for idx, (_f, since, until) in enumerate(windows):
      if since <= rec.ts <= until and len(chunks[idx]) < EXCERPT_MAX_LINES:
        chunks[idx].append(rec.raw)
  for n, ((f, _s, _u), lines) in enumerate(
    zip(windows, chunks, strict=True), start=1
  ):
    if lines:
      rel = f"logs/{n}-pipeline.log"
      write_private(report_dir / rel, "\n".join(lines) + "\n")
      f.log_excerpts = [rel]


def build_report(
  findings: list[Finding], meta: dict, required: list[str]
) -> dict:
  """Assemble the ``report.json`` document.

  Args:
    findings (list[Finding]): Every finding (coverage findings included).
    meta (dict): Run metadata (schema ``meta`` keys).
    required (list[str]): Components the coverage gate required.

  Returns:
    dict: Report document.

  Examples:
    >>> build_report([], {}, [])["summary"]["exit_code"]
    0
  """
  rows = []
  for f in findings:
    row = _jsonable(f.to_dict())
    row["paste_block"] = (
      pipeline_paste_block(f.log_window, PIPELINE_CONTAINER)
      if f.log_window and f.severity in EXCERPT_SEVERITIES
      else None
    )
    rows.append(row)
  covered = {c for f in findings for c in f.covers}
  missing = [c for c in required if c not in covered]
  per: dict[str, list[str]] = {c.name: [] for c in C.REGISTRY}
  for f in findings:
    for c in f.covers:
      if c in per:
        per[c].append(f.severity)
  components = [
    {
      "name": comp.name,
      "kind": comp.kind,
      "findings": len(per[comp.name]),
      "worst": next((s for s in SEVERITY_ORDER if s in per[comp.name]), None),
    }
    for comp in C.REGISTRY
  ]
  return {
    "schema_version": SCHEMA_VERSION,
    "meta": meta,
    "summary": {
      "total": len(findings),
      "by_severity": dict(Counter(f.severity for f in findings)),
      "by_layer": dict(Counter(f.layer for f in findings)),
      "exit_code": exit_code(findings),
      "coverage": {
        "required": len(required),
        "covered": len(required) - len(missing),
        "missing": missing,
      },
    },
    "findings": rows,
    "components": components,
  }


def validate_report(doc: dict) -> list[str]:
  """Validate a report against ``report_schema.json`` (host tests only).

  Args:
    doc (dict): Report document.

  Returns:
    list[str]: One message per schema error; empty when valid.

  Examples:
    >>> validate_report({})[:1]  # doctest: +SKIP
    ["'schema_version' is a required property"]
  """
  import jsonschema
  from referencing import Registry, Resource

  schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
  site = json.loads(SITE_SCHEMA_PATH.read_text(encoding="utf-8"))
  registry = Registry().with_resource(site["$id"], Resource.from_contents(site))
  validator = jsonschema.Draft202012Validator(schema, registry=registry)
  return [
    f"{'/'.join(str(p) for p in err.absolute_path)}: {err.message}".lstrip(": ")
    for err in sorted(validator.iter_errors(doc), key=lambda e: list(e.path))
  ]


def _md_text(value: Any) -> str:
  """Render a value on one Markdown line (pipes escaped, length capped).

  Args:
    value (Any): Value.

  Returns:
    str: Inline text.

  Examples:
    >>> _md_text({"a": 1})
    '{"a": 1}'
  """
  text = value if isinstance(value, str) else json.dumps(value, default=str)
  return text.replace("|", "\\|").replace("\n", " ")[:300]


def render_markdown(doc: dict) -> str:
  """Render the report as Markdown for operators.

  Fail, warn and skipped findings get a section each with expected/actual
  and the excerpt path; fail and warn findings with a ``log_window`` also
  get a ``bash`` paste block; info notes (not passes),
  passes and n/a are listed one line each.

  Args:
    doc (dict): ``build_report`` document.

  Returns:
    str: Markdown text ending in a newline.

  Examples:
    >>> render_markdown(build_report([], {"tier": "t0", "deploy_id": "d"}, []))[
    ...   :30
    ... ]
    '# sync_timedb smoke t0 (deploy'
  """
  meta, summary = doc["meta"], doc["summary"]
  sev = summary["by_severity"]
  lines = [
    f"# sync_timedb smoke {meta.get('tier')} (deploy {meta.get('deploy_id')})",
    "",
    f"- Exit: **{summary['exit_code']}**"
    f" ({', '.join(f'{k} {sev[k]}' for k in SEVERITY_ORDER if k in sev)})",
    f"- Coverage: {summary['coverage']['covered']}/"
    f"{summary['coverage']['required']} components",
  ]
  for key in ("deploy_kind", "started_at", "capture_end", "restarted"):
    if meta.get(key):
      lines.append(f"- {key}: {meta[key]}")
  if meta.get("indicators"):
    absent = [k for k, v in meta["indicators"].items() if not v]
    lines.append(f"- Group E absent: {', '.join(absent) or 'none'}")
  by_sev: dict[str, list[dict]] = {s: [] for s in SEVERITY_ORDER}
  for f in doc["findings"]:
    by_sev[f["severity"]].append(f)
  for severity in ("fail", "warn", "skipped"):
    if not by_sev[severity]:
      continue
    lines += ["", f"## {severity.capitalize()} ({len(by_sev[severity])})"]
    for f in by_sev[severity]:
      lines += ["", f"### {f['id']}", "", _md_text(f["message"])]
      for key in ("expected", "actual"):
        if f[key] is not None:
          lines.append(f"- {key}: `{_md_text(f[key])}`")
      if f["covers"]:
        lines.append(f"- covers: {', '.join(f['covers'])}")
      if f["log_excerpts"]:
        lines.append(f"- log excerpt: `{f['log_excerpts'][0]}`")
      if f["paste_block"]:
        lines += ["", "```bash", f["paste_block"], "```"]
  notes = [f for f in by_sev["info"] if "pass" not in f["tags"]]
  passes = [f for f in by_sev["info"] if "pass" in f["tags"]]
  for title, rows in (
    ("Info", notes),
    ("Pass", passes),
    ("n/a", by_sev["n/a"]),
  ):
    if rows:
      lines += ["", f"## {title} ({len(rows)})", ""]
      lines += [f"- {f['id']}: {_md_text(f['message'])}" for f in rows]
  return "\n".join(lines) + "\n"


def write_report(
  tier_dir: Path,
  findings: list[Finding],
  meta: dict,
  required: list[str],
  records: Iterable[Record] = (),
) -> tuple[Path, int]:
  """Write excerpts, ``report.json`` and ``report.md`` into the tier dir.

  Args:
    tier_dir (Path): Tier dir (tightened to 0700 with ``logs/``).
    findings (list[Finding]): Every finding.
    meta (dict): Run metadata.
    required (list[str]): Components the coverage gate required.
    records (Iterable[Record]): Parsed sync_timedb records for excerpts.

  Returns:
    tuple[Path, int]: ``report.json`` path and the exit code.

  Examples:
    >>> write_report(Path("/tmp/r"), [], {}, [])  # doctest: +SKIP
  """
  prepare_report_dir(tier_dir)
  write_excerpts(tier_dir, findings, records)
  doc = build_report(findings, meta, required)
  path = tier_dir / REPORT_JSON
  write_private(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")
  write_private(tier_dir / REPORT_MD, render_markdown(doc))
  return path, doc["summary"]["exit_code"]


def utc_iso(unix: float | None) -> str | None:
  """Format unix seconds as ``YYYY-MM-DDTHH:MM:SSZ``.

  Args:
    unix (float | None): Seconds since the epoch.

  Returns:
    str | None: ISO text, or None.

  Examples:
    >>> utc_iso(0.0)
    '1970-01-01T00:00:00Z'
  """
  if unix is None:
    return None
  return iso_z(datetime.fromtimestamp(unix, tz=UTC))

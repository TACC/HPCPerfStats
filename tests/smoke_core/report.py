"""Daemon tier report: report.json (shared schema), report.md, log excerpts.

One report shape serves every pipeline daemon part (sync, listend,
metrics); the profile supplies the title, the log prefix and the component
registry. The finding definition is site_smoke's (``report_schema.json``
refers to ``site_smoke/report_schema.json#/$defs/finding``); from
``site_smoke.report`` only ``compute_exit``, ``shell_lines`` and
``prepare_report_dir`` are reused. Every fail or warn finding with a
``log_window`` gets ``logs/<n>-pipeline.log`` (the window's lines of the
daemon in the tier's ``pipeline.log``) and a paste block that re-reads the
window from the live container. Every finding row carries a
``doc:<path>#<slug>`` tag (``doc_anchor``), and ``summary.trend`` (when the
driver passes one) compares the tier's failing ids with the previous tier's
report and carries the daemon's counters, so ``tests/check_deploy_smoke.sh``
renders every part with no per-part code. Files are written 0600 in a 0700
dir.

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
  DOC_TAG_PREFIX (str): Prefix of the finding tag that names the doc
    section explaining it (``doc:<path>#<slug>``).
  THRESHOLD_MARGIN_TAG (str): Tag of an info finding that records a
    threshold check's observed value (``actual``) and limit
    (``expected``), both numbers.
  FAILING_SEVERITIES (tuple[str, ...]): Severities ``summary.trend``
    counts as failing.
  _TIER_PREFIX_RE (re.Pattern[str]): Tier prefix of a check id
    (``T0-BOOT-READY``) that the signature lookup drops.
"""

from __future__ import annotations

import json
import re
import shlex
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from site_smoke.finding import Finding, iso_z
from site_smoke.report import compute_exit, prepare_report_dir, shell_lines

from smoke_core.baseline import write_private
from smoke_core.logparse import Record

if TYPE_CHECKING:
  from smoke_core.profile import DaemonProfile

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
DOC_TAG_PREFIX = "doc:"
THRESHOLD_MARGIN_TAG = "threshold-margin"
FAILING_SEVERITIES = ("fail", "warn")
_TIER_PREFIX_RE = re.compile(r"^T[012]-")


def doc_anchor(
  finding_id: str,
  profile: DaemonProfile,
  check_anchors: Mapping[str, str] | None = None,
) -> str:
  """Return the doc (``<path>#<slug>`` when known) that explains a finding.

  Lookup order: the anchor of the check whose id is the finding id or a
  dash-prefix of it (``CheckSpec.doc_anchor``); the anchor of the
  signature whose id is the longest dash-prefix of the finding id without
  ``<PREFIX>-`` (and without a ``T<N>-`` tier prefix); else the profile's
  main doc.

  Args:
    finding_id (str): Finding id (``SYNC-STALL-SEAL-SLOT-ORDER``).
    profile (DaemonProfile): Daemon (id prefix, signatures, doc).
    check_anchors (Mapping[str, str] | None): Check id to doc anchor.

  Returns:
    str: Checkout-relative doc path with an optional ``#slug``.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> p = NS(
    ...   id_prefix="D",
    ...   doc="d.md",
    ...   signatures=(NS(id="CENSUS", doc_anchor="r.md#census"),),
    ... )
    >>> doc_anchor("D-T0-CENSUS-ALIVE", p), doc_anchor("D-OTHER", p)
    ('r.md#census', 'd.md')
  """
  anchors = check_anchors or {}
  parts = finding_id.split("-")
  for n in range(len(parts), 0, -1):
    if anchors.get("-".join(parts[:n])):
      return anchors["-".join(parts[:n])]
  by_id = {s.id: s.doc_anchor for s in profile.signatures}
  bare = finding_id.removeprefix(f"{profile.id_prefix}-")
  for stem in (bare, _TIER_PREFIX_RE.sub("", bare)):
    parts = stem.split("-")
    for n in range(len(parts), 0, -1):
      if "-".join(parts[:n]) in by_id:
        return by_id["-".join(parts[:n])]
  return profile.doc


def doc_tag(tags: Iterable[str], anchor: str) -> list[str]:
  """Return ``tags`` with a ``doc:`` tag added unless one is there.

  Args:
    tags (Iterable[str]): The finding's tags.
    anchor (str): Doc anchor for the added tag.

  Returns:
    list[str]: Tags, led by ``doc:<anchor>`` when none was set.

  Examples:
    >>> doc_tag(["pass"], "a.md#x")
    ['doc:a.md#x', 'pass']
  """
  out = list(tags)
  if any(t.startswith(DOC_TAG_PREFIX) for t in out):
    return out
  return [f"{DOC_TAG_PREFIX}{anchor}", *out]


def failing_ids(rows: Iterable[Mapping[str, Any]]) -> set[str]:
  """Return the ids of fail and warn findings (``report.json`` rows).

  Args:
    rows (Iterable[Mapping[str, Any]]): Findings with ``id`` / ``severity``.

  Returns:
    set[str]: Failing finding ids.

  Examples:
    >>> sorted(
    ...   failing_ids(
    ...     [{"id": "A", "severity": "warn"}, {"id": "B", "severity": "info"}]
    ...   )
    ... )
    ['A']
  """
  return {r["id"] for r in rows if r["severity"] in FAILING_SEVERITIES}


def load_report(tier_dir: Path | None) -> dict | None:
  """Read a tier's ``report.json``; None when absent or unreadable.

  Args:
    tier_dir (Path | None): Tier dir.

  Returns:
    dict | None: The report document.

  Examples:
    >>> load_report(None) is None
    True
  """
  if tier_dir is None:
    return None
  try:
    doc = json.loads((tier_dir / REPORT_JSON).read_text(encoding="utf-8"))
  except OSError, ValueError:
    return None
  return doc if isinstance(doc, dict) else None


def build_trend(
  findings: Iterable[Finding],
  prev_report: dict | None,
  values: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
  """Build ``summary.trend``: failing ids against the previous tier.

  ``failing_new`` / ``failing_resolved`` / ``failing_persisting`` are
  space-joined sorted ids; with no previous report every failing id is
  new and ``previous_tier`` is ``none``. ``values`` (daemon counters such
  as ``consumed_total``, ``restarts``, ``previous_exit``) are added as
  they are; None values are dropped.

  Args:
    findings (Iterable[Finding]): This tier's findings.
    prev_report (dict | None): The previous tier's ``report.json``.
    values (Mapping[str, Any] | None): Extra flat name -> number/string.

  Returns:
    dict[str, Any]: Flat name -> number or string.

  Examples:
    >>> f = [Finding("A", "fail", "data", "real-data")]
    >>> prev = {
    ...   "meta": {"tier": "t0"},
    ...   "findings": [{"id": "B", "severity": "warn"}],
    ... }
    >>> t = build_trend(f, prev)
    >>> t["failing_new"], t["failing_resolved"], t["previous_tier"]
    ('A', 'B', 't0')
  """
  rows = [{"id": f.id, "severity": f.severity} for f in findings]
  now = failing_ids(rows)
  before = (
    failing_ids(prev_report.get("findings") or []) if prev_report else set()
  )
  sev = Counter(r["severity"] for r in rows)
  trend: dict[str, Any] = {
    "fail": sev["fail"],
    "warn": sev["warn"],
    "failing_new": " ".join(sorted(now - before)),
    "failing_resolved": " ".join(sorted(before - now)),
    "failing_persisting": " ".join(sorted(now & before)),
    "previous_tier": (
      str((prev_report.get("meta") or {}).get("tier") or "unknown")
      if prev_report
      else "none"
    ),
  }
  for key, value in (values or {}).items():
    if value is not None:
      trend[key] = value
  return trend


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


def pipeline_paste_block(
  window: dict, container: str, script: str
) -> str | None:
  """Build the command that re-reads a finding's window from the pipeline.

  Args:
    window (dict): ``{"since": iso, "until": iso}``.
    container (str): Pipeline container name.
    script (str): Daemon log prefix the command greps for (``[<script>``).

  Returns:
    str | None: Newline-joined lines within ``site_smoke.report.PASTE_WIDTH``
    (no heredoc),
    or None when a token cannot fit.

  Examples:
    >>> print(pipeline_paste_block({"since": "2026-12-01T08:00:00Z",
    ...   "until": "2026-12-01T08:01:00Z"}, "p", "sync_timedb"))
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
    shlex.quote(f"[{script}"),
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

  An excerpt holds the finding's evidence lines (its ``body_excerpt``)
  when it has them, else the given daemon records inside its
  ``log_window``, at most ``EXCERPT_MAX_LINES``. Sets the finding's
  ``log_excerpts``.

  Args:
    report_dir (Path): Tier dir (``logs/`` must exist).
    findings (list[Finding]): Findings; updated in place.
    records (Iterable[Record]): The tier's parsed records of the daemon.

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
  chunks = [(f.body_excerpt or "").splitlines() for f, _s, _u in windows]
  for rec in records:
    for idx, (f, since, until) in enumerate(windows):
      if (
        not f.body_excerpt
        and since <= rec.ts <= until
        and len(chunks[idx]) < EXCERPT_MAX_LINES
      ):
        chunks[idx].append(rec.raw)
  for n, ((f, _s, _u), lines) in enumerate(
    zip(windows, chunks, strict=True), start=1
  ):
    if lines:
      rel = f"logs/{n}-pipeline.log"
      write_private(report_dir / rel, "\n".join(lines) + "\n")
      f.log_excerpts = [rel]


def build_report(
  findings: list[Finding],
  meta: dict,
  required: list[str],
  profile: DaemonProfile,
  check_anchors: Mapping[str, str] | None = None,
  trend: dict[str, Any] | None = None,
) -> dict:
  """Assemble the ``report.json`` document.

  Every finding row carries a ``doc:`` tag (``doc_anchor``); ``trend``
  becomes ``summary.trend`` when given.

  Args:
    findings (list[Finding]): Every finding (coverage findings included).
    meta (dict): Run metadata (schema ``meta`` keys).
    required (list[str]): Components the coverage gate required.
    profile (DaemonProfile): Daemon (log prefix, component registry,
      signatures and doc for the ``doc:`` tags).
    check_anchors (Mapping[str, str] | None): Check id to doc anchor.
    trend (dict[str, Any] | None): ``build_trend`` result.

  Returns:
    dict: Report document.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> build_report([], {}, [], NS(name="d", registry=()))["summary"][
    ...   "exit_code"
    ... ]
    0
  """
  rows = []
  for f in findings:
    row = _jsonable(f.to_dict())
    row["tags"] = doc_tag(row["tags"], doc_anchor(f.id, profile, check_anchors))
    row["paste_block"] = (
      pipeline_paste_block(f.log_window, PIPELINE_CONTAINER, profile.name)
      if f.log_window and f.severity in EXCERPT_SEVERITIES
      else None
    )
    rows.append(row)
  covered = {c for f in findings for c in f.covers}
  missing = [c for c in required if c not in covered]
  per: dict[str, list[str]] = {c.name: [] for c in profile.registry}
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
    for comp in profile.registry
  ]
  summary: dict[str, Any] = {
    "total": len(findings),
    "by_severity": dict(Counter(f.severity for f in findings)),
    "by_layer": dict(Counter(f.layer for f in findings)),
    "exit_code": exit_code(findings),
    "coverage": {
      "required": len(required),
      "covered": len(required) - len(missing),
      "missing": missing,
    },
  }
  if trend is not None:
    summary["trend"] = trend
  return {
    "schema_version": SCHEMA_VERSION,
    "meta": meta,
    "summary": summary,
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


def render_markdown(doc: dict, profile: DaemonProfile) -> str:
  """Render the report as Markdown for operators.

  Fail, warn and skipped findings get a section each with expected/actual
  and the excerpt path; fail and warn findings with a ``log_window`` also
  get a ``bash`` paste block; info notes (not passes),
  passes and n/a are listed one line each. A meta ``indicators`` map
  (sync's Group E) lists the absent ones.

  Args:
    doc (dict): ``build_report`` document.
    profile (DaemonProfile): Daemon (report title).

  Returns:
    str: Markdown text ending in a newline.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> p = NS(name="listend", title="listend smoke", registry=())
    >>> render_markdown(
    ...   build_report([], {"tier": "t0", "deploy_id": "d"}, [], p), p
    ... )[:26]
    '# listend smoke t0 (deploy'
  """
  meta, summary = doc["meta"], doc["summary"]
  sev = summary["by_severity"]
  lines = [
    f"# {profile.title} {meta.get('tier')} (deploy {meta.get('deploy_id')})",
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
      lines += [
        f"- doc: `{t.removeprefix(DOC_TAG_PREFIX)}`"
        for t in f["tags"]
        if t.startswith(DOC_TAG_PREFIX)
      ]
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
  if summary.get("trend"):
    lines += ["", "## Trend", ""]
    lines += [f"- {k}: {_md_text(v)}" for k, v in summary["trend"].items()]
  return "\n".join(lines) + "\n"


def write_report(
  tier_dir: Path,
  findings: list[Finding],
  meta: dict,
  required: list[str],
  profile: DaemonProfile,
  records: Iterable[Record] = (),
  check_anchors: Mapping[str, str] | None = None,
  trend: dict[str, Any] | None = None,
) -> tuple[Path, int]:
  """Write excerpts, ``report.json`` and ``report.md`` into the tier dir.

  Args:
    tier_dir (Path): Tier dir (tightened to 0700 with ``logs/``).
    findings (list[Finding]): Every finding.
    meta (dict): Run metadata.
    required (list[str]): Components the coverage gate required.
    profile (DaemonProfile): Daemon (title, log prefix, registry).
    records (Iterable[Record]): Parsed records of the daemon for excerpts.
    check_anchors (Mapping[str, str] | None): Check id to doc anchor.
    trend (dict[str, Any] | None): ``summary.trend``, when known.

  Returns:
    tuple[Path, int]: ``report.json`` path and the exit code.

  Examples:
    >>> write_report(Path("/tmp/r"), [], {}, [], profile)  # doctest: +SKIP
  """
  prepare_report_dir(tier_dir)
  write_excerpts(tier_dir, findings, records)
  doc = build_report(
    findings, meta, required, profile, check_anchors=check_anchors, trend=trend
  )
  path = tier_dir / REPORT_JSON
  write_private(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")
  write_private(tier_dir / REPORT_MD, render_markdown(doc, profile))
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

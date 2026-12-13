"""Report writer: report.json (schema-checked), report.md, log_windows.tsv.

Everything written passes through ``redact`` first. Fail and warn findings
with a ``log_window`` get numbered ``logs/<n>-web.log`` /
``logs/<n>-proxy.log`` excerpt paths (filled by the host wrapper) and a
fallback paste block.

Attributes:
  SCHEMA_PATH (Path): ``report_schema.json`` path.
  PASTE_WIDTH (int): Maximum characters per paste-block line.
  LOG_TAIL_LINES (int): Lines kept by the paste-block ``tail``.
  REPORTS_MOUNT_NAME (str): Directory name the wrapper uses on the host
    (``test_runs/site_smoke``) for the Hand-to-Claude line.
  WINDOW_SEVERITIES (tuple[str, ...]): Severities that get log windows.
  DOC_ANCHOR (str): Doc section that explains site smoke findings; every
    finding row leads its tags with ``doc:<DOC_ANCHOR>`` (the deploy smoke
    digest prints it, as it does the pipeline parts' ``doc:`` tags).
  TOOLS_DOC_ANCHOR (str): The same for the ``tools`` part's findings.
  PART_REPORTS (dict[str, tuple[str, str]]): Per ``--part``: host report
    root (the wrapper's ``test_runs/<part>_smoke``) and doc anchor.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shlex
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from site_smoke.finding import SEVERITIES, Finding, HarnessError, iso_z
from site_smoke.redact import redact

if TYPE_CHECKING:
  from site_smoke.config import RunContext

SCHEMA_PATH = Path(__file__).resolve().parent / "report_schema.json"
PASTE_WIDTH = 68
LOG_TAIL_LINES = 200
REPORTS_MOUNT_NAME = "test_runs/site_smoke"
WINDOW_SEVERITIES = ("fail", "warn")
DOC_ANCHOR = "docs/how-to/operate/run-deployed-site-smoke.md#read-the-report"
TOOLS_DOC_ANCHOR = (
  "docs/how-to/operate/run-deployed-site-smoke.md#read-the-tools-part-report"
)
PART_REPORTS = {
  "site": (REPORTS_MOUNT_NAME, DOC_ANCHOR),
  "tools": ("test_runs/tools_smoke", TOOLS_DOC_ANCHOR),
}


def compute_exit(findings: Iterable[Finding], *, harness_error: bool) -> int:
  """Map findings to the process exit code.

  Args:
    findings (Iterable[Finding]): All findings of the run.
    harness_error (bool): A ``HarnessError`` stopped the run.

  Returns:
    int: 3 harness error, 2 any fail, 1 any warn or skipped, else 0
    (``info`` and ``n/a`` pass).

  Examples:
    >>> compute_exit([Finding("X", "n/a", "api", "edge")], harness_error=False)
    0
    >>> compute_exit(
    ...   [Finding("X", "skipped", "api", "edge")], harness_error=False
    ... )
    1
  """
  if harness_error:
    return 3
  severities = {f.severity for f in findings}
  if "fail" in severities:
    return 2
  if severities & {"warn", "skipped"}:
    return 1
  return 0


def prepare_report_dir(path: Path) -> Path:
  """Create the report directory (and ``logs/``) with mode 0700.

  An existing directory is tightened to 0700 as well, because the report
  holds other users' data.

  Args:
    path (Path): Report directory.

  Returns:
    Path: ``path``.

  Examples:
    >>> prepare_report_dir(Path("/tmp/r"))  # doctest: +SKIP
    PosixPath('/tmp/r')
  """
  for directory in (path, path / "logs"):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
  return path


def shell_lines(tokens: list[str], width: int = PASTE_WIDTH) -> list[str]:
  """Wrap shell tokens into backslash-continued lines of at most ``width``.

  Continuation lines are indented by two spaces; every line but the last
  ends with `` \\``.

  Args:
    tokens (list[str]): Already-quoted shell tokens.
    width (int): Maximum line length.

  Returns:
    list[str]: Lines of one command.

  Raises:
    ValueError: When a single token cannot fit on a line.

  Examples:
    >>> shell_lines(["echo", "a" * 30, "b" * 30], width=40)
    ['echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \\\\', '  bbbbbbbbbbbbbbbbbbbbbbbbbbbbbb']
  """
  lines: list[str] = []
  current = ""
  for token in tokens:
    indent = "  " if lines else ""
    if len(indent) + len(token) + 2 > width:
      raise ValueError(f"shell token too long for {width} columns")
    candidate = f"{current} {token}" if current else f"{indent}{token}"
    if len(candidate) + 2 > width and current:
      lines.append(f"{current} \\")
      current = f"  {token}"
    else:
      current = candidate
  lines.append(current)
  return lines


def paste_block(
  window: dict, request_id: str | None, containers: dict[str, str]
) -> str | None:
  """Build the fallback log paste block for one finding window.

  Args:
    window (dict): ``{"since": iso, "until": iso}``.
    request_id (str | None): Request id to grep for, when known.
    containers (dict[str, str]): Discovered ``web`` / ``proxy`` names.

  Returns:
    str | None: Newline-joined commands (no heredoc, lines within
    ``PASTE_WIDTH``), or None when a name is too long to wrap.

  Examples:
    >>> print(paste_block({"since": "2026-11-30T15:00:00Z",
    ...   "until": "2026-11-30T15:01:00Z"}, None, {"web": "w", "proxy": "p"}))
    podman logs --since 2026-11-30T15:00:00Z \\
      --until 2026-11-30T15:01:00Z w 2>&1 | tail -n 200
    podman logs --since 2026-11-30T15:00:00Z \\
      --until 2026-11-30T15:01:00Z p 2>&1 | tail -n 200
  """
  lines: list[str] = []
  for role in ("web", "proxy"):
    tokens = [
      "podman",
      "logs",
      "--since",
      shlex.quote(window["since"]),
      "--until",
      shlex.quote(window["until"]),
      shlex.quote(containers.get(role) or f"hpcperfstats_{role}_1"),
      "2>&1",
    ]
    if request_id:
      tokens += ["|", "grep", "-F", "--", shlex.quote(request_id)]
    tokens += ["|", "tail", "-n", str(LOG_TAIL_LINES)]
    try:
      lines.extend(shell_lines(tokens))
    except ValueError:
      return None
  return "\n".join(lines)


def _jsonable(value: Any) -> Any:
  """Convert a value into JSON-native types.

  Args:
    value (Any): Dataclass, mapping, sequence, set, datetime, date, Path,
      bytes or scalar.

  Returns:
    Any: JSON-native equivalent (sets sorted, datetimes ISO, unknown
    objects ``str``).

  Examples:
    >>> _jsonable({"s": {2, 1}, "p": Path("/x")})
    {'s': [1, 2], 'p': '/x'}
  """
  if dataclasses.is_dataclass(value) and not isinstance(value, type):
    return _jsonable(dataclasses.asdict(value))
  if isinstance(value, dict):
    return {str(k): _jsonable(v) for k, v in value.items()}
  if isinstance(value, (list, tuple)):
    return [_jsonable(v) for v in value]
  if isinstance(value, (set, frozenset)):
    return sorted((_jsonable(v) for v in value), key=repr)
  if isinstance(value, datetime):
    return iso_z(value)
  if isinstance(value, date):
    return value.isoformat()
  if isinstance(value, bytes):
    return value.decode("utf-8", "replace")
  if value is None or isinstance(value, (str, int, float, bool)):
    return value
  return str(value)


def _write_private(path: Path, text: str) -> None:
  """Write ``text`` to ``path`` with mode 0600.

  Args:
    path (Path): File to create or replace.
    text (str): Content.

  Returns:
    None

  Examples:
    >>> _write_private(Path("/tmp/r/report.md"), "x")  # doctest: +SKIP
  """
  fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
  with os.fdopen(fd, "w", encoding="utf-8") as handle:
    handle.write(text)
  os.chmod(path, 0o600)


def _key_prefix(ctx: RunContext) -> str | None:
  """Return the first 8 characters of the non-staff test key in use.

  Args:
    ctx (RunContext): Run context.

  Returns:
    str | None: Prefix that names the key in reports, or None.

  Examples:
    >>> _key_prefix(ctx)  # doctest: +SKIP
  """
  key = ctx.minted_key or ctx.secrets.test_key
  return key[:8] if key else None


def _deployed_commit(ctx: RunContext) -> str | None:
  """Return the deployed commit from the staff ``/api/session/`` build block.

  Args:
    ctx (RunContext): Run context (``session_identity`` per role).

  Returns:
    str | None: Commit, or None when no session carries a ``build``
    block or none was fetched.

  Examples:
    >>> _deployed_commit(ctx)  # doctest: +SKIP
  """
  for identity in (ctx.session_identity or {}).values():
    build = identity.get("build") if isinstance(identity, dict) else None
    if isinstance(build, dict) and build.get("commit"):
      return str(build["commit"])
  return None


def build_report(
  ctx: RunContext,
  *,
  incomplete: bool,
  started_at: datetime,
  harness_error: bool,
  part: str = "site",
) -> tuple[dict, list[str]]:
  """Assemble the redacted report document and the log-window TSV lines.

  Assigns ``log_excerpts`` on fail/warn findings that have a window.

  Args:
    ctx (RunContext): Run context.
    incomplete (bool): The run was interrupted.
    started_at (datetime): Run start (UTC).
    harness_error (bool): A harness error stopped the run.
    part (str): ``PART_REPORTS`` key: picks the host report root and the
      ``doc:`` anchor.

  Returns:
    tuple[dict, list[str]]: ``(report document, tsv lines)``.

  Examples:
    >>> build_report(
    ...   ctx, incomplete=False, started_at=now, harness_error=False
    ... )  # doctest: +SKIP
  """
  cfg = ctx.config
  reports_root, anchor = PART_REPORTS[part]
  secrets = ctx.all_secret_values()
  tsv: list[str] = []
  findings: list[dict] = []
  window_n = 0
  for finding in ctx.findings:
    block = None
    if finding.severity in WINDOW_SEVERITIES and finding.log_window:
      window_n += 1
      finding.log_excerpts = [
        f"logs/{window_n}-web.log",
        f"logs/{window_n}-proxy.log",
      ]
      tsv.append(
        "\t".join(
          [
            str(window_n),
            finding.log_window["since"],
            finding.log_window["until"],
            finding.request_id or "-",
            finding.id,
          ]
        )
      )
      block = paste_block(
        finding.log_window, finding.request_id, cfg.containers
      )
    entry = _jsonable(finding.to_dict())
    if not any(t.startswith("doc:") for t in entry["tags"]):
      entry["tags"] = [f"doc:{anchor}", *entry["tags"]]
    entry["paste_block"] = block
    findings.append(entry)
  by_severity = Counter(f.severity for f in ctx.findings)
  doc = {
    "schema_version": 1,
    "meta": {
      "base_url": cfg.base_url,
      "checkout_commit": cfg.checkout_commit,
      "deployed_commit": _deployed_commit(ctx),
      "seed": cfg.seed,
      "tier": cfg.tier,
      "profile": cfg.profile,
      "roles": sorted(ctx.clients),
      "side_effects": list(ctx.side_effects),
      "key_prefix": _key_prefix(ctx),
      "web_image": (cfg.web_image_id or "unknown")[:12],
      "image_match": cfg.image_match,
      "containers": dict(cfg.containers),
      "started_at": iso_z(started_at),
      "finished_at": iso_z(datetime.now(UTC)),
      "incomplete": incomplete,
      "requests_used": ctx.limiter.used,
      "max_requests": ctx.limiter.max_requests,
      "report_dir": f"{reports_root}/{cfg.report_dir.name}",
    },
    "summary": {
      "total": len(ctx.findings),
      "by_severity": {s: by_severity[s] for s in SEVERITIES if by_severity[s]},
      "by_layer": dict(sorted(Counter(f.layer for f in ctx.findings).items())),
      "exit_code": compute_exit(ctx.findings, harness_error=harness_error),
    },
    "findings": findings,
    "samples": _jsonable(ctx.samples),
    "timings": _jsonable(ctx.timings),
  }
  return redact(doc, secrets), redact(tsv, secrets)


def validate_report(doc: dict) -> list[str]:
  """Validate a report document against ``report_schema.json``.

  Args:
    doc (dict): Report document.

  Returns:
    list[str]: One message per schema error; empty when valid.

  Examples:
    >>> validate_report({})[:1]
    ["'schema_version' is a required property"]
  """
  import jsonschema

  schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
  validator = jsonschema.Draft202012Validator(schema)
  return [
    f"{'/'.join(str(p) for p in err.absolute_path)}: {err.message}".lstrip(": ")
    for err in sorted(validator.iter_errors(doc), key=lambda e: list(e.path))
  ]


def _md_value(value: Any) -> str:
  """Render a JSON value compactly for one markdown line.

  Args:
    value (Any): JSON-native value.

  Returns:
    str: Compact JSON, cut to 300 characters.

  Examples:
    >>> _md_value({"a": 1})
    '{"a": 1}'
  """
  text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
  return text if len(text) <= 300 else text[:297] + "..."


def render_markdown(doc: dict) -> str:
  """Render ``report.md`` from a redacted report document.

  Args:
    doc (dict): Redacted report document.

  Returns:
    str: Markdown with the summary, fail and warn findings grouped by
    layer, and the Hand-to-Claude line.

  Examples:
    >>> render_markdown(doc).startswith("# Site smoke report")  # doctest: +SKIP
    True
  """
  meta, summary = doc["meta"], doc["summary"]
  out = [f"# Site smoke report {meta['report_dir'].rsplit('/', 1)[-1]}", ""]
  if meta["incomplete"]:
    out += ["**INCOMPLETE**: the run was interrupted; results are partial.", ""]
  out += [
    f"- Base URL: {meta['base_url']}",
    f"- Tier / profile: {meta['tier']} / {meta['profile']}; seed "
    f"{meta['seed']}",
    f"- Checkout commit: {meta['checkout_commit']}; deployed commit: "
    f"{meta['deployed_commit'] or 'unknown'}",
    f"- Web image: {meta['web_image']} ({meta['image_match']})",
    f"- Containers: {_md_value(meta['containers'])}",
    f"- Requests: {meta['requests_used']} of {meta['max_requests']}",
    f"- Side effects: {', '.join(meta['side_effects']) or 'none'}",
    f"- Test key: {meta['key_prefix'] or 'none'}",
    "",
    "## Summary",
    "",
    f"Exit code **{summary['exit_code']}**; {summary['total']} findings.",
    "",
    "| Severity | Count |",
    "|---|---|",
  ]
  out += [f"| {sev} | {n} |" for sev, n in summary["by_severity"].items()]
  out.append("")
  for severity, title in (("fail", "Failures"), ("warn", "Warnings")):
    items = [f for f in doc["findings"] if f["severity"] == severity]
    if not items:
      continue
    out += [f"## {title} by layer", ""]
    for layer in sorted({f["layer"] for f in items}):
      out += [f"### {layer}", ""]
      for f in (i for i in items if i["layer"] == layer):
        out.append(f"- **{f['id']}**: {f['message']}")
        for key in (
          "url",
          "role",
          "http_status",
          "request_id",
          "fault_layer",
          "expected",
          "actual",
          "repro",
        ):
          if f[key] not in (None, "", [], {}):
            out.append(f"  - {key}: `{_md_value(f[key])}`")
        if f["tags"]:
          out.append(f"  - tags: {', '.join(f['tags'])}")
        if f["log_excerpts"]:
          out.append(f"  - logs: {', '.join(f['log_excerpts'])}")
        if f["paste_block"]:
          out += ["", "```bash", *f["paste_block"].splitlines(), "```", ""]
      out.append("")
  out += [
    "## Hand to Claude",
    "",
    f"Hand to Claude: Diagnose {meta['report_dir']}/report.json",
    "",
  ]
  return "\n".join(out)


def write_report(
  ctx: RunContext,
  *,
  incomplete: bool = False,
  harness_error: bool = False,
  started_at: datetime | None = None,
  part: str = "site",
) -> Path:
  """Write report.json, report.md and log_windows.tsv into the report dir.

  The files are written even when schema validation fails, so no evidence
  is lost; the failure is then raised.

  Args:
    ctx (RunContext): Run context.
    incomplete (bool): Mark the report partial (interrupted run).
    harness_error (bool): A harness error stopped the run (summary exit
      code 3).
    started_at (datetime | None): Run start; now when None.
    part (str): ``site`` or ``tools`` (``PART_REPORTS``).

  Returns:
    Path: Path of ``report.json``.

  Raises:
    HarnessError: ``HARNESS-REPORT-SCHEMA`` when the document does not
      match ``report_schema.json``.

  Examples:
    >>> write_report(ctx)  # doctest: +SKIP
    PosixPath('/srv/site_smoke_reports/20261130T150000Z/report.json')
  """
  report_dir = prepare_report_dir(ctx.config.report_dir)
  doc, tsv = build_report(
    ctx,
    incomplete=incomplete,
    started_at=started_at or datetime.now(UTC),
    harness_error=harness_error,
    part=part,
  )
  json_path = report_dir / "report.json"
  _write_private(json_path, json.dumps(doc, indent=2) + "\n")
  _write_private(report_dir / "report.md", render_markdown(doc))
  _write_private(
    report_dir / "log_windows.tsv", "".join(f"{line}\n" for line in tsv)
  )
  errors = validate_report(doc)
  if errors:
    raise HarnessError(
      "HARNESS-REPORT-SCHEMA", "; ".join(errors[:5]) + f" ({len(errors)} total)"
    )
  return json_path

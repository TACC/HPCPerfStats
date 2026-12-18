"""Per-tier daemon rates and their comparison with the previous deploy.

Each daemon tier analysis (``smoke_core.analyze``) stores ``rates`` in
``summary.json`` (``tier_rates``):

- ``per_h``: counter rates per hour. Every ``total_*`` / ``*_total`` value
  of ``summary.trend`` (census counters such as sync ``total_completed``,
  listend ``consumed_total`` and ``db_drop_total``, update_metrics
  ``done_total``) is diffed against the previous tier's trend while the
  process is the same, else against 0 at the main process start (T0, or
  after a restart), over the census timestamps. The window ``counts`` a
  daemon's ``rate_extra`` hook returns are divided by the log window.
- ``counts``: those raw window counts; ``gauges``: values at the capture
  end (backlogs, coverage) from the same hook.

The digest calls ``compare_section``: it picks the newest older deploy dir
beside this one that holds part summaries (the suite root lives in one
host's checkout, so it is the same host), prints one table per part with
each metric's previous and current value and change per tier, the site
part's ``Q1`` ingest freshness (minutes since the newest ``host_data``
sample), whether listend live DB ingest differs between the two deploys,
and when it is on now a ``Data dropped`` line. Each part in
``RATE_GRADES`` gets one finding: ``warn`` when a key rate falls by more
than ``RATE_SLOWDOWN_WARN_FRAC`` at the same tier, unless the backlog
beside it shows the daemon had less work (backlog 0 now, or below
``BACKLOG_SHRINK_FRAC`` of the previous one), or when a key duration grows
by more than that fraction; ``info`` otherwise; ``n/a`` without a previous
deploy or a tier both deploys measured. Backlog differences make raw rates
misleading, so a slowdown warns and never fails.

Stdlib only: the analyzer and the digest run in the pipeline image.

Attributes:
  RATES_KEY (str): ``summary.json`` key of the rates.
  RATE_MIN_WINDOW_S (float): Shortest counter window that gives a rate.
  RATE_SLOWDOWN_WARN_FRAC (float): Fractional fall of a key rate (or rise
    of a key duration) against the previous deploy that warns.
  BACKLOG_SHRINK_FRAC (float): A backlog now below this fraction of the
    previous deploy's makes a rate fall not comparable (less work).
  SUMMARY_JSON (str): Part summary file name in a ``<part>_t<N>`` dir.
  FRESHNESS_PART (str): Part whose report carries the freshness finding.
  FRESHNESS_ID (str): Finding id whose ``actual`` is the minutes since the
    newest ``host_data`` sample.
  FRESHNESS_METRIC (str): Row name of that value in the comparison.
  LIVE_INGEST_PART (str): Part whose ``boot.db_ingest`` says whether live
    DB ingest is on.
  RATE_GRADES (dict[str, RateGrade]): Graded parts.
  _TIERS (tuple[str, ...]): Tier names in order.
  _TREND_NOT_GAUGES (frozenset[str]): Numeric trend keys that are finding
    or restart counts, not gauges (``derive_rates``).
  _DEPLOY_RE (re.Pattern[str]): Deploy dir name.
  DOC_ANCHOR (str): Doc section that explains the comparison.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RATES_KEY = "rates"
RATE_MIN_WINDOW_S = 60.0
RATE_SLOWDOWN_WARN_FRAC = 0.25
BACKLOG_SHRINK_FRAC = 0.5
SUMMARY_JSON = "summary.json"
FRESHNESS_PART = "site"
FRESHNESS_ID = "Q1"
FRESHNESS_METRIC = "host_data_freshness_min"
LIVE_INGEST_PART = "listend"
DOC_ANCHOR = (
  "docs/how-to/operate/run-deployed-site-smoke.md"
  "#compare-rates-with-the-previous-deploy"
)
_TIERS = ("t0", "t1", "t2")
_TREND_NOT_GAUGES = frozenset({"fail", "warn", "restarts"})
_DEPLOY_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$")


@dataclass(frozen=True)
class RateGrade:
  """How one part's rates are graded against the previous deploy.

  Attributes:
    finding_id (str): Finding id (``SYNC-RATE-VS-PREVIOUS``).
    key_rates (tuple[tuple[str, bool], ...]): ``per_h`` or ``gauges``
      names with True when higher is better (a rate), False when lower is
      better (a duration).
    backlog (tuple[str, ...]): Key path of the backlog in ``summary.json``.
  """

  finding_id: str
  key_rates: tuple[tuple[str, bool], ...]
  backlog: tuple[str, ...]


RATE_GRADES: dict[str, RateGrade] = {
  "sync": RateGrade(
    "SYNC-RATE-VS-PREVIOUS",
    (("total_completed", True), ("file_elapsed_mean_s", False)),
    (RATES_KEY, "gauges", "ingest_queued"),
  ),
  "listend": RateGrade(
    "LISTEND-RATE-VS-PREVIOUS",
    (("consumed_total", True),),
    ("rabbitmq", "ready"),
  ),
  "metrics": RateGrade(
    "METRICS-RATE-VS-PREVIOUS",
    (("done_total", True),),
    (RATES_KEY, "gauges", "backfill_remaining"),
  ),
}


def _number(value: Any) -> float | None:
  """Return a JSON value as a float; None for text, bool or missing.

  Args:
    value (Any): Value.

  Returns:
    float | None: The number.

  Examples:
    >>> _number(3), _number("3"), _number(True)
    (3.0, None, None)
  """
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return None
  return float(value)


def is_counter(name: str) -> bool:
  """Return True for a process-lifetime counter name.

  Args:
    name (str): Trend key.

  Returns:
    bool: The name starts with ``total_`` or ends with ``_total``.

  Examples:
    >>> is_counter("total_completed"), is_counter("db_drop_total")
    (True, True)
    >>> is_counter("restarts")
    False
  """
  return name.startswith("total_") or name.endswith("_total")


def tier_rates(
  values: dict[str, Any],
  base_values: dict[str, Any] | None,
  counter_s: float | None,
  window_s: float,
  extra: dict[str, Any],
) -> dict[str, Any]:
  """Build the ``rates`` block of one tier's ``summary.json``.

  Args:
    values (dict[str, Any]): This tier's trend values (counters included).
    base_values (dict[str, Any] | None): Counters at the start of the
      counter window (the previous tier's trend), or None to count from 0
      (process start).
    counter_s (float | None): Seconds the counters span (newest census
      minus the baseline time); None when unknown.
    window_s (float): Seconds of the tier's log window.
    extra (dict[str, Any]): ``rate_extra`` hook result: ``counts`` (raw
      window counts) and ``gauges``.

  Returns:
    dict[str, Any]: ``counter_window_s``, ``window_s``, ``totals`` (the
    counters as read), ``per_h``, ``counts`` and ``gauges``. A counter
    that fell (reset) or a window shorter than ``RATE_MIN_WINDOW_S``
    gives no rate.

  Examples:
    >>> r = tier_rates({"total_x": 30}, {"total_x": 10}, 3600.0, 3600.0, {})
    >>> r["per_h"]
    {'total_x': 20.0}
    >>> tier_rates(
    ...   {"total_x": 5}, None, 1800.0, 1800.0, {"counts": {"files": 4}}
    ... )["per_h"]
    {'total_x': 10.0, 'files': 8.0}
  """
  totals = {
    k: _number(v)
    for k, v in values.items()
    if is_counter(k) and _number(v) is not None
  }
  per_h: dict[str, float] = {}
  if counter_s is not None and counter_s >= RATE_MIN_WINDOW_S:
    for name, now in totals.items():
      base = 0.0 if base_values is None else _number(base_values.get(name))
      if base is not None and now >= base:
        per_h[name] = round((now - base) * 3600.0 / counter_s, 3)
  counts = {
    k: v
    for k, v in (extra.get("counts") or {}).items()
    if _number(v) is not None
  }
  if window_s >= RATE_MIN_WINDOW_S:
    for name, value in counts.items():
      per_h[name] = round(value * 3600.0 / window_s, 3)
  return {
    "counter_window_s": None if counter_s is None else round(counter_s, 1),
    "window_s": round(window_s, 1),
    "totals": totals,
    "per_h": per_h,
    "counts": counts,
    "gauges": {
      k: v for k, v in (extra.get("gauges") or {}).items() if v is not None
    },
  }


def _read_json(path: Path) -> dict | None:
  """Read a JSON object file; None when missing, unreadable or not a dict.

  Args:
    path (Path): File.

  Returns:
    dict | None: The object.

  Examples:
    >>> _read_json(Path("/nonexistent")) is None
    True
  """
  try:
    doc = json.loads(path.read_text(encoding="utf-8"))
  except OSError, ValueError:
    return None
  return doc if isinstance(doc, dict) else None


def derive_rates(summary: dict, trend: dict, prev: dict | None) -> dict:
  """Rebuild a tier's counter rates from a summary written without them.

  A deploy analysed before ``rates`` existed still has the counters in its
  report trend and the census timestamps in ``summary.json``, so the same
  counter diff runs here (no window counts or gauges besides the trend's
  numbers that are not counters).

  Args:
    summary (dict): The tier's ``summary.json``.
    trend (dict): The tier's ``report.json`` ``summary.trend``.
    prev (dict | None): The previous tier's summary with its ``trend``
      under ``_trend`` (as ``load_parts`` stores it), or None.

  Returns:
    dict: ``tier_rates`` result plus ``derived: True``.

  Examples:
    >>> s = {"started_at": 0.0, "last_census": {"ts": 3600.0}}
    >>> derive_rates(s, {"total_x": 7}, None)["per_h"]
    {'total_x': 7.0}
  """
  now_t = _number(_dig(summary, ("last_census", "ts")))
  since = _number(_dig(prev, ("last_census", "ts")))
  base = (
    (prev or {}).get("_trend")
    if since and not summary.get("restarted")
    else None
  )
  if base is None:
    since = _number(summary.get("main_start_unix")) or _number(
      summary.get("started_at")
    )
  rates = tier_rates(
    trend,
    base,
    now_t - since if now_t is not None and since is not None else None,
    0.0,
    {
      "gauges": {
        k: v
        for k, v in trend.items()
        if not is_counter(k)
        and k not in _TREND_NOT_GAUGES
        and _number(v) is not None
      }
    },
  )
  return {**rates, "derived": True}


def load_parts(deploy_dir: Path) -> dict[str, dict[str, dict]]:
  """Read every ``<part>_t<N>/summary.json`` of a deploy dir.

  A summary without ``rates`` (analysed before they existed) gets them
  from ``derive_rates`` and its report trend.

  Args:
    deploy_dir (Path): Deploy dir.

  Returns:
    dict[str, dict[str, dict]]: Part -> tier -> summary (only readable
    ones).

  Examples:
    >>> load_parts(Path("/nonexistent"))
    {}
  """
  out: dict[str, dict[str, dict]] = {}
  if not deploy_dir.is_dir():
    return out
  for child in sorted(deploy_dir.iterdir()):
    part, _, tier = child.name.rpartition("_")
    if tier not in _TIERS or not part or child.is_symlink():
      continue
    summary = _read_json(child / SUMMARY_JSON)
    if summary is not None:
      report = _read_json(child / "report.json") or {}
      summary["_trend"] = _dig(report, ("summary", "trend")) or {}
      out.setdefault(part, {})[tier] = summary
  for tiers in out.values():
    prev = None
    for tier in _TIERS:
      summary = tiers.get(tier)
      if summary is None:
        continue
      if not summary.get(RATES_KEY):
        summary[RATES_KEY] = derive_rates(summary, summary["_trend"], prev)
      prev = summary
  return out


def freshness(deploy_dir: Path) -> dict[str, float]:
  """Return the freshness minutes per tier from the site reports.

  Args:
    deploy_dir (Path): Deploy dir.

  Returns:
    dict[str, float]: Tier -> ``FRESHNESS_ID`` ``actual`` (minutes since
    the newest ``host_data`` sample) where the report has a number.

  Examples:
    >>> freshness(Path("/nonexistent"))
    {}
  """
  out: dict[str, float] = {}
  for tier in _TIERS:
    report = _read_json(deploy_dir / f"{FRESHNESS_PART}_{tier}" / "report.json")
    for row in (report or {}).get("findings") or []:
      if not isinstance(row, dict) or row.get("id") != FRESHNESS_ID:
        continue
      value = _number(row.get("actual"))
      if value is not None:
        out[tier] = value
  return out


def previous_deploy(deploy_dir: Path) -> Path | None:
  """Return the newest older deploy dir beside this one with part summaries.

  Args:
    deploy_dir (Path): This deploy's dir.

  Returns:
    Path | None: The previous deploy dir, or None.

  Examples:
    >>> previous_deploy(Path("/nonexistent/20261201T000000Z-0123456789ab"))
  """
  root = deploy_dir.parent
  if not root.is_dir():
    return None
  older = sorted(
    (
      p
      for p in root.iterdir()
      if _DEPLOY_RE.match(p.name)
      and p.name < deploy_dir.name
      and p.is_dir()
      and not p.is_symlink()
    ),
    reverse=True,
  )
  return next((p for p in older if load_parts(p)), None)


def live_ingest(parts: dict[str, dict[str, dict]]) -> str:
  """Return listend's ``db_ingest`` boot token of a deploy.

  Args:
    parts (dict[str, dict[str, dict]]): ``load_parts`` result.

  Returns:
    str: ``on``, ``off`` or ``unknown``.

  Examples:
    >>> live_ingest({"listend": {"t0": {"boot": {"db_ingest": "on"}}}})
    'on'
  """
  for tier in _TIERS:
    summary = parts.get(LIVE_INGEST_PART, {}).get(tier) or {}
    value = (summary.get("boot") or {}).get("db_ingest")
    if value:
      return str(value)
  return "unknown"


def _dig(doc: Any, path: tuple[str, ...]) -> Any:
  """Follow a key path through nested dicts.

  Args:
    doc (Any): Root.
    path (tuple[str, ...]): Keys.

  Returns:
    Any: The value, or None when a step is missing.

  Examples:
    >>> _dig({"a": {"b": 2}}, ("a", "b")), _dig({}, ("a", "b"))
    (2, None)
  """
  for key in path:
    if not isinstance(doc, dict):
      return None
    doc = doc.get(key)
  return doc


def metric(summary: dict | None, name: str) -> float | None:
  """Return a tier's ``per_h`` rate or gauge by name.

  Args:
    summary (dict | None): Part summary of one tier.
    name (str): Rate or gauge name.

  Returns:
    float | None: The value.

  Examples:
    >>> metric({"rates": {"per_h": {"a": 2.0}, "gauges": {"b": 1}}}, "b")
    1.0
  """
  rates = (summary or {}).get(RATES_KEY) or {}
  for group in ("per_h", "gauges"):
    value = _number((rates.get(group) or {}).get(name))
    if value is not None:
      return value
  return None


def fmt(value: float | None) -> str:
  """Render a value without scientific notation.

  Args:
    value (float | None): Value.

  Returns:
    str: ``-`` for None, an integer from 1000 up, else one decimal.

  Examples:
    >>> fmt(None), fmt(12345.67), fmt(3.14159)
    ('-', '12346', '3.1')
  """
  if value is None:
    return "-"
  return f"{value:.0f}" if abs(value) >= 1000 else f"{value:.1f}"


def change(prev: float | None, now: float | None) -> float | None:
  """Return the fractional change from ``prev`` to ``now``.

  Args:
    prev (float | None): Previous value.
    now (float | None): Current value.

  Returns:
    float | None: ``(now - prev) / prev``; None when either is missing or
    ``prev`` is 0.

  Examples:
    >>> change(100.0, 60.0)
    -0.4
  """
  if prev is None or now is None or prev == 0:
    return None
  return (now - prev) / abs(prev)


def _cell(prev: float | None, now: float | None) -> str:
  """Render one ``previous -> now (change)`` table cell.

  Args:
    prev (float | None): Previous value.
    now (float | None): Current value.

  Returns:
    str: Cell text.

  Examples:
    >>> _cell(100.0, 60.0)
    '100.0 -> 60.0 (-40%)'
  """
  delta = change(prev, now)
  tail = "" if delta is None else f" ({delta * 100:+.0f}%)"
  return f"{fmt(prev)} -> {fmt(now)}{tail}"


def grade(
  spec: RateGrade, prev: dict[str, dict], now: dict[str, dict]
) -> tuple[str, list[str]]:
  """Grade one part's key rates against the previous deploy, per tier.

  Args:
    spec (RateGrade): The part's grade.
    prev (dict[str, dict]): Previous deploy's tier -> summary.
    now (dict[str, dict]): This deploy's tier -> summary.

  Returns:
    tuple[str, list[str]]: Severity (``warn``, ``info`` or ``n/a``) and one
    line per compared key rate.

  Examples:
    >>> g = RATE_GRADES["metrics"]
    >>> grade(g, {}, {})
    ('n/a', ['no key rate measured at the same tier in both deploys'])
  """
  lines: list[str] = []
  severity = "n/a"
  for tier in _TIERS:
    a, b = prev.get(tier), now.get(tier)
    if not (a and b):
      continue
    back_a = _number(_dig(a, spec.backlog))
    back_b = _number(_dig(b, spec.backlog))
    backlog = f"backlog {fmt(back_a)} -> {fmt(back_b)}"
    for name, higher in spec.key_rates:
      delta = change(metric(a, name), metric(b, name))
      if delta is None:
        continue
      severity = "info" if severity == "n/a" else severity
      text = f"{tier} {name}: {_cell(metric(a, name), metric(b, name))}"
      worse = -delta if higher else delta
      verdict = "ok"
      if worse > RATE_SLOWDOWN_WARN_FRAC:
        less_work = (
          higher
          and back_b is not None
          and (
            back_b == 0
            or (back_a is not None and back_b < back_a * BACKLOG_SHRINK_FRAC)
          )
        )
        verdict = "not comparable (less work)" if less_work else "SLOWER"
        if not less_work:
          severity = "warn"
      lines.append(f"{text}, {backlog}: {verdict}")
  if severity == "n/a":
    lines.append("no key rate measured at the same tier in both deploys")
  return severity, lines


def _table(part: str, prev: dict[str, dict], now: dict[str, dict]) -> list[str]:
  """Render one part's metrics: one row per metric, one column per tier.

  Args:
    part (str): Part name.
    prev (dict[str, dict]): Previous deploy's tier -> summary.
    now (dict[str, dict]): This deploy's tier -> summary.

  Returns:
    list[str]: Markdown table lines (empty when neither has rates).

  Examples:
    >>> _table("sync", {}, {})
    []
  """
  tiers = [t for t in _TIERS if t in prev or t in now]
  names: dict[str, str] = {}
  for summary in (*prev.values(), *now.values()):
    rates = summary.get(RATES_KEY) or {}
    names.update((k, f"{k}/h") for k in rates.get("per_h") or {})
    names.update((k, k) for k in rates.get("gauges") or {} if k not in names)
  rows = [
    f"| {label} | "
    + " | ".join(
      _cell(metric(prev.get(t), name), metric(now.get(t), name)) for t in tiers
    )
    + " |"
    for name, label in sorted(names.items())
    if any(
      metric(s.get(t), name) is not None for s in (prev, now) for t in tiers
    )
  ]
  if not rows:
    return []
  return [
    f"### {part}",
    "",
    "| metric | " + " | ".join(f"{t} prev -> now" for t in tiers) + " |",
    "| --- | " + " | ".join("---" for _ in tiers) + " |",
    *rows,
    "",
  ]


def dropped_line(now: dict[str, dict[str, dict]]) -> str:
  """Render the ``Data dropped`` line of a deploy with live DB ingest on.

  listend's newest ``db_drop_total`` (samples it shed instead of writing,
  left for sync_timedb to ingest from the files) and, over every tier's
  window, the sync ingest files that still wrote rows against those that
  ``db_skip=full_scan`` found complete in ``host_data``.

  Args:
    now (dict[str, dict[str, dict]]): ``load_parts`` of this deploy.

  Returns:
    str: One line.

  Examples:
    >>> dropped_line({})
    'Data dropped: listend db_drop_total -; sync ingest files 0'
  """
  listend = now.get(LIVE_INGEST_PART, {})
  drops = [
    _number(_dig(listend[t], (RATES_KEY, "totals", "db_drop_total")))
    for t in _TIERS
    if t in listend
  ]
  drop = next((d for d in reversed(drops) if d is not None), None)
  counts: dict[str, float] = {}
  for summary in now.get("sync", {}).values():
    for key, value in (_dig(summary, (RATES_KEY, "counts")) or {}).items():
      counts[key] = counts.get(key, 0) + value
  files = counts.get("ingest_files", 0)
  text = (
    f"Data dropped: listend db_drop_total {fmt(drop)};"
    f" sync ingest files {files:.0f}"
  )
  if not files:
    return text
  wrote = counts.get("ingest_files_wrote", 0)
  full = counts.get("db_skip_full_scan", 0)
  return (
    f"{text}, wrote rows {wrote:.0f} ({100 * wrote / files:.0f}%),"
    f" db_skip=full_scan {full:.0f} ({100 * full / files:.0f}%),"
    f" host_data rows written {counts.get('stats_rows', 0):.0f}"
  )


def compare_section(deploy_dir: Path) -> tuple[list[str], int]:
  """Render the comparison with the previous deploy and its exit.

  Args:
    deploy_dir (Path): This deploy's dir.

  Returns:
    tuple[list[str], int]: Section lines, and 1 when a part warns, else 0.

  Examples:
    >>> compare_section(Path("/nonexistent/x"))[0][0]
    '## Compared with previous deploy'
  """
  prev_dir = previous_deploy(deploy_dir)
  now = load_parts(deploy_dir)
  head = "## Compared with previous deploy"
  if prev_dir is None:
    lines = [head, "", "No older deploy with part summaries on this host."]
    lines += [
      f"- n/a {s.finding_id}: no previous deploy" for s in RATE_GRADES.values()
    ]
    return [*lines, f"- doc: {DOC_ANCHOR}", ""], 0
  prev = load_parts(prev_dir)
  live_a, live_b = live_ingest(prev), live_ingest(now)
  label = (
    f"live DB ingest {live_a} -> {live_b}"
    if live_a != live_b
    else f"live DB ingest {live_b} in both"
  )
  lines = [f"{head} {prev_dir.name}", "", f"- {label}"]
  if live_b == "on":
    lines.append(f"- {dropped_line(now)}")
  fresh_a, fresh_b = freshness(prev_dir), freshness(deploy_dir)
  if fresh_a or fresh_b:
    cells = "; ".join(
      f"{t} {_cell(fresh_a.get(t), fresh_b.get(t))}"
      for t in _TIERS
      if t in fresh_a or t in fresh_b
    )
    lines.append(
      f"- {FRESHNESS_METRIC} ({FRESHNESS_PART} {FRESHNESS_ID}): {cells}"
    )
  code = 0
  for part, spec in RATE_GRADES.items():
    severity, notes = grade(spec, prev.get(part, {}), now.get(part, {}))
    code = max(code, int(severity == "warn"))
    lines.append(f"- {severity} {spec.finding_id}: " + "; ".join(notes))
  lines += [f"- doc: {DOC_ANCHOR}", ""]
  for part in sorted(set(prev) | set(now)):
    lines += _table(part, prev.get(part, {}), now.get(part, {}))
  return lines, code

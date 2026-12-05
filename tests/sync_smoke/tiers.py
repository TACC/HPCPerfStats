"""Group C tier checks: pure functions of one tier's log, facts and baseline.

Every check takes a ``TierContext`` and returns at least one
``site_smoke.finding.Finding``. A check reads its Group E indicator when
the window has it and its documented fallback otherwise; missing input is
``skipped`` (exit 1, never a pass) or ``n/a`` with the reason. A pass is
severity ``info`` tagged ``pass``. Multi-item checks
(``SYNC-COORD-IDLE-<role>``, ``SYNC-STAGE-STUCK-<stage>``, ...) emit one
finding per bad item plus one aggregate finding whose ``covers`` lists the
components they evaluated; findings left without ``covers`` get the
registry's components for their id (``components.attach_covers``).

``CHECKS`` lists every check with the tiers that run it; ``select_checks``
picks a tier's checks and ``deploy_kind_tiers`` the tiers a deploy kind
schedules (``DEPLOY_KINDS``; interpreter-only and pool redeploys run fewer).

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  PASS_TAG (str): Tag that marks a passing ``info`` finding.
  ALL_TIERS (tuple[str, ...]): Every tier.
  T12 (tuple[str, ...]): T1 and T2.
  DEPLOY_KINDS (dict[str, tuple[str, ...]]): Deploy kind to tiers run.
  EVIDENCE_LINES (int): Log lines kept in a finding's ``body_excerpt``.
  SUPERVISOR_STOPWAITSECS (int): supervisord ``stopwaitsecs`` for
    sync_timedb (named in a ``drain_killed`` finding).
  PODMAN_STOP_TIMEOUT_S (int): Container stop timeout of a plain
    ``podman stop`` / ``restart``.
  PY314T_RE (re.Pattern[str]): Free-threaded 3.14 interpreter or ABI tag.
  DAY_RE (re.Pattern[str]): ``YYYY-MM-DD`` in a message.
  COORDINATORS (dict[str, str]): E7 ``coord_idle_s`` key to role component.
  ENTER_ONLY_STAGES (frozenset[str]): Stages that log no ``stage_exit``.
  PROGRESS_STAGE_COMPONENTS (dict[str, str]): ``progress stage=`` name to
    the component doing that work.
  QUEUE_COMPONENTS (dict[str, str]): Drain queue to component.
  ACTION_SOURCES (dict[str, str]): Signature id of an E6 source line to its
    ``ACTION_REQUIRED kind``.
  HANDLED_ELSEWHERE (frozenset[str]): Signature ids whose lines other
    checks grade (kept out of ``SYNC-COMPONENT-ERROR``).
  DEAD_END_BAD_RE (re.Pattern[str]): Dead-end snapshot ERROR / report mode.
  DISCOVER_SEEN_RE (re.Pattern[str]): A discover pass result line.
  WRITE_BEHIND_ERR_RE (re.Pattern[str]): E9 write-behind failure ERROR.
  REAPED_RE (re.Pattern[str]): ``reaped kind= count=`` line.
  SIG (dict[str, Signature]): ``signatures.SIGNATURES`` by id.
  CHECKS (tuple[CheckSpec, ...]): Every check in report order.
  CHECK_IDS (tuple[str, ...]): Every check id.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cached_property
from typing import Any

from site_smoke.finding import Finding, log_window_around

from sync_smoke import components as C
from sync_smoke.invariants import (
  INVARIANT_IDS,
  InvariantContext,
  check_invariants,
)
from sync_smoke.logparse import Record
from sync_smoke.signatures import SIGNATURES, Signature

PASS_TAG = "pass"
ALL_TIERS = ("t0", "t1", "t2")
T12 = ("t1", "t2")
DEPLOY_KINDS = {
  "full": ALL_TIERS,
  "interpreter": ("t0",),
  "pool": ("t0", "t1"),
}
EVIDENCE_LINES = 8
SUPERVISOR_STOPWAITSECS = 130
PODMAN_STOP_TIMEOUT_S = 10
PY314T_RE = re.compile(r"3\.?14t")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
COORDINATORS = {
  "ingest": "role:ingest-coordinator",
  "append": "role:append-coordinator",
  "day_close": "role:day-close-coordinator",
}
ENTER_ONLY_STAGES = frozenset({"complete_check", "disk_remaining_raw"})
PROGRESS_STAGE_COMPONENTS = {
  "zstd_decompress": "role:daily-tar-restore-renew",
  "zstd_compress": "role:archive-seal",
  "tar_append_copy": "role:archive-pool",
}
QUEUE_COMPONENTS = {
  "populate": "role:populate-pool",
  "sealed_map": "role:sealed-map-rebuild",
  "dead_letter": "subsystem:dead-letters",
}
ACTION_SOURCES = {
  "DEAD-LETTER-TERMINAL": "dead_letter_terminal",
  "REVERIFY-EXHAUSTED": "reverify_exhausted",
  "SEALED-INTEGRITY-FAILED": "operator_restore_needed",
  "LEGACY-GZ-KEPT": "legacy_gz_kept",
}
HANDLED_ELSEWHERE = frozenset(
  {
    "CODON-PARSE-FAILED",
    "ACTION-REQUIRED",
    *ACTION_SOURCES,
    *(s.id for s in SIGNATURES if s.kind == "forbidden"),
  }
)
DEAD_END_BAD_RE = re.compile(
  r"dead_end migration snapshot failed|migrations run in report mode"
)
DISCOVER_SEEN_RE = re.compile(r"\bdiscover seen=")
WRITE_BEHIND_ERR_RE = re.compile(r"write-behind write failed name=(\S+)")
REAPED_RE = re.compile(r"queue_orchestrator reaped kind=\S+ count=(\d+)")
SIG: dict[str, Signature] = {s.id: s for s in SIGNATURES}


@dataclass(frozen=True)
class CheckSpec:
  """One Group C check and the tiers that run it.

  Attributes:
    id (str): Check id (finding ids start with it).
    tiers (tuple[str, ...]): Tiers that run it.
    fn (Callable[[TierContext], list[Finding]]): The check.
  """

  id: str
  tiers: tuple[str, ...]
  fn: Callable[[TierContext], list[Finding]]


@dataclass
class TierContext:
  """Everything one tier's checks read.

  Attributes:
    tier (str): ``t0``, ``t1`` or ``t2``.
    records (list[Record]): Parsed sync_timedb lines of the window, in
      order (other daemons' lines removed).
    facts (dict | None): Facts document, or None when collection failed.
    started_at (float): Pipeline container StartedAt (unix).
    end (float): Log capture end (unix); "now" for idle measurements.
    deploy_kind (str): ``full``, ``interpreter`` or ``pool``.
    deploy_id (str): Deploy id.
    now_flag (bool): ``--now`` skipped the T0 start delay.
    web_build (str | None): Commit from the web ``build_identity.json``.
    prev_summary (dict | None): Previous tier ``summary.json``.
    prev_facts (dict | None): Previous tier facts.
    prev_capture_end (float | None): Previous tier log capture end.
    restarted (str | None): Why the pipeline restarted since the previous
      tier (the tier rebaselines), else None.
    log_first (float | None): First timestamp of the whole captured log.
  """

  tier: str
  records: list[Record]
  facts: dict | None
  started_at: float
  end: float
  deploy_kind: str = "full"
  deploy_id: str = ""
  now_flag: bool = False
  web_build: str | None = None
  prev_summary: dict | None = None
  prev_facts: dict | None = None
  prev_capture_end: float | None = None
  restarted: str | None = None
  log_first: float | None = None
  _cache: dict = field(default_factory=dict, repr=False)

  def of_kind(self, kind: str) -> list[Record]:
    """Return the window's records of one ``Record.kind``.

    Args:
      kind (str): Record kind (``census``, ``status``, ...).

    Returns:
      list[Record]: Matching records in log order.

    Examples:
      >>> ctx(records=[]).of_kind("census")  # doctest: +SKIP
      []
    """
    if kind not in self._cache:
      self._cache[kind] = [r for r in self.records if r.kind == kind]
    return self._cache[kind]

  def with_sig(self, sig_id: str) -> list[Record]:
    """Return the window's records that matched one signature.

    Args:
      sig_id (str): ``signatures`` id.

    Returns:
      list[Record]: Matching records in log order.

    Examples:
      >>> ctx(records=[]).with_sig("CENSUS")  # doctest: +SKIP
      []
    """
    key = f"sig:{sig_id}"
    if key not in self._cache:
      self._cache[key] = [r for r in self.records if sig_id in r.sig_ids]
    return self._cache[key]

  @property
  def census(self) -> list[Record]:
    """Return the window's census lines.

    Returns:
      list[Record]: Census records in order.

    Examples:
      >>> ctx(records=[]).census  # doctest: +SKIP
      []
    """
    return self.of_kind("census")

  @property
  def status(self) -> list[Record]:
    """Return the window's ``STATUS_INTERVAL_S`` status lines.

    Returns:
      list[Record]: Status records in order.

    Examples:
      >>> ctx(records=[]).status  # doctest: +SKIP
      []
    """
    return self.of_kind("status")

  @cached_property
  def boot_record(self) -> Record | None:
    """Return the newest E1 ``boot_ready`` line of the window.

    Returns:
      Record | None: The record, or None.

    Examples:
      >>> ctx(records=[]).boot_record is None  # doctest: +SKIP
      True
    """
    boots = self.of_kind("boot_ready")
    return boots[-1] if boots else None

  @cached_property
  def boot(self) -> dict[str, str]:
    """Return E1 tokens from this window, else from the previous tier.

    Returns:
      dict[str, str]: ``boot_ready`` tokens; empty when unknown.

    Examples:
      >>> ctx(records=[]).boot  # doctest: +SKIP
      {}
    """
    if self.boot_record is not None:
      return dict(self.boot_record.tokens)
    if self.prev_summary and not self.restarted:
      return dict(self.prev_summary.get("boot") or {})
    return {}

  @cached_property
  def indicators(self) -> dict[str, bool]:
    """Report which Group E indicators this window (or tier chain) shows.

    Returns:
      dict[str, bool]: ``E1``, ``E2``, ``E3``, ``E4``, ``E7`` presence.

    Examples:
      >>> ctx(records=[]).indicators["E3"]  # doctest: +SKIP
      False
    """
    return {
      "E1": bool(self.boot),
      "E2": bool(self.of_kind("thread_start")),
      "E3": any("uptime_s" in r.tokens for r in self.census),
      "E4": any("days_open" in r.tokens for r in self.status),
      "E7": any("coord_idle_s" in r.tokens for r in self.census),
    }

  @cached_property
  def group_e(self) -> bool:
    """Return True when the image emits Group E lines.

    Returns:
      bool: Any indicator here, or the previous tier saw them.

    Examples:
      >>> ctx(records=[]).group_e  # doctest: +SKIP
      False
    """
    prev = bool(self.prev_summary and self.prev_summary.get("group_e"))
    return any(self.indicators.values()) or prev

  @cached_property
  def window_start(self) -> float:
    """Return the unix time the window's log capture starts at.

    Returns:
      float: Previous tier capture end (T1/T2), else StartedAt.

    Examples:
      >>> ctx(records=[], started_at=5.0).window_start  # doctest: +SKIP
      5.0
    """
    if self.tier != "t0" and self.prev_capture_end is not None:
      return self.prev_capture_end
    return self.started_at

  @cached_property
  def window_gap_s(self) -> float | None:
    """Return how much log is missing at the window start, if any.

    Returns:
      float | None: Seconds between the window start and the first log
      line when above ``LOG_WINDOW_SLACK_S``, else None.

    Examples:
      >>> ctx(records=[], log_first=None).window_gap_s  # doctest: +SKIP
    """
    if self.log_first is None:
      return None
    gap = self.log_first - self.window_start
    return gap if gap > C.LOG_WINDOW_SLACK_S else None

  @cached_property
  def baseline_census(self) -> dict[str, str] | None:
    """Return the census tokens that in-memory counters diff against.

    Returns:
      dict[str, str] | None: The previous tier's newest census unless the
      pipeline restarted (then this window's first census, when the window
      has a later one to compare), or None.

    Examples:
      >>> ctx(records=[]).baseline_census is None  # doctest: +SKIP
      True
    """
    if self.prev_summary and not self.restarted:
      last = self.prev_summary.get("last_census")
      if last:
        return dict(last.get("tokens") or {})
    return dict(self.census[0].tokens) if len(self.census) >= 2 else None

  @cached_property
  def queues_changing(self) -> bool | None:
    """Return whether census queue counts changed over the window.

    Returns:
      bool | None: True when any job kind's ``I/Q`` differs between the
      first and newest census; None with fewer than two census lines.

    Examples:
      >>> ctx(records=[]).queues_changing is None  # doctest: +SKIP
      True
    """
    if len(self.census) < 2:
      return None
    first, last = self.census[0].tokens, self.census[-1].tokens
    return any(first.get(k) != last.get(k) for k in C.JOB_KINDS)

  def queues_changed_after(self, since: float) -> bool | None:
    """Return whether census queue counts changed after ``since``.

    Args:
      since (float): Epoch seconds, such as a snapshot's mtime.

    Returns:
      bool | None: True when two consecutive census lines newer than
      ``since`` differ in any job kind's ``I/Q``; None with fewer than two
      census lines in the window.

    Examples:
      >>> ctx(records=[]).queues_changed_after(0.0) is None  # doctest: +SKIP
      True
    """
    if len(self.census) < 2:
      return None
    after = [r.tokens for r in self.census if r.ts.timestamp() > since]
    return any(
      a.get(k) != b.get(k)
      for a, b in zip(after, after[1:], strict=False)
      for k in C.JOB_KINDS
    )

  @cached_property
  def busy_kinds(self) -> frozenset[str] | None:
    """Return the job kinds in the newest census ``busy=`` token.

    Returns:
      frozenset[str] | None: Kinds (empty when the token is absent), or
      None without a census line.

    Examples:
      >>> ctx(records=[]).busy_kinds is None  # doctest: +SKIP
      True
    """
    if not self.census:
      return None
    busy = self.census[-1].tokens.get("busy", "")
    return frozenset(k for k in busy.split(",") if k and k != "-")

  @cached_property
  def age_eligible_days(self) -> tuple[int | None, str]:
    """Return how many open days are old enough to close, and the source.

    Returns:
      tuple[int | None, str]: E4 ``days_age_eligible`` of the newest
      status, else the facts ``days_open`` days older than
      ``config.min_age_h``; ``(None, reason)`` when neither is known.

    Examples:
      >>> ctx(records=[], facts=None).age_eligible_days  # doctest: +SKIP
      (None, 'no E4 days_age_eligible and no facts daily_archive')
    """
    for r in reversed(self.status):
      n = num(r.tokens.get("days_age_eligible"))
      if n is not None:
        return int(n), "E4 days_age_eligible"
    daily = section(self.facts, "daily_archive")
    if daily is not None:
      min_age_h = num((self.facts or {}).get("config", {}).get("min_age_h"))
      min_age_h = C.SYNC_DAY_CLOSE_MIN_AGE_H if min_age_h is None else min_age_h
      days = [
        d
        for d in daily.get("days_open") or []
        if _day_age_h(d, self.end) >= min_age_h
      ]
      return len(days), "facts daily_archive days_open"
    return None, "no E4 days_age_eligible and no facts daily_archive"


def sync_records(records: Iterable[Record]) -> list[Record]:
  """Keep sync_timedb lines: its prefix, or a prefix-less module logger line.

  Other daemons in the pipeline container (``listend``, ``update_metrics``)
  log with their own prefix; traceback continuation lines name no module.

  Args:
    records (Iterable[Record]): Parsed log records.

  Returns:
    list[Record]: Records of ``[sync_timedb:...]`` lines and prefix-less
    lines that mention ``sync_timedb`` (``ERROR:hpcperfstats.dbload.lib.
    sync_timedb_codon_bridge:...``).

  Examples:
    >>> sync_records([])
    []
  """
  return [
    r
    for r in records
    if r.script == "sync_timedb"
    or (r.script is None and "sync_timedb" in r.message)
  ]


def num(value: Any) -> float | None:
  """Parse a token value as a number; None for ``-``, empty or junk.

  Args:
    value (Any): Token value.

  Returns:
    float | None: Parsed number.

  Examples:
    >>> (num("12"), num("-"), num(None))
    (12.0, None, None)
  """
  try:
    return float(value)
  except TypeError, ValueError:
    return None


def pair(value: str | None) -> tuple[int, int] | None:
  """Parse an ``<inflight>/<queued>`` token.

  Args:
    value (str | None): Token value such as ``3/0``.

  Returns:
    tuple[int, int] | None: ``(inflight, queued)``, or None.

  Examples:
    >>> pair("1711/323"), pair("x")
    ((1711, 323), None)
  """
  try:
    a, b = (value or "").split("/")[:2]
    return int(a), int(b)
  except ValueError:
    return None


def kv_list(value: str | None) -> dict[str, str]:
  """Parse ``a:1,b:2`` into ``{"a": "1", "b": "2"}``.

  Args:
    value (str | None): Token value.

  Returns:
    dict[str, str]: Parsed pairs (items without ``:`` are skipped).

  Examples:
    >>> kv_list("ingest:1,append:0")
    {'ingest': '1', 'append': '0'}
  """
  out: dict[str, str] = {}
  for item in (value or "").split(","):
    key, sep, val = item.partition(":")
    if sep:
      out[key] = val
  return out


def section(facts: dict | None, key: str) -> dict | None:
  """Return a usable facts section (not missing, not skipped).

  Args:
    facts (dict | None): Facts document.
    key (str): Section name.

  Returns:
    dict | None: The section, or None.

  Examples:
    >>> section({"x": {"skipped": "y"}}, "x") is None
    True
  """
  sec = (facts or {}).get(key)
  if not isinstance(sec, dict) or "skipped" in sec:
    return None
  return sec


def section_why(facts: dict | None, key: str) -> str:
  """Explain why a facts section is unusable.

  Args:
    facts (dict | None): Facts document.
    key (str): Section name.

  Returns:
    str: Human reason.

  Examples:
    >>> section_why(None, "processes")
    'no facts.json'
  """
  if facts is None:
    return "no facts.json"
  sec = facts.get(key)
  if isinstance(sec, dict) and "skipped" in sec:
    return f"facts {key} skipped: {sec['skipped']}"
  return f"facts {key} missing"


def _day_age_h(day: str, now: float) -> float:
  """Return hours since the end of a UTC day (``-1`` when unparsable).

  Args:
    day (str): ``YYYY-MM-DD``.
    now (float): Unix seconds.

  Returns:
    float: Hours since the day's end.

  Examples:
    >>> _day_age_h("1970-01-01", 86400.0 * 2)
    24.0
  """
  try:
    end = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)
  except ValueError:
    return -1.0
  return (now - (end + timedelta(days=1)).timestamp()) / 3600.0


def ts(r: Record) -> float:
  """Return a record's unix timestamp.

  Args:
    r (Record): Parsed record.

  Returns:
    float: Seconds since the epoch.

  Examples:
    >>> ts(rec)  # doctest: +SKIP
    1796000000.0
  """
  return r.ts.timestamp()


def finding(
  fid: str,
  severity: str,
  message: str,
  *,
  covers: Iterable[str] | None = None,
  layer: str = "data",
  why_live: str = "real-data",
  expected: Any = None,
  actual: Any = None,
  evidence: Iterable[Record] = (),
  tags: Iterable[str] = (),
  note: bool = False,
) -> Finding:
  """Build one validated check finding (``info`` means a pass).

  Args:
    fid (str): Finding id.
    severity (str): ``fail``, ``warn``, ``info``, ``skipped`` or ``n/a``.
    message (str): Human summary.
    covers (Iterable[str] | None): Components evaluated; the registry's
      components for ``fid`` when None.
    layer (str): ``data`` or ``deploy``.
    why_live (str): ``real-data`` or ``deploy-skew``.
    expected (Any): Expected state.
    actual (Any): Observed state.
    evidence (Iterable[Record]): Log records behind the finding; their raw
      lines (first ``EVIDENCE_LINES``) become ``body_excerpt`` and their
      time span the ``log_window``.
    tags (Iterable[str]): Extra tags; ``pass`` is added to ``info``.
    note (bool): An ``info`` finding that reports a fact, not a pass (no
      ``pass`` tag).

  Returns:
    Finding: Validated finding.

  Examples:
    >>> finding("SYNC-X", "info", "ok", covers=[]).tags
    ['pass']
  """
  ev = list(evidence)
  all_tags = list(tags)
  if severity == "info" and not note and PASS_TAG not in all_tags:
    all_tags.insert(0, PASS_TAG)
  f = Finding(
    fid,
    severity,
    layer,
    why_live,
    message=message,
    expected=expected,
    actual=actual,
    body_excerpt="\n".join(r.raw for r in ev[:EVIDENCE_LINES]) or None,
    log_window=(
      log_window_around(min(r.ts for r in ev), max(r.ts for r in ev))
      if ev
      else None
    ),
    tags=all_tags,
    covers=list(covers) if covers is not None else [],
  )
  f.validate()
  return f


def aggregate(
  cid: str,
  bad: Iterable[str],
  message: str,
  *,
  severity: str = "info",
  **kw: Any,
) -> Finding:
  """Build the aggregate finding of a multi-item check.

  Args:
    cid (str): Check id.
    bad (Iterable[str]): Components that got their own finding.
    message (str): Human summary.
    severity (str): Severity of the aggregate (``info`` pass by default).
    **kw (Any): Other ``finding`` options.

  Returns:
    Finding: Covers every component of ``cid`` except ``bad``.

  Examples:
    >>> aggregate("SYNC-COORD-IDLE", ["role:ingest-coordinator"], "ok").covers
    ['role:append-coordinator', 'role:day-close-coordinator']
  """
  skip = set(bad)
  covers = [c for c in C.components_for_check(cid) if c not in skip]
  return finding(cid, severity, message, covers=covers, **kw)


def too_few(
  ctx: TierContext,
  cid: str,
  need: int,
  interval: float,
  what: str,
  skipped: str,
) -> Finding:
  """Grade a window that holds fewer periodic lines than a check needs.

  A window shorter than ``need`` intervals of a line's cadence cannot hold
  ``need`` such lines (T0 captures about 15 min after StartedAt, so one
  ``status`` line is normal there): ``n/a``. A longer window that still
  lacks them is a real gap: ``skipped``.

  Args:
    ctx (TierContext): Tier inputs (window start and end).
    cid (str): Check id.
    need (int): Lines the check needs.
    interval (float): Cadence of those lines in seconds
      (``C.STATUS_INTERVAL_S`` or ``C.CENSUS_INTERVAL_S``).
    what (str): Line kind for the n/a reason (``status``, ``census``).
    skipped (str): Message of the ``skipped`` finding.

  Returns:
    Finding: ``n/a`` or ``skipped``.

  Examples:
    >>> too_few(ctx(records=[]), "X", 2, 600.0, "status", "")  # doctest: +SKIP
  """
  span = ctx.end - ctx.window_start
  if span >= need * interval:
    return finding(cid, "skipped", skipped)
  word = {1: "one", 2: "two"}.get(need, str(need))
  unit = "interval" if need == 1 else "intervals"
  return finding(
    cid, "n/a", f"window {span:.0f}s shorter than {word} {what} {unit}"
  )


def check_one_orchestrator(ctx: TierContext) -> list[Finding]:
  """``SYNC-T0-ONE-ORCHESTRATOR``: exactly one main per archive_dir.

  Source: facts process census (``mains``, flock holders); fallback E1
  ``flock=held``. A manual ``sync_timedb_archive`` CLI is reported as info.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail unless one main and at most one flock holder.

  Examples:
    >>> check_one_orchestrator(ctx(facts=None, records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-T0-ONE-ORCHESTRATOR"
  procs = section(ctx.facts, "processes")
  if procs is None:
    if ctx.boot.get("flock") == "held":
      return [
        finding(
          cid,
          "info",
          f"{section_why(ctx.facts, 'processes')}; boot_ready flock=held"
          " (fallback)",
          evidence=[ctx.boot_record] if ctx.boot_record else (),
        )
      ]
    return [finding(cid, "skipped", section_why(ctx.facts, "processes"))]
  mains = int(procs.get("mains") or 0)
  holders = list(procs.get("flock_holders") or [])
  rows = procs.get("sync_timedb") or []
  out: list[Finding] = []
  manual = [p["pid"] for p in rows if "sync_timedb_archive" in p["cmdline"]]
  if manual:
    out.append(
      finding(
        cid,
        "info",
        f"manual sealed archive CLI running pid={manual}",
        covers=["role:sealed-archive-pool"],
        note=True,
      )
    )
  if mains == 1 and len(holders) <= 1:
    out.append(finding(cid, "info", "one sync_timedb main holds the flock"))
  else:
    out.append(
      finding(
        cid,
        "fail",
        f"{mains} sync_timedb main processes, {len(holders)} flock"
        f" holders for {ctx.facts.get('archive_dir')}",
        expected="1 main, at most 1 flock holder",
        actual={"mains": mains, "flock_holders": holders},
      )
    )
  return out


def check_boot_ready(ctx: TierContext) -> list[Finding]:
  """``SYNC-T0-BOOT-READY``: the E1 line marks boot finished.

  Warn while boot is still logging; fail once no ``[sync_timedb`` line
  came for ``BOOT_IDLE_FAIL_S``. Fallback (image without Group E): the
  ``boot discover seen=`` line.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding.

  Examples:
    >>> check_boot_ready(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-T0-BOOT-READY"
  if ctx.boot_record is not None:
    return [
      finding(cid, "info", "boot_ready logged", evidence=[ctx.boot_record])
    ]
  if ctx.window_gap_s is not None:
    return [
      finding(
        cid,
        "skipped",
        f"log starts {ctx.window_gap_s:.0f}s after StartedAt; boot lines"
        " are not in the capture",
      )
    ]
  discover = ctx.with_sig("BOOT-DISCOVER")
  if not ctx.group_e and discover:
    return [
      finding(
        cid,
        "info",
        "image without boot_ready; boot discover seen= logged (fallback)",
        evidence=discover[:1],
      )
    ]
  last = ts(ctx.records[-1]) if ctx.records else ctx.started_at
  idle = ctx.end - last
  if idle >= C.BOOT_IDLE_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"no boot_ready and no [sync_timedb line for {idle:.0f}s",
        expected=f"boot_ready, or a line within {C.BOOT_IDLE_FAIL_S:g}s",
        actual={"idle_s": round(idle)},
        evidence=ctx.records[-1:],
      )
    ]
  return [
    finding(
      cid,
      "warn",
      f"no boot_ready yet; boot still logging (last line {idle:.0f}s ago)",
      evidence=ctx.records[-1:],
    )
  ]


def check_abi(ctx: TierContext) -> list[Finding]:
  """``SYNC-T0-ABI``: main runs the free-threaded 3.14t interpreter.

  Sources: facts main ``exe``; E1 ``abi=`` / ``gil=``; fallback the
  ``python_abi executable= Py_GIL_DISABLED=`` startup line.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail on a non-3.14t exe, ABI or an enabled GIL.

  Examples:
    >>> check_abi(ctx(records=[], facts=None))  # doctest: +SKIP
  """
  cid = "SYNC-T0-ABI"
  seen: dict[str, str] = {}
  procs = section(ctx.facts, "processes")
  for p in (procs or {}).get("sync_timedb") or []:
    if p.get("role") in ("main", "untitled") and p.get("exe"):
      seen["exe"] = p["exe"]
  evidence: list[Record] = []
  if ctx.boot.get("abi"):
    seen["abi"] = ctx.boot["abi"]
    seen["gil_enabled"] = ctx.boot.get("gil", "")
    evidence += [ctx.boot_record] if ctx.boot_record else []
  else:
    for r in ctx.with_sig("PYTHON-ABI")[-1:]:
      m = SIG["PYTHON-ABI"].pattern.search(r.message)
      seen["abi"] = m["exe"]
      seen["gil_enabled"] = "0" if m["gil_disabled"] == "1" else "1"
      evidence.append(r)
  if not seen:
    return [
      finding(
        cid,
        "skipped",
        "no boot_ready abi=, no python_abi line, and "
        + (
          "no sync_timedb main in the facts process census"
          if procs is not None
          else section_why(ctx.facts, "processes")
        ),
        layer="deploy",
        why_live="deploy-skew",
      )
    ]
  bad = [
    k for k in ("exe", "abi") if k in seen and not PY314T_RE.search(seen[k])
  ]
  if seen.get("gil_enabled") not in (None, "0"):
    bad.append("gil")
  return [
    finding(
      cid,
      "fail" if bad else "info",
      f"not free-threaded 3.14t: {', '.join(bad)}"
      if bad
      else "free-threaded 3.14t, GIL disabled",
      layer="deploy",
      why_live="deploy-skew",
      expected="python3.14t with the GIL disabled",
      actual=seen,
      evidence=evidence,
    )
  ]


def check_job_store(ctx: TierContext) -> list[Finding]:
  """``SYNC-T0-JOB-STORE``: the job store was loaded or its loss explained.

  Source: E1 ``job_store=present|reconstructed|absent``; fallback the facts
  job store section. An absent store needs a reconstruct explanation
  (``day_remainder rebuilt`` or a persistence reset).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding.

  Examples:
    >>> check_job_store(ctx(records=[], facts=None))  # doctest: +SKIP
  """
  cid = "SYNC-T0-JOB-STORE"
  state = ctx.boot.get("job_store")
  source = "boot_ready job_store="
  if state is None:
    js = section(ctx.facts, "job_store")
    if js is None:
      return [
        finding(
          cid,
          "skipped",
          f"no boot_ready job_store= and {section_why(ctx.facts, 'job_store')}",
        )
      ]
    state = "present" if js.get("present") else "absent"
    source = "facts job_store (fallback)"
  if state in ("present", "reconstructed"):
    return [finding(cid, "info", f"job store {state} ({source})")]
  why = ctx.with_sig("DAY-REMAINDER-REBUILT")
  if why or ctx.boot.get("persistence_reset") == "1":
    return [
      finding(
        cid,
        "info",
        f"job store absent, rebuilt by reconstruct ({source})",
        evidence=why[:1],
      )
    ]
  return [
    finding(
      cid,
      "fail",
      f"job store absent with no reconstruct explanation ({source})",
      expected="present, or absent with day_remainder rebuilt",
      actual=state,
    )
  ]


def check_roles(ctx: TierContext) -> list[Finding]:
  """``SYNC-T0-ROLES``: every ``REQUIRED_ROLES`` thread started.

  Source: E2 ``thread_start role=``; fallback the log prefix roles, which
  only show roles that logged, so a missing one is a warn there.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding covering the required roles.

  Examples:
    >>> check_roles(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-T0-ROLES"
  covers = [f"role:{r}" for r in C.REQUIRED_ROLES]
  starts = ctx.of_kind("thread_start")
  if ctx.window_gap_s is not None:
    return [
      finding(
        cid,
        "skipped",
        f"log starts {ctx.window_gap_s:.0f}s after StartedAt",
        covers=covers,
      )
    ]
  if starts:
    seen = {r.tokens.get("role") for r in starts}
    severity, source = "fail", "thread_start"
  else:
    seen = {
      (C.component_for_role(r.role) or "").removeprefix("role:")
      for r in ctx.records
    }
    severity, source = "warn", "log prefixes (fallback)"
  missing = [r for r in C.REQUIRED_ROLES if r not in seen]
  if missing:
    return [
      finding(
        cid,
        severity,
        f"required roles missing ({source}): {', '.join(missing)}",
        covers=covers,
        expected=list(C.REQUIRED_ROLES),
        actual=sorted(r for r in seen if r),
      )
    ]
  return [finding(cid, "info", f"all required roles ({source})", covers=covers)]


def check_completed_rising(ctx: TierContext) -> list[Finding]:
  """``SYNC-T0-COMPLETED-RISING``: ingest completes work at T0.

  Fails when ``total_completed`` is frozen across the last
  ``COMPLETED_WINDOW`` census lines while ingest work is queued.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding.

  Examples:
    >>> check_completed_rising(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-T0-COMPLETED-RISING"
  rows = [r for r in ctx.census if num(r.tokens.get("total_completed"))]
  if len(rows) < C.COMPLETED_WINDOW:
    why = f"{len(rows)} census lines with total_completed, need"
    return [
      too_few(
        ctx,
        cid,
        C.COMPLETED_WINDOW,
        C.CENSUS_INTERVAL_S,
        "census",
        f"{why} {C.COMPLETED_WINDOW}",
      )
    ]
  last = rows[-C.COMPLETED_WINDOW :]
  first_n = num(last[0].tokens["total_completed"])
  last_n = num(last[-1].tokens["total_completed"])
  work = any(sum(pair(r.tokens.get("ingest")) or (0, 0)) for r in last)
  if last_n > first_n:
    return [finding(cid, "info", f"total_completed {first_n:g} -> {last_n:g}")]
  if not work:
    return [finding(cid, "info", "total_completed flat with no ingest work")]
  return [
    finding(
      cid,
      "fail",
      f"total_completed frozen at {last_n:g} across"
      f" {C.COMPLETED_WINDOW} census lines with ingest work queued",
      evidence=[last[0], last[-1]],
    )
  ]


def check_deadend(ctx: TierContext) -> list[Finding]:
  """``SYNC-T0-DEADEND``: the dead-end migration snapshot verified.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn on the snapshot ERROR or report-mode lines.

  Examples:
    >>> check_deadend(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-T0-DEADEND"
  bad = [r for r in ctx.records if DEAD_END_BAD_RE.search(r.message)]
  if bad:
    return [
      finding(
        cid,
        "warn",
        "dead_end migration snapshot failed; migrations in report mode",
        evidence=bad,
      )
    ]
  ok = ctx.with_sig("DEAD-END-SNAPSHOT-VERIFIED")
  if ok:
    return [finding(cid, "info", "dead_end snapshot verified", evidence=ok)]
  return [
    finding(cid, "n/a", "no dead_end snapshot line (taken on an earlier boot)")
  ]


def check_previous_exit(ctx: TierContext) -> list[Finding]:
  """``SYNC-T0-PREVIOUS-EXIT``: how the previous process ended (E1/E5).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Graded by ``previous_exit`` and the exit code / reason.

  Examples:
    >>> check_previous_exit(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-T0-PREVIOUS-EXIT"
  kw: dict[str, Any] = {"layer": "deploy", "why_live": "deploy-skew"}
  prev = ctx.boot.get("previous_exit")
  if prev is None:
    if ctx.window_gap_s is not None:
      return [
        finding(cid, "skipped", "boot lines are not in the capture", **kw)
      ]
    return [
      finding(cid, "n/a", "no boot_ready previous_exit= (no E5 record)", **kw)
    ]
  code = ctx.boot.get("exit_code", "-")
  reason = ctx.boot.get("exit_reason", "-")
  drain = ctx.boot.get("drain_s", "-")
  actual = {"previous_exit": prev, "code": code, "reason": reason}
  kw.update(
    actual=actual, evidence=[ctx.boot_record] if ctx.boot_record else ()
  )
  if prev == "none":
    return [finding(cid, "n/a", "no last-exit record (first boot)", **kw)]
  if prev == "crashed":
    return [
      finding(cid, "fail", "previous process died without a shutdown", **kw)
    ]
  if prev == "drain_killed":
    return [
      finding(
        cid,
        "warn",
        "previous process was killed during its shutdown drain"
        f" (supervisord stopwaitsecs {SUPERVISOR_STOPWAITSECS}s; a plain"
        f" podman stop gives {PODMAN_STOP_TIMEOUT_S}s)",
        **kw,
      )
    ]
  grades = {
    ("143", "shutdown"): ("info", f"clean shutdown, drain {drain}s"),
    ("143", "boot_interrupted"): ("warn", "stopped during boot"),
    ("2", "db_unavailable"): ("warn", "exited 2: database unavailable"),
    ("1", "error"): ("fail", "exited 1 on an error"),
    ("0", "run_once"): ("n/a", "previous run was --run-once"),
  }
  severity, text = grades.get(
    (code, reason), ("warn", f"unexpected exit code={code} reason={reason}")
  )
  return [finding(cid, severity, text, **kw)]


def check_deploy_skew(ctx: TierContext) -> list[Finding]:
  """``SYNC-DEPLOY-SKEW``: pipeline and web run the same build.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn on a mismatch; n/a when either build is unknown.

  Examples:
    >>> check_deploy_skew(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-DEPLOY-SKEW"
  kw: dict[str, Any] = {"layer": "deploy", "why_live": "deploy-skew"}
  pipe = (ctx.boot.get("build") or "").lower()
  web = (ctx.web_build or "").lower()
  if pipe in ("", "-", "unknown") or not web:
    return [
      finding(
        cid,
        "n/a",
        f"build unknown (pipeline={pipe or '-'}, web={web or '-'})",
        **kw,
      )
    ]
  hexlike = re.fullmatch(r"[0-9a-f]{7,40}", pipe) and re.fullmatch(
    r"[0-9a-f]{7,40}", web
  )
  same = (
    (pipe.startswith(web) or web.startswith(pipe)) if hexlike else (pipe == web)
  )
  return [
    finding(
      cid,
      "info" if same else "warn",
      f"pipeline build {pipe} {'matches' if same else '!='} web build {web}",
      expected=web,
      actual=pipe,
      **kw,
    )
  ]


def _progress_sum(ctx: TierContext, key: str) -> int:
  """Sum one counter over the window's ``progress day=`` lines.

  Args:
    ctx (TierContext): Tier inputs.
    key (str): Counter token.

  Returns:
    int: Sum (0 when absent).

  Examples:
    >>> _progress_sum(ctx(records=[]), "complete")  # doctest: +SKIP
    0
  """
  return int(
    sum(num(r.tokens.get(key)) or 0 for r in ctx.of_kind("progress_day"))
  )


def _total_delta(ctx: TierContext, key: str) -> float | None:
  """Return a census counter's advance since the baseline census.

  Args:
    ctx (TierContext): Tier inputs.
    key (str): Census token (``total_completed``, ``total_day_complete``).

  Returns:
    float | None: Newest minus baseline, or None when either is missing.

  Examples:
    >>> _total_delta(ctx(records=[]), "total_completed")  # doctest: +SKIP
  """
  if not ctx.census or ctx.baseline_census is None:
    return None
  cur = num(ctx.census[-1].tokens.get(key))
  base = num(ctx.baseline_census.get(key))
  if cur is None or base is None:
    return None
  return cur - base


def check_dayclose_cadence(ctx: TierContext) -> list[Finding]:
  """``SYNC-T1-DAYCLOSE-CADENCE``: age-eligible days complete.

  Source: E3 ``total_day_complete`` advance; fallback the window's
  ``progress day= complete=``. Only ``yielded=`` / ``incomplete_raw=``
  activity warns; no day_close activity at all fails.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding.

  Examples:
    >>> check_dayclose_cadence(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-T1-DAYCLOSE-CADENCE"
  eligible, why = ctx.age_eligible_days
  if eligible == 0:
    return [finding(cid, "n/a", f"no age-eligible open days ({why})")]
  done = _total_delta(ctx, "total_day_complete")
  source = "E3 total_day_complete"
  if done is None:
    if ctx.window_gap_s is not None:
      return [
        finding(
          cid,
          "skipped",
          f"log window short by {ctx.window_gap_s:.0f}s and no E3 totals",
        )
      ]
    done = _progress_sum(ctx, "complete")
    source = "progress complete= (fallback)"
  activity = _progress_sum(ctx, "yielded") + _progress_sum(
    ctx, "incomplete_raw"
  )
  actual = {"completed": done, "cycled": activity, "age_eligible": eligible}
  if done > 0:
    return [
      finding(cid, "info", f"{done:g} days completed ({source})", actual=actual)
    ]
  if eligible is None:
    return [finding(cid, "skipped", f"no completions and {why}", actual=actual)]
  if activity:
    return [
      finding(
        cid,
        "warn",
        f"day_close cycles ({activity} yielded/incomplete) but no day"
        f" completed ({source})",
        actual=actual,
      )
    ]
  return [
    finding(
      cid,
      "fail",
      f"{eligible} age-eligible days and no day_close activity ({source})",
      actual=actual,
    )
  ]


def check_hot_band(ctx: TierContext) -> list[Finding]:
  """``SYNC-T1-HOT-BAND``: hot ingest fills toward its cap while queued.

  Args:
    ctx (TierContext): Tier inputs (status ``ingest_hot=``; E1 ``hot_cap``).

  Returns:
    list[Finding]: Warn when every status line shows hot work queued with
    inflight below the cap (0 when the cap is unknown).

  Examples:
    >>> check_hot_band(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-T1-HOT-BAND"
  rows = [
    (r, pair(r.tokens.get("ingest_hot")))
    for r in ctx.status
    if pair(r.tokens.get("ingest_hot"))
  ]
  if len(rows) < 2:
    why = f"{len(rows)} status lines, need 2"
    return [too_few(ctx, cid, 2, C.STATUS_INTERVAL_S, "status", why)]
  cap = num(ctx.boot.get("hot_cap"))
  limit = cap if cap is not None else 1
  starved = all(q > 0 and i < limit for _r, (i, q) in rows)
  if starved:
    return [
      finding(
        cid,
        "warn",
        f"hot ingest queued but inflight below {limit:g} in every status",
        evidence=[rows[0][0], rows[-1][0]],
      )
    ]
  return [finding(cid, "info", "hot band fills while queued")]


def _drain_values(
  ctx: TierContext, e_key: str, facts_key: str
) -> tuple[float | None, float | None, str]:
  """Return (current, previous, source) of an on-disk backlog counter.

  Disk state survives restarts, so the previous tier is used even after a
  rebaseline.

  Args:
    ctx (TierContext): Tier inputs.
    e_key (str): E4 status token.
    facts_key (str): ``daily_archive`` facts key.

  Returns:
    tuple[float | None, float | None, str]: Values and their source.

  Examples:
    >>> _drain_values(ctx(records=[]), "open_tar", "open_tar")  # doctest: +SKIP
  """
  cur = next(
    (num(r.tokens[e_key]) for r in reversed(ctx.status) if e_key in r.tokens),
    None,
  )
  if cur is not None:
    last = ((ctx.prev_summary or {}).get("last_status") or {}).get("tokens")
    return cur, num((last or {}).get(e_key)), f"E4 {e_key}"
  daily = section(ctx.facts, "daily_archive")
  if daily is None:
    return None, None, section_why(ctx.facts, "daily_archive")
  prev = section(ctx.prev_facts, "daily_archive")
  return (
    num(daily.get(facts_key)),
    num(prev.get(facts_key)) if prev else None,
    f"facts {facts_key} (fallback)",
  )


def check_archive_drain(ctx: TierContext) -> list[Finding]:
  """``SYNC-ARCHIVE-DRAIN``: open daily tars fall between tiers.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn when not falling; n/a when nothing is open.

  Examples:
    >>> check_archive_drain(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-ARCHIVE-DRAIN"
  cur, prev, source = _drain_values(ctx, "open_tar", "open_tar")
  if cur is None:
    return [finding(cid, "skipped", source)]
  if cur == 0:
    return [finding(cid, "n/a", f"no open daily tar ({source})")]
  if prev is None:
    return [finding(cid, "skipped", f"no previous tier value ({source})")]
  actual = {"previous": prev, "current": cur}
  if cur < prev:
    return [
      finding(cid, "info", f"open tars {prev:g} -> {cur:g}", actual=actual)
    ]
  return [
    finding(
      cid,
      "warn",
      f"open tars not falling: {prev:g} -> {cur:g} ({source})",
      actual=actual,
    )
  ]


def _window_hours(ctx: TierContext) -> float:
  """Return the window length in hours (at least one second).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    float: Hours from the window start to the capture end.

  Examples:
    >>> _window_hours(
    ...   ctx(records=[], started_at=0.0, end=7200.0)
    ... )  # doctest: +SKIP
    2.0
  """
  return max(ctx.end - ctx.window_start, 1.0) / 3600.0


def check_gate_drain(ctx: TierContext) -> list[Finding]:
  """``SYNC-GATE-DRAIN``: ``not_head_tail_ingested`` lines become rarer.

  Args:
    ctx (TierContext): Tier inputs (window rate vs the previous tier's).

  Returns:
    list[Finding]: Warn when the hourly rate does not fall.

  Examples:
    >>> check_gate_drain(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-GATE-DRAIN"
  rows = ctx.with_sig("NOT-HEAD-TAIL-INGESTED")
  rate = len(rows) / _window_hours(ctx)
  prev = num(((ctx.prev_summary or {}).get("counts") or {}).get("gate_rate"))
  if not rows and not prev:
    return [finding(cid, "n/a", "no not_head_tail_ingested lines")]
  if ctx.window_gap_s is not None:
    return [
      finding(cid, "skipped", f"log window short by {ctx.window_gap_s:.0f}s")
    ]
  if prev is None:
    return [finding(cid, "skipped", "no previous tier rate")]
  actual = {"previous_per_h": round(prev, 2), "current_per_h": round(rate, 2)}
  if rate < prev:
    return [finding(cid, "info", "gate skips falling", actual=actual)]
  return [
    finding(
      cid,
      "warn",
      f"not_head_tail_ingested not falling ({prev:.1f}/h -> {rate:.1f}/h)",
      actual=actual,
      evidence=rows[-3:],
    )
  ]


def check_t2_advance(ctx: TierContext) -> list[Finding]:
  """``SYNC-T2-ADVANCE``: counters advanced since T1; free space left.

  Args:
    ctx (TierContext): Tier inputs (E3 totals, fallback
      ``total_completed``; facts statvfs).

  Returns:
    list[Finding]: Fail when no counter advanced with work queued; warn
    on archive free space below ``FREE_SPACE_WARN_PCT``.

  Examples:
    >>> check_t2_advance(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-T2-ADVANCE"
  out: list[Finding] = []
  keys = ("total_completed", "total_day_complete", "total_tar_delete")
  deltas = {k: _total_delta(ctx, k) for k in keys}
  known = {k: v for k, v in deltas.items() if v is not None}
  work = bool(ctx.census) and any(
    sum(pair(ctx.census[-1].tokens.get(k)) or (0, 0)) for k in C.JOB_KINDS
  )
  if not known:
    out.append(finding(cid, "skipped", "no census totals to compare"))
  elif any(v > 0 for v in known.values()):
    out.append(finding(cid, "info", "counters advanced", actual=known))
  elif not work:
    out.append(
      finding(cid, "info", "no advance and no queued work", actual=known)
    )
  else:
    out.append(
      finding(
        cid,
        "fail",
        "no counter advanced since the previous tier with work queued",
        actual=known,
        evidence=ctx.census[-1:],
      )
    )
  space = (section(ctx.facts, "statvfs") or {}).get("archive_dir") or {}
  pct = num(space.get("avail_pct"))
  if pct is not None and pct < C.FREE_SPACE_WARN_PCT:
    out.append(
      finding(
        cid,
        "warn",
        f"archive free space {pct:.1f}% < {C.FREE_SPACE_WARN_PCT:g}%",
        covers=["subsystem:space-admission"],
        actual=space,
      )
    )
  return out


def check_operator_action(ctx: TierContext) -> list[Finding]:
  """``SYNC-OPERATOR-ACTION``: lines that need an operator (E6).

  Source: ``ACTION_REQUIRED kind=`` tags; fallback the untagged
  ``ACTION_SOURCES`` lines (terminal dead letter, reverify exhausted, integrity
  ``operator_restore_needed``, legacy gz kept).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One fail per action kind naming the days, else a pass.

  Examples:
    >>> check_operator_action(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-OPERATOR-ACTION"
  by_kind: dict[str, list[Record]] = defaultdict(list)
  for r in ctx.records:
    kind = r.tokens.get("action_required")
    if kind is None:
      for sid, action in ACTION_SOURCES.items():
        if sid in r.sig_ids:
          m = SIG[sid].pattern.search(r.message)
          gd = m.groupdict() if m else {}
          if sid != "SEALED-INTEGRITY-FAILED" or gd.get("action") == action:
            kind = action
          break
    if kind is not None:
      by_kind[kind].append(r)
  if not by_kind:
    return [finding(cid, "info", "no operator-action lines")]
  return [
    finding(
      cid,
      "fail",
      f"ACTION_REQUIRED {kind} x{len(rows)} days="
      + ",".join(sorted({d for r in rows for d in DAY_RE.findall(r.message)}))[
        :400
      ],
      actual={"kind": kind, "lines": len(rows)},
      evidence=rows,
    )
    for kind, rows in sorted(by_kind.items())
  ]


def check_census_alive(ctx: TierContext) -> list[Finding]:
  """``SYNC-CENSUS-ALIVE``: the 60 s census keeps printing.

  Source: census timestamps (gaps, and capture end minus the last), plus
  E3 ``census_gap_s``.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when a gap exceeds ``CENSUS_ALIVE_FAIL_S``.

  Examples:
    >>> check_census_alive(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-CENSUS-ALIVE"
  rows = ctx.census
  limit = C.CENSUS_ALIVE_FAIL_S
  if not rows:
    span = ctx.end - ctx.window_start
    if span < limit:
      return [finding(cid, "skipped", f"window {span:.0f}s, no census yet")]
    return [finding(cid, "fail", f"no census line in {span:.0f}s")]
  worst, where = ctx.end - ts(rows[-1]), [rows[-1]]
  for a, b in itertools.pairwise(rows):
    if ts(b) - ts(a) > worst:
      worst, where = ts(b) - ts(a), [a, b]
  for r in rows:
    gap = num(r.tokens.get("census_gap_s"))
    if gap is not None and gap > worst:
      worst, where = gap, [r]
  if worst > limit:
    return [
      finding(
        cid,
        "fail",
        f"census gap {worst:.0f}s > {limit:g}s",
        actual={"max_gap_s": round(worst)},
        evidence=where,
      )
    ]
  return [finding(cid, "info", f"max census gap {worst:.0f}s")]


def check_coord_idle(ctx: TierContext) -> list[Finding]:
  """``SYNC-COORD-IDLE-<role>``: coordinator loops keep iterating (E7).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail per coordinator above ``COORD_IDLE_FAIL_S`` in the
    newest census, warn when only earlier census lines exceed it.

  Examples:
    >>> check_coord_idle(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-COORD-IDLE"
  rows = [r for r in ctx.census if "coord_idle_s" in r.tokens]
  if not rows:
    return [aggregate(cid, (), "no E7 coord_idle_s", severity="n/a")]
  out: list[Finding] = []
  for key, comp in COORDINATORS.items():
    values = [
      (r, num(kv_list(r.tokens["coord_idle_s"]).get(key))) for r in rows
    ]
    latest = values[-1][1]
    over = [r for r, v in values if v is not None and v > C.COORD_IDLE_FAIL_S]
    fid = f"{cid}-{C.normalize_id(comp.removeprefix('role:'))}"
    if latest is not None and latest > C.COORD_IDLE_FAIL_S:
      out.append(
        finding(
          fid,
          "fail",
          f"{key} coordinator idle {latest:g}s",
          covers=[comp],
          evidence=[values[-1][0]],
        )
      )
    elif over:
      out.append(
        finding(
          fid,
          "warn",
          f"{key} coordinator was idle above {C.COORD_IDLE_FAIL_S:g}s",
          covers=[comp],
          evidence=over[-1:],
        )
      )
  bad = [c for f in out for c in f.covers]
  return [*out, aggregate(cid, bad, "coordinators iterating")]


def _parse_dc_stage(value: str) -> tuple[str, str, float, float] | None:
  """Parse E7 ``dc_stage=<day>:<stage>:<age_s>:<idle_s>``.

  Args:
    value (str): Token value (``-`` when no stage runs).

  Returns:
    tuple[str, str, float, float] | None: Day, stage, age, idle.

  Examples:
    >>> _parse_dc_stage("2026-11-01:seal:620:3")
    ('2026-11-01', 'seal', 620.0, 3.0)
  """
  parts = value.split(":")
  if len(parts) != 4:
    return None
  age, idle = num(parts[2]), num(parts[3])
  if age is None or idle is None:
    return None
  return parts[0], parts[1], age, idle


def check_stage_stuck(ctx: TierContext) -> list[Finding]:
  """``SYNC-STAGE-STUCK-<stage>``: the oldest running stage makes progress.

  Source: E7 ``dc_stage`` (fail idle above ``STAGE_IDLE_FAIL_S``, warn
  age above ``STAGE_AGE_WARN_S``); fallback ``stage_enter`` with no
  ``stage_exit`` or later enter for that day (age warn only; stages that
  log no exit are skipped).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Per stuck stage, plus an aggregate.

  Examples:
    >>> check_stage_stuck(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STAGE-STUCK"
  rows = [r for r in ctx.census if "dc_stage" in r.tokens]
  out: list[Finding] = []
  if rows:
    parsed = _parse_dc_stage(rows[-1].tokens["dc_stage"])
    source = "E7 dc_stage"
    if parsed is not None:
      day, stage, age, idle = parsed
      fid = f"{cid}-{C.normalize_id(stage)}"
      kw = {"covers": [f"stage:{stage}"], "evidence": rows[-1:]}
      if idle > C.STAGE_IDLE_FAIL_S:
        out.append(
          finding(fid, "fail", f"{stage} day={day} idle {idle:g}s", **kw)
        )
      elif age > C.STAGE_AGE_WARN_S:
        out.append(
          finding(fid, "warn", f"{stage} day={day} running {age:g}s", **kw)
        )
  else:
    source = "stage_enter/stage_exit (fallback, no heartbeat)"
    open_stage: dict[str, Record] = {}
    for r in ctx.records:
      day = r.tokens.get("day")
      if r.kind == "stage_enter" and day:
        open_stage[day] = r
      elif r.kind == "stage_exit" and day:
        open_stage.pop(day, None)
    for day, r in sorted(open_stage.items()):
      stage = r.tokens.get("stage", "")
      age = ctx.end - ts(r)
      if stage not in ENTER_ONLY_STAGES and age > C.STAGE_AGE_WARN_S:
        out.append(
          finding(
            f"{cid}-{C.normalize_id(stage)}",
            "warn",
            f"{stage} day={day} entered {age:.0f}s ago with no exit",
            covers=[f"stage:{stage}"],
            evidence=[r],
          )
        )
  bad = [c for f in out for c in f.covers]
  return [*out, aggregate(cid, bad, f"no stuck day_close stage ({source})")]


def _e7_queue(tokens: dict[str, str] | None, q: str) -> float | None:
  """Read one E7 queue depth from census tokens.

  Args:
    tokens (dict[str, str] | None): Census tokens.
    q (str): ``populate``, ``sealed_map`` or ``dead_letter``.

  Returns:
    float | None: Pending populate jobs, sealed map queue, or live dead
    letters.

  Examples:
    >>> _e7_queue({"populate_q": "1/2"}, "populate")
    1.0
  """
  if not tokens:
    return None
  if q == "populate":
    return num((tokens.get("populate_q") or "").split("/")[0])
  if q == "sealed_map":
    return num(tokens.get("sealed_map_q"))
  return num((tokens.get("dead_letter") or "").split("/")[0])


def check_queue_not_draining(ctx: TierContext) -> list[Finding]:
  """``SYNC-QUEUE-NOT-DRAINING-<queue>``: work queues fall between tiers.

  Source: E7 ``populate_q`` pending, ``sealed_map_q`` and ``dead_letter``
  live, newest census vs the baseline census; fallback for dead letters the
  facts ``dead_letters.live`` vs the previous tier's facts.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn per queue that did not fall while work exists.

  Examples:
    >>> check_queue_not_draining(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-QUEUE-NOT-DRAINING"
  out: list[Finding] = []
  newest = ctx.census[-1].tokens if ctx.census else None
  for q, comp in QUEUE_COMPONENTS.items():
    fid = f"{cid}-{C.normalize_id(q)}"
    cur = _e7_queue(newest, q)
    prev = _e7_queue(ctx.baseline_census, q)
    source = "E7 census"
    if cur is None and q == "dead_letter":
      now_dl = section(ctx.facts, "dead_letters")
      prev_dl = (
        None if ctx.restarted else section(ctx.prev_facts, "dead_letters")
      )
      cur = num((now_dl or {}).get("live"))
      prev = num((prev_dl or {}).get("live"))
      source = "facts dead_letters (fallback)"
    if cur is None:
      out.append(finding(fid, "n/a", f"no E7 {q} depth", covers=[comp]))
    elif cur == 0:
      out.append(finding(fid, "info", f"{q} queue empty", covers=[comp]))
    elif prev is None:
      out.append(
        finding(fid, "skipped", f"no baseline {q} depth", covers=[comp])
      )
    elif cur < prev:
      out.append(
        finding(fid, "info", f"{q} {prev:g} -> {cur:g}", covers=[comp])
      )
    else:
      out.append(
        finding(
          fid,
          "warn",
          f"{q} not draining: {prev:g} -> {cur:g} ({source})",
          covers=[comp],
          actual={"baseline": prev, "current": cur},
        )
      )
  return out


def _persist_component(name: str) -> str:
  """Map an E7 ``persist=`` writer name to its component.

  Args:
    name (str): Writer name (``job-store-persist``, ``job_store``,
      ``sidecar-persist-<kind>``, ``file_complete_mark``).

  Returns:
    str: Role component, else ``subsystem:write-behind``.

  Examples:
    >>> _persist_component("file_complete_mark")
    'role:sidecar-persist-file_complete_ingest_mark'
  """
  if f"role:{name}" in C.COMPONENTS:
    return f"role:{name}"
  flat = name.replace("-", "_")
  for hint, role in (
    ("job_store", "job-store-persist"),
    ("file_complete", "sidecar-persist-file_complete_ingest_mark"),
    ("zero_host", "sidecar-persist-zero_host_ingest_mark"),
  ):
    if hint in flat:
      return f"role:{role}"
  return "subsystem:write-behind"


def check_persist(ctx: TierContext) -> list[Finding]:
  """``SYNC-PERSIST-<name>``: write-behind writers keep succeeding.

  Source: E7 ``persist=<name>:<age_s>[:err]``, where ``age_s`` is how
  long a write has been owed (fail on ``:err``, warn on age above
  ``PERSIST_STALL_S`` while queues change) and the E9
  ``write-behind write failed name=`` ERROR (fail).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Per failing writer, plus an aggregate.

  Examples:
    >>> check_persist(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-PERSIST"
  bad: dict[str, Finding] = {}
  errors = [
    (r, m[1])
    for r in ctx.records
    if (m := WRITE_BEHIND_ERR_RE.search(r.message))
  ]
  for name in dict.fromkeys(n for _r, n in errors):
    rows = [r for r, n in errors if n == name]
    bad[name] = finding(
      f"{cid}-{C.normalize_id(name)}",
      "fail",
      f"write-behind {name} failed x{len(rows)}",
      covers=[_persist_component(name), "subsystem:write-behind"],
      evidence=rows,
    )
  rows = [r for r in ctx.census if "persist" in r.tokens]
  if rows:
    for item in rows[-1].tokens["persist"].split(","):
      parts = item.split(":")
      if len(parts) < 2 or parts[0] in bad:
        continue
      name, age = parts[0], num(parts[1])
      kw = {
        "covers": [_persist_component(name), "subsystem:write-behind"],
        "evidence": rows[-1:],
      }
      fid = f"{cid}-{C.normalize_id(name)}"
      if len(parts) > 2:
        bad[name] = finding(fid, "fail", f"{name} last write failed", **kw)
      elif age is not None and age > C.PERSIST_STALL_S and ctx.queues_changing:
        bad[name] = finding(
          fid, "warn", f"{name} write owed for {age:g}s", **kw
        )
  covered = {c for f in bad.values() for c in f.covers}
  if not rows and not bad:
    return [aggregate(cid, (), "no E7 persist= token", severity="n/a")]
  return [*bad.values(), aggregate(cid, covered, "write-behind writers ok")]


def check_integrity(ctx: TierContext) -> list[Finding]:
  """``SYNC-INTEGRITY``: sealed archives verified, none needs a restore.

  Sources: facts integrity sidecar census; E7 ``integrity=<ok>/<failed>/
  <unchecked>/<oldest_age_s>`` for the unchecked count and oldest check
  age when the facts have none.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail per ``operator_restore_needed`` day list, info on
    ``reseal_from_tar``, warn on old unchecked sealed days, else a pass.

  Examples:
    >>> check_integrity(ctx(records=[], facts=None))  # doctest: +SKIP
  """
  cid = "SYNC-INTEGRITY"
  sec = section(ctx.facts, "integrity")
  e7 = next(
    (
      r.tokens["integrity"]
      for r in reversed(ctx.census)
      if "integrity" in r.tokens
    ),
    None,
  )
  if sec is None and e7 is None:
    return [
      finding(
        cid,
        "skipped",
        f"no E7 integrity and {section_why(ctx.facts, 'integrity')}",
      )
    ]
  out: list[Finding] = []
  unchecked = oldest_age = None
  if sec is not None:
    if sec.get("operator_restore_needed"):
      out.append(
        finding(
          cid,
          "fail",
          "operator_restore_needed: "
          + ", ".join(sec["operator_restore_needed"]),
          actual=sec["operator_restore_needed"],
        )
      )
    if sec.get("reseal_from_tar"):
      out.append(
        finding(
          cid,
          "info",
          "reseal_from_tar: " + ", ".join(sec["reseal_from_tar"]),
          tags=["reseal"],
          note=True,
        )
      )
    unchecked = num(sec.get("unchecked_sealed"))
    oldest = num(sec.get("oldest_checked_at"))
    collected = num((ctx.facts or {}).get("collected_at"))
    if oldest is not None and collected is not None:
      oldest_age = collected - oldest
  if e7 is not None:
    parts = e7.split("/")
    if unchecked is None and len(parts) == 4:
      unchecked = num(parts[2])
    if oldest_age is None and len(parts) == 4:
      oldest_age = num(parts[3])
  if unchecked and (
    oldest_age is None or oldest_age > C.INTEGRITY_OLDEST_CHECK_WARN_S
  ):
    out.append(
      finding(
        cid,
        "warn",
        f"{unchecked:g} sealed days unchecked, oldest check"
        f" {'never' if oldest_age is None else f'{oldest_age:.0f}s ago'}",
      )
    )
  if not any(f.severity in ("fail", "warn") for f in out):
    out.append(finding(cid, "info", "integrity sweep current"))
  return out


def check_codon(ctx: TierContext) -> list[Finding]:
  """``SYNC-CODON``: Codon parse failures and worker respawns.

  Args:
    ctx (TierContext): Tier inputs (``codon parse_file failed`` lines, E7
      ``codon_respawn_n`` advance).

  Returns:
    list[Finding]: Warn with the count and first lines (``KNOWN_ISSUES``
    may downgrade it), else a pass.

  Examples:
    >>> check_codon(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-CODON"
  rows = ctx.with_sig("CODON-PARSE-FAILED")
  respawn = _total_delta(ctx, "codon_respawn_n")
  if not rows and not respawn:
    return [finding(cid, "info", "no codon parse failures or respawns")]
  return [
    finding(
      cid,
      "warn",
      f"codon parse_file failed x{len(rows)}, respawns +{respawn or 0:g}",
      actual={"failed": len(rows), "respawn_delta": respawn},
      evidence=rows,
    )
  ]


def _record_component(r: Record) -> str | None:
  """Attribute an ERROR/WARN line to one registry component.

  Order: its ``stage=`` token, a subsystem ``log_patterns`` match, its log
  prefix role, ``role:main`` for a prefix-less sync_timedb module line.

  Args:
    r (Record): Parsed record.

  Returns:
    str | None: Component name, or None for an unregistered role.

  Examples:
    >>> _record_component(rec)  # doctest: +SKIP
    'role:day-close'
  """
  stage = r.tokens.get("stage")
  if stage and f"stage:{stage}" in C.COMPONENTS:
    return f"stage:{stage}"
  for comp in C.REGISTRY:
    if comp.kind == "subsystem" and comp.matches_line(r.message):
      return comp.name
  if r.role is None:
    return "role:main"
  return C.component_for_role(r.role)


def check_component_errors(ctx: TierContext) -> list[Finding]:
  """``SYNC-COMPONENT-ERROR-<component>``: ERROR/WARN lines per component.

  Lines other checks grade (codon, operator action, forbidden) are left
  out. Warn per component; fail when a line matches the component's
  ``fail_patterns``; an unregistered role warns as ``UNREGISTERED``.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Per component with lines, plus an aggregate.

  Examples:
    >>> check_component_errors(ctx(records=[]))  # doctest: +SKIP
  """
  cid = C.ERR
  hits: dict[str, list[Record]] = defaultdict(list)
  fails: dict[str, list[Record]] = defaultdict(list)
  for r in ctx.records:
    flagged = r.level in ("error", "warn") or r.kind in ("error", "warn")
    if HANDLED_ELSEWHERE.intersection(r.sig_ids) or not (
      flagged or C.ANY_FAIL_RE.search(r.message)
    ):
      continue
    comp = _record_component(r)
    registered = C.COMPONENTS.get(comp or "")
    if registered is not None and registered.is_fail_line(r.message):
      fails[comp].append(r)
    elif flagged:
      hits[comp or "unregistered"].append(r)
  out: list[Finding] = []
  for comp in sorted(set(hits) | set(fails)):
    rows = fails.get(comp) or hits[comp]
    severity = "fail" if comp in fails else "warn"
    suffix = (
      C.COMPONENTS[comp].finding_suffix
      if comp in C.COMPONENTS
      else "UNREGISTERED"
    )
    out.append(
      finding(
        f"{cid}-{suffix}",
        severity,
        f"{comp}: {len(fails.get(comp, ()))} fail-grade and"
        f" {len(hits.get(comp, ()))} ERROR/WARN lines",
        covers=[comp] if comp in C.COMPONENTS else [],
        evidence=rows,
      )
    )
  bad = [c for f in out for c in f.covers]
  return [*out, aggregate(cid, bad, "components without ERROR/WARN lines")]


def _runs(rows: list[Record], key: Callable[[Record], Any]) -> list[Record]:
  """Return the trailing run of rows whose ``key`` equals the last row's.

  Args:
    rows (list[Record]): Records in order.
    key (Callable[[Record], Any]): Value that must stay equal.

  Returns:
    list[Record]: The trailing run (empty for no rows).

  Examples:
    >>> _runs([], lambda r: 1)
    []
  """
  if not rows:
    return []
  last = key(rows[-1])
  run: list[Record] = []
  for r in reversed(rows):
    if key(r) != last:
      break
    run.append(r)
  return run[::-1]


def _completed_frozen(ctx: TierContext, start: float, stop: float) -> bool:
  """Return True when ``total_completed`` did not rise in ``[start, stop]``.

  The newest census at or before ``start`` opens the span, so a span
  shorter than the census interval still has two values.

  Args:
    ctx (TierContext): Tier inputs.
    start (float): Unix start.
    stop (float): Unix end.

  Returns:
    bool: True with at least two census values in the span, all equal.

  Examples:
    >>> _completed_frozen(ctx(records=[]), 0.0, 1.0)  # doctest: +SKIP
    False
  """
  rows = [r for r in ctx.census if r.tokens.get("total_completed")]
  before = [r for r in rows if ts(r) <= start][-1:]
  vals = [
    num(r.tokens["total_completed"])
    for r in before + [r for r in rows if start < ts(r) <= stop]
  ]
  return len(vals) >= 2 and len(set(vals)) == 1


def stall_queue_no_ack(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-QUEUE-NO-ACK-<kind>``: a queue frozen with no day ACK.

  Per job kind: the census ``<kind>=I/Q`` pair stays identical and
  non-zero for ``QUEUE_STALL_S`` while ``total_completed`` stays flat and
  no ``progress day=`` line shows ``complete=`` or ``tar_delete=``.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail per stalled kind, plus an aggregate.

  Examples:
    >>> stall_queue_no_ack(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-QUEUE-NO-ACK"
  if not ctx.census:
    return [aggregate(cid, (), "no census lines", severity="skipped")]
  out: list[Finding] = []
  for kind in C.JOB_KINDS:
    rows = [r for r in ctx.census if pair(r.tokens.get(kind))]
    run = _runs(rows, lambda r, k=kind: pair(r.tokens.get(k)))
    if len(run) < 2 or sum(pair(run[-1].tokens[kind])) == 0:
      continue
    start, stop = ts(run[0]), ts(run[-1])
    acked = any(
      (num(r.tokens.get("complete")) or 0)
      + (num(r.tokens.get("tar_delete")) or 0)
      for r in ctx.of_kind("progress_day")
      if start <= ts(r) <= stop
    )
    if (
      stop - start >= C.QUEUE_STALL_S
      and not acked
      and _completed_frozen(ctx, start, stop)
    ):
      out.append(
        finding(
          f"{cid}-{C.normalize_id(kind)}",
          "fail",
          f"{kind}={run[-1].tokens[kind]} unchanged {stop - start:.0f}s"
          " with no day ACK",
          covers=[f"kind:{kind}"],
          evidence=[run[0], run[-1]],
        )
      )
  bad = [c for f in out for c in f.covers]
  return [*out, aggregate(cid, bad, "queues move or ACK")]


def stall_orphan_inflight(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-ORPHAN-INFLIGHT``: inflight jobs with no busy owner.

  Args:
    ctx (TierContext): Tier inputs (status ``orphan_inflight=``).

  Returns:
    list[Finding]: Fail when the last two status lines carry it, warn
    when only the newest does.

  Examples:
    >>> stall_orphan_inflight(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-ORPHAN-INFLIGHT"
  rows = ctx.status
  if not rows:
    return [
      too_few(ctx, cid, 1, C.STATUS_INTERVAL_S, "status", "no status lines")
    ]

  def orphan(r: Record) -> bool:
    """Return True when a status line names orphan inflight jobs.

    Args:
      r (Record): Status record.

    Returns:
      bool: True for a non-empty, non-zero ``orphan_inflight``.

    Examples:
      >>> orphan(rec)  # doctest: +SKIP
      False
    """
    return r.tokens.get("orphan_inflight", "") not in ("", "0", "-", "none")

  last = rows[-2:]
  if len(last) == 2 and all(orphan(r) for r in last):
    return [finding(cid, "fail", "orphan inflight persists", evidence=last)]
  if orphan(rows[-1]):
    return [finding(cid, "warn", "orphan inflight", evidence=rows[-1:])]
  return [finding(cid, "info", "no orphan inflight")]


def stall_ack_thrash(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-ACK-THRASH``: gate skips with no ingest handoff.

  Args:
    ctx (TierContext): Tier inputs (``progress day=`` counters).

  Returns:
    list[Finding]: Fail naming days with ``gate_skip`` but no
    ``ingest_handoff`` in the window.

  Examples:
    >>> stall_ack_thrash(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-ACK-THRASH"
  rows = ctx.of_kind("progress_day")
  if not rows:
    return [finding(cid, "skipped", "no progress day= lines")]
  skip: Counter[str] = Counter()
  handoff: Counter[str] = Counter()
  for r in rows:
    day = r.tokens.get("day", "")
    skip[day] += int(num(r.tokens.get("gate_skip")) or 0)
    handoff[day] += int(num(r.tokens.get("ingest_handoff")) or 0)
  days = sorted(d for d, n in skip.items() if n and not handoff[d])
  if days:
    return [
      finding(
        cid,
        "fail",
        "gate_skip without ingest_handoff: " + ", ".join(days[:20]),
        actual={d: skip[d] for d in days},
      )
    ]
  return [finding(cid, "info", "gate skips hand off to ingest")]


def stall_false_done(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-FALSE-DONE``: empty queues on a site with a backlog.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when the newest census shows every job kind 0/0,
    age-eligible days remain and no ``reconstruct_enq=`` /
    ``incomplete_seen=`` appears.

  Examples:
    >>> stall_false_done(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-FALSE-DONE"
  if not ctx.census:
    return [finding(cid, "skipped", "no census lines")]
  last = ctx.census[-1].tokens
  if any(sum(pair(last.get(k)) or (0, 0)) for k in C.JOB_KINDS):
    return [finding(cid, "info", "queues not empty")]
  eligible, why = ctx.age_eligible_days
  if eligible is None:
    return [finding(cid, "skipped", f"queues empty and {why}")]
  rescans = _progress_sum(ctx, "reconstruct_enq") + _progress_sum(
    ctx, "incomplete_seen"
  )
  if eligible and not rescans:
    return [
      finding(
        cid,
        "fail",
        f"queues empty, {eligible} age-eligible days and no reconstruct",
        evidence=ctx.census[-1:],
      )
    ]
  return [finding(cid, "info", "no false done")]


def stall_completion_rate(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-COMPLETION-RATE``: full ingest pool, frozen completions.

  Args:
    ctx (TierContext): Tier inputs (census ``ingest=``, E1 ``pool``,
      fallback the ``codon_slot_occ`` denominator).

  Returns:
    list[Finding]: Fail when the last ``COMPLETED_WINDOW`` census lines
    show the pool full with work queued and ``total_completed`` flat.

  Examples:
    >>> stall_completion_rate(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-COMPLETION-RATE"
  rows = ctx.census[-C.COMPLETED_WINDOW :]
  if len(rows) < C.COMPLETED_WINDOW:
    why = f"{len(rows)} census lines"
    n = C.COMPLETED_WINDOW
    return [too_few(ctx, cid, n, C.CENSUS_INTERVAL_S, "census", why)]
  pool = num(ctx.boot.get("pool")) or num(
    (rows[-1].tokens.get("codon_slot_occ") or "/").split("/")[1]
  )
  if not pool:
    return [finding(cid, "skipped", "ingest pool size unknown")]
  full = all(
    (p := pair(r.tokens.get("ingest"))) and p[0] >= pool and p[1] > 0
    for r in rows
  )
  if full and _completed_frozen(ctx, ts(rows[0]), ts(rows[-1])):
    return [
      finding(
        cid,
        "fail",
        f"ingest pool full ({pool:g}) with total_completed frozen",
        evidence=[rows[0], rows[-1]],
      )
    ]
  return [finding(cid, "info", "ingest completes")]


def stall_hot_band_starvation(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-HOT-BAND-STARVATION``: catch-up hogs the pool.

  Args:
    ctx (TierContext): Tier inputs (status bands, E1 ``catchup_cap``).

  Returns:
    list[Finding]: Fail when the last two status lines show catch-up
    inflight above its cap while hot work is queued.

  Examples:
    >>> stall_hot_band_starvation(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-HOT-BAND-STARVATION"
  cap = num(ctx.boot.get("catchup_cap"))
  rows = ctx.status[-2:]
  if cap is None:
    return [finding(cid, "skipped", "no boot_ready catchup_cap")]
  if len(rows) < 2:
    why = f"{len(rows)} status lines, need 2"
    return [too_few(ctx, cid, 2, C.STATUS_INTERVAL_S, "status", why)]

  def starved(r: Record) -> bool:
    """Return True when catch-up exceeds its cap while hot is queued.

    Args:
      r (Record): Status record.

    Returns:
      bool: The starvation shape.

    Examples:
      >>> starved(rec)  # doctest: +SKIP
      False
    """
    hot, catch = (
      pair(r.tokens.get("ingest_hot")),
      pair(r.tokens.get("ingest_catchup")),
    )
    return bool(hot and catch and catch[0] > cap and hot[1] > 0)

  if all(starved(r) for r in rows):
    return [finding(cid, "fail", "hot band starved by catch-up", evidence=rows)]
  return [finding(cid, "info", "hot band served")]


def stall_alone_progress(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-ALONE-PROGRESS``: file-cache pressure blocks every fill.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when ``ingest fill empty deep_queue ...
    local_inflight=0 ... fill_block=skip_file_cache_pressure`` lines span
    census lines with ``total_completed`` flat.

  Examples:
    >>> stall_alone_progress(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-ALONE-PROGRESS"
  pattern = SIG["STALL-ALONE-PROGRESS"].pattern
  rows = [
    r
    for r in ctx.with_sig("INGEST-FILL-EMPTY")
    if pattern.search(r.message) and r.tokens.get("local_inflight") == "0"
  ]
  if rows and _completed_frozen(ctx, ts(rows[0]), ts(rows[-1])):
    return [
      finding(
        cid,
        "fail",
        "fills blocked by file cache pressure with completions frozen",
        evidence=[rows[0], rows[-1]],
      )
    ]
  return [finding(cid, "info", "no blocked-fill stall")]


def stall_day_close_pre_stage(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-DAY-CLOSE-PRE-STAGE``: day_close slots held, no stage.

  Args:
    ctx (TierContext): Tier inputs (census ``day_close=`` between the
      last two status lines, else ``day_close=`` on those status lines
      for images that still print it there; E1 ``day_close_max``).

  Returns:
    list[Finding]: Fail when every ``day_close=`` line between the last two
    status lines shows day_close at its max (any inflight when unknown)
    with work queued and no ``stage_enter`` between them.

  Examples:
    >>> stall_day_close_pre_stage(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-DAY-CLOSE-PRE-STAGE"
  span = ctx.status[-2:]
  if len(span) < 2:
    why = f"{len(span)} status lines, need 2"
    return [too_few(ctx, cid, 2, C.STATUS_INTERVAL_S, "status", why)]
  lo, hi = ts(span[0]), ts(span[-1])
  rows = [
    r
    for r in ctx.census
    if lo <= ts(r) <= hi and pair(r.tokens.get("day_close"))
  ] or [r for r in span if pair(r.tokens.get("day_close"))]
  if len(rows) < 2:
    return [finding(cid, "skipped", f"{len(rows)} day_close= lines, need 2")]
  cap = num(ctx.boot.get("day_close_max")) or 1
  sticky = all(
    pair(r.tokens["day_close"])[0] >= cap and pair(r.tokens["day_close"])[1] > 0
    for r in rows
  )
  entered = any(lo <= ts(r) <= hi for r in ctx.of_kind("stage_enter"))
  if sticky and not entered:
    return [
      finding(
        cid,
        "fail",
        f"day_close at {cap:g} inflight with no stage_enter",
        evidence=[rows[0], rows[-1]],
      )
    ]
  return [finding(cid, "info", "day_close stages run")]


def stall_seal_slot_order(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-SEAL-SLOT-ORDER``: a free seal slot goes to the oldest day.

  A day refused ``seal_slot_busy`` waits for a slot; while it waits, a newer
  day must not take one (``try_claim_seal_slot`` grants the oldest waiter
  first). Waiting runs from one refusal to the day's next refusal when no
  other ``stage_exit`` of that day and no ``boot_ready`` came between them
  (another exit or a restart ends the wait). A newer day takes a slot when
  its ``seal`` stage starts inside that span and exits ``ok`` (not
  ``deferred_raw_not_in_tar``) or ``fail``.

  Args:
    ctx (TierContext): Tier inputs (``stage_enter`` / ``stage_exit`` lines,
      ``boot_ready``).

  Returns:
    list[Finding]: Fail per newer day that sealed while an older day
    waited; else one pass, or ``n/a`` with no ``seal_slot_busy`` yield.

  Examples:
    >>> stall_seal_slot_order(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-SEAL-SLOT-ORDER"
  exits: dict[str, list[Record]] = defaultdict(list)
  for r in ctx.of_kind("stage_exit"):
    exits[r.tokens.get("day", "")].append(r)
  boots = [ts(r) for r in ctx.of_kind("boot_ready")]
  waits: list[tuple[str, Record, Record]] = []
  for day, rows in exits.items():
    for a, b in itertools.pairwise(rows):
      if a.tokens.get("reason") == b.tokens.get(
        "reason"
      ) == "seal_slot_busy" and not any(ts(a) < t < ts(b) for t in boots):
        waits.append((day, a, b))
  if not waits:
    return [finding(cid, "n/a", "no day waited on a seal slot")]
  enters = [
    r for r in ctx.of_kind("stage_enter") if r.tokens.get("stage") == "seal"
  ]
  bad: list[Finding] = []
  for e in enters:
    day = e.tokens.get("day", "")
    done = next(
      (
        r
        for r in exits.get(day, ())
        if ts(r) >= ts(e) and r.tokens.get("stage") == "seal"
      ),
      None,
    )
    if done is None or not (
      done.tokens.get("result") == "fail"
      or (
        done.tokens.get("result") == "ok"
        and done.tokens.get("reason") != "deferred_raw_not_in_tar"
      )
    ):
      continue
    older = [w for w in waits if w[0] < day and ts(w[1]) < ts(e) < ts(w[2])]
    if older:
      wday, a, b = min(older, key=lambda w: w[0])
      bad.append(
        finding(
          f"{cid}-{day}",
          "fail",
          f"{day} took a seal slot while older {wday} waited",
          expected=f"{wday} seals first",
          actual={"sealed": day, "waiting": wday},
          evidence=[a, e, b, done],
        )
      )
  if bad:
    return bad
  return [finding(cid, "info", f"{len(waits)} seal slot waits, none overtaken")]


def stall_discover(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-DISCOVER``: discover busy with no pass result.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when the newest census has ``busy=discover`` and
    no ``discover seen=`` line came for ``DISCOVER_STALL_S``.

  Examples:
    >>> stall_discover(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-DISCOVER"
  if ctx.busy_kinds is None:
    return [finding(cid, "skipped", "no census lines")]
  if "discover" not in ctx.busy_kinds:
    return [finding(cid, "info", "discover not busy")]
  seen = [r for r in ctx.records if DISCOVER_SEEN_RE.search(r.message)]
  since = ts(seen[-1]) if seen else ctx.window_start
  idle = ctx.end - since
  if idle >= C.DISCOVER_STALL_S:
    return [
      finding(
        cid,
        "fail",
        f"discover busy with no discover seen= for {idle:.0f}s",
        evidence=seen[-1:] or ctx.census[-1:],
      )
    ]
  return [finding(cid, "info", f"last discover pass {idle:.0f}s ago")]


def stall_rss_hold(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-RSS-HOLD``: memory admission holds with nothing inflight.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when the trailing ``rss_hold ... inflight=0`` run
    spans ``RSS_HOLD_STALL_S``.

  Examples:
    >>> stall_rss_hold(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-RSS-HOLD"

  def idle_hold(r: Record) -> bool:
    """Return True for an ``rss_hold`` line with nothing inflight.

    Args:
      r (Record): ``rss_hold`` or ``rss_release`` record.

    Returns:
      bool: The idle-hold shape.

    Examples:
      >>> idle_hold(rec)  # doctest: +SKIP
      False
    """
    return "RSS-HOLD" in r.sig_ids and r.tokens.get("inflight") == "0"

  rows = [
    r
    for r in ctx.records
    if "RSS-HOLD" in r.sig_ids or "rss_release" in r.message
  ]
  run = _runs(rows, idle_hold)
  if run and idle_hold(run[-1]):
    span = ts(run[-1]) - ts(run[0])
    if span >= C.RSS_HOLD_STALL_S:
      return [
        finding(
          cid,
          "fail",
          f"rss_hold inflight=0 for {span:.0f}s",
          evidence=[run[0], run[-1]],
        )
      ]
  return [finding(cid, "info", "no idle rss hold")]


def stall_codon_slots(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-CODON-SLOTS``: every Codon slot busy, nothing completes.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when the trailing run of full ``codon_slot_occ``
    census lines spans ``CODON_STALL_S`` with ``total_completed`` flat.

  Examples:
    >>> stall_codon_slots(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-CODON-SLOTS"
  rows = [r for r in ctx.census if pair(r.tokens.get("codon_slot_occ"))]
  if not rows:
    return [finding(cid, "skipped", "no codon_slot_occ in census")]

  def full(r: Record) -> bool:
    """Return True when every Codon slot is occupied.

    Args:
      r (Record): Census record.

    Returns:
      bool: ``n/n`` with ``n > 0``.

    Examples:
      >>> full(rec)  # doctest: +SKIP
      False
    """
    used, total = pair(r.tokens["codon_slot_occ"])
    return total > 0 and used >= total

  run = _runs(rows, full)
  if run and full(run[-1]):
    start, stop = ts(run[0]), ts(run[-1])
    if stop - start >= C.CODON_STALL_S and _completed_frozen(ctx, start, stop):
      return [
        finding(
          cid,
          "fail",
          f"codon slots full {stop - start:.0f}s with completions frozen",
          evidence=[run[0], run[-1]],
        )
      ]
  return [finding(cid, "info", "codon slots turn over")]


def stall_progress(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-PROGRESS-<stage>``: a long I/O stage stopped advancing.

  Per ``progress stage= path=`` pair, the newest line ``advancing=false``
  with ``idle_s`` at least ``PROGRESS_IDLE_FAIL_S`` fails (zstd
  decompress: tar restore; zstd compress: seal; tar append copy: append).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail per stalled stage, plus an aggregate.

  Examples:
    >>> stall_progress(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-PROGRESS"
  newest: dict[tuple[str, str], Record] = {}
  for r in ctx.with_sig("PROGRESS-STAGE"):
    m = SIG["PROGRESS-STAGE"].pattern.search(r.message)
    if m:
      newest[(m["stage"], m["path"])] = r
  stuck: dict[str, list[Record]] = defaultdict(list)
  for (stage, _path), r in newest.items():
    idle = num(r.tokens.get("idle_s"))
    if (
      r.tokens.get("advancing") == "false"
      and idle is not None
      and idle >= C.PROGRESS_IDLE_FAIL_S
    ):
      stuck[stage].append(r)
  out = [
    finding(
      f"{cid}-{C.normalize_id(stage)}",
      "fail",
      f"{stage} not advancing on {len(rows)} paths",
      covers=[PROGRESS_STAGE_COMPONENTS[stage]]
      if stage in PROGRESS_STAGE_COMPONENTS
      else [],
      evidence=rows,
    )
    for stage, rows in sorted(stuck.items())
  ]
  bad = [c for f in out for c in f.covers]
  return [*out, aggregate(cid, bad, f"{len(newest)} progress paths advancing")]


def _forbidden_check(sig: Signature) -> Callable[[TierContext], list[Finding]]:
  """Build the ``SYNC-FORBIDDEN-<line>`` check for one forbidden signature.

  Triggers: ``any`` fails on one line; ``dozens`` fails at
  ``ALREADY_IN_PROGRESS_DOZENS`` lines in the window (fewer: info);
  ``growing`` fails when a T1/T2 window adds lines (T0 records the count);
  ``origin="facts"`` reads the facts zstd restore census.

  Args:
    sig (Signature): Forbidden signature.

  Returns:
    Callable[[TierContext], list[Finding]]: The check.

  Examples:
    >>> _forbidden_check(SIG["FORBIDDEN-DB-LOCK-WAIT"]).__name__
    'check'
  """
  cid = f"SYNC-{sig.id}"

  def check(ctx: TierContext) -> list[Finding]:
    """Grade one forbidden line or fact.

    Args:
      ctx (TierContext): Tier inputs.

    Returns:
      list[Finding]: One finding.

    Examples:
      >>> check(ctx(records=[]))  # doctest: +SKIP
    """
    if sig.origin == "facts":
      zr = section(ctx.facts, "zstd_restores")
      if zr is None:
        return [
          finding(cid, "skipped", section_why(ctx.facts, "zstd_restores"))
        ]
      doubled = {
        d: n for d, n in (zr.get("restores_by_day") or {}).items() if n > 1
      }
      if doubled:
        return [
          finding(
            cid, "fail", f"two restores of one day: {doubled}", actual=doubled
          )
        ]
      return [finding(cid, "info", "one restore per day at most")]
    rows = ctx.with_sig(sig.id)
    n = len(rows)
    if sig.trigger == "dozens":
      if n >= C.ALREADY_IN_PROGRESS_DOZENS:
        return [finding(cid, "fail", f"{sig.literal} x{n}", evidence=rows)]
      if n:
        return [
          finding(
            cid, "info", f"{sig.literal} x{n} (below dozens)", evidence=rows
          )
        ]
    elif sig.trigger == "growing" and n:
      if ctx.tier == "t0":
        return [finding(cid, "info", f"baseline {n} lines", evidence=rows)]
      return [finding(cid, "fail", f"grew by {n} lines", evidence=rows)]
    elif n:
      return [finding(cid, "fail", f"forbidden line x{n}", evidence=rows)]
    return [finding(cid, "info", "absent")]

  return check


def check_invariant_set(ctx: TierContext) -> list[Finding]:
  """``SYNC-INVARIANT-<name>``: the facts state invariants.

  Args:
    ctx (TierContext): Tier inputs; the previous tier's facts are dropped
      after a restart (rebaseline).

  Returns:
    list[Finding]: ``invariants.check_invariants`` output.

  Examples:
    >>> check_invariant_set(ctx(records=[], facts=None))  # doctest: +SKIP
  """
  mtime = ((ctx.facts or {}).get("job_store") or {}).get("mtime")
  return check_invariants(
    ctx.facts or {},
    InvariantContext(
      prev_facts=None if ctx.restarted else ctx.prev_facts,
      busy_kinds=ctx.busy_kinds,
      queues_changing=ctx.queues_changing
      if mtime is None
      else ctx.queues_changed_after(float(mtime)),
    ),
  )


def check_indicators(ctx: TierContext) -> list[Finding]:
  """``SYNC-INDICATORS-ABSENT``: which Group E indicators are missing.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One info finding (absent items, or all present).

  Examples:
    >>> check_indicators(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-INDICATORS-ABSENT"
  expected = (
    ("E1", "E2", "E3", "E4", "E7")
    if ctx.tier == "t0"
    else (
      "E3",
      "E4",
      "E7",
    )
  )
  absent = [e for e in expected if not ctx.indicators[e]]
  msg = (
    f"absent: {', '.join(absent)}; checks use their fallbacks"
    if absent
    else "all expected indicators present"
  )
  return [
    finding(cid, "info", msg, covers=[], actual=ctx.indicators, note=True)
  ]


def check_restarted(ctx: TierContext) -> list[Finding]:
  """``SYNC-RESTARTED-BETWEEN-TIERS``: the pipeline restarted.

  Args:
    ctx (TierContext): Tier inputs (``restarted`` from
      ``baseline.detect_restart``).

  Returns:
    list[Finding]: Warn with the reason (the tier rebaselines); n/a with
    no previous tier summary.

  Examples:
    >>> check_restarted(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-RESTARTED-BETWEEN-TIERS"
  if ctx.prev_summary is None:
    return [finding(cid, "n/a", "no previous tier summary", covers=[])]
  if ctx.restarted:
    return [
      finding(
        cid,
        "warn",
        f"{ctx.restarted}; counters rebaselined on this window",
        covers=[],
      )
    ]
  return [finding(cid, "info", "same process as the previous tier", covers=[])]


def check_log_window(ctx: TierContext) -> list[Finding]:
  """``SYNC-LOG-WINDOW-SHORT``: the capture reaches back to the window start.

  Args:
    ctx (TierContext): Tier inputs (first log timestamp vs the previous
      capture end, or StartedAt at T0).

  Returns:
    list[Finding]: Warn with the gap (checks that need the lost hours
    report ``skipped``); warn on an empty log.

  Examples:
    >>> check_log_window(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-LOG-WINDOW-SHORT"
  if ctx.log_first is None:
    return [finding(cid, "warn", "captured log is empty", covers=[])]
  if ctx.window_gap_s is not None:
    return [
      finding(
        cid,
        "warn",
        f"log starts {ctx.window_gap_s:.0f}s after the window start"
        " (truncated by the log size cap?)",
        covers=[],
        actual={"gap_s": round(ctx.window_gap_s)},
      )
    ]
  return [finding(cid, "info", "log covers the window", covers=[])]


def check_quarantine_growth(ctx: TierContext) -> list[Finding]:
  """``SYNC-QUARANTINE-GROWTH``: terminal quarantines added since last tier.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn with the new count, else a pass.

  Examples:
    >>> check_quarantine_growth(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-QUARANTINE-GROWTH"
  rows = ctx.with_sig("DEAD-LETTER-TERMINAL-QUARANTINE")
  if rows:
    return [
      finding(cid, "warn", f"{len(rows)} terminal quarantines", evidence=rows)
    ]
  if ctx.window_gap_s is not None:
    return [
      finding(cid, "skipped", f"log window short by {ctx.window_gap_s:.0f}s")
    ]
  return [finding(cid, "info", "no terminal quarantine")]


def check_reaped_growth(ctx: TierContext) -> list[Finding]:
  """``SYNC-REAPED-GROWTH``: lease reaps per hour rise across tiers.

  Args:
    ctx (TierContext): Tier inputs (``reaped kind= count=`` lines).

  Returns:
    list[Finding]: Warn when the hourly reap rate rose, else a pass.

  Examples:
    >>> check_reaped_growth(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-REAPED-GROWTH"
  rows = [(r, m) for r in ctx.records if (m := REAPED_RE.search(r.message))]
  rate = sum(int(m[1]) for _r, m in rows) / _window_hours(ctx)
  prev = num(((ctx.prev_summary or {}).get("counts") or {}).get("reaped_rate"))
  if not rows:
    return [finding(cid, "info", "no reaped leases")]
  if prev is None:
    return [finding(cid, "skipped", "no previous tier reap rate")]
  if rate > prev:
    return [
      finding(
        cid,
        "warn",
        f"reaps rising {prev:.1f}/h -> {rate:.1f}/h",
        evidence=[r for r, _m in rows],
      )
    ]
  return [finding(cid, "info", f"reaps {prev:.1f}/h -> {rate:.1f}/h")]


def window_counts(ctx: TierContext) -> dict[str, float]:
  """Return the window rates the next tier compares against.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    dict[str, float]: ``gate_rate`` and ``reaped_rate`` per hour.

  Examples:
    >>> window_counts(ctx(records=[]))  # doctest: +SKIP
  """
  hours = _window_hours(ctx)
  reaped = sum(
    int(m[1]) for r in ctx.records if (m := REAPED_RE.search(r.message))
  )
  return {
    "gate_rate": len(ctx.with_sig("NOT-HEAD-TAIL-INGESTED")) / hours,
    "reaped_rate": reaped / hours,
  }


CHECKS: tuple[CheckSpec, ...] = (
  CheckSpec("SYNC-LOG-WINDOW-SHORT", ALL_TIERS, check_log_window),
  CheckSpec("SYNC-INDICATORS-ABSENT", ALL_TIERS, check_indicators),
  CheckSpec("SYNC-RESTARTED-BETWEEN-TIERS", T12, check_restarted),
  CheckSpec("SYNC-T0-ONE-ORCHESTRATOR", ("t0",), check_one_orchestrator),
  CheckSpec("SYNC-T0-BOOT-READY", ("t0",), check_boot_ready),
  CheckSpec("SYNC-T0-ABI", ("t0",), check_abi),
  CheckSpec("SYNC-T0-JOB-STORE", ("t0",), check_job_store),
  CheckSpec("SYNC-T0-ROLES", ("t0",), check_roles),
  CheckSpec("SYNC-T0-COMPLETED-RISING", ("t0",), check_completed_rising),
  CheckSpec("SYNC-T0-DEADEND", ("t0",), check_deadend),
  CheckSpec("SYNC-T0-PREVIOUS-EXIT", ("t0",), check_previous_exit),
  CheckSpec("SYNC-DEPLOY-SKEW", ("t0",), check_deploy_skew),
  CheckSpec("SYNC-T1-DAYCLOSE-CADENCE", T12, check_dayclose_cadence),
  CheckSpec("SYNC-T1-HOT-BAND", ("t1",), check_hot_band),
  CheckSpec("SYNC-ARCHIVE-DRAIN", T12, check_archive_drain),
  CheckSpec("SYNC-GATE-DRAIN", T12, check_gate_drain),
  CheckSpec("SYNC-T2-ADVANCE", ("t2",), check_t2_advance),
  CheckSpec("SYNC-OPERATOR-ACTION", T12, check_operator_action),
  CheckSpec("SYNC-CENSUS-ALIVE", ALL_TIERS, check_census_alive),
  CheckSpec("SYNC-COORD-IDLE", ALL_TIERS, check_coord_idle),
  CheckSpec("SYNC-STAGE-STUCK", ALL_TIERS, check_stage_stuck),
  CheckSpec("SYNC-QUEUE-NOT-DRAINING", T12, check_queue_not_draining),
  CheckSpec("SYNC-PERSIST", ALL_TIERS, check_persist),
  CheckSpec("SYNC-INTEGRITY", T12, check_integrity),
  CheckSpec("SYNC-CODON", ALL_TIERS, check_codon),
  CheckSpec(C.ERR, ALL_TIERS, check_component_errors),
  CheckSpec("SYNC-QUARANTINE-GROWTH", T12, check_quarantine_growth),
  CheckSpec("SYNC-REAPED-GROWTH", T12, check_reaped_growth),
  CheckSpec("SYNC-STALL-QUEUE-NO-ACK", ALL_TIERS, stall_queue_no_ack),
  CheckSpec("SYNC-STALL-ORPHAN-INFLIGHT", ALL_TIERS, stall_orphan_inflight),
  CheckSpec("SYNC-STALL-ACK-THRASH", ALL_TIERS, stall_ack_thrash),
  CheckSpec("SYNC-STALL-FALSE-DONE", ALL_TIERS, stall_false_done),
  CheckSpec("SYNC-STALL-COMPLETION-RATE", ALL_TIERS, stall_completion_rate),
  CheckSpec(
    "SYNC-STALL-HOT-BAND-STARVATION", ALL_TIERS, stall_hot_band_starvation
  ),
  CheckSpec("SYNC-STALL-ALONE-PROGRESS", ALL_TIERS, stall_alone_progress),
  CheckSpec(
    "SYNC-STALL-DAY-CLOSE-PRE-STAGE", ALL_TIERS, stall_day_close_pre_stage
  ),
  CheckSpec("SYNC-STALL-SEAL-SLOT-ORDER", ALL_TIERS, stall_seal_slot_order),
  CheckSpec("SYNC-STALL-DISCOVER", ALL_TIERS, stall_discover),
  CheckSpec("SYNC-STALL-RSS-HOLD", ALL_TIERS, stall_rss_hold),
  CheckSpec("SYNC-STALL-CODON-SLOTS", ALL_TIERS, stall_codon_slots),
  CheckSpec("SYNC-STALL-PROGRESS", ALL_TIERS, stall_progress),
  *(
    CheckSpec(f"SYNC-{s.id}", ALL_TIERS, _forbidden_check(s))
    for s in SIGNATURES
    if s.kind == "forbidden"
  ),
  CheckSpec("SYNC-INVARIANT", ALL_TIERS, check_invariant_set),
)
CHECK_IDS: tuple[str, ...] = tuple(spec.id for spec in CHECKS)


def deploy_kind_tiers(kind: str) -> tuple[str, ...]:
  """Return the tiers a deploy kind schedules.

  Args:
    kind (str): ``full``, ``interpreter`` or ``pool``.

  Returns:
    tuple[str, ...]: Tiers (``full`` for an unknown kind).

  Examples:
    >>> deploy_kind_tiers("pool")
    ('t0', 't1')
  """
  return DEPLOY_KINDS.get(kind, ALL_TIERS)


def select_checks(tier: str) -> list[CheckSpec]:
  """Return the checks a tier runs, in report order.

  Args:
    tier (str): ``t0``, ``t1`` or ``t2``.

  Returns:
    list[CheckSpec]: Selected checks.

  Examples:
    >>> "SYNC-T0-ABI" in [s.id for s in select_checks("t0")]
    True
  """
  return [spec for spec in CHECKS if tier in spec.tiers]


def selected_ids(specs: Iterable[CheckSpec]) -> list[str]:
  """Return the check ids a run evaluates, invariant ids expanded.

  Args:
    specs (Iterable[CheckSpec]): Selected checks.

  Returns:
    list[str]: Ids for ``components.required_components``.

  Examples:
    >>> "SYNC-INVARIANT-TWO-RESTORES" in selected_ids(CHECKS)
    True
  """
  out: list[str] = []
  for spec in specs:
    out.extend(INVARIANT_IDS if spec.id == "SYNC-INVARIANT" else [spec.id])
  return out


def run_checks(ctx: TierContext, specs: Iterable[CheckSpec]) -> list[Finding]:
  """Run checks; a check that raises becomes a harness fail finding.

  Args:
    ctx (TierContext): Tier inputs.
    specs (Iterable[CheckSpec]): Checks to run.

  Returns:
    list[Finding]: Every finding, in check order.

  Examples:
    >>> run_checks(ctx(records=[]), [])  # doctest: +SKIP
    []
  """
  out: list[Finding] = []
  for spec in specs:
    try:
      out.extend(spec.fn(ctx))
    except Exception as exc:
      out.append(
        Finding(
          f"SYNC-HARNESS-CHECK-{spec.id.removeprefix('SYNC-')}",
          "fail",
          "harness",
          "real-data",
          message=f"check {spec.id} raised {type(exc).__name__}: {exc}",
          covers=C.components_for_check(spec.id),
        )
      )
  return out

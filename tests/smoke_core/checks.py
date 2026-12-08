"""Tier check plumbing shared by every daemon's checks.

A daemon's checks are ``CheckSpec`` rows whose function takes a
``TierContext`` (or the daemon's subclass) and returns at least one
``site_smoke.finding.Finding``. Missing input is ``skipped`` (exit 1, never
a pass) or ``n/a`` with the reason; a pass is severity ``info`` tagged
``pass``. ``finding`` builds and validates one finding, the token helpers
read census and facts values, and ``select_checks`` / ``selected_ids`` /
``run_checks`` pick and run a tier's checks. ``deploy_kind_tiers`` names
the tiers a deploy kind schedules (``DEPLOY_KINDS``; interpreter-only and
pool redeploys run fewer).

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  PASS_TAG (str): Tag that marks a passing ``info`` finding.
  DEPLOY_KINDS (dict[str, tuple[str, ...]]): Deploy kind to tiers run.
  EVIDENCE_LINES (int): Log lines kept in a finding's ``body_excerpt``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any

from site_smoke.finding import Finding, log_window_around

from smoke_core.logparse import Record
from smoke_core.registry import components_for_check, normalize_id
from smoke_core.report import THRESHOLD_MARGIN_TAG
from smoke_core.signature import TIERS

if TYPE_CHECKING:
  from smoke_core.profile import DaemonProfile

PASS_TAG = "pass"
DEPLOY_KINDS = {
  "full": TIERS,
  "interpreter": ("t0",),
  "pool": ("t0", "t1"),
}
EVIDENCE_LINES = 8


@dataclass
class TierContext:
  """Everything one tier's checks read (daemons subclass it).

  Attributes:
    tier (str): ``t0``, ``t1`` or ``t2``.
    records (list[Record]): Parsed lines of the daemon in the window, in
      order (other daemons' lines removed).
    facts (dict | None): Facts document, or None when collection failed.
    started_at (float): Pipeline container StartedAt (unix).
    end (float): Log capture end (unix); "now" for idle measurements.
    deploy_kind (str): One of ``DEPLOY_KINDS``.
    deploy_id (str): Deploy id.
    now_flag (bool): ``--now`` skipped the T0 start delay.
    web_build (str | None): Commit from the web ``build_identity.json``.
    prev_summary (dict | None): Previous tier ``summary.json``.
    prev_facts (dict | None): Previous tier facts.
    prev_capture_end (float | None): Previous tier log capture end.
    restarted (str | None): Why the daemon restarted since the previous
      tier (the tier rebaselines), else None.
    log_first (float | None): First timestamp of the whole captured log.
    margins (dict[str, Finding]): ``threshold-margin`` findings the checks
      recorded (``margin``), by finding id; ``run_checks`` emits them.
    _cache (dict): Per-kind and per-signature record lists.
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
  margins: dict[str, Finding] = field(default_factory=dict, repr=False)
  _cache: dict = field(default_factory=dict, repr=False)

  def margin(
    self,
    cid: str,
    name: str,
    actual: float | None,
    limit: float,
    *,
    below: bool = False,
  ) -> None:
    """Record a threshold check's observed value against its limit.

    The check's own grading is unchanged; ``run_checks`` emits the
    recorded ``margin_finding`` after the check. Repeated records of one
    check and threshold (one per item or line) keep the worst value: the
    largest, or the smallest for a limit the value must stay above.

    Args:
      cid (str): Check id.
      name (str): Threshold constant name (``CENSUS_GAP_FAIL_S``).
      actual (float | None): Observed value in the threshold's unit; None
        records nothing.
      limit (float): The threshold.
      below (bool): The check grades values below ``limit`` (a coverage
        percent), so the smallest value is the worst.

    Returns:
      None

    Examples:
      >>> c = TierContext("t0", [], None, 0.0, 1.0)
      >>> c.margin("D-X", "GAP_S", 3.0, 10.0)
      >>> c.margin("D-X", "GAP_S", 2.0, 10.0)
      >>> [(k, f.actual) for k, f in c.margins.items()]
      [('D-X-MARGIN-GAP-S', 3.0)]
    """
    if actual is None:
      return
    f = margin_finding(cid, name, actual, limit)
    old = self.margins.get(f.id)
    if old is None or (actual < old.actual if below else actual > old.actual):
      self.margins[f.id] = f

  def of_kind(self, kind: str) -> list[Record]:
    """Return the window's records of one ``Record.kind``.

    Args:
      kind (str): Record kind (``census``, ``status``, ...).

    Returns:
      list[Record]: Matching records in log order.

    Examples:
      >>> TierContext("t0", [], None, 0.0, 1.0).of_kind("census")
      []
    """
    if kind not in self._cache:
      self._cache[kind] = [r for r in self.records if r.kind == kind]
    return self._cache[kind]

  def with_sig(self, sig_id: str) -> list[Record]:
    """Return the window's records that matched one signature.

    Args:
      sig_id (str): Signature id.

    Returns:
      list[Record]: Matching records in log order.

    Examples:
      >>> TierContext("t0", [], None, 0.0, 1.0).with_sig("CENSUS")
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
      >>> TierContext("t0", [], None, 0.0, 1.0).census
      []
    """
    return self.of_kind("census")

  @property
  def status(self) -> list[Record]:
    """Return the window's status lines.

    Returns:
      list[Record]: Status records in order.

    Examples:
      >>> TierContext("t0", [], None, 0.0, 1.0).status
      []
    """
    return self.of_kind("status")

  @cached_property
  def boot_record(self) -> Record | None:
    """Return the newest ``boot_ready`` line of the window.

    Returns:
      Record | None: The record, or None.

    Examples:
      >>> TierContext("t0", [], None, 0.0, 1.0).boot_record is None
      True
    """
    boots = self.of_kind("boot_ready")
    return boots[-1] if boots else None

  @cached_property
  def boot(self) -> dict[str, str]:
    """Return ``boot_ready`` tokens from this window, else the previous tier.

    Returns:
      dict[str, str]: ``boot_ready`` tokens; empty when unknown or when the
      daemon restarted since the previous tier.

    Examples:
      >>> TierContext(
      ...   "t1", [], None, 0.0, 1.0, prev_summary={"boot": {"build": "x"}}
      ... ).boot
      {'build': 'x'}
    """
    if self.boot_record is not None:
      return dict(self.boot_record.tokens)
    if self.prev_summary and not self.restarted:
      return dict(self.prev_summary.get("boot") or {})
    return {}

  @cached_property
  def window_start(self) -> float:
    """Return the unix time the window's log capture starts at.

    Returns:
      float: Previous tier capture end (T1/T2), else StartedAt.

    Examples:
      >>> TierContext("t0", [], None, 5.0, 9.0).window_start
      5.0
    """
    if self.tier != "t0" and self.prev_capture_end is not None:
      return self.prev_capture_end
    return self.started_at

  @cached_property
  def baseline_census(self) -> dict[str, str] | None:
    """Return the census tokens that in-memory counters diff against.

    Returns:
      dict[str, str] | None: The previous tier's newest census unless the
      daemon restarted (then this window's first census, when the window
      has a later one to compare), or None.

    Examples:
      >>> TierContext("t0", [], None, 0.0, 1.0).baseline_census is None
      True
    """
    if self.prev_summary and not self.restarted:
      last = self.prev_summary.get("last_census")
      if last:
        return dict(last.get("tokens") or {})
    return dict(self.census[0].tokens) if len(self.census) >= 2 else None


@dataclass(frozen=True)
class CheckSpec:
  """One tier check and the tiers that run it.

  Attributes:
    id (str): Check id (finding ids start with it).
    tiers (tuple[str, ...]): Tiers that run it.
    fn (Callable[[TierContext], list[Finding]]): The check.
    sub_ids (tuple[str, ...]): Ids the check evaluates instead of its own
      (a set of invariants under one check); empty for a plain check.
    doc_anchor (str): ``<checkout-relative doc>#<heading slug>`` that
      explains the check's findings (``report.doc_anchor`` falls back to
      the signature table, then the profile doc, when empty).
  """

  id: str
  tiers: tuple[str, ...]
  fn: Callable[[TierContext], list[Finding]]
  sub_ids: tuple[str, ...] = ()
  doc_anchor: str = ""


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


def ts(r: Record) -> float:
  """Return a record's unix timestamp.

  Args:
    r (Record): Parsed record.

  Returns:
    float: Seconds since the epoch.

  Examples:
    >>> from smoke_core.logparse import parse_line
    >>> ts(parse_line("1970-01-01T00:00:05Z x", ()))
    5.0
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
      components for ``fid`` (``registry.attach_covers``) when None.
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


def margin_finding(cid: str, name: str, actual: float, limit: float) -> Finding:
  """Build the info finding that records an observed value and its limit.

  Every threshold check records one per threshold it compares
  (``TierContext.margin``), so re-tuning a threshold reads the reports:
  ``actual`` is the observed number, ``expected`` the threshold, and the
  digest lists the findings whose actual is near the limit.

  Args:
    cid (str): Check id.
    name (str): Threshold constant name.
    actual (float): Observed value in the threshold's unit, kept to four
      significant digits (a 0.0005 ratio limit stays readable).
    limit (float): The threshold.

  Returns:
    Finding: ``<cid>-MARGIN-<NAME>``, ``info`` (not a pass), tagged
    ``threshold-margin``.

  Examples:
    >>> f = margin_finding("D-GAP", "GAP_FAIL_S", 61.25, 300)
    >>> f.id, f.actual, f.expected, f.tags
    ('D-GAP-MARGIN-GAP-FAIL-S', 61.25, 300, ['threshold-margin'])
  """
  actual = float(f"{actual:.4g}")
  return finding(
    f"{cid}-MARGIN-{normalize_id(name)}",
    "info",
    f"{name}={limit:g}, observed {actual:g}",
    covers=[],
    actual=actual,
    expected=limit,
    tags=[THRESHOLD_MARGIN_TAG],
    note=True,
  )


def too_few(
  ctx: TierContext,
  cid: str,
  need: int,
  interval: float,
  what: str,
  skipped: str,
) -> Finding:
  """Grade a window that holds fewer periodic lines than a check needs.

  The window is measured from its start or the window's ``boot_ready``
  line, whichever is later: the first periodic line comes one interval
  after the daemon's state starts, which is after migrations and the
  startup work that precede ``boot_ready``. A window shorter than
  ``need`` intervals plus one of slack cannot be relied on to hold
  ``need`` such lines (T0 captures shortly after StartedAt, so one
  ``status`` line is normal there): ``n/a``. A longer window that still
  lacks them is a real gap: ``skipped``.

  Args:
    ctx (TierContext): Tier inputs (window start and end, ``boot_record``).
    cid (str): Check id.
    need (int): Lines the check needs.
    interval (float): Cadence of those lines in seconds (the daemon's
      status or census interval constant).
    what (str): Line kind for the n/a reason (``status``, ``census``).
    skipped (str): Message of the ``skipped`` finding.

  Returns:
    Finding: ``n/a`` or ``skipped``.

  Examples:
    >>> too_few(
    ...   TierContext("t0", [], None, 0.0, 60.0), "X", 2, 600.0, "status", ""
    ... ).message
    'window 60s shorter than two status intervals plus one of slack'
  """
  boot = ctx.boot_record
  start = ctx.window_start if boot is None else max(ctx.window_start, ts(boot))
  span = ctx.end - start
  if span >= (need + 1) * interval:
    return finding(cid, "skipped", skipped)
  since = " since boot_ready" if start > ctx.window_start else ""
  word = {1: "one", 2: "two"}.get(need, str(need))
  unit = "interval" if need == 1 else "intervals"
  return finding(
    cid,
    "n/a",
    f"window {span:.0f}s{since} shorter than {word} {what} {unit}"
    " plus one of slack",
  )


def psycopg_impl_finding(cid: str, abi: list[Record]) -> Finding:
  """Grade the psycopg implementation a daemon's latest boot loaded.

  The image builds psycopg-c for both interpreters; ``python`` is psycopg's
  ctypes libpq wrapper, which slows every COPY row loop.

  Args:
    cid (str): Check id.
    abi (list[Record]): The daemon's ``python_abi`` records, oldest first.

  Returns:
    Finding: Fail when a free-threaded process (``Py_GIL_DISABLED=1``)
    loaded ``python`` or no psycopg (``absent``), warn for those on a GIL
    process, pass for ``c`` / ``binary``; n/a without a ``python_abi``
    line or when the line predates the ``psycopg_impl`` token.

  Examples:
    >>> psycopg_impl_finding("X", []).severity
    'n/a'
  """
  if not abi:
    return finding(cid, "n/a", "no python_abi line (logged once per boot)")
  last = abi[-1]
  impl = last.tokens.get("psycopg_impl")
  if impl is None:
    return finding(
      cid,
      "n/a",
      "python_abi has no psycopg_impl= (older image)",
      evidence=[last],
    )
  if impl in ("c", "binary"):
    return finding(cid, "info", f"psycopg_impl={impl}", evidence=[last])
  ft = last.tokens.get("Py_GIL_DISABLED") == "1"
  return finding(
    cid,
    "fail" if ft else "warn",
    f"psycopg_impl={impl} on {last.tokens.get('executable')}: the"
    " psycopg C implementation is not loaded",
    expected="c",
    actual=impl,
    evidence=[last],
  )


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
  return DEPLOY_KINDS.get(kind, TIERS)


def select_checks(checks: Iterable[CheckSpec], tier: str) -> list[CheckSpec]:
  """Return the checks a tier runs, in report order.

  Args:
    checks (Iterable[CheckSpec]): The daemon's checks.
    tier (str): ``t0``, ``t1`` or ``t2``.

  Returns:
    list[CheckSpec]: Selected checks.

  Examples:
    >>> spec = CheckSpec("X", ("t1",), lambda ctx: [])
    >>> select_checks([spec], "t0")
    []
  """
  return [spec for spec in checks if tier in spec.tiers]


def selected_ids(specs: Iterable[CheckSpec]) -> list[str]:
  """Return the check ids a run evaluates, ``sub_ids`` expanded.

  Args:
    specs (Iterable[CheckSpec]): Selected checks.

  Returns:
    list[str]: Ids for ``registry.required_components``.

  Examples:
    >>> selected_ids([CheckSpec("I", ("t0",), lambda c: [], ("I-A", "I-B"))])
    ['I-A', 'I-B']
  """
  out: list[str] = []
  for spec in specs:
    out.extend(spec.sub_ids or (spec.id,))
  return out


def run_checks(
  ctx: TierContext, specs: Iterable[CheckSpec], profile: DaemonProfile
) -> list[Finding]:
  """Run checks; a check that raises becomes a harness fail finding.

  Args:
    ctx (TierContext): Tier inputs.
    specs (Iterable[CheckSpec]): Checks to run.
    profile (DaemonProfile): Daemon (id prefix, registry for ``covers``).

  Returns:
    list[Finding]: Every finding, in check order, each check's recorded
    ``ctx.margins`` after its own findings; a raising check gives
    ``<PREFIX>-HARNESS-CHECK-<check id without prefix>``.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> p = NS(id_prefix="D", registry=())
    >>> spec = CheckSpec("D-X", ("t0",), lambda ctx: 1 / 0)
    >>> [f.id for f in run_checks(None, [spec], p)]
    ['D-HARNESS-CHECK-X']
  """
  out: list[Finding] = []
  for spec in specs:
    try:
      out.extend(spec.fn(ctx))
    except Exception as exc:
      out.append(
        Finding(
          f"{profile.id_prefix}-HARNESS-CHECK-"
          + spec.id.removeprefix(f"{profile.id_prefix}-"),
          "fail",
          "harness",
          "real-data",
          message=f"check {spec.id} raised {type(exc).__name__}: {exc}",
          covers=components_for_check(spec.id, profile),
        )
      )
    if ctx is not None:
      out.extend(ctx.margins.values())
      ctx.margins.clear()
  return out

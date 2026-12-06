"""Component registry types, coverage gate, known issues, acknowledgements.

Every component of a daemon (each thread role, job kind, stage and
subsystem) is one ``Component`` row of its profile's ``registry`` naming
the check ids that watch its progress, stalls and incorrect behavior, or an
``n/a:`` reason. Check functions put the component names they evaluated
into ``Finding.covers``; the coverage gate turns a component that a run's
selected checks should have evaluated but did not into
``<PREFIX>-COVERAGE-<component>``:

- a harness ``fail`` (exit 3) by default;
- ``skipped`` (tag ``too-early``) when the daemon could not have emitted
  the signal yet in this tier's window (the reason says why);
- checks the deploy kind schedules at no tier are listed in one ``info``
  finding ``<PREFIX>-COVERAGE-NOT-SCHEDULED`` (tag ``not-scheduled``).

``n/a`` and ``skipped`` findings count as evaluated.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  NA_PREFIX (str): Prefix of an n/a reason in a progress/stall/incorrect
    field.
  KNOWN_ISSUE_TAG (str): Tag on a downgraded finding.
  KNOWN_ISSUE_EXPIRED_TAG (str): Tag on a matching finding past expiry.
  ACKNOWLEDGED_TAG (str): Tag on a finding whose items are all
    acknowledged.
  ACKNOWLEDGED_EXPIRED_TAG (str): Tag on a finding with an acknowledgement
    past its expiry.
  TOO_EARLY_TAG (str): Tag on a coverage finding for a component the
    daemon could not have shown yet.
  NOT_SCHEDULED_TAG (str): Tag on the not-scheduled coverage finding.
  _ACK_FIELDS (tuple[str, ...]): Keys every acknowledge-list item holds.
  _ID_JUNK_RE (re.Pattern[str]): Characters a finding id cannot hold.
  Checks (type): A component field: check ids, or an ``n/a:`` reason.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from site_smoke.finding import Finding

if TYPE_CHECKING:
  from smoke_core.profile import DaemonProfile

NA_PREFIX = "n/a: "
KNOWN_ISSUE_TAG = "known-issue"
KNOWN_ISSUE_EXPIRED_TAG = "known-issue-expired"
ACKNOWLEDGED_TAG = "acknowledged"
ACKNOWLEDGED_EXPIRED_TAG = "acknowledged-expired"
TOO_EARLY_TAG = "too-early"
NOT_SCHEDULED_TAG = "not-scheduled"
_ACK_FIELDS = ("host", "finding_id", "item", "reason", "expires")
_ID_JUNK_RE = re.compile(r"[^A-Z0-9-]+")

Checks = tuple[str, ...] | str


@dataclass(frozen=True)
class Component:
  """One daemon component and the checks that watch it.

  Attributes:
    name (str): ``<kind prefix>:<name>`` (``role:main``, ``stage:seal``,
      ``kind:append``, ``subsystem:quarantine``).
    kind (str): Component kind (the daemon's registry lists its kinds).
    progress (tuple[str, ...] | str): Check ids that show progress, or an
      ``n/a:`` reason.
    stall (tuple[str, ...] | str): Check ids that detect a stall, or an
      ``n/a:`` reason.
    incorrect (tuple[str, ...] | str): Check ids that detect incorrect
      behavior, or an ``n/a:`` reason.
    log_patterns (tuple[str, ...]): Regexes that attribute an ERROR/WARN
      line to this component (subsystems; roles match by log prefix).
    fail_patterns (tuple[str, ...]): Regexes of lines that fail the
      daemon's component-error check (whatever their level).
  """

  name: str
  kind: str
  progress: Checks
  stall: Checks
  incorrect: Checks
  log_patterns: tuple[str, ...] = ()
  fail_patterns: tuple[str, ...] = ()
  _log_res: tuple[re.Pattern[str], ...] = field(
    init=False, repr=False, compare=False
  )
  _fail_res: tuple[re.Pattern[str], ...] = field(
    init=False, repr=False, compare=False
  )

  def __post_init__(self) -> None:
    """Compile the log and fail patterns once (the dataclass is frozen).

    Returns:
      None

    Examples:
      >>> Component("role:x", "role", (), (), (), ("a",))._log_res[0].pattern
      'a'
    """
    object.__setattr__(
      self, "_log_res", tuple(re.compile(p) for p in self.log_patterns)
    )
    object.__setattr__(
      self, "_fail_res", tuple(re.compile(p) for p in self.fail_patterns)
    )

  @property
  def check_ids(self) -> tuple[str, ...]:
    """Return every check id the component names, without duplicates.

    Returns:
      tuple[str, ...]: Ids from ``progress``, ``stall`` and ``incorrect``
      in that order (n/a reasons skipped).

    Examples:
      >>> Component("k:x", "job_kind", ("A",), "n/a: q", ("A", "B")).check_ids
      ('A', 'B')
    """
    out: list[str] = []
    for value in (self.progress, self.stall, self.incorrect):
      if isinstance(value, tuple):
        out.extend(c for c in value if c not in out)
    return tuple(out)

  @property
  def finding_suffix(self) -> str:
    """Return the name as a finding id suffix (``ROLE-MAIN``).

    Returns:
      str: ``normalize_id(name)``.

    Examples:
      >>> Component("stage:raw_delete", "stage", (), (), ()).finding_suffix
      'STAGE-RAW-DELETE'
    """
    return normalize_id(self.name)

  def matches_line(self, message: str) -> bool:
    """Return True when a ``log_patterns`` regex finds ``message``.

    Args:
      message (str): Log message.

    Returns:
      bool: True on a match.

    Examples:
      >>> Component(
      ...   "s:q", "subsystem", (), (), (), ("Quarantined",)
      ... ).matches_line("Quarantined x")
      True
    """
    return any(p.search(message) for p in self._log_res)

  def is_fail_line(self, message: str) -> bool:
    """Return True when ``message`` is a fail-grade line of the component.

    Args:
      message (str): Log message.

    Returns:
      bool: True on a ``fail_patterns`` match.

    Examples:
      >>> Component(
      ...   "role:s", "role", (), (), (), fail_patterns=("failed",)
      ... ).is_fail_line("Seal failed day=x")
      True
    """
    return any(p.search(message) for p in self._fail_res)


@dataclass(frozen=True)
class KnownIssue:
  """A tracked problem whose findings are info until an expiry date.

  Attributes:
    id (str): Short UPPER-KEBAB name.
    finding_prefixes (tuple[str, ...]): Finding ids (or id prefixes) it
      may downgrade.
    signature (str): Regex that must match the finding's message or
      ``body_excerpt`` (the evidence lines).
    reason (str): Why it is accepted and where it is tracked.
    expires (date): Last day the downgrade applies.
  """

  id: str
  finding_prefixes: tuple[str, ...]
  signature: str
  reason: str
  expires: date


@dataclass(frozen=True)
class Acknowledgement:
  """One pre-existing operator-action item a host's smoke reports as info.

  Unlike ``KnownIssue`` (a log signature on every host), it names one item
  of one finding on one host, so a new item of the same finding still
  fails.

  Attributes:
    host (str): Short host name (``hpcperfstats01``).
    finding_id (str): Exact finding id (``SYNC-INTEGRITY``).
    item (str): One entry of the finding's ``actual`` list: the string
      itself, or a row's ``day``.
    reason (str): Why it is accepted and what clears it.
    expires (date): Last day the acknowledgement applies.
  """

  host: str
  finding_id: str
  item: str
  reason: str
  expires: date


def normalize_id(text: str) -> str:
  """Turn a name into an UPPER-KEBAB finding id part.

  Args:
    text (str): Role, stage, component or queue name.

  Returns:
    str: Uppercase with every run of other characters replaced by ``-``.

  Examples:
    >>> normalize_id("sidecar-persist-zero_host_ingest_mark")
    'SIDECAR-PERSIST-ZERO-HOST-INGEST-MARK'
  """
  return _ID_JUNK_RE.sub("-", text.upper()).strip("-")


def components_for_check(check_id: str, profile: DaemonProfile) -> list[str]:
  """Return the names of the profile's components that name ``check_id``.

  Args:
    check_id (str): Check or finding id.
    profile (DaemonProfile): Daemon whose registry is searched.

  Returns:
    list[str]: Component names in registry order.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> p = NS(registry=(Component("role:main", "role", ("A",), (), ()),))
    >>> components_for_check("A", p)
    ['role:main']
  """
  return [c.name for c in profile.registry if check_id in c.check_ids]


def attach_covers(findings: Iterable[Finding], profile: DaemonProfile) -> None:
  """Fill empty ``covers`` from the registry (components naming the id).

  Args:
    findings (Iterable[Finding]): Findings to update in place.
    profile (DaemonProfile): Daemon whose registry is used.

  Returns:
    None

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> p = NS(registry=(Component("role:main", "role", ("X",), (), ()),))
    >>> f = Finding("X", "info", "deploy", "deploy-skew")
    >>> attach_covers([f], p)
    >>> f.covers
    ['role:main']
  """
  for f in findings:
    if not f.covers:
      f.covers = components_for_check(f.id, profile)


def required_components(
  selected_checks: Iterable[str], profile: DaemonProfile
) -> list[str]:
  """Return components that at least one selected check evaluates.

  Args:
    selected_checks (Iterable[str]): Check ids run this tier (expanded
      sub-check ids included).
    profile (DaemonProfile): Daemon whose registry is used.

  Returns:
    list[str]: Component names in registry order.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> p = NS(registry=(Component("role:main", "role", ("X",), (), ()),))
    >>> required_components(["X", "Y"], p)
    ['role:main']
  """
  chosen = set(selected_checks)
  return [c.name for c in profile.registry if chosen.intersection(c.check_ids)]


def coverage_findings(
  findings: Iterable[Finding],
  required: Iterable[str],
  profile: DaemonProfile,
  *,
  too_early: Mapping[str, str] | None = None,
  not_scheduled: Iterable[str] = (),
  deploy_kind: str = "full",
) -> list[Finding]:
  """Grade component coverage: silent, too-early and not-scheduled.

  Args:
    findings (Iterable[Finding]): Every finding of the run (any severity,
      ``n/a`` and ``skipped`` included).
    required (Iterable[str]): Components the run's checks should cover.
    profile (DaemonProfile): Daemon (id prefix, registry).
    too_early (Mapping[str, str] | None): Component name to the reason the
      daemon could not have shown it in this window yet (the tier started
      before the daemon could emit the signal).
    not_scheduled (Iterable[str]): Check ids the deploy kind runs at no
      tier.
    deploy_kind (str): Deploy kind named in the not-scheduled message.

  Returns:
    list[Finding]: Per required component no finding lists in ``covers``,
    ``<PREFIX>-COVERAGE-<component>``: harness ``fail``, or ``skipped``
    tagged ``too-early`` when ``too_early`` names it; plus, when
    ``not_scheduled`` is not empty, one ``info``
    ``<PREFIX>-COVERAGE-NOT-SCHEDULED`` tagged ``not-scheduled`` listing
    those checks and the components only they evaluate.

  Examples:
    >>> from types import SimpleNamespace as NS
    >>> p = NS(id_prefix="SYNC", registry=())
    >>> [f.id for f in coverage_findings([], ["role:main"], p)]
    ['SYNC-COVERAGE-ROLE-MAIN']
    >>> coverage_findings(
    ...   [], ["role:main"], p, too_early={"role:main": "no census yet"}
    ... )[0].severity
    'skipped'
  """
  early = too_early or {}
  required = list(required)
  covered = {name for f in findings for name in f.covers}
  out = []
  for name in required:
    if name in covered:
      continue
    reason = early.get(name)
    out.append(
      Finding(
        f"{profile.id_prefix}-COVERAGE-{normalize_id(name)}",
        "fail" if reason is None else "skipped",
        "harness",
        "real-data",
        message=(
          f"no check evaluated component {name} in this run"
          if reason is None
          else f"component {name} not shown yet: {reason}"
        ),
        expected="at least one finding (n/a and skipped count)",
        actual="none",
        covers=[name],
        tags=[] if reason is None else [TOO_EARLY_TAG],
      )
    )
  idle = list(not_scheduled)
  if idle:
    seen = set(required) | covered
    only = [n for n in required_components(idle, profile) if n not in seen]
    out.append(
      Finding(
        f"{profile.id_prefix}-COVERAGE-NOT-SCHEDULED",
        "info",
        "harness",
        "real-data",
        message=f"deploy kind {deploy_kind} runs {len(idle)} checks at no tier",
        actual={"checks": idle, "components": only},
        tags=[NOT_SCHEDULED_TAG],
      )
    )
  return out


def apply_known_issues(
  findings: Iterable[Finding],
  today: date,
  issues: tuple[KnownIssue, ...],
) -> list[Finding]:
  """Downgrade warn/fail findings that match an unexpired known issue.

  Args:
    findings (Iterable[Finding]): Findings of the run.
    today (date): Analysis date (UTC).
    issues (tuple[KnownIssue, ...]): Known issues to apply
      (``DaemonProfile.known_issues``).

  Returns:
    list[Finding]: Same order; a matching finding becomes ``info`` tagged
    ``KNOWN_ISSUE_TAG`` until ``expires`` and keeps its severity tagged
    ``KNOWN_ISSUE_EXPIRED_TAG`` after it.

  Examples:
    >>> issue = KnownIssue(
    ...   "CODON", ("SYNC-CODON",), "codon", "tracked", date(2027, 1, 31)
    ... )
    >>> f = Finding(
    ...   "SYNC-CODON",
    ...   "warn",
    ...   "data",
    ...   "real-data",
    ...   message="codon parse_file failed n=3",
    ... )
    >>> apply_known_issues([f], date(2026, 12, 1), (issue,))[0].severity
    'info'
  """
  out: list[Finding] = []
  for f in findings:
    issue = next(
      (
        i
        for i in issues
        if f.severity in ("warn", "fail")
        and f.id.startswith(i.finding_prefixes)
        and re.search(i.signature, f"{f.message}\n{f.body_excerpt or ''}")
      ),
      None,
    )
    if issue is None:
      out.append(f)
    elif today <= issue.expires:
      out.append(
        replace(
          f,
          severity="info",
          message=f"{f.message} (known issue {issue.id} until"
          f" {issue.expires.isoformat()}: {issue.reason})",
          tags=[*f.tags, KNOWN_ISSUE_TAG],
        )
      )
    else:
      out.append(replace(f, tags=[*f.tags, KNOWN_ISSUE_EXPIRED_TAG]))
  return out


def load_acknowledged(path: Path) -> tuple[Acknowledgement, ...]:
  """Read and validate an acknowledge list.

  Args:
    path (Path): ``{"schema_version": 1, "items": [...]}`` document; each
      item holds every ``_ACK_FIELDS`` key, ``expires`` as ``YYYY-MM-DD``
      and a non-blank ``reason``.

  Returns:
    tuple[Acknowledgement, ...]: Items in file order.

  Raises:
    ValueError: The file is unreadable, not that shape, or an item is
      incomplete; the message starts with ``acknowledged``.

  Examples:
    >>> load_acknowledged(Path("/nonexistent.json"))  # doctest: +ELLIPSIS
    Traceback (most recent call last):
    ...
    ValueError: acknowledged list /nonexistent.json: ...
  """
  try:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("schema_version") != 1:
      raise ValueError("expected schema_version 1")
    acks = []
    for item in doc["items"]:
      missing = [k for k in _ACK_FIELDS if not str(item.get(k, "")).strip()]
      if missing:
        raise ValueError(f"item {item} lacks {', '.join(missing)}")
      acks.append(
        Acknowledgement(
          **{k: item[k] for k in _ACK_FIELDS[:4]},
          expires=date.fromisoformat(item["expires"]),
        )
      )
  except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
    raise ValueError(f"acknowledged list {path}: {exc}") from exc
  return tuple(acks)


def apply_acknowledged(
  findings: Iterable[Finding],
  host: str | None,
  today: date,
  acks: tuple[Acknowledgement, ...],
) -> list[Finding]:
  """Report acknowledged items of warn/fail findings as acknowledged.

  An item is a string entry of ``actual`` or a row's ``day``. A finding
  whose every item has an unexpired acknowledgement for ``host`` becomes
  ``info`` tagged ``ACKNOWLEDGED_TAG``; one with other items keeps its
  severity with ``actual`` narrowed to those. An expired acknowledgement
  counts as none and tags the finding ``ACKNOWLEDGED_EXPIRED_TAG``. The
  message lists each acknowledged item with its expiry and reason.

  Args:
    findings (Iterable[Finding]): Findings of the run.
    host (str | None): This host's name (a domain suffix is dropped);
      None applies nothing.
    today (date): Analysis date (UTC).
    acks (tuple[Acknowledgement, ...]): ``load_acknowledged()`` result.

  Returns:
    list[Finding]: Same order.

  Examples:
    >>> ack = Acknowledgement("h", "X", "d1", "why", date(2027, 1, 1))
    >>> f = Finding("X", "fail", "data", "real-data", actual=["d1"])
    >>> apply_acknowledged([f], "h.example", date(2026, 12, 2), (ack,))[
    ...   0
    ... ].severity
    'info'
  """
  short = (host or "").split(".")[0]
  out: list[Finding] = []
  for f in findings:
    mine = {a.item: a for a in acks if a.host == short and a.finding_id == f.id}
    items = f.actual if isinstance(f.actual, list) else []
    keys = [i.get("day") if isinstance(i, dict) else i for i in items]
    if f.severity not in ("warn", "fail") or not mine.keys() & set(keys):
      out.append(f)
      continue
    live = {k: a for k, a in mine.items() if k in keys and today <= a.expires}
    rest = [i for i, k in zip(items, keys, strict=True) if k not in live]
    noted = "; ".join(
      f"{k} until {a.expires.isoformat()}: {a.reason}" for k, a in live.items()
    )
    tags = list(f.tags)
    if len(live) < len(mine.keys() & set(keys)):
      tags.append(ACKNOWLEDGED_EXPIRED_TAG)
    if not live:
      out.append(replace(f, tags=tags))
    elif rest:
      out.append(
        replace(
          f,
          actual=rest,
          message=f"{f.message} (acknowledged: {noted})",
          tags=tags,
        )
      )
    else:
      out.append(
        replace(
          f,
          severity="info",
          message=f"{f.message} (acknowledged: {noted})",
          tags=[*tags, ACKNOWLEDGED_TAG],
        )
      )
  return out

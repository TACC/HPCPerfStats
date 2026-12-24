"""Group C tier checks: pure functions of one tier's log, facts and baseline.

Every check takes a ``TierContext`` and returns at least one
``site_smoke.finding.Finding``. A check reads its Group E indicator when
the window has it and its documented fallback otherwise; missing input is
``skipped`` (exit 1, never a pass) or ``n/a`` with the reason. A pass is
severity ``info`` tagged ``pass``. Multi-item checks
(``SYNC-COORD-IDLE-<role>``, ``SYNC-STAGE-STUCK-<stage>``, ...) emit one
finding per bad item plus one aggregate finding whose ``covers`` lists the
components they evaluated; findings left without ``covers`` get the
registry's components for their id (``smoke_core.registry.attach_covers``).

``CHECKS`` lists every check with the tiers that run it; the shared driver
(``smoke_core.checks.select_checks``) picks a tier's checks. The
``TierContext`` here extends ``smoke_core.checks.TierContext`` with the
sync_timedb views (Group E indicators, queues, seal-quiet days).

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  T12 (tuple[str, ...]): T1 and T2.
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
  SPACE_ALERT_KINDS (tuple[str, ...]): ``ACTION_REQUIRED`` kinds that
    ``SYNC-SPACE-FORECAST`` grades (mirror of
    ``archive_space_forecast.ARCHIVE_SPACE_ALERT_KINDS``).
  HANDLED_ELSEWHERE (frozenset[str]): Signature ids whose lines other
    checks grade (kept out of ``SYNC-COMPONENT-ERROR``).
  DEAD_END_BAD_RE (re.Pattern[str]): Dead-end snapshot ERROR / report mode.
  DISCOVER_LIVE_RE (re.Pattern[str]): A discover pass result line, or a
    walk ``progress`` line with ``discover=`` or ``skip_complete=``.
  WRITE_BEHIND_ERR_RE (re.Pattern[str]): E9 write-behind failure ERROR.
  REAPED_RE (re.Pattern[str]): ``reaped kind= count=`` line.
  _SIZE_RE (re.Pattern[str]): A census byte size (``5.5T``, ``10.0G``).
  SIG (dict[str, Signature]): ``signatures.SIGNATURES`` by id.
  CHECKS (tuple[CheckSpec, ...]): Every check in report order.
  CHECK_IDS (tuple[str, ...]): Every check id.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from functools import cached_property
from typing import Any

from site_smoke.finding import Finding
from smoke_core import checks as core
from smoke_core.checks import (
  CheckSpec,
  finding,
  kv_list,
  num,
  pair,
  section,
  section_why,
  too_few,
  ts,
)
from smoke_core.logparse import Record
from smoke_core.registry import components_for_check, normalize_id
from smoke_core.signature import TIERS

from sync_smoke import components as C
from sync_smoke.invariants import (
  INVARIANT_IDS,
  InvariantContext,
  check_invariants,
)
from sync_smoke.profile import PROFILE
from sync_smoke.signatures import SD, SIGNATURES, VD, Signature

T12 = ("t1", "t2")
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
SPACE_ALERT_KINDS = ("archive_data_loss_near", "sealed_archive_full")
HANDLED_ELSEWHERE = frozenset(
  {
    "CODON-PARSE-FAILED",
    "ACTION-REQUIRED",
    "DAY-CLOSE-STALLED",
    "SEAL-GUARD-MERGE",
    "SEAL-ZST-EXCEEDS-TAR",
    "TAR-KEY-COLLISION",
    "APPEND-SMALLER-COPY",
    *ACTION_SOURCES,
    *(s.id for s in SIGNATURES if s.kind == "forbidden"),
  }
)
DEAD_END_BAD_RE = re.compile(
  r"dead_end migration snapshot failed|migrations run in report mode"
)
WRITE_BEHIND_ERR_RE = re.compile(r"write-behind write failed name=(\S+)")
REAPED_RE = re.compile(r"queue_orchestrator reaped kind=\S+ count=(\d+)")
SIG: dict[str, Signature] = {s.id: s for s in SIGNATURES}
DISCOVER_LIVE_RE = re.compile(
  rf"\bdiscover seen=|{SIG['PROGRESS-DAY'].regex}"
  r" .*\b(?:discover|skip_complete)="
)


class TierContext(core.TierContext):
  """``smoke_core.checks.TierContext`` plus the sync_timedb window views.

  The shared base holds the tier inputs and the record views (by kind, by
  signature, census, status, ``boot_ready`` tokens, window start, census
  baseline); this class adds the Group E indicators, the log gap at the
  window start, queue movement, busy job kinds and seal-quiet days.
  """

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
      for a, b in itertools.pairwise(after)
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
  def progressing_stage(self) -> tuple[str, str, float] | None:
    """Return the day-close stage the newest census shows still advancing.

    Returns:
      tuple[str, str, float] | None: Day, stage and age of the newest E7
      ``dc_stage`` whose idle time is at most ``STAGE_IDLE_FAIL_S`` (a
      stage past it is ``SYNC-STAGE-STUCK``'s fail), or None.

    Examples:
      >>> ctx(records=[]).progressing_stage is None  # doctest: +SKIP
      True
    """
    rows = [r for r in self.census if "dc_stage" in r.tokens]
    parsed = _parse_dc_stage(rows[-1].tokens["dc_stage"]) if rows else None
    if parsed is None or parsed[3] > C.STAGE_IDLE_FAIL_S:
      return None
    return parsed[0], parsed[1], parsed[2]

  @cached_property
  def seal_quiet_days(self) -> tuple[int | None, str]:
    """Return how many open days may seal (seal-quiet), and the source.

    Returns:
      tuple[int | None, str]: E4 ``days_seal_quiet`` of the newest status,
      else the facts ``days_open`` days absent from ``seal_wait.waiting``;
      ``(None, reason)`` when neither is known.

    Examples:
      >>> ctx(records=[], facts=None).seal_quiet_days  # doctest: +SKIP
      (None, 'no E4 days_seal_quiet and no facts seal_wait')
    """
    for r in reversed(self.status):
      n = num(r.tokens.get("days_seal_quiet"))
      if n is not None:
        return int(n), "E4 days_seal_quiet"
    days = facts_seal_quiet_open_days(self.facts)
    if days is not None:
      return len(days), "facts days_open not in seal_wait"
    return None, "no E4 days_seal_quiet and no facts seal_wait"


def facts_seal_quiet_open_days(facts: dict | None) -> list[str] | None:
  """Return the facts' open days that pass the seal quiet rule.

  Args:
    facts (dict | None): Facts document.

  Returns:
    list[str] | None: ``daily_archive.days_open`` not in
    ``seal_wait.waiting``; None when either section is missing or skipped.

  Examples:
    >>> facts_seal_quiet_open_days(
    ...   {
    ...     "daily_archive": {"days_open": ["2026-01-01", "2026-01-02"]},
    ...     "seal_wait": {"waiting": {"2026-01-02": "quiet_wait"}},
    ...   }
    ... )
    ['2026-01-01']
  """
  daily = section(facts, "daily_archive")
  wait = section(facts, "seal_wait")
  if daily is None or wait is None:
    return None
  waiting = wait.get("waiting") or {}
  return [d for d in daily.get("days_open") or [] if d not in waiting]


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
  covers = [c for c in components_for_check(cid, PROFILE) if c not in skip]
  return finding(cid, severity, message, covers=covers, **kw)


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
  ctx.margin(cid, "BOOT_IDLE_FAIL_S", idle, C.BOOT_IDLE_FAIL_S)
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
  """``SYNC-T1-DAYCLOSE-CADENCE``: seal-quiet days complete.

  Source: E3 ``total_day_complete`` advance; fallback the window's
  ``progress day= complete=``. Only ``yielded=`` / ``incomplete_raw=``
  activity warns; no day_close activity at all fails, unless a day-close
  stage is still advancing (``progressing_stage``; a multi-TB seal runs
  for hours, and ``SYNC-STAGE-STUCK`` grades a stage that stops).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding.

  Examples:
    >>> check_dayclose_cadence(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-T1-DAYCLOSE-CADENCE"
  eligible, why = ctx.seal_quiet_days
  if eligible == 0:
    return [finding(cid, "n/a", f"no seal-quiet open days ({why})")]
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
  actual = {"completed": done, "cycled": activity, "seal_quiet": eligible}
  if done > 0:
    return [
      finding(cid, "info", f"{done:g} days completed ({source})", actual=actual)
    ]
  if eligible is None:
    return [finding(cid, "skipped", f"no completions and {why}", actual=actual)]
  if running := _running_stage_info(
    ctx, cid, "no day completed yet", actual, source
  ):
    return running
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
      f"{eligible} seal-quiet days and no day_close activity ({source})",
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


def check_archive_drain(ctx: TierContext) -> list[Finding]:
  """``SYNC-ARCHIVE-DRAIN``: seal-quiet open daily tars fall between tiers.

  Only a seal-quiet day (``sync_seal_quiet_hours`` without an append and
  no ingest/append work held) can seal, so other open tars are not counted
  (E4 ``days_seal_quiet``, else the facts ``days_open`` absent from
  ``seal_wait.waiting``, the previous tier judged by its own facts).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn when not falling; n/a when no open day is
    seal-quiet.

  Examples:
    >>> check_archive_drain(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-ARCHIVE-DRAIN"
  cur, source = ctx.seal_quiet_days
  if cur is None:
    return [finding(cid, "skipped", source)]
  if cur == 0:
    return [finding(cid, "n/a", f"no seal-quiet open daily tar ({source})")]
  if source.startswith("E4"):
    last = ((ctx.prev_summary or {}).get("last_status") or {}).get("tokens")
    prev = num((last or {}).get("days_seal_quiet"))
  else:
    before = facts_seal_quiet_open_days(ctx.prev_facts)
    prev = None if before is None else len(before)
  if prev is None:
    return [finding(cid, "skipped", f"no previous tier value ({source})")]
  actual = {"previous": prev, "current": cur}
  if cur < prev:
    return [
      finding(
        cid,
        "info",
        f"seal-quiet open tars {prev:g} -> {cur:g}",
        actual=actual,
      )
    ]
  if running := _running_stage_info(
    ctx, cid, f"seal-quiet open tars {prev:g} -> {cur:g}", actual, source
  ):
    return running
  return [
    finding(
      cid,
      "warn",
      f"seal-quiet open tars not falling: {prev:g} -> {cur:g} ({source})",
      actual=actual,
    )
  ]


def _running_stage_info(
  ctx: TierContext, cid: str, what: str, actual: dict, source: str
) -> list[Finding] | None:
  """Grade a day-close shortfall info while a stage is still advancing.

  A multi-TB seal holds its day-close slot for hours (hpcperfstats03
  2026-12-18: 2026-12-15 for 10198 s, hpcperfstats02: 2026-11-25 for 5 h),
  so a tier inside it sees no completion; ``SYNC-STAGE-STUCK`` grades a
  stage that stops advancing.

  Args:
    ctx (TierContext): Tier inputs.
    cid (str): Check id.
    what (str): The shortfall, opening the message.
    actual (dict): The check's ``actual``.
    source (str): Where the counts came from.

  Returns:
    list[Finding] | None: One info finding naming the running stage, or
    None when no stage is advancing.

  Examples:
    >>> _running_stage_info(
    ...   ctx(records=[]), "X", "w", {}, "s"
    ... )  # doctest: +SKIP
  """
  if (running := ctx.progressing_stage) is None:
    return None
  day, stage, age = running
  return [
    finding(
      cid,
      "info",
      f"{what}; {day} is in stage {stage} for {age:g}s and still advancing"
      f" ({source})",
      actual={**actual, "running": f"{day}:{stage}"},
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
  ctx.margin(cid, "FREE_SPACE_WARN_PCT", pct, C.FREE_SPACE_WARN_PCT, below=True)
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
    if kind is not None and kind not in SPACE_ALERT_KINDS:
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
  ctx.margin(cid, "CENSUS_ALIVE_FAIL_S", worst, limit)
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
    fid = f"{cid}-{normalize_id(comp.removeprefix('role:'))}"
    ctx.margin(fid, "COORD_IDLE_FAIL_S", latest, C.COORD_IDLE_FAIL_S)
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
      fid = f"{cid}-{normalize_id(stage)}"
      kw = {"covers": [f"stage:{stage}"], "evidence": rows[-1:]}
      ctx.margin(fid, "STAGE_IDLE_FAIL_S", idle, C.STAGE_IDLE_FAIL_S)
      ctx.margin(fid, "STAGE_AGE_WARN_S", age, C.STAGE_AGE_WARN_S)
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
            f"{cid}-{normalize_id(stage)}",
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
    q (str): ``populate`` or ``sealed_map``.

  Returns:
    float | None: Pending populate jobs or the sealed map queue.

  Examples:
    >>> _e7_queue({"populate_q": "1/2"}, "populate")
    1.0
  """
  if not tokens:
    return None
  if q == "populate":
    return num((tokens.get("populate_q") or "").split("/")[0])
  return num(tokens.get("sealed_map_q"))


def check_queue_not_draining(ctx: TierContext) -> list[Finding]:
  """``SYNC-QUEUE-NOT-DRAINING-<queue>``: work queues fall between tiers.

  Source: E7 ``populate_q`` pending and ``sealed_map_q``, newest census vs
  the baseline census. Dead letters grade the facts ``dead_letters.overdue``
  (live entries past ``readmit_at``, not parked, not readmitted since) vs
  the previous tier's facts: entries in cooldown or parked are waiting by
  design, and terminal ones belong to ``DEAD-LETTER-TERMINAL``.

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
    fid = f"{cid}-{normalize_id(q)}"
    if q == "dead_letter":
      prev_dl = (
        None if ctx.restarted else section(ctx.prev_facts, "dead_letters")
      )
      cur = num((section(ctx.facts, "dead_letters") or {}).get("overdue"))
      prev = num((prev_dl or {}).get("overdue"))
      source = "facts dead_letters overdue"
    else:
      cur = _e7_queue(newest, q)
      prev = _e7_queue(ctx.baseline_census, q)
      source = "E7 census"
    if cur is None:
      out.append(finding(fid, "n/a", f"no {source} for {q}", covers=[comp]))
    elif cur == 0:
      empty = "no overdue entry" if q == "dead_letter" else "queue empty"
      out.append(finding(fid, "info", f"{q} {empty}", covers=[comp]))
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


def _owed_since(rows: list[Record], name: str) -> float:
  """Return when ``name``'s owed age last rose from a reset.

  Walks the census lines back from the newest while ``name``'s E7 persist
  age does not drop going forward; a drop is a completed write.

  Args:
    rows (list[Record]): Census lines with a ``persist`` token, in order.
    name (str): Writer name.

  Returns:
    float: Timestamp of the oldest line of the trailing non-decreasing run.

  Examples:
    >>> from smoke_core.logparse import parse_line
    >>> rows = [
    ...   parse_line(f"1970-01-01T00:0{m}:00Z census persist=w:{a}", ())
    ...   for m, a in ((1, 170), (2, 10), (3, 70))
    ... ]
    >>> _owed_since(rows, "w")
    120.0
  """
  start, later = ts(rows[-1]), float("inf")
  for r in reversed(rows):
    ages = dict(
      item.split(":")[:2]
      for item in r.tokens["persist"].split(",")
      if ":" in item
    )
    age = num(ages.get(name))
    if age is None or age > later:
      break
    start, later = ts(r), age
  return start


def check_persist(ctx: TierContext) -> list[Finding]:
  """``SYNC-PERSIST-<name>``: write-behind writers keep succeeding.

  Source: E7 ``persist=<name>:<age_s>[:err]``, where ``age_s`` is how
  long a write has been owed (fail on ``:err``; warn while queues change
  when the age is above ``PERSIST_STALL_S`` and has risen without a reset
  over census lines spanning more than ``PERSIST_STALL_S``, since the age
  is a sawtooth that peaks near the write interval plus two write
  durations under continuous marking) and the E9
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
      f"{cid}-{normalize_id(name)}",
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
      fid = f"{cid}-{normalize_id(name)}"
      if ctx.queues_changing:
        ctx.margin(fid, "PERSIST_STALL_S", age, C.PERSIST_STALL_S)
      if len(parts) > 2:
        bad[name] = finding(fid, "fail", f"{name} last write failed", **kw)
      elif (
        age is not None
        and age > C.PERSIST_STALL_S
        and ctx.queues_changing
        and ts(rows[-1]) - _owed_since(rows, name) > C.PERSIST_STALL_S
      ):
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
  <unchecked>/<oldest_age_s>`` for the unchecked count when the facts
  have none. The sweep never rechecks an ok day of unchanged identity, so
  the oldest check age tracks the census start, not the backlog; the
  warn grades how long the longest-waiting unchecked ``.tar.zst`` has
  waited since it was sealed (facts ``oldest_unchecked_mtime``). Without
  that the wait is unknown and the unchecked count is reported as info.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail per ``operator_restore_needed`` day list, info on
    ``reseal_from_tar``, warn when an unchecked sealed day has waited
    over ``INTEGRITY_UNCHECKED_WAIT_WARN_S``, else a pass.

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
  unchecked = wait = None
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
    sealed = num(sec.get("oldest_unchecked_mtime"))
    collected = num((ctx.facts or {}).get("collected_at"))
    if sealed is not None and collected is not None:
      wait = collected - sealed
  if e7 is not None and unchecked is None:
    parts = e7.split("/")
    if len(parts) == 4:
      unchecked = num(parts[2])
  if unchecked:
    ctx.margin(
      cid,
      "INTEGRITY_UNCHECKED_WAIT_WARN_S",
      wait,
      C.INTEGRITY_UNCHECKED_WAIT_WARN_S,
    )
  if unchecked and wait is None:
    out.append(
      finding(
        cid,
        "info",
        f"{unchecked:g} sealed days unchecked, wait unknown"
        " (no oldest_unchecked_mtime in the facts)",
      )
    )
  elif unchecked and wait > C.INTEGRITY_UNCHECKED_WAIT_WARN_S:
    out.append(
      finding(
        cid,
        "warn",
        f"{unchecked:g} sealed days unchecked, oldest waiting"
        f" {wait:.0f}s since its seal",
      )
    )
  elif not any(f.severity in ("fail", "warn") for f in out):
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
    if not acked:
      ctx.margin(
        f"{cid}-{normalize_id(kind)}",
        "QUEUE_STALL_S",
        stop - start,
        C.QUEUE_STALL_S,
      )
    if (
      stop - start >= C.QUEUE_STALL_S
      and not acked
      and _completed_frozen(ctx, start, stop)
    ):
      out.append(
        finding(
          f"{cid}-{normalize_id(kind)}",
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
    seal-quiet days remain and no ``reconstruct_enq=`` /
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
  eligible, why = ctx.seal_quiet_days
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
        f"queues empty, {eligible} seal-quiet days and no reconstruct",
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
  first; a day that may go before older ones carries ``ahead=restored`` or
  ``ahead=sealed`` on its ``seal`` ``stage_enter``).
  Waiting runs from one refusal to the day's next refusal when no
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
    r
    for r in ctx.of_kind("stage_enter")
    if r.tokens.get("stage") == "seal" and "ahead" not in r.tokens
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


def check_seal_guard_merge(ctx: TierContext) -> list[Finding]:
  """``SYNC-SEAL-GUARD-MERGE``: a seal-guard refusal heals by its merge.

  ``WARNING seal guard: tar lacks existing zst members ... ->
  reconcile_merge`` routes the day to the union merge, so it is info when
  the same day later logs ``stage_exit ... stage=reconcile_merge
  result=ok`` in the window and warn otherwise.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding; n/a without a seal-guard line.

  Examples:
    >>> check_seal_guard_merge(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-SEAL-GUARD-MERGE"
  guards = ctx.with_sig("SEAL-GUARD-MERGE")
  if not guards:
    return [finding(cid, "n/a", "no seal guard refusal")]
  merged = [
    r
    for r in ctx.of_kind("stage_exit")
    if r.tokens.get("stage") == "reconcile_merge"
    and r.tokens.get("result") == "ok"
  ]
  open_days = sorted(
    {
      day
      for g in guards
      if (day := g.tokens.get("zst", "").rsplit("/", 1)[-1].split(".")[0])
      and not any(m.tokens.get("day") == day and ts(m) >= ts(g) for m in merged)
    }
  )
  if open_days:
    return [
      finding(
        cid,
        "warn",
        f"seal guard refused {len(open_days)} day(s) with no later"
        f" reconcile_merge result=ok: {', '.join(open_days[:5])}",
        evidence=guards[-1:],
      )
    ]
  return [
    finding(
      cid, "info", f"{len(guards)} seal guard refusal(s) healed by the merge"
    )
  ]


_EXIT_REASON_RE = re.compile(r" reason=(\S+)")


def check_seal_false_ok(ctx: TierContext) -> list[Finding]:
  """``SYNC-SEAL-FALSE-OK``: a stage said ok and the next one disproved it.

  ``seal result=ok`` followed by a failed post-seal parity, or
  ``reconcile_merge result=ok`` followed by a seal guard refusal, for one
  day. Once can be a transient read, so it warns; twice for one day fails.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding.

  Examples:
    >>> check_seal_false_ok(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-SEAL-FALSE-OK"
  said_ok: dict[tuple[str, str], bool] = {}
  hits: dict[str, list[Record]] = {}
  for r in ctx.of_kind("stage_exit"):
    day, stage = r.tokens.get("day", ""), r.tokens.get("stage", "")
    m = _EXIT_REASON_RE.search(r.message)
    reason = m[1] if m else ""
    result = r.tokens.get("result")
    if stage == "post_seal_verify":
      if said_ok.pop((day, "seal"), False) and result == "fail":
        hits.setdefault(day, []).append(r)
    elif stage == "seal":
      merged = said_ok.pop((day, "reconcile_merge"), False)
      if merged and reason == "seal_guard_merge":
        hits.setdefault(day, []).append(r)
      said_ok[day, stage] = (
        result == "ok" and reason != "deferred_raw_not_in_tar"
      )
    elif stage == "reconcile_merge":
      said_ok[day, stage] = result == "ok"
  if not hits:
    return [finding(cid, "info", "no stage reported a false ok")]
  worst = max(len(rows) for rows in hits.values())
  return [
    finding(
      cid,
      "fail" if worst > 1 else "warn",
      f"{len(hits)} day(s) logged a stage as ok that the next stage"
      f" disproved: {', '.join(sorted(hits)[:5])}",
      evidence=[rows[-1] for rows in hits.values()][:5],
    )
  ]


def check_seal_refused(ctx: TierContext) -> list[Finding]:
  """``SYNC-SEAL-REFUSED``: the sealed copy holds more bytes than the tar.

  Every key is covered, yet the ``.tar.zst`` byte sum is above the tar's:
  two stored names share one member key. Reported per day with both sums and
  the colliding names, for a fix case by case.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding.

  Examples:
    >>> check_seal_refused(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-SEAL-REFUSED"
  refused = SIG["SEAL-ZST-EXCEEDS-TAR"]
  rows = {
    refused.pattern.search(r.message)["day"]: r
    for r in ctx.with_sig(refused.id)
  }
  if not rows:
    return [finding(cid, "info", "no seal refused for its byte sum")]
  collisions = [r.message[:300] for r in ctx.with_sig("TAR-KEY-COLLISION")]
  actual = {}
  for day, r in sorted(rows.items())[:5]:
    m = refused.pattern.search(r.message)
    actual[day] = {
      "zst_bytes": int(m["zst_bytes"]),
      "tar_bytes": int(m["tar_bytes"]),
      "collisions": [c for c in collisions if f"/{day}.tar" in c][:5],
    }
  return [
    finding(
      cid,
      "warn",
      f"{len(rows)} day(s) cannot seal, their .tar.zst holds more bytes than"
      f" the .tar: {', '.join(sorted(rows)[:5])}",
      actual=actual,
      evidence=list(rows.values())[:5],
    )
  ]


def check_append_smaller_copy(ctx: TierContext) -> list[Finding]:
  """``SYNC-APPEND-SMALLER-COPY``: an archive already held a larger copy.

  Raw files only grow, so an append should never add a smaller copy than the
  archive holds; extraction takes the later copy, the smaller one.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding.

  Examples:
    >>> check_append_smaller_copy(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-APPEND-SMALLER-COPY"
  rows = ctx.with_sig("APPEND-SMALLER-COPY")
  if not rows:
    return [finding(cid, "info", "no append added a smaller copy")]
  return [
    finding(
      cid,
      "warn",
      f"{len(rows)} append(s) added a smaller copy than the archive holds",
      evidence=rows[-5:],
    )
  ]


def check_held_files(ctx: TierContext) -> list[Finding]:
  """``SYNC-HELD-FILES``: raw files that keep failing and hold their day.

  Nothing releases such a day by itself; each file is listed with what its
  diagnosis needs, including the last log line that names it with an error.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: One finding; ``skipped`` without the facts section.

  Examples:
    >>> check_held_files(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-HELD-FILES"
  sec = section(ctx.facts, "stuck_days")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "stuck_days"))]
  held = sec.get("held_files") or []
  if not held:
    return [finding(cid, "info", "no raw file keeps failing")]
  now = float((ctx.facts or {}).get("collected_at") or 0.0)
  shown = []
  for row in sorted(held, key=lambda r: r["first_recorded_at"] or now)[:20]:
    last = next(
      (
        r.message[:500]
        for r in reversed(ctx.records)
        if row["path"] in r.message and re.search(r"err|fail", r.message, re.I)
      ),
      None,
    )
    since = row["first_recorded_at"]
    shown.append(
      {
        **row,
        "held_h": None if since is None else round((now - since) / 3600.0, 1),
        "last_error_line": last,
      }
    )
  days = sorted({r["day"] for r in held if r["day"]})
  total = len(held) + int(sec.get("held_files_truncated") or 0)
  return [
    finding(
      cid,
      "warn",
      f"{total} raw file(s) keep failing for a retryable reason and hold"
      f" {len(days)} day(s): {', '.join(days[:10])}",
      expected="each file is fixed in code or made a proper dead letter",
      actual=shown,
    )
  ]


def stall_discover(ctx: TierContext) -> list[Finding]:
  """``SYNC-STALL-DISCOVER``: discover busy with no walk progress.

  A whole-archive walk prints ``discover seen=`` once per pass (about
  75 min on 215,022 files, hpcperfstats01 2026-12-21) and a
  ``queue_orchestrator progress day=`` line with ``discover=`` or
  ``skip_complete=`` as it goes; either counts as liveness
  (``reconstruct_enq``-only progress lines do not).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when the newest census has ``busy=discover`` and
    no discover liveness line came for ``DISCOVER_STALL_S``.

  Examples:
    >>> stall_discover(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-STALL-DISCOVER"
  if ctx.busy_kinds is None:
    return [finding(cid, "skipped", "no census lines")]
  if "discover" not in ctx.busy_kinds:
    return [finding(cid, "info", "discover not busy")]
  seen = [r for r in ctx.records if DISCOVER_LIVE_RE.search(r.message)]
  since = ts(seen[-1]) if seen else ctx.window_start
  idle = ctx.end - since
  ctx.margin(cid, "DISCOVER_STALL_S", idle, C.DISCOVER_STALL_S)
  if idle >= C.DISCOVER_STALL_S:
    return [
      finding(
        cid,
        "fail",
        f"discover busy with no walk progress for {idle:.0f}s",
        evidence=seen[-1:] or ctx.census[-1:],
      )
    ]
  return [finding(cid, "info", f"last discover progress {idle:.0f}s ago")]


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
    ctx.margin(cid, "RSS_HOLD_STALL_S", span, C.RSS_HOLD_STALL_S)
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
    ctx.margin(cid, "CODON_STALL_S", stop - start, C.CODON_STALL_S)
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
    if r.tokens.get("advancing") != "false" or idle is None:
      continue
    fid = f"{cid}-{normalize_id(stage)}"
    ctx.margin(fid, "PROGRESS_IDLE_FAIL_S", idle, C.PROGRESS_IDLE_FAIL_S)
    if idle >= C.PROGRESS_IDLE_FAIL_S:
      stuck[stage].append(r)
  out = [
    finding(
      f"{cid}-{normalize_id(stage)}",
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
      ctx.margin(
        cid, "ALREADY_IN_PROGRESS_DOZENS", n, C.ALREADY_IN_PROGRESS_DOZENS
      )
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
  stage = ctx.progressing_stage
  late = num(ctx.census[-1].tokens.get("late_held")) if ctx.census else None
  space = next(
    (r.tokens["space"] for r in reversed(ctx.census) if "space" in r.tokens),
    None,
  )
  return check_invariants(
    ctx.facts or {},
    InvariantContext(
      prev_facts=None if ctx.restarted else ctx.prev_facts,
      busy_kinds=ctx.busy_kinds,
      queues_changing=ctx.queues_changing
      if mtime is None
      else ctx.queues_changed_after(float(mtime)),
      late_held=None if late is None else int(late),
      running_day=stage and stage[0],
      running_seal_age=stage[2] if stage and stage[1] == "seal" else None,
      space_pressure=space if space is None else space == "pressure",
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


def check_space_pressure(ctx: TierContext) -> list[Finding]:
  """``SYNC-SPACE-PRESSURE``: the daily archive filesystem has free space.

  Reads the newest census ``space=`` token. Under pressure only clone
  appends to open tars run: sealed-day restores and copying appends stay
  parked until free space reaches ``resume_at``, so days needing them do
  not close.

  Args:
    ctx (TierContext): Tier inputs.

  A window of at least ``C.SPACE_NO_SEAL_FAIL_S`` that is under pressure
  in every census line and completes no seal fails: seals and the raw and
  tar drops after them are the only way the space comes back
  (hpcperfstats02 2026-12-21 filled its archive disk this way).

  Returns:
    list[Finding]: Fail as above; warn while ``space=pressure`` (with
    ``free=``, ``resume_at=`` and the parked append claims); info with the
    free space otherwise; n/a without a ``space=`` token (the pressure gate
    is off).

  Examples:
    >>> check_space_pressure(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-SPACE-PRESSURE"
  row = next((r for r in reversed(ctx.census) if "space" in r.tokens), None)
  if row is None:
    return [finding(cid, "n/a", "no census space= token (pressure gate off)")]
  tok = row.tokens
  if tok["space"] != "pressure":
    return [finding(cid, "info", f"space=ok free={tok.get('free', '-')}")]
  exits = (SIG["STAGE-EXIT"].pattern.search(r.message) for r in ctx.records)
  sealed = any(
    m and m["stage"] == "seal" and m["result"] == "ok" for m in exits
  )
  stuck = (
    not sealed
    and _window_hours(ctx) * 3600.0 >= C.SPACE_NO_SEAL_FAIL_S
    and all(
      r.tokens["space"] == "pressure" for r in ctx.census if "space" in r.tokens
    )
  )
  return [
    finding(
      cid,
      "fail" if stuck else "warn",
      f"daily archive filesystem under space pressure: free="
      f"{tok.get('free', '-')}, growth resumes at {tok.get('resume_at', '-')};"
      f" {tok.get('parked', '-')} append claim(s) parked (sealed-day restores"
      " and copying appends wait; only clone appends to open tars run)"
      + (f"; no seal completed in {_window_hours(ctx):.1f} h" if stuck else ""),
      expected="space=ok",
      actual={k: tok.get(k) for k in ("space", "free", "resume_at", "parked")},
      evidence=[row],
    )
  ]


_SIZE_RE = re.compile(r"([0-9.]+)([KMGT]?)")


def _size_bytes(text: str | None) -> int | None:
  """Parse a census byte size (``5.5T``, ``10.0G``) back to bytes.

  Args:
    text (str | None): Token value.

  Returns:
    int | None: Bytes, or None for ``unknown`` or a missing token.

  Examples:
    >>> (_size_bytes("1.0T") == 1 << 40, _size_bytes("unknown"))
    (True, None)
  """
  m = _SIZE_RE.fullmatch(str(text or ""))
  if not m:
    return None
  shift = {"": 0, "K": 10, "M": 20, "G": 30, "T": 40}[m[2]]
  return int(float(m[1]) * (1 << shift))


def check_space_ledger(ctx: TierContext) -> list[Finding]:
  """``SYNC-SPACE-LEDGER``: archive bytes by category against the tiers.

  Reads the newest census ``ledger=`` token (bytes per category: open
  tars, restored tars, sealed zst, temps, corrupt, quarantine, raw by age,
  the raw segments being written, syslog, the migration backup, the broker,
  shared reflink extents and ``unexplained`` used bytes; ``restored_n=``;
  ``never_removed=`` bytes that nothing deletes) and the newest ``space=``
  tiers (``free=``, ``listend_floor=``, ``hard_reserve=``).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when free space is below the listend floor or the
    hard reserve (listend stops consuming, the broker buffers, sealing is
    the only way back); warn while ``space=pressure``; info with the
    ledger otherwise; n/a without a ``ledger=`` token (tiers off, or no
    ledger line yet: the first comes one ledger interval after boot).

  Examples:
    >>> check_space_ledger(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-SPACE-LEDGER"
  led = next((r for r in reversed(ctx.census) if "ledger" in r.tokens), None)
  row = next((r for r in reversed(ctx.census) if "space" in r.tokens), None)
  if led is None or row is None:
    return [finding(cid, "n/a", "no census ledger= / space= token yet")]
  tok = row.tokens
  free = _size_bytes(tok.get("free"))
  floors = {
    k: _size_bytes(tok.get(k)) for k in ("listend_floor", "hard_reserve")
  }
  below = [k for k, v in floors.items() if None not in (free, v) and free < v]
  ledger = led.tokens["ledger"]
  restored = led.tokens.get("restored_n", "-")
  if never := led.tokens.get("never_removed"):
    ledger = f"{ledger} never_removed={never}"
  actual = {
    "free": tok.get("free"),
    **{k: tok.get(k) for k in floors},
    "restored_n": restored,
    "ledger": ledger,
  }
  if below:
    return [
      finding(
        cid,
        "fail",
        f"archive free space {tok.get('free')} is below "
        + " and ".join(f"{k}={tok.get(k)}" for k in below)
        + f" (restored tars on disk: {restored}; ledger {ledger})",
        expected="free above listend_floor and hard_reserve",
        actual=actual,
        evidence=[row, led],
      )
    ]
  if tok["space"] == "pressure":
    return [
      finding(
        cid,
        "warn",
        f"archive filesystem under space pressure: free={tok.get('free')},"
        f" listend floor {tok.get('listend_floor')}; restored tars on disk:"
        f" {restored}; ledger {ledger}",
        expected="space=ok",
        actual=actual,
        evidence=[row, led],
      )
    ]
  return [
    finding(
      cid, "info", f"free={tok.get('free')} restored_n={restored} {ledger}"
    )
  ]


def check_space_forecast(ctx: TierContext) -> list[Finding]:
  """``SYNC-SPACE-FORECAST``: the site is not heading for lost samples.

  Reads the newest census ``loss_eta_h=`` (hours until samples are lost at
  the measured rate, ``-`` when free space is not falling),
  ``node_spool_h=``, ``reclaim_per_h=`` and ``sealed_full_days=``. The same
  limits drive the hourly ``archive space alert`` lines
  (``SPACE_ALERT_KINDS``), which ``SYNC-OPERATOR-ACTION`` leaves to this
  check: the newest forecast says whether an alert still holds.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when ``loss_eta_h`` is below ``C.SPACE_LOSS_FAIL_H``;
    warn when sealed days fill the disk within
    ``C.SPACE_SEALED_FULL_WARN_DAYS``; info otherwise; n/a without a
    forecast.

  Examples:
    >>> check_space_forecast(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-SPACE-FORECAST"
  row = next(
    (r for r in reversed(ctx.census) if "loss_eta_h" in r.tokens), None
  )
  if row is None:
    return [finding(cid, "n/a", "no census loss_eta_h= token yet")]
  actual = {
    k: row.tokens.get(k, "-")
    for k in ("loss_eta_h", "node_spool_h", "reclaim_per_h", "sealed_full_days")
  }
  loss, full = (
    None if actual[k] == "-" else float(actual[k])
    for k in ("loss_eta_h", "sealed_full_days")
  )
  if loss is not None and loss < C.SPACE_LOSS_FAIL_H:
    severity, summary = "fail", f"samples are lost in about {loss:.0f} h"
  elif full is not None and full < C.SPACE_SEALED_FULL_WARN_DAYS:
    severity, summary = "warn", f"sealed days fill the disk in {full:.0f} days"
  else:
    return [
      finding(cid, "info", " ".join(f"{k}={v}" for k, v in actual.items()))
    ]
  return [
    finding(
      cid,
      severity,
      f"{summary} (node spool {actual['node_spool_h']} h, freed per hour"
      f" {actual['reclaim_per_h']})",
      expected=f"loss_eta_h at least {C.SPACE_LOSS_FAIL_H:.0f},"
      f" sealed_full_days at least {C.SPACE_SEALED_FULL_WARN_DAYS:.0f}",
      actual=actual,
      evidence=[row],
    )
  ]


def check_day_close_stalled(ctx: TierContext) -> list[Finding]:
  """``SYNC-DAY-CLOSE-STALLED``: no day_close stage stopped advancing.

  A stage with no heartbeat for ``STAGE_STALL_S`` logs ``ERROR: day_close
  stage stalled`` with its stack once and opens its seal slot for the next
  day; the hang itself still needs a fix.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail per stalled day and stage, else one info.

  Examples:
    >>> check_day_close_stalled(ctx(records=[]))  # doctest: +SKIP
  """
  cid = "SYNC-DAY-CLOSE-STALLED"
  rows = [r for r in ctx.records if "DAY-CLOSE-STALLED" in r.sig_ids]
  if not rows:
    return [finding(cid, "info", "no stalled day_close stage")]
  seen: dict[str, Record] = {}
  for r in rows:
    m = SIG["DAY-CLOSE-STALLED"].pattern.search(r.message)
    key = f"{m['day']}-{m['stage']}".upper().replace("_", "-")
    seen.setdefault(key, r)
  return [
    finding(
      f"{cid}-{key}",
      "fail",
      f"day_close stage stopped advancing: {key}; its slot opened for the"
      " next day (the line holds its stack)",
      evidence=[r],
    )
    for key, r in sorted(seen.items())
  ]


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


def rate_extra(ctx: TierContext) -> dict[str, Any]:
  """Return the sync window counts and gauges of ``summary.json`` ``rates``.

  Counts come from the window's ``ingest file path=`` lines: files, files
  that wrote rows (``stats_rows`` above 0), files per ``db_skip=`` kind
  (``C.DB_SKIP_KINDS``, else ``other``), ``stats_rows`` (``host_data``
  rows written) and the summed ``elapsed_s`` / ``parse_elapsed_s`` /
  ``postgres_s``. Gauges: the newest census ``ingest=`` queued count and,
  from ``C.RATE_MEAN_MIN_FILES`` files, the per-file mean seconds.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    dict[str, Any]: ``counts`` and ``gauges``.

  Examples:
    >>> rate_extra(ctx(records=[]))["counts"]["ingest_files"]  # doctest: +SKIP
    0
  """
  counts: Counter[str] = Counter(ingest_files=0)
  for r in ctx.with_sig("INGEST-FILE"):
    tok = r.tokens
    kind = tok.get("db_skip") or "no"
    counts["ingest_files"] += 1
    counts[f"db_skip_{kind if kind in C.DB_SKIP_KINDS else 'other'}"] += 1
    rows = num(tok.get("stats_rows")) or 0
    counts["ingest_files_wrote"] += rows > 0
    counts["stats_rows"] += rows
    for key in ("elapsed_s", "parse_elapsed_s", "postgres_s"):
      counts[key] += num(tok.get(key)) or 0
  files = counts["ingest_files"]
  queued = pair(ctx.census[-1].tokens.get("ingest")) if ctx.census else None
  gauges: dict[str, Any] = {"ingest_queued": queued[1] if queued else None}
  if files >= C.RATE_MEAN_MIN_FILES:
    for key in ("elapsed_s", "parse_elapsed_s", "postgres_s"):
      gauges[f"file_{key.removesuffix('_s')}_mean_s"] = round(
        counts[key] / files, 3
      )
  return {"counts": dict(counts), "gauges": gauges}


CHECKS: tuple[CheckSpec, ...] = (
  *(
    CheckSpec(cid, tiers, fn, doc_anchor=f"{VD}#run-the-scripted-smoke")
    for cid, tiers, fn in (
      ("SYNC-LOG-WINDOW-SHORT", TIERS, check_log_window),
      ("SYNC-INDICATORS-ABSENT", TIERS, check_indicators),
      ("SYNC-RESTARTED-BETWEEN-TIERS", T12, check_restarted),
      ("SYNC-T0-ONE-ORCHESTRATOR", ("t0",), check_one_orchestrator),
      ("SYNC-T0-BOOT-READY", ("t0",), check_boot_ready),
      ("SYNC-T0-ABI", ("t0",), check_abi),
      ("SYNC-T0-JOB-STORE", ("t0",), check_job_store),
      ("SYNC-T0-ROLES", ("t0",), check_roles),
      ("SYNC-T0-COMPLETED-RISING", ("t0",), check_completed_rising),
      ("SYNC-T0-DEADEND", ("t0",), check_deadend),
      ("SYNC-T0-PREVIOUS-EXIT", ("t0",), check_previous_exit),
      ("SYNC-DEPLOY-SKEW", ("t0",), check_deploy_skew),
      ("SYNC-T1-DAYCLOSE-CADENCE", T12, check_dayclose_cadence),
      ("SYNC-T1-HOT-BAND", ("t1",), check_hot_band),
      ("SYNC-ARCHIVE-DRAIN", T12, check_archive_drain),
      ("SYNC-GATE-DRAIN", T12, check_gate_drain),
      ("SYNC-T2-ADVANCE", ("t2",), check_t2_advance),
      ("SYNC-OPERATOR-ACTION", T12, check_operator_action),
      ("SYNC-CENSUS-ALIVE", TIERS, check_census_alive),
      ("SYNC-COORD-IDLE", TIERS, check_coord_idle),
      ("SYNC-STAGE-STUCK", TIERS, check_stage_stuck),
      ("SYNC-QUEUE-NOT-DRAINING", T12, check_queue_not_draining),
      ("SYNC-PERSIST", TIERS, check_persist),
      ("SYNC-INTEGRITY", T12, check_integrity),
      ("SYNC-CODON", TIERS, check_codon),
      (C.ERR, TIERS, check_component_errors),
      ("SYNC-SEAL-GUARD-MERGE", TIERS, check_seal_guard_merge),
      ("SYNC-SEAL-FALSE-OK", TIERS, check_seal_false_ok),
      ("SYNC-SEAL-REFUSED", TIERS, check_seal_refused),
      ("SYNC-APPEND-SMALLER-COPY", TIERS, check_append_smaller_copy),
      ("SYNC-HELD-FILES", TIERS, check_held_files),
      ("SYNC-QUARANTINE-GROWTH", T12, check_quarantine_growth),
      ("SYNC-REAPED-GROWTH", T12, check_reaped_growth),
      ("SYNC-SPACE-PRESSURE", TIERS, check_space_pressure),
      ("SYNC-SPACE-LEDGER", TIERS, check_space_ledger),
      ("SYNC-SPACE-FORECAST", TIERS, check_space_forecast),
      ("SYNC-DAY-CLOSE-STALLED", TIERS, check_day_close_stalled),
    )
  ),
  *(
    CheckSpec(cid, TIERS, fn, doc_anchor=f"{SD}#stall-patterns")
    for cid, fn in (
      ("SYNC-STALL-QUEUE-NO-ACK", stall_queue_no_ack),
      ("SYNC-STALL-ORPHAN-INFLIGHT", stall_orphan_inflight),
      ("SYNC-STALL-ACK-THRASH", stall_ack_thrash),
      ("SYNC-STALL-FALSE-DONE", stall_false_done),
      ("SYNC-STALL-COMPLETION-RATE", stall_completion_rate),
      ("SYNC-STALL-HOT-BAND-STARVATION", stall_hot_band_starvation),
      ("SYNC-STALL-ALONE-PROGRESS", stall_alone_progress),
      ("SYNC-STALL-DAY-CLOSE-PRE-STAGE", stall_day_close_pre_stage),
      ("SYNC-STALL-SEAL-SLOT-ORDER", stall_seal_slot_order),
      ("SYNC-STALL-DISCOVER", stall_discover),
      ("SYNC-STALL-RSS-HOLD", stall_rss_hold),
      ("SYNC-STALL-CODON-SLOTS", stall_codon_slots),
      ("SYNC-STALL-PROGRESS", stall_progress),
    )
  ),
  *(
    CheckSpec(
      f"SYNC-{s.id}",
      TIERS,
      _forbidden_check(s),
      doc_anchor=f"{SD}#lines-that-must-not-appear",
    )
    for s in SIGNATURES
    if s.kind == "forbidden"
  ),
  CheckSpec(
    "SYNC-INVARIANT",
    TIERS,
    check_invariant_set,
    INVARIANT_IDS,
    f"{SD}#state-snapshot-invariants",
  ),
)
CHECK_IDS: tuple[str, ...] = tuple(spec.id for spec in CHECKS)

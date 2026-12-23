"""update_metrics tier checks: pure functions of one tier's log and facts.

Every check takes a ``TierContext`` and returns one finding whose id is the
check id (the registry fills its ``covers``). Missing input is ``skipped``
(exit 1, never a pass) or ``n/a`` with the reason; a pass is severity
``info`` tagged ``pass``. Three gates run before a check that needs them
(``_gate``):

- a supervised process in another mode (``strict_date``) makes the
  continuous-only checks ``n/a`` with the mode named;
- a T0 that ends before update_metrics can have logged (StartedAt plus the
  supervisord sleep and one census) is ``skipped`` tagged ``too-early``;
- an image without the update_metrics telemetry (no ``boot_ready``,
  ``thread_start`` or census ``uptime_s``) makes the checks that read it
  ``skipped``.

A facts section the collector skipped is ``skipped`` with its reason.
Capped backfill counts are never compared as exact counts: the census
``backfill_db`` counts stand in, and a planner estimate can only pass.

``CHECKS`` lists every check with the tiers that run it; the shared driver
(``smoke_core.checks.select_checks``) picks a tier's checks.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  T12 (tuple[str, ...]): T1 and T2.
  CONTINUOUS (str): The supervised scheduler mode.
  CLEAN_EXITS (dict[tuple[str, str], tuple[str, str]]): ``(exit_code,
    exit_reason)`` of a ``clean`` previous exit to its grade and text.
  CHECKS (tuple[CheckSpec, ...]): Every check in report order.
  CHECK_IDS (tuple[str, ...]): Every check id.
  _SEVERITY_RANK (dict[str, int]): Severity order for the worst of several.
  _DIGITS_RE (re.Pattern): Digit runs folded out of ``METRICS-ERRORS``
    line classes.
  _PUB_EF_ERROR_RE (re.Pattern): Worker exceptions or an ``error`` key in
    a degraded /pub/ EF stats dict.
  _PUB_EF_WATCHDOG_RE (re.Pattern): A no-progress watchdog timeout in a
    degraded /pub/ EF stats dict.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import datetime, timedelta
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
  ts,
)
from smoke_core.logparse import Record
from smoke_core.registry import TOO_EARLY_TAG
from smoke_core.signature import TIERS

from metrics_smoke import components as C
from metrics_smoke.signatures import SM

T12 = ("t1", "t2")
CONTINUOUS = "continuous"
CLEAN_EXITS = {
  ("143", "shutdown"): ("info", "clean shutdown (SIGTERM)"),
  ("0", "normal"): ("warn", "scheduler returned with no shutdown request"),
  ("1", "stall_exit"): ("fail", "stall exit"),
  ("2", "db_unavailable"): ("fail", "database unavailable"),
  ("1", "error"): ("fail", "exited 1 on an error"),
}
_SEVERITY_RANK = {"info": 0, "n/a": 0, "skipped": 1, "warn": 2, "fail": 3}
_DIGITS_RE = re.compile(r"\d+")
_PUB_EF_ERROR_RE = re.compile(r"'worker_exceptions': [1-9]|'error': ")
_PUB_EF_WATCHDOG_RE = re.compile(r"'watchdog_timeouts': [1-9]")


class TierContext(core.TierContext):
  """``smoke_core.checks.TierContext`` plus the update_metrics views.

  Adds the telemetry indicator, the scheduler mode, the too-early reason,
  the log gap at the window start and token readers for the census groups.
  """

  @cached_property
  def telemetry(self) -> bool:
    """Return True when the image emits the update_metrics telemetry.

    Returns:
      bool: A ``boot_ready`` or ``thread_start`` line, or a census
      ``uptime_s`` token, in this window, or the previous tier saw them.
    """
    prev = bool(self.prev_summary and self.prev_summary.get("telemetry"))
    return (
      prev
      or self.boot_record is not None
      or bool(self.of_kind("thread_start"))
      or any("uptime_s" in r.tokens for r in self.census)
    )

  @cached_property
  def mode(self) -> str | None:
    """Return the scheduler mode the supervised process runs.

    Returns:
      str | None: ``boot_ready mode=``, else the ``Finished metrics
      scheduler mode=`` of a non-continuous run, else the previous tier's;
      None when unknown.
    """
    if self.boot.get("mode"):
      return self.boot["mode"]
    for r in reversed(self.with_sig("FINISHED-SCHEDULER")):
      m = re.search(r"mode=([^:\s]+):", r.message)
      if m and m[1] == "strict_date":
        return m[1]
    return (self.prev_summary or {}).get("mode")

  @cached_property
  def too_early(self) -> str | None:
    """Return why this T0 window cannot hold update_metrics lines yet.

    Returns:
      str | None: The reason, or None when the window is long enough.
    """
    span = self.end - self.started_at
    if self.tier == "t0" and span < C.EARLIEST_SIGNAL_S:
      return (
        f"capture ends {span:.0f}s after StartedAt; update_metrics starts"
        f" after a {C.BOOT_SLEEP_S:g}s sleep and logs its first census one"
        f" interval later"
      )
    return None

  @cached_property
  def window_gap_s(self) -> float | None:
    """Return how much log is missing at the window start, if any.

    Returns:
      float | None: Seconds between the window start and the first log
      line when above ``CENSUS_GAP_FAIL_S``, else None.
    """
    if self.log_first is None:
      return None
    gap = self.log_first - self.window_start
    return gap if gap > C.CENSUS_GAP_FAIL_S else None

  def group(self, r: Record, name: str, key: str) -> float | None:
    """Read one ``name=key:value`` census group value as a number.

    Args:
      r (Record): Census record.
      name (str): Group token (``fail``, ``queue``).
      key (str): Key inside the group.

    Returns:
      float | None: The number, or None.
    """
    return num(kv_list(r.tokens.get(name)).get(key))

  def last_census_with(self, token: str) -> Record | None:
    """Return the newest census line that carries ``token``.

    Args:
      token (str): Token key.

    Returns:
      Record | None: The record, or None.
    """
    rows = [r for r in self.census if token in r.tokens]
    return rows[-1] if rows else None

  @cached_property
  def done_rises(self) -> list[float]:
    """Return the positive steps of the finished-job count between censuses.

    Returns:
      list[float]: Rises of ``totals done`` (``jobs done`` on an image
      without totals) between consecutive census lines; a fall (a pass
      reset or a restart) counts as no step.
    """
    vals = []
    for r in self.census:
      v = self.group(r, "totals", "done")
      vals.append(v if v is not None else self.group(r, "jobs", "done"))
    return [
      b - a
      for a, b in itertools.pairwise(vals)
      if a is not None and b is not None and b > a
    ]


def _gate(
  ctx: TierContext,
  cid: str,
  *,
  telemetry: bool = True,
  continuous: bool = True,
) -> Finding | None:
  """Return the n/a or skipped finding that stops a check, else None.

  Args:
    ctx (TierContext): Tier inputs.
    cid (str): Check id.
    telemetry (bool): The check reads the update_metrics telemetry.
    continuous (bool): The check applies to the continuous scheduler only.

  Returns:
    Finding | None: ``n/a`` for another scheduler mode, ``skipped``
    (``too-early``) for a T0 that ends too soon, ``skipped`` for an image
    without the telemetry; None when the check can run.
  """
  if continuous and ctx.mode not in (None, CONTINUOUS):
    return finding(
      cid,
      "n/a",
      f"update_metrics runs mode={ctx.mode}; continuous-only check",
    )
  if ctx.too_early:
    return finding(cid, "skipped", ctx.too_early, tags=[TOO_EARLY_TAG])
  if telemetry and not ctx.telemetry:
    return finding(
      cid,
      "skipped",
      "image without update_metrics telemetry (no boot_ready, thread_start"
      " or census uptime_s)",
    )
  return None


def _lines_check(
  cid: str, sig_ids: tuple[str, ...], what: str, severity: str = "fail"
) -> Callable[[TierContext], list[Finding]]:
  """Build a check that grades every line of some signatures.

  Args:
    cid (str): Check id.
    sig_ids (tuple[str, ...]): Signature ids whose lines fail the check.
    what (str): What the lines mean, for the message.
    severity (str): Severity when a line is present.

  Returns:
    Callable[[TierContext], list[Finding]]: The check.
  """

  def check(ctx: TierContext) -> list[Finding]:
    """Grade the window's lines of ``sig_ids``.

    Args:
      ctx (TierContext): Tier inputs.

    Returns:
      list[Finding]: ``severity`` with the count, else a pass.
    """
    rows = [r for s in sig_ids for r in ctx.with_sig(s)]
    rows.sort(key=ts)
    if rows:
      return [
        finding(
          cid,
          severity,
          f"{len(rows)} {what} line(s) in the window",
          actual={"count": len(rows)},
          expected=0,
          evidence=rows,
        )
      ]
    return [finding(cid, "info", f"no {what} line")]

  return check


def _grade_previous(tokens: dict[str, str]) -> tuple[str, str]:
  """Grade a ``boot_ready`` line's previous exit.

  Args:
    tokens (dict[str, str]): ``boot_ready`` tokens.

  Returns:
    tuple[str, str]: Severity and text; the text ends with
    ``(stall_reason=<R> stall_detail=<D>)`` when the line names them. A
    ``drain_cancelled=`` above 0 (statements the shutdown drain cancelled)
    is named in the text and never changes the severity: a drain that
    cancelled and exited clean passes, one that was still killed warns.
  """
  prev = tokens.get("previous_exit")
  code, reason = tokens.get("exit_code", "-"), tokens.get("exit_reason", "-")
  stall = tokens.get("stall_reason", "-")
  detail = tokens.get("stall_detail", "-")
  cancelled = tokens.get("drain_cancelled", "-")
  cancel_text = (
    f" after the drain cancelled {cancelled} in-flight statement(s)"
    if cancelled.isdigit() and int(cancelled) > 0
    else ""
  )
  if prev is None:
    return "skipped", "boot_ready has no previous_exit token"
  if prev == "none":
    return "info", "no last-exit record (first boot with the recorder)"
  if prev == "crashed":
    return "fail", "previous process died without recording its exit"
  if prev == "drain_killed":
    return "warn", (
      f"previous process was killed while stopping{cancel_text}; its"
      " 'metrics drain stack' lines show what the drain waited on (in the"
      " deploy's pipeline_previous.log for the process the deploy replaced)"
    )
  severity, text = CLEAN_EXITS.get(
    (code, reason), ("warn", f"unexpected exit code={code} reason={reason}")
  )
  text += cancel_text
  if stall != "-" or detail != "-":
    extra = f" stall_detail={detail}" if detail != "-" else ""
    text += f" (stall_reason={stall}{extra})"
  return severity, f"previous exit {text}"


def _worst(severities: Iterable[str]) -> str:
  """Return the worst severity of several (``info`` for none).

  Args:
    severities (Iterable[str]): Finding severities.

  Returns:
    str: The worst one.
  """
  return max(severities, key=_SEVERITY_RANK.__getitem__, default="info")


def check_log_window(ctx: TierContext) -> list[Finding]:
  """``METRICS-LOG-WINDOW``: the capture reaches back to the window start.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn on a gap or an empty log.
  """
  cid = "METRICS-LOG-WINDOW"
  if ctx.log_first is None:
    return [finding(cid, "warn", "captured log is empty", covers=[])]
  if ctx.window_gap_s is not None:
    return [
      finding(
        cid,
        "warn",
        f"log starts {ctx.window_gap_s:.0f}s after the window start",
        covers=[],
        actual={"gap_s": round(ctx.window_gap_s)},
      )
    ]
  return [finding(cid, "info", "log covers the window", covers=[])]


def check_telemetry(ctx: TierContext) -> list[Finding]:
  """``METRICS-TELEMETRY``: the image logs the update_metrics telemetry.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn for an image without it (its checks are skipped).
  """
  cid = "METRICS-TELEMETRY"
  if ctx.telemetry:
    return [finding(cid, "info", "telemetry present", covers=[])]
  if ctx.too_early:
    return [finding(cid, "skipped", ctx.too_early, covers=[])]
  return [
    finding(
      cid,
      "warn",
      "no boot_ready, thread_start or census uptime_s: telemetry checks"
      " are skipped",
      covers=[],
    )
  ]


def check_boot_ready(ctx: TierContext) -> list[Finding]:
  """``METRICS-T0-BOOT-READY``: one boot_ready after the deploy restart.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Pass on the line; fail once ``BOOT_READY_FAIL_S`` passed
    without it on an image with telemetry, or on a Codon refusal.
  """
  cid = "METRICS-T0-BOOT-READY"
  stop = _gate(ctx, cid, telemetry=False)
  if stop:
    return [stop]
  if ctx.boot_record is not None:
    after = ts(ctx.boot_record) - ctx.started_at
    ctx.margin(cid, "BOOT_READY_FAIL_S", after, C.BOOT_READY_FAIL_S)
    return [
      finding(cid, "info", "boot_ready logged", evidence=[ctx.boot_record])
    ]
  refused = ctx.with_sig("CODON-REFUSED")
  if refused:
    return [
      finding(
        cid,
        "fail",
        f"no boot_ready: update_metrics refused to start {len(refused)}x"
        " (Codon kernel unavailable)",
        evidence=refused,
      )
    ]
  if ctx.window_gap_s is not None:
    return [finding(cid, "skipped", "boot lines are not in the capture")]
  waited = ctx.end - ctx.started_at
  if waited < C.BOOT_READY_FAIL_S:
    return [
      finding(
        cid,
        "skipped",
        f"no boot_ready {waited:.0f}s after StartedAt (due by"
        f" {C.BOOT_READY_FAIL_S:g}s)",
        tags=[TOO_EARLY_TAG],
      )
    ]
  if not ctx.telemetry and ctx.records:
    return [finding(cid, "skipped", "image without update_metrics boot_ready")]
  ctx.margin(cid, "BOOT_READY_FAIL_S", waited, C.BOOT_READY_FAIL_S)
  return [
    finding(
      cid,
      "fail",
      f"no update_metrics boot_ready {waited:.0f}s after StartedAt",
      expected=f"boot_ready within {C.BOOT_READY_FAIL_S:g}s",
      evidence=ctx.records[-1:],
    )
  ]


def check_previous_exit(ctx: TierContext) -> list[Finding]:
  """``METRICS-T0-PREVIOUS-EXIT``: the process before the deploy stopped.

  Args:
    ctx (TierContext): Tier inputs (the window's first boot_ready).

  Returns:
    list[Finding]: Graded by ``previous_exit`` / ``exit_code`` /
    ``exit_reason``.
  """
  cid = "METRICS-T0-PREVIOUS-EXIT"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  boots = ctx.of_kind("boot_ready")
  if not boots:
    return [finding(cid, "skipped", "no boot_ready (METRICS-T0-BOOT-READY)")]
  severity, text = _grade_previous(boots[0].tokens)
  return [
    finding(
      cid,
      severity,
      text,
      layer="deploy",
      why_live="deploy-skew",
      actual={
        k: boots[0].tokens.get(k)
        for k in (
          "previous_exit",
          "exit_code",
          "exit_reason",
          "drain_cancelled",
          "stall_reason",
          "stall_detail",
        )
      },
      evidence=boots[:1],
    )
  ]


def check_restart(ctx: TierContext) -> list[Finding]:
  """``METRICS-RESTART``: no restart after the deploy without a clean exit.

  Every boot_ready of the window (at T0 after the deploy's own) is graded
  by its previous exit; a restart since the previous tier that logged no
  boot_ready fails.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Worst grade over the restarts; pass with none.
  """
  cid = "METRICS-RESTART"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  boots = ctx.of_kind("boot_ready")
  restarts = boots[1:] if ctx.tier == "t0" else boots
  graded = []
  for r in restarts:
    severity, text = _grade_previous(r.tokens)
    if severity == "info" and r.tokens.get("previous_exit") == "clean":
      severity, text = "warn", f"restarted after a {text}"
    graded.append((severity, f"{r.ts.isoformat()} {text}"))
  if ctx.restarted and not boots:
    graded.append(("fail", f"restart with no boot_ready: {ctx.restarted}"))
  if not graded:
    return [finding(cid, "info", "no restart after the deploy")]
  severity = _worst(s for s, _ in graded)
  return [
    finding(
      cid,
      severity,
      f"{len(graded)} restart(s): " + "; ".join(t for _, t in graded[:5]),
      actual=[t for _, t in graded],
      expected="no restart, or a clean shutdown before it",
      evidence=restarts,
    )
  ]


def check_codon(ctx: TierContext) -> list[Finding]:
  """``METRICS-CODON``: the Codon metrics kernels load as required.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail on a refusal (a crash loop when repeated) or
    ``status=disabled required=1``; warn on an unrequired disabled kernel.
  """
  cid = "METRICS-CODON"
  refused = ctx.with_sig("CODON-REFUSED")
  status = ctx.with_sig("CODON-STATUS")
  bad = [
    r
    for r in status
    if r.tokens.get("status") == "disabled" and r.tokens.get("required") == "1"
  ]
  if refused or bad:
    return [
      finding(
        cid,
        "fail",
        f"Codon kernel required but unavailable: {len(refused)} refusal(s),"
        f" {len(bad)} disabled required=1 line(s)",
        actual={"refusals": len(refused)},
        evidence=sorted(refused + bad, key=ts),
      )
    ]
  off = [r for r in status if r.tokens.get("status") == "disabled"]
  if off or ctx.boot.get("codon") == "disabled":
    return [
      finding(cid, "warn", "Codon kernel disabled (not required)", evidence=off)
    ]
  if status or ctx.boot.get("codon") == "enabled":
    return [finding(cid, "info", "Codon kernel enabled", evidence=status[-1:])]
  return [finding(cid, "n/a", "no codon_metrics line (logged once per boot)")]


def check_psycopg_impl(ctx: TierContext) -> list[Finding]:
  """``METRICS-T0-PSYCOPG-IMPL``: the 3.14t process loads psycopg-c.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: ``core.psycopg_impl_finding`` over the boot's
    ``python_abi`` line.
  """
  return [
    core.psycopg_impl_finding(
      "METRICS-T0-PSYCOPG-IMPL", ctx.with_sig("PYTHON-ABI")
    )
  ]


def check_boot_config(ctx: TierContext) -> list[Finding]:
  """``METRICS-T0-BOOT-CONFIG``: boot_ready pool, budget and contract.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when tokens are missing, the pool disagrees with
    the INI pool line or the contract with the facts; warn when the budget
    disagrees with the memory budget line.
  """
  cid = "METRICS-T0-BOOT-CONFIG"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  boot = ctx.boot
  if not boot:
    return [finding(cid, "skipped", "no boot_ready (METRICS-T0-BOOT-READY)")]
  problems: list[tuple[str, str]] = []
  missing = [
    k
    for k in ("pool", "workers", "memory_budget_gib", "contract")
    if k not in boot
  ]
  if missing:
    problems.append(("fail", f"boot_ready lacks {', '.join(missing)}"))
  pools = ctx.with_sig("ABSOLUTE-POOL")
  ini_pool = pools[-1].tokens.get("metrics_pool_processes") if pools else None
  if ini_pool is not None and boot.get("pool") not in (None, ini_pool):
    problems.append(
      ("fail", f"pool={boot.get('pool')} but metrics_pool_processes={ini_pool}")
    )
  cfg = (ctx.facts or {}).get("config") or {}
  contract = cfg.get("contract_version")
  if contract is not None and boot.get("contract") not in (None, str(contract)):
    problems.append(
      (
        "fail",
        f"contract={boot.get('contract')} but the installed code has"
        f" {contract}",
      )
    )
  budgets = ctx.with_sig("MEMORY-BUDGET")
  logged = num(budgets[-1].tokens.get("bytes")) if budgets else None
  boot_gib = num(boot.get("memory_budget_gib"))
  if logged is not None and boot_gib is not None:
    if abs(logged / 2**30 - boot_gib) > 0.1:
      problems.append(
        (
          "warn",
          f"memory_budget_gib={boot_gib:g} but the session budget is"
          f" {logged / 2**30:.1f} GiB",
        )
      )
  evidence = [r for r in (ctx.boot_record,) if r is not None]
  if problems:
    return [
      finding(
        cid,
        _worst(s for s, _ in problems),
        "; ".join(t for _, t in problems),
        evidence=evidence + pools[-1:] + budgets[-1:],
      )
    ]
  return [
    finding(
      cid,
      "info",
      f"pool={boot.get('pool')} workers={boot.get('workers')}"
      f" memory_budget_gib={boot.get('memory_budget_gib')}"
      f" contract={boot.get('contract')}",
      evidence=evidence,
    )
  ]


def _processes(ctx: TierContext) -> list[list[Record]]:
  """Split the window's thread_start lines into one list per process.

  A ``role=main`` line starts a process (``main()`` logs it first).

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[list[Record]]: ``thread_start`` records per process, in order.
  """
  out: list[list[Record]] = []
  for r in ctx.of_kind("thread_start"):
    if r.tokens.get("role") == "main" or not out:
      out.append([])
    out[-1].append(r)
  return out


def check_roles(ctx: TierContext) -> list[Finding]:
  """``METRICS-T0-ROLES``: every role logs thread_start once per process.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail on a missing required role, a pool role missing
    after its pool had work, a role logged twice in one process or a role
    outside ``UPDATE_METRICS_THREAD_ROLES``.
  """
  cid = "METRICS-T0-ROLES"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  procs = _processes(ctx)
  if not procs:
    return [finding(cid, "fail", "no thread_start line in the window")]
  problems = []
  for proc in procs:
    roles = Counter(r.tokens.get("role") for r in proc)
    twice = sorted(k for k, n in roles.items() if n > 1)
    if twice:
      problems.append(f"logged twice in one process: {', '.join(twice)}")
    unknown = sorted(k for k in roles if k not in C.UPDATE_METRICS_THREAD_ROLES)
    if unknown:
      problems.append(f"unknown roles: {', '.join(unknown)}")
  current = {r.tokens.get("role") for r in procs[-1]}
  if ctx.end - ts(procs[-1][0]) >= C.EARLIEST_SIGNAL_S:
    missing = [r for r in C.REQUIRED_ROLES if r not in current]
    if missing:
      problems.append(f"required roles missing: {', '.join(missing)}")
  last = ctx.census[-1] if ctx.census else None
  worked = {
    "metrics-pool": bool(last and (ctx.group(last, "totals", "done") or 0)),
    "public-ef-pool": bool(last and num(last.tokens.get("pub_ef_age_s"))),
  }
  for role, why in C.POOL_ROLES.items():
    if worked[role] and role not in current:
      problems.append(f"{role} missing although {why}")
  if problems:
    return [
      finding(
        cid,
        "fail",
        "; ".join(problems),
        expected=list(C.REQUIRED_ROLES),
        actual=sorted(r for r in current if r),
        evidence=procs[-1],
      )
    ]
  return [
    finding(cid, "info", f"roles started once: {', '.join(sorted(current))}")
  ]


def check_last_exit_record(ctx: TierContext) -> list[Finding]:
  """``METRICS-LAST-EXIT-RECORD``: the recorder says the process runs.

  Args:
    ctx (TierContext): Tier inputs (facts ``last_exit``).

  Returns:
    list[Finding]: Fail when the record is missing, unreadable or not
    ``running``; warn when its ``process_id`` is not boot_ready's.
  """
  cid = "METRICS-LAST-EXIT-RECORD"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  sec = section(ctx.facts, "last_exit")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "last_exit"))]
  if not sec.get("present"):
    return [finding(cid, "fail", ".update_metrics_last_exit.json missing")]
  rec = sec.get("record")
  if sec.get("invalid") or not isinstance(rec, dict):
    return [
      finding(cid, "fail", f"last-exit record invalid: {sec.get('invalid')}")
    ]
  state = rec.get("state")
  if state != "running":
    return [
      finding(
        cid,
        "fail",
        f"last-exit record state={state} at collection; update_metrics was"
        " not running",
        actual=rec,
      )
    ]
  pid = ctx.boot.get("process_id")
  if pid and rec.get("process_id") != pid:
    return [
      finding(
        cid,
        "warn",
        "last-exit record names another process than boot_ready (a second"
        " instance, or the sidecar lock was busy)",
        actual={"record": rec.get("process_id"), "boot_ready": pid},
      )
    ]
  return [finding(cid, "info", "last-exit record running")]


def check_census_alive(ctx: TierContext) -> list[Finding]:
  """``METRICS-CENSUS-ALIVE``: the process census prints every interval.

  Args:
    ctx (TierContext): Tier inputs (census timestamps and
      ``census_gap_s``).

  Returns:
    list[Finding]: Fail when a gap exceeds ``CENSUS_GAP_FAIL_S``.
  """
  cid = "METRICS-CENSUS-ALIVE"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  rows = ctx.census
  limit = C.CENSUS_GAP_FAIL_S
  if not rows:
    since = max(ctx.window_start, ctx.started_at + C.BOOT_SLEEP_S)
    span = ctx.end - since
    if span < limit:
      return [finding(cid, "skipped", f"no census yet ({span:.0f}s)")]
    return [finding(cid, "fail", f"no census line in {span:.0f}s")]
  worst, where = ctx.end - ts(rows[-1]), [rows[-1]]
  for a, b in itertools.pairwise(rows):
    if ts(b) - ts(a) > worst:
      worst, where = ts(b) - ts(a), [a, b]
  for r in rows:
    gap = num(r.tokens.get("census_gap_s"))
    if gap is not None and gap > worst:
      worst, where = gap, [r]
  ctx.margin(cid, "CENSUS_GAP_FAIL_S", worst, limit)
  if worst > limit:
    return [
      finding(
        cid,
        "fail",
        f"census gap {worst:.0f}s > {limit:g}s",
        actual={"max_gap_s": round(worst)},
        expected={"max_gap_s": limit},
        evidence=where,
      )
    ]
  return [finding(cid, "info", f"max census gap {worst:.0f}s")]


def _totals_chain(ctx: TierContext) -> list[tuple[float, dict[str, str]]]:
  """Return ``(ts, tokens)`` of the previous tier's last census and this one's.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[tuple[float, dict[str, str]]]: Census snapshots in time order.
  """
  last = (ctx.prev_summary or {}).get("last_census") or {}
  chain = [(float(last["ts"]), last.get("tokens") or {})] if last else []
  return chain + [(ts(r), r.tokens) for r in ctx.census]


def check_totals_reset(ctx: TierContext) -> list[Finding]:
  """``METRICS-TOTALS-RESET``: totals only fall with a boot_ready.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail for every fall of ``uptime_s`` or a ``totals=``
    key with no boot_ready between the two census lines.
  """
  cid = "METRICS-TOTALS-RESET"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  boots = [ts(r) for r in ctx.of_kind("boot_ready")]
  bad = []
  for (t0, a), (t1, b) in itertools.pairwise(_totals_chain(ctx)):
    ta, tb = kv_list(a.get("totals")), kv_list(b.get("totals"))
    fell = [
      k
      for k in C.CENSUS_TOTAL_KEYS
      if k in ta and k in tb and (num(tb[k]) or 0) < (num(ta[k]) or 0)
    ]
    up_a, up_b = num(a.get("uptime_s")), num(b.get("uptime_s"))
    if up_a is not None and up_b is not None and up_b < up_a:
      fell.append("uptime_s")
    if fell and not any(t0 < t <= t1 for t in boots):
      stamp = datetime.fromtimestamp(t1).isoformat()
      bad.append(f"{stamp}: {', '.join(fell)} fell")
  if bad:
    return [
      finding(
        cid,
        "fail",
        f"census totals reset {len(bad)}x without a boot_ready",
        actual=bad[:10],
        expected="totals rise for the process life",
      )
    ]
  return [finding(cid, "info", "census totals monotonic")]


def check_census_error(ctx: TierContext) -> list[Finding]:
  """``METRICS-CENSUS-ERROR``: the census stats getter does not raise.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn with the error classes when ``census_error=``
    appears.
  """
  cid = "METRICS-CENSUS-ERROR"
  rows = [r for r in ctx.census if "census_error" in r.tokens]
  if rows:
    kinds = Counter(r.tokens["census_error"].split(":")[0] for r in rows)
    return [
      finding(
        cid,
        "warn",
        f"census_error on {len(rows)} census line(s)",
        actual=dict(kinds),
        evidence=rows,
      )
    ]
  if not ctx.census:
    return [finding(cid, "n/a", "no census line in the window")]
  return [finding(cid, "info", "no census_error")]


def check_pass_cadence(ctx: TierContext) -> list[Finding]:
  """``METRICS-PASS-CADENCE``: passes start, and the loop never idles long.

  Args:
    ctx (TierContext): Tier inputs (census ``pass=`` and pass-done lines).

  Returns:
    list[Finding]: Fail when no pass began or ``state:idle`` lasts over
    ``PASS_IDLE_FAIL_S``.
  """
  cid = "METRICS-PASS-CADENCE"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  rows = [r for r in ctx.census if "pass" in r.tokens]
  if not rows:
    return [
      core.too_few(
        ctx, cid, 1, C.CENSUS_INTERVAL_S, "census", "no census pass="
      )
    ]
  idle_from: Record | None = None
  for r in rows:
    if kv_list(r.tokens["pass"]).get("state") == "idle":
      # A pass that ran between two idle samples ends the idle span.
      same_pass = idle_from and ctx.group(idle_from, "pass", "n") == ctx.group(
        r, "pass", "n"
      )
      idle_from = idle_from if same_pass else r
      idle = ts(r) - ts(idle_from)
      ctx.margin(cid, "PASS_IDLE_FAIL_S", idle, C.PASS_IDLE_FAIL_S)
      if idle > C.PASS_IDLE_FAIL_S:
        return [
          finding(
            cid,
            "fail",
            f"scheduler idle {ts(r) - ts(idle_from):.0f}s between passes"
            f" (> {C.PASS_IDLE_FAIL_S:g}s)",
            evidence=[idle_from, r],
          )
        ]
    else:
      idle_from = None
  passes = [ctx.group(r, "pass", "n") or 0 for r in rows]
  if max(passes) == 0 and ts(rows[-1]) - ts(rows[0]) >= C.PASS_IDLE_FAIL_S:
    return [finding(cid, "fail", "no scheduler pass began", evidence=rows[-1:])]
  done = ctx.with_sig("PASS-DONE")
  return [
    finding(
      cid,
      "info",
      f"pass {passes[0]:g} -> {passes[-1]:g}; {len(done)} pass-done line(s)",
      evidence=done[-1:],
    )
  ]


def check_listing_progress(ctx: TierContext) -> list[Finding]:
  """``METRICS-LISTING-PROGRESS``: the fresh window gets listed.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Pass on ``Candidate iterators ready``, a listing-done
    line, census ``listing:done`` or a running pass; fail otherwise once
    the window is long enough.
  """
  cid = "METRICS-LISTING-PROGRESS"
  stop = _gate(ctx, cid, telemetry=False, continuous=False)
  if stop:
    return [stop]
  seen = ctx.with_sig("CANDIDATES-READY") + ctx.with_sig("LISTING-DONE")
  if seen:
    return [
      finding(cid, "info", f"{len(seen)} listing line(s)", evidence=seen[-1:])
    ]
  for r in reversed(ctx.census):
    p = kv_list(r.tokens.get("pass"))
    if p.get("listing") == "done" or p.get("state") == "running":
      return [
        finding(
          cid,
          "info",
          f"pass {p.get('n')} {p.get('state')} listing={p.get('listing')}",
          evidence=[r],
        )
      ]
  if ctx.end - ctx.window_start < C.BOOT_READY_FAIL_S:
    return [finding(cid, "skipped", "window too short for a first pass")]
  return [finding(cid, "fail", "no listing line and no running pass")]


def check_listing_stall(ctx: TierContext) -> list[Finding]:
  """``METRICS-LISTING-STALL``: an open listing does not hold a pass idle.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when one pass shows ``listing:open`` with no
    finished job for over ``LISTING_OPEN_FAIL_S``.
  """
  cid = "METRICS-LISTING-STALL"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  start: Record | None = None
  worst = 0.0
  where: list[Record] = []
  for r in ctx.census:
    p = kv_list(r.tokens.get("pass"))
    done = ctx.group(r, "totals", "done")
    if p.get("listing") != "open":
      start = None
      continue
    if (
      start is None
      or kv_list(start.tokens.get("pass")).get("n") != p.get("n")
      or ctx.group(start, "totals", "done") != done
    ):
      start = r
      continue
    if ts(r) - ts(start) > worst:
      worst, where = ts(r) - ts(start), [start, r]
  ctx.margin(cid, "LISTING_OPEN_FAIL_S", worst, C.LISTING_OPEN_FAIL_S)
  if worst > C.LISTING_OPEN_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"listing open {worst:.0f}s with no finished job",
        expected=f"<= {C.LISTING_OPEN_FAIL_S:g}s",
        evidence=where,
      )
    ]
  return [
    finding(cid, "info", f"longest open listing without a job {worst:.0f}s")
  ]


def check_listing_failed(ctx: TierContext) -> list[Finding]:
  """``METRICS-LISTING-FAILED``: listing queries do not keep failing.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when one day failed ``LISTING_FAILS_PER_DAY_FAIL``
    times; warn on fewer failures.
  """
  cid = "METRICS-LISTING-FAILED"
  rows = ctx.with_sig("LISTING-FAILED")
  per_day = Counter(
    m[1]
    for r in rows
    if (m := re.search(r"listing query failed day=(\S+?);", r.message))
  )
  worst = max(per_day.values(), default=len(rows))
  ctx.margin(
    cid, "LISTING_FAILS_PER_DAY_FAIL", worst, C.LISTING_FAILS_PER_DAY_FAIL
  )
  if not rows:
    return [finding(cid, "info", "no listing query failed line")]
  severity = "fail" if worst >= C.LISTING_FAILS_PER_DAY_FAIL else "warn"
  return [
    finding(
      cid,
      severity,
      f"listing query failed {len(rows)}x; worst day {worst}x",
      actual=dict(per_day),
      expected=f"< {C.LISTING_FAILS_PER_DAY_FAIL} per day",
      evidence=rows,
    )
  ]


def _idle_check(
  cid: str, key: str, only_open_listing: bool
) -> Callable[[TierContext], list[Finding]]:
  """Build a check of one census ``idle_s=<key>:`` value.

  Args:
    cid (str): Check id.
    key (str): ``producer`` or ``rescan``.
    only_open_listing (bool): Grade only lines with ``listing:open`` (the
      producer may finish listing while the pass drains).

  Returns:
    Callable[[TierContext], list[Finding]]: The check.
  """

  def check(ctx: TierContext) -> list[Finding]:
    """Grade the worst ``idle_s`` of a running pass.

    Args:
      ctx (TierContext): Tier inputs.

    Returns:
      list[Finding]: Fail above ``STALL_EXIT_AFTER_S`` (or on a producer
      ``no progress`` line); n/a without a running pass.
    """
    stop = _gate(ctx, cid)
    if stop:
      return [stop]
    if key == "producer" and ctx.with_sig("NO-PROGRESS"):
      rows = ctx.with_sig("NO-PROGRESS")
      return [
        finding(cid, "fail", "producer exited on no progress", evidence=rows)
      ]
    vals = []
    for r in ctx.census:
      p = kv_list(r.tokens.get("pass"))
      v = ctx.group(r, "idle_s", key)
      if p.get("state") != "running" or v is None:
        continue
      if only_open_listing and p.get("listing") != "open":
        continue
      vals.append((v, r))
    if not vals:
      return [finding(cid, "n/a", f"no running-pass census with {key} idle_s")]
    worst, r = max(vals, key=lambda x: x[0])
    ctx.margin(cid, "STALL_EXIT_AFTER_S", worst, C.STALL_EXIT_AFTER_S)
    if worst > C.STALL_EXIT_AFTER_S:
      return [
        finding(
          cid,
          "fail",
          f"{key} idle {worst:.0f}s > {C.STALL_EXIT_AFTER_S:g}s",
          actual={f"{key}_idle_s": worst},
          expected={f"{key}_idle_s": C.STALL_EXIT_AFTER_S},
          evidence=[r],
        )
      ]
    return [finding(cid, "info", f"max {key} idle {worst:.0f}s")]

  return check


def check_readiness_degraded(ctx: TierContext) -> list[Finding]:
  """``METRICS-READINESS-DEGRADED``: quarantine and strict timeouts settle.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn when the deferred queue gauge ``q`` rises at
    ``DEFERRED_RISING_LINES`` census lines in a row, or strict
    ``timeouts`` rise. ``quar`` counts quarantines for the process life,
    so its rise alone is ingest lag, not a degraded producer.
  """
  cid = "METRICS-READINESS-DEGRADED"
  rows = [r for r in ctx.census if "deferred" in r.tokens]
  if len(rows) < 2:
    return [finding(cid, "n/a", "fewer than two census lines")]
  problems = []
  run = best = 0
  for a, b in itertools.pairwise(rows):
    qa, qb = ctx.group(a, "deferred", "q"), ctx.group(b, "deferred", "q")
    run = run + 1 if qa is not None and qb is not None and qb > qa else 0
    best = max(best, run)
  ctx.margin(cid, "DEFERRED_RISING_LINES", best, C.DEFERRED_RISING_LINES)
  if best >= C.DEFERRED_RISING_LINES:
    problems.append(f"deferred queue grew at {best} census lines in a row")
  rises = sum(
    1
    for a, b in itertools.pairwise(rows)
    if (ctx.group(b, "strict", "timeouts") or 0)
    > (ctx.group(a, "strict", "timeouts") or 0)
  )
  if rises:
    problems.append(f"strict readiness timeouts rose {rises}x")
  if problems:
    return [finding(cid, "warn", "; ".join(problems), evidence=rows[-1:])]
  return [finding(cid, "info", "deferred queue and strict timeouts steady")]


def _run_over(
  rows: list[Record], pred: Callable[[Record], bool]
) -> tuple[float, list[Record]]:
  """Return the longest span of consecutive rows matching ``pred``.

  Args:
    rows (list[Record]): Census rows in order.
    pred (Callable[[Record], bool]): Row condition.

  Returns:
    tuple[float, list[Record]]: Seconds and the first and last row.
  """
  start: Record | None = None
  worst, where = 0.0, []
  for r in rows:
    if not pred(r):
      start = None
      continue
    start = start or r
    if ts(r) - ts(start) > worst:
      worst, where = ts(r) - ts(start), [start, r]
  return worst, where


def check_admission(ctx: TierContext) -> list[Finding]:
  """``METRICS-ADMISSION``: memory admission never holds ready jobs alone.

  Nothing in flight always admits one job, so ready jobs with nothing in
  flight for ``STALL_EXIT_AFTER_S`` is a stalled admission.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail on that span; pass otherwise.
  """
  cid = "METRICS-ADMISSION"
  rows = [r for r in ctx.census if "queue" in r.tokens]
  if not rows:
    return [finding(cid, "n/a", "no census queue= in the window")]
  worst, where = _run_over(
    rows,
    lambda r: (
      (ctx.group(r, "queue", "ready") or 0) > 0
      and (ctx.group(r, "queue", "inflight") or 0) == 0
    ),
  )
  ctx.margin(cid, "STALL_EXIT_AFTER_S", worst, C.STALL_EXIT_AFTER_S)
  if worst > C.STALL_EXIT_AFTER_S:
    return [
      finding(
        cid,
        "fail",
        f"jobs ready with nothing in flight for {worst:.0f}s",
        evidence=where,
      )
    ]
  return [finding(cid, "info", f"longest ready-but-idle span {worst:.0f}s")]


def check_compute(ctx: TierContext) -> list[Finding]:
  """``METRICS-COMPUTE``: jobs finish while jobs are ready; no stuck batch.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when ``batch idle_s`` exceeds ``STALL_EXIT_AFTER_S``
    with jobs in flight, or the finished count stays flat over the last
    ``COMPLETED_WINDOW`` census lines that all show ready jobs.
  """
  cid = "METRICS-COMPUTE"
  rows = [r for r in ctx.census if "queue" in r.tokens]
  if not rows:
    return [finding(cid, "n/a", "no census queue= in the window")]
  for r in rows:
    idle = ctx.group(r, "batch", "idle_s")
    busy = (ctx.group(r, "queue", "inflight") or 0) > 0
    if busy:
      ctx.margin(cid, "STALL_EXIT_AFTER_S", idle, C.STALL_EXIT_AFTER_S)
    if idle is not None and idle > C.STALL_EXIT_AFTER_S and busy:
      return [
        finding(
          cid,
          "fail",
          f"batch idle {idle:.0f}s with jobs in flight",
          evidence=[r],
        )
      ]
  tail = rows[-C.COMPLETED_WINDOW :]
  ready = all((ctx.group(r, "queue", "ready") or 0) > 0 for r in tail)
  if len(tail) == C.COMPLETED_WINDOW and ready:
    sub = TierContext(ctx.tier, tail, None, ctx.started_at, ctx.end)
    if not sub.done_rises:
      return [
        finding(
          cid,
          "fail",
          f"no job finished across {C.COMPLETED_WINDOW} census lines with"
          " jobs ready",
          evidence=[tail[0], tail[-1]],
        )
      ]
  return [
    finding(cid, "info", f"{sum(ctx.done_rises):g} job(s) finished in window")
  ]


def check_failing(ctx: TierContext) -> list[Finding]:
  """``METRICS-FAILING``: no job stays in the failure backoff.

  ``failing`` counts every jid in the backoff, a single prewarm kill
  included, so a brief backoff only warns. The message names the newest
  census ``fail_kinds`` and the evidence holds the ``first failure``
  lines, so a kind that moves no ``fail=`` counter still shows.

  Args:
    ctx (TierContext): Tier inputs (census ``fail=`` and ``fail_kinds=``
      groups, ``FIRST-FAILURE`` lines).

  Returns:
    list[Finding]: Fail when the newest ``daily`` is at least
    ``FAILING_DAILY_FAIL`` or ``failing`` stayed above 0 on the last
    ``COMPLETED_WINDOW`` census lines; warn when the newest ``failing``
    is above 0.
  """
  cid = "METRICS-FAILING"
  rows = [r for r in ctx.census if "fail" in r.tokens]
  if not rows:
    return [finding(cid, "n/a", "no census fail= in the window")]
  fail = kv_list(rows[-1].tokens["fail"])
  failing = num(fail.get("failing")) or 0
  daily = num(fail.get("daily")) or 0
  kinds = rows[-1].tokens.get("fail_kinds")
  named = f" (kinds {kinds})" if kinds else ""
  # Room in the excerpt for the two census lines after the newest firsts.
  firsts = ctx.with_sig("FIRST-FAILURE")[2 - core.EVIDENCE_LINES :]
  tail = rows[-C.COMPLETED_WINDOW :]
  stuck = len(tail) == C.COMPLETED_WINDOW and all(
    ctx.group(r, "fail", "failing") for r in tail
  )
  ctx.margin(cid, "FAILING_DAILY_FAIL", daily, C.FAILING_DAILY_FAIL)
  if daily >= C.FAILING_DAILY_FAIL or stuck:
    where = (
      f"{daily:g} on the daily retry"
      if daily
      else f"failing on {C.COMPLETED_WINDOW} census lines in a row"
    )
    return [
      finding(
        cid,
        "fail",
        f"{failing:g} job(s) failing{named}, {where}",
        actual=fail,
        expected={"failing": 0, "daily": 0},
        evidence=[*firsts, tail[0], rows[-1]],
      )
    ]
  if failing:
    return [
      finding(
        cid,
        "warn",
        f"{failing:g} job(s) in the failure backoff{named}",
        actual=fail,
        evidence=[*firsts, rows[-1]],
      )
    ]
  return [finding(cid, "info", "no failing job", actual=fail)]


def check_stall_exit(ctx: TierContext) -> list[Finding]:
  """``METRICS-STALL-EXIT``: the scheduler never stall-exits.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail on a stall-exit line (``stall_reason`` named) or a
    census ``totals stall_exit`` above 0.
  """
  cid = "METRICS-STALL-EXIT"
  rows = ctx.with_sig("STALL-EXIT")
  last = ctx.last_census_with("totals")
  total = ctx.group(last, "totals", "stall_exit") if last else None
  if rows or total:
    reasons = Counter(
      m[1]
      for r in rows
      if (m := re.search(r"stall_reason=([^)]*)\)", r.message))
    )
    return [
      finding(
        cid,
        "fail",
        f"{len(rows)} stall exit(s); census stall_exit={total or 0:g}",
        actual=dict(reasons),
        expected=0,
        evidence=rows or [last],
      )
    ]
  return [finding(cid, "info", "no stall exit")]


def _pct(part: float, whole: float) -> float:
  """Return ``part`` as a percent of ``whole``.

  Args:
    part (float): Numerator.
    whole (float): Denominator (positive).

  Returns:
    float: Percent.
  """
  return 100.0 * part / whole


def _band(pct: float, warn: float, fail: float) -> str:
  """Grade a percentage against warn and fail bands.

  Args:
    pct (float): Observed percent.
    warn (float): Below this warns.
    fail (float): Below this fails.

  Returns:
    str: ``fail``, ``warn`` or ``info``.
  """
  return "fail" if pct < fail else "warn" if pct < warn else "info"


def _gate_note(n: int | None, how: str) -> str:
  """Name a count of window-coverage gate failures for a message.

  Args:
    n (int | None): Gate-failure count; None when not collected.
    how (str): How the check treated them (``not covered``, ``left out``).

  Returns:
    str: ``"; N gate-failed job(s) <how>"``, or empty without any.

  Examples:
    >>> _gate_note(2, "left out")
    '; 2 gate-failed job(s) left out'
  """
  return f"; {n} gate-failed job(s) {how}" if n else ""


def _no_telemetry(sec: dict) -> tuple[int, str]:
  """Count a section's gate failures with no telemetry and name them.

  A gate failure whose job has no telemetry at all ran on nodes that sent
  nothing for it (unmonitored nodes), so late data does not heal it.
  ``METRICS-GATE-FAILED`` and ``METRICS-FRESH-COVERAGE`` leave these jobs
  out of their grade and report them as an info count.

  Args:
    sec (dict): ``fresh_coverage`` facts with an optional
      ``gate_no_telemetry`` count (None or missing counts as 0).

  Returns:
    tuple[int, str]: The count and the message suffix (empty for 0).

  Examples:
    >>> _no_telemetry({"gate_no_telemetry": None})
    (0, '')
    >>> _no_telemetry({"gate_no_telemetry": 3})[1].split(" (")[0]
    '; 3 gate-failed job(s) with no telemetry at all left out'
  """
  n = sec.get("gate_no_telemetry") or 0
  return n, _gate_note(
    n,
    "with no telemetry at all left out (nodes that sent nothing for the"
    " job; late data does not heal them)",
  )


def _no_other_job(note: str) -> str:
  """Message of a window with no job left to grade.

  Args:
    note (str): The ``_no_telemetry`` suffix (empty when none was left out).

  Returns:
    str: The ``n/a`` message.

  Examples:
    >>> _no_other_job("")
    'no job ended 2-26 h ago'
  """
  return f"no{' other' if note else ''} job ended 2-26 h ago{note}"


def check_gate_failed(ctx: TierContext) -> list[Finding]:
  """``METRICS-GATE-FAILED``: few window jobs are coverage gate failures.

  A fresh-window job whose edge telemetry is still missing
  ``metrics_readiness_host_wait_seconds`` after its end gets a gate-failure
  catalog (``persist_window_coverage_gate_failure``) instead of metrics,
  plots and detail. Late data heals it: ingest marks the job dirty and the
  next pass computes it. A gate failure with no telemetry at all is not
  late data (its nodes sent nothing) and is only counted
  (``_no_telemetry``).

  Args:
    ctx (TierContext): Tier inputs (facts ``fresh_coverage``).

  Returns:
    list[Finding]: Share of gate failures with some telemetry among the
    coverage-window jobs that are not no-telemetry gate failures: fail
    above ``GATE_FAILED_FAIL_PCT``, warn above ``GATE_FAILED_WARN_PCT``,
    info otherwise; skipped without the count.
  """
  cid = "METRICS-GATE-FAILED"
  sec = section(ctx.facts, "fresh_coverage")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "fresh_coverage"))]
  gate, jobs = sec.get("gate_failed"), sec["jobs"]
  if gate is None:
    return [finding(cid, "skipped", "gate-failure count not collected")]
  no_tel, note = _no_telemetry(sec)
  gate, jobs = gate - no_tel, jobs - no_tel
  if not jobs:
    return [finding(cid, "n/a", _no_other_job(note))]
  pct = _pct(gate, jobs)
  warn, fail = C.GATE_FAILED_WARN_PCT, C.GATE_FAILED_FAIL_PCT
  ctx.margin(cid, "GATE_FAILED_WARN_PCT", pct, warn)
  ctx.margin(cid, "GATE_FAILED_FAIL_PCT", pct, fail)
  severity = "fail" if pct > fail else "warn" if pct > warn else "info"
  message = f"{pct:.1f}% of jobs ended 2-26 h ago are gate failures"
  if no_tel:
    message += " with some telemetry"
  if severity != "info":
    message += (
      " (window telemetry still missing metrics_readiness_host_wait_seconds"
      " after the job ended: late data, not a compute failure; each job"
      " heals when its late data lands and ingest marks it dirty)"
    )
  return [
    finding(
      cid,
      severity,
      f"{message} ({gate}/{jobs}){note}",
      actual={
        "pct": round(pct, 1),
        "gate_failed": gate,
        "jobs": jobs,
        "gate_no_telemetry": no_tel,
      },
      expected={"warn_above": warn, "fail_above": fail},
    )
  ]


def check_fresh_coverage(ctx: TierContext) -> list[Finding]:
  """``METRICS-FRESH-COVERAGE``: jobs of the coverage window have metrics.

  Args:
    ctx (TierContext): Tier inputs (facts ``fresh_coverage``).

  Returns:
    list[Finding]: Graded on the Admin Monitor Q2 bands; fail on a
    ``metrics_version`` above the contract. Window-coverage gate failures
    with some telemetry count as not covered (``with_version`` leaves them
    out); gate failures with no telemetry at all leave the denominator.
  """
  cid = "METRICS-FRESH-COVERAGE"
  sec = section(ctx.facts, "fresh_coverage")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "fresh_coverage"))]
  no_tel, note = _no_telemetry(sec)
  jobs = sec["jobs"] - no_tel
  if not jobs:
    return [finding(cid, "n/a", _no_other_job(note))]
  if sec.get("above_contract"):
    return [
      finding(
        cid,
        "fail",
        f"{sec['above_contract']} job(s) stamped above the contract",
        actual=sec,
      )
    ]
  pct = _pct(sec["with_version"], jobs)
  ctx.margin(cid, "Q2_WARN_PCT", pct, C.Q2_WARN_PCT, below=True)
  ctx.margin(cid, "Q2_FAIL_PCT", pct, C.Q2_FAIL_PCT, below=True)
  return [
    finding(
      cid,
      _band(pct, C.Q2_WARN_PCT, C.Q2_FAIL_PCT),
      f"fresh-window coverage {pct:.1f}% ({sec['with_version']}/{jobs})"
      + _gate_note((sec.get("gate_failed") or 0) - no_tel, "not covered")
      + note,
      actual={"pct": round(pct, 1), **sec},
      expected={"warn_below": C.Q2_WARN_PCT, "fail_below": C.Q2_FAIL_PCT},
    )
  ]


def check_prewarm(ctx: TierContext) -> list[Finding]:
  """``METRICS-PREWARM``: the oldest pending prewarm stays bounded.

  Args:
    ctx (TierContext): Tier inputs (census ``prewarm=oldest_s:``).

  Returns:
    list[Finding]: Fail above ``PREWARM_OLDEST_FAIL_S``.
  """
  cid = "METRICS-PREWARM"
  rows = [r for r in ctx.census if "prewarm" in r.tokens]
  if not rows:
    return [finding(cid, "n/a", "no census prewarm= in the window")]
  worst, r = max(
    ((ctx.group(r, "prewarm", "oldest_s") or 0.0, r) for r in rows),
    key=lambda x: x[0],
  )
  ctx.margin(cid, "PREWARM_OLDEST_FAIL_S", worst, C.PREWARM_OLDEST_FAIL_S)
  if worst > C.PREWARM_OLDEST_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"prewarm pending {worst:.0f}s > {C.PREWARM_OLDEST_FAIL_S:g}s",
        evidence=[r],
      )
    ]
  pool = ctx.with_sig("PREWARM-POOL-READY")
  return [
    finding(
      cid,
      "info",
      f"oldest pending prewarm {worst:.0f}s",
      evidence=pool[-1:],
    )
  ]


def check_prewarm_killed(ctx: TierContext) -> list[Finding]:
  """``METRICS-PREWARM-KILLED``: no prewarm worker is killed for going
  ``metrics_run_stall_timeout_s`` without progress.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when ``PREWARM_KILL_FAIL_JOBS`` or more workers
    were killed (distinct jobs of ``prewarm worker exceeded``, or the
    ``worker replaced`` count when larger) or one job was killed twice;
    warn on fewer kills.
  """
  cid = "METRICS-PREWARM-KILLED"
  rows = ctx.with_sig("PREWARM-KILLED")
  jids = Counter(
    m[1] for r in rows if (m := re.search(r"\bjid=([^;\s]+)", r.message))
  )
  replaced = ctx.with_sig("PREWARM-WORKER-REPLACED")
  kills = max(len(jids), len(replaced))
  repeated = sorted(j for j, n in jids.items() if n > 1)
  ctx.margin(cid, "PREWARM_KILL_FAIL_JOBS", kills, C.PREWARM_KILL_FAIL_JOBS)
  if kills:
    severity = (
      "fail" if kills >= C.PREWARM_KILL_FAIL_JOBS or repeated else "warn"
    )
    return [
      finding(
        cid,
        severity,
        f"{kills} prewarm worker(s) killed or replaced"
        + (f"; killed again: jid {', '.join(repeated)}" if repeated else ""),
        actual={"killed_jobs": len(jids), "replaced": len(replaced)},
        expected=0,
        evidence=sorted(rows + replaced, key=ts),
      )
    ]
  return [finding(cid, "info", "no prewarm worker killed")]


def check_artifacts(ctx: TierContext) -> list[Finding]:
  """``METRICS-ARTIFACTS``: coverage-window done jobs have plots and detail.

  Args:
    ctx (TierContext): Tier inputs (facts ``artifacts``).

  Returns:
    list[Finding]: Graded on the artifact bands over computed jobs only:
    the collector leaves window-coverage gate failures, whose artifacts
    the gate deletes on purpose, out of ``done`` and both artifact counts
    (``METRICS-GATE-FAILED`` grades them).
  """
  cid = "METRICS-ARTIFACTS"
  sec = section(ctx.facts, "artifacts")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "artifacts"))]
  done = sec["done"]
  if not done:
    return [finding(cid, "n/a", "no done job ended 2-26 h ago")]
  pct = _pct(min(sec["done_with_plot"], sec["done_with_detail"]), done)
  ctx.margin(cid, "ARTIFACT_WARN_PCT", pct, C.ARTIFACT_WARN_PCT, below=True)
  ctx.margin(cid, "ARTIFACT_FAIL_PCT", pct, C.ARTIFACT_FAIL_PCT, below=True)
  return [
    finding(
      cid,
      _band(pct, C.ARTIFACT_WARN_PCT, C.ARTIFACT_FAIL_PCT),
      f"done jobs with plot and detail artifacts {pct:.1f}%"
      + _gate_note(sec.get("gate_failed"), "left out"),
      actual=sec,
      expected={"warn_below": C.ARTIFACT_WARN_PCT},
    )
  ]


def check_completions(ctx: TierContext) -> list[Finding]:
  """``METRICS-COMPLETIONS``: the reporter counts the jobs that finished.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail when ``totals done`` rose during the hour before
    the newest census while its ``jobs done_1h`` reads 0; pass with the
    finished count; n/a when no job finished.
  """
  cid = "METRICS-COMPLETIONS"
  lines = ctx.with_sig("COMPUTE-COMPLETE")
  done = sum(ctx.done_rises)
  if not done and not lines:
    return [finding(cid, "n/a", "no job finished in the window")]
  last = ctx.last_census_with("jobs")
  if last is not None and ctx.group(last, "jobs", "done_1h") == 0:
    hour = [r for r in ctx.census if ts(last) - ts(r) < 3600.0]
    rose = sum(
      max(
        0.0,
        (ctx.group(b, "totals", "done") or 0)
        - (ctx.group(a, "totals", "done") or 0),
      )
      for a, b in itertools.pairwise(hour)
    )
    if rose:
      return [
        finding(
          cid,
          "fail",
          f"{rose:g} job(s) finished in the last hour but the census"
          " reports done_1h:0",
          evidence=[hour[0], last],
        )
      ]
  return [
    finding(
      cid,
      "info",
      f"{done:g} finished (census), {len(lines)} compute complete line(s)",
    )
  ]


def check_phase_b(ctx: TierContext) -> list[Finding]:
  """``METRICS-PHASE-B``: artifact catch-up scans the due days.

  Args:
    ctx (TierContext): Tier inputs (census ``phaseb=``).

  Returns:
    list[Finding]: Fail when days are due and the newest scan is older than
    ``PHASE_B_AGE_FAIL_S``, or no scan ran in that long; warn at T2 when
    ``listed`` stayed flat since the previous tier with days due.
  """
  cid = "METRICS-PHASE-B"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  r = ctx.last_census_with("phaseb")
  if r is None:
    return [finding(cid, "skipped", "no census phaseb=")]
  pb = kv_list(r.tokens["phaseb"])
  due, age = num(pb.get("days_due")) or 0, num(pb.get("last_age_s"))
  uptime = num(r.tokens.get("uptime_s")) or 0
  ctx.margin(
    cid,
    "PHASE_B_AGE_FAIL_S",
    uptime if age is None else age,
    C.PHASE_B_AGE_FAIL_S,
  )
  if age is None:
    if uptime > C.PHASE_B_AGE_FAIL_S:
      return [
        finding(cid, "fail", f"no Phase B scan in {uptime:.0f}s", evidence=[r])
      ]
    return [finding(cid, "skipped", "no Phase B scan yet", evidence=[r])]
  if due and age > C.PHASE_B_AGE_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"{due:g} day(s) due, newest scan {age:.0f}s old",
        expected=f"<= {C.PHASE_B_AGE_FAIL_S:g}s",
        evidence=[r],
      )
    ]
  prev = ((ctx.prev_summary or {}).get("last_census") or {}).get("tokens") or {}
  before = num(kv_list(prev.get("phaseb")).get("listed"))
  if (
    ctx.tier == "t2"
    and not ctx.restarted
    and before is not None
    and before == num(pb.get("listed"))
    and all(
      ctx.group(x, "phaseb", "days_due")
      for x in ctx.census
      if "phaseb" in x.tokens
    )
  ):
    return [
      finding(cid, "warn", "Phase B listed nothing since T1 with days due")
    ]
  return [finding(cid, "info", f"newest Phase B scan {age:.0f}s old")]


def _remaining(sec: dict) -> tuple[float | None, str]:
  """Return the jobs the backfill lane still owes and how it was counted.

  Args:
    sec (dict): Facts ``backfill`` section.

  Returns:
    tuple[float | None, str]: Exact NULL plus below-contract count when
    neither is capped or ``failed`` (timed out), else the planner estimate
    of NULL rows (``reltuples * null_frac``); None when the estimate is
    unknown.
  """
  below = sec.get("below_contract") or {}
  parts = [sec["null"]]
  if "n" in below or "failed" in below:
    parts.append(below)
  if not any(p.get("capped") or "failed" in p for p in parts):
    return float(sum(p["n"] for p in parts)), "exact"
  est = sec.get("estimate") or {}
  rel, frac = est.get("reltuples"), est.get("null_frac")
  if rel is None or rel < 0 or frac is None:
    return None, "capped, no planner estimate"
  return rel * frac, "planner estimate"


def trend_extra(ctx: TierContext) -> dict[str, Any]:
  """Return the update_metrics values of ``summary.trend``.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    dict[str, Any]: ``done_total`` / ``failed_total`` from the newest
    census ``totals=``, ``backfill_remaining`` (the exact facts
    ``backfill`` count, else the newest census ``backfill_db(hourly)``
    count, else the planner estimate, which stays the same until an
    ANALYZE) and ``fresh_coverage_pct`` (facts ``fresh_coverage``); None
    when the input is missing.

  Examples:
    >>> trend_extra(TierContext("t0", [], None, 0.0, 1.0))["done_total"]
  """
  totals = kv_list(ctx.census[-1].tokens.get("totals")) if ctx.census else {}
  backfill = section(ctx.facts, "backfill")
  left, how = _remaining(backfill) if backfill is not None else (None, "")
  if how != "exact" and (db := _census_db_counts(ctx)):
    left = db[-1][1]
  fresh = section(ctx.facts, "fresh_coverage") or {}
  jobs = fresh.get("jobs")
  return {
    "done_total": num(totals.get("done")),
    "failed_total": num(totals.get("failed")),
    "backfill_remaining": None if left is None else round(left),
    "fresh_coverage_pct": (
      round(_pct(fresh["with_version"], jobs), 1) if jobs else None
    ),
  }


def _free_slots(ctx: TierContext) -> bool | None:
  """Return whether the backfill lane had free slots with the brake off.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    bool | None: True when a census showed ``slots`` in flight below the
    cap with ``brake=off``; None without backfill or brake tokens.
  """
  rows = [
    r for r in ctx.census if "backfill" in r.tokens and "brake" in r.tokens
  ]
  if not rows:
    return None
  for r in rows:
    slots = pair(kv_list(r.tokens["backfill"]).get("slots"))
    if slots and slots[0] < slots[1] and r.tokens["brake"] == "off":
      return True
  return False


def _census_lane_closed(ctx: TierContext) -> float:
  """Return the jobs the backfill lane closed since the previous tier.

  Args:
    ctx (TierContext): Tier inputs (the previous tier's last census and
      this window's census ``backfill`` groups).

  Returns:
    float: Sum of the rises of ``done + skipped + failed_final`` (lifetime
    counters) between consecutive census lines; a fall (a restart) counts
    as no step, a group without ``done`` is left out.
  """
  last = ((ctx.prev_summary or {}).get("last_census") or {}).get("tokens")
  groups = [(last or {}).get("backfill")]
  groups += [r.tokens.get("backfill") for r in ctx.census]
  vals = []
  for group in groups:
    lane = kv_list(group)
    vals.append(
      sum(num(lane.get(k)) or 0 for k in ("done", "skipped", "failed_final"))
      if num(lane.get("done")) is not None
      else None
    )
  return sum(
    b - a
    for a, b in itertools.pairwise(vals)
    if a is not None and b is not None and b > a
  )


def _census_db_counts(ctx: TierContext) -> list[tuple[float, float]]:
  """Return ``(time, dirty + stale + awaiting)`` of each census line.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[tuple[float, float]]: One pair per census line whose
    ``backfill_db(hourly)`` token carries all three counts, in log order.
  """
  vals = []
  for r in ctx.census:
    m = re.search(r"backfill_db\(hourly\)=(\S*)", r.message)
    db = kv_list(m[1] if m else None)
    parts = [num(db.get(k)) for k in ("dirty", "stale", "awaiting")]
    if None not in parts:
      vals.append((ts(r), sum(parts)))
  return vals


def _census_db_remaining(ctx: TierContext) -> tuple[float, float] | None:
  """Return exact remaining jobs from the window's ``backfill_db`` counts.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    tuple[float, float] | None: ``(first, last)`` of ``dirty + stale +
    awaiting`` on the window's census lines, when they fell or span at
    least ``BACKFILL_DB_REFRESH_S`` (the counts repeat between refreshes);
    else None.
  """
  vals = _census_db_counts(ctx)
  if len(vals) < 2:
    return None
  (t0, first), (t1, last) = vals[0], vals[-1]
  if last < first or t1 - t0 >= C.BACKFILL_DB_REFRESH_S:
    return first, last
  return None


def check_backfill_progress(ctx: TierContext) -> list[Finding]:
  """``METRICS-BACKFILL-PROGRESS``: stale jobs fall between tiers.

  The census grades first: lifetime ``backfill`` done, skipped and
  failed_final counters that rose are progress. Otherwise the remaining
  count compares exact facts counts, else the census ``backfill_db``
  counts, else the planner estimate, which only passes (it is the same
  value on both tiers until an ANALYZE runs).

  Args:
    ctx (TierContext): Tier inputs (census ``backfill`` groups, facts
      ``backfill`` of this and the previous tier).

  Returns:
    list[Finding]: Fail when an exact remaining count did not fall while
    the lane had free slots with the brake off; skipped when only planner
    estimates that did not fall are left.
  """
  cid = "METRICS-BACKFILL-PROGRESS"
  if ctx.boot.get("backfill") == "off":
    return [finding(cid, "n/a", "boot_ready backfill=off")]
  closed = _census_lane_closed(ctx)
  if closed:
    return [
      finding(
        cid,
        "info",
        f"backfill lane closed {closed:g} job(s) (census backfill done,"
        " skipped, failed_final)",
      )
    ]
  sec = section(ctx.facts, "backfill")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "backfill"))]
  now, how = _remaining(sec)
  if now == 0:
    return [finding(cid, "info", "nothing left to backfill")]
  prev_sec = section(ctx.prev_facts, "backfill")
  if prev_sec is None:
    return [finding(cid, "skipped", "no previous tier backfill facts")]
  before, how_before = _remaining(prev_sec)
  if how != "exact" or how_before != "exact":
    if (db := _census_db_remaining(ctx)) is not None:
      (before, now), how = db, "census backfill_db(hourly)"
    else:
      how = "planner estimate"
      now, _ = _remaining({**sec, "null": {**sec["null"], "capped": True}})
      before, _ = _remaining(
        {**prev_sec, "null": {**prev_sec["null"], "capped": True}}
      )
      if now is None or before is None:
        return [finding(cid, "skipped", f"remaining count unknown ({how})")]
      if now >= before:
        return [
          finding(
            cid,
            "skipped",
            f"planner estimate {before:.0f} -> {now:.0f} is no exact count"
            " (unchanged until an ANALYZE)",
          )
        ]
  actual = {"before": before, "now": now, "counted": how}
  if now < before:
    return [
      finding(
        cid,
        "info",
        f"remaining {before:.0f} -> {now:.0f} ({how})",
        actual=actual,
      )
    ]
  free = _free_slots(ctx)
  if free is None:
    return [finding(cid, "skipped", "no census backfill slots / brake")]
  if not free:
    return [
      finding(
        cid, "info", "remaining flat; lane slots full or braked", actual=actual
      )
    ]
  return [
    finding(
      cid,
      "fail",
      f"remaining did not fall ({before:.0f} -> {now:.0f}, {how}) while"
      " backfill slots were free",
      actual=actual,
      expected="remaining falls between tiers",
    )
  ]


def check_backfill_slots(ctx: TierContext) -> list[Finding]:
  """``METRICS-BACKFILL-SLOTS``: the lane runs jobs while work remains.

  Args:
    ctx (TierContext): Tier inputs (census ``backfill`` slots,
    ``backfill_db(hourly)`` stale and ``brake``).

  Returns:
    list[Finding]: Fail when every census of the window shows 0 slots in
    flight with stale jobs left and the brake off.
  """
  cid = "METRICS-BACKFILL-SLOTS"
  rows = [r for r in ctx.census if "backfill" in r.tokens]
  if not rows:
    return [finding(cid, "skipped", "no census backfill= in the window")]
  if not all("brake" in r.tokens for r in rows):
    return [finding(cid, "skipped", "no census brake= (image without it)")]

  def idle(r: Record) -> bool:
    """Return True for a census with an idle unbraked lane and work left."""
    slots = pair(kv_list(r.tokens["backfill"]).get("slots"))
    m = re.search(r"backfill_db\(hourly\)=\S*\bstale:(\d+)", r.message)
    return bool(
      slots
      and slots[0] == 0
      and m
      and int(m[1]) > 0
      and r.tokens["brake"] == "off"
    )

  if len(rows) >= 2 and all(idle(r) for r in rows):
    return [
      finding(
        cid,
        "fail",
        f"backfill slots 0 in flight on all {len(rows)} census lines with"
        " stale jobs left and the brake off",
        evidence=[rows[0], rows[-1]],
      )
    ]
  return [finding(cid, "info", "backfill lane ran or had nothing to do")]


def check_backfill_cursor(ctx: TierContext) -> list[Finding]:
  """``METRICS-BACKFILL-CURSOR``: the lane's keyset cursor advances.

  Args:
    ctx (TierContext): Tier inputs (facts ``backfill_cursor`` of this and
      the previous tier, ``backfill`` remaining).

  Returns:
    list[Finding]: Fail when the cursor row did not change since the
    previous tier while stale jobs remain.
  """
  cid = "METRICS-BACKFILL-CURSOR"
  cur = section(ctx.facts, "backfill_cursor")
  if cur is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "backfill_cursor"))]
  prev = section(ctx.prev_facts, "backfill_cursor")
  if prev is None:
    return [finding(cid, "skipped", "no previous tier backfill_cursor facts")]
  if not cur["present"] and not prev["present"]:
    return [
      finding(
        cid,
        "n/a",
        "no cursor row in either tier (METRICS-BACKFILL-PROGRESS grades the"
        " lane)",
      )
    ]
  sec = section(ctx.facts, "backfill")
  left, _ = _remaining(sec) if sec is not None else (None, "")
  same = (cur["value"], cur["updated_at"]) == (
    prev["value"],
    prev["updated_at"],
  )
  if same and left:
    return [
      finding(
        cid,
        "fail",
        f"backfill cursor unchanged since the previous tier with {left:.0f}"
        " jobs left",
        actual=cur,
      )
    ]
  return [finding(cid, "info", "backfill cursor moved", actual=cur)]


def check_backfill_failed_final(ctx: TierContext) -> list[Finding]:
  """``METRICS-BACKFILL-FAILED-FINAL``: no job is closed out as failed.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail on ``ACTION_REQUIRED kind=backfill_failed_final``;
    warn when coverage-window jobs hold failed_final rows.
  """
  cid = "METRICS-BACKFILL-FAILED-FINAL"
  rows = ctx.with_sig("BACKFILL-FAILED-FINAL")
  if rows:
    return [
      finding(
        cid,
        "fail",
        f"{len(rows)} backfill job(s) closed out failed_final",
        evidence=rows,
      )
    ]
  sec = section(ctx.facts, "failed_final")
  if sec is not None and sec["n_jobs"]:
    return [
      finding(
        cid,
        "warn",
        f"{sec['n_jobs']} job(s) ended 2-26 h ago hold failed_final rows",
        actual=sec,
      )
    ]
  return [finding(cid, "info", "no failed_final close-out")]


def check_partial_final(ctx: TierContext) -> list[Finding]:
  """``METRICS-PARTIAL-FINAL``: partial computes wait for quiescence.

  Args:
    ctx (TierContext): Tier inputs (facts ``partial_final``).

  Returns:
    list[Finding]: Fail when a backfill job ended after the quiescence
    cutoff was computed partial (fresh-window partials are legitimate).
  """
  cid = "METRICS-PARTIAL-FINAL"
  sec = section(ctx.facts, "partial_final")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "partial_final"))]
  if sec["backfill_before_quiescence"]:
    return [
      finding(
        cid,
        "fail",
        f"{sec['backfill_before_quiescence']} backfill job(s) partial before"
        " the quiescence cutoff",
        actual=sec,
      )
    ]
  return [
    finding(
      cid,
      "info",
      f"no early partial_final ({sec['fresh_window']} fresh-window partials)",
    )
  ]


def check_gpu_flops_rows(ctx: TierContext) -> list[Finding]:
  """``METRICS-GPU-FLOPS-ROWS``: NVIDIA FLOP-rate samples reach host_data.

  The monitor writes ``gpu_flops_rate`` and ``gpu_util`` on every sample of
  a device, so fewer ``gpu_flops_rate`` rows mean ingest dropped samples
  (a DCGM blank test by magnitude drops GB200 rates above 2**47). The
  window must start after the pipeline start, so every row in it was
  ingested by the deployed code.

  Args:
    ctx (TierContext): Tier inputs (facts ``nvidia_gpu_flops_rows``).

  Returns:
    list[Finding]: Fail when a device has ``gpu_flops_rate`` rows but fewer
    than its ``gpu_util`` rows; info without NVIDIA rows or without the
    FLOP estimate.
  """
  cid = "METRICS-GPU-FLOPS-ROWS"
  key = "nvidia_gpu_flops_rows"
  sec = section(ctx.facts, key)
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, key))]
  try:
    start = datetime.fromisoformat(sec["window_start"]).timestamp()
  except TypeError, ValueError:
    return [finding(cid, "skipped", f"window {sec['window_start']!r}")]
  if start < ctx.started_at:
    return [
      finding(cid, "skipped", "window starts before the pipeline started")
    ]
  if not sec["devices"]:
    return [finding(cid, "info", "no nvidia_gpu rows in the window")]
  if sec["short"]:
    return [
      finding(
        cid,
        "fail",
        f"{sec['short']} of {sec['devices']} NVIDIA GPU(s) lost"
        f" {sec['missing_rows']} gpu_flops_rate sample(s) at ingest"
        f" ({', '.join(sec['examples'])})",
        actual=sec,
        expected="gpu_flops_rate rows == gpu_util rows per device",
      )
    ]
  return [
    finding(
      cid,
      "info",
      f"{sec['devices']} NVIDIA GPU(s), {sec['with_flops']} with"
      " gpu_flops_rate rows, none short",
    )
  ]


def check_opa_traffic(ctx: TierContext) -> list[Finding]:
  """``METRICS-OPA-TRAFFIC-NOT-MEASURED``: Omni-Path ports count traffic.

  ``port_xmit_data`` is a cumulative flit counter and the monitor collects
  only ports whose link is up (subnet-manager traffic alone moves it), so
  a port that reads 0 on every sample of the window, or only sentinels,
  does not measure its traffic. Researchers read a flat 0 as a job with no
  network use. Only-sentinel ports fail while another port of the fleet
  counts (the monitor's sources work there); when no port counts, the
  whole fleet lacks a source and the finding warns.

  Args:
    ctx (TierContext): Tier inputs (facts ``opa_traffic``).

  Returns:
    list[Finding]: Fail on a flat-zero port, or an only-sentinel port while
    another port counts; warn when every port reports only sentinels; n/a
    without ``host_opa`` rows; info when every port counts.
  """
  cid = "METRICS-OPA-TRAFFIC-NOT-MEASURED"
  sec = section(ctx.facts, "opa_traffic")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "opa_traffic"))]
  if not sec["ports"]:
    return [
      finding(cid, "n/a", f"no host_opa {sec['event']} rows in the window")
    ]
  problems = []
  if sec["flat_zero"]:
    problems.append(
      f"{sec['flat_zero']} port(s) read {sec['event']} 0 on every sample"
      f" ({', '.join(sec['flat_zero_examples'])})"
    )
  if sec["sentinel_only"]:
    problems.append(
      f"{sec['sentinel_only']} port(s) sent only sentinels"
      f" ({', '.join(sec['sentinel_only_examples'])})"
    )
  scope = f"{sec['counting']} of {sec['ports']} host_opa port(s) count"
  if not problems:
    return [finding(cid, "info", f"{scope} {sec['event']}")]
  severity = "fail" if sec["flat_zero"] or sec["counting"] else "warn"
  return [
    finding(
      cid,
      severity,
      f"{scope}; {'; '.join(problems)}",
      actual=sec,
      expected=f"every host_opa port reads {sec['event']} above 0",
    )
  ]


def check_power_metrics_stored(ctx: TierContext) -> list[Finding]:
  """``METRICS-POWER-METRICS-STORED``: contract-20 power metrics persist.

  The facts read the newest jobs stamped at the deployed contract. Every
  persist (compute, gate failure, failed_final) writes a value or a
  ``no_data_reason`` for each power metric, and ``node_gflop_per_wh`` is a
  value whenever ``avg_flops`` and at least ``POWER_MIN_ENERGY_WH`` of
  ``job_cpu_gpu_watt_hours`` are (same node energy). ``cpu_energy_wh``
  may lack a value per job (module power, a host with one CPU sample),
  but not on every job with node energy.

  Args:
    ctx (TierContext): Tier inputs (facts ``power_metrics``).

  Returns:
    list[Finding]: Fail when a job lacks a power metric row, a job with
    FLOPs and node energy has no ``node_gflop_per_wh`` value, or no job
    with node energy has a ``cpu_energy_wh`` value; skipped without a job
    at the contract; info with the counts otherwise.
  """
  cid = "METRICS-POWER-METRICS-STORED"
  sec = section(ctx.facts, "power_metrics")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "power_metrics"))]
  jobs = sec["jobs"]
  if not jobs:
    return [
      finding(cid, "skipped", f"no job stamped at contract {sec['contract']}")
    ]
  metrics = sec["metrics"]
  lost = {m: c["neither"] for m, c in metrics.items() if c["neither"]}
  problems = [f"{m} missing on {n} job(s)" for m, n in sorted(lost.items())]
  if sec["node_missing"]:
    problems.append(
      f"node_gflop_per_wh has no value on {sec['node_missing']} of"
      f" {sec['node_expected']} job(s) with avg_flops and node energy"
      f" (e.g. jid {sec['node_missing_example']})"
    )
  if sec["cpu_expected"] and not sec["cpu_with_value"]:
    problems.append(
      f"cpu_energy_wh has no value on any of {sec['cpu_expected']} job(s)"
      " with node energy"
    )
  scope = f"newest {jobs} job(s) at contract {sec['contract']}"
  if problems:
    return [
      finding(
        cid,
        "fail",
        f"{scope}: {'; '.join(problems)}",
        actual=sec,
        expected="a value or a no_data_reason per power metric and job",
      )
    ]
  values = ", ".join(
    f"{m}={c['with_value']}" for m, c in metrics.items() if c["with_value"]
  )
  return [
    finding(
      cid,
      "info",
      f"{scope}: every power metric stored; values: {values or 'none'}",
    )
  ]


def check_dirty_stale(ctx: TierContext) -> list[Finding]:
  """``METRICS-DIRTY-STALE``: late-data stamps are consumed.

  Args:
    ctx (TierContext): Tier inputs (facts ``backfill.dirty``).

  Returns:
    list[Finding]: Fail when the oldest ``metrics_dirty_at`` is older than
    ``DIRTY_OLDEST_FAIL_S``.
  """
  cid = "METRICS-DIRTY-STALE"
  sec = section(ctx.facts, "backfill")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "backfill"))]
  dirty = sec["dirty"]
  if not dirty["n"] or not dirty["oldest"]:
    return [finding(cid, "info", "no dirty job")]
  try:
    oldest = datetime.fromisoformat(dirty["oldest"]).timestamp()
  except ValueError:
    return [finding(cid, "skipped", f"oldest {dirty['oldest']!r} unparsable")]
  age = float((ctx.facts or {}).get("collected_at") or ctx.end) - oldest
  ctx.margin(cid, "DIRTY_OLDEST_FAIL_S", age, C.DIRTY_OLDEST_FAIL_S)
  if age > C.DIRTY_OLDEST_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"{dirty['n']} dirty job(s), oldest stamp {age / 86400:.1f} days old",
        actual=dirty,
        expected=f"oldest <= {C.DIRTY_OLDEST_FAIL_S / 86400:g} day",
      )
    ]
  return [finding(cid, "info", f"{dirty['n']} dirty, oldest {age:.0f}s")]


def check_late_rows_unstamped(ctx: TierContext) -> list[Finding]:
  """``METRICS-LATE-ROWS-UNSTAMPED``: late host rows stamp their job dirty.

  Every ingest write (sync_timedb COPY and ``db_skip``, listend's live
  flush) stamps ``metrics_dirty_at`` on the ended jobs its rows overlap, so
  a processed job never keeps host rows outside the telemetry bounds of its
  persisted metrics without a stamp. A job that ended after the pipeline
  started had its metrics and every late row written by this image.

  Args:
    ctx (TierContext): Tier inputs (facts ``late_rows``).

  Returns:
    list[Finding]: Fail when a job that ended after the pipeline start has
    late rows and no stamp; warn when only jobs that ended before it do
    (the old image may have written their rows); info otherwise.
  """
  cid = "METRICS-LATE-ROWS-UNSTAMPED"
  sec = section(ctx.facts, "late_rows")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "late_rows"))]
  if not sec["late"]:
    return [
      finding(
        cid,
        "info",
        f"none of {sec['jobs']} processed job(s) has late host rows"
        " without a dirty stamp",
      )
    ]
  after = [
    j["jid"]
    for j in sec["late"]
    if j.get("end_time")
    and datetime.fromisoformat(j["end_time"]).timestamp() >= ctx.started_at
  ]
  named = after or [j["jid"] for j in sec["late"]]
  ended = "ended after the pipeline start" if after else "ended before it"
  return [
    finding(
      cid,
      "fail" if after else "warn",
      f"{len(sec['late'])} of {sec['jobs']} processed job(s) have host rows"
      " outside their persisted telemetry bounds and no metrics_dirty_at;"
      f" {len(named)} {ended} (jid {', '.join(named[:5])})",
      actual=sec,
      expected="late host rows stamp metrics_dirty_at at ingest",
    )
  ]


def check_pub_ef(ctx: TierContext) -> list[Finding]:
  """``METRICS-PUB-EF``: the /pub/ EF refresher keeps refreshing.

  Args:
    ctx (TierContext): Tier inputs (census ``pub_ef_age_s``).

  Returns:
    list[Finding]: Fail above ``PUB_EF_AGE_FAIL_S``, or no refresh in that
    long of uptime.
  """
  cid = "METRICS-PUB-EF"
  stop = _gate(ctx, cid)
  if stop:
    return [stop]
  r = ctx.last_census_with("pub_ef_age_s")
  if r is None:
    return [finding(cid, "skipped", "no census pub_ef_age_s=")]
  age = num(r.tokens["pub_ef_age_s"])
  uptime = num(r.tokens.get("uptime_s")) or 0
  ctx.margin(
    cid,
    "PUB_EF_AGE_FAIL_S",
    uptime if age is None else age,
    C.PUB_EF_AGE_FAIL_S,
  )
  if age is None:
    if uptime > C.PUB_EF_AGE_FAIL_S:
      return [
        finding(
          cid, "fail", f"no /pub/ EF refresh in {uptime:.0f}s", evidence=[r]
        )
      ]
    return [
      finding(
        cid,
        "skipped",
        "first /pub/ EF refresh not finished",
        tags=[TOO_EARLY_TAG],
      )
    ]
  if age > C.PUB_EF_AGE_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"/pub/ EF refresh {age:.0f}s old > {C.PUB_EF_AGE_FAIL_S:g}s",
        evidence=[r],
      )
    ]
  return [finding(cid, "info", f"/pub/ EF refreshed {age:.0f}s ago")]


def check_pub_ef_degraded(ctx: TierContext) -> list[Finding]:
  """``METRICS-PUB-EF-DEGRADED``: /pub/ EF refreshes finish cleanly.

  A background refresh that degrades logs two lines (the phase's
  ``artifacts degraded`` and the refresher's ``refresh degraded
  consecutive=``); a blocking one logs only the first. Both count as one
  event. Missing or old artifacts are ``METRICS-PUB-EF``'s to grade.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail on a ``refresh failed`` line, ``consecutive=`` at
    ``PUB_EF_CONSECUTIVE_FAIL`` or more, worker exceptions or an error in
    the stats, more than one degraded event, or a degraded event without a
    watchdog timeout; warn on one watchdog-only event; else a pass.

  Examples:
    >>> c = TierContext("t1", [], {}, 0.0, 60.0)
    >>> check_pub_ef_degraded(c)[0].severity
    'info'
  """
  cid = "METRICS-PUB-EF-DEGRADED"
  failed = ctx.with_sig("PUB-EF-FAILED")
  records = ctx.with_sig("PUB-EF-DEGRADED")
  phases = ctx.with_sig("PUB-EF-ARTIFACTS-DEGRADED")
  degraded = records + phases
  rows = sorted(failed + degraded, key=ts)
  if not rows:
    return [finding(cid, "info", "no /pub/ EF degraded or failed line")]
  events = max(len(records), len(phases))
  consecutive = max(
    (
      int(m[1])
      for r in records
      if (m := re.search(r"consecutive=(\d+)", r.message))
    ),
    default=0,
  )
  problems = [
    text
    for bad, text in (
      (failed, f"{len(failed)} refresh failed line(s)"),
      (
        consecutive >= C.PUB_EF_CONSECUTIVE_FAIL,
        f"consecutive={consecutive} degraded refreshes",
      ),
      (
        any(_PUB_EF_ERROR_RE.search(r.message) for r in degraded),
        "worker exceptions or an error in the stats",
      ),
      (events > 1, f"{events} degraded refreshes"),
      (
        not all(_PUB_EF_WATCHDOG_RE.search(r.message) for r in degraded),
        "degraded without a watchdog timeout",
      ),
    )
    if bad
  ]
  actual = {"events": events, "consecutive": consecutive, "lines": len(rows)}
  if problems:
    return [
      finding(cid, "fail", "; ".join(problems), actual=actual, evidence=rows)
    ]
  return [
    finding(
      cid,
      "warn",
      "one /pub/ EF refresh hit the no-progress watchdog (its pending"
      " periods still finish)",
      actual=actual,
      evidence=rows,
    )
  ]


def _local_dates(ctx: TierContext, since: float) -> set[str]:
  """Return the local calendar dates between ``since`` and the window end.

  Args:
    ctx (TierContext): Tier inputs (records carry the local offset).
    since (float): Unix start.

  Returns:
    set[str]: ``YYYY-MM-DD`` dates, in the offset of the first record.
  """
  tz = ctx.records[0].ts.tzinfo if ctx.records else None
  start = datetime.fromtimestamp(since, tz=tz).date()
  end = datetime.fromtimestamp(ctx.end, tz=tz).date()
  return {
    (start + timedelta(days=i)).isoformat()
    for i in range((end - start).days + 1)
  }


def rollovers(ctx: TierContext) -> list[str]:
  """Return every ``window_rollover today=`` of the deploy so far.

  Args:
    ctx (TierContext): Tier inputs (previous summary ``rollovers`` and this
      window's lines).

  Returns:
    list[str]: ``today=`` values in order.
  """
  before = list((ctx.prev_summary or {}).get("rollovers") or [])
  return before + [
    m[1]
    for r in ctx.with_sig("WINDOW-ROLLOVER")
    if (m := re.search(r"window_rollover today=(\S+)", r.message))
  ]


def check_rollover(ctx: TierContext) -> list[Finding]:
  """``METRICS-ROLLOVER``: the window rolls over once per local day.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Fail on two rollovers for one day, or none although the
    deploy crossed a local midnight.
  """
  cid = "METRICS-ROLLOVER"
  seen = rollovers(ctx)
  twice = sorted(d for d, n in Counter(seen).items() if n > 1)
  if twice:
    return [
      finding(cid, "fail", f"more than one rollover for {', '.join(twice)}")
    ]
  if seen:
    return [finding(cid, "info", f"rollovers: {', '.join(seen)}")]
  if len(_local_dates(ctx, ctx.started_at)) > 1:
    return [
      finding(
        cid, "fail", "no window_rollover since the deploy crossed midnight"
      )
    ]
  return [finding(cid, "n/a", "the deploy has not crossed a local midnight")]


def check_gc_memory(ctx: TierContext) -> list[Finding]:
  """``METRICS-GC-MEMORY``: GC pauses and RSS stay within bounds.

  Args:
    ctx (TierContext): Tier inputs (newest census ``gc=``, ``mem_gib=``).

  Returns:
    list[Finding]: Warn when GC pauses exceed ``GC_PAUSE_SHARE_WARN`` of
    uptime or RSS exceeds the memory budget.
  """
  cid = "METRICS-GC-MEMORY"
  r = ctx.last_census_with("gc")
  if r is None:
    return [finding(cid, "n/a", "no census gc= in the window")]
  problems = []
  pause, uptime = ctx.group(r, "gc", "pause_s"), num(r.tokens.get("uptime_s"))
  if pause is not None and uptime:
    ctx.margin(
      cid, "GC_PAUSE_SHARE_WARN", pause / uptime, C.GC_PAUSE_SHARE_WARN
    )
  if pause is not None and uptime and pause / uptime > C.GC_PAUSE_SHARE_WARN:
    problems.append(f"GC pauses {100 * pause / uptime:.1f}% of uptime")
  rss = ctx.group(r, "mem_gib", "rss")
  budget = ctx.group(r, "mem_gib", "budget") or num(
    ctx.boot.get("memory_budget_gib")
  )
  if rss is not None and budget and rss > budget:
    problems.append(f"rss {rss:g} GiB > budget {budget:g} GiB")
  if problems:
    return [finding(cid, "warn", "; ".join(problems), evidence=[r])]
  return [finding(cid, "info", "GC and RSS within bounds")]


def check_perf_rank(ctx: TierContext) -> list[Finding]:
  """``METRICS-PERF-RANK``: the Performance rank refresher works.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn on listing or per-job failures; pass on fill or
    reconcile lines; n/a at T1/T2 without lines (laps are long). A T0
    without lines is skipped, tagged ``too-early`` while its
    ``thread_start role=performance-rank`` is younger than
    ``RANK_PROGRESS_LOG_INTERVAL_S`` (a filling refresher logs nothing
    sooner).

  Examples:
    >>> check_perf_rank(TierContext("t1", [], {}, 0.0, 60.0))[0].severity
    'n/a'
  """
  cid = "METRICS-PERF-RANK"
  stop = _gate(ctx, cid, telemetry=False)
  if stop:
    return [stop]
  bad = ctx.with_sig("RANK-LISTING-FAILED") + ctx.with_sig("RANK-JID-FAILED")
  if bad:
    return [
      finding(
        cid,
        "warn",
        f"{len(bad)} performance rank failure line(s)",
        evidence=bad,
      )
    ]
  ok = [
    r
    for s in ("RANK-FILLING", "RANK-FILL-DONE", "RANK-RECONCILE")
    for r in ctx.with_sig(s)
  ]
  if ok:
    return [finding(cid, "info", f"{len(ok)} performance rank line(s)")]
  if ctx.tier == "t0":
    starts = [
      ts(r)
      for r in ctx.of_kind("thread_start")
      if r.tokens.get("role") == "performance-rank"
    ]
    waited = ctx.end - starts[-1] if starts else None
    if waited is not None and waited < C.RANK_PROGRESS_LOG_INTERVAL_S:
      return [
        finding(
          cid,
          "skipped",
          f"no performance rank line {waited:.0f}s after its thread_start"
          f" (a filling refresher logs every"
          f" {C.RANK_PROGRESS_LOG_INTERVAL_S:g}s)",
          tags=[TOO_EARLY_TAG],
        )
      ]
    return [finding(cid, "skipped", "no performance rank line since boot")]
  return [
    finding(cid, "n/a", "no performance rank line (reconcile laps are long)")
  ]


def check_errors(ctx: TierContext) -> list[Finding]:
  """``METRICS-ERRORS``: ERROR/WARN lines no other check grades.

  Args:
    ctx (TierContext): Tier inputs.

  Returns:
    list[Finding]: Warn with a count per line class (digits folded).
  """
  cid = "METRICS-ERRORS"
  rows = [
    r for r in ctx.records if r.level in ("error", "warn") and not r.sig_ids
  ]
  if not rows:
    return [finding(cid, "info", "no unclassified ERROR/WARN line")]
  classes = Counter(_DIGITS_RE.sub("N", r.message)[:80] for r in rows)
  return [
    finding(
      cid,
      "warn",
      f"{len(rows)} ERROR/WARN line(s) in {len(classes)} class(es)",
      actual=dict(classes.most_common(10)),
      evidence=rows,
    )
  ]


CHECKS: tuple[CheckSpec, ...] = tuple(
  replace(spec, doc_anchor=f"{SM}#section-71-deploy-smoke-checks")
  for spec in (
    CheckSpec("METRICS-LOG-WINDOW", TIERS, check_log_window),
    CheckSpec("METRICS-TELEMETRY", TIERS, check_telemetry),
    CheckSpec("METRICS-T0-BOOT-READY", ("t0",), check_boot_ready),
    CheckSpec("METRICS-T0-PREVIOUS-EXIT", ("t0",), check_previous_exit),
    CheckSpec("METRICS-T0-BOOT-CONFIG", ("t0",), check_boot_config),
    CheckSpec("METRICS-T0-ROLES", ("t0",), check_roles),
    CheckSpec("METRICS-CODON", TIERS, check_codon),
    CheckSpec("METRICS-T0-PSYCOPG-IMPL", ("t0",), check_psycopg_impl),
    CheckSpec("METRICS-RESTART", TIERS, check_restart),
    CheckSpec("METRICS-LAST-EXIT-RECORD", TIERS, check_last_exit_record),
    CheckSpec("METRICS-CENSUS-ALIVE", TIERS, check_census_alive),
    CheckSpec("METRICS-TOTALS-RESET", TIERS, check_totals_reset),
    CheckSpec("METRICS-CENSUS-ERROR", TIERS, check_census_error),
    CheckSpec("METRICS-PASS-CADENCE", TIERS, check_pass_cadence),
    CheckSpec("METRICS-LISTING-PROGRESS", ("t0", "t1"), check_listing_progress),
    CheckSpec("METRICS-LISTING-STALL", TIERS, check_listing_stall),
    CheckSpec("METRICS-LISTING-FAILED", TIERS, check_listing_failed),
    CheckSpec(
      "METRICS-RESCAN", TIERS, _idle_check("METRICS-RESCAN", "rescan", False)
    ),
    CheckSpec(
      "METRICS-RESCAN-FAILED",
      TIERS,
      _lines_check(
        "METRICS-RESCAN-FAILED",
        ("RESCAN-FAILED",),
        "candidate rescan failed",
        "warn",
      ),
    ),
    CheckSpec(
      "METRICS-PRODUCER",
      TIERS,
      _idle_check("METRICS-PRODUCER", "producer", True),
    ),
    CheckSpec("METRICS-READINESS-DEGRADED", TIERS, check_readiness_degraded),
    CheckSpec("METRICS-ADMISSION", TIERS, check_admission),
    CheckSpec("METRICS-COMPUTE", TIERS, check_compute),
    CheckSpec("METRICS-FAILING", TIERS, check_failing),
    CheckSpec(
      "METRICS-DB-UNAVAILABLE",
      TIERS,
      _lines_check(
        "METRICS-DB-UNAVAILABLE",
        ("DB-UNAVAILABLE",),
        "database unavailable, exiting",
      ),
    ),
    CheckSpec("METRICS-STALL-EXIT", TIERS, check_stall_exit),
    CheckSpec("METRICS-FRESH-COVERAGE", T12, check_fresh_coverage),
    CheckSpec("METRICS-GATE-FAILED", T12, check_gate_failed),
    CheckSpec("METRICS-PREWARM", TIERS, check_prewarm),
    CheckSpec(
      "METRICS-FIRST-LAST-BOUND",
      TIERS,
      _lines_check(
        "METRICS-FIRST-LAST-BOUND",
        ("FIRST-LAST-BOUND",),
        "first_last bisection bound",
      ),
    ),
    CheckSpec("METRICS-PREWARM-KILLED", TIERS, check_prewarm_killed),
    CheckSpec("METRICS-ARTIFACTS", T12, check_artifacts),
    CheckSpec("METRICS-COMPLETIONS", TIERS, check_completions),
    CheckSpec("METRICS-PHASE-B", T12, check_phase_b),
    CheckSpec("METRICS-BACKFILL-PROGRESS", T12, check_backfill_progress),
    CheckSpec("METRICS-BACKFILL-SLOTS", T12, check_backfill_slots),
    CheckSpec("METRICS-BACKFILL-CURSOR", T12, check_backfill_cursor),
    CheckSpec(
      "METRICS-BACKFILL-FAILED-FINAL", TIERS, check_backfill_failed_final
    ),
    CheckSpec("METRICS-PARTIAL-FINAL", ("t2",), check_partial_final),
    CheckSpec("METRICS-DIRTY-STALE", T12, check_dirty_stale),
    CheckSpec("METRICS-LATE-ROWS-UNSTAMPED", T12, check_late_rows_unstamped),
    CheckSpec("METRICS-GPU-FLOPS-ROWS", T12, check_gpu_flops_rows),
    CheckSpec("METRICS-OPA-TRAFFIC-NOT-MEASURED", TIERS, check_opa_traffic),
    CheckSpec("METRICS-POWER-METRICS-STORED", T12, check_power_metrics_stored),
    CheckSpec("METRICS-PUB-EF", TIERS, check_pub_ef),
    CheckSpec("METRICS-PUB-EF-DEGRADED", TIERS, check_pub_ef_degraded),
    CheckSpec("METRICS-ROLLOVER", ("t2",), check_rollover),
    CheckSpec("METRICS-GC-MEMORY", TIERS, check_gc_memory),
    CheckSpec("METRICS-PERF-RANK", TIERS, check_perf_rank),
    CheckSpec("METRICS-ERRORS", TIERS, check_errors),
  )
)
CHECK_IDS: tuple[str, ...] = tuple(spec.id for spec in CHECKS)

"""listend tier checks: pure functions of one tier's log, facts and baseline.

Every check takes a ``ListendContext`` and returns at least one
``site_smoke.finding.Finding`` whose id is the check id. Missing input is
``skipped`` (exit 1, never a pass; tagged ``too-early`` when a T0 run came
before listend could have logged the signal) or ``n/a`` with the reason. A
pass is severity ``info`` tagged ``pass``. Findings leave ``covers`` empty,
so the registry's components for the check id are attached
(``smoke_core.registry.attach_covers``).

Inputs: the listend records of the window (``[listend:<role>]`` lines), the
collector's ``facts.json`` (archive census, last-exit record, Valkey key
ages, ``current`` vs ``recent_host``, live sample completeness), the
wrapper's ``rabbitmq_queues.txt`` / ``.rc`` capture and the rabbitmq-watcher
lines of the tier's ``pipeline.log`` (both read from the tier dir:
``context_for``).

``CHECKS`` lists every check with the tiers that run it;
``CENSUS_DEPENDENT`` names the checks that need the census, boot_ready,
thread_start or last-exit telemetry and report ``skipped`` on an image
without it.

Stdlib only: the analyzer runs it in the pipeline image.

Attributes:
  T0 (tuple[str, ...]): T0 only.
  T12 (tuple[str, ...]): T1 and T2.
  T2 (tuple[str, ...]): T2 only.
  TOTAL_KEYS (tuple[str, ...]): Census ``*_total`` tokens that never fall
    within one process.
  HANDLED (frozenset[str]): Signature ids whose lines other checks grade
    (kept out of ``LISTEND-COMPONENT-ERROR``).
  CLASS_DIGITS_RE (re.Pattern[str]): Digit runs folded in an error class.
  CHECKS (tuple[CheckSpec, ...]): Every check in report order.
  CHECK_IDS (tuple[str, ...]): Every check id.
  CENSUS_DEPENDENT (frozenset[str]): Checks with no fallback on an image
    without the listend telemetry lines.
"""

from __future__ import annotations

import itertools
import math
import re
from collections import Counter
from dataclasses import replace
from functools import cached_property
from pathlib import Path
from typing import Any, ClassVar

from site_smoke.finding import Finding
from smoke_core import checks as core
from smoke_core.checks import (
  CheckSpec,
  finding,
  kv_list,
  num,
  section,
  section_why,
  too_few,
  ts,
)
from smoke_core.logparse import Record, parse_lines
from smoke_core.registry import TOO_EARLY_TAG
from smoke_core.signature import TIERS

from listend_smoke import components as C
from listend_smoke.rabbitmq_facts import (
  load_rabbitmq_boot,
  load_rabbitmq_queues,
)
from listend_smoke.signatures import LD, SIG, SIGNATURES, WATCHER_MARK, group

T0 = ("t0",)
T12 = ("t1", "t2")
T2 = ("t2",)
TOTAL_KEYS = (
  "consumed_total",
  "archived_total",
  "acked_total",
  "nack_error_total",
  "archive_hold_total",
  "space_pause_total",
  "dup_skipped_total",
  "stale_unarchived_total",
  "rotate_total",
  "archive_err_total",
  "valkey_write_total",
  "valkey_drop_total",
  "db_submit_total",
  "reconnect_total",
  "db_ok_total",
  "db_err_total",
  "db_parse_err_total",
  "db_drop_total",
)
HANDLED = frozenset(
  {
    "ACTION-REQUIRED",
    "CENSUS-ERROR",
    "CONNECT-ERROR",
    "CONSUME-ERROR",
    "PROCESSING-ERROR",
    "UNKNOWN-DELIVERY-TAG",
    "ACK-SCHEDULE-FAILED",
    "NACK-AFTER-ERROR-FAILED",
    "QUEUE-DEPTH-FAILED",
    "DB-WORKER-RESPAWN",
    "DB-SUBMIT-FAILED",
    "DB-PARSE-FAILED",
    "DB-POOL-START-FAILED",
    "ARCHIVE-POOL-START-FAILED",
    "DB-QUEUE-CLIPPED",
    "PG-SLOT-WARN",
  }
)
CLASS_DIGITS_RE = re.compile(r"\d+")
_LINE_SIGS = tuple(
  s for s in SIGNATURES if s.kind != "token" and s.origin != "facts"
)


class ListendContext(core.TierContext):
  """``smoke_core.checks.TierContext`` plus the listend window views.

  The shared base holds the tier inputs and the record views; this class
  adds census deltas, the consumer count, the live DB state, the broker
  queue capture and the rabbitmq-watcher lines. ``tier_dir`` is a class
  attribute set by ``context_for`` (the shared driver builds the context
  from the ``TierContext`` fields only).

  Attributes:
    tier_dir (Path | None): Tier dir holding ``pipeline.log`` and the
      rabbitmq capture, or None (unit tests set the cached views instead).
  """

  tier_dir: ClassVar[Path | None] = None

  @cached_property
  def rabbitmq(self) -> dict:
    """Return the broker queue capture of this tier.

    Returns:
      dict: ``rabbitmq_facts.load_rabbitmq_queues`` outcome; ``missing``
      without a tier dir.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).rabbitmq["status"]
      'missing'
    """
    if self.tier_dir is None:
      return {"status": "missing", "reason": "no tier dir", "queues": []}
    return load_rabbitmq_queues(str(self.tier_dir))

  @cached_property
  def rabbitmq_boot(self) -> dict:
    """Return the broker boot record of this tier.

    Returns:
      dict: ``rabbitmq_facts.load_rabbitmq_boot`` outcome; ``missing``
      without a tier dir.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).rabbitmq_boot["status"]
      'missing'
    """
    if self.tier_dir is None:
      return {"status": "missing", "reason": "no tier dir"}
    return load_rabbitmq_boot(str(self.tier_dir))

  @cached_property
  def watcher(self) -> list[Record]:
    """Return the rabbitmq-watcher lines of the window.

    Returns:
      list[Record]: Records of lines carrying ``WATCHER_MARK`` at or after
      the window start (empty without a tier dir).

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).watcher
      []
    """
    if self.tier_dir is None:
      return []
    path = self.tier_dir / "pipeline.log"
    if not path.is_file():
      return []
    with open(path, encoding="utf-8", errors="replace", newline="") as fh:
      rows = parse_lines((ln for ln in fh if WATCHER_MARK in ln), _LINE_SIGS)
    return [r for r in rows if ts(r) >= self.window_start]

  @cached_property
  def telemetry(self) -> bool:
    """Return whether the window shows the census / boot_ready telemetry.

    Returns:
      bool: True when a ``listend census`` or ``boot_ready`` line is there.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).telemetry
      False
    """
    return bool(self.census) or self.boot_record is not None

  @cached_property
  def early(self) -> str | None:
    """Say why a T0 window is too short for listend's first signals.

    Returns:
      str | None: The reason when the T0 capture ended before boot_ready
      and one census could exist, else None.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 60.0).early
      'T0 capture 60s after StartedAt, before boot_ready and one census'
    """
    span = self.end - self.started_at
    need = C.BOOT_READY_FAIL_S + C.CENSUS_INTERVAL_S
    if self.tier == "t0" and span < need and not self.census:
      return f"T0 capture {span:.0f}s after StartedAt, before boot_ready" + (
        " and one census"
      )
    return None

  @cached_property
  def consumers(self) -> int | None:
    """Return the configured AMQP consumer count.

    Returns:
      int | None: boot_ready ``consumers=``, else the newest
      ``listend amqp consumers=`` line, else a nonzero census
      ``consuming=`` denominator (0 means no consumer is bound yet, not a
      configured count), else None.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).consumers is None
      True
    """
    value = num(self.boot.get("consumers"))
    if value is None:
      rows = self.with_sig("AMQP-CONSUMERS")
      value = num(group(rows[-1], "AMQP-CONSUMERS", "n")) if rows else None
    if value is None and self.census:
      value = (
        num((self.census[-1].tokens.get("consuming") or "").split("/")[-1])
        or None
      )
    return int(value) if value is not None else None

  @cached_property
  def db_on(self) -> bool | None:
    """Return whether live DB ingest runs.

    Returns:
      bool | None: boot_ready ``db_ingest=``, else the pool start or
      disabled line, else None.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).db_on is None
      True
    """
    flag = self.boot.get("db_ingest")
    if flag in ("on", "off"):
      return flag == "on"
    if self.with_sig("DB-POOL-STARTED"):
      return True
    if self.with_sig("DB-DISABLED"):
      return False
    return None

  @cached_property
  def queue_name(self) -> str | None:
    """Return the ingest queue name listend consumes.

    Returns:
      str | None: boot_ready ``queue=``, else a consumer line's ``queue=``.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).queue_name is None
      True
    """
    name = self.boot.get("queue")
    if not name:
      rows = self.with_sig("AMQP-CONSUMER")
      name = rows[-1].tokens.get("queue") if rows else None
    return name or None

  @cached_property
  def ingest_queue(self) -> dict | None:
    """Return the broker row of the ingest queue.

    Returns:
      dict | None: ``list_queues`` row, or None when unknown.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).ingest_queue is None
      True
    """
    rows = self.rabbitmq.get("queues") or []
    return next((q for q in rows if q["name"] == self.queue_name), None)

  @cached_property
  def ready(self) -> int | None:
    """Return the ingest queue's ready count at capture time.

    Returns:
      int | None: ``messages_ready``, or None when unknown.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).ready is None
      True
    """
    q = self.ingest_queue
    return None if q is None else int(q["messages_ready"])

  @cached_property
  def prefetch(self) -> int | None:
    """Return the per-consumer prefetch in effect.

    Returns:
      int | None: boot_ready ``prefetch=``, else a consumer line's.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).prefetch is None
      True
    """
    value = num(self.boot.get("prefetch"))
    if value is None:
      rows = self.with_sig("AMQP-CONSUMER")
      value = num(rows[-1].tokens.get("prefetch")) if rows else None
    return int(value) if value is not None else None

  def delta(self, key: str) -> float | None:
    """Return how much census total ``key`` rose over the window.

    Args:
      key (str): Census token (``consumed_total``).

    Returns:
      float | None: Newest census value minus the baseline census value,
      or None without both.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).delta("consumed_total")
    """
    base = self.baseline_census
    if not self.census or base is None:
      return None
    now, then = num(self.census[-1].tokens.get(key)), num(base.get(key))
    if now is None or then is None:
      return None
    return now - then

  def last(self, key: str) -> str | None:
    """Return a token of the newest census line.

    Args:
      key (str): Token name.

    Returns:
      str | None: The value, or None without a census line.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).last("uptime_s") is None
      True
    """
    return self.census[-1].tokens.get(key) if self.census else None

  def busy_idle(self, pool: str) -> float | None:
    """Return the newest census ``busy_idle_s`` of one pool.

    Args:
      pool (str): ``consume``, ``archive`` or ``db``.

    Returns:
      float | None: Seconds, or None.

    Examples:
      >>> ListendContext("t0", [], None, 0.0, 1.0).busy_idle("db") is None
      True
    """
    return num(kv_list(self.last("busy_idle_s")).get(pool))


def context_for(tier_dir: Path) -> type[ListendContext]:
  """Return a ``ListendContext`` class bound to one tier dir.

  Args:
    tier_dir (Path): Tier dir of the run.

  Returns:
    type[ListendContext]: Subclass whose ``tier_dir`` is set.

  Examples:
    >>> context_for(Path("/x")).tier_dir
    PosixPath('/x')
  """
  return type("ListendTierContext", (ListendContext,), {"tier_dir": tier_dir})


def _no_census(ctx: ListendContext, cid: str) -> Finding:
  """Grade a check that needs census lines when the window has none.

  Args:
    ctx (ListendContext): Tier inputs.
    cid (str): Check id.

  Returns:
    Finding: ``skipped`` (tagged ``too-early`` before the first census
    could exist).

  Examples:
    >>> _no_census(ListendContext("t0", [], None, 0.0, 5.0), "X").tags
    ['too-early']
  """
  if ctx.early:
    return finding(cid, "skipped", ctx.early, tags=[TOO_EARLY_TAG])
  return finding(
    cid,
    "skipped",
    "no listend census line in the window (image without the census"
    " telemetry, or no census since the previous tier)",
  )


def _need_delta(ctx: ListendContext, cid: str, key: str) -> Finding | None:
  """Return the skip finding when a census delta cannot be taken.

  Args:
    ctx (ListendContext): Tier inputs.
    cid (str): Check id.
    key (str): Census total the check diffs.

  Returns:
    Finding | None: ``skipped`` / ``n/a`` finding, or None when
    ``ctx.delta(key)`` is available.

  Examples:
    >>> _need_delta(ListendContext("t0", [], None, 0.0, 5.0), "X", "a").tags
    ['too-early']
  """
  if not ctx.census:
    return _no_census(ctx, cid)
  if ctx.delta(key) is None:
    return too_few(
      ctx,
      cid,
      2,
      C.CENSUS_INTERVAL_S,
      "census",
      f"no baseline census with {key} to diff against",
    )
  return None


def _hours(ctx: ListendContext) -> float:
  """Return the window length in hours (at least one minute).

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    float: Hours from the window start to the capture end.

  Examples:
    >>> _hours(ListendContext("t0", [], None, 0.0, 7200.0))
    2.0
  """
  return max(ctx.end - ctx.window_start, 60.0) / 3600.0


def _statuses(ctx: ListendContext) -> list[Record]:
  """Return the window's 600 s consume lines.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Record]: ``STATUS`` records in order.

  Examples:
    >>> _statuses(ListendContext("t0", [], None, 0.0, 1.0))
    []
  """
  return ctx.with_sig("STATUS")


def _two_in_a_row(values: list[float | None], limit: float) -> bool:
  """Return True when two consecutive values exceed ``limit``.

  Args:
    values (list[float | None]): Values in log order (None never counts).
    limit (float): Exclusive bound.

  Returns:
    bool: True on a consecutive pair above it.

  Examples:
    >>> _two_in_a_row([5, None, 5, 5], 0)
    True
  """
  return any(
    a is not None and b is not None and a > limit and b > limit
    for a, b in itertools.pairwise(values)
  )


def check_log_window(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-LOG-WINDOW-SHORT``: the capture reaches the window start.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Warn when the log starts late or is empty.

  Examples:
    >>> check_log_window(ListendContext("t0", [], None, 0.0, 1.0))[0].severity
    'warn'
  """
  cid = "LISTEND-LOG-WINDOW-SHORT"
  if ctx.log_first is None:
    return [finding(cid, "warn", "captured log is empty", covers=[])]
  gap = ctx.log_first - ctx.window_start
  if gap > C.LOG_WINDOW_SLACK_S:
    return [
      finding(
        cid,
        "warn",
        f"log starts {gap:.0f}s after the window start (log size cap?)",
        covers=[],
        actual={"gap_s": round(gap)},
      )
    ]
  return [finding(cid, "info", "log covers the window", covers=[])]


def check_restarted(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-RESTARTED-BETWEEN-TIERS``: a restart needs a clean exit.

  Args:
    ctx (ListendContext): Tier inputs (``restarted`` from the driver).

  Returns:
    list[Finding]: Fail on a restart whose boot_ready does not report a
    clean previous exit; warn on a clean restart (counters rebaselined).

  Examples:
    >>> check_restarted(ListendContext("t1", [], None, 0.0, 1.0))[0].severity
    'n/a'
  """
  cid = "LISTEND-RESTARTED-BETWEEN-TIERS"
  if ctx.prev_summary is None:
    return [finding(cid, "n/a", "no previous tier summary")]
  if not ctx.restarted:
    return [finding(cid, "info", "same listend process as the previous tier")]
  prev = ctx.boot.get("previous_exit")
  ev = [ctx.boot_record] if ctx.boot_record else []
  if prev == "clean":
    return [
      finding(
        cid,
        "warn",
        f"{ctx.restarted}; previous exit clean, counters rebaselined",
        evidence=ev,
      )
    ]
  return [
    finding(
      cid,
      "fail",
      f"{ctx.restarted}; previous_exit={prev or 'unknown'} (not clean)",
      expected="previous_exit=clean",
      actual={"restarted": ctx.restarted, "previous_exit": prev},
      evidence=ev,
    )
  ]


def _throttled_count(records: list[Record]) -> int:
  """Return the events that throttled listend lines stand for.

  listend logs one ``CONNECT-ERROR``, one ``QUORUM-541`` and one
  reconnect ``AMQP-CONSUMER`` line per ``AMQP_RECONNECT_LOG_INTERVAL_S``,
  and counts the rest as ``suppressed_n=`` on the next one. Events held
  back after the last line of the window are not counted.

  Args:
    records (list[Record]): Records of one throttled line, or of lines
      that carry no ``suppressed_n=`` (each counts once).

  Returns:
    int: Lines plus their ``suppressed_n=`` (0 on an older image).

  Examples:
    >>> _throttled_count([])
    0
  """
  return sum(1 + int(num(r.tokens.get("suppressed_n")) or 0) for r in records)


def check_boot_ready(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-BOOT-READY``: boot_ready logged with every consumer consuming.

  listend starts its consumers only after ``listend broker_ready`` and
  times ``BOOT_READY_WAIT_S`` from there, so the boot window starts at the
  newest ``broker_ready`` (the first listend line on an image without it).
  A partial ``consuming=`` fails together with the boot window's
  ``Error establishing RabbitMQ connection`` count (one calibration site
  booted with 448 such errors and consumers 140 s late). No boot_ready
  ``BOOT_READY_FAIL_S`` after that start fails; while ``listend
  broker_wait`` lines show the broker still refusing, the fail says so.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: One finding.

  Examples:
    >>> check_boot_ready(ListendContext("t0", [], None, 0.0, 5.0))[0].tags
    ['too-early']
  """
  cid = "LISTEND-BOOT-READY"
  boot = ctx.boot_record
  ready = ctx.with_sig("BROKER-READY")
  if boot is not None:
    start = [r for r in ready if r.ts <= boot.ts][-1:] or ctx.records[:1]
    if start:
      after = ts(boot) - ts(start[0])
      ctx.margin(cid, "BOOT_READY_FAIL_S", after, C.BOOT_READY_FAIL_S)
    have, _, want = (boot.tokens.get("consuming") or "").partition("/")
    errors = [r for r in ctx.with_sig("CONNECT-ERROR") if r.ts <= boot.ts]
    n_errors = _throttled_count(errors)
    if have != want or not have:
      return [
        finding(
          cid,
          "fail",
          f"boot_ready with consuming={have}/{want} after"
          f" {C.BOOT_READY_WAIT_S:g}s; {n_errors} 'Error establishing"
          " RabbitMQ connection' errors before it",
          expected=f"consuming={want}/{want}",
          actual={"consuming": f"{have}/{want}", "connect_errors": n_errors},
          evidence=[*errors[:3], boot],
        )
      ]
    waited = start[0].tokens.get("waited_s") if start and ready else None
    return [
      finding(
        cid,
        "info",
        f"boot_ready consuming={have}/{want}"
        + (f"; broker accepted after {waited}s" if waited else ""),
        evidence=[*start[:1], boot] if waited else [boot],
      )
    ]
  if ctx.early:
    return [finding(cid, "skipped", ctx.early, tags=[TOO_EARLY_TAG])]
  if not ctx.records:
    return [finding(cid, "skipped", "no listend line in the window")]
  if not ctx.census and not ctx.of_kind("thread_start"):
    return [
      finding(
        cid,
        "skipped",
        "no boot_ready, census or thread_start line (image without the"
        " boot telemetry, or boot is not in the capture)",
      )
    ]
  start = ready[-1] if ready else ctx.records[0]
  since = "broker_ready" if ready else "the first listend line"
  waits = [r for r in ctx.with_sig("BROKER-WAIT") if r.ts >= start.ts]
  waited = ctx.end - ts(start)
  ctx.margin(cid, "BOOT_READY_FAIL_S", waited, C.BOOT_READY_FAIL_S)
  if waited >= C.BOOT_READY_FAIL_S:
    why = (
      f"; the broker still refused connections ({len(waits)} broker_wait"
      f" lines, last error_type={waits[-1].tokens.get('error_type')})"
      if waits
      else ""
    )
    return [
      finding(
        cid,
        "fail",
        f"no boot_ready {waited:.0f}s after {since}{why}",
        expected=f"boot_ready within {C.BOOT_READY_FAIL_S:g}s",
        evidence=[start, *waits[-1:]],
      )
    ]
  return [
    finding(
      cid,
      "skipped",
      f"no boot_ready yet, {waited:.0f}s after {since}",
      tags=[TOO_EARLY_TAG],
    )
  ]


def check_one_instance(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-ONE-INSTANCE``: no second listend fights for the flock.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on two or more ``listend is already running`` lines
    (a restart loop), warn on one.

  Examples:
    >>> check_one_instance(ListendContext("t0", [], None, 0.0, 1.0))[0].tags
    ['pass']
  """
  cid = "LISTEND-ONE-INSTANCE"
  rows = ctx.with_sig("ALREADY-RUNNING")
  if not rows:
    return [finding(cid, "info", "no 'listend is already running' line")]
  severity = "fail" if len(rows) >= 2 else "warn"
  return [
    finding(
      cid,
      severity,
      f"'listend is already running' x{len(rows)} (a second listend"
      " started; supervisord restarts it on every exit)",
      actual={"lines": len(rows)},
      evidence=rows,
    )
  ]


def check_previous_exit(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-PREVIOUS-EXIT``: how the previous listend process ended.

  Args:
    ctx (ListendContext): Tier inputs (boot_ready exit tokens).

  Returns:
    list[Finding]: Pass on a clean 143 shutdown; fail on ``crashed`` or an
    exit 1; warn on ``drain_killed`` or another code; n/a on the first
    boot with the recorder.

  Examples:
    >>> check_previous_exit(ListendContext("t0", [], None, 0.0, 5.0))[0].tags
    ['too-early']
  """
  cid = "LISTEND-PREVIOUS-EXIT"
  prev = ctx.boot.get("previous_exit")
  if prev is None:
    if ctx.early:
      return [finding(cid, "skipped", ctx.early, tags=[TOO_EARLY_TAG])]
    return [
      finding(cid, "skipped", "no boot_ready previous_exit= in the window")
    ]
  code = ctx.boot.get("exit_code", "-")
  reason = ctx.boot.get("exit_reason", "-")
  kw: dict[str, Any] = {
    "actual": {"previous_exit": prev, "code": code, "reason": reason},
    "evidence": [ctx.boot_record] if ctx.boot_record else (),
  }
  if prev == "none":
    return [finding(cid, "n/a", "first boot with the last-exit recorder", **kw)]
  if prev == "crashed":
    return [
      finding(cid, "fail", "previous listend died without a shutdown", **kw)
    ]
  if prev == "drain_killed":
    return [
      finding(
        cid, "warn", "previous listend was killed during its shutdown", **kw
      )
    ]
  grades = {
    ("143", "shutdown"): ("info", "clean SIGTERM shutdown (143)"),
    ("1", "error"): (
      "fail",
      f"previous listend exited 1 error_type={ctx.boot.get('error_type', '-')}",
    ),
    ("0", "interrupted"): ("warn", "previous listend exited 0 interrupted"),
  }
  severity, text = grades.get(
    (code, reason), ("warn", f"unexpected exit code={code} reason={reason}")
  )
  return [finding(cid, severity, text, **kw)]


def check_last_exit_record(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-LAST-EXIT-RECORD``: the running process holds its record.

  Args:
    ctx (ListendContext): Tier inputs (facts ``last_exit``).

  Returns:
    list[Finding]: Fail when the record is missing or invalid while the
    image has the recorder, or is not ``running`` for the live pid.

  Examples:
    >>> check_last_exit_record(ListendContext("t0", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-LAST-EXIT-RECORD"
  sec = section(ctx.facts, "last_exit")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "last_exit"))]
  if not sec.get("present"):
    if ctx.telemetry:
      return [
        finding(
          cid,
          "fail",
          "no .listend_last_exit.json while listend logs boot_ready/census",
          expected="record present",
        )
      ]
    return [finding(cid, "skipped", "no last-exit record (image without it)")]
  if sec.get("invalid"):
    return [finding(cid, "fail", f"last-exit record invalid: {sec['invalid']}")]
  record = sec.get("record") or {}
  state, pid = record.get("state"), record.get("pid")
  boot_pid = ctx.boot.get("pid")
  if state != "running" or (boot_pid and str(pid) != boot_pid):
    return [
      finding(
        cid,
        "fail",
        f"last-exit record state={state} pid={pid} while listend pid"
        f" {boot_pid or '?'} runs",
        expected={"state": "running", "pid": boot_pid},
        actual={"state": state, "pid": pid},
      )
    ]
  return [finding(cid, "info", f"last-exit record running pid={pid}")]


def check_roles(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-T0-ROLES``: every required role family started once.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on a missing family or one that logged
    ``thread_start`` more often than there are processes in the window.

  Examples:
    >>> check_roles(ListendContext("t0", [], None, 0.0, 5.0))[0].tags
    ['too-early']
  """
  cid = "LISTEND-T0-ROLES"
  starts = ctx.of_kind("thread_start")
  if not starts:
    if ctx.early:
      return [finding(cid, "skipped", ctx.early, tags=[TOO_EARLY_TAG])]
    if ctx.telemetry:
      return [finding(cid, "fail", "boot_ready/census but no thread_start")]
    return [finding(cid, "skipped", "no thread_start line (older image)")]
  required = list(C.REQUIRED_ROLES) + (list(C.DB_ROLES) if ctx.db_on else [])
  counts = Counter(r.tokens.get("role") for r in starts)
  processes = max(1, len(ctx.with_sig("AMQP-CONSUMERS")))
  missing = [r for r in required if not counts[r]]
  twice = sorted(r for r, n in counts.items() if r and n > processes)
  if missing or twice:
    return [
      finding(
        cid,
        "fail",
        f"thread_start missing: {', '.join(missing) or '-'}; logged more"
        f" than once per process: {', '.join(twice) or '-'}",
        expected=required,
        actual=dict(counts),
        evidence=starts,
      )
    ]
  return [finding(cid, "info", f"thread_start for {', '.join(required)}")]


def check_psycopg_impl(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-T0-PSYCOPG-IMPL``: the 3.14t process loads psycopg-c.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: ``core.psycopg_impl_finding`` over the boot's
    ``python_abi`` line.
  """
  return [
    core.psycopg_impl_finding(
      "LISTEND-T0-PSYCOPG-IMPL", ctx.with_sig("PYTHON-ABI")
    )
  ]


def check_config(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-CONFIG``: AMQP frame size, prefetch and budget warnings.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on ``frame_max`` other than ``FRAME_MAX`` or a
    consumer prefetch that differs from boot_ready; warn on the PG slot
    and queue budget clip lines.

  Examples:
    >>> check_config(ListendContext("t0", [], None, 0.0, 1.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-CONFIG"
  rows = ctx.with_sig("AMQP-CONSUMER")
  if not rows:
    return [finding(cid, "skipped", "no 'listend amqp consumer=' line")]
  bad = [r for r in rows if num(r.tokens.get("frame_max")) != C.FRAME_MAX]
  pre = ctx.boot.get("prefetch")
  off = [r for r in rows if pre and r.tokens.get("prefetch") != pre]
  if bad or off:
    return [
      finding(
        cid,
        "fail",
        f"{len(bad)} consumers with frame_max != {C.FRAME_MAX},"
        f" {len(off)} with prefetch != boot_ready prefetch={pre}",
        evidence=[*bad, *off],
      )
    ]
  warns = ctx.with_sig("PG-SLOT-WARN") + ctx.with_sig("DB-QUEUE-CLIPPED")
  if warns:
    return [
      finding(
        cid,
        "warn",
        f"{len(warns)} budget warnings (PG slot peak / queue_max_gb clip)",
        evidence=warns,
      )
    ]
  return [finding(cid, "info", f"{len(rows)} consumers frame_max ok")]


def check_archive_pool(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-ARCHIVE-POOL``: archive threads started and alive.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on a start failure, a thread count other than two
    per consumer, or fewer alive archive threads than started (archive
    threads are never respawned).

  Examples:
    >>> check_archive_pool(ListendContext("t0", [], None, 0.0, 1.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-ARCHIVE-POOL"
  failed = ctx.with_sig("ARCHIVE-POOL-START-FAILED")
  if failed:
    return [finding(cid, "fail", "archive pool did not start", evidence=failed)]
  started = ctx.with_sig("ARCHIVE-POOL-STARTED")
  n = ctx.consumers
  for r in started:
    threads = num(group(r, "ARCHIVE-POOL-STARTED", "threads"))
    if n is not None and threads != 2 * n:
      return [
        finding(
          cid,
          "fail",
          f"archive pool threads={threads:g}, expected 2 x {n} consumers",
          evidence=[r],
        )
      ]
  alive = kv_list(ctx.last("alive")).get("archive")
  if alive:
    have, _, want = alive.partition("/")
    if have != want:
      return [
        finding(
          cid,
          "fail",
          f"alive archive threads {alive} (never respawned)",
          evidence=ctx.census[-1:],
        )
      ]
    return [finding(cid, "info", f"archive threads alive {alive}")]
  if started:
    return [finding(cid, "info", "archive pool started", evidence=started)]
  return [_no_census(ctx, cid)]


def check_db_pool(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-DB-POOL``: live DB pool state agrees with boot_ready.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on a start failure, or a pool line that disagrees
    with ``db_ingest=``.

  Examples:
    >>> check_db_pool(ListendContext("t0", [], None, 0.0, 1.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-DB-POOL"
  failed = ctx.with_sig("DB-POOL-START-FAILED")
  if failed:
    return [finding(cid, "fail", "live DB pool did not start", evidence=failed)]
  started = ctx.with_sig("DB-POOL-STARTED")
  disabled = ctx.with_sig("DB-DISABLED")
  flag = ctx.boot.get("db_ingest")
  if (flag == "on") != bool(started) and flag in ("on", "off"):
    return [
      finding(
        cid,
        "fail",
        f"boot_ready db_ingest={flag} but pool started lines={len(started)}",
        evidence=[*started, *([ctx.boot_record] if ctx.boot_record else [])],
      )
    ]
  if not (started or disabled):
    return [finding(cid, "skipped", "no live DB pool line in the window")]
  state = "started" if started else "disabled (listend_db_ingest_enabled=no)"
  return [finding(cid, "info", f"live DB pool {state}")]


def check_queue_declare(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-QUEUE-DECLARE``: the ingest queue attaches and is quorum.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on ``queue_declare_rejected`` or a broker queue
    type other than quorum.

  Examples:
    >>> check_queue_declare(ListendContext("t0", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-QUEUE-DECLARE"
  bad = [
    r
    for r in ctx.of_kind("action_required")
    if r.tokens.get("action_required") == "queue_declare_rejected"
  ]
  if bad:
    return [
      finding(cid, "fail", f"queue declare rejected x{len(bad)}", evidence=bad)
    ]
  q = ctx.ingest_queue
  if q is None:
    return [
      finding(
        cid,
        "skipped",
        f"broker row of queue {ctx.queue_name!r} unknown"
        f" (rabbitmq {ctx.rabbitmq.get('status')}:"
        f" {ctx.rabbitmq.get('reason')})",
      )
    ]
  if q["type"] != "quorum":
    return [
      finding(
        cid,
        "fail",
        f"queue {q['name']} type={q['type']}, not quorum",
        expected="quorum",
        actual=q,
      )
    ]
  return [finding(cid, "info", f"queue {q['name']} is quorum")]


def check_consuming(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-CONSUMING``: every consumer keeps consuming.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when ``consuming`` sits below the consumer count
    for ``CONSUMING_SHORT_CENSUS`` census lines in a row (a consumer stuck
    at ``Starting Connection``), with the connect error count.

  Examples:
    >>> check_consuming(ListendContext("t0", [], None, 0.0, 5.0))[0].tags
    ['too-early']
  """
  cid = "LISTEND-CONSUMING"
  if not ctx.census:
    return [_no_census(ctx, cid)]
  run: list[Record] = []
  worst: list[Record] = []
  for r in ctx.census:
    have, _, want = (r.tokens.get("consuming") or "").partition("/")
    run = [*run, r] if have != want else []
    worst = run if len(run) > len(worst) else worst
  ctx.margin(
    cid, "CONSUMING_SHORT_CENSUS", len(worst), C.CONSUMING_SHORT_CENSUS
  )
  if len(worst) >= C.CONSUMING_SHORT_CENSUS:
    errors = ctx.with_sig("CONNECT-ERROR")
    n_errors = _throttled_count(errors)
    return [
      finding(
        cid,
        "fail",
        f"consuming={worst[-1].tokens.get('consuming')} for {len(worst)}"
        f" census lines; {n_errors} 'Error establishing RabbitMQ"
        " connection' errors in the window",
        actual={"census_lines": len(worst), "connect_errors": n_errors},
        evidence=[worst[0], worst[-1], *errors[:3]],
      )
    ]
  return [finding(cid, "info", f"consuming={ctx.last('consuming')}")]


def check_broker_consumers(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-BROKER-CONSUMERS``: the broker sees every listend consumer.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when the ingest queue's broker consumer count
    differs from listend's consumer count.

  Examples:
    >>> check_broker_consumers(ListendContext("t0", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-BROKER-CONSUMERS"
  q, n = ctx.ingest_queue, ctx.consumers
  if q is None or n is None:
    return [
      finding(
        cid,
        "skipped",
        f"ingest queue row or consumer count unknown (rabbitmq"
        f" {ctx.rabbitmq.get('status')}, consumers={n})",
      )
    ]
  if q["consumers"] != n:
    return [
      finding(
        cid,
        "fail",
        f"broker shows {q['consumers']} consumers on {q['name']},"
        f" listend runs {n}",
        expected=n,
        actual=q["consumers"],
      )
    ]
  return [finding(cid, "info", f"{n} consumers on {q['name']}")]


def check_broker_boot(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-BROKER-BOOT``: the broker booted on its first try this deploy.

  RabbitMQ logs ``BOOT FAILED`` and exits when a boot step fails (Ra's WAL
  replay overrunning its fixed ``ra_log_segment_writer`` await, for one);
  ``restart: always`` retries it while publishers and listend wait. The
  wrapper counts both signature literals over the rabbitmq container's
  whole log.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when either token was logged; warn on restarts
    with neither token; n/a when the container predates the pipeline
    StartedAt by more than ``BROKER_RECREATE_SLACK_S`` (this deploy did
    not recreate it); skipped without a usable capture; else info.

  Examples:
    >>> check_broker_boot(ListendContext("t0", [], None, 0.0, 1.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-BROKER-BOOT"
  boot = ctx.rabbitmq_boot
  if boot["status"] != "ok":
    return [
      finding(
        cid,
        "skipped",
        f"rabbitmq boot capture {boot['status']}: {boot['reason']}",
      )
    ]
  age = ctx.started_at - boot["created"]
  if age > C.BROKER_RECREATE_SLACK_S:
    return [
      finding(
        cid,
        "n/a",
        f"rabbitmq container created {age:.0f}s before the pipeline"
        " started: this deploy did not recreate the broker",
      )
    ]
  restarts = boot["restart_count"]
  hits = {
    SIG["BROKER-BOOT-FAILED"].literal: boot["boot_failed"],
    SIG["BROKER-BOOT-SEGMENT-WRITER-AWAIT"].literal: boot[
      "segment_writer_await"
    ],
  }
  if any(hits.values()):
    return [
      finding(
        cid,
        "fail",
        "rabbitmq failed to boot this deploy: "
        + ", ".join(f"{n} lines with {tok!r}" for tok, n in hits.items())
        + f", RestartCount={restarts}",
        expected="no boot failure line",
        actual={**hits, "restart_count": restarts},
      )
    ]
  if restarts:
    return [
      finding(
        cid,
        "warn",
        f"rabbitmq RestartCount={restarts} with no boot failure line",
        expected=0,
        actual=restarts,
      )
    ]
  return [finding(cid, "info", "rabbitmq booted without a restart")]


def check_broker_unconsumed(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-BROKER-UNCONSUMED``: no queue fills with nobody consuming.

  The monitor measurement harness publishes to ``CAMPAIGN_QUEUE_SUFFIX``
  queues during a leg and drains them after it, so one leg's messages
  are expected there; every calibrated site but one had such queues left
  by killed harness runs with 363-991 ready messages and no consumer.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on any other queue with ready > 0 and 0
    consumers; else warn when a campaign queue holds more than
    ``CAMPAIGN_QUEUE_READY_WARN`` ready, info at or below it.

  Examples:
    >>> check_broker_unconsumed(ListendContext("t0", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-BROKER-UNCONSUMED"
  status = ctx.rabbitmq.get("status")
  if status not in ("ok", "timeout"):
    return [
      finding(
        cid,
        "skipped",
        f"rabbitmq list_queues {status}: {ctx.rabbitmq.get('reason')}",
      )
    ]
  rows = {q["name"]: q["messages_ready"] for q in ctx.rabbitmq["queues"]}
  campaign, names = [], []
  for n in ctx.rabbitmq.get("ready_without_consumers") or []:
    (campaign if n.endswith(C.CAMPAIGN_QUEUE_SUFFIX) else names).append(n)
  if names:
    return [
      finding(
        cid,
        "fail",
        f"{len(names)} queues hold ready messages with no consumer: "
        + ", ".join(f"{n} ready={rows.get(n, '?')}" for n in names[:10]),
        expected="every queue with ready messages has a consumer",
        actual=names,
      )
    ]
  if not campaign:
    return [finding(cid, "info", "every queue with ready messages is consumed")]
  ready = ", ".join(f"{n} ready={rows.get(n, '?')}" for n in campaign[:10])
  over = [n for n in campaign if rows.get(n, 0) > C.CAMPAIGN_QUEUE_READY_WARN]
  if over:
    return [
      finding(
        cid,
        "warn",
        f"{len(over)} measurement campaign queues hold more than"
        f" {C.CAMPAIGN_QUEUE_READY_WARN} ready messages (a killed harness"
        f" run leaves them undrained): {ready}",
        expected=f"<= {C.CAMPAIGN_QUEUE_READY_WARN} ready per campaign queue",
        actual=over,
      )
    ]
  return [
    finding(
      cid,
      "info",
      f"only measurement campaign queues are unconsumed (the harness drains"
      f" them after each leg): {ready}",
      actual=campaign,
    )
  ]


def check_consume_progress(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-CONSUME-PROGRESS``: messages are consumed.

  Source: census ``consumed_total``; fallback the 600 s line counts.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when nothing was consumed while the broker holds
    ready messages; n/a on a quiet broker.

  Examples:
    >>> check_consume_progress(ListendContext("t0", [], None, 0.0, 5.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-CONSUME-PROGRESS"
  d = ctx.delta("consumed_total")
  source = "census consumed_total"
  if d is None:
    counts = [num(group(r, "STATUS", "consumed")) for r in _statuses(ctx)]
    if not counts:
      return [_no_census(ctx, cid)]
    d, source = sum(c or 0 for c in counts), "600 s consume lines"
  if d > 0:
    return [finding(cid, "info", f"consumed {d:g} messages ({source})")]
  if ctx.ready is None:
    return [
      finding(
        cid, "warn", f"nothing consumed ({source}); broker ready count unknown"
      )
    ]
  if ctx.ready > 0:
    return [
      finding(
        cid,
        "fail",
        f"nothing consumed ({source}) with {ctx.ready} ready at the broker",
        actual={"consumed": d, "ready": ctx.ready},
      )
    ]
  return [finding(cid, "n/a", "quiet broker: nothing published or consumed")]


def check_consume_stall(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-CONSUME-STALL``: consumers with work keep finishing it.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on ``busy_idle_s consume`` above
    ``CONSUME_IDLE_FAIL_S``, or ``last_msg_age_s`` above
    ``LAST_MSG_FAIL_S`` with ready messages at the broker.

  Examples:
    >>> check_consume_stall(ListendContext("t0", [], None, 0.0, 5.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-CONSUME-STALL"
  if not ctx.census:
    return [_no_census(ctx, cid)]
  idle = ctx.busy_idle("consume")
  age = num(ctx.last("last_msg_age_s"))
  ev = ctx.census[-1:]
  ctx.margin(cid, "CONSUME_IDLE_FAIL_S", idle, C.CONSUME_IDLE_FAIL_S)
  if (ctx.ready or 0) > 0:
    ctx.margin(cid, "LAST_MSG_FAIL_S", age, C.LAST_MSG_FAIL_S)
  if idle is not None and idle > C.CONSUME_IDLE_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"busy_idle_s consume={idle:g} > {C.CONSUME_IDLE_FAIL_S:g}",
        evidence=ev,
      )
    ]
  if age is not None and age > C.LAST_MSG_FAIL_S and (ctx.ready or 0) > 0:
    return [
      finding(
        cid,
        "fail",
        f"last_msg_age_s={age:g} with {ctx.ready} ready at the broker",
        evidence=ev,
      )
    ]
  return [finding(cid, "info", f"busy_idle_s consume={idle}, last_msg={age}")]


def _waiting_seconds(
  waiting: float | None, consumed: float | None
) -> float | None:
  """Return broker waiting as seconds of the line's own consume rate.

  Args:
    waiting (float | None): ``messages waiting`` on a 600 s line.
    consumed (float | None): Messages consumed in that line's 600 s.

  Returns:
    float | None: 0 with nothing waiting, ``math.inf`` when messages wait
    and none were consumed, None when either value is unknown.

  Examples:
    >>> _waiting_seconds(110, 4400)
    15.0
    >>> _waiting_seconds(5, 0)
    inf
  """
  if waiting is None or consumed is None:
    return None
  if not waiting:
    return 0.0
  if not consumed:
    return math.inf
  return waiting * C.STATUS_INTERVAL_S / consumed


def check_broker_backlog(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-BROKER-BACKLOG``: no backlog at the broker or archive queues.

  The backlog site showed 9-426 messages waiting and ``archive_q_depth``
  up to 497 on consecutive 600 s lines. Waiting is judged in seconds of the
  same line's consume rate: a busy healthy site shows short bursts (91-215
  waiting while consuming about 4400 per 10 min on hpcperfstats01), a
  backlog stays above ``WAITING_FAIL_CONSUME_S`` (20901 waiting after a
  broker boot failure there).

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when ``messages waiting`` exceeds
    ``WAITING_FAIL_CONSUME_S`` of the line's consume rate (any waiting with
    nothing consumed) or ``archive_q_depth`` > ``ARCHIVE_Q_DEPTH_FAIL`` on
    two 600 s lines in a row, or (T1/T2) the
    ingest queue's ready count grew since the previous tier.

  Examples:
    >>> check_broker_backlog(ListendContext("t0", [], None, 0.0, 60.0))[
    ...   0
    ... ].severity
    'n/a'
  """
  cid = "LISTEND-BROKER-BACKLOG"
  rows = _statuses(ctx)
  prev = ((ctx.prev_summary or {}).get("rabbitmq") or {}).get("ready")
  if ctx.ready is not None and prev is not None and ctx.ready > max(prev, 0):
    if ctx.ready > 0 and not ctx.restarted:
      return [
        finding(
          cid,
          "fail",
          f"ingest queue ready grew {prev} -> {ctx.ready} since the"
          " previous tier",
          actual={"previous": prev, "now": ctx.ready},
        )
      ]
  if len(rows) < 2:
    return [
      too_few(
        ctx,
        cid,
        2,
        C.STATUS_INTERVAL_S,
        "600 s line",
        f"{len(rows)} 600 s consume lines, need 2",
      )
    ]
  waiting = [num(group(r, "STATUS", "waiting")) for r in rows]
  consumed = [num(group(r, "STATUS", "consumed")) for r in rows]
  depth = [num(r.tokens.get("archive_q_depth")) for r in rows]
  waiting_s = [
    _waiting_seconds(w, c) for w, c in zip(waiting, consumed, strict=True)
  ]
  bad = []
  ctx.margin(
    cid,
    "WAITING_FAIL_CONSUME_S",
    max((s for s in waiting_s if s is not None and s < math.inf), default=None),
    C.WAITING_FAIL_CONSUME_S,
  )
  if _two_in_a_row(waiting_s, C.WAITING_FAIL_CONSUME_S):
    bad.append(f"messages waiting max {max(w or 0 for w in waiting):g}")
  ctx.margin(
    cid,
    "ARCHIVE_Q_DEPTH_FAIL",
    max((d for d in depth if d is not None), default=None),
    C.ARCHIVE_Q_DEPTH_FAIL,
  )
  if _two_in_a_row(depth, C.ARCHIVE_Q_DEPTH_FAIL):
    bad.append(f"archive_q_depth max {max(d or 0 for d in depth):g}")
  if bad:
    return [
      finding(
        cid,
        "fail",
        "; ".join(bad) + " on consecutive 600 s lines",
        expected=(
          f"waiting <= {C.WAITING_FAIL_CONSUME_S:g} s of consumption,"
          f" archive_q_depth <= {C.ARCHIVE_Q_DEPTH_FAIL}"
        ),
        actual={"waiting": waiting, "archive_q_depth": depth},
        evidence=rows,
      )
    ]
  return [
    finding(
      cid,
      "info",
      f"max waiting {max((w or 0) for w in waiting):g}, max archive_q_depth"
      f" {max((d or 0) for d in depth):g}",
    )
  ]


def check_archive_stall(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-ARCHIVE-STALL``: archive threads with work keep finishing it.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on ``busy_idle_s archive`` above
    ``ARCHIVE_IDLE_FAIL_S``.

  Examples:
    >>> check_archive_stall(ListendContext("t0", [], None, 0.0, 5.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-ARCHIVE-STALL"
  if not ctx.census:
    return [_no_census(ctx, cid)]
  idle = ctx.busy_idle("archive")
  ctx.margin(cid, "ARCHIVE_IDLE_FAIL_S", idle, C.ARCHIVE_IDLE_FAIL_S)
  if idle is not None and idle > C.ARCHIVE_IDLE_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"busy_idle_s archive={idle:g} > {C.ARCHIVE_IDLE_FAIL_S:g}",
        evidence=ctx.census[-1:],
      )
    ]
  return [finding(cid, "info", f"busy_idle_s archive={idle}")]


def check_archive_progress(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-ARCHIVE-PROGRESS``: consumed messages are archived.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when nothing was archived while messages were
    consumed, or on any ``archive_err_total`` increase.

  Examples:
    >>> check_archive_progress(ListendContext("t0", [], None, 0.0, 5.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-ARCHIVE-PROGRESS"
  skip = _need_delta(ctx, cid, "archived_total")
  if skip is not None:
    return [skip]
  consumed = ctx.delta("consumed_total") or 0
  archived = ctx.delta("archived_total") or 0
  errors = ctx.delta("archive_err_total") or 0
  if errors > 0:
    return [
      finding(
        cid,
        "fail",
        f"archive_err_total +{errors:g}",
        evidence=ctx.census[-1:],
      )
    ]
  if consumed > 0 and archived <= 0:
    return [
      finding(
        cid,
        "fail",
        f"consumed +{consumed:g} but archived_total flat",
        evidence=ctx.census[-1:],
      )
    ]
  if consumed <= 0:
    return [finding(cid, "n/a", "nothing consumed in the window")]
  return [
    finding(cid, "info", f"archived +{archived:g} / consumed +{consumed:g}")
  ]


def check_dup_ratio(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-DUP-RATIO``: redelivered duplicates and stale items stay rare.

  Source: census ``dup_skipped_total`` / ``stale_unarchived_total`` per
  ``consumed_total``; fallback the ``listend dup_samples`` lines against
  the 600 s consume counts (that line logs only when non-zero).

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when either ratio exceeds ``DUP_RATIO_FAIL``.

  Examples:
    >>> check_dup_ratio(ListendContext("t0", [], None, 0.0, 5.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-DUP-RATIO"
  consumed = ctx.delta("consumed_total")
  if consumed is not None:
    skipped = ctx.delta("dup_skipped_total") or 0
    stale = ctx.delta("stale_unarchived_total") or 0
    source, ev = "census", ctx.census[-1:]
  else:
    counts = [num(group(r, "STATUS", "consumed")) for r in _statuses(ctx)]
    if not counts:
      return [_no_census(ctx, cid)]
    dups = ctx.with_sig("DUP-SAMPLES")
    consumed = sum(c or 0 for c in counts)
    skipped = sum(num(r.tokens.get("skipped")) or 0 for r in dups)
    stale = sum(num(r.tokens.get("stale_unarchived")) or 0 for r in dups)
    source, ev = "dup_samples lines", dups
  if consumed <= 0:
    return [finding(cid, "n/a", f"nothing consumed ({source})")]
  ratio = max(skipped, stale) / consumed
  actual = {"consumed": consumed, "skipped": skipped, "stale": stale}
  ctx.margin(cid, "DUP_RATIO_FAIL", ratio, C.DUP_RATIO_FAIL)
  if ratio > C.DUP_RATIO_FAIL:
    return [
      finding(
        cid,
        "fail",
        f"dup skipped {skipped:g}, stale_unarchived {stale:g} per"
        f" {consumed:g} consumed ({ratio:.4%} > {C.DUP_RATIO_FAIL:.2%},"
        f" {source})",
        expected=f"<= {C.DUP_RATIO_FAIL}",
        actual=actual,
        evidence=ev,
      )
    ]
  return [finding(cid, "info", f"dup ratio {ratio:.4%} ({source})")]


def check_ack(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-ACK``: archived messages are acked, and acks stay valid.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on ``unknown delivery tag``, ack / nack scheduling
    failure lines, acked rising faster than archived plus duplicates, or
    archived rising with acked flat.

  Examples:
    >>> check_ack(ListendContext("t0", [], None, 0.0, 5.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-ACK"
  sigs = {
    "UNKNOWN-DELIVERY-TAG",
    "ACK-SCHEDULE-FAILED",
    "NACK-AFTER-ERROR-FAILED",
  }
  lines = [r for r in ctx.records if sigs.intersection(r.sig_ids)]
  if lines:
    return [
      finding(
        cid,
        "fail",
        f"{len(lines)} ack/nack failure or unknown delivery tag lines",
        evidence=lines,
      )
    ]
  skip = _need_delta(ctx, cid, "acked_total")
  if skip is not None:
    return [skip]
  acked = ctx.delta("acked_total") or 0
  archived = ctx.delta("archived_total") or 0
  dup = ctx.delta("dup_skipped_total") or 0
  if acked > archived + dup:
    return [
      finding(
        cid,
        "fail",
        f"acked +{acked:g} > archived +{archived:g} + dup +{dup:g}",
        evidence=ctx.census[-1:],
      )
    ]
  if archived > 0 and acked <= 0:
    return [
      finding(cid, "fail", f"archived +{archived:g} but acked_total flat")
    ]
  return [finding(cid, "info", f"acked +{acked:g}, archived +{archived:g}")]


def check_unacked_pinned(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-UNACKED-PINNED``: broker unacked stays below the QoS cap.

  The capture saw 1-26 unacked against a cap of 16 x 32.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when unacked sits at consumers x prefetch at this
    and the previous tier; warn when only at this one.

  Examples:
    >>> check_unacked_pinned(ListendContext("t0", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-UNACKED-PINNED"
  q, n, pre = ctx.ingest_queue, ctx.consumers, ctx.prefetch
  if q is None or n is None or pre is None:
    return [
      finding(
        cid,
        "skipped",
        f"queue row, consumers or prefetch unknown (rabbitmq"
        f" {ctx.rabbitmq.get('status')})",
      )
    ]
  cap = n * pre
  if q["messages_unacknowledged"] < cap:
    return [
      finding(cid, "info", f"unacked {q['messages_unacknowledged']} < {cap}")
    ]
  before = ((ctx.prev_summary or {}).get("rabbitmq") or {}).get("pinned")
  return [
    finding(
      cid,
      "fail" if before else "warn",
      f"unacked {q['messages_unacknowledged']} at the QoS cap {n} x {pre}"
      + (" at this and the previous tier" if before else ""),
      expected=f"< {cap}",
      actual=q["messages_unacknowledged"],
    )
  ]


def check_nack(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-NACK``: no message is nacked on an archive error.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on ``Error processing message`` lines, an
    ``archive_write_failed`` ACTION_REQUIRED or a rising
    ``nack_error_total``.

  Examples:
    >>> check_nack(ListendContext("t0", [], None, 0.0, 5.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-NACK"
  lines = ctx.with_sig("PROCESSING-ERROR")
  if lines:
    kinds = Counter(r.tokens.get("action_required", "-") for r in lines)
    return [
      finding(
        cid,
        "fail",
        f"{len(lines)} 'Error processing message' nacks"
        f" (ACTION_REQUIRED kinds {dict(kinds)})",
        evidence=lines,
      )
    ]
  skip = _need_delta(ctx, cid, "nack_error_total")
  if skip is not None:
    return [skip]
  nacks = ctx.delta("nack_error_total") or 0
  if nacks > 0:
    return [
      finding(
        cid, "fail", f"nack_error_total +{nacks:g}", evidence=ctx.census[-1:]
      )
    ]
  return [finding(cid, "info", "no error nacks")]


def check_archive_hold(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-ARCHIVE-HOLD``: no delivery waits on a failing archive write.

  listend holds a delivery unacked and stops consuming while an archive
  write fails for a reason only an operator clears (disk full, quota,
  permission, read-only file system).

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on an ``archive hold`` stop or waiting line or a
    rising ``archive_hold_total``.

  Examples:
    >>> check_archive_hold(ListendContext("t0", [], None, 0.0, 5.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-ARCHIVE-HOLD"
  lines = ctx.with_sig("ARCHIVE-HOLD") + ctx.with_sig("ARCHIVE-HOLD-WAITING")
  held = ctx.delta("archive_hold_total") if ctx.census else None
  if lines or (held or 0) > 0:
    return [
      finding(
        cid,
        "fail",
        f"archive writes failing: {len(lines)} hold lines,"
        f" archive_hold_total +{held or 0:g}",
        evidence=lines or ctx.census[-1:],
      )
    ]
  skip = _need_delta(ctx, cid, "archive_hold_total")
  if skip is not None:
    return [skip]
  return [finding(cid, "info", "no held delivery")]


def check_space_pause(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-SPACE-PAUSE``: listend consumes; free space is above its floor.

  Below the archive space floor listend stops consuming and messages wait
  in the broker, then in the node spools.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail while the newest census has ``space_paused_s`` above
    0; warn when a pause started in the window and ended; skipped without
    the census token.

  Examples:
    >>> check_space_pause(ListendContext("t0", [], None, 0.0, 5.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-SPACE-PAUSE"
  lines = ctx.with_sig("SPACE-PAUSE")
  paused_s = num(ctx.last("space_paused_s"))
  if paused_s:
    return [
      finding(
        cid,
        "fail",
        f"consume stopped for {paused_s:g} s: the archive filesystem is"
        " below the listend floor",
        evidence=lines or ctx.census[-1:],
      )
    ]
  pauses = ctx.delta("space_pause_total") if ctx.census else None
  if lines or (pauses or 0) > 0:
    return [
      finding(
        cid,
        "warn",
        f"consume stopped for space and resumed (space_pause_total"
        f" +{pauses or 0:g})",
        evidence=lines or ctx.census[-1:],
      )
    ]
  if paused_s is None:
    return [
      finding(cid, "skipped", "no census space_paused_s token")
      if ctx.census
      else _no_census(ctx, cid)
    ]
  return [finding(cid, "info", "no space pause")]


def check_spool_deadline(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-SPOOL-DEADLINE``: no node spool fills while consume is stopped.

  ``spool_left_min_s`` is a lower bound of the time until the first node
  drops samples. A stop (space pause or archive hold) that has lasted as
  long as what is left is projected to outlast it. Nodes that report no
  spool time are given ``SPOOL_DEFAULT_S`` from the start of the stop.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when the running stop has reached or is projected
    to outlast the smallest spool; warn when nodes dropped samples or could
    not use their spool; skipped without the census tokens.

  Examples:
    >>> check_spool_deadline(ListendContext("t0", [], None, 0.0, 5.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-SPOOL-DEADLINE"
  if not ctx.census:
    return [_no_census(ctx, cid)]
  unknown = num(ctx.last("spool_unknown_n"))
  if unknown is None:
    return [finding(cid, "skipped", "no census spool_* tokens")]
  stopped = max(
    num(ctx.last(k)) or 0.0 for k in ("space_paused_s", "hold_paused_s")
  )
  host, left = (
    ctx.last("spool_left_min_host"),
    num(ctx.last("spool_left_min_s")),
  )
  bounds = [] if left is None else [(left, str(host))]
  if unknown:
    bounds.append(
      (C.SPOOL_DEFAULT_S - stopped, f"{unknown:g} nodes without a report")
    )
  ev = ctx.census[-1:]
  if stopped and bounds and min(bounds)[0] <= stopped:
    least, who = min(bounds)
    return [
      finding(
        cid,
        "fail",
        f"consume stopped for {stopped:g} s and {who} can spool"
        f" {max(0.0, least):g} s more before samples are lost",
        evidence=ev,
      )
    ]
  dropped = ctx.delta("spool_dropped") or 0
  fallback = num(ctx.last("spool_fallback_n")) or 0
  if dropped > 0 or fallback:
    return [
      finding(
        cid,
        "warn",
        f"nodes dropped {max(0, dropped):g} samples; {fallback:g} nodes"
        " cannot use their disk spool",
        evidence=ev,
      )
    ]
  shown = "no node reports a spool" if left is None else f"least {left:g} s"
  return [finding(cid, "info", f"{shown} ({unknown:g} nodes unknown)")]


def check_repeat_headers(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-ARCHIVE-REPEAT-HEADER``: no sample is archived twice.

  ``LISTEND-DUP-RATIO`` counts the duplicates listend skipped; this reads
  the archive for the ones it did not (for example a listend whose guard
  does not know the monitor's trailing ``%spool`` line).

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when a host's live segment repeats a sample header;
    skipped when the section is missing or skipped.

  Examples:
    >>> check_repeat_headers(ListendContext("t1", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-ARCHIVE-REPEAT-HEADER"
  sec = section(ctx.facts, "repeat_headers")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "repeat_headers"))]
  read = f"{sec['headers']} headers on {sec['hosts_read']} hosts"
  if not sec["repeat_n"]:
    return [finding(cid, "info", f"no repeated sample ({read})")]
  shown = "; ".join(f"{r['header']} x{r['copies']}" for r in sec["repeats"][:3])
  return [
    finding(
      cid,
      "fail",
      f"{sec['repeat_n']} samples archived more than once ({read}): {shown}",
      expected="every sample header once per segment",
      actual={"repeat_n": sec["repeat_n"]},
    )
  ]


def check_broker_policy(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-BROKER-POLICY``: the broker never drops an ingest message.

  Source: newest census ``broker_policy=`` (listend's last check of the
  ingest queue's quorum delivery limit); ``state=missing`` policy lines
  count until a later check passes.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on ``broker_policy=missing``, or a missing-policy
    line without ``broker_policy=ok``; skipped without the census token.

  Examples:
    >>> check_broker_policy(ListendContext("t0", [], None, 0.0, 5.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-BROKER-POLICY"
  bad = [
    r
    for r in ctx.with_sig("BROKER-POLICY")
    if group(r, "BROKER-POLICY", "state") != "ok"
  ]
  state = ctx.last("broker_policy")
  if state == "missing" or (bad and state != "ok"):
    return [
      finding(
        cid,
        "fail",
        f"ingest queue keeps a quorum delivery limit (broker_policy={state},"
        f" {len(bad)} missing-policy lines)",
        evidence=bad or ctx.census[-1:],
      )
    ]
  if state == "ok":
    text = "delivery limit disabled on the ingest queue"
    if bad:
      text += f" ({len(bad)} earlier check(s) could not confirm it)"
    return [finding(cid, "info", text)]
  if not ctx.census:
    return [_no_census(ctx, cid)]
  return [
    finding(
      cid,
      "skipped",
      f"census broker_policy={state} (no check yet, or an image without it)",
    )
  ]


def check_rotation(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-ROTATION``: ``$`` rotations keep happening.

  Source: census ``rotate_total`` / ``last_rotate_age_s``; fallback the
  600 s line unlink counts.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when ``last_rotate_age_s`` exceeds
    ``ROTATE_AGE_FAIL_S`` or messages flowed with no rotation.

  Examples:
    >>> check_rotation(ListendContext("t1", [], None, 0.0, 5.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-ROTATION"
  age = num(ctx.last("last_rotate_age_s"))
  ctx.margin(cid, "ROTATE_AGE_FAIL_S", age, C.ROTATE_AGE_FAIL_S)
  if age is not None and age > C.ROTATE_AGE_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"last_rotate_age_s={age:g} > {C.ROTATE_AGE_FAIL_S:g}",
        evidence=ctx.census[-1:],
      )
    ]
  rotated = ctx.delta("rotate_total")
  consumed = ctx.delta("consumed_total")
  if rotated is None:
    rows = _statuses(ctx)
    if not rows:
      return [_no_census(ctx, cid)]
    rotated = sum(num(group(r, "STATUS", "unlinks")) or 0 for r in rows)
    consumed = sum(num(group(r, "STATUS", "consumed")) or 0 for r in rows)
  if rotated > 0:
    return [finding(cid, "info", f"rotations +{rotated:g}")]
  if consumed:
    return [
      finding(
        cid, "fail", f"consumed +{consumed:g} with no $ rotation in the window"
      )
    ]
  return [finding(cid, "n/a", "nothing consumed in the window")]


def check_rotation_segments(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-ROTATION-SEGMENTS``: rotations leave digit segments behind.

  ``current`` is always hardlinked to a digit-epoch name, so a fresh host
  directory without one, or rotations with no unlink on the 600 s lines,
  is wrong.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on newest hosts with no digit segment, or on a
    rising ``rotate_total`` with no unlinks logged.

  Examples:
    >>> check_rotation_segments(ListendContext("t2", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-ROTATION-SEGMENTS"
  sec = section(ctx.facts, "archive")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "archive"))]
  bare = [
    h["host"]
    for h in sec.get("newest_hosts") or []
    if h["digit_segments"] == 0 and not h["segments_truncated"]
  ]
  rotated = ctx.delta("rotate_total") or 0
  unlinks = sum(num(group(r, "STATUS", "unlinks")) or 0 for r in _statuses(ctx))
  if bare or (rotated > 0 and _statuses(ctx) and unlinks == 0):
    return [
      finding(
        cid,
        "fail",
        f"{len(bare)} fresh hosts without a digit segment; rotate_total"
        f" +{rotated:g} with {unlinks:g} unlinks logged",
        actual={"hosts": bare[:20], "rotate": rotated, "unlinks": unlinks},
      )
    ]
  return [
    finding(
      cid,
      "info",
      f"{len(sec.get('newest_hosts') or [])} newest hosts have digit segments",
    )
  ]


def check_valkey(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-VALKEY``: recent_host writes keep flowing and never drop.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on ``valkey=err`` at boot, a rising
    ``valkey_drop_total`` (drops log only under DEBUG), a
    ``recent_host_idle_s`` above ``RECENT_HOST_IDLE_FAIL_S``, or no write
    while messages flowed.

  Examples:
    >>> check_valkey(ListendContext("t0", [], None, 0.0, 5.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-VALKEY"
  if ctx.boot.get("valkey") == "err":
    return [
      finding(
        cid,
        "fail",
        "boot_ready valkey=err",
        evidence=[ctx.boot_record] if ctx.boot_record else (),
      )
    ]
  skip = _need_delta(ctx, cid, "valkey_write_total")
  if skip is not None:
    return [skip]
  drops = ctx.delta("valkey_drop_total") or 0
  writes = ctx.delta("valkey_write_total") or 0
  idle = num(ctx.last("recent_host_idle_s"))
  ev = ctx.census[-1:]
  ctx.margin(cid, "RECENT_HOST_IDLE_FAIL_S", idle, C.RECENT_HOST_IDLE_FAIL_S)
  if drops > 0:
    return [finding(cid, "fail", f"valkey_drop_total +{drops:g}", evidence=ev)]
  if idle is not None and idle > C.RECENT_HOST_IDLE_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"recent_host_idle_s={idle:g} > {C.RECENT_HOST_IDLE_FAIL_S:g}",
        evidence=ev,
      )
    ]
  if writes <= 0 and (ctx.delta("consumed_total") or 0) > 0:
    return [finding(cid, "fail", "messages consumed, valkey_write_total flat")]
  return [finding(cid, "info", f"valkey writes +{writes:g}, no drops")]


def check_valkey_facts(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-VALKEY-FACTS``: Valkey keys match the hosts listend sees.

  One site had 1521 ``ingest_rotation:v1`` and 1522 ``monitor_identity``
  keys against 2128 ``recent_host``; the others matched within 22.

  Args:
    ctx (ListendContext): Tier inputs (facts ``valkey`` and
      ``current_vs_recent_host``).

  Returns:
    list[Finding]: Fail when either key family falls short of
    ``recent_host`` by more than ``VALKEY_DEFICIT_FAIL_FRAC``, or when
    fresh ``current`` files lack a fresh ``recent_host`` above
    ``RECENT_HOST_JOIN_FAIL_FRAC``; warn below that share. A sampled host
    without ``recent_host`` whose ``current`` file is older than the time
    since StartedAt is left out (``before_start``): the redeploy's Valkey
    restart emptied its key and it has not sent since. The key-family
    deficit fails only once the pipeline has run ``ROTATE_AGE_FAIL_S``:
    a Valkey restart empties both families and a host writes them again
    only on its next ``$`` rotation, so a deficit in a younger window is
    skipped as too early.

  Examples:
    >>> check_valkey_facts(ListendContext("t0", [], None, 0.0, 1.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-VALKEY-FACTS"
  vk = section(ctx.facts, "valkey")
  join = section(ctx.facts, "current_vs_recent_host")
  if vk is None and join is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "valkey"))]
  bad: list[str] = []
  warn: list[str] = []
  early: list[str] = []
  actual: dict[str, Any] = {}
  young = ctx.end - ctx.started_at < C.ROTATE_AGE_FAIL_S
  if vk is not None:
    pre = vk["prefixes"]
    rh = pre["recent_host"]
    for key in ("ingest_rotation", "monitor_identity"):
      other = pre[key]
      actual[key] = other["count"]
      if rh["truncated"] or other["truncated"] or not rh["count"]:
        continue
      short = (rh["count"] - other["count"]) / rh["count"]
      ctx.margin(
        cid, "VALKEY_DEFICIT_FAIL_FRAC", short, C.VALKEY_DEFICIT_FAIL_FRAC
      )
      if short > C.VALKEY_DEFICIT_FAIL_FRAC:
        (early if young else bad).append(
          f"{key} {other['count']} keys vs recent_host {rh['count']}"
          f" ({short:.0%} short)"
        )
    actual["recent_host"] = rh["count"]
  if join is not None and join["fresh_hosts"]:
    up_s = (ctx.facts.get("collected_at") or ctx.end) - ctx.started_at
    before_start = sum(
      1
      for s in join.get("samples") or []
      if s["recent_host_age_s"] is None and s["current_age_s"] > up_s
    )
    lost = join["missing"] + join["lagging"] - before_start
    share = lost / join["fresh_hosts"]
    actual["join"] = {k: join[k] for k in ("fresh_hosts", "missing", "lagging")}
    actual["join"]["before_start"] = before_start
    text = (
      f"{lost} of {join['fresh_hosts']} fresh hosts have a missing or"
      " lagging recent_host"
    )
    ctx.margin(
      cid, "RECENT_HOST_JOIN_FAIL_FRAC", share, C.RECENT_HOST_JOIN_FAIL_FRAC
    )
    if share > C.RECENT_HOST_JOIN_FAIL_FRAC:
      bad.append(text)
    elif lost:
      warn.append(text)
  if bad or warn:
    return [
      finding(
        cid,
        "fail" if bad else "warn",
        "; ".join(bad + warn),
        actual=actual,
      )
    ]
  if early:
    return [
      finding(
        cid,
        "skipped",
        "; ".join(early)
        + f" {ctx.end - ctx.started_at:.0f}s after StartedAt, before one"
        " monitor schema rotation",
        actual=actual,
        tags=[TOO_EARLY_TAG],
      )
    ]
  return [finding(cid, "info", "Valkey key counts agree", actual=actual)]


def _db_state(ctx: ListendContext, cid: str) -> Finding | None:
  """Return the n/a or skipped finding when live DB ingest is not on.

  Args:
    ctx (ListendContext): Tier inputs.
    cid (str): Check id.

  Returns:
    Finding | None: ``n/a`` when off, ``skipped`` when unknown, None when
    on.

  Examples:
    >>> _db_state(ListendContext("t0", [], None, 0.0, 1.0), "X").severity
    'skipped'
  """
  if ctx.db_on is False:
    return finding(cid, "n/a", C.LIVE_DB_NA.removeprefix("n/a: "))
  if ctx.db_on is None:
    return finding(
      cid, "skipped", "live DB state unknown (no boot_ready, no pool line)"
    )
  return None


def check_live_db_submit(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-LIVE-DB-SUBMIT``: live DB submits flow and rarely drop.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: n/a with live DB off; fail on submit failures, a
    ``busy_idle_s db`` above ``DB_IDLE_FAIL_S``, drops above
    ``DB_DROP_FAIL_FRAC`` of submits (evidence: the window's
    ``DB-DROP-STACK`` samples), or no submit while messages flowed.

  Examples:
    >>> check_live_db_submit(ListendContext("t0", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-LIVE-DB-SUBMIT"
  na = _db_state(ctx, cid)
  if na is not None:
    return [na]
  failed = ctx.with_sig("DB-SUBMIT-FAILED")
  if failed:
    return [
      finding(cid, "fail", f"submit failed x{len(failed)}", evidence=failed)
    ]
  skip = _need_delta(ctx, cid, "db_submit_total")
  if skip is not None:
    return [skip]
  submits = ctx.delta("db_submit_total") or 0
  drops = ctx.delta("db_drop_total") or 0
  idle = ctx.busy_idle("db")
  ctx.margin(cid, "DB_IDLE_FAIL_S", idle, C.DB_IDLE_FAIL_S)
  if submits:
    ctx.margin(cid, "DB_DROP_FAIL_FRAC", drops / submits, C.DB_DROP_FAIL_FRAC)
  if idle is not None and idle > C.DB_IDLE_FAIL_S:
    return [finding(cid, "fail", f"busy_idle_s db={idle:g}")]
  if submits and drops / submits > C.DB_DROP_FAIL_FRAC:
    return [
      finding(
        cid,
        "fail",
        f"db_drop_total +{drops:g} of {submits:g} submits",
        evidence=ctx.with_sig("DB-DROP-STACK"),
      )
    ]
  if submits <= 0 and (ctx.delta("consumed_total") or 0) > 0:
    return [finding(cid, "fail", "messages consumed, db_submit_total flat")]
  return [finding(cid, "info", f"db submits +{submits:g}, drops +{drops:g}")]


def check_live_db_write(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-LIVE-DB-WRITE``: live DB parse and write succeed.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: n/a with live DB off; fail on ``db_err_total`` rising,
    ``DB_RESPAWN_FAIL_N`` worker respawns, ``flush_elapsed_max_s`` above
    ``FLUSH_ELAPSED_FAIL_S`` or no ``db_ok`` while submits flowed; warn on
    ``schema_miss``.

  Examples:
    >>> check_live_db_write(ListendContext("t0", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-LIVE-DB-WRITE"
  na = _db_state(ctx, cid)
  if na is not None:
    return [na]
  respawns = ctx.with_sig("DB-WORKER-RESPAWN")
  ctx.margin(cid, "DB_RESPAWN_FAIL_N", len(respawns), C.DB_RESPAWN_FAIL_N)
  if len(respawns) >= C.DB_RESPAWN_FAIL_N:
    return [
      finding(
        cid, "fail", f"worker respawns x{len(respawns)}", evidence=respawns
      )
    ]
  flushes = [
    (r, num(r.tokens.get("flush_elapsed_max_s")) or 0) for r in _statuses(ctx)
  ]
  for _r, s in flushes:
    ctx.margin(cid, "FLUSH_ELAPSED_FAIL_S", s, C.FLUSH_ELAPSED_FAIL_S)
  slow = [r for r, s in flushes if s > C.FLUSH_ELAPSED_FAIL_S]
  if slow:
    return [
      finding(
        cid,
        "fail",
        f"flush_elapsed_max_s > {C.FLUSH_ELAPSED_FAIL_S:g} on {len(slow)}"
        " 600 s lines",
        evidence=slow,
      )
    ]
  skip = _need_delta(ctx, cid, "db_ok_total")
  if skip is not None:
    return [skip]
  errors = ctx.delta("db_err_total") or 0
  ok = ctx.delta("db_ok_total") or 0
  if errors > 0:
    return [finding(cid, "fail", f"db_err_total +{errors:g}")]
  if ok <= 0 and (ctx.delta("db_submit_total") or 0) > 0:
    return [finding(cid, "fail", "db submits flowed, db_ok_total flat")]
  misses = [
    r for r in _statuses(ctx) if (num(r.tokens.get("schema_miss")) or 0)
  ]
  if misses:
    return [finding(cid, "warn", "schema_miss > 0", evidence=misses)]
  return [finding(cid, "info", f"db_ok +{ok:g}")]


def check_live_db_backpressure(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-LIVE-DB-BACKPRESSURE``: pause mode behaves.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: n/a with live DB off; fail on ``paused=1`` on two 600 s
    lines in a row, a pause in ``drop`` mode, or more than
    ``PAUSE_SHARE_FAIL`` of the window paused.

  Examples:
    >>> check_live_db_backpressure(ListendContext("t0", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-LIVE-DB-BACKPRESSURE"
  na = _db_state(ctx, cid)
  if na is not None:
    return [na]
  rows = _statuses(ctx)
  if not rows:
    return [
      too_few(ctx, cid, 1, C.STATUS_INTERVAL_S, "600 s line", "no 600 s line")
    ]
  paused = [num(r.tokens.get("paused")) for r in rows]
  enters = sum(num(r.tokens.get("pause_enters")) or 0 for r in rows)
  share = sum(num(r.tokens.get("pause_s")) or 0 for r in rows) / (
    _hours(ctx) * 3600.0
  )
  mode = ctx.boot.get("backpressure")
  bad = []
  if _two_in_a_row(paused, 0):
    bad.append("paused=1 on consecutive 600 s lines")
  if mode == "drop" and enters > 0:
    bad.append(f"pause_enters={enters:g} in drop mode")
  ctx.margin(cid, "PAUSE_SHARE_FAIL", share, C.PAUSE_SHARE_FAIL)
  if share > C.PAUSE_SHARE_FAIL:
    bad.append(f"paused {share:.0%} of the window")
  if bad:
    return [finding(cid, "fail", "; ".join(bad), evidence=rows)]
  return [finding(cid, "info", f"pause share {share:.0%} ({mode})")]


def check_live_db_codon(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-LIVE-DB-CODON``: live samples parse on Codon, without errors.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: n/a with live DB off; fail when boot_ready reports
    ``codon_parse=`` other than ``enabled`` on the free-threaded pipeline
    interpreter (``abi=`` ending in ``t``; warn on another ABI), when a
    ``sample parse failed`` WARN line is in the window, or when
    ``db_parse_err_total`` rose; skipped when boot_ready has no
    ``codon_parse=`` (an image without the token).

  Examples:
    >>> check_live_db_codon(ListendContext("t0", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-LIVE-DB-CODON"
  na = _db_state(ctx, cid)
  if na is not None:
    return [na]
  failed = ctx.with_sig("DB-PARSE-FAILED")
  rose = ctx.delta("db_parse_err_total") or 0
  if failed or rose > 0:
    return [
      finding(
        cid,
        "fail",
        f"live sample parse failed: db_parse_err_total +{rose:g},"
        f" {len(failed)} WARN lines (the samples stay out of host_data"
        " until sync_timedb ingests their segment)",
        evidence=failed,
      )
    ]
  status = ctx.boot.get("codon_parse")
  abi = ctx.boot.get("abi") or ""
  if status is None:
    return [
      finding(cid, "skipped", "boot_ready has no codon_parse= (older image)")
    ]
  if status != "enabled":
    severity = "fail" if abi.endswith("t") else "warn"
    return [
      finding(
        cid,
        severity,
        f"live DB parse runs codon_parse={status} on abi={abi or '?'}:"
        " the CPython twin, not the Codon path",
      )
    ]
  return [finding(cid, "info", f"codon_parse=enabled on abi={abi}")]


def check_live_db_complete(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-LIVE-DB-COMPLETE``: no live sample is incomplete in host_data.

  sync_timedb treats a present (host, unix second) as ingested and never
  backfills it from the archive, so a sample second that ``host_data``
  holds with fewer keys than the archived-file ingest would write is lost
  for good. The collector's ``live_db_complete`` section compares both for
  a few sample seconds of each host's live segment, which sync_timedb never
  ingests, so every row there came from listend.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: n/a with live DB off; fail when a sampled second is in
    ``host_data`` but misses expected keys, or is absent (sampled seconds
    are older than ``LIVE_COMPLETE_MIN_AGE_S``, so listend did not write
    it; hpcperfstats04 2026-12-18 wrote every sample 6 h early); skipped
    when the section is missing or skipped or no sample could be read;
    info when every sample is complete.

  Examples:
    >>> check_live_db_complete(ListendContext("t1", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-LIVE-DB-COMPLETE"
  na = _db_state(ctx, cid)
  if na is not None:
    return [na]
  sec = section(ctx.facts, "live_db_complete")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "live_db_complete"))]
  read = [s for s in sec["samples"] if s["db_error"] is None]
  bad = [s for s in read if s["db_n"] and s["missing_n"]]
  missing = [s for s in read if not s["db_n"]]
  absent = len(missing)
  actual = {
    "segments": sec["segments"],
    "samples": len(sec["samples"]),
    "read": len(read),
    "incomplete": len(bad),
    "absent": absent,
    "db_errors": len(sec["samples"]) - len(read),
    "parse_errors": len(sec["parse_errors"]),
  }
  if bad:
    shown = "; ".join(
      f"{s['host']} @{s['second']} has {s['db_n']} of {s['expected_n']}"
      f" keys, missing {', '.join(s['missing'][:3])}"
      for s in bad[: C.LIVE_COMPLETE_SHOWN]
    )
    return [
      finding(
        cid,
        "fail",
        f"{len(bad)} of {len(read)} sampled seconds are incomplete in"
        f" host_data (sync_timedb will not backfill them): {shown}",
        expected="every present sample second holds every key",
        actual=actual,
      )
    ]
  if not read:
    why = "; ".join(sec["parse_errors"][:2]) or "every DB read failed"
    return [
      finding(cid, "skipped", f"no sample second read: {why}", actual=actual)
    ]
  if missing:
    shown = ", ".join(
      f"{s['host']} @{s['second']}" for s in missing[: C.LIVE_COMPLETE_SHOWN]
    )
    return [
      finding(
        cid,
        "fail",
        f"{absent} of {len(read)} settled live seconds are not in"
        " host_data: listend did not write them (sync_timedb has not seen"
        f" the live segment yet): {shown}",
        expected="every settled live sample second is in host_data",
        actual=actual,
      )
    ]
  return [
    finding(
      cid,
      "info",
      f"{len(read)} sampled seconds complete",
      actual=actual,
    )
  ]


def check_sentinel_summary(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-SENTINEL-SUMMARY``: every -13 / -14 series has a summary run.

  Ingest stores the monitor 3.1-5 codes -13 (``PMU_CONTENDED``) and -14
  (``ROTATED_OUT``) in ``host_data`` and merges their run-length intervals
  into ``host_sentinel_summary``, the only source Job Detail explains them
  from. A failed merge only logs ERROR and keeps the rows, so the codes
  would stay unexplained. The collector's ``sentinel_summary`` section
  compares both on the freshest hosts over a recent window.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when a sampled -13 / -14 series has no overlapping
    run; skipped when the section is missing or skipped or every host read
    failed; n/a when no sampled host sent -13 / -14 (monitors before 3.1-5
    or no reduced-mode node); info when every series has a run.

  Examples:
    >>> check_sentinel_summary(ListendContext("t1", [], None, 0.0, 1.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-SENTINEL-SUMMARY"
  sec = section(ctx.facts, "sentinel_summary")
  if sec is None:
    return [finding(cid, "skipped", section_why(ctx.facts, "sentinel_summary"))]
  read = [h for h in sec["hosts"] if h["db_error"] is None]
  actual = {
    "hosts": len(sec["hosts"]),
    "read": len(read),
    "series": sec["series_n"],
    "missing": sec["missing_n"],
  }
  if sec["missing_n"]:
    shown = "; ".join(
      f"{m['host']} {m['type']}/{m['event']}/{m['dev']} code {m['code']}"
      f" ({m['rows']} rows)"
      for m in sec["missing"][: C.SENTINEL_SUMMARY_SHOWN]
    )
    return [
      finding(
        cid,
        "fail",
        f"{sec['missing_n']} of {sec['series_n']} sentinel series (-13 /"
        " -14) in host_data have no host_sentinel_summary run (Job Detail"
        f" cannot explain them): {shown}",
        expected="every -13 / -14 series has an overlapping summary run",
        actual=actual,
      )
    ]
  if not read:
    return [
      finding(cid, "skipped", "every sampled host read failed", actual=actual)
    ]
  if not sec["series_n"]:
    return [
      finding(
        cid,
        "n/a",
        f"no sampled host sent -13 / -14 ({len(read)} hosts read)",
        actual=actual,
      )
    ]
  hosts_with = sum(1 for h in read if h["series_n"])
  return [
    finding(
      cid,
      "info",
      f"{sec['series_n']} sentinel series (-13 / -14) on {hosts_with} hosts"
      " all summarized",
      actual=actual,
    )
  ]


def check_census_alive(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-CENSUS-ALIVE``: the census and the 600 s line keep printing.

  The idle-monitor thread runs the 600 s broker probe synchronously, so a
  slow broker shows as a census gap; the finding names it.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on a census gap above ``CENSUS_GAP_FAIL_S``, a
    600 s line gap above ``STATUS_GAP_FAIL_S``, a ``census_error`` line,
    or no census while boot_ready shows the telemetry.

  Examples:
    >>> check_census_alive(ListendContext("t0", [], None, 0.0, 5.0))[0].severity
    'skipped'
  """
  cid = "LISTEND-CENSUS-ALIVE"
  errors = ctx.with_sig("CENSUS-ERROR")
  if errors:
    return [
      finding(cid, "fail", f"census_error x{len(errors)}", evidence=errors)
    ]
  rows = ctx.census
  if not rows:
    span = ctx.end - ctx.window_start
    if ctx.boot_record is not None and span > C.CENSUS_GAP_FAIL_S:
      return [finding(cid, "fail", f"boot_ready but no census in {span:.0f}s")]
    return [_no_census(ctx, cid)]
  worst, where = ctx.end - ts(rows[-1]), rows[-1:]
  for a, b in itertools.pairwise(rows):
    if ts(b) - ts(a) > worst:
      worst, where = ts(b) - ts(a), [a, b]
  for r in rows:
    gap = num(r.tokens.get("census_gap_s"))
    if gap is not None and gap > worst:
      worst, where = gap, [r]
  ctx.margin(cid, "CENSUS_GAP_FAIL_S", worst, C.CENSUS_GAP_FAIL_S)
  if worst > C.CENSUS_GAP_FAIL_S:
    probe = ctx.with_sig("QUEUE-DEPTH-FAILED") or _statuses(ctx)
    return [
      finding(
        cid,
        "fail",
        f"census gap {worst:.0f}s > {C.CENSUS_GAP_FAIL_S:g}s (the idle"
        " monitor runs the 600 s broker probe synchronously; a slow"
        " broker probe blocks it)",
        actual={"max_gap_s": round(worst)},
        evidence=[*where, *probe[-1:]],
      )
    ]
  status = _statuses(ctx)
  gaps = [ts(b) - ts(a) for a, b in itertools.pairwise(status)]
  ctx.margin(
    cid, "STATUS_GAP_FAIL_S", max(gaps, default=None), C.STATUS_GAP_FAIL_S
  )
  if gaps and max(gaps) > C.STATUS_GAP_FAIL_S:
    return [
      finding(
        cid,
        "fail",
        f"600 s line gap {max(gaps):.0f}s > {C.STATUS_GAP_FAIL_S:g}s",
        evidence=status,
      )
    ]
  return [finding(cid, "info", f"max census gap {worst:.0f}s")]


def check_census_totals(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-CENSUS-TOTALS``: census totals only fall at a boot.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when a ``*_total`` falls between census lines with
    no ``boot_ready`` between them, or the driver saw a restart with no
    boot_ready in the window.

  Examples:
    >>> check_census_totals(ListendContext("t0", [], None, 0.0, 5.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-CENSUS-TOTALS"
  if not ctx.census:
    return [_no_census(ctx, cid)]
  boots = [ts(r) for r in ctx.of_kind("boot_ready")]
  if ctx.restarted and "uptime_s fell" in ctx.restarted and not boots:
    return [
      finding(
        cid,
        "fail",
        f"{ctx.restarted} with no boot_ready in the window",
        evidence=ctx.census[:1],
      )
    ]
  for a, b in itertools.pairwise(ctx.census):
    fell = [
      k
      for k in TOTAL_KEYS
      if (num(b.tokens.get(k)) or 0) < (num(a.tokens.get(k)) or 0)
    ]
    if fell and not any(ts(a) <= t <= ts(b) for t in boots):
      return [
        finding(
          cid,
          "fail",
          f"census totals fell without a boot_ready: {', '.join(fell)}",
          evidence=[a, b],
        )
      ]
  return [finding(cid, "info", "census totals monotonic within each process")]


def check_queue_probe(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-QUEUE-PROBE``: the 600 s broker probe answers.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when more than half the 600 s lines say
    ``waiting: n/a``; warn on any n/a or probe failure line.

  Examples:
    >>> check_queue_probe(ListendContext("t0", [], None, 0.0, 60.0))[0].severity
    'n/a'
  """
  cid = "LISTEND-QUEUE-PROBE"
  rows = _statuses(ctx)
  if not rows:
    return [
      too_few(ctx, cid, 1, C.STATUS_INTERVAL_S, "600 s line", "no 600 s line")
    ]
  na = [r for r in rows if group(r, "STATUS", "waiting") == "n/a"]
  failed = ctx.with_sig("QUEUE-DEPTH-FAILED")
  if len(na) * 2 > len(rows):
    return [
      finding(
        cid,
        "fail",
        f"waiting n/a on {len(na)} of {len(rows)} 600 s lines",
        evidence=[*na, *failed],
      )
    ]
  if na or failed:
    return [
      finding(
        cid,
        "warn",
        f"waiting n/a x{len(na)}, probe failures x{len(failed)}",
        evidence=[*na, *failed],
      )
    ]
  return [finding(cid, "info", f"broker probe answered {len(rows)} times")]


def check_reconnect_rising(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-RECONNECT-RISING``: consumers do not reconnect nonstop.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when ``reconnect_total`` rose at each of the last
    ``RECONNECT_RISING_N`` census lines.

  Examples:
    >>> check_reconnect_rising(ListendContext("t0", [], None, 0.0, 5.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-RECONNECT-RISING"
  if not ctx.census:
    return [_no_census(ctx, cid)]
  tail = [num(r.tokens.get("reconnect_total")) for r in ctx.census]
  run = 0
  for a, b in itertools.pairwise(tail):
    run = run + 1 if a is not None and b is not None and b > a else 0
  ctx.margin(cid, "RECONNECT_RISING_N", run, C.RECONNECT_RISING_N)
  tail = tail[-(C.RECONNECT_RISING_N + 1) :]
  rising = len(tail) > C.RECONNECT_RISING_N and all(
    a is not None and b is not None and b > a
    for a, b in itertools.pairwise(tail)
  )
  if rising:
    return [
      finding(
        cid,
        "fail",
        f"reconnect_total rose at each of the last {C.RECONNECT_RISING_N}"
        f" census lines ({tail[0]:g} -> {tail[-1]:g})",
        evidence=ctx.census[-2:],
      )
    ]
  return [
    finding(cid, "info", f"reconnect_total={ctx.last('reconnect_total')}")
  ]


def check_amqp_errors(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-AMQP-ERRORS``: broker connect and consume errors.

  The capture saw 448 and 64 connect errors in two boot windows and 7284
  ``Error while consuming`` lines in 25 h at one site. hpcperfstats03
  logged one connect error per consumer (16) while the broker was not yet
  accepting, then ``boot_ready consuming=16/16``: that boot race is
  reported as ``boot_connect_errors`` and does not fail; a partial
  ``consuming=`` is ``LISTEND-BOOT-READY``'s fail and keeps failing here.
  The wait for the broker before any consumer starts logs ``listend
  broker_wait`` (``broker_wait_lines``, never a fail here); connect-error
  and 541 counts add each line's ``suppressed_n=``.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail on any ``Error establishing RabbitMQ connection``
    except those at or before a ``boot_ready`` with every consumer
    consuming, or on consume / 541 / peer-reset errors above
    ``CONSUME_ERRORS_FAIL_PER_H``; warn on fewer.

  Examples:
    >>> check_amqp_errors(ListendContext("t0", [], None, 0.0, 1.0))[0].tags
    ['pass']
  """
  cid = "LISTEND-AMQP-ERRORS"
  connect = ctx.with_sig("CONNECT-ERROR")
  boot = ctx.boot_record
  consuming = boot.tokens.get("consuming") if boot else None
  have, _, want = (consuming or "").partition("/")
  boot_race = [r for r in connect if have and have == want and r.ts <= boot.ts]
  connect = [r for r in connect if r.ts > boot.ts] if boot_race else connect
  consume = [
    *ctx.with_sig("CONSUME-ERROR"),
    *ctx.with_sig("QUORUM-541"),
    *ctx.with_sig("PEER-RESET"),
  ]
  n_connect, n_race, n_consume = map(
    _throttled_count, (connect, boot_race, consume)
  )
  rate = n_consume / _hours(ctx)
  actual = {
    "connect_errors": n_connect,
    "boot_connect_errors": n_race,
    "broker_wait_lines": len(ctx.with_sig("BROKER-WAIT")),
    "consume_errors": n_consume,
    "consume_per_h": round(rate, 2),
  }
  msg = (
    f"{n_connect} 'Error establishing RabbitMQ connection', {n_consume}"
    f" consume/541/peer-reset errors ({rate:.1f}/h)"
  )
  ctx.margin(
    cid, "CONSUME_ERRORS_FAIL_PER_H", rate, C.CONSUME_ERRORS_FAIL_PER_H
  )
  if connect or rate > C.CONSUME_ERRORS_FAIL_PER_H:
    return [
      finding(
        cid,
        "fail",
        msg,
        expected=f"no connect error, <= {C.CONSUME_ERRORS_FAIL_PER_H:g}/h",
        actual=actual,
        evidence=[*connect[:4], *consume[:4]],
      )
    ]
  if consume:
    return [finding(cid, "warn", msg, actual=actual, evidence=consume)]
  if boot_race:
    return [
      finding(
        cid,
        "info",
        f"{n_race} 'Error establishing RabbitMQ connection' before"
        f" boot_ready consuming={have}/{want} (boot race), none after",
        actual=actual,
        evidence=[*boot_race[:3], boot],
      )
    ]
  return [
    finding(cid, "info", "no AMQP connect or consume errors", actual=actual)
  ]


def check_rebind(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-REBIND``: consumers do not rebind after boot.

  Each process logs ``listend amqp consumer=`` once per consumer at boot;
  more lines are reconnect rebinds (the churn site logged dozens), and
  each adds its ``suppressed_n=`` (the throttled rebinds held back).

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail when rebinds exceed one round of the consumer
    count; warn on fewer.

  Examples:
    >>> check_rebind(ListendContext("t0", [], None, 0.0, 1.0))[0].tags
    ['pass']
  """
  cid = "LISTEND-REBIND"
  lines = ctx.with_sig("AMQP-CONSUMER")
  boots = sum(
    int(num(group(r, "AMQP-CONSUMERS", "n")) or 0)
    for r in ctx.with_sig("AMQP-CONSUMERS")
  )
  rebinds = max(0, _throttled_count(lines) - boots)
  if not rebinds:
    return [finding(cid, "info", "no consumer rebind after boot")]
  n = ctx.consumers or 1
  return [
    finding(
      cid,
      "fail" if rebinds > n else "warn",
      f"{rebinds} consumer rebinds after boot ({n} consumers)",
      actual={"rebinds": rebinds, "consumers": n},
      evidence=lines[-4:],
    )
  ]


def check_watcher(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-WATCHER``: broker memory stays below the ERROR bands.

  Args:
    ctx (ListendContext): Tier inputs (rabbitmq-watcher lines).

  Returns:
    list[Finding]: Fail on an ERROR band line, a watcher gap above
    ``WATCHER_GAP_FAIL_S`` or no watcher line in a long window; warn on
    ``fetch_failed``.

  Examples:
    >>> check_watcher(ListendContext("t0", [], None, 0.0, 60.0))[0].severity
    'n/a'
  """
  cid = "LISTEND-WATCHER"
  rows = ctx.watcher
  span = ctx.end - ctx.window_start
  if not rows:
    if span < C.WATCHER_GAP_FAIL_S:
      return [
        finding(cid, "n/a", f"window {span:.0f}s, no watcher line expected yet")
      ]
    return [finding(cid, "fail", f"no rabbitmq-watcher line in {span:.0f}s")]
  errors = [r for r in rows if "WATCHER-ERROR" in r.sig_ids]
  if errors:
    return [
      finding(
        cid,
        "fail",
        f"broker memory ERROR band x{len(errors)} (max threshold_gib"
        f" {max(r.tokens.get('threshold_gib', '?') for r in errors)})",
        evidence=errors,
      )
    ]
  gaps = [ts(b) - ts(a) for a, b in itertools.pairwise(rows)]
  gaps.append(ctx.end - ts(rows[-1]))
  ctx.margin(cid, "WATCHER_GAP_FAIL_S", max(gaps), C.WATCHER_GAP_FAIL_S)
  if max(gaps) > C.WATCHER_GAP_FAIL_S:
    return [
      finding(cid, "fail", f"watcher gap {max(gaps):.0f}s", evidence=rows[-2:])
    ]
  failed = [r for r in rows if "WATCHER-FETCH-FAILED" in r.sig_ids]
  if failed:
    return [
      finding(
        cid, "warn", f"watcher fetch_failed x{len(failed)}", evidence=failed
      )
    ]
  return [finding(cid, "info", f"{len(rows)} watcher lines, no ERROR band")]


def check_broker_disk_limit(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-BROKER-DISK-LIMIT``: the broker blocks on a site-sized limit.

  Source: disk tokens of the newest rabbitmq-watcher line that has them.

  Args:
    ctx (ListendContext): Tier inputs (rabbitmq-watcher lines).

  Returns:
    list[Finding]: Fail while the disk alarm blocks publishers, or when the
    limit is RabbitMQ's built-in default after T0 (warn at T0: the first
    poll can precede the rebuild step); skipped without the tokens.

  Examples:
    >>> check_broker_disk_limit(ListendContext("t0", [], None, 0.0, 5.0))[
    ...   0
    ... ].severity
    'skipped'
  """
  cid = "LISTEND-BROKER-DISK-LIMIT"
  rows = [r for r in ctx.watcher if "disk_free_limit_bytes" in r.tokens]
  if not rows:
    return [finding(cid, "skipped", "no watcher line with disk tokens")]
  last = rows[-1]
  free = last.tokens.get("disk_free_bytes", "?")
  limit = int(last.tokens["disk_free_limit_bytes"])
  if last.tokens.get("disk_alarm") == "1":
    severity, text = "fail", "broker disk alarm blocks every publisher"
  elif limit <= C.BROKER_DEFAULT_DISK_LIMIT_BYTES:
    severity = "warn" if ctx.tier == "t0" else "fail"
    text = "broker still has the built-in disk_free_limit"
  else:
    severity, text = "info", "broker disk_free_limit set"
  return [
    finding(
      cid,
      severity,
      f"{text} (limit {limit}, free {free} bytes)",
      evidence=[] if severity == "info" else [last],
    )
  ]


def _error_class(r: Record) -> str:
  """Fold an error line into its class (digits as ``N``, 80 characters).

  Args:
    r (Record): Parsed record.

  Returns:
    str: The class text.

  Examples:
    >>> from smoke_core.logparse import parse_line
    >>> _error_class(
    ...   parse_line("2026-12-04T00:00:00Z [listend:main] ERROR x 12", ())
    ... )
    'ERROR x N'
  """
  return CLASS_DIGITS_RE.sub("N", r.message)[:80]


def check_component_errors(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-COMPONENT-ERROR``: no other ERROR or WARN line class.

  Lines other checks grade are left out; prefix-less lines that name
  listend (stdlib ``logging``) are included.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: One fail per ERROR class and one warn per WARN class,
    or a pass.

  Examples:
    >>> check_component_errors(ListendContext("t0", [], None, 0.0, 1.0))[0].tags
    ['pass']
  """
  cid = C.ERR
  by_class: dict[tuple[str, str], list[Record]] = {}
  for r in ctx.records:
    level = r.level if r.level in ("error", "warn") else r.kind
    if level not in ("error", "warn") or HANDLED.intersection(r.sig_ids):
      continue
    by_class.setdefault((level, _error_class(r)), []).append(r)
  if not by_class:
    return [finding(cid, "info", "no unhandled ERROR/WARN line")]
  return [
    finding(
      cid,
      "fail" if level == "error" else "warn",
      f"{level.upper()} x{len(rows)} [{rows[0].role or '-'}]: {text}",
      actual={"lines": len(rows)},
      evidence=rows,
    )
    for (level, text), rows in sorted(by_class.items())
  ]


def check_log_volume(ctx: ListendContext) -> list[Finding]:
  """``LISTEND-LOG-VOLUME``: listend stays quiet in steady state.

  Lines within ``LOG_BOOT_GRACE_S`` of a process start (``python_abi``
  line) are left out.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    list[Finding]: Fail above ``LOG_LINES_FAIL_PER_H`` steady lines per
    hour; n/a with less than one steady hour.

  Examples:
    >>> check_log_volume(ListendContext("t0", [], None, 0.0, 60.0))[0].severity
    'n/a'
  """
  cid = "LISTEND-LOG-VOLUME"
  starts = [ts(r) for r in ctx.with_sig("PYTHON-ABI")]
  grace = [(s, min(s + C.LOG_BOOT_GRACE_S, ctx.end)) for s in starts]
  boot_s = sum(max(0.0, b - max(a, ctx.window_start)) for a, b in grace)
  steady_s = ctx.end - ctx.window_start - boot_s
  if steady_s < 3600.0:
    return [finding(cid, "n/a", f"{steady_s:.0f}s of steady window, need 1 h")]
  steady = [
    r for r in ctx.records if not any(a <= ts(r) <= b for a, b in grace)
  ]
  rate = len(steady) / (steady_s / 3600.0)
  ctx.margin(cid, "LOG_LINES_FAIL_PER_H", rate, C.LOG_LINES_FAIL_PER_H)
  if rate > C.LOG_LINES_FAIL_PER_H:
    top = Counter(_error_class(r)[:60] for r in steady).most_common(3)
    return [
      finding(
        cid,
        "fail",
        f"{rate:.0f} listend lines per steady hour >"
        f" {C.LOG_LINES_FAIL_PER_H:g}; top: {top}",
        expected=f"<= {C.LOG_LINES_FAIL_PER_H:g}/h",
        actual={"per_hour": round(rate), "lines": len(steady)},
        evidence=steady[:8],
      )
    ]
  return [finding(cid, "info", f"{rate:.0f} listend lines per steady hour")]


CHECKS: tuple[CheckSpec, ...] = tuple(
  replace(spec, doc_anchor=f"{LD}#section-51-deploy-smoke-checks")
  for spec in (
    CheckSpec("LISTEND-LOG-WINDOW-SHORT", TIERS, check_log_window),
    CheckSpec("LISTEND-RESTARTED-BETWEEN-TIERS", T12, check_restarted),
    CheckSpec("LISTEND-BOOT-READY", T0, check_boot_ready),
    CheckSpec("LISTEND-ONE-INSTANCE", TIERS, check_one_instance),
    CheckSpec("LISTEND-PREVIOUS-EXIT", T0, check_previous_exit),
    CheckSpec("LISTEND-LAST-EXIT-RECORD", TIERS, check_last_exit_record),
    CheckSpec("LISTEND-T0-ROLES", T0, check_roles),
    CheckSpec("LISTEND-CONFIG", T0, check_config),
    CheckSpec("LISTEND-T0-PSYCOPG-IMPL", T0, check_psycopg_impl),
    CheckSpec("LISTEND-ARCHIVE-POOL", TIERS, check_archive_pool),
    CheckSpec("LISTEND-DB-POOL", T0, check_db_pool),
    CheckSpec("LISTEND-QUEUE-DECLARE", TIERS, check_queue_declare),
    CheckSpec("LISTEND-CONSUMING", TIERS, check_consuming),
    CheckSpec("LISTEND-BROKER-BOOT", T0, check_broker_boot),
    CheckSpec("LISTEND-BROKER-CONSUMERS", TIERS, check_broker_consumers),
    CheckSpec("LISTEND-BROKER-UNCONSUMED", TIERS, check_broker_unconsumed),
    CheckSpec("LISTEND-CONSUME-PROGRESS", TIERS, check_consume_progress),
    CheckSpec("LISTEND-CONSUME-STALL", TIERS, check_consume_stall),
    CheckSpec("LISTEND-BROKER-BACKLOG", TIERS, check_broker_backlog),
    CheckSpec("LISTEND-ARCHIVE-STALL", TIERS, check_archive_stall),
    CheckSpec("LISTEND-ARCHIVE-PROGRESS", TIERS, check_archive_progress),
    CheckSpec("LISTEND-DUP-RATIO", TIERS, check_dup_ratio),
    CheckSpec("LISTEND-ACK", TIERS, check_ack),
    CheckSpec("LISTEND-UNACKED-PINNED", TIERS, check_unacked_pinned),
    CheckSpec("LISTEND-NACK", TIERS, check_nack),
    CheckSpec("LISTEND-ARCHIVE-HOLD", TIERS, check_archive_hold),
    CheckSpec("LISTEND-SPACE-PAUSE", TIERS, check_space_pause),
    CheckSpec("LISTEND-SPOOL-DEADLINE", TIERS, check_spool_deadline),
    CheckSpec("LISTEND-ARCHIVE-REPEAT-HEADER", TIERS, check_repeat_headers),
    CheckSpec("LISTEND-BROKER-POLICY", TIERS, check_broker_policy),
    CheckSpec("LISTEND-ROTATION", T12, check_rotation),
    CheckSpec("LISTEND-ROTATION-SEGMENTS", T2, check_rotation_segments),
    CheckSpec("LISTEND-VALKEY", TIERS, check_valkey),
    CheckSpec("LISTEND-VALKEY-FACTS", TIERS, check_valkey_facts),
    CheckSpec("LISTEND-LIVE-DB-SUBMIT", TIERS, check_live_db_submit),
    CheckSpec("LISTEND-LIVE-DB-WRITE", TIERS, check_live_db_write),
    CheckSpec("LISTEND-LIVE-DB-BACKPRESSURE", T12, check_live_db_backpressure),
    CheckSpec("LISTEND-LIVE-DB-COMPLETE", T12, check_live_db_complete),
    CheckSpec("LISTEND-LIVE-DB-CODON", TIERS, check_live_db_codon),
    CheckSpec("LISTEND-SENTINEL-SUMMARY", TIERS, check_sentinel_summary),
    CheckSpec("LISTEND-CENSUS-ALIVE", TIERS, check_census_alive),
    CheckSpec("LISTEND-CENSUS-TOTALS", TIERS, check_census_totals),
    CheckSpec("LISTEND-QUEUE-PROBE", TIERS, check_queue_probe),
    CheckSpec("LISTEND-RECONNECT-RISING", TIERS, check_reconnect_rising),
    CheckSpec("LISTEND-AMQP-ERRORS", TIERS, check_amqp_errors),
    CheckSpec("LISTEND-REBIND", TIERS, check_rebind),
    CheckSpec("LISTEND-WATCHER", TIERS, check_watcher),
    CheckSpec("LISTEND-BROKER-DISK-LIMIT", TIERS, check_broker_disk_limit),
    CheckSpec(C.ERR, TIERS, check_component_errors),
    CheckSpec("LISTEND-LOG-VOLUME", TIERS, check_log_volume),
  )
)
CHECK_IDS: tuple[str, ...] = tuple(s.id for s in CHECKS)
CENSUS_DEPENDENT: frozenset[str] = frozenset(
  {
    "LISTEND-BOOT-READY",
    "LISTEND-PREVIOUS-EXIT",
    "LISTEND-LAST-EXIT-RECORD",
    "LISTEND-T0-ROLES",
    "LISTEND-CONSUMING",
    "LISTEND-CONSUME-STALL",
    "LISTEND-ARCHIVE-STALL",
    "LISTEND-ARCHIVE-PROGRESS",
    "LISTEND-ACK",
    "LISTEND-NACK",
    "LISTEND-ARCHIVE-HOLD",
    "LISTEND-SPACE-PAUSE",
    "LISTEND-SPOOL-DEADLINE",
    "LISTEND-BROKER-POLICY",
    "LISTEND-VALKEY",
    "LISTEND-CENSUS-ALIVE",
    "LISTEND-CENSUS-TOTALS",
    "LISTEND-RECONNECT-RISING",
  }
)


def too_early(ctx: ListendContext) -> dict[str, str]:
  """Return every component as too early when T0 ran before the census.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    dict[str, str]: Component name to reason, or empty.

  Examples:
    >>> len(too_early(ListendContext("t0", [], None, 0.0, 5.0))) == len(
    ...   C.REGISTRY
    ... )
    True
  """
  reason = ctx.early
  return {c.name: reason for c in C.REGISTRY} if reason else {}


def summary_extra(ctx: ListendContext) -> dict[str, Any]:
  """Return the listend fields of ``summary.json`` the next tier reads.

  Args:
    ctx (ListendContext): Tier inputs.

  Returns:
    dict[str, Any]: ``rabbitmq``: ingest queue ``ready`` and whether
    unacked sat at the QoS cap (``pinned``).

  Examples:
    >>> summary_extra(ListendContext("t0", [], None, 0.0, 1.0))
    {'rabbitmq': {'ready': None, 'pinned': False}}
  """
  q, n, pre = ctx.ingest_queue, ctx.consumers, ctx.prefetch
  pinned = bool(q and n and pre and q["messages_unacknowledged"] >= n * pre)
  return {"rabbitmq": {"ready": ctx.ready, "pinned": pinned}}

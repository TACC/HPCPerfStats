"""Read-only sync_timedb state invariants over the collector's facts.

Every check is a pure function of the facts document (``collect_facts.py``,
shape in ``facts_schema.json``) plus an optional ``InvariantContext`` the
analyzer fills from the previous tier's facts and the parsed log. Each
returns at least one ``site_smoke.finding.Finding`` with id
``SYNC-INVARIANT-<NAME>``, layer ``data`` and why_live ``real-data``: a
pass is severity ``info`` tagged ``pass``; missing input is ``skipped``
(a facts section was skipped) or ``n/a`` (nothing to judge, such as no
previous tier), always with the reason in ``message``.

Attributes:
  ID_PREFIX (str): Prefix of every invariant id.
  PASS_TAG (str): Tag that marks a passing ``info`` finding.
  JOB_STORE_STALE_S (float): Job store snapshot age that fails while the
    census queues change (twice the snapshot interval).
  DECOMP_TMP_STALE_S (float): Age of a ``*.tar.decomp.tmp`` with no zstd
    restore writing it that counts as stale.
  PRE_RESTORE_STALE_S (float): Age of a ``*.tar.pre-restore.*`` copy of an
    age-eligible day that counts as stale.
  PERSISTENCE_RESET_SLACK_S (float): Seconds the contract write may precede
    the main process start time (tick rounding).
  SAMPLE_MAX (int): Items named in a finding's ``actual``.
  INVARIANTS (tuple[tuple[str, Callable], ...]): ``(NAME, check)`` in
    report order; ``check(facts, ctx) -> list[Finding]``.
  INVARIANT_IDS (tuple[str, ...]): Every ``SYNC-INVARIANT-*`` id.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from site_smoke.finding import Finding

from sync_smoke import components as C

ID_PREFIX = "SYNC-INVARIANT-"
PASS_TAG = "pass"
JOB_STORE_STALE_S = 120.0
DECOMP_TMP_STALE_S = 600.0
PRE_RESTORE_STALE_S = 86400.0
PERSISTENCE_RESET_SLACK_S = 1.0
SAMPLE_MAX = 10


@dataclass(frozen=True)
class InvariantContext:
  """Inputs beyond the current facts that some invariants need.

  Attributes:
    prev_facts (dict | None): The previous tier's facts document (None at
      T0 or after a rebaseline).
    busy_kinds (frozenset[str] | None): Job kinds in the newest census
      ``busy=`` token (empty when the census showed none), or None when
      the log had no census line.
    queues_changing (bool | None): Whether census queue counts changed after
      the job store snapshot was written (over the whole tier window when
      the facts have no snapshot mtime), or None when unknown.
  """

  prev_facts: dict | None = None
  busy_kinds: frozenset[str] | None = None
  queues_changing: bool | None = None


def _finding(
  name: str,
  severity: str,
  message: str,
  *,
  expected: Any = None,
  actual: Any = None,
) -> Finding:
  """Build one invariant finding (``info`` severity means a pass).

  Args:
    name (str): UPPER-KEBAB invariant name without the prefix.
    severity (str): ``fail``, ``warn``, ``info`` (pass), ``skipped`` or
      ``n/a``.
    message (str): Human summary.
    expected (Any): Expected state.
    actual (Any): Observed state.

  Returns:
    Finding: Validated finding; a pass carries ``PASS_TAG``.

  Examples:
    >>> _finding("X", "info", "ok").tags
    ['pass']
  """
  f = Finding(
    f"{ID_PREFIX}{name}",
    severity,
    "data",
    "real-data",
    message=message,
    expected=expected,
    actual=actual,
    tags=[PASS_TAG] if severity == "info" else [],
  )
  f.validate()
  return f


def _section(facts: dict, key: str) -> tuple[dict | None, str | None]:
  """Return a facts section, or the reason it cannot be used.

  Args:
    facts (dict): Facts document.
    key (str): Section name.

  Returns:
    tuple[dict | None, str | None]: ``(section, None)`` or
    ``(None, reason)``.

  Examples:
    >>> _section({"x": {"skipped": "absent"}}, "x")
    (None, 'facts x skipped: absent')
  """
  sec = facts.get(key)
  if not isinstance(sec, dict):
    return None, f"facts {key} missing"
  if "skipped" in sec:
    return None, f"facts {key} skipped: {sec['skipped']}"
  return sec, None


def _day_age_eligible(day: str, now: float, min_age_h: float) -> bool:
  """Return True when a day ended at least ``min_age_h`` hours ago (UTC).

  Args:
    day (str): ``YYYY-MM-DD``.
    now (float): Unix seconds.
    min_age_h (float): Day-close minimum age in hours.

  Returns:
    bool: True when age-eligible; False for an unparsable day.

  Examples:
    >>> _day_age_eligible("2026-01-01", 1767398400.0, 24.0)
    True
  """
  try:
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)
  except ValueError:
    return False
  end = start + timedelta(days=1)
  return now - end.timestamp() >= min_age_h * 3600.0


def _min_age_h(facts: dict) -> float:
  """Return ``config.min_age_h`` or ``C.SYNC_DAY_CLOSE_MIN_AGE_H``.

  Args:
    facts (dict): Facts document.

  Returns:
    float: Minimum day-close age in hours.

  Examples:
    >>> _min_age_h({"config": {"min_age_h": 2}})
    2.0
  """
  value = (facts.get("config") or {}).get("min_age_h")
  if isinstance(value, int | float):
    return float(value)
  return C.SYNC_DAY_CLOSE_MIN_AGE_H


def check_manifest_done_raw(
  facts: dict, ctx: InvariantContext
) -> list[Finding]:
  """Fail when a phase=done manifest still has raw on disk or undeleted.

  A verified entry not marked deleted fails only while its raw may still
  exist: the day has raw on disk, or entries past the collector's stat
  budget (``raw_unchecked``; absent in older facts counts as unchecked).
  Verified entries whose raw is proven gone are stale bookkeeping and
  reported as info (``stale_entries``).

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Unused; every check takes it.

  Returns:
    list[Finding]: One ``MANIFEST-DONE-RAW`` finding.

  Examples:
    >>> check_manifest_done_raw({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "MANIFEST-DONE-RAW"
  sec, why = _section(facts, "manifests")
  if sec is None:
    return [_finding(name, "skipped", why)]
  flagged = sec.get("done_raw_on_disk") or []
  rows = [
    r
    for r in flagged
    if r.get("raw_on_disk")
    or (r.get("verified_pending") and r.get("raw_unchecked", 1))
  ]
  stale = sum(r.get("verified_pending") or 0 for r in flagged if r not in rows)
  note = f"; {stale} stale verified entries with raw gone" if stale else ""
  if rows:
    days = [r["day"] for r in rows][:SAMPLE_MAX]
    return [
      _finding(
        name,
        "fail",
        f"{len(rows)} phase=done day(s) still have raw on disk or verified "
        f"entries not proven gone: {', '.join(days)}{note}",
        expected="phase=done days hold no raw on disk",
        actual=rows[:SAMPLE_MAX],
      )
    ]
  checked = int(sec.get("done_checked") or 0)
  unchecked = int(sec.get("done_unchecked") or 0)
  if not checked:
    reason = "no phase=done manifest" if not unchecked else "budget exhausted"
    return [_finding(name, "n/a", f"nothing checked: {reason}")]
  extra = f"; {unchecked} older day(s) past the budget" if unchecked else ""
  return [
    _finding(
      name,
      "info",
      f"{checked} phase=done day(s) clean{extra}{note}",
      actual={"stale_entries": stale} if stale else None,
    )
  ]


def check_verified_raw_stuck(
  facts: dict, ctx: InvariantContext
) -> list[Finding]:
  """Fail when an age-eligible day's verified raw is not being deleted.

  A day whose raw removal manifest lists verified entries not yet deleted
  should delete them on its next day_close pass. The same or a larger
  count of that raw still on disk at the previous tier means the day is
  stuck (hpcperfstats02 2026-10-19: 1507 verified raw files kept while
  the day lost every seal slot). Fails when the oldest such day is stuck,
  since seal slots go to the oldest waiting day first; warns when only
  newer days are, as they can wait behind it. Raw on disk is
  ``verified_on_disk``, or ``verified_pending`` when the collector's stat
  budget ran out; entries whose raw is already gone are stale bookkeeping
  and reported as info (``stale_entries``).

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Supplies ``prev_facts``.

  Returns:
    list[Finding]: One ``VERIFIED-RAW-STUCK`` finding.

  Examples:
    >>> check_verified_raw_stuck({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "VERIFIED-RAW-STUCK"
  sec, why = _section(facts, "manifests")
  if sec is None:
    return [_finding(name, "skipped", why)]
  now = float(facts.get("collected_at") or 0.0)
  min_age = _min_age_h(facts)
  rows = [
    r
    for r in sec.get("not_done") or []
    if r.get("verified_pending") and _day_age_eligible(r["day"], now, min_age)
  ]
  pending = {r["day"]: _on_disk(r) for r in rows if _on_disk(r)}
  stale = sum(
    r["verified_pending"] - r["verified_on_disk"]
    for r in rows
    if r.get("verified_on_disk") is not None
  )
  note = f"; {stale} stale verified entries with raw gone" if stale else ""
  stale_actual = {"stale_entries": stale} if stale else None
  if not pending:
    return [
      _finding(
        name,
        "info",
        f"no age-eligible day holds verified raw on disk{note}",
        actual=stale_actual,
      )
    ]
  if ctx.prev_facts is None:
    return [
      _finding(
        name,
        "n/a",
        f"{len(pending)} day(s) hold verified raw; no previous tier{note}",
      )
    ]
  prev, why = _section(ctx.prev_facts, "manifests")
  if prev is None:
    return [_finding(name, "skipped", f"previous tier {why}")]
  before = {r["day"]: _on_disk(r) for r in prev.get("not_done") or []}
  stuck = {
    d: n
    for d, n in pending.items()
    if isinstance(before.get(d), int) and n >= before[d]
  }
  if stuck:
    days = sorted(stuck)[:SAMPLE_MAX]
    return [
      _finding(
        name,
        "fail" if min(pending) in stuck else "warn",
        f"{len(stuck)} age-eligible day(s) kept their verified raw since "
        f"the previous tier: {', '.join(f'{d} ({stuck[d]})' for d in days)}"
        f"{note}",
        expected="verified raw deleted by the next day_close pass",
        actual={d: {"now": stuck[d], "before": before[d]} for d in days},
      )
    ]
  return [
    _finding(
      name,
      "info",
      f"{len(pending)} day(s) with verified raw, all shrinking{note}",
      actual=stale_actual,
    )
  ]


def _on_disk(row: dict) -> int | None:
  """Return a not_done row's verified raw still on disk.

  Falls back to the manifest count when the collector's stat budget ran
  out (``verified_on_disk`` is None).

  Args:
    row (dict): One ``manifests.not_done`` row.

  Returns:
    int | None: Verified raw on disk, else ``verified_pending``.

  Examples:
    >>> _on_disk({"verified_pending": 3, "verified_on_disk": 1})
    1
    >>> _on_disk({"verified_pending": 3, "verified_on_disk": None})
    3
  """
  n = row.get("verified_on_disk")
  return row.get("verified_pending") if n is None else n


def check_tar_zst_dual(facts: dict, ctx: InvariantContext) -> list[Finding]:
  """Warn when an age-eligible done day keeps ``.tar`` and ``.tar.zst``.

  ``tar_drop`` removes the ``.tar`` once the manifest is done, unless
  ``archive_keep_uncompressed_tar`` keeps every tar. The startup scan
  re-enqueues day_close for such days and they can wait behind a seal
  slot, so a day warns only when it was dual in the previous tier too;
  without a previous tier the finding is ``n/a``.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): ``prev_facts`` holds the previous tier's
      ``daily_archive.dual_days``.

  Returns:
    list[Finding]: One ``TAR-ZST-DUAL`` finding.

  Examples:
    >>> check_tar_zst_dual({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "TAR-ZST-DUAL"
  daily, why = _section(facts, "daily_archive")
  if daily is None:
    return [_finding(name, "skipped", why)]
  if (facts.get("config") or {}).get("keep_uncompressed_tar"):
    return [
      _finding(name, "n/a", "archive_keep_uncompressed_tar keeps every tar")
    ]
  manifests, why = _section(facts, "manifests")
  if manifests is None:
    return [_finding(name, "skipped", why)]
  if not manifests.get("present"):
    return [_finding(name, "n/a", "no day raw removal manifests")]
  done = set(manifests.get("done_days") or [])
  now = float(facts.get("collected_at") or 0.0)
  min_age = _min_age_h(facts)
  stuck = [
    d
    for d in daily.get("dual_days") or []
    if d in done and _day_age_eligible(d, now, min_age)
  ]
  if stuck and ctx.prev_facts is None:
    return [
      _finding(name, "n/a", f"{len(stuck)} dual day(s); no previous tier")
    ]
  if stuck:
    prev, why = _section(ctx.prev_facts, "daily_archive")
    if prev is None:
      return [_finding(name, "skipped", f"previous tier {why}")]
    before = set(prev.get("dual_days") or [])
    stuck = [d for d in stuck if d in before]
  if stuck:
    return [
      _finding(
        name,
        "warn",
        f"{len(stuck)} age-eligible day(s) with manifest done kept both "
        f".tar and .tar.zst since the previous tier: "
        f"{', '.join(stuck[:SAMPLE_MAX])}",
        expected="tar_drop removed the .tar by the next tier",
        actual=stuck[:SAMPLE_MAX],
      )
    ]
  return [
    _finding(
      name, "info", f"{daily.get('dual_tar_zst', 0)} dual day(s), none stuck"
    )
  ]


def _surviving(
  facts: dict, ctx: InvariantContext, key: str, name: str, what: str
) -> list[Finding]:
  """Warn when ``daily_archive[key]`` files are unchanged since last tier.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Supplies ``prev_facts``.
    key (str): ``append_journals`` or ``salvage``.
    name (str): Invariant name.
    what (str): Human label for the files.

  Returns:
    list[Finding]: One finding.

  Examples:
    >>> _surviving({}, InvariantContext(), "salvage", "X", "x")[0].severity
    'skipped'
  """
  daily, why = _section(facts, "daily_archive")
  if daily is None:
    return [_finding(name, "skipped", why)]
  now_rows = daily.get(key) or []
  if not now_rows:
    return [_finding(name, "info", f"no {what}")]
  if ctx.prev_facts is None:
    return [_finding(name, "n/a", f"{len(now_rows)} {what}; no previous tier")]
  prev, why = _section(ctx.prev_facts, "daily_archive")
  if prev is None:
    return [_finding(name, "skipped", f"previous tier {why}")]
  before = {(r["name"], r["mtime"]) for r in prev.get(key) or []}
  kept = [r["name"] for r in now_rows if (r["name"], r["mtime"]) in before]
  if kept:
    return [
      _finding(
        name,
        "warn",
        f"{len(kept)} {what} unchanged since the previous tier: "
        f"{', '.join(kept[:SAMPLE_MAX])}",
        expected=f"{what} consumed within a tier window",
        actual=kept[:SAMPLE_MAX],
      )
    ]
  return [_finding(name, "info", f"{len(now_rows)} {what}, all new this tier")]


def check_append_journal_stale(
  facts: dict, ctx: InvariantContext
) -> list[Finding]:
  """Warn when a ``<day>.tar.append_journal`` survives a tier window.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Supplies ``prev_facts``.

  Returns:
    list[Finding]: One ``APPEND-JOURNAL-STALE`` finding.

  Examples:
    >>> check_append_journal_stale({}, InvariantContext())[0].severity
    'skipped'
  """
  return _surviving(
    facts, ctx, "append_journals", "APPEND-JOURNAL-STALE", "append journal(s)"
  )


def check_salvage_stale(facts: dict, ctx: InvariantContext) -> list[Finding]:
  """Grade ``.sync_timedb_tar_salvage/`` leftovers by their manifest status.

  ``restore_failed`` warns (the backup is the operator's copy to restore)
  unless the collector found the pair ``covered`` by the sealed copy (the
  idle pass removes it), which is info;
  a leftover of a day whose day-removal manifest is ``done`` warns as a
  leak (post-seal parity should have removed it, orphan tails included);
  anything else is an in-progress salvage waiting for its day's parity.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Unused; the grading needs no previous tier.

  Returns:
    list[Finding]: One ``SALVAGE-STALE`` finding.

  Examples:
    >>> check_salvage_stale({}, InvariantContext())[0].severity
    'skipped'
  """
  del ctx
  name = "SALVAGE-STALE"
  daily, why = _section(facts, "daily_archive")
  if daily is None:
    return [_finding(name, "skipped", why)]
  rows = daily.get("salvage") or []
  if not rows:
    return [_finding(name, "info", "no tar salvage files")]
  manifests, _why = _section(facts, "manifests")
  done = set((manifests or {}).get("done_days") or [])
  covered = {
    r["name"].rsplit(".", 1)[0]
    for r in rows
    if r["status"] == "restore_failed" and r.get("covered") is True
  }
  failed = sorted(
    r["name"]
    for r in rows
    if r["status"] == "restore_failed"
    and r["name"].rsplit(".", 1)[0] not in covered
  )
  leaked = sorted(
    r["name"]
    for r in rows
    if r["day"] in done and r["status"] != "restore_failed"
  )
  if failed:
    return [
      _finding(
        name,
        "warn",
        f"{len(failed)} tar salvage file(s) with status restore_failed: "
        f"{', '.join(failed[:SAMPLE_MAX])}; operator: write the .tail back "
        "at the manifest backup_start of the day's tar (the tar is not "
        "byte-identical to before the salvage), then remove the pair",
        expected="no restore_failed salvage",
        actual=failed[:SAMPLE_MAX],
      )
    ]
  if leaked:
    return [
      _finding(
        name,
        "warn",
        f"{len(leaked)} tar salvage file(s) leak on day(s) whose manifest "
        f"is done: {', '.join(leaked[:SAMPLE_MAX])}",
        expected="post-seal parity removed the day's salvage backups",
        actual=leaked[:SAMPLE_MAX],
      )
    ]
  note = (
    f"; {len(covered)} restore_failed pair(s) covered by the sealed copy,"
    " removed by the next idle pass"
    if covered
    else ""
  )
  return [
    _finding(
      name,
      "info",
      f"{sum(r['name'].rsplit('.', 1)[0] not in covered for r in rows)}"
      f" tar salvage file(s) in progress (day not yet verified){note}",
    )
  ]


def check_pending_not_busy(facts: dict, ctx: InvariantContext) -> list[Finding]:
  """Warn when the job store holds queued work but the census shows no busy kind.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Supplies ``busy_kinds``.

  Returns:
    list[Finding]: One ``PENDING-NOT-BUSY`` finding.

  Examples:
    >>> check_pending_not_busy({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "PENDING-NOT-BUSY"
  store, why = _section(facts, "job_store")
  if store is None:
    return [_finding(name, "skipped", why)]
  if not store.get("present"):
    return [_finding(name, "n/a", "no job store snapshot")]
  # A queued discover waits for its timer-driven claim, not for a busy
  # kind; SYNC-STALL-DISCOVER grades a stuck one.
  pending = {
    k: int(v)
    for k, v in (store.get("pending") or {}).items()
    if v and k != "discover"
  }
  if store.get("ingest_queued"):
    pending["ingest"] = int(store["ingest_queued"])
  if not pending:
    return [_finding(name, "info", "no queued work in the job store")]
  if ctx.busy_kinds is None:
    return [_finding(name, "skipped", "no census busy= in the log window")]
  if ctx.busy_kinds:
    busy = ",".join(sorted(ctx.busy_kinds))
    return [_finding(name, "info", f"queued work with busy={busy}")]
  return [
    _finding(
      name,
      "warn",
      "job store holds queued work but the census shows no busy kind: "
      + ", ".join(f"{k}={v}" for k, v in sorted(pending.items())),
      expected="a kind with queued work is in flight",
      actual=pending,
    )
  ]


def check_dead_letter_terminal(
  facts: dict, ctx: InvariantContext
) -> list[Finding]:
  """Fail when the queue dead-letter sidecar holds terminal entries.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Unused; every check takes it.

  Returns:
    list[Finding]: One ``DEAD-LETTER-TERMINAL`` finding.

  Examples:
    >>> check_dead_letter_terminal({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "DEAD-LETTER-TERMINAL"
  sec, why = _section(facts, "dead_letters")
  if sec is None:
    return [_finding(name, "skipped", why)]
  terminal = int(sec.get("terminal") or 0)
  if terminal:
    items = sec.get("terminal_entries") or []
    named = [f"{e['kind']}:{e['identity']}" for e in items[:SAMPLE_MAX]]
    return [
      _finding(
        name,
        "fail",
        f"{terminal} terminal dead letter(s) need operator action: "
        + ", ".join(named),
        expected="no terminal dead letters",
        actual=items[:SAMPLE_MAX],
      )
    ]
  return [
    _finding(name, "info", f"{int(sec.get('live') or 0)} live, 0 terminal")
  ]


def check_members_shard_flagged(
  facts: dict, ctx: InvariantContext
) -> list[Finding]:
  """Warn when a members shard is populate-degraded or has a day skip.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Unused; every check takes it.

  Returns:
    list[Finding]: One ``MEMBERS-SHARD-FLAGGED`` finding.

  Examples:
    >>> check_members_shard_flagged({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "MEMBERS-SHARD-FLAGGED"
  sec, why = _section(facts, "members_shards")
  if sec is None:
    return [_finding(name, "skipped", why)]
  flagged = sec.get("flagged") or []
  if flagged:
    labels = []
    for r in flagged[:SAMPLE_MAX]:
      flags = ["degraded"] if r["degraded"] else []
      if r["day_skip_kind"]:
        flags.append(f"day_skip={r['day_skip_kind']}")
      labels.append(f"{r['day']}:{'+'.join(flags)}")
    return [
      _finding(
        name,
        "warn",
        f"{len(flagged)} members shard(s) flagged: {', '.join(labels)}",
        expected="no degraded or day_skip shards",
        actual=flagged[:SAMPLE_MAX],
      )
    ]
  return [
    _finding(
      name, "info", f"{int(sec.get('count') or 0)} shard(s), none flagged"
    )
  ]


def check_job_store_stale(facts: dict, ctx: InvariantContext) -> list[Finding]:
  """Fail when the snapshot is older than ``JOB_STORE_STALE_S`` while queues change.

  The persist writer writes only when the queues changed, so an old
  snapshot with unchanged queues is healthy.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Supplies ``queues_changing``.

  Returns:
    list[Finding]: One ``JOB-STORE-STALE`` finding.

  Examples:
    >>> check_job_store_stale({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "JOB-STORE-STALE"
  store, why = _section(facts, "job_store")
  if store is None:
    return [_finding(name, "skipped", why)]
  if not store.get("present"):
    return [_finding(name, "n/a", "no job store snapshot")]
  age = float(store.get("age_s") or 0.0)
  if age <= JOB_STORE_STALE_S:
    return [_finding(name, "info", f"snapshot age {age:.0f}s")]
  if ctx.queues_changing is None:
    return [
      _finding(
        name, "skipped", f"snapshot age {age:.0f}s; census queue change unknown"
      )
    ]
  if not ctx.queues_changing:
    return [
      _finding(name, "info", f"snapshot age {age:.0f}s with queues unchanged")
    ]
  return [
    _finding(
      name,
      "fail",
      f"job store snapshot is {age:.0f}s old while census queues change "
      "(job-store-persist not writing)",
      expected=f"age <= {JOB_STORE_STALE_S:.0f}s",
      actual=age,
    )
  ]


def check_decomp_tmp_stale(facts: dict, ctx: InvariantContext) -> list[Finding]:
  """Warn on a ``*.tar.decomp.tmp`` no zstd restore is writing.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Unused; every check takes it.

  Returns:
    list[Finding]: One ``DECOMP-TMP-STALE`` finding.

  Examples:
    >>> check_decomp_tmp_stale({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "DECOMP-TMP-STALE"
  daily, why = _section(facts, "daily_archive")
  if daily is None:
    return [_finding(name, "skipped", why)]
  rows = daily.get("decomp_tmp") or []
  if not rows:
    return [_finding(name, "info", "no .tar.decomp.tmp files")]
  zstd, why = _section(facts, "zstd_restores")
  if zstd is None:
    return [_finding(name, "skipped", why)]
  writing = {
    str(p.get("output") or "").rsplit("/", 1)[-1]
    for p in zstd.get("processes") or []
    if p.get("restore")
  }
  now = float(facts.get("collected_at") or 0.0)
  stale = [
    r["name"]
    for r in rows
    if r["name"] not in writing and now - r["mtime"] > DECOMP_TMP_STALE_S
  ]
  if stale:
    return [
      _finding(
        name,
        "warn",
        f"{len(stale)} .tar.decomp.tmp file(s) with no restore writing them: "
        f"{', '.join(stale[:SAMPLE_MAX])}",
        expected="restore temps exist only while a zstd -d -o runs",
        actual=stale[:SAMPLE_MAX],
      )
    ]
  return [
    _finding(name, "info", f"{len(rows)} .tar.decomp.tmp file(s), all live")
  ]


def check_pre_restore_stale(
  facts: dict, ctx: InvariantContext
) -> list[Finding]:
  """Warn on an old ``*.tar.pre-restore.*`` copy of an age-eligible day.

  Day close removes these copies once post-seal parity passes.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Unused; every check takes it.

  Returns:
    list[Finding]: One ``PRE-RESTORE-STALE`` finding.

  Examples:
    >>> check_pre_restore_stale({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "PRE-RESTORE-STALE"
  daily, why = _section(facts, "daily_archive")
  if daily is None:
    return [_finding(name, "skipped", why)]
  rows = daily.get("pre_restore") or []
  if not rows:
    return [_finding(name, "info", "no .pre-restore. copies")]
  now = float(facts.get("collected_at") or 0.0)
  min_age = _min_age_h(facts)
  stale = [
    r["name"]
    for r in rows
    if now - r["mtime"] > PRE_RESTORE_STALE_S
    and r["day"]
    and _day_age_eligible(r["day"], now, min_age)
  ]
  if stale:
    return [
      _finding(
        name,
        "warn",
        f"{len(stale)} .pre-restore. copy(ies) of age-eligible days kept: "
        f"{', '.join(stale[:SAMPLE_MAX])}",
        expected="day close removed the copy after post-seal parity",
        actual=stale[:SAMPLE_MAX],
      )
    ]
  return [
    _finding(name, "info", f"{len(rows)} .pre-restore. copy(ies), none stale")
  ]


def check_two_restores(facts: dict, ctx: InvariantContext) -> list[Finding]:
  """Fail when two ``zstd -d -o ...tar.decomp.tmp`` restores run for one day.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Unused; every check takes it.

  Returns:
    list[Finding]: One ``TWO-RESTORES`` finding.

  Examples:
    >>> check_two_restores({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "TWO-RESTORES"
  sec, why = _section(facts, "zstd_restores")
  if sec is None:
    return [_finding(name, "skipped", why)]
  by_day = sec.get("restores_by_day") or {}
  doubled = {d: n for d, n in sorted(by_day.items()) if n > 1}
  if doubled:
    return [
      _finding(
        name,
        "fail",
        "concurrent restores of one day: "
        + ", ".join(f"{d}x{n}" for d, n in doubled.items()),
        expected="at most one zstd -d -o restore per day",
        actual=doubled,
      )
    ]
  return [_finding(name, "info", f"{sum(by_day.values())} restore(s) running")]


def check_persistence_reset(
  facts: dict, ctx: InvariantContext
) -> list[Finding]:
  """Warn when the persistence contract was (re)written at this boot.

  ``ensure_persistence_contract`` writes ``written_at`` only when it
  initialises or resets the contract (wiping the job store, dead letters
  and marks), so a value after the running main's start means this boot
  reset persistence.

  Args:
    facts (dict): Facts document.
    ctx (InvariantContext): Unused; every check takes it.

  Returns:
    list[Finding]: One ``PERSISTENCE-RESET`` finding.

  Examples:
    >>> check_persistence_reset({}, InvariantContext())[0].severity
    'skipped'
  """
  name = "PERSISTENCE-RESET"
  pers, why = _section(facts, "persistence")
  if pers is None:
    return [_finding(name, "skipped", why)]
  procs, why = _section(facts, "processes")
  if procs is None:
    return [_finding(name, "skipped", why)]
  starts = [
    r["start_unix"]
    for r in procs.get("sync_timedb") or []
    if r.get("role") in ("main", "untitled")
    and not r.get("jid_run")
    and r.get("start_unix") is not None
  ]
  if not starts:
    return [_finding(name, "n/a", "no running sync_timedb main")]
  written = pers.get("written_at")
  if written is None:
    return [_finding(name, "n/a", "no persistence contract written_at")]
  boot = min(starts)
  if written >= boot - PERSISTENCE_RESET_SLACK_S:
    return [
      _finding(
        name,
        "warn",
        f"persistence contract v{pers.get('contract_version')} written "
        f"{written - boot:.0f}s after the main started: this boot reset "
        "the job store, dead letters and marks",
        expected="contract unchanged at boot",
        actual={"written_at": written, "main_start": boot},
      )
    ]
  return [
    _finding(
      name,
      "info",
      f"contract v{pers.get('contract_version')} predates this boot",
    )
  ]


INVARIANTS: tuple[
  tuple[str, Callable[[dict, InvariantContext], list[Finding]]], ...
] = (
  ("MANIFEST-DONE-RAW", check_manifest_done_raw),
  ("VERIFIED-RAW-STUCK", check_verified_raw_stuck),
  ("TAR-ZST-DUAL", check_tar_zst_dual),
  ("APPEND-JOURNAL-STALE", check_append_journal_stale),
  ("SALVAGE-STALE", check_salvage_stale),
  ("PENDING-NOT-BUSY", check_pending_not_busy),
  ("DEAD-LETTER-TERMINAL", check_dead_letter_terminal),
  ("MEMBERS-SHARD-FLAGGED", check_members_shard_flagged),
  ("JOB-STORE-STALE", check_job_store_stale),
  ("DECOMP-TMP-STALE", check_decomp_tmp_stale),
  ("PRE-RESTORE-STALE", check_pre_restore_stale),
  ("TWO-RESTORES", check_two_restores),
  ("PERSISTENCE-RESET", check_persistence_reset),
)
INVARIANT_IDS = tuple(f"{ID_PREFIX}{name}" for name, _fn in INVARIANTS)


def check_invariants(
  facts: dict, ctx: InvariantContext | None = None
) -> list[Finding]:
  """Run every invariant over one facts document.

  Args:
    facts (dict): Facts document (``facts_schema.json``).
    ctx (InvariantContext | None): Previous-tier and log inputs; an empty
      context when None.

  Returns:
    list[Finding]: At least one finding per entry of ``INVARIANTS``.

  Examples:
    >>> len(check_invariants({})) == len(INVARIANTS)
    True
  """
  ctx = ctx or InvariantContext()
  out: list[Finding] = []
  for _name, fn in INVARIANTS:
    out.extend(fn(facts, ctx))
  return out

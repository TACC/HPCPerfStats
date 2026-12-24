"""sync_smoke tiers.py: every Group C check on synthetic log lines and facts.

Each check gets a pass case, a warn/fail case, a not-enough-data case and,
where it has one, its fallback (the line or fact it reads on an image
without Group E). Lines use the contract formats of the E items, built as
``podman logs --timestamps`` text and parsed by ``logparse``.
``test_every_check_id_is_tested`` keeps this module in step with
``tiers.CHECK_IDS``. ``make_ctx`` and the line builders are shared with the
other ``test_sync_smoke_*`` modules.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hpcperfstats.tests.sync_smoke_import import fixture_lines

# isort: off
# sync_smoke resolves only after sync_smoke_import put it on sys.path.
from smoke_core.checks import (
  CheckSpec,
  deploy_kind_tiers,
  run_checks,
  select_checks,
)
from smoke_core.logparse import daemon_records, parse_lines
from sync_smoke import components as C
from sync_smoke import tiers as T
from sync_smoke.profile import PROFILE
# isort: on

BASE = 1796100000.0
# Window end long enough to hold every periodic line a check needs.
LONG = BASE + 7200
BOOT = (
  "queue_orchestrator boot_ready archive_dir=/a pid=41 process_id=ab"
  " flock=held build=abc1234 abi=cp314t gil=0 codon=enabled pool=8"
  " hot_cap=4 catchup_cap=2 day_close_max=2 seal_quiet_h=24 remediation=on"
  " job_store={js} jobs=10 days_incomplete=3 leases_stolen=0"
  " discover_submitted=1 persistence_reset=0 previous_exit={pe}"
  " exit_code={code} exit_reason={reason} drain_s=4.2"
)


def line(t: float, role: str, msg: str, script: str = "sync_timedb") -> str:
  """One ``--timestamps`` log line ``t`` seconds after ``BASE``."""
  stamp = datetime.fromtimestamp(BASE + t, tz=UTC).strftime(
    "%Y-%m-%dT%H:%M:%S.%f000Z"
  )
  prefix = f"{script}:main" if role == "main" else f"{script}:thread:{role}"
  return f"{stamp} [{prefix}] {msg}"


def toks(**kw: object) -> str:
  return " ".join(f"{k}={v}" for k, v in kw.items())


def census(t: float, **kw: object) -> str:
  fields = {"ingest": "0/0", "append": "0/0", "discover": "0/0"}
  fields.update({"day_close": "0/0", "total_completed": 100})
  fields.update(kw)
  return line(
    t, "reconstruct-coordinator", "queue_orchestrator census " + toks(**fields)
  )


def status(t: float, **kw: object) -> str:
  return line(
    t, "reconstruct-coordinator", "queue_orchestrator status " + toks(**kw)
  )


def progress(t: float, day: str, **kw: object) -> str:
  return line(
    t,
    "reconstruct-coordinator",
    f"queue_orchestrator progress day={day} " + toks(**kw),
  )


def boot(
  t: float = 5,
  js: str = "present",
  pe: str = "clean",
  code: str = "143",
  reason: str = "shutdown",
) -> str:
  return line(t, "main", BOOT.format(js=js, pe=pe, code=code, reason=reason))


def make_ctx(
  lines: list[str] = (),
  *,
  tier: str = "t0",
  facts: dict | None = None,
  end: float | None = None,
  started_at: float = BASE,
  **kw: object,
) -> T.TierContext:
  """A TierContext over ``lines`` (window starts at ``started_at``)."""
  records = daemon_records(
    parse_lines(lines, PROFILE.line_signatures), PROFILE.name
  )
  last = records[-1].ts.timestamp() if records else BASE
  return T.TierContext(
    tier=tier,
    records=records,
    facts=facts,
    started_at=started_at,
    end=end if end is not None else last + 30,
    log_first=records[0].ts.timestamp() if records else None,
    **kw,
  )


def run(cid: str, ctx: T.TierContext) -> list:
  spec = next(s for s in T.CHECKS if s.id == cid)
  return spec.fn(ctx)


def sev(findings: list, prefix: str | None = None) -> set[str]:
  return {
    f.severity for f in findings if prefix is None or f.id.startswith(prefix)
  }


def procs(*rows: dict, mains: int | None = None, holders=(41,)) -> dict:
  return {
    "processes": {
      "own_pid": 9,
      "boot_time": BASE - 1000,
      "flock_holders": list(holders),
      "sync_timedb": list(rows),
      "mains": len(rows) if mains is None else mains,
      "workers": 0,
    }
  }


def main_row(exe: str = "/opt/python3.14t/bin/python3.14t", **kw) -> dict:
  row = {"pid": 41, "ppid": 1, "role": "main", "exe": exe}
  row.update({"start_unix": BASE, "jid_run": False, "holds_flock": True})
  row.update({"cmdline": "sync_timedb.py [main]"})
  row.update(kw)
  return row


def daily(
  open_tar: int,
  days_open: list[str] | None = None,
  waiting: dict[str, str] | None = None,
) -> dict:
  return {
    "daily_archive": {"open_tar": open_tar, "days_open": days_open or []},
    "seal_wait": {"quiet_h": 24.0, "checked": 0, "waiting": waiting or {}},
    "config": {"seal_quiet_h": 24, "source": "conf_parser"},
  }


def prev_summary(**kw: object) -> dict:
  doc = {"schema_version": 1, "started_at": BASE, "group_e": True}
  doc.update(kw)
  return doc


def test_every_check_id_is_tested():
  text = Path(__file__).read_text()
  missing = [cid for cid in T.CHECK_IDS if f'"{cid}' not in text]
  assert not missing


def test_deploy_kind_tier_selection():
  assert deploy_kind_tiers("full") == ("t0", "t1", "t2")
  assert deploy_kind_tiers("interpreter") == ("t0",)
  assert deploy_kind_tiers("pool") == ("t0", "t1")
  t0 = {s.id for s in select_checks(T.CHECKS, "t0")}
  t1 = {s.id for s in select_checks(T.CHECKS, "t1")}
  t2 = {s.id for s in select_checks(T.CHECKS, "t2")}
  assert "SYNC-T0-BOOT-READY" in t0 and "SYNC-T0-BOOT-READY" not in t2
  assert "SYNC-T2-ADVANCE" in t2 and "SYNC-T2-ADVANCE" not in t0
  assert "SYNC-T1-HOT-BAND" in t1 and "SYNC-T1-HOT-BAND" not in t2
  assert "SYNC-CENSUS-ALIVE" in t0 & t1 & t2


def test_check_that_raises_is_a_harness_fail():
  spec = CheckSpec("SYNC-T0-ABI", ("t0",), lambda ctx: 1 / 0)
  out = run_checks(make_ctx(), [spec], PROFILE)
  assert [(f.id, f.layer, f.severity) for f in out] == [
    ("SYNC-HARNESS-CHECK-T0-ABI", "harness", "fail")
  ]


def test_one_orchestrator():
  cid = "SYNC-T0-ONE-ORCHESTRATOR"
  assert sev(run(cid, make_ctx(facts=procs(main_row())))) == {"info"}
  two = procs(main_row(), main_row(pid=42), holders=(41, 42))
  assert sev(run(cid, make_ctx(facts=two))) == {"fail"}
  assert sev(run(cid, make_ctx(facts=procs(mains=0)))) == {"fail"}
  assert sev(run(cid, make_ctx(facts=None))) == {"skipped"}
  # Falls back to E1 flock=held when the process census is missing.
  assert sev(run(cid, make_ctx([boot()], facts=None))) == {"info"}
  cli = main_row(pid=50, role="untitled", cmdline="sync_timedb_archive.py x")
  out = run(cid, make_ctx(facts=procs(main_row(), cli, mains=1)))
  assert out[0].covers == ["role:sealed-archive-pool"]


def test_boot_ready():
  cid = "SYNC-T0-BOOT-READY"
  assert sev(run(cid, make_ctx([boot()]))) == {"info"}
  logging = [
    census(4, uptime_s=4),
    line(5, "main", "queue_orchestrator day_remainder rebuilt"),
  ]
  assert sev(run(cid, make_ctx(logging, end=BASE + 60))) == {"warn"}
  assert sev(run(cid, make_ctx(logging, end=BASE + 900))) == {"fail"}
  # Without Group E the check falls back to boot discover seen=.
  old = [line(5, "main", "queue_orchestrator boot discover seen=6 ingest=1")]
  assert sev(run(cid, make_ctx(old))) == {"info"}
  # Skipped when the log starts long after StartedAt.
  assert sev(run(cid, make_ctx([census(4000)]))) == {"skipped"}


def test_abi():
  cid = "SYNC-T0-ABI"
  assert sev(run(cid, make_ctx([boot()], facts=procs(main_row())))) == {"info"}
  bad = procs(main_row(exe="/usr/bin/python3.12"))
  assert sev(run(cid, make_ctx(facts=bad))) == {"fail"}
  assert sev(run(cid, make_ctx([boot().replace("gil=0", "gil=1")]))) == {"fail"}
  # Falls back to the python_abi startup line.
  abi = "python_abi executable=/opt/python3.14t/bin/python3.14t"
  ok = [line(1, "main", f"{abi} Py_GIL_DISABLED=1")]
  gil = [line(1, "main", f"{abi} Py_GIL_DISABLED=0")]
  assert sev(run(cid, make_ctx(ok))) == {"info"}
  assert sev(run(cid, make_ctx(gil))) == {"fail"}
  assert sev(run(cid, make_ctx(facts=None))) == {"skipped"}


def test_job_store():
  cid = "SYNC-T0-JOB-STORE"
  assert sev(run(cid, make_ctx([boot()]))) == {"info"}
  assert sev(run(cid, make_ctx([boot(js="reconstructed")]))) == {"info"}
  assert sev(run(cid, make_ctx([boot(js="absent")]))) == {"fail"}
  rebuilt = line(6, "main", "queue_orchestrator day_remainder rebuilt ingest=1")
  assert sev(run(cid, make_ctx([boot(js="absent"), rebuilt]))) == {"info"}
  # Falls back to the facts job store section.
  present = {"job_store": {"present": True}}
  absent = {"job_store": {"present": False}}
  assert sev(run(cid, make_ctx(facts=present))) == {"info"}
  assert sev(run(cid, make_ctx(facts=absent))) == {"fail"}
  assert sev(run(cid, make_ctx(facts=None))) == {"skipped"}


def test_roles():
  cid = "SYNC-T0-ROLES"
  starts = [
    line(1, r, f"queue_orchestrator thread_start role={r}")
    for r in C.REQUIRED_ROLES
  ]
  assert sev(run(cid, make_ctx(starts))) == {"info"}
  assert sev(run(cid, make_ctx(starts[1:]))) == {"fail"}
  # Falls back to log prefixes, where a missing one is only a warn.
  prefixes = [line(1, r, "hello") for r in C.REQUIRED_ROLES]
  assert sev(run(cid, make_ctx(prefixes))) == {"info"}
  assert sev(run(cid, make_ctx(prefixes[1:]))) == {"warn"}
  assert sev(run(cid, make_ctx([census(4000)]))) == {"skipped"}


def test_completed_rising():
  cid = "SYNC-T0-COMPLETED-RISING"
  rising = [census(60 * i, total_completed=100 + i) for i in range(5)]
  assert sev(run(cid, make_ctx(rising))) == {"info"}
  frozen = [census(60 * i, ingest="8/40") for i in range(5)]
  assert sev(run(cid, make_ctx(frozen))) == {"fail"}
  idle = [census(60 * i) for i in range(5)]
  assert sev(run(cid, make_ctx(idle))) == {"info"}
  assert sev(run(cid, make_ctx(frozen[:3], end=LONG))) == {"skipped"}


def test_deadend():
  cid = "SYNC-T0-DEADEND"
  ok = line(1, "main", "INFO: dead_end migration snapshot verified root=/r")
  assert sev(run(cid, make_ctx([ok]))) == {"info"}
  bad = line(
    1,
    "main",
    "ERROR: dead_end migration snapshot failed root=/r err=x;"
    " migrations run in report mode",
  )
  assert sev(run(cid, make_ctx([bad]))) == {"warn"}
  assert sev(run(cid, make_ctx([census(1)]))) == {"n/a"}


@pytest.mark.parametrize(
  ("pe", "code", "reason", "want"),
  [
    ("clean", "143", "shutdown", "info"),
    ("clean", "143", "boot_interrupted", "warn"),
    ("clean", "2", "db_unavailable", "warn"),
    ("clean", "1", "error", "fail"),
    ("clean", "0", "run_once", "n/a"),
    ("drain_killed", "-", "-", "warn"),
    ("crashed", "-", "-", "fail"),
    ("none", "-", "-", "n/a"),
  ],
)
def test_previous_exit(pe, code, reason, want):
  ctx = make_ctx([boot(pe=pe, code=code, reason=reason)])
  out = run("SYNC-T0-PREVIOUS-EXIT", ctx)
  assert sev(out) == {want}
  if pe == "drain_killed":
    assert "130s" in out[0].message and "10s" in out[0].message


def test_previous_exit_without_e5():
  cid = "SYNC-T0-PREVIOUS-EXIT"
  assert sev(run(cid, make_ctx([census(1)]))) == {"n/a"}
  assert sev(run(cid, make_ctx([census(4000)]))) == {"skipped"}


def test_deploy_skew():
  cid = "SYNC-DEPLOY-SKEW"
  assert sev(run(cid, make_ctx([boot()], web_build="abc1234def"))) == {"info"}
  assert sev(run(cid, make_ctx([boot()], web_build="fff9999"))) == {"warn"}
  assert sev(run(cid, make_ctx([boot()]))) == {"n/a"}
  assert sev(run(cid, make_ctx([census(1)], web_build="abc1234"))) == {"n/a"}


def test_dayclose_cadence():
  cid = "SYNC-T1-DAYCLOSE-CADENCE"
  e4 = status(1, days_seal_quiet=3)
  prev = prev_summary(last_census={"tokens": {"total_day_complete": "5"}})
  kw = {"tier": "t1", "prev_summary": prev}
  done = [e4, census(2, total_day_complete=7)]
  assert sev(run(cid, make_ctx(done, **kw))) == {"info"}
  cycling = [
    e4,
    census(2, total_day_complete=5),
    progress(3, "2026-11-01", yielded=2),
  ]
  assert sev(run(cid, make_ctx(cycling, **kw))) == {"warn"}
  dead = [e4, census(2, total_day_complete=5)]
  assert sev(run(cid, make_ctx(dead, **kw))) == {"fail"}
  none = [status(1, days_seal_quiet=0)]
  assert sev(run(cid, make_ctx(none, tier="t1"))) == {"n/a"}
  # Falls back to progress complete= and the facts days_open.
  old = [census(2), progress(3, "2026-11-01", complete=1)]
  facts = daily(1, ["2026-11-01"])
  assert sev(run(cid, make_ctx(old, tier="t1", facts=facts))) == {"info"}
  assert sev(run(cid, make_ctx([census(2)], tier="t1"))) == {"skipped"}


def test_dayclose_cadence_running_seal_is_not_a_fail():
  """hpcperfstats02 2026-12-18: 2026-11-25 sealed for 18489 s (idle 8 s)
  and the check failed with 'no day_close activity'."""
  cid = "SYNC-T1-DAYCLOSE-CADENCE"
  prev = prev_summary(last_census={"tokens": {"total_day_complete": "5"}})
  kw = {"tier": "t1", "prev_summary": prev}
  e4 = status(1, days_seal_quiet=1)
  seal = census(2, total_day_complete=5, dc_stage="2026-11-25:seal:18489:8")
  got = run(cid, make_ctx([e4, seal], **kw))
  assert sev(got) == {"info"} and "2026-11-25 is in stage seal" in (
    got[0].message
  )
  idle = census(2, total_day_complete=5, dc_stage="2026-11-25:seal:18489:4000")
  assert sev(run(cid, make_ctx([e4, idle], **kw))) == {"fail"}


def test_dayclose_cadence_and_archive_drain_warn_branches_allow_a_running_seal():
  """hpcperfstats03 2026-12-18 T1: 2026-12-15 yielded once, then held its
  slot 10198 s in a seal; the cadence and archive-drain checks warned."""
  seal = "2026-12-15:seal:9000:6"
  prev = prev_summary(
    last_census={"tokens": {"total_day_complete": "5"}},
    last_status={"tokens": {"days_seal_quiet": "0"}},
  )
  kw = {"tier": "t1", "prev_summary": prev}
  lines = [
    status(1, open_tar=3, days_seal_quiet=1),
    progress(2, "2026-12-15", yielded=1),
    census(3, total_day_complete=5, dc_stage=seal),
  ]
  for cid in ("SYNC-T1-DAYCLOSE-CADENCE", "SYNC-ARCHIVE-DRAIN"):
    got = run(cid, make_ctx(lines, **kw))
    assert sev(got) == {"info"}, cid
    assert "2026-12-15 is in stage seal" in got[0].message
  bare = [*lines[:2], census(3, total_day_complete=5)]
  assert sev(run("SYNC-T1-DAYCLOSE-CADENCE", make_ctx(bare, **kw))) == {"warn"}
  assert sev(run("SYNC-ARCHIVE-DRAIN", make_ctx(bare, **kw))) == {"warn"}


def test_hot_band():
  cid = "SYNC-T1-HOT-BAND"
  ok = [boot(), status(1, ingest_hot="4/9"), status(601, ingest_hot="4/2")]
  assert sev(run(cid, make_ctx(ok, tier="t1"))) == {"info"}
  low = [boot(), status(1, ingest_hot="1/9"), status(601, ingest_hot="0/9")]
  assert sev(run(cid, make_ctx(low, tier="t1"))) == {"warn"}
  assert sev(run(cid, make_ctx(ok[:2], tier="t1", end=LONG))) == {"skipped"}


def test_archive_drain():
  cid = "SYNC-ARCHIVE-DRAIN"
  prev = prev_summary(last_status={"tokens": {"days_seal_quiet": "10"}})
  kw = {"tier": "t1", "prev_summary": prev}
  down = [status(1, open_tar=20, days_seal_quiet=7)]
  assert sev(run(cid, make_ctx(down, **kw))) == {"info"}
  up = [status(1, open_tar=20, days_seal_quiet=12)]
  assert sev(run(cid, make_ctx(up, **kw))) == {"warn"}
  # Falls back to facts days_open not in seal_wait vs the previous facts.
  old = ["2026-10-01", "2026-10-02"]
  flat = make_ctx(tier="t1", facts=daily(2, old), prev_facts=daily(2, old))
  assert sev(run(cid, flat)) == {"warn"}
  fell = make_ctx(tier="t1", facts=daily(1, old[1:]), prev_facts=daily(2, old))
  assert sev(run(cid, fell)) == {"info"}
  only_now = make_ctx(tier="t1", facts=daily(2, old))
  assert sev(run(cid, only_now)) == {"skipped"}
  assert sev(run(cid, make_ctx(tier="t1"))) == {"skipped"}


def test_archive_drain_ignores_days_that_are_not_seal_quiet():
  """Open tars of days still taking appends cannot seal yet: n/a."""
  cid = "SYNC-ARCHIVE-DRAIN"
  prev = prev_summary(last_status={"tokens": {"open_tar": "3"}})
  young = [status(1, open_tar=5, days_seal_quiet=0)]
  ctx = make_ctx(young, tier="t1", prev_summary=prev)
  assert sev(run(cid, ctx)) == {"n/a"}
  late = ["2025-04-04"]
  busy = daily(1, late, waiting={"2025-04-04": "append_pending"})
  facts = make_ctx(tier="t1", facts=busy, prev_facts=daily(0, []))
  assert sev(run(cid, facts)) == {"n/a"}
  quiet = make_ctx(tier="t1", facts=daily(1, late), prev_facts=busy)
  assert sev(run(cid, quiet)) == {"warn"}


def test_gate_drain():
  cid = "SYNC-GATE-DRAIN"
  gate = line(10, "day-close", "manifest reason=not_head_tail_ingested n=3")
  hi = prev_summary(counts={"gate_rate": 100.0})
  lo = prev_summary(counts={"gate_rate": 0.1})
  kw = {"tier": "t1", "prev_capture_end": BASE - 5, "end": BASE + 3600}
  assert sev(run(cid, make_ctx([gate], prev_summary=hi, **kw))) == {"info"}
  assert sev(run(cid, make_ctx([gate], prev_summary=lo, **kw))) == {"warn"}
  assert sev(run(cid, make_ctx([census(1)], **kw))) == {"n/a"}
  assert sev(run(cid, make_ctx([gate], **kw))) == {"skipped"}


def test_t2_advance():
  cid = "SYNC-T2-ADVANCE"
  base = {"total_completed": "100", "total_day_complete": "3"}
  kw = {
    "tier": "t2",
    "prev_summary": prev_summary(last_census={"tokens": base}),
  }
  up = [census(1, total_completed=150, total_day_complete=3)]
  assert sev(run(cid, make_ctx(up, **kw))) == {"info"}
  stuck = [census(1, total_day_complete=3, append="2/9")]
  assert sev(run(cid, make_ctx(stuck, **kw))) == {"fail"}
  idle = [census(1, total_day_complete=3)]
  assert sev(run(cid, make_ctx(idle, **kw))) == {"info"}
  assert sev(run(cid, make_ctx(tier="t2"))) == {"skipped"}
  space = {"statvfs": {"archive_dir": {"avail_pct": 3.0}}}
  assert sev(run(cid, make_ctx(up, facts=space, **kw))) == {"info", "warn"}
  # After a restart the totals rebaseline from this window.
  reset = [census(1, total_completed=5), census(61, total_completed=9)]
  assert sev(run(cid, make_ctx(reset, restarted="uptime fell", **kw))) == {
    "info"
  }


def test_operator_action():
  cid = "SYNC-OPERATOR-ACTION"
  tagged = line(
    1,
    "day-close",
    "ACTION_REQUIRED kind=dead_letter_terminal ERROR: queue_orchestrator"
    " dead_letter terminal kind=day_close identity=/d/2026-11-01.tar"
    " reason=x (day stays in census)",
  )
  out = run(cid, make_ctx([tagged], tier="t1"))
  assert sev(out) == {"fail"} and "2026-11-01" in out[0].message
  # Falls back to the untagged source lines (reseal_from_tar is no action).
  untagged = [
    line(
      1,
      "day-close",
      "ERROR: queue_orchestrator day_close reverify_cycles exhausted"
      " day=2026-11-02",
    ),
    line(
      2,
      "day-close",
      "janitor: ERROR legacy gz kept gz=/d/2026-09-01.tar.gz reason=zst_missing",
    ),
    line(
      3,
      "integrity-sweep",
      "ERROR: sealed integrity sweep failed path=/d/2026-10-01.tar.zst"
      " readable_members=1 expected_members=2 action=reseal_from_tar err=''",
    ),
  ]
  out = run(cid, make_ctx(untagged, tier="t2"))
  assert {f.actual["kind"] for f in out} == {
    "reverify_exhausted",
    "legacy_gz_kept",
  }
  assert sev(run(cid, make_ctx([census(1)], tier="t1"))) == {"info"}


def test_restarted_between_tiers():
  cid = "SYNC-RESTARTED-BETWEEN-TIERS"
  kw = {"tier": "t1", "prev_summary": prev_summary()}
  assert sev(run(cid, make_ctx(**kw))) == {"info"}
  assert sev(run(cid, make_ctx(restarted="StartedAt changed", **kw))) == {
    "warn"
  }
  assert sev(run(cid, make_ctx(tier="t1"))) == {"n/a"}


def test_log_window_short():
  cid = "SYNC-LOG-WINDOW-SHORT"
  kw = {"tier": "t1", "prev_capture_end": BASE}
  assert sev(run(cid, make_ctx([census(30)], **kw))) == {"info"}
  assert sev(run(cid, make_ctx([census(7200)], **kw))) == {"warn"}
  assert sev(run(cid, make_ctx(**kw))) == {"warn"}
  # T0 compares with StartedAt
  assert sev(run(cid, make_ctx([census(7200)]))) == {"warn"}


def test_quarantine_growth():
  cid = "SYNC-QUARANTINE-GROWTH"
  q = line(
    1,
    "ingest-coordinator",
    "ERROR: queue_orchestrator dead_letter terminal quarantine path=/a/x"
    " moved=True failure_class=code_fault",
  )
  assert sev(run(cid, make_ctx([q], tier="t1"))) == {"warn"}
  assert sev(run(cid, make_ctx([census(1)], tier="t1"))) == {"info"}
  short = make_ctx([census(7200)], tier="t1", prev_capture_end=BASE)
  assert sev(run(cid, short)) == {"skipped"}


def test_space_pressure_warns_with_free_space_and_parked_appends():
  """hpcperfstats02 2026-12-18: 781 append claims sat parked for hours under
  space pressure and no digest said so."""
  cid = "SYNC-SPACE-PRESSURE"
  under = census(
    60, space="pressure", free="0.71T", resume_at="2.00T", parked=781
  )
  got = run(cid, make_ctx([census(1, space="ok", free="3T"), under]))
  assert sev(got) == {"warn"}
  msg = got[0].message
  assert "free=0.71T" in msg and "2.00T" in msg and "781 append" in msg
  ok = census(60, space="ok", free="3.1T", pressure_below="1.00T")
  got = run(cid, make_ctx([under, ok], tier="t1"))
  assert sev(got) == {"info"} and "free=3.1T" in got[0].message
  assert sev(run(cid, make_ctx([census(1)], tier="t2"))) == {"n/a"}


def test_space_pressure_fails_when_no_seal_releases_space():
  """hpcperfstats02 2026-12-21: under space pressure every open day waited
  on parked appends, nothing sealed, and the archive disk filled to 68 KB;
  the digest only warned."""
  cid = "SYNC-SPACE-PRESSURE"
  rows = [
    census(t, space="pressure", free="0.5T", resume_at="6.0T")
    for t in (60, 3600, 7 * 3600)
  ]
  kw = {"tier": "t2", "end": BASE + 7 * 3600 + 60}
  got = run(cid, make_ctx(rows, **kw))
  assert sev(got) == {"fail"} and "no seal completed" in got[0].message
  seal = line(
    5000,
    "day-close",
    "queue_orchestrator day_close stage_exit day=2026-12-14 stage=seal"
    " result=ok",
  )
  assert sev(run(cid, make_ctx(sorted([*rows, seal]), **kw))) == {"warn"}
  short = {"tier": "t1", "end": BASE + 3600 + 60}
  assert sev(run(cid, make_ctx(rows[:2], **short))) == {"warn"}


def test_space_ledger_fails_below_the_listend_floor_or_hard_reserve():
  """hpcperfstats02 2026-12-22: the archive filesystem reached 0 bytes free
  with ~16 TB of restored tars on disk and no report said where the bytes
  were."""
  cid = "SYNC-SPACE-LEDGER"
  led = census(
    30,
    ledger="open_tar:58.7T,restored:16.0T,zst:28.3T,raw_lt1d:1.5T",
    restored_n=2,
  )
  tiers_kw = {"listend_floor": "3.0T", "hard_reserve": "10.0G"}
  low = census(60, space="pressure", free="2.5T", resume_at="10.0T", **tiers_kw)
  got = run(cid, make_ctx([led, low]))
  assert sev(got) == {"fail"}
  assert "listend_floor=3.0T" in got[0].message
  assert "restored:16.0T" in got[0].message
  empty = census(
    60, space="pressure", free="0.0G", resume_at="10.0T", **tiers_kw
  )
  got = run(cid, make_ctx([led, empty]))
  assert sev(got) == {"fail"} and "hard_reserve=10.0G" in got[0].message
  mid = census(60, space="pressure", free="4.0T", resume_at="10.0T", **tiers_kw)
  assert sev(run(cid, make_ctx([led, mid]))) == {"warn"}
  ok = census(60, space="ok", free="20.0T", pressure_below="5.0T", **tiers_kw)
  assert sev(run(cid, make_ctx([led, ok]))) == {"info"}
  assert sev(run(cid, make_ctx([ok]))) == {"n/a"}


def test_space_ledger_reports_never_removed_bytes():
  cid = "SYNC-SPACE-LEDGER"
  led = census(30, ledger="zst:28.3T", restored_n=0, never_removed="1.2T")
  ok = census(60, space="ok", free="20.0T", listend_floor="3.0T")
  got = run(cid, make_ctx([led, ok]))
  assert sev(got) == {"info"} and "never_removed=1.2T" in got[0].message


def _forecast(t, loss, full):
  return census(
    t,
    loss_eta_h=loss,
    node_spool_h="48.0",
    reclaim_per_h="0.1T",
    sealed_full_days=full,
  )


def test_space_forecast_fails_before_samples_are_lost():
  """hpcperfstats02 2026-12: the archive disk filled over days and no report
  said when samples would be lost."""
  cid = "SYNC-SPACE-FORECAST"
  got = run(cid, make_ctx([_forecast(30, "9.5", "200")]))
  assert sev(got) == {"fail"} and "10 h" in got[0].message
  assert sev(run(cid, make_ctx([_forecast(30, "-", "12")]))) == {"warn"}
  assert sev(run(cid, make_ctx([_forecast(30, "0.0", "12")]))) == {"fail"}
  recovered = [_forecast(30, "9.5", "200"), _forecast(90, "-", "-")]
  assert sev(run(cid, make_ctx(recovered))) == {"info"}
  assert sev(run(cid, make_ctx([census(1)]))) == {"n/a"}


def test_space_alert_lines_are_left_to_the_forecast_check():
  alert = line(
    20,
    "reconstruct-coordinator",
    "ERROR: ACTION_REQUIRED kind=sealed_archive_full archive space alert"
    " free=9.0T loss_eta_h=- node_spool_h=48.0 reclaim_per_h=-"
    " sealed_full_days=12",
  )
  ctx = make_ctx([_forecast(30, "-", "12"), alert])
  assert sev(run("SYNC-OPERATOR-ACTION", ctx)) == {"info"}
  assert sev(run("SYNC-SPACE-FORECAST", ctx)) == {"warn"}


def test_day_close_stalled_stage_fails_once_per_day_and_stage():
  cid = "SYNC-DAY-CLOSE-STALLED"
  row = line(
    20,
    "day-close-coordinator",
    "ERROR: day_close stage stalled day=2026-12-01 stage=seal idle_s=1812"
    " n=1 threads=day-close_0 stack=zstd_cli.py:10:_run",
  )
  out = run(cid, make_ctx([boot(), row, row]))
  assert sev(out) == {"fail"}
  assert [f.id for f in out] == [f"{cid}-2026-12-01-SEAL"]
  assert sev(run(cid, make_ctx([boot()]))) == {"info"}


def test_reaped_growth():
  cid = "SYNC-REAPED-GROWTH"
  reap = line(
    10,
    "reconstruct-coordinator",
    "queue_orchestrator reaped kind=append count=5 first=/x",
  )
  kw = {"tier": "t1", "prev_capture_end": BASE - 5, "end": BASE + 3600}
  lo = prev_summary(counts={"reaped_rate": 1.0})
  hi = prev_summary(counts={"reaped_rate": 50.0})
  assert sev(run(cid, make_ctx([reap], prev_summary=lo, **kw))) == {"warn"}
  assert sev(run(cid, make_ctx([reap], prev_summary=hi, **kw))) == {"info"}
  assert sev(run(cid, make_ctx([reap], **kw))) == {"skipped"}
  assert sev(run(cid, make_ctx([census(1)], **kw))) == {"info"}


def test_census_alive():
  cid = "SYNC-CENSUS-ALIVE"
  steady = [census(60 * i) for i in range(5)]
  assert sev(run(cid, make_ctx(steady))) == {"info"}
  assert sev(run(cid, make_ctx([census(0), census(900)]))) == {"fail"}
  assert sev(run(cid, make_ctx(steady, end=BASE + 840))) == {"fail"}
  # E3 census_gap_s shows a gap that started before the window
  e3 = [census(0, census_gap_s=700.0, uptime_s=900)]
  assert sev(run(cid, make_ctx(e3))) == {"fail"}
  assert sev(run(cid, make_ctx([], end=BASE + 60))) == {"skipped"}
  assert sev(run(cid, make_ctx([], end=BASE + 900))) == {"fail"}


def test_coord_idle():
  cid = "SYNC-COORD-IDLE"
  ok = [census(1, coord_idle_s="ingest:1,append:0,day_close:12")]
  assert sev(run(cid, make_ctx(ok))) == {"info"}
  hung = [census(1, coord_idle_s="ingest:1,append:900,day_close:12")]
  out = run(cid, make_ctx(hung))
  assert [f.id for f in out if f.severity == "fail"] == [
    "SYNC-COORD-IDLE-APPEND-COORDINATOR"
  ]
  assert "role:append-coordinator" not in out[-1].covers
  back = [hung[0], census(61, coord_idle_s="ingest:1,append:2,day_close:1")]
  assert sev(run(cid, make_ctx(back)), "SYNC-COORD-IDLE-") == {"warn"}
  # Without E7 every coordinator is n/a.
  out = run(cid, make_ctx([census(1)]))
  assert sev(out) == {"n/a"} and len(out[0].covers) == 3


def test_stage_stuck():
  cid = "SYNC-STAGE-STUCK"
  ok = [census(1, dc_stage="2026-11-01:seal:620:3")]
  assert sev(run(cid, make_ctx(ok))) == {"info"}
  idle = [census(1, dc_stage="2026-11-01:seal:4000:2000")]
  out = run(cid, make_ctx(idle))
  assert [f.id for f in out if f.severity == "fail"] == [
    "SYNC-STAGE-STUCK-SEAL"
  ]
  assert "stage:seal" not in out[-1].covers
  old = [census(1, dc_stage="2026-11-01:seal:30000:5")]
  assert sev(run(cid, make_ctx(old)), "SYNC-STAGE-STUCK-") == {"warn"}
  assert sev(run(cid, make_ctx([census(1, dc_stage="-")]))) == {"info"}
  # Falls back to stage_enter with no exit, age only.
  enter = line(
    1,
    "day-close",
    "queue_orchestrator day_close stage_enter day=2026-11-01"
    " stage=post_seal_verify",
  )
  out = run(cid, make_ctx([enter], end=BASE + 30000))
  assert sev(out, "SYNC-STAGE-STUCK-") == {"warn"}
  enter_only = enter.replace("post_seal_verify", "complete_check")
  assert sev(run(cid, make_ctx([enter_only], end=BASE + 30000))) == {"info"}


def test_queue_not_draining():
  cid = "SYNC-QUEUE-NOT-DRAINING"
  tokens = {"populate_q": "9/1", "sealed_map_q": "4", "dead_letter": "3/0"}
  kw = {
    "tier": "t1",
    "prev_summary": prev_summary(last_census={"tokens": tokens}),
  }
  falling = [census(1, populate_q="2/1", sealed_map_q=0, dead_letter="1/0")]
  out = run(cid, make_ctx(falling, **kw))
  assert sev(out, "SYNC-QUEUE-NOT-DRAINING-POPULATE") == {"info"}
  assert sev(out, "SYNC-QUEUE-NOT-DRAINING-SEALED-MAP") == {"info"}
  # Without facts the census dead_letter= live count is not graded.
  assert sev(out, "SYNC-QUEUE-NOT-DRAINING-DEAD-LETTER") == {"n/a"}
  rising = [census(1, populate_q="12/1", sealed_map_q=4, dead_letter="5/0")]
  out = run(cid, make_ctx(rising, **kw))
  assert {f.id for f in out if f.severity == "warn"} == {
    "SYNC-QUEUE-NOT-DRAINING-POPULATE",
    "SYNC-QUEUE-NOT-DRAINING-SEALED-MAP",
  }
  # Skipped with one census and no previous tier.
  only = make_ctx([census(1, populate_q="2/0")], tier="t1")
  assert sev(run(cid, only), "SYNC-QUEUE-NOT-DRAINING-POPULATE") == {"skipped"}
  # Dead letters grade on the facts overdue count; populate and sealed n/a.
  out = run(
    cid,
    make_ctx(
      [census(1)],
      tier="t1",
      facts={"dead_letters": {"live": 4, "overdue": 4}},
      prev_facts={"dead_letters": {"live": 4, "overdue": 4}},
    ),
  )
  assert {f.id: f.severity for f in out} == {
    "SYNC-QUEUE-NOT-DRAINING-POPULATE": "n/a",
    "SYNC-QUEUE-NOT-DRAINING-SEALED-MAP": "n/a",
    "SYNC-QUEUE-NOT-DRAINING-DEAD-LETTER": "warn",
  }
  facts = {"dead_letters": {"live": 4, "overdue": 4}}
  out = run(cid, make_ctx([census(1)], tier="t1", facts=facts))
  assert sev(out, "SYNC-QUEUE-NOT-DRAINING-DEAD-LETTER") == {"skipped"}


def test_queue_not_draining_dead_letter_in_cooldown_is_info():
  """Live entries waiting out readmit_at (or parked) are not a stall."""
  cid = "SYNC-QUEUE-NOT-DRAINING-DEAD-LETTER"
  cooling = {"dead_letters": {"live": 40, "overdue": 0}}
  ctx = make_ctx(
    [census(1, dead_letter="40/2")],
    tier="t1",
    facts=cooling,
    prev_facts={"dead_letters": {"live": 30, "overdue": 0}},
    prev_summary=prev_summary(last_census={"tokens": {"dead_letter": "30/2"}}),
  )
  assert sev(run("SYNC-QUEUE-NOT-DRAINING", ctx), cid) == {"info"}


def test_queue_not_draining_dead_letter_overdue_warns_until_falling():
  cid = "SYNC-QUEUE-NOT-DRAINING-DEAD-LETTER"
  prev = {"dead_letters": {"live": 9, "overdue": 3}}
  for overdue, expected in ((3, "warn"), (5, "warn"), (1, "info")):
    ctx = make_ctx(
      [census(1, dead_letter="9/0")],
      tier="t1",
      facts={"dead_letters": {"live": 9, "overdue": overdue}},
      prev_facts=prev,
    )
    assert sev(run("SYNC-QUEUE-NOT-DRAINING", ctx), cid) == {expected}


def test_persist():
  cid = "SYNC-PERSIST"
  ok = [
    census(
      1, persist="job-store-persist:2,sidecar-persist-zero_host_ingest_mark:5"
    )
  ]
  assert sev(run(cid, make_ctx(ok))) == {"info"}
  out = run(cid, make_ctx([census(1, persist="job-store-persist:2:err")]))
  assert [f.id for f in out if f.severity == "fail"] == [
    "SYNC-PERSIST-JOB-STORE-PERSIST"
  ]
  assert "role:job-store-persist" in out[0].covers
  stale = [
    census(1, append="1/2", persist="job-store-persist:200"),
    census(61, append="1/3", persist="job-store-persist:260"),
    census(121, append="1/4", persist="job-store-persist:320"),
    census(181, append="1/5", persist="job-store-persist:380"),
  ]
  out = run(cid, make_ctx(stale))
  assert sev(out, "SYNC-PERSIST-") == {"warn"}
  assert out[0].message == "job-store-persist write owed for 380s"
  # hpcperfstats01 T0: a clean writer reports 0 while queues move.
  idle = [
    census(1, append="1/2", persist="job-store-persist:0"),
    census(61, append="1/3", persist="job-store-persist:0"),
  ]
  assert sev(run(cid, make_ctx(idle))) == {"info"}
  # E9 ERROR line without E7
  e9 = [
    line(
      1,
      "job-store-persist",
      "ERROR: write-behind write failed name=job-store-persist fail_n=3"
      " err=OSError suppressed_n=2",
    )
  ]
  assert sev(run(cid, make_ctx(e9)), "SYNC-PERSIST-") == {"fail"}
  assert sev(run(cid, make_ctx([census(1)]))) == {"n/a"}


MARK = "sidecar-persist-file_complete_ingest_mark"
MARK_ID = "SYNC-PERSIST-SIDECAR-PERSIST-FILE-COMPLETE-INGEST-MARK"


def _persist_ages(*ages: float) -> list[str]:
  return [
    census(1 + 60 * i, append=f"1/{i}", persist=f"{MARK}:{age:g}")
    for i, age in enumerate(ages)
  ]


def test_persist_sawtooth_age_above_threshold_is_not_stale():
  """Regression: hpcperfstats01 T0 warned on "write owed for 176s".

  Under continuous marking the owed age is a sawtooth that peaks near the
  write-behind interval plus two write durations; slow but progressing
  writes under boot I/O read above ``PERSIST_STALL_S`` right before each
  reset, so one high reading after a reset is not a stall.
  """
  ctx = make_ctx(_persist_ages(115, 175, 117, 176))
  out = run("SYNC-PERSIST", ctx)
  assert sev(out) == {"info"}, [f.message for f in out]
  assert ctx.margins[f"{MARK_ID}-MARGIN-PERSIST-STALL-S"].actual == 176


def test_persist_monotonic_age_warns():
  out = run("SYNC-PERSIST", make_ctx(_persist_ages(170, 10, 70, 130, 190)))
  assert [(f.id, f.severity) for f in out if f.severity != "info"] == [
    (MARK_ID, "warn")
  ]
  assert out[0].message == f"{MARK} write owed for 190s"
  # The same rise inside PERSIST_STALL_S is not yet a stall.
  short = run("SYNC-PERSIST", make_ctx(_persist_ages(170, 10, 70, 130)))
  assert sev(short) == {"info"}


def integrity_facts(**kw: object) -> dict:
  sec = {
    "present": True,
    "operator_restore_needed": [],
    "reseal_from_tar": [],
    "unchecked_sealed": 0,
    "oldest_checked_at": BASE - 100,
  }
  sec.update(kw)
  return {"collected_at": BASE, "integrity": sec}


def test_integrity():
  cid = "SYNC-INTEGRITY"
  assert sev(run(cid, make_ctx(tier="t1", facts=integrity_facts()))) == {"info"}
  bad = integrity_facts(operator_restore_needed=["2026-10-01"])
  assert sev(run(cid, make_ctx(tier="t1", facts=bad))) == {"fail"}
  out = run(
    cid,
    make_ctx(tier="t1", facts=integrity_facts(reseal_from_tar=["2026-10-02"])),
  )
  assert sev(out) == {"info"} and any("reseal" in f.tags for f in out)
  # hpcperfstats01 2026-12-21 T1: one fresh day queued behind the sweep and
  # a census whose first ok row is 40 days old is a current sweep (ok days
  # are never rechecked, so the oldest check age only grows).
  current = integrity_facts(
    unchecked_sealed=1,
    oldest_checked_at=BASE - 3451661,
    oldest_unchecked_mtime=BASE - 3600,
  )
  assert sev(run(cid, make_ctx(tier="t1", facts=current))) == {"info"}
  stuck = integrity_facts(
    unchecked_sealed=1,
    oldest_checked_at=BASE - 100,
    oldest_unchecked_mtime=BASE - 200000,
  )
  out = run(cid, make_ctx(tier="t1", facts=stuck))
  assert sev(out) == {"warn"}
  assert "oldest waiting 200000s since its seal" in out[0].message
  # Without a seal time the wait is unknown and gets no verdict.
  unknown = integrity_facts(unchecked_sealed=3, oldest_checked_at=BASE - 1e6)
  assert sev(run(cid, make_ctx(tier="t1", facts=unknown))) == {"info"}
  # E7 integrity token when the facts section is unusable: its age field is
  # the oldest check, not a wait.
  e7 = [census(1, integrity="10/0/3/90000")]
  out = run(cid, make_ctx(e7, tier="t2"))
  assert sev(out) == {"info"} and "wait unknown" in out[0].message
  assert sev(run(cid, make_ctx(tier="t1"))) == {"skipped"}


def test_codon():
  cid = "SYNC-CODON"
  assert sev(run(cid, make_ctx([census(1)]))) == {"info"}
  failed = [line(1, "ingest-pool", "ERROR: codon parse_file failed path=/a/x")]
  assert sev(run(cid, make_ctx(failed))) == {"warn"}
  respawn = [census(1, codon_respawn_n=0), census(61, codon_respawn_n=3)]
  assert sev(run(cid, make_ctx(respawn))) == {"warn"}


def test_component_errors():
  cid = "SYNC-COMPONENT-ERROR"
  assert sev(run(cid, make_ctx([census(1)]))) == {"info"}
  warn = [
    line(1, "populate-pool", "WARNING dl3 prefix mismatch day=2026-11-03")
  ]
  out = run(cid, make_ctx(warn))
  assert [(f.id, f.severity) for f in out[:-1]] == [
    ("SYNC-COMPONENT-ERROR-ROLE-POPULATE-POOL", "warn")
  ]
  assert "role:populate-pool" not in out[-1].covers
  seal = [line(1, "archive-seal", "Seal failed day=2026-11-01 err=x")]
  assert sev(run(cid, make_ctx(seal)), f"{cid}-") == {"fail"}
  stage = [
    line(
      1,
      "day-close",
      "queue_orchestrator day_close stage_exit day=2026-11-01 stage=dedupe"
      " result=fail",
    )
  ]
  out = run(cid, make_ctx(stage))
  assert (out[0].id, out[0].severity) == (
    "SYNC-COMPONENT-ERROR-STAGE-DEDUPE",
    "fail",
  )
  q = [line(1, "ingest-coordinator", "WARNING Quarantined unparsable raw x")]
  assert run(cid, make_ctx(q))[0].covers == ["subsystem:quarantine"]
  unknown = [line(1, "mystery-thread", "ERROR: boom")]
  assert run(cid, make_ctx(unknown))[0].id == f"{cid}-UNREGISTERED"
  # lines other checks grade are left out
  codon = [line(1, "ingest-pool", "ERROR: codon parse_file failed")]
  assert sev(run(cid, make_ctx(codon))) == {"info"}


def test_stall_queue_no_ack():
  cid = "SYNC-STALL-QUEUE-NO-ACK"
  frozen = [census(600 * i, append="5/9") for i in range(8)]
  out = run(cid, make_ctx(frozen))
  assert [f.id for f in out if f.severity == "fail"] == [
    "SYNC-STALL-QUEUE-NO-ACK-APPEND"
  ]
  acked = [*frozen, progress(1200, "2026-11-01", complete=1)]
  assert sev(run(cid, make_ctx(acked))) == {"info"}
  assert sev(run(cid, make_ctx(frozen[:3]))) == {"info"}
  assert sev(run(cid, make_ctx([]))) == {"skipped"}


def test_stall_orphan_inflight():
  cid = "SYNC-STALL-ORPHAN-INFLIGHT"
  o = "discover:2"
  assert sev(run(cid, make_ctx([status(1, ingest_hot="0/0")]))) == {"info"}
  assert sev(run(cid, make_ctx([status(1, orphan_inflight=o)]))) == {"warn"}
  both = [status(1, orphan_inflight=o), status(601, orphan_inflight=o)]
  assert sev(run(cid, make_ctx(both))) == {"fail"}
  assert sev(run(cid, make_ctx([census(1)], end=LONG))) == {"skipped"}


def test_stall_ack_thrash():
  cid = "SYNC-STALL-ACK-THRASH"
  ok = [progress(1, "2026-11-27", gate_skip=3, ingest_handoff=1)]
  assert sev(run(cid, make_ctx(ok))) == {"info"}
  assert sev(run(cid, make_ctx([progress(1, "2026-11-27", gate_skip=3)]))) == {
    "fail"
  }
  assert sev(run(cid, make_ctx([census(1)]))) == {"skipped"}


def test_stall_false_done():
  cid = "SYNC-STALL-FALSE-DONE"
  backlog = status(1, days_seal_quiet=4)
  assert sev(run(cid, make_ctx([backlog, census(2, append="1/0")]))) == {"info"}
  assert sev(run(cid, make_ctx([backlog, census(2)]))) == {"fail"}
  rescan = progress(3, "2026-11-01", reconstruct_enq=6)
  assert sev(run(cid, make_ctx([backlog, census(2), rescan]))) == {"info"}
  assert sev(run(cid, make_ctx([census(2)]))) == {"skipped"}
  assert sev(run(cid, make_ctx([]))) == {"skipped"}


def test_stall_completion_rate():
  cid = "SYNC-STALL-COMPLETION-RATE"
  full = [census(60 * i, ingest="8/90", codon_slot_occ="8/8") for i in range(5)]
  assert sev(run(cid, make_ctx(full))) == {"fail"}
  moving = [
    census(60 * i, ingest="8/90", codon_slot_occ="8/8", total_completed=i)
    for i in range(5)
  ]
  assert sev(run(cid, make_ctx(moving))) == {"info"}
  assert sev(run(cid, make_ctx(full[:2], end=LONG))) == {"skipped"}
  # E1 pool= instead of the codon_slot_occ denominator
  wide = [
    census(60 * i, ingest="8/90", codon_slot_occ="8/64") for i in range(5)
  ]
  assert sev(run(cid, make_ctx(wide))) == {"info"}
  assert sev(run(cid, make_ctx([boot(), *wide]))) == {"fail"}


def test_stall_hot_band_starvation():
  cid = "SYNC-STALL-HOT-BAND-STARVATION"
  bad = [
    boot(),
    status(1, ingest_hot="0/40", ingest_catchup="6/0"),
    status(601, ingest_hot="0/40", ingest_catchup="6/0"),
  ]
  assert sev(run(cid, make_ctx(bad))) == {"fail"}
  ok = [
    boot(),
    status(1, ingest_hot="4/40", ingest_catchup="2/0"),
    status(601, ingest_hot="4/40", ingest_catchup="2/0"),
  ]
  assert sev(run(cid, make_ctx(ok))) == {"info"}
  assert sev(run(cid, make_ctx(bad[1:], end=LONG))) == {"skipped"}
  assert sev(run(cid, make_ctx(bad[:2], end=LONG))) == {"skipped"}


def test_stall_alone_progress():
  cid = "SYNC-STALL-ALONE-PROGRESS"
  fill = line(
    10,
    "ingest-coordinator",
    "queue_orchestrator ingest fill empty deep_queue local_inflight=0"
    " fill_block=skip_file_cache_pressure",
  )
  later = line(
    70,
    "ingest-coordinator",
    "queue_orchestrator ingest fill empty deep_queue local_inflight=0"
    " fill_block=skip_file_cache_pressure",
  )
  bad = [census(0), fill, census(60), later]
  assert sev(run(cid, make_ctx(bad))) == {"fail"}
  ok = [census(0), fill, census(60, total_completed=150), later]
  assert sev(run(cid, make_ctx(ok))) == {"info"}
  assert sev(run(cid, make_ctx([census(0)]))) == {"info"}


def test_stall_day_close_pre_stage():
  cid = "SYNC-STALL-DAY-CLOSE-PRE-STAGE"
  sticky = [boot(), status(1, day_close="2/30"), status(601, day_close="2/30")]
  assert sev(run(cid, make_ctx(sticky))) == {"fail"}
  enter = line(
    300,
    "day-close",
    "queue_orchestrator day_close stage_enter day=2026-11-01 stage=seal",
  )
  assert sev(run(cid, make_ctx([*sticky, enter]))) == {"info"}
  assert sev(run(cid, make_ctx(sticky[:2], end=LONG))) == {"skipped"}


REAL_CENSUS = (
  "queue_orchestrator census ingest=3/0 discover=1/0 append=1711/323"
  " day_close={dc} total_ingested=13148 total_completed=13148"
  " busy=ingest,append,discover,day_close codon_slot_occ=3/64 uptime_s=66"
  " census_gap_s=- total_day_complete=0 total_tar_delete=0"
  " total_dead_letter=0 total_gate_skip=4 total_ingest_handoff=2"
  " coord_idle_s=ingest:1,append:0,day_close:12 dc_stage=- dead_letter=0/0"
)
# The status line carries no append=/discover=/day_close=/busy=/fill_block=.
REAL_STATUS = (
  "queue_orchestrator status ingest_hot=8/0 ingest_catchup=0/0"
  " append_q_delta=97 oldest_day=2026-11-25 oldest_age_s=502698"
  " days_open=36 days_seal_quiet=30 open_tar=36 dual_tar_zst=2 tar_gz=5"
)


def real_window(dc: str = "2/36", until: int = 600) -> list[str]:
  """Census every 60 s and status every 600 s, shaped like a real log."""
  role = "reconstruct-coordinator"
  out = [boot()]
  for t in range(10, until + 11, 60):
    out.append(line(t, role, REAL_CENSUS.format(dc=dc)))
    if t % 600 == 10:
      out.append(line(t + 1, role, REAL_STATUS))
  return out


def test_stall_day_close_pre_stage_reads_census_day_close():
  """Regression: day_close= is on the census line only, not the status.

  The check read ``day_close=`` from the status line, so on a real
  log it was always skipped and never caught the stall.
  """
  cid = "SYNC-STALL-DAY-CLOSE-PRE-STAGE"
  stuck = real_window()
  assert sev(run(cid, make_ctx(stuck))) == {"fail"}
  enter = line(
    400,
    "day-close",
    "queue_orchestrator day_close stage_enter day=2026-11-01 stage=seal",
  )
  assert sev(run(cid, make_ctx([*stuck, enter]))) == {"info"}
  assert sev(run(cid, make_ctx(real_window(dc="1/36")))) == {"info"}
  assert sev(run(cid, make_ctx(real_window(dc="2/0")))) == {"info"}
  short = real_window(until=60)
  assert sev(run(cid, make_ctx(short, end=LONG))) == {"skipped"}


def _dc(t: float, msg: str) -> str:
  return line(t, "day-close", f"queue_orchestrator day_close {msg}")


def _busy(t: float, day: str) -> str:
  return _dc(
    t,
    f"stage_exit day={day} stage=seal result=yielded reason=seal_slot_busy",
  )


def _seal(t: float, day: str, reason: str = "") -> list[str]:
  return [
    _dc(t, f"stage_enter day={day} stage=seal"),
    _dc(t + 5, f"stage_exit day={day} stage=seal result=ok reason={reason}"),
  ]


def test_stall_seal_slot_order():
  """hpcperfstats02 2026-12-04: 2026-10-19 was refused a seal slot 46 times
  while newer days sealed; a newer day that seals while an older day waits
  fails."""
  cid = "SYNC-STALL-SEAL-SLOT-ORDER"
  old, new = "2026-10-19", "2026-11-12"
  overtaken = [boot(), _busy(10, old), *_seal(20, new), _busy(400, old)]
  out = run(cid, make_ctx(overtaken))
  assert sev(out) == {"fail"}
  assert out[0].id == f"{cid}-{new}"
  restored = [
    boot(),
    _busy(10, old),
    _dc(20, f"stage_enter day={new} stage=seal ahead=restored"),
    _dc(25, f"stage_exit day={new} stage=seal result=ok reason=x"),
    _busy(400, old),
  ]
  assert sev(run(cid, make_ctx(restored))) == {"info"}
  in_order = [boot(), _busy(10, new), *_seal(20, old), _busy(400, new)]
  assert sev(run(cid, make_ctx(in_order))) == {"info"}
  deferred = [
    boot(),
    _busy(10, old),
    *_seal(20, new, reason="deferred_raw_not_in_tar"),
    _busy(400, old),
  ]
  assert sev(run(cid, make_ctx(deferred))) == {"info"}
  other_exit = _dc(
    15, f"stage_exit day={old} stage=wait_on_ingest result=yielded"
  )
  ended = [boot(), _busy(10, old), other_exit, *_seal(20, new), _busy(400, old)]
  assert sev(run(cid, make_ctx(ended))) == {"n/a"}
  restarted = [
    boot(),
    _busy(10, old),
    boot(15),
    *_seal(20, new),
    _busy(400, old),
  ]
  assert sev(run(cid, make_ctx(restarted))) == {"n/a"}
  assert sev(run(cid, make_ctx([boot(), *_seal(20, new)]))) == {"n/a"}


def test_stall_discover():
  cid = "SYNC-STALL-DISCOVER"
  busy = census(1, busy="discover")
  seen = line(2, "discover-bg", "queue_orchestrator discover seen=5 ingest=1")
  assert sev(run(cid, make_ctx([busy, seen]))) == {"info"}
  assert sev(run(cid, make_ctx([busy, seen], end=BASE + 7200))) == {"fail"}
  other = make_ctx([census(1, busy="append")], end=BASE + 7200)
  assert sev(run(cid, other)) == {"info"}
  assert sev(run(cid, make_ctx([]))) == {"skipped"}


def test_stall_discover_counts_walk_progress_lines_as_liveness():
  """hpcperfstats01 2026-12-21: a whole-archive walk (215,022 files) ran
  ~75 min between ``discover seen=`` lines while it printed ``progress``
  lines with ``discover=`` / ``skip_complete=`` every ~10 min."""
  cid = "SYNC-STALL-DISCOVER"
  busy = census(1, busy="discover")
  seen = line(2, "discover-bg", "queue_orchestrator discover seen=5 ingest=1")
  coord = "reconstruct-coordinator"
  skip = line(
    3000, coord, "queue_orchestrator progress day=2026-12-10 skip_complete=2"
  )
  disc = line(
    6000,
    coord,
    "queue_orchestrator progress day=2026-12-16 discover=1"
    " skip_complete=27 ingest=1 ingested=1 populate_wait=1",
  )
  assert sev(run(cid, make_ctx([busy, seen, disc], end=BASE + 7200))) == {
    "info"
  }
  assert sev(run(cid, make_ctx([busy, seen, skip], end=BASE + 5000))) == {
    "info"
  }
  reconstruct = line(
    6000,
    coord,
    "queue_orchestrator progress day=2026-11-25 reconstruct_enq=120"
    " incomplete_seen=120",
  )
  stale = make_ctx([busy, seen, reconstruct], end=BASE + 7200)
  assert sev(run(cid, stale)) == {"fail"}


def test_stall_discover_records_its_threshold_margin_without_regrading():
  busy = census(1, busy="discover")
  seen = line(2, "discover-bg", "queue_orchestrator discover seen=5 ingest=1")
  spec = next(s for s in T.CHECKS if s.id == "SYNC-STALL-DISCOVER")
  for end, want in ((None, "info"), (BASE + 7200, "fail")):
    c = make_ctx([busy, seen], end=end)
    graded, margin = run_checks(c, [spec], PROFILE)
    assert (graded.id, graded.severity) == ("SYNC-STALL-DISCOVER", want)
    assert margin.id == "SYNC-STALL-DISCOVER-MARGIN-DISCOVER-STALL-S"
    assert margin.tags == ["threshold-margin"]
    assert margin.expected == C.DISCOVER_STALL_S
    assert margin.actual == c.end - (BASE + 2)


def test_stall_rss_hold():
  cid = "SYNC-STALL-RSS-HOLD"
  hold = "queue_orchestrator rss_hold rss_mib=9 limit_mib=8 inflight=0"
  bad = [line(t, "ingest-coordinator", hold) for t in (0, 500, 1000)]
  assert sev(run(cid, make_ctx(bad))) == {"fail"}
  release = line(
    1100, "ingest-coordinator", "queue_orchestrator rss_release x=1"
  )
  assert sev(run(cid, make_ctx([*bad, release]))) == {"info"}
  assert sev(run(cid, make_ctx(bad[:2]))) == {"info"}


def test_stall_codon_slots():
  cid = "SYNC-STALL-CODON-SLOTS"
  full = [census(300 * i, codon_slot_occ="64/64") for i in range(5)]
  assert sev(run(cid, make_ctx(full))) == {"fail"}
  ok = [
    census(300 * i, codon_slot_occ="64/64", total_completed=i) for i in range(5)
  ]
  assert sev(run(cid, make_ctx(ok))) == {"info"}
  assert sev(run(cid, make_ctx([status(1)]))) == {"skipped"}


def test_stall_progress():
  cid = "SYNC-STALL-PROGRESS"
  stuck = line(
    1,
    "worker:ingest",
    "progress stage=zstd_decompress path=/d/x.tar.decomp.tmp"
    " advancing=false idle_s=900.0 metric=bytes",
  )
  out = run(cid, make_ctx([stuck]))
  assert out[0].id == "SYNC-STALL-PROGRESS-ZSTD-DECOMPRESS"
  assert out[0].covers == ["role:daily-tar-restore-renew"]
  moving = stuck.replace("advancing=false idle_s=900.0", "advancing=true")
  assert sev(run(cid, make_ctx([stuck, moving]))) == {"info"}
  blip = stuck.replace("idle_s=900.0", "idle_s=31.0")
  assert sev(run(cid, make_ctx([blip]))) == {"info"}


@pytest.mark.parametrize(
  ("cid", "msg"),
  [
    ("SYNC-FORBIDDEN-DB-LOCK-WAIT", "DB lock wait 3.0s"),
    (
      "SYNC-FORBIDDEN-WRITE-STAGE-STATEMENT-TIMEOUT",
      "canceling statement due to statement timeout CONTEXT: COPY"
      " host_data_ingest_stage, line 1",
    ),
  ],
)
def test_forbidden_any(cid, msg):
  assert sev(run(cid, make_ctx([line(1, "ingest-pool", msg)]))) == {"fail"}
  assert sev(run(cid, make_ctx([census(1)]))) == {"info"}


def test_forbidden_already_in_progress_dozens():
  cid = "SYNC-FORBIDDEN-ALREADY-IN-PROGRESS"
  msg = "ERROR: another command is already in progress"
  few = [line(i, "ingest-write-1", msg) for i in range(3)]
  assert sev(run(cid, make_ctx(few))) == {"info"}
  many = [
    line(i, "ingest-write-1", msg) for i in range(C.ALREADY_IN_PROGRESS_DOZENS)
  ]
  assert sev(run(cid, make_ctx(many))) == {"fail"}


def test_forbidden_dead_letter_members_store_growing():
  cid = "SYNC-FORBIDDEN-DEAD-LETTER-MEMBERS-STORE"
  dl = line(
    1,
    "ingest-coordinator",
    "queue_orchestrator dead_letter kind=ingest identity=/a/y attempt=5"
    " reason=ArchiveMembersStoreUnavailableError cycle=0 readmit_at=None",
  )
  assert sev(run(cid, make_ctx([dl]))) == {"info"}
  assert sev(run(cid, make_ctx([dl], tier="t1"))) == {"fail"}
  assert sev(run(cid, make_ctx([census(1)], tier="t1"))) == {"info"}


def test_forbidden_dual_zstd_restore_from_facts():
  cid = "SYNC-FORBIDDEN-DUAL-ZSTD-RESTORE"

  def facts(n: int) -> dict:
    return {
      "zstd_restores": {"processes": [], "restores_by_day": {"2026-11-04": n}}
    }

  assert sev(run(cid, make_ctx(facts=facts(2)))) == {"fail"}
  assert sev(run(cid, make_ctx(facts=facts(1)))) == {"info"}
  assert sev(run(cid, make_ctx(facts=None))) == {"skipped"}


def test_invariants_get_previous_facts_and_census_context():
  out = run("SYNC-INVARIANT", make_ctx([census(1)], facts=None))
  assert "SYNC-INVARIANT-TWO-RESTORES" in {f.id for f in out}
  ctx = make_ctx([census(1, busy="append"), census(61, append="1/1")])
  assert ctx.busy_kinds == frozenset() and ctx.queues_changing is True
  busy = make_ctx([census(1, busy="append,discover")]).busy_kinds
  assert busy == {"append", "discover"}


def test_invariants_get_the_age_of_an_advancing_seal_only(monkeypatch):
  seen = []
  monkeypatch.setattr(T, "check_invariants", lambda f, c: seen.append(c))
  seal = census(1, dc_stage="2026-11-21:seal:9779:28")
  verify = census(1, dc_stage="2026-11-21:verify:600:28")
  for lines in ([seal], [verify], [census(1, dc_stage="-")]):
    T.check_invariant_set(make_ctx(lines))
  got = [(c.running_day, c.running_seal_age) for c in seen]
  assert got == [("2026-11-21", 9779.0), ("2026-11-21", None), (None, None)]


def test_job_store_stale_judges_queue_change_after_the_snapshot():
  stale = "SYNC-INVARIANT-JOB-STORE-STALE"
  lines = [census(1), census(61, discover="1/0")]
  lines += [census(t, discover="1/0") for t in (121, 181, 241)]
  facts = {"job_store": {"present": True, "mtime": BASE + 66, "age_s": 237.0}}
  quiet = run("SYNC-INVARIANT", make_ctx(lines, facts=facts))
  assert sev(quiet, stale) == {"info"}
  moved = lines[:3] + [census(t, discover="2/0") for t in (181, 241)]
  out = run("SYNC-INVARIANT", make_ctx(moved, facts=facts))
  assert sev(out, stale) == {"fail"}


def test_indicators_absent():
  cid = "SYNC-INDICATORS-ABSENT"
  out = run(cid, make_ctx([census(1)]))
  assert sev(out) == {"info"} and "E3" in out[0].message
  synthetic = make_ctx(fixture_lines("synthetic_indicators.log"))
  assert run(cid, synthetic)[0].message == "all expected indicators present"
  assert synthetic.indicators == dict.fromkeys(
    ("E1", "E2", "E3", "E4", "E7"), True
  )


def test_synthetic_indicator_fixture_uses_e_paths():
  lines = fixture_lines("synthetic_indicators.log")
  ctx = make_ctx(lines, web_build="v572-240")
  for cid in (
    "SYNC-T0-BOOT-READY",
    "SYNC-T0-PREVIOUS-EXIT",
    "SYNC-T0-JOB-STORE",
    "SYNC-DEPLOY-SKEW",
  ):
    assert sev(run(cid, ctx)) == {"info"}, cid
  failing = {f.id for f in run("SYNC-PERSIST", ctx) if f.severity == "fail"}
  assert "SYNC-PERSIST-FILE-COMPLETE-MARK" in failing
  kinds = {
    f.actual["kind"]
    for f in run("SYNC-OPERATOR-ACTION", make_ctx(lines, tier="t1"))
  }
  assert kinds == {
    "dead_letter_terminal",
    "reverify_exhausted",
    "operator_restore_needed",
    "legacy_gz_kept",
  }


STATUS_CHECKS = (
  ("SYNC-STALL-HOT-BAND-STARVATION", "t0"),
  ("SYNC-STALL-DAY-CLOSE-PRE-STAGE", "t0"),
  ("SYNC-T1-HOT-BAND", "t1"),
)


@pytest.mark.parametrize(("cid", "tier"), STATUS_CHECKS)
def test_short_window_one_status_line_is_na(cid, tier):
  """Regression: a T0 window holds one status line, so need-2 was skipped.

  T0 captures about 15 min after StartedAt and ``queue_orchestrator
  status`` comes every ``STATUS_INTERVAL_S``, so one status line is the
  normal shape there; ``skipped`` made every clean T0 exit 1.
  """
  one = [
    boot(),
    status(60, ingest_hot="0/40", ingest_catchup="6/0", day_close="2/30"),
  ]
  short = run(cid, make_ctx(one, tier=tier, end=BASE + 900))
  assert sev(short) == {"n/a"}
  assert short[0].message == (
    "window 895s since boot_ready shorter than two status intervals"
    " plus one of slack"
  )
  # A window that should hold two status lines but has one is a real gap.
  long = run(cid, make_ctx(one, tier=tier, end=LONG))
  assert sev(long) == {"skipped"}


@pytest.mark.parametrize(("cid", "tier"), STATUS_CHECKS[:2])
def test_too_few_measures_from_boot_ready_not_started_at(cid, tier):
  """Regression: hpcperfstats02 T0 skipped with "1 status lines, need 2".

  The first status line comes one ``STATUS_INTERVAL_S`` after the progress
  state starts, which is after migrations, the startup scan and
  ``boot_ready``; a window two intervals past StartedAt but short of that
  past ``boot_ready`` cannot hold two lines.
  """
  lines = [
    boot(t=400),
    status(1000, ingest_hot="0/40", ingest_catchup="6/0", day_close="2/30"),
  ]
  out = run(cid, make_ctx(lines, tier=tier, end=BASE + 1300))
  assert sev(out) == {"n/a"}
  assert out[0].message.startswith("window 900s since boot_ready")
  # Two intervals plus slack past boot_ready is a real gap.
  late = run(cid, make_ctx(lines, tier=tier, end=BASE + 400 + 1800))
  assert sev(late) == {"skipped"}


def test_short_window_no_status_line_is_na():
  cid = "SYNC-STALL-ORPHAN-INFLIGHT"
  assert sev(run(cid, make_ctx([census(1)], end=BASE + 300))) == {"n/a"}
  assert sev(run(cid, make_ctx([census(1)], end=LONG))) == {"skipped"}


@pytest.mark.parametrize(
  "cid", ["SYNC-T0-COMPLETED-RISING", "SYNC-STALL-COMPLETION-RATE"]
)
def test_short_window_few_census_lines_is_na(cid):
  few = [census(60 * i, ingest="8/90") for i in range(2)]
  assert sev(run(cid, make_ctx(few, end=BASE + 120))) == {"n/a"}
  assert sev(run(cid, make_ctx(few, end=BASE + 3600))) == {"skipped"}


def test_status_and_census_intervals_mirror_the_code():
  from hpcperfstats.dbload.lib import (
    sync_timedb_progress_report as progress,
    sync_timedb_queue_orchestrator as qo,
  )

  assert progress.PROGRESS_REPORT_INTERVAL_S == C.STATUS_INTERVAL_S
  assert qo.CENSUS_LOG_INTERVAL_S == C.CENSUS_INTERVAL_S


def test_space_forecast_limits_and_alert_kinds_mirror_the_code():
  from sync_smoke import tiers

  from hpcperfstats.dbload.lib import archive_space_forecast as fc

  assert fc.LOSS_ALERT_S == C.SPACE_LOSS_FAIL_H * 3600
  assert fc.SEALED_ALERT_DAYS == C.SPACE_SEALED_FULL_WARN_DAYS
  assert fc.ARCHIVE_SPACE_ALERT_KINDS == tiers.SPACE_ALERT_KINDS


SEAL_GUARD = (
  "WARNING seal guard: tar lacks existing zst members missing_members=3"
  " sample=h1/1767225600 zst=/d/2026-11-01.tar.zst -> reconcile_merge"
)


def test_seal_guard_merge_followed_by_reconcile_ok_is_info():
  cid = "SYNC-SEAL-GUARD-MERGE"
  ok = [
    line(1, "day-close", SEAL_GUARD),
    line(
      60,
      "day-close",
      "queue_orchestrator day_close stage_exit day=2026-11-01"
      " stage=reconcile_merge result=ok",
    ),
  ]
  out = run(cid, make_ctx(ok, tier="t1"))
  assert sev(out) == {"info"}
  # The guard line is graded here, not as a component WARN.
  assert not [
    f for f in run("SYNC-COMPONENT-ERROR", make_ctx(ok)) if f.severity != "info"
  ]


def test_seal_guard_merge_without_reconcile_ok_warns():
  cid = "SYNC-SEAL-GUARD-MERGE"
  other_day = line(
    60,
    "day-close",
    "queue_orchestrator day_close stage_exit day=2026-11-02"
    " stage=reconcile_merge result=ok",
  )
  yielded = line(
    61,
    "day-close",
    "queue_orchestrator day_close stage_exit day=2026-11-01"
    " stage=reconcile_merge result=yielded reason=seal_slot_busy",
  )
  bad = [line(1, "day-close", SEAL_GUARD), other_day, yielded]
  out = run(cid, make_ctx(bad, tier="t1"))
  assert sev(out) == {"warn"} and "2026-11-01" in out[0].message
  assert sev(run(cid, make_ctx([census(1)], tier="t1"))) == {"n/a"}


def _stage_exit(sec, stage, result, reason="", day="2026-11-01"):
  tail = f" reason={reason}" if reason else ""
  return line(
    sec,
    "day-close",
    f"queue_orchestrator day_close stage_exit day={day} stage={stage}"
    f" result={result}{tail}",
  )


def test_seal_ok_then_failed_parity_is_flagged():
  cid = "SYNC-SEAL-FALSE-OK"
  once = [
    _stage_exit(1, "seal", "ok"),
    _stage_exit(2, "post_seal_verify", "fail", "verify_false"),
  ]
  assert sev(run(cid, make_ctx(once, tier="t1"))) == {"warn"}
  twice = [
    *once,
    _stage_exit(60, "seal", "ok"),
    _stage_exit(61, "post_seal_verify", "fail", "verify_false"),
  ]
  out = run(cid, make_ctx(twice, tier="t1"))
  assert sev(out) == {"fail"} and "2026-11-01" in out[0].message


def test_merge_ok_then_seal_guard_is_flagged():
  cid = "SYNC-SEAL-FALSE-OK"
  bad = [
    _stage_exit(1, "reconcile_merge", "ok"),
    _stage_exit(2, "seal", "yielded", "seal_guard_merge"),
  ]
  assert sev(run(cid, make_ctx(bad, tier="t1"))) == {"warn"}


def test_deferred_seal_and_healthy_days_are_not_false_oks():
  cid = "SYNC-SEAL-FALSE-OK"
  good = [
    _stage_exit(1, "seal", "ok", "deferred_raw_not_in_tar"),
    _stage_exit(2, "post_seal_verify", "fail", "verify_false"),
    _stage_exit(3, "reconcile_merge", "ok", day="2026-11-02"),
    _stage_exit(4, "seal", "ok", day="2026-11-02"),
    _stage_exit(5, "post_seal_verify", "ok", day="2026-11-02"),
    _stage_exit(6, "seal", "yielded", "seal_guard_merge", day="2026-11-02"),
  ]
  assert sev(run(cid, make_ctx(good, tier="t1"))) == {"info"}


def test_zst_exceeds_tar_reports_sums_and_colliding_names():
  cid = "SYNC-SEAL-REFUSED"
  rows = [
    line(
      1,
      "archive-seal",
      "WARN: tar member key collision tar=/d/2026-11-01.tar key=h/1"
      " names=['a/h/1', 'b/h/1']",
    ),
    line(
      2,
      "archive-seal",
      "Seal refused: existing zst byte sum exceeds tar (zst=20 tar=10):"
      " /d/2026-11-01.tar.zst",
    ),
  ]
  [f] = run(cid, make_ctx(rows, tier="t1"))
  assert f.severity == "warn"
  assert f.actual["2026-11-01"]["zst_bytes"] == 20
  assert f.actual["2026-11-01"]["tar_bytes"] == 10
  assert "a/h/1" in f.actual["2026-11-01"]["collisions"][0]
  assert sev(run(cid, make_ctx([], tier="t1"))) == {"info"}


def test_smaller_copy_append_warns():
  cid = "SYNC-APPEND-SMALLER-COPY"
  bad = line(
    1,
    "archive-pool",
    "WARNING archive append adds a smaller copy archive=/d/2026-11-01.tar"
    " member=h/1 raw_size=5 archived_size=9",
  )
  assert sev(run(cid, make_ctx([bad], tier="t1"))) == {"warn"}
  assert sev(run(cid, make_ctx([], tier="t1"))) == {"info"}


def test_held_files_warn_and_need_their_facts_section():
  cid = "SYNC-HELD-FILES"
  row = {"path": "/a/h/1", "day": "2026-11-01", "first_recorded_at": BASE}
  facts = {
    "collected_at": BASE + 7200,
    "stuck_days": {"held_files": [row], "held_files_truncated": 0},
  }
  [f] = run(cid, make_ctx([], tier="t1", facts=facts))
  assert f.severity == "warn" and f.actual[0]["held_h"] == 2.0
  facts["stuck_days"]["held_files"] = []
  assert sev(run(cid, make_ctx([], tier="t1", facts=facts))) == {"info"}
  assert sev(run(cid, make_ctx([], tier="t1"))) == {"skipped"}

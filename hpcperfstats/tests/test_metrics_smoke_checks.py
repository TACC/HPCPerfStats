"""metrics_smoke checks: a pass and a fail per check, calibration faults.

Logs are built line by line in the ``[update_metrics:<role>]`` shape the
pipeline writes, census lines in the ``_ProcessCensus`` group format. The
calibration regressions feed the shapes pasted from the hpcperfstats01-04
capture (2026-12-05); every update_metrics fault those pastes showed must
fail the smoke.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

import hpcperfstats.tests.sync_smoke_import  # noqa: F401

# isort: off
# metrics_smoke resolves only after sync_smoke_import put it on sys.path.
from smoke_core.checks import run_checks
from smoke_core.logparse import parse_lines
from smoke_core.registry import TOO_EARLY_TAG
from metrics_smoke import checks as K, components as C
from metrics_smoke.profile import PROFILE
# isort: on

BASE = datetime(2026, 12, 4, 18, 7, tzinfo=UTC).timestamp()
HOUR = 3600.0
ROLLOVER_LINE = (
  "metrics scheduler: window_rollover today=2026-12-05"
  " old_end=2026-12-04 new_end=2026-12-05"
)
BOOT_AT = 90.0
CONTRACT = 19
BOOT = (
  "update_metrics boot_ready pid=7 process_id=ab build=v1 abi=cp314t gil=0"
  f" mode=continuous contract={CONTRACT} codon=enabled codon_required=1"
  " pool=32 workers=32 days=7 backfill=on memory_budget_gib=60.0"
  " previous_exit=clean exit_code=143 exit_reason=shutdown drain_s=1.000"
  " stall_reason=- stall_detail=-"
)
CRASHED = BOOT.replace("previous_exit=clean", "previous_exit=crashed")
ROLES = (*C.REQUIRED_ROLES, *C.POOL_ROLES)
FAIL_ROW = (
  "batch_exc:0,per_jid:0,worker:31,persist:0,prewarm:0,failing:31,"
  "daily:0,backoff_skips:0"
)


def iso(sec: float) -> str:
  return datetime.fromtimestamp(BASE + sec, tz=UTC).strftime(
    "%Y-%m-%dT%H:%M:%SZ"
  )


def ln(sec: float, msg: str, role: str = "main") -> str:
  return f"{iso(sec)} [update_metrics:{role}] {msg}"


def census(sec: float, done: int = 0, **kw: object) -> str:
  """One census line ``sec`` after BASE; ``kw`` replaces (None drops) tokens."""
  tokens: dict[str, object] = {
    "jobs": f"done_1h:10,done:{done},ok:{done},attempted:{done}",
    "queue": "ready:2,enq:50,deq:48,inflight:4",
    "strict": "batch:8,calls:10,timeouts:0,avg_ms:3.00",
    "deferred": "q:0,due:0,quar:0",
    "batch": "phase:compute,done:3/8,age_s:30.0,idle_s:5.0,total:4",
    "fail": FAIL_ROW.replace(":31", ":0"),
    "prewarm": "backlog:0,oldest_s:10.0,backpressure:0,inline:0",
    "pub_ef": "degraded:0,exc:0,watchdog:0,pending:0",
    "mem_gib": "handoff:1.0,rss:20.0,est:5.0,meas:4.0,budget:60.0",
    "gc": "n:100,pause_s:1.00",
    "backfill": (
      "v:19,slots:2/6,queued:3,done:100,skipped:0,partial:0,failed_final:0"
    ),
    "backfill_db(hourly)": (
      "dirty:5,stale:1000,awaiting:0,partial_final:0,cursor:2026-08-01"
    ),
    "uptime_s": int(sec - BOOT_AT),
    "census_gap_s": "60.0",
    "contract": CONTRACT,
    "pass": "n:3,age_s:100,state:running,listing:open",
    "idle_s": "producer:5,rescan:10,pub_ef:100",
    "phaseb": "days_due:0,last_age_s:300,listed:10",
    "brake": "off",
    "ready_oldest_s": 5,
    "pub_ef_age_s": 300,
    "totals": (
      f"done:{done},failed:0,prewarm_failed:0,gate_failed:0,"
      "partial_final:0,stall_exit:0,prewarm_worker_replaced:0"
    ),
  }
  tokens.update(kw)
  body = " ".join(f"{k}={v}" for k, v in tokens.items() if v is not None)
  return ln(sec, f"metrics census {body}", "census")


def censuses(start: float, end: float, done0: int = 0, **kw) -> list[str]:
  """Census lines every interval with ``done`` rising by 5 per line."""
  out, sec, done = [], start, done0
  while sec < end:
    out.append(census(sec, done, **kw))
    sec, done = sec + C.CENSUS_INTERVAL_S, done + 5
  return out


PYTHON_ABI = (
  "python_abi executable=/opt/python3.14t/bin/python Py_GIL_DISABLED=1"
  " sys._is_gil_enabled=false psycopg_impl=c"
)


def boot_lines(at: float = BOOT_AT, boot: str = BOOT) -> list[str]:
  return [
    ln(at, PYTHON_ABI),
    ln(at, "update_metrics thread_start role=main"),
    ln(
      at, "Metrics absolute pool effective_cores=64 metrics_pool_processes=32"
    ),
    ln(at, boot),
    ln(at, f"metrics scheduler: memory budget bytes={60 * 2**30} base=1 pct=1"),
    *(
      ln(at + 1, f"update_metrics thread_start role={r}", r)
      for r in ROLES
      if r != "main"
    ),
    ln(at + 2, "Candidate iterators ready for 7 day(s); first keyset"),
    ln(at + 3, "performance rank: reconcile lap 2 done rewritten_total=9"),
  ]


def healthy_t0() -> list[str]:
  return [*boot_lines(), *censuses(150.0, HOUR)]


def gpu_rows(now: float, **kw: object) -> dict:
  """``nvidia_gpu_flops_rows`` of a collection at ``now``: 8 GPUs, none short.

  The window is the collector's: it ends 15 minutes before ``now`` and
  spans the hour before that.
  """
  sec = {
    "window_start": iso(now - 4500).replace("Z", "+00:00"),
    "window_end": iso(now - 900).replace("Z", "+00:00"),
    "devices": 8,
    "with_flops": 8,
    "short": 0,
    "missing_rows": 0,
    "examples": [],
  }
  sec.update(kw)
  return sec


def opa_rows(now: float, **kw: object) -> dict:
  """``opa_traffic`` of a collection at ``now``: 6 ports, all counting."""
  sec = {
    "window_start": iso(now - 4500).replace("Z", "+00:00"),
    "window_end": iso(now - 900).replace("Z", "+00:00"),
    "event": "port_xmit_data",
    "ports": 6,
    "rows": 36,
    "sentinel_rows": 0,
    "counting": 6,
    "flat_zero": 0,
    "sentinel_only": 0,
    "flat_zero_examples": [],
    "sentinel_only_examples": [],
  }
  sec.update(kw)
  return sec


POWER_METRICS = (
  "cpu_gflop_per_wh",
  "gpu_gflop_per_wh",
  "node_gflop_per_wh",
  "cpu_energy_wh",
  "gpu_energy_wh",
  "gpu_clock_reasons_or",
  "gpu_thr_sw_power_cap_pct",
  "gpu_thr_hw_slowdown_pct",
  "gpu_thr_sw_thermal_pct",
  "gpu_thr_hw_thermal_pct",
  "gpu_thr_hw_power_brake_pct",
  "gpu_pcie_replays",
  "cpu_flop_peak_pct",
)


def power(jobs: int = 40, neither: dict | None = None, **kw: object) -> dict:
  """``power_metrics`` facts: ``jobs`` jobs at contract 20, all stored.

  Each metric has a value on 30 jobs and a reason on the rest, minus the
  ``neither`` count named for it.
  """
  neither = neither or {}
  sec = {
    "contract": 20,
    "limit": 500,
    "jobs": jobs,
    "metrics": {
      m: {
        "with_value": min(30, jobs),
        "with_reason": max(0, jobs - 30) - neither.get(m, 0),
        "neither": neither.get(m, 0),
      }
      for m in POWER_METRICS
    },
    "node_expected": min(30, jobs),
    "node_missing": 0,
    "node_missing_example": None,
    "cpu_expected": min(35, jobs),
    "cpu_with_value": min(30, jobs),
  }
  sec.update(kw)
  return sec


def facts(
  *,
  now: float = HOUR,
  null: int = 500,
  cursor_at: str = "2026-12-04T19:00:00+00:00",
  **sections: object,
) -> dict:
  """A collector document with healthy sections; ``sections`` replace."""
  doc = {
    "schema_version": 1,
    "collected_at": BASE + now,
    "config": {"contract_version": CONTRACT},
    "fresh_coverage": {
      "jobs": 100,
      "with_version": 98,
      "gate_failed": 1,
      "gate_no_telemetry": 0,
      "at_contract": 98,
      "above_contract": 0,
      "min_version": CONTRACT,
      "max_version": CONTRACT,
    },
    "backfill": {
      "cap": 100000,
      "null": {"n": null, "capped": False},
      "below_contract": {"n": 100, "capped": False},
      "dirty": {"n": 5, "oldest": iso(now - HOUR).replace("Z", "+00:00")},
      "estimate": {
        "reltuples": 1000000,
        "null_frac": null / 1e6,
        "most_common_vals": None,
        "most_common_freqs": None,
      },
    },
    "failed_final": {"n_jobs": 0},
    "partial_final": {"fresh_window": 2, "backfill_before_quiescence": 0},
    "artifacts": {
      "jobs": 100,
      "gate_failed": 1,
      "done": 98,
      "done_with_plot": 98,
      "done_with_detail": 98,
    },
    "backfill_cursor": {
      "present": True,
      "value": {"end_time": "2026-08-01", "jid": "1", "version": CONTRACT},
      "updated_at": cursor_at,
    },
    "nvidia_gpu_flops_rows": gpu_rows(now),
    "opa_traffic": opa_rows(now),
    "power_metrics": power(),
    "late_rows": {"jobs": 40, "late": []},
    "last_exit": {
      "present": True,
      "mtime": BASE,
      "size": 100,
      "record": {"state": "running", "process_id": "ab", "pid": 7},
      "invalid": None,
    },
    "errors": [],
  }
  doc.update(sections)
  return doc


def ctx(
  lines: list[str],
  *,
  tier: str = "t0",
  end: float = HOUR,
  facts_doc: dict | None = None,
  **kw: object,
) -> K.TierContext:
  records = parse_lines(lines, PROFILE.line_signatures)
  kw.setdefault("log_first", records[0].ts.timestamp() if records else None)
  return K.TierContext(
    tier, records, facts_doc or facts(now=end), BASE, BASE + end, **kw
  )


def later(lines: list[str], tier: str = "t1", **kw: object) -> K.TierContext:
  """A T1/T2 window HOUR..2*HOUR after a healthy T0 (no restart)."""
  prev_tokens = ctx([census(HOUR - 30, 600)]).census[-1].tokens
  kw.setdefault(
    "prev_summary",
    {
      "boot": ctx([ln(BOOT_AT, BOOT)]).boot,
      "telemetry": True,
      "mode": "continuous",
      "last_census": {"ts": BASE + HOUR - 30, "tokens": prev_tokens},
      "rollovers": [],
    },
  )
  kw.setdefault("prev_facts", facts(null=700, cursor_at="2026-12-04T18:30Z"))
  kw.setdefault("prev_capture_end", BASE + HOUR)
  kw.setdefault("facts_doc", facts(now=2 * HOUR))
  return ctx(lines, tier=tier, end=2 * HOUR, **kw)


def healthy_later(tier: str = "t1") -> K.TierContext:
  return later(
    [
      *censuses(HOUR + 30, 2 * HOUR, 605),
      ln(HOUR + 40, "performance rank: reconcile lap 3 done rewritten_total=9"),
    ],
    tier,
  )


def dirty_facts(days: int) -> dict:
  doc = facts(now=2 * HOUR)
  oldest = datetime.fromtimestamp(BASE + 2 * HOUR - days * 86400, tz=UTC)
  doc["backfill"]["dirty"] = {"n": 510, "oldest": oldest.isoformat()}
  return doc


def coverage(
  with_version: int,
  jobs: int,
  above: int | None = 0,
  gate_failed: int | None = 0,
  no_telemetry: int | None = 0,
) -> dict:
  return facts(
    fresh_coverage={
      "jobs": jobs,
      "with_version": with_version,
      "gate_failed": gate_failed,
      "gate_no_telemetry": no_telemetry,
      "at_contract": with_version,
      "above_contract": above,
      "min_version": 18,
      "max_version": 18,
    }
  )


def run(check_id: str, c: K.TierContext):
  spec = next(s for s in K.CHECKS if s.id == check_id)
  findings = spec.fn(c)
  assert [f.id for f in findings] == [check_id]
  return findings[0]


def sev(check_id: str, c: K.TierContext) -> str:
  return run(check_id, c).severity


@pytest.mark.parametrize("spec", K.CHECKS, ids=lambda s: s.id)
def test_healthy_run_passes_every_check(spec):
  c = ctx(healthy_t0()) if "t0" in spec.tiers else healthy_later(spec.tiers[-1])
  f = run(spec.id, c)
  assert f.severity in ("info", "n/a"), (f.severity, f.message)


def test_healthy_t0_grades_every_t0_check_as_a_pass():
  c0 = ctx(healthy_t0())
  na = [s.id for s in K.CHECKS if "t0" in s.tiers and sev(s.id, c0) != "info"]
  assert na == []


# One failing (or, for degraded-not-broken signals, warning) window per check.
CASES: dict[str, tuple[str, Callable[[], K.TierContext]]] = {
  "METRICS-LOG-WINDOW": ("warn", lambda: ctx([census(1000, 1)])),
  "METRICS-TELEMETRY": (
    "warn",
    lambda: ctx([census(150, 1, uptime_s=None, totals=None)] * 2),
  ),
  "METRICS-T0-BOOT-READY": ("fail", lambda: ctx(censuses(150.0, HOUR))),
  "METRICS-T0-PREVIOUS-EXIT": ("fail", lambda: ctx(boot_lines(boot=CRASHED))),
  "METRICS-T0-BOOT-CONFIG": (
    "fail",
    lambda: ctx(boot_lines(boot=BOOT.replace("pool=32", "pool=8"))),
  ),
  "METRICS-T0-ROLES": (
    "fail",
    lambda: ctx(
      [x for x in healthy_t0() if "role=readiness-producer" not in x]
    ),
  ),
  "METRICS-CODON": (
    "fail",
    lambda: ctx([ln(10, "codon_metrics status=disabled reason=x required=1")]),
  ),
  "METRICS-T0-PSYCOPG-IMPL": (
    "fail",
    lambda: ctx([ln(10, PYTHON_ABI.replace("impl=c", "impl=python"))]),
  ),
  "METRICS-RESTART": ("fail", lambda: later([ln(HOUR + 10, CRASHED)])),
  "METRICS-LAST-EXIT-RECORD": (
    "fail",
    lambda: ctx(
      healthy_t0(),
      facts_doc=facts(
        last_exit={
          "present": True,
          "mtime": BASE,
          "size": 1,
          "record": {"state": "exited", "process_id": "ab"},
          "invalid": None,
        }
      ),
    ),
  ),
  "METRICS-CENSUS-ALIVE": (
    "fail",
    lambda: ctx([*boot_lines(), census(150, 1), census(900, 2)]),
  ),
  "METRICS-TOTALS-RESET": (
    "fail",
    lambda: later([census(HOUR + 60, 0, uptime_s=4000)]),
  ),
  "METRICS-CENSUS-ERROR": (
    "warn",
    lambda: ctx([census(150, 1, census_error="OperationalError:timeout")]),
  ),
  "METRICS-PASS-CADENCE": (
    "fail",
    lambda: ctx(
      [
        *boot_lines(),
        *censuses(150, HOUR, **{"pass": "n:3,age_s:1,state:idle,listing:-"}),
      ]
    ),
  ),
  "METRICS-LISTING-PROGRESS": (
    "fail",
    lambda: ctx(
      censuses(150, HOUR, **{"pass": "n:0,age_s:-,state:idle,listing:-"})
    ),
  ),
  "METRICS-LISTING-STALL": (
    "fail",
    lambda: ctx(
      [
        census(60.0 * i, 600)
        for i in range(int(C.LISTING_OPEN_FAIL_S / 60) + 5)
      ],
      end=C.LISTING_OPEN_FAIL_S + 600,
    ),
  ),
  "METRICS-LISTING-FAILED": (
    "fail",
    lambda: ctx(
      [
        ln(
          100 + i,
          "metrics scheduler: listing query failed day=2026-12-01; cooling"
          " down 60s: canceling statement due to statement timeout",
        )
        for i in range(C.LISTING_FAILS_PER_DAY_FAIL)
      ]
    ),
  ),
  "METRICS-RESCAN": (
    "fail",
    lambda: ctx([census(150, 1, idle_s="producer:5,rescan:1200,pub_ef:1")]),
  ),
  "METRICS-RESCAN-FAILED": (
    "warn",
    lambda: ctx(
      [
        ln(
          100,
          "metrics scheduler: candidate rescan failed day=2026-12-01"
          " errors_total=3 OperationalError: x",
        )
      ]
    ),
  ),
  "METRICS-PRODUCER": (
    "fail",
    lambda: ctx([census(150, 1, idle_s="producer:1200,rescan:1,pub_ef:1")]),
  ),
  "METRICS-READINESS-DEGRADED": (
    "warn",
    lambda: ctx(
      [
        census(150 + 60 * i, i, deferred=f"q:{i},due:0,quar:{i}")
        for i in range(C.DEFERRED_RISING_LINES + 1)
      ]
    ),
  ),
  "METRICS-ADMISSION": (
    "fail",
    lambda: ctx(censuses(150, HOUR, queue="ready:9,enq:9,deq:0,inflight:0")),
  ),
  "METRICS-COMPUTE": (
    "fail",
    lambda: ctx([census(150 + 60 * i, 7) for i in range(C.COMPLETED_WINDOW)]),
  ),
  "METRICS-FAILING": (
    "fail",
    lambda: ctx(
      [
        census(150 + 60 * i, 0, fail=FAIL_ROW)
        for i in range(C.COMPLETED_WINDOW)
      ]
    ),
  ),
  "METRICS-DB-UNAVAILABLE": (
    "fail",
    lambda: ctx(
      [ln(100, "run_with_db_retry: database unavailable, exiting: x")]
    ),
  ),
  "METRICS-STALL-EXIT": (
    "fail",
    lambda: ctx(
      [
        ln(
          100,
          "metrics scheduler: stall exit triggered (stall_reason=x);"
          " exiting for supervisor restart.",
        )
      ]
    ),
  ),
  "METRICS-FRESH-COVERAGE": (
    "fail",
    lambda: later([], facts_doc=coverage(1, 10)),
  ),
  "METRICS-GATE-FAILED": (
    "fail",
    lambda: later([], facts_doc=coverage(70, 100, gate_failed=25)),
  ),
  "METRICS-PREWARM": (
    "fail",
    lambda: ctx(
      [census(150, 1, prewarm="backlog:3,oldest_s:1200.0,backpressure:0")]
    ),
  ),
  "METRICS-FIRST-LAST-BOUND": (
    "fail",
    lambda: ctx(
      [
        ln(
          100,
          "WARN metrics first_last bisection bound jid=7 host=c1"
          " loop=first steps=256 start=a end=b lo=c hi=d t=e own=True"
          " suppressed_n=0",
          "metrics-pool",
        )
      ]
    ),
  ),
  "METRICS-PREWARM-KILLED": (
    "fail",
    lambda: ctx(_kills(*range(C.PREWARM_KILL_FAIL_JOBS))),
  ),
  "METRICS-ARTIFACTS": (
    "fail",
    lambda: later(
      [],
      facts_doc=facts(
        artifacts={
          "jobs": 100,
          "done": 100,
          "done_with_plot": 50,
          "done_with_detail": 100,
        }
      ),
    ),
  ),
  "METRICS-COMPLETIONS": (
    "fail",
    lambda: ctx(censuses(150, HOUR, jobs="done_1h:0,done:0,ok:0,attempted:0")),
  ),
  "METRICS-PHASE-B": (
    "fail",
    lambda: later(
      [census(HOUR + 60, 600, phaseb="days_due:3,last_age_s:9000,listed:10")]
    ),
  ),
  "METRICS-BACKFILL-PROGRESS": (
    "fail",
    lambda: later(
      censuses(HOUR + 30, 2 * HOUR, 605),
      facts_doc=facts(null=700, now=2 * HOUR),
    ),
  ),
  "METRICS-BACKFILL-SLOTS": (
    "fail",
    lambda: later(
      censuses(
        HOUR + 30,
        2 * HOUR,
        605,
        backfill="v:19,slots:0/6,queued:0,done:0",
      )
    ),
  ),
  "METRICS-BACKFILL-CURSOR": (
    "fail",
    lambda: later(
      [], prev_facts=facts(null=700), facts_doc=facts(null=600, now=2 * HOUR)
    ),
  ),
  "METRICS-BACKFILL-FAILED-FINAL": (
    "fail",
    lambda: ctx(
      [
        ln(
          100,
          "ACTION_REQUIRED kind=backfill_failed_final metrics scheduler:"
          " jid=42 failed 5 times; retrying daily (last=worker x)",
        )
      ]
    ),
  ),
  "METRICS-PARTIAL-FINAL": (
    "fail",
    lambda: later(
      [],
      tier="t2",
      facts_doc=facts(
        partial_final={"fresh_window": 2, "backfill_before_quiescence": 4}
      ),
    ),
  ),
  "METRICS-DIRTY-STALE": ("fail", lambda: later([], facts_doc=dirty_facts(2))),
  "METRICS-LATE-ROWS-UNSTAMPED": (
    "fail",
    lambda: later([], facts_doc=facts(late_rows=late_rows(HOUR))),
  ),
  "METRICS-GPU-FLOPS-ROWS": (
    "fail",
    lambda: later(
      [],
      facts_doc=facts(
        now=2 * HOUR,
        nvidia_gpu_flops_rows=gpu_rows(
          2 * HOUR, short=2, missing_rows=7, examples=["c001 0", "c002 3"]
        ),
      ),
    ),
  ),
  "METRICS-OPA-TRAFFIC-NOT-MEASURED": (
    "fail",
    lambda: ctx(
      [],
      facts_doc=facts(
        opa_traffic=opa_rows(
          HOUR, counting=5, flat_zero=1, flat_zero_examples=["c512-122"]
        )
      ),
    ),
  ),
  "METRICS-POWER-METRICS-STORED": (
    "fail",
    lambda: later(
      [], facts_doc=facts(power_metrics=power(neither={"gpu_pcie_replays": 3}))
    ),
  ),
  "METRICS-PUB-EF": (
    "fail",
    lambda: ctx([*boot_lines(), census(150, 1, pub_ef_age_s=9000)]),
  ),
  "METRICS-PUB-EF-DEGRADED": (
    "fail",
    lambda: ctx(
      [
        ln(
          100,
          "ACTION_REQUIRED kind=pub_ef_degraded metrics scheduler: WARNING"
          " /pub/ EF refresh degraded consecutive=2 degraded_total=2 stats={}",
          "public-ef-refresh",
        )
      ]
    ),
  ),
  "METRICS-ROLLOVER": (
    "fail",
    lambda: later(
      [
        ln(HOUR + 10, ROLLOVER_LINE),
        ln(HOUR + 20, ROLLOVER_LINE),
      ],
      tier="t2",
    ),
  ),
  "METRICS-GC-MEMORY": (
    "warn",
    lambda: ctx([census(1000, 1, gc="n:9,pause_s:200.00")]),
  ),
  "METRICS-PERF-RANK": (
    "warn",
    lambda: ctx(
      [ln(200, "performance rank: jid=42 rank refresh failed, skipped: x")]
    ),
  ),
  "METRICS-ERRORS": (
    "warn",
    lambda: ctx([ln(100, "ERROR something unexpected 42 happened")]),
  ),
}


def _kills(*jids: int) -> list[str]:
  """One ``prewarm worker exceeded`` line per jid, a second apart."""
  return [
    ln(
      100 + i,
      "plot artifact prewarm failed: prewarm worker exceeded 900s"
      f" without progress jid={jid} last=copy_chunk:812 elapsed_s=2400;"
      " killed",
      "metrics-pool",
    )
    for i, jid in enumerate(jids)
  ]


def test_every_check_has_a_failing_case():
  assert set(CASES) == set(K.CHECK_IDS)


@pytest.mark.parametrize("check_id", sorted(CASES))
def test_failing_case(check_id):
  want, build = CASES[check_id]
  f = run(check_id, build())
  assert f.severity == want, f.message


def test_rollover_census_line_is_not_a_second_rollover():
  """T2 2026-12-10 (all hosts): the window census logged with reason
  window_rollover also starts ``window_rollover today=``, so one midnight
  read as two rollovers."""
  census_line = (
    "metrics scheduler: window_rollover today=2026-12-05 00:00:06"
    " window_start=2025-11-29 window_end=2026-12-05 2026-12-05:all"
  )
  c = later(
    [ln(HOUR + 10, ROLLOVER_LINE), ln(HOUR + 11, census_line)], tier="t2"
  )
  f = run("METRICS-ROLLOVER", c)
  assert f.severity == "info", f.message


def test_gc_memory_warns_on_rss_over_budget():
  rss = "handoff:1.0,rss:90.0,est:5.0,meas:4.0,budget:60.0"
  assert sev("METRICS-GC-MEMORY", ctx([census(1000, 1, mem_gib=rss)])) == "warn"


def test_errors_folds_digits_into_one_class():
  c = ctx(
    [ln(100 + i, f"ERROR something unexpected {i} happened") for i in (1, 2)]
  )
  f = run("METRICS-ERRORS", c)
  assert list(f.actual.values()) == [2]


def test_errors_ignores_lines_another_check_grades():
  c = ctx(
    [ln(100, "ERROR run_with_db_retry: database unavailable, exiting: x")]
  )
  assert sev("METRICS-ERRORS", c) == "info"


def test_old_image_without_telemetry_skips_its_checks_but_grades_faults():
  c = ctx(
    [census(150, 1, uptime_s=None, totals=None, fail=FAIL_ROW)]
    * C.COMPLETED_WINDOW
  )
  assert sev("METRICS-TELEMETRY", c) == "warn"
  assert sev("METRICS-T0-ROLES", c) == "skipped"
  assert sev("METRICS-TOTALS-RESET", c) == "skipped"
  assert sev("METRICS-FAILING", c) == "fail"


def test_too_early_t0_is_skipped_tagged_too_early():
  f = run("METRICS-CENSUS-ALIVE", ctx([], end=60.0))
  assert f.severity == "skipped" and TOO_EARLY_TAG in f.tags


def test_strict_date_mode_makes_continuous_checks_na():
  c = ctx([ln(100, "Finished metrics scheduler mode=strict_date: processed=3")])
  assert c.mode == "strict_date"
  f = run("METRICS-PASS-CADENCE", c)
  assert f.severity == "n/a" and "strict_date" in f.message


def test_pass_cadence_idle_samples_with_rising_pass_number_do_not_fail():
  """hpcperfstats04 2026-12-22: passes 14 -> 19 between two idle samples."""
  lines = [
    census(150 + i * C.CENSUS_INTERVAL_S, i, **{"pass": f"n:{i},state:idle"})
    for i in range(int(2 * C.PASS_IDLE_FAIL_S / C.CENSUS_INTERVAL_S))
  ]
  assert sev("METRICS-PASS-CADENCE", ctx([*boot_lines(), *lines])) == "info"


def test_skipped_facts_section_is_skipped_with_its_reason():
  c = later([], facts_doc=facts(fresh_coverage={"skipped": "db down"}))
  f = run("METRICS-FRESH-COVERAGE", c)
  assert f.severity == "skipped" and "db down" in f.message


@pytest.mark.parametrize(
  "check_id",
  [
    "METRICS-FRESH-COVERAGE",
    "METRICS-GATE-FAILED",
    "METRICS-ARTIFACTS",
    "METRICS-BACKFILL-PROGRESS",
    "METRICS-DIRTY-STALE",
    "METRICS-BACKFILL-CURSOR",
    "METRICS-PARTIAL-FINAL",
    "METRICS-POWER-METRICS-STORED",
    "METRICS-LAST-EXIT-RECORD",
  ],
)
def test_missing_facts_are_skipped_never_pass(check_id):
  records = parse_lines([census(HOUR + 60, 600)], PROFILE.line_signatures)
  c = K.TierContext(
    "t2",
    records,
    None,
    BASE,
    BASE + 2 * HOUR,
    prev_summary={"boot": ctx([ln(BOOT_AT, BOOT)]).boot, "telemetry": True},
  )
  assert sev(check_id, c) == "skipped"


def _capped(null_frac: float, now: float) -> dict:
  doc = facts(now=now, null=100000)
  doc["backfill"]["null"]["capped"] = True
  doc["backfill"]["estimate"]["null_frac"] = null_frac
  return doc


def test_backfill_progress_compares_capped_counts_by_planner_estimate():
  lines = censuses(HOUR + 30, 2 * HOUR, 605)
  c = later(
    lines, facts_doc=_capped(0.29, 2 * HOUR), prev_facts=_capped(0.30, HOUR)
  )
  f = run("METRICS-BACKFILL-PROGRESS", c)
  assert f.severity == "info" and "planner estimate" in f.message


def test_backfill_progress_skips_unchanged_planner_estimate():
  """Without ANALYZE between tiers both estimates read the same value."""
  c = later(
    censuses(HOUR + 30, 2 * HOUR, 605),
    facts_doc=_capped(0.29, 2 * HOUR),
    prev_facts=_capped(0.29, HOUR),
  )
  f = run("METRICS-BACKFILL-PROGRESS", c)
  assert f.severity == "skipped" and "planner estimate" in f.message


def test_backfill_progress_passes_on_census_done_rise():
  """Lifetime done/skipped/failed_final rising is progress, facts flat."""
  lane = "v:19,slots:2/6,queued:3,done:150,skipped:4,partial:0,failed_final:0"
  c = later(
    censuses(HOUR + 30, 2 * HOUR, 605, backfill=lane),
    facts_doc=facts(null=700, now=2 * HOUR),
  )
  f = run("METRICS-BACKFILL-PROGRESS", c)
  assert f.severity == "info" and "54" in f.message


def _db(stale: int) -> dict[str, str]:
  value = f"dirty:5,stale:{stale},awaiting:0,partial_final:0,cursor:x"
  return {"backfill_db(hourly)": value}


def test_backfill_progress_reads_census_db_counts_under_estimates():
  """Exact census ``backfill_db`` counts grade when facts are estimates."""
  falling = [
    census(HOUR + 30, 605, **_db(1000)),
    census(2 * HOUR - 30, 610, **_db(900)),
  ]
  est = {
    "facts_doc": _capped(0.29, 2 * HOUR),
    "prev_facts": _capped(0.29, HOUR),
  }
  f = run("METRICS-BACKFILL-PROGRESS", later(falling, **est))
  assert f.severity == "info" and "backfill_db" in f.message
  span = C.BACKFILL_DB_REFRESH_S + 60
  flat = [census(HOUR - 60, 605), census(HOUR - 60 + span, 610)]
  assert sev("METRICS-BACKFILL-PROGRESS", later(flat, **est)) == "fail"
  short = [census(HOUR + 30, 605), census(HOUR + 90, 610)]
  assert sev("METRICS-BACKFILL-PROGRESS", later(short, **est)) == "skipped"


def test_trend_backfill_remaining_reads_census_counts_under_estimates():
  """hpcperfstats02/03 2026-12-18: backfill_remaining sat at 3014642 and
  553848 across tiers and deploys while the lane cleared thousands of jobs;
  capped facts fell back to the planner estimate, which only an ANALYZE
  moves. The newest census backfill_db count is the moving value."""
  lines = [
    census(HOUR + 30, 605, **_db(1000)),
    census(2 * HOUR - 30, 610, **_db(900)),
  ]
  capped = later(lines, facts_doc=_capped(0.29, 2 * HOUR))
  assert K.trend_extra(capped)["backfill_remaining"] == 905
  exact = later(lines, facts_doc=facts(null=700, now=2 * HOUR))
  assert K.trend_extra(exact)["backfill_remaining"] == round(
    K._remaining(exact.facts["backfill"])[0]
  )


def test_backfill_progress_flat_with_full_slots_is_not_a_fail():
  full = "v:19,slots:6/6,queued:9,done:1"
  c = later(
    censuses(HOUR + 30, 2 * HOUR, 605, backfill=full),
    facts_doc=facts(null=700, now=2 * HOUR),
  )
  assert sev("METRICS-BACKFILL-PROGRESS", c) == "info"


def _timed_out(part: str, null_frac: float, now: float) -> dict:
  """Facts whose ``part`` count hit the statement timeout (month-old dirty)."""
  doc = dirty_facts(30)
  doc["collected_at"] = BASE + now
  doc["backfill"][part] = {"failed": "timeout"}
  doc["backfill"]["estimate"]["null_frac"] = null_frac
  return doc


@pytest.mark.parametrize("part", ["null", "below_contract"])
def test_timed_out_backfill_count_reads_like_a_capped_one(part):
  """hpcperfstats01/03: one capped count timed out at the 15 s bound."""
  est = {
    "facts_doc": _timed_out(part, 0.29, 2 * HOUR),
    "prev_facts": _timed_out(part, 0.30, HOUR),
  }
  assert K._remaining(est["facts_doc"]["backfill"]) == (
    pytest.approx(290000.0),
    "planner estimate",
  )
  assert sev("METRICS-DIRTY-STALE", later([], **est)) == "fail"
  f = run("METRICS-BACKFILL-PROGRESS", later([], **est))
  assert f.severity == "info" and "planner estimate" in f.message
  falling = [
    census(HOUR + 30, 605, **_db(1000)),
    census(2 * HOUR - 30, 610, **_db(900)),
  ]
  f = run("METRICS-BACKFILL-PROGRESS", later(falling, **est))
  assert f.severity == "info" and "backfill_db" in f.message


def test_backfill_cursor_absent_in_both_tiers_is_na():
  gone = {"present": False, "value": None, "updated_at": None}
  c = later(
    [],
    prev_facts=facts(backfill_cursor=gone),
    facts_doc=facts(now=2 * HOUR, backfill_cursor=gone),
  )
  assert sev("METRICS-BACKFILL-CURSOR", c) == "n/a"


def test_restart_after_clean_shutdown_only_warns():
  assert sev("METRICS-RESTART", later([ln(HOUR + 10, BOOT)])) == "warn"


def test_totals_fall_with_a_boot_ready_between_is_a_restart_not_a_reset():
  c = later([ln(HOUR + 10, BOOT), census(HOUR + 60, 0, uptime_s=10)])
  assert sev("METRICS-TOTALS-RESET", c) == "info"


def test_fresh_coverage_between_bands_warns():
  assert sev(
    "METRICS-FRESH-COVERAGE", later([], facts_doc=coverage(90, 100))
  ) == ("warn")


def test_fresh_coverage_records_both_band_margins_without_regrading():
  c = later([], facts_doc=coverage(90, 100))
  spec = next(s for s in K.CHECKS if s.id == "METRICS-FRESH-COVERAGE")
  graded, *margins = run_checks(c, [spec], PROFILE)
  assert (graded.id, graded.severity) == ("METRICS-FRESH-COVERAGE", "warn")
  got = {f.id: (f.actual, f.expected, f.tags) for f in margins}
  tag = ["threshold-margin"]
  assert got == {
    "METRICS-FRESH-COVERAGE-MARGIN-Q2-WARN-PCT": (90.0, C.Q2_WARN_PCT, tag),
    "METRICS-FRESH-COVERAGE-MARGIN-Q2-FAIL-PCT": (90.0, C.Q2_FAIL_PCT, tag),
  }


def test_fresh_coverage_above_contract_fails():
  c = later([], facts_doc=coverage(10, 10, above=1))
  assert sev("METRICS-FRESH-COVERAGE", c) == "fail"


def test_fresh_coverage_reports_gate_failures_not_covered():
  """Gate failures stay in the denominator and are named in the finding."""
  f = run(
    "METRICS-FRESH-COVERAGE",
    later([], facts_doc=coverage(90, 100, gate_failed=10)),
  )
  assert f.severity == "warn"
  assert f.actual["gate_failed"] == 10
  assert "10 gate-failed" in f.message


@pytest.mark.parametrize(
  ("gate_failed", "severity"),
  [
    (0, "info"),
    (4, "info"),
    (5, "info"),
    (6, "warn"),
    (20, "warn"),
    (21, "fail"),
  ],
)
def test_gate_failed_bands(gate_failed, severity):
  c = later(
    [], facts_doc=coverage(100 - gate_failed, 100, gate_failed=gate_failed)
  )
  f = run("METRICS-GATE-FAILED", c)
  assert f.severity == severity
  assert f.actual["gate_failed"] == gate_failed
  if severity != "info":
    assert "metrics_readiness_host_wait_seconds" in f.message
    assert "late" in f.message and "dirty" in f.message


def test_gate_failed_records_both_band_margins():
  c = later([], facts_doc=coverage(90, 100, gate_failed=10))
  spec = next(s for s in K.CHECKS if s.id == "METRICS-GATE-FAILED")
  graded, *margins = run_checks(c, [spec], PROFILE)
  assert (graded.id, graded.severity) == ("METRICS-GATE-FAILED", "warn")
  got = {f.id: (f.actual, f.expected) for f in margins}
  assert got == {
    "METRICS-GATE-FAILED-MARGIN-GATE-FAILED-WARN-PCT": (
      10.0,
      C.GATE_FAILED_WARN_PCT,
    ),
    "METRICS-GATE-FAILED-MARGIN-GATE-FAILED-FAIL-PCT": (
      10.0,
      C.GATE_FAILED_FAIL_PCT,
    ),
  }


def test_gate_failed_without_the_count_or_jobs():
  unknown = later([], facts_doc=coverage(90, 100, gate_failed=None))
  assert sev("METRICS-GATE-FAILED", unknown) == "skipped"
  empty = later([], facts_doc=coverage(0, 0))
  assert sev("METRICS-GATE-FAILED", empty) == "n/a"


def test_gate_failed_grades_only_gate_failures_with_telemetry():
  """hpcperfstats02 T1 2026-12-07: 333 of 388 gate failures had no telemetry.

  METRICS-GATE-FAILED failed at 26.7 % (388/1451) on jobs from nodes that
  never send; late data cannot heal those. Only the 55 gate failures with
  some telemetry are graded, of the 1118 jobs that are not no-telemetry
  gate failures; the 333 are an info count.
  """
  c = later(
    [],
    facts_doc=coverage(945, 1451, gate_failed=388, no_telemetry=333),
  )
  f = run("METRICS-GATE-FAILED", c)
  assert f.severity == "info"
  assert f.actual == {
    "pct": 4.9,
    "gate_failed": 55,
    "jobs": 1118,
    "gate_no_telemetry": 333,
  }
  assert "(55/1118)" in f.message
  assert "333 gate-failed job(s) with no telemetry" in f.message


@pytest.mark.parametrize(
  ("gate_failed", "no_telemetry", "severity"),
  [(50, 50, "info"), (16, 10, "warn"), (40, 10, "fail")],
)
def test_no_telemetry_gate_failures_neither_warn_nor_fail(
  gate_failed, no_telemetry, severity
):
  c = later(
    [],
    facts_doc=coverage(
      100 - gate_failed, 100, gate_failed=gate_failed, no_telemetry=no_telemetry
    ),
  )
  f = run("METRICS-GATE-FAILED", c)
  assert f.severity == severity
  assert f"{no_telemetry} gate-failed job(s) with no telemetry" in f.message
  assert "late data does not heal" in f.message


def test_only_no_telemetry_gate_failures_is_not_applicable():
  c = later([], facts_doc=coverage(0, 10, gate_failed=10, no_telemetry=10))
  for cid in ("METRICS-GATE-FAILED", "METRICS-FRESH-COVERAGE"):
    f = run(cid, c)
    assert f.severity == "n/a"
    assert "10 gate-failed job(s) with no telemetry" in f.message


def test_fresh_coverage_leaves_no_telemetry_gate_failures_out():
  """No-telemetry gate failures leave the coverage denominator."""
  f = run(
    "METRICS-FRESH-COVERAGE",
    later(
      [],
      facts_doc=coverage(88, 100, gate_failed=12, no_telemetry=10),
    ),
  )
  assert f.severity == "info"
  assert f.actual["pct"] == 97.8
  assert "(88/90)" in f.message
  assert "2 gate-failed job(s) not covered" in f.message
  assert "10 gate-failed job(s) with no telemetry" in f.message


def test_artifacts_name_the_gate_failures_left_out():
  """hpcperfstats02 2026-12-07: gate failures are not prewarm gaps."""
  c = later(
    [],
    facts_doc=facts(
      artifacts={
        "jobs": 1500,
        "gate_failed": 436,
        "done": 913,
        "done_with_plot": 913,
        "done_with_detail": 913,
      }
    ),
  )
  f = run("METRICS-ARTIFACTS", c)
  assert f.severity == "info"
  assert "436 gate-failed" in f.message
  assert f.actual["gate_failed"] == 436


def test_calibration_row8_db_unavailable_storm_fails():
  lines = [
    ln(
      100 + i,
      "run_with_db_retry: database unavailable, exiting: server closed the"
      " connection unexpectedly",
      "metrics-pool",
    )
    for i in range(234)
  ]
  f = run("METRICS-DB-UNAVAILABLE", ctx(lines))
  assert f.severity == "fail" and f.actual == {"count": 234}


@pytest.mark.parametrize("prefix", ["", "ACTION_REQUIRED kind=stall_exit "])
def test_calibration_row8_stall_exit_fails(prefix):
  lines = [
    ln(
      100 + i,
      f"{prefix}metrics scheduler: stall exit triggered"
      " (stall_reason=compute_all_failed); exiting for supervisor restart.",
    )
    for i in range(3)
  ]
  f = run("METRICS-STALL-EXIT", ctx(lines))
  assert f.severity == "fail" and f.actual == {"compute_all_failed": 3}


def test_calibration_census_stall_exit_total_fails_without_the_line():
  totals = (
    "done:0,failed:0,prewarm_failed:0,gate_failed:0,partial_final:0,"
    "stall_exit:1,prewarm_worker_replaced:0"
  )
  c = ctx([census(150, 0, totals=totals)])
  assert sev("METRICS-STALL-EXIT", c) == "fail"


def test_calibration_row8_failing_31_with_done_0_fails():
  f = run("METRICS-FAILING", CASES["METRICS-FAILING"][1]())
  assert f.severity == "fail" and "31" in f.message


def test_failing_in_backoff_briefly_only_warns():
  """One prewarm kill puts its jid in backoff; that alone is not a fail."""
  row = FAIL_ROW.replace("failing:31", "failing:1")
  lines = [census(150 + 60 * i, i, fail=row) for i in range(2)]
  assert sev("METRICS-FAILING", ctx(lines)) == "warn"
  tail = [*lines, *censuses(270, 270 + 60 * C.COMPLETED_WINDOW)]
  assert sev("METRICS-FAILING", ctx(tail)) == "info"


def test_failing_names_the_kinds_and_first_failure_lines():
  """hpcperfstats01 T1 2026-12-08: ``failing:6`` with every counter 0; the
  finding names the census ``fail_kinds`` and shows the first-failure
  lines, so the failing jids are never invisible."""
  row = FAIL_ROW.replace("worker:31", "worker:0").replace(
    "failing:31", "failing:6"
  )
  first = ln(
    120,
    "metrics scheduler: jid=77 first failure kind=sliding_worker_exception"
    " lane=fresh (last=ValueError: boom)",
    "metrics-pool",
  )
  lines = [
    first,
    *(
      census(
        150 + 60 * i,
        0,
        fail=row,
        fail_kinds="sliding_worker_exception:5,empty_rows:1",
      )
      for i in range(C.COMPLETED_WINDOW)
    ),
  ]
  f = run("METRICS-FAILING", ctx(lines))
  assert f.severity == "fail"
  assert "sliding_worker_exception:5" in f.message
  assert "empty_rows:1" in f.message
  assert "jid=77 first failure" in (f.body_excerpt or "")


def test_failing_on_daily_retry_fails():
  row = FAIL_ROW.replace("failing:31", "failing:1").replace(
    "daily:0", "daily:1"
  )
  f = run("METRICS-FAILING", ctx([census(150, 0, fail=row)]))
  assert f.severity == "fail" and "daily" in f.message


def test_readiness_degraded_ignores_monotonic_quar_with_flat_queue():
  """``quar`` counts quarantines for the process life; the gauge is ``q``."""
  lines = [
    census(150 + 60 * i, i, deferred=f"q:3,due:0,quar:{i}")
    for i in range(C.DEFERRED_RISING_LINES + 3)
  ]
  assert sev("METRICS-READINESS-DEGRADED", ctx(lines)) == "info"


def test_readiness_degraded_warns_on_a_growing_deferred_queue():
  lines = [
    census(150 + 60 * i, i, deferred=f"q:{i},due:0,quar:0")
    for i in range(C.DEFERRED_RISING_LINES + 1)
  ]
  f = run("METRICS-READINESS-DEGRADED", ctx(lines))
  assert f.severity == "warn" and "deferred queue" in f.message


@pytest.mark.parametrize(
  ("jids", "want"),
  [((1,), "warn"), ((1, 2), "warn"), ((1, 2, 3), "fail"), ((7, 7), "fail")],
)
def test_prewarm_killed_warns_on_few_and_fails_on_many_or_repeat(jids, want):
  f = run("METRICS-PREWARM-KILLED", ctx(_kills(*jids)))
  assert f.severity == want, f.message


def test_pool_reset_abandoned_task_is_not_db_unavailable_or_an_error():
  """The abandoned-thread line is classified, so no check grades it twice."""
  c = ctx(
    [
      ln(
        100,
        "ERROR run_with_db_retry: abandoned task after pool reset, not"
        " exiting: server closed the connection unexpectedly",
        "metrics-pool",
      )
    ]
  )
  assert "POOL-RESET-ABANDONED" in c.records[0].sig_ids
  assert sev("METRICS-DB-UNAVAILABLE", c) == "info"
  assert sev("METRICS-ERRORS", c) == "info"


@pytest.mark.parametrize(
  ("boot", "want"),
  [
    (CRASHED, "fail"),
    (
      BOOT.replace(
        "exit_code=143 exit_reason=shutdown",
        "exit_code=1 exit_reason=stall_exit",
      ),
      "fail",
    ),
    (
      BOOT.replace(
        "exit_code=143 exit_reason=shutdown",
        "exit_code=2 exit_reason=db_unavailable",
      ),
      "fail",
    ),
    (BOOT.replace("previous_exit=clean", "previous_exit=drain_killed"), "warn"),
  ],
)
def test_calibration_row8_unclean_restart_between_tiers_is_flagged(boot, want):
  assert sev("METRICS-RESTART", later([ln(HOUR + 10, boot)])) == want


def test_drain_killed_points_at_the_drain_stack_lines():
  """hpcperfstats03 2026-12-18: a drain_killed finding names the 'metrics
  drain stack' lines and pipeline_previous.log, where the cause is."""
  severity, text = K._grade_previous({"previous_exit": "drain_killed"})
  assert severity == "warn"
  assert "metrics drain stack" in text and "pipeline_previous.log" in text


STALL_BOOT = BOOT.replace(
  "exit_code=143 exit_reason=shutdown",
  "exit_code=1 exit_reason=stall_exit",
).replace(
  "stall_reason=- stall_detail=-",
  "stall_reason=listing_query_failed"
  " stall_detail=OperationalError:canceling_statement_due_to_timeout",
)
STALL_TEXT = (
  "(stall_reason=listing_query_failed"
  " stall_detail=OperationalError:canceling_statement_due_to_timeout)"
)


def test_previous_exit_text_names_the_stall_detail():
  """hpcperfstats04 2026-12-09: the finding shows the recorded exception."""
  f = run("METRICS-T0-PREVIOUS-EXIT", ctx(boot_lines(boot=STALL_BOOT)))
  assert f.severity == "fail"
  assert STALL_TEXT in f.message


def test_restart_text_names_the_stall_detail():
  f = run("METRICS-RESTART", later([ln(HOUR + 10, STALL_BOOT)]))
  assert f.severity == "fail"
  assert STALL_TEXT in f.message


def test_previous_exit_without_a_stall_detail_token_keeps_its_text():
  """A boot_ready from an image without the token still names the reason."""
  boot = STALL_BOOT.split(" stall_detail=")[0]
  f = run("METRICS-T0-PREVIOUS-EXIT", ctx(boot_lines(boot=boot)))
  assert f.severity == "fail"
  assert f.message.endswith("(stall_reason=listing_query_failed)")


def test_calibration_restart_without_boot_ready_fails():
  c = later([census(HOUR + 60, 0)], restarted="census uptime_s fell")
  assert sev("METRICS-RESTART", c) == "fail"


def test_calibration_row7_census_totals_reset_without_boot_fails():
  lines = [census(HOUR + 60, 700), census(HOUR + 120, 0, uptime_s=30)]
  assert sev("METRICS-TOTALS-RESET", later(lines)) == "fail"


def test_calibration_row8_prewarm_kills_fail():
  lines = [
    ln(
      100 + i,
      "plot artifact prewarm failed: prewarm worker exceeded 900s"
      f" without progress jid={1000 + i} last=bokeh elapsed_s=1500;"
      " killed",
      "metrics-pool",
    )
    for i in range(33)
  ]
  f = run("METRICS-PREWARM-KILLED", ctx(lines))
  assert f.severity == "fail" and f.actual["killed_jobs"] == 33


@pytest.mark.parametrize(
  ("with_version", "jobs"),
  [(1875, 2922), (1230, 1894), (1087, 2013), (1103, 1752)],
)
def test_calibration_row13_fresh_coverage_fails_on_every_site(
  with_version, jobs
):
  c = later([], facts_doc=coverage(with_version, jobs, above=None))
  assert sev("METRICS-FRESH-COVERAGE", c) == "fail"


@pytest.mark.parametrize("days", [28, 30, 35])
def test_calibration_row15_month_old_dirty_fails(days):
  c = later([], facts_doc=dirty_facts(days))
  assert sev("METRICS-DIRTY-STALE", c) == "fail"


def test_calibration_row16_cursor_not_advancing_fails():
  stuck = {
    "present": True,
    "value": {"end_time": "2026-08-01", "jid": "9", "version": 18},
    "updated_at": "2026-12-03T11:01:00+00:00",
  }
  c = later(
    censuses(HOUR + 30, 2 * HOUR, 605),
    prev_facts=facts(backfill_cursor=stuck),
    facts_doc=facts(now=2 * HOUR, backfill_cursor=stuck),
  )
  assert sev("METRICS-BACKFILL-CURSOR", c) == "fail"


def test_calibration_row14_null_not_falling_with_free_slots_fails():
  slots = "v:19,slots:3/6,queued:0,done:0"
  c = later(
    censuses(HOUR + 30, 2 * HOUR, 605, backfill=slots),
    prev_facts=facts(null=3080000),
    facts_doc=facts(now=2 * HOUR, null=3080000),
  )
  assert sev("METRICS-BACKFILL-PROGRESS", c) == "fail"


def test_no_known_issue_absorbs_a_calibration_fault():
  assert C.KNOWN_ISSUES == ()


def _no_rank_lines(lines: list[str]) -> list[str]:
  return [x for x in lines if "performance rank:" not in x]


def test_perf_rank_t0_thread_started_no_line_is_too_early():
  f = run("METRICS-PERF-RANK", ctx(_no_rank_lines(healthy_t0())))
  assert f.severity == "skipped" and TOO_EARLY_TAG in f.tags, f.message
  late = ctx(_no_rank_lines(healthy_t0()), end=BOOT_AT + 2 * HOUR)
  f = run("METRICS-PERF-RANK", late)
  assert f.severity == "skipped" and TOO_EARLY_TAG not in f.tags


def test_perf_rank_t0_no_thread_start_plain_skip():
  lines = [
    x for x in _no_rank_lines(healthy_t0()) if "role=performance-rank" not in x
  ]
  f = run("METRICS-PERF-RANK", ctx(lines))
  assert f.severity == "skipped" and TOO_EARLY_TAG not in f.tags


PUB_EF_STATS = (
  "{'month_periods_total': 61, 'year_periods_total': 6, 'tasks_total': 67,"
  " 'rebuilt_month_periods': 1, 'skipped_month_periods': 60,"
  " 'watchdog_timeouts': 1, 'tasks_completed': 66, 'pending_tasks': 1,"
  " 'degraded': 1}"
)


def pub_ef_degraded(
  sec: float,
  consecutive: int = 1,
  stats: str = PUB_EF_STATS,
  action: str = "ACTION_REQUIRED kind=pub_ef_degraded ",
) -> list[str]:
  """One background /pub/ EF refresh that degraded, as the daemon logs it."""
  role = "public-ef-refresh"
  tag = f"{action}metrics scheduler:"
  return [
    ln(
      sec,
      "metrics scheduler: waiting on /pub/ EF artifacts completed=66/67"
      " pending=1 no_progress_s=120.0",
      role,
    ),
    ln(sec + 1, f"{tag} /pub/ EF artifacts degraded {stats}", role),
    ln(
      sec + 1,
      f"{tag} WARNING /pub/ EF refresh degraded consecutive={consecutive}"
      f" degraded_total={consecutive} stats={stats}",
      role,
    ),
  ]


def test_pub_ef_single_watchdog_degraded_warns_not_fails():
  c = ctx([*healthy_t0(), *pub_ef_degraded(600)])
  f = run("METRICS-PUB-EF-DEGRADED", c)
  assert f.severity == "warn", f.message
  assert f.actual["events"] == 1
  others = {
    s.id: sev(s.id, c)
    for s in K.CHECKS
    if "t0" in s.tiers and s.id != "METRICS-PUB-EF-DEGRADED"
  }
  assert {k: v for k, v in others.items() if v != "info"} == {}


def test_pub_ef_untagged_single_watchdog_event_warns():
  c = ctx([*healthy_t0(), *pub_ef_degraded(600, action="")])
  f = run("METRICS-PUB-EF-DEGRADED", c)
  assert f.severity == "warn", f.message
  assert f.actual == {"events": 1, "consecutive": 1, "lines": 2}


def test_pub_ef_consecutive_two_fails():
  lines = [*pub_ef_degraded(600), *pub_ef_degraded(600 + HOUR / 2, 2)]
  f = run("METRICS-PUB-EF-DEGRADED", ctx([*healthy_t0(), *lines]))
  assert f.severity == "fail", f.message


def test_pub_ef_worker_exception_fails():
  stats = PUB_EF_STATS.replace(
    "'watchdog_timeouts': 1", "'worker_exceptions': 1"
  )
  c = ctx([*healthy_t0(), *pub_ef_degraded(600, stats=stats)])
  assert sev("METRICS-PUB-EF-DEGRADED", c) == "fail"


def test_pub_ef_refresh_failed_fails():
  c = ctx(
    [
      *healthy_t0(),
      ln(600, "metrics scheduler: /pub/ EF refresh failed: boom", "x"),
    ]
  )
  assert sev("METRICS-PUB-EF-DEGRADED", c) == "fail"


def test_prewarm_killed_counts_lines_of_the_previous_process():
  """A tier window that spans the deploy holds kill lines of the previous
  image, which had no ``without progress ... elapsed_s=`` part; they still
  count as kills (operator decision 2026-12-08 changed the line)."""
  old = ln(
    100,
    "plot artifact prewarm failed: prewarm worker exceeded 900s jid=5; killed",
    "metrics-pool",
  )
  f = run("METRICS-PREWARM-KILLED", ctx([old, *_kills(6)]))
  assert f.severity == "warn" and f.actual["killed_jobs"] == 2


@pytest.mark.parametrize(
  ("abi", "want"),
  [
    (PYTHON_ABI, "info"),
    (PYTHON_ABI.replace("impl=c", "impl=binary"), "info"),
    (PYTHON_ABI.replace("impl=c", "impl=python"), "fail"),
    (PYTHON_ABI.replace("impl=c", "impl=absent"), "fail"),
    (
      PYTHON_ABI.replace("Py_GIL_DISABLED=1", "Py_GIL_DISABLED=0").replace(
        "impl=c", "impl=python"
      ),
      "warn",
    ),
    (PYTHON_ABI.replace(" psycopg_impl=c", ""), "n/a"),
  ],
)
def test_psycopg_impl_grades_the_boot_python_abi_line(abi, want):
  """hpcperfstats04 2026-12-08: ``psycopg 3.3.9 impl python`` on the 3.14t
  pipeline; a free-threaded boot that reports ``psycopg_impl=python`` fails
  the deploy smoke."""
  assert sev("METRICS-T0-PSYCOPG-IMPL", ctx([ln(10, abi)])) == want


def _gpu_ctx(now: float = 2 * HOUR, **kw: object) -> K.TierContext:
  doc = facts(now=now, nvidia_gpu_flops_rows=gpu_rows(now, **kw))
  return later([], facts_doc=doc)


def test_gpu_flops_rows_fail_names_the_short_devices():
  f = run(
    "METRICS-GPU-FLOPS-ROWS",
    _gpu_ctx(short=1, missing_rows=3, examples=["c001 0"]),
  )
  assert f.severity == "fail"
  assert "1 of 8 NVIDIA GPU(s) lost 3 gpu_flops_rate" in f.message
  assert "c001 0" in f.message


def test_gpu_flops_rows_host_without_nvidia_gpus_passes():
  f = run(
    "METRICS-GPU-FLOPS-ROWS",
    _gpu_ctx(devices=0, with_flops=0, examples=[]),
  )
  assert (f.severity, f.message) == ("info", "no nvidia_gpu rows in the window")


def test_gpu_flops_rows_monitor_without_the_estimate_passes():
  """No gpu_flops_rate row at all is a monitor without the FLOP estimate."""
  f = run("METRICS-GPU-FLOPS-ROWS", _gpu_ctx(with_flops=0))
  assert f.severity == "info"


def test_gpu_flops_rows_window_before_the_pipeline_start_is_skipped():
  """At 30 minutes the window still holds rows the old code ingested."""
  doc = facts(now=1800, nvidia_gpu_flops_rows=gpu_rows(1800, short=4))
  f = run("METRICS-GPU-FLOPS-ROWS", later([], facts_doc=doc))
  assert f.severity == "skipped"


def test_gpu_flops_rows_skipped_section_is_skipped():
  doc = facts(now=2 * HOUR, nvidia_gpu_flops_rows={"skipped": "timeout"})
  f = run("METRICS-GPU-FLOPS-ROWS", later([], facts_doc=doc))
  assert f.severity == "skipped"


LATE = "METRICS-LATE-ROWS-UNSTAMPED"


def late_rows(*ended_at: float) -> dict:
  """``late_rows`` with one unstamped late job per end time after BASE."""
  return {
    "jobs": 40,
    "late": [
      {"jid": str(100 + i), "end_time": iso(sec).replace("Z", "+00:00")}
      for i, sec in enumerate(ended_at)
    ],
  }


def test_late_rows_fail_names_jobs_that_ended_after_the_pipeline_start():
  """A job computed and late-ingested by this image with no dirty stamp."""
  f = run(LATE, later([], facts_doc=facts(late_rows=late_rows(-HOUR, HOUR))))
  assert f.severity == "fail"
  assert "2 of 40 processed job(s)" in f.message
  assert "1 ended after the pipeline start (jid 101)" in f.message


def test_late_rows_before_the_pipeline_start_only_warn():
  """The old image may have written those rows (no stamp then)."""
  f = run(LATE, later([], facts_doc=facts(late_rows=late_rows(-HOUR))))
  assert f.severity == "warn"
  assert "ended before it (jid 100)" in f.message


def test_late_rows_none_late_passes():
  assert sev(LATE, later([])) == "info"


def test_late_rows_skipped_section_is_skipped():
  doc = facts(late_rows={"skipped": "host_name_ext unknown"})
  f = run(LATE, later([], facts_doc=doc))
  assert f.severity == "skipped" and "host_name_ext" in f.message


OPA = "METRICS-OPA-TRAFFIC-NOT-MEASURED"


def _opa(**kw: object) -> K.Finding:
  """The OPA traffic finding of a T0 whose ``opa_traffic`` takes ``kw``."""
  return run(OPA, ctx([], facts_doc=facts(opa_traffic=opa_rows(HOUR, **kw))))


def test_opa_flat_zero_port_fails_and_names_it():
  """A CN5000 port reading port_xmit_data 0 on every sample is not
  measured: researchers read that 0 as a job with no network use."""
  f = _opa(counting=5, flat_zero=1, flat_zero_examples=["c512-122"])
  assert f.severity == "fail"
  assert "5 of 6 host_opa port(s) count" in f.message
  assert "1 port(s) read port_xmit_data 0 on every sample (c512-122)" in (
    f.message
  )


def test_opa_flat_zero_fails_even_when_no_port_counts():
  """A fleet of flat-zero ports is the old CN5000 defect, never a pass."""
  f = _opa(counting=0, flat_zero=6, flat_zero_examples=["c1", "c2"])
  assert f.severity == "fail"


def test_opa_sentinel_only_port_fails_while_another_port_counts():
  f = _opa(
    counting=5,
    sentinel_only=1,
    sentinel_rows=6,
    sentinel_only_examples=["c512-122 hfi1_0/2 codes=-3"],
  )
  assert f.severity == "fail"
  assert "1 port(s) sent only sentinels (c512-122 hfi1_0/2 codes=-3)" in (
    f.message
  )


def test_opa_sentinel_only_fleet_warns():
  """With no counting port, no source works anywhere on the fleet: warn."""
  f = _opa(counting=0, sentinel_only=6, sentinel_only_examples=["c1"])
  assert f.severity == "warn"


def test_opa_counting_ports_pass_at_every_tier():
  assert _opa().severity == "info"
  spec = next(s for s in K.CHECKS if s.id == OPA)
  assert spec.tiers == ("t0", "t1", "t2")
  doc = facts(now=2 * HOUR, opa_traffic=opa_rows(2 * HOUR, rows=12))
  assert run(OPA, later([], tier="t2", facts_doc=doc)).severity == "info"


def test_opa_without_host_opa_rows_is_not_applicable():
  """A site without Omni-Path has no host_opa rows, so the check is n/a."""
  f = _opa(ports=0, rows=0, counting=0)
  assert f.severity == "n/a"
  assert "no host_opa port_xmit_data rows" in f.message


def test_opa_skipped_section_is_skipped():
  doc = facts(opa_traffic={"skipped": "timeout"})
  assert run(OPA, ctx([], facts_doc=doc)).severity == "skipped"


def _power_finding(**kw: object) -> K.Finding:
  return run(
    "METRICS-POWER-METRICS-STORED",
    later([], facts_doc=facts(power_metrics=power(**kw))),
  )


def test_power_metrics_stored_names_each_missing_metric():
  f = _power_finding(neither={"gpu_pcie_replays": 3, "cpu_energy_wh": 1})
  assert f.severity == "fail"
  assert "cpu_energy_wh missing on 1 job(s)" in f.message
  assert "gpu_pcie_replays missing on 3 job(s)" in f.message


def test_power_metrics_stored_fails_on_a_job_without_node_ratio():
  """FLOPs and node energy make node_gflop_per_wh a value on every job."""
  f = _power_finding(node_missing=2, node_missing_example="4711")
  assert f.severity == "fail"
  assert "no value on 2 of 30 job(s)" in f.message
  assert "jid 4711" in f.message


def test_power_metrics_stored_fails_when_no_job_has_cpu_energy():
  f = _power_finding(cpu_with_value=0)
  assert f.severity == "fail"
  assert "cpu_energy_wh has no value on any of 35 job(s)" in f.message


def test_power_metrics_stored_passes_without_power_data():
  """Jobs with reasons only (no node energy) are stored, not broken."""
  sec = power(cpu_expected=0, cpu_with_value=0, node_expected=0)
  for counts in sec["metrics"].values():
    counts.update(with_value=0, with_reason=40)
  f = run(
    "METRICS-POWER-METRICS-STORED",
    later([], facts_doc=facts(power_metrics=sec)),
  )
  assert f.severity == "info"
  assert "values: none" in f.message


def test_power_metrics_stored_info_reports_value_counts():
  f = _power_finding()
  assert f.severity == "info"
  assert "newest 40 job(s) at contract 20" in f.message
  assert "node_gflop_per_wh=30" in f.message


def test_power_metrics_stored_skipped_without_a_job_at_the_contract():
  f = _power_finding(jobs=0)
  assert f.severity == "skipped"
  assert "no job stamped at contract 20" in f.message


def test_power_metrics_stored_skipped_section_is_skipped():
  doc = facts(power_metrics={"skipped": "contract 19 below 20"})
  f = run("METRICS-POWER-METRICS-STORED", later([], facts_doc=doc))
  assert f.severity == "skipped"
  assert "contract 19 below 20" in f.message


CANCEL_BOOT = BOOT.replace(
  "drain_s=1.000 stall_reason=", "drain_s=1.000 drain_cancelled=3 stall_reason="
)


def test_previous_exit_passes_a_drain_that_cancelled_and_exited_clean():
  """hpcperfstats04 2026-12-22: the drain now cancels in-flight compute
  statements; a clean exit after cancelling passes and names the count."""
  f = run("METRICS-T0-PREVIOUS-EXIT", ctx(boot_lines(boot=CANCEL_BOOT)))
  assert f.severity == "info"
  assert "clean shutdown (SIGTERM)" in f.message
  assert "after the drain cancelled 3 in-flight statement(s)" in f.message
  assert f.actual["drain_cancelled"] == "3"


@pytest.mark.parametrize(
  "cancelled", ["drain_cancelled=3", "drain_cancelled=-"]
)
def test_previous_exit_still_warns_a_killed_drain_that_cancelled(cancelled):
  """Failing case: cancelling statements is no pass when supervisord still
  SIGKILLed the drain (drain_killed stays warn, with or without cancels)."""
  boot = CANCEL_BOOT.replace(
    "previous_exit=clean", "previous_exit=drain_killed"
  )
  boot = boot.replace("drain_cancelled=3", cancelled)
  f = run("METRICS-T0-PREVIOUS-EXIT", ctx(boot_lines(boot=boot)))
  assert f.severity == "warn"
  assert ("cancelled 3" in f.message) == cancelled.endswith("3")


def test_old_boot_line_without_drain_cancelled_grades_as_before():
  """A boot_ready from an image without the token names no cancels."""
  f = run("METRICS-T0-PREVIOUS-EXIT", ctx(boot_lines(boot=BOOT)))
  assert f.severity == "info"
  assert "cancelled" not in f.message

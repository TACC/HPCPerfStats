"""listend_smoke checks: a pass and a fail per check, calibration faults.

Logs are built line by line in the ``[listend:<role>]`` shape the pipeline
writes. The calibration regressions feed the log shapes pasted from the
2026-12-05 calibration capture (hpcperfstats01-04) and expect a ``fail``:
every listend fault those pastes showed must fail the smoke.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

import hpcperfstats.tests.sync_smoke_import  # noqa: F401

# isort: off
# listend_smoke resolves only after sync_smoke_import put it on sys.path.
from smoke_core.checks import run_checks, select_checks
from smoke_core.logparse import parse_lines
from smoke_core.registry import TOO_EARLY_TAG
from listend_smoke import checks as K, components as C
from listend_smoke.profile import PROFILE
# isort: on

BASE = datetime(2026, 12, 4, 18, 7, tzinfo=UTC).timestamp()
HOUR = 3600.0
QUEUE = "stats"
BOOT_OK = (
  "listend boot_ready pid=7 process_id=a build=v1 abi=cp314t gil=0"
  f" queue={QUEUE} consumers=16 consuming=16/16 prefetch=32"
  " archive_threads=32 db_ingest=off db_workers=0 backpressure=drop"
  " valkey=ok previous_exit=clean exit_code=143 exit_reason=shutdown"
  " drain_s=1.0"
)


def iso(sec: float) -> str:
  return datetime.fromtimestamp(BASE + sec, tz=UTC).strftime(
    "%Y-%m-%dT%H:%M:%SZ"
  )


def ln(sec: float, msg: str, role: str = "main", script: str = "listend"):
  return f"{iso(sec)} [{script}:{role}] {msg}"


def census(sec: float, **kw: object) -> str:
  tokens: dict[str, object] = {
    "uptime_s": int(sec) + 60,
    "census_gap_s": 60.0,
    **dict.fromkeys(K.TOTAL_KEYS, 0),
    "consuming": "16/16",
    "alive": "consume:16/16,archive:32/32,db:0/0",
    "busy_idle_s": "consume:0,archive:0,db:0",
    "recent_host_idle_s": 3,
    "last_msg_age_s": 1,
    "last_rotate_age_s": 120,
    "broker_policy": "ok",
    "space_paused_s": 0,
    "hold_paused_s": 0,
    "spool_left_min_s": 170000,
    "spool_left_min_host": "c1.x",
    "spool_unknown_n": 0,
    "spool_warmup_n": 0,
    "spool_fallback_n": 0,
    "spool_dropped": 0,
  }
  tokens.update(kw)
  body = " ".join(f"{k}={v}" for k, v in tokens.items())
  return ln(sec, f"listend census {body}", "idle-monitor")


def status(
  sec: float,
  consumed: int = 2000,
  waiting: int | str = 0,
  unlinks: int = 5,
  depth: int = 0,
  extra: str = "",
) -> str:
  return ln(
    sec,
    f"Messages consumed in the last 10 minutes: {consumed}; messages"
    f" waiting to be consumed: {waiting}; current file unlinks (last 10"
    f" minutes): {unlinks}; unlink_bytes_last_10=100 average unlink file"
    f" size: 20 bytes{extra}; archive_q_depth={depth} inflight=3;"
    " amqp_consumers=16 prefetch=32",
    "idle-monitor",
  )


def queue(name=QUEUE, ready=0, unacked=5, consumers=16, kind="quorum"):
  return {
    "name": name,
    "type": kind,
    "messages_ready": ready,
    "messages_unacknowledged": unacked,
    "consumers": consumers,
  }


def rabbit(*rows: dict) -> dict:
  return {
    "status": "ok",
    "reason": None,
    "queues": list(rows),
    "ready_without_consumers": [
      q["name"] for q in rows if q["messages_ready"] and not q["consumers"]
    ],
  }


def ctx(
  lines: list[str],
  *,
  tier: str = "t0",
  facts: dict | None = None,
  end: float = HOUR,
  rabbitmq: dict | None = None,
  watcher: list[str] | None = None,
  **kw: object,
) -> K.ListendContext:
  records = parse_lines(lines, PROFILE.line_signatures)
  kw.setdefault("log_first", records[0].ts.timestamp() if records else None)
  c = K.ListendContext(tier, records, facts, BASE, BASE + end, **kw)
  c.__dict__["rabbitmq"] = rabbitmq or rabbit(queue())
  c.__dict__["watcher"] = parse_lines(watcher or [], PROFILE.line_signatures)
  return c


def sev(c: K.ListendContext, fn) -> str:
  return fn(c)[0].severity


PYTHON_ABI = (
  "python_abi executable=/opt/python3.14t/bin/python Py_GIL_DISABLED=1"
  " sys._is_gil_enabled=false psycopg_impl=c"
)


def healthy(n: int = 60, **last: object) -> list[str]:
  """Boot plus ``n`` census minutes of a steady listend."""
  lines = [ln(0, PYTHON_ABI)]
  lines += [ln(0.01, "listend amqp consumers=16")]
  lines += [
    ln(1, f"listend amqp consumer={i} prefetch=32 frame_max=131072 queue=q")
    for i in range(16)
  ]
  lines += [ln(1, "listend archive pool started threads=32")]
  lines += [ln(1, "listend db ingest disabled; skipping live DB pool")]
  lines += [
    ln(2, f"listend thread_start role={r}", r) for r in C.REQUIRED_ROLES
  ]
  lines.append(ln(8, BOOT_OK))
  for m in range(1, n + 1):
    t = 60.0 * m
    k = m * 200
    kw: dict[str, object] = {
      "consumed_total": k,
      "archived_total": k,
      "acked_total": k,
      "rotate_total": m,
      "valkey_write_total": k,
    }
    if m == n:
      kw.update(last)
    lines.append(census(t, **kw))
    if m % 10 == 0:
      lines.append(status(t + 1))
  return sorted(lines)


def test_healthy_window_passes_every_check():
  facts = {
    "last_exit": {"present": True, "record": {"state": "running", "pid": 7}},
    "archive": {
      "newest_hosts": [
        {"host": "c1", "digit_segments": 2, "segments_truncated": False}
      ]
    },
  }
  for tier in ("t0", "t1", "t2"):
    c = ctx(
      healthy(),
      tier=tier,
      facts=facts,
      end=3700.0,
      watcher=[
        ln(300 * i, "[rabbitmq-watcher] mem_used_gib=1.0", "", "rw")
        for i in range(13)
      ],
    )
    for spec in select_checks(K.CHECKS, tier):
      got = spec.fn(c)
      bad = [f for f in got if f.severity in ("fail", "warn")]
      assert bad == [], (tier, spec.id, [f.message for f in bad])


# Calibration regressions, named by capture row; every fault must fail.


def test_row_6_8_partial_boot_ready_fails_with_connect_errors():
  """Vista: 448 connect errors, consumers 140 s late, boot_ready partial."""
  lines = [ln(0, "listend amqp consumers=16")]
  lines += [
    ln(1 + i * 0.2, "Error establishing RabbitMQ connection: [Errno 111]")
    for i in range(448)
  ]
  lines.append(ln(90, BOOT_OK.replace("consuming=16/16", "consuming=3/16")))
  (f,) = K.check_boot_ready(ctx(lines))
  assert f.severity == "fail"
  assert f.actual == {"consuming": "3/16", "connect_errors": 448}


def test_row_6_partial_consuming_across_census_fails():
  lines = healthy(10)
  lines += [census(600 + 60 * i, consuming="3/16") for i in range(1, 4)]
  lines += [ln(601, "Error establishing RabbitMQ connection: refused")]
  (f,) = K.check_consuming(ctx(sorted(lines)))
  assert f.severity == "fail" and f.actual["connect_errors"] == 1


def test_row_8_consume_error_rate_fails():
  """ls6: 7284 'Error while consuming' in about 25 h."""
  lines = [
    ln(i * 12.36, "Error while consuming from RabbitMQ: (320, 320)")
    for i in range(7284)
  ]
  (f,) = K.check_amqp_errors(ctx(lines, end=25 * HOUR))
  assert f.severity == "fail" and f.actual["consume_errors"] == 7284


def test_row_8_connect_errors_at_boot_fail():
  """stampede3: 64 connect errors in the boot window."""
  lines = [
    ln(i, "Error establishing RabbitMQ connection: x") for i in range(64)
  ]
  assert sev(ctx(lines), K.check_amqp_errors) == "fail"


def _boot_race(consuming: str, boot_at: float) -> list[str]:
  """16 connect errors (one per consumer) and a boot_ready at ``boot_at``."""
  lines = [
    ln(1 + i * 0.1, "Error establishing RabbitMQ connection: [Errno 111]")
    for i in range(16)
  ]
  boot = BOOT_OK.replace("consuming=16/16", f"consuming={consuming}")
  return sorted([*lines, ln(boot_at, boot)])


def test_amqp_connect_errors_before_full_boot_ready_are_info():
  """hpcperfstats03: 16 boot-race errors, then boot_ready consuming=16/16."""
  (f,) = K.check_amqp_errors(ctx(_boot_race("16/16", 30)))
  assert f.severity == "info"
  assert f.actual["boot_connect_errors"] == 16
  assert f.actual["connect_errors"] == 0


def test_amqp_connect_errors_after_boot_ready_fail():
  (f,) = K.check_amqp_errors(ctx(_boot_race("16/16", 0.5)))
  assert f.severity == "fail" and f.actual["connect_errors"] == 16


def test_amqp_connect_errors_with_partial_boot_ready_fail():
  (f,) = K.check_amqp_errors(ctx(_boot_race("8/16", 30)))
  assert f.severity == "fail" and f.actual["connect_errors"] == 16


def test_row_8_consumer_rebinds_fail():
  """ls6: 46 re-attach after boot with 16 consumers."""
  lines = healthy(5)
  lines += [
    ln(400 + i, f"listend amqp consumer={i % 16} prefetch=32 frame_max=131072")
    for i in range(46)
  ]
  (f,) = K.check_rebind(ctx(sorted(lines)))
  assert f.severity == "fail" and f.actual["rebinds"] == 46


def _throttled_541_storm() -> list[str]:
  """hpcperfstats01 2026-12-22: 100 reconnects logged as two lines each."""
  lines = healthy(5)
  for t, held in ((400, 0), (700, 98)):
    lines += [
      ln(
        t,
        "listend amqp consumer=0 prefetch=32 frame_max=131072 queue=q"
        f" suppressed_n={held}",
        "amqp-consumer-0",
      ),
      ln(
        t,
        "AMQP quorum consume-setup timeout (541): (541, 'INTERNAL_ERROR"
        " - timed out consuming from quorum queue') suppressed_n="
        f"{held + 1 if t == 700 else 0}",
        "amqp-consumer-0",
      ),
    ]
  return sorted(lines)


def test_rebind_counts_throttled_reconnect_lines_with_suppressed_n():
  (f,) = K.check_rebind(ctx(_throttled_541_storm()))
  assert f.severity == "fail" and f.actual["rebinds"] == 100


def test_amqp_errors_counts_throttled_541_lines_with_suppressed_n():
  (f,) = K.check_amqp_errors(ctx(_throttled_541_storm()))
  assert f.severity == "fail" and f.actual["consume_errors"] == 101


def test_row_2_log_volume_over_steady_band_fails():
  """ls6: 1290-1830 listend lines per hour from consumer churn."""
  lines = [
    ln(i * (HOUR / 1290), "Error while consuming from RabbitMQ: (1, 1)")
    for i in range(1290 * 3)
  ]
  (f,) = K.check_log_volume(ctx(lines, end=3 * HOUR))
  assert f.severity == "fail" and f.actual["per_hour"] >= 1290


def test_row_2_steady_six_lines_per_hour_passes():
  """stampede3/vista/horizon: 6 lines an hour (600 s line) plus census."""
  assert sev(ctx(healthy(180), end=3 * HOUR), K.check_log_volume) == "info"


def test_row_5_dup_samples_ratio_fails_from_lines():
  """ls6: skipped 1-36 and stale_unarchived 12-77 per 1203-1595 consumed."""
  lines = []
  for w in range(6):
    t = 600.0 * (w + 1)
    lines.append(status(t, consumed=1595))
    lines.append(
      ln(
        t,
        "listend dup_samples skipped=1 redelivered=1 fresh=0 trimmed_msgs=0"
        " skipped_bytes=9 hosts=1 stale_unarchived=0 stale_acks=1"
        " backpressure_nacks=0 error_nacks=0",
      )
    )
  (f,) = K.check_dup_ratio(ctx(lines))
  assert f.severity == "fail"
  assert f.actual == {"consumed": 9570, "skipped": 6, "stale": 0}


def test_row_5_dup_ratio_fails_from_census():
  lines = healthy(20, dup_skipped_total=12, stale_unarchived_total=77)
  assert sev(ctx(lines), K.check_dup_ratio) == "fail"


def test_dup_ratio_records_its_threshold_margin_without_regrading():
  c = ctx(healthy(20, dup_skipped_total=12, stale_unarchived_total=77))
  spec = next(s for s in K.CHECKS if s.id == "LISTEND-DUP-RATIO")
  graded, margin = run_checks(c, [spec], PROFILE)
  assert (graded.id, graded.severity) == ("LISTEND-DUP-RATIO", "fail")
  assert margin.id == "LISTEND-DUP-RATIO-MARGIN-DUP-RATIO-FAIL"
  assert margin.severity == "info" and margin.tags == ["threshold-margin"]
  assert margin.expected == C.DUP_RATIO_FAIL
  ratio = 77 / graded.actual["consumed"]
  assert margin.actual == pytest.approx(ratio, rel=1e-3)
  assert margin.actual > C.DUP_RATIO_FAIL


def test_row_4_broker_backlog_and_archive_depth_fail():
  """hpcperfstats01 2026-12-16 boot backlog (20901 and 19892 waiting while
  consuming 4778 and 4229 per 10 min); stampede3 archive_q_depth to 497."""
  lines = [
    status(600, consumed=4778, waiting=20901),
    status(1200, consumed=4229, waiting=19892),
  ]
  assert sev(ctx(lines), K.check_broker_backlog) == "fail"
  lines = [status(600, depth=497), status(1200, depth=300)]
  assert sev(ctx(lines), K.check_broker_backlog) == "fail"


def test_broker_backlog_ignores_bursts_under_a_minute_of_consumption():
  """hpcperfstats01 2026-12-17 T2: 91-215 waiting on consecutive lines
  while consuming about 4400 per 10 min (under 30 s of throughput) failed
  the old zero-tolerance check; all consumers were up."""
  lines = [
    status(600, consumed=4660, waiting=109),
    status(1200, consumed=4627, waiting=90),
    status(1800, consumed=4344, waiting=111),
    status(2400, consumed=3303, waiting=215),
  ]
  assert sev(ctx(lines), K.check_broker_backlog) == "info"


def test_broker_backlog_fails_when_nothing_is_consumed():
  """A stopped consumer: any message waiting on two lines is a backlog."""
  lines = [
    status(600, consumed=0, waiting=5),
    status(1200, consumed=0, waiting=8),
  ]
  assert sev(ctx(lines), K.check_broker_backlog) == "fail"


def test_row_4_single_backlog_line_passes():
  """ls6's one 'waiting 4' line is not a backlog."""
  lines = [status(600, waiting=4), status(1200), status(1800)]
  assert sev(ctx(lines), K.check_broker_backlog) == "info"


def boot_ctx(
  tmp_path: Path,
  *,
  failed: int = 0,
  awaits: int = 0,
  restarts: int = 0,
  age: float = 120.0,
  rc: str = "0",
) -> K.ListendContext:
  """Return a T0 context whose tier dir holds a broker boot record."""
  (tmp_path / "rabbitmq_boot.txt").write_text(
    f"created={int(BASE - age)}\nrestart_count={restarts}\n"
    f"boot_failed={failed}\nsegment_writer_await={awaits}\n"
  )
  (tmp_path / "rabbitmq_boot.rc").write_text(rc + "\n")
  return K.context_for(tmp_path)("t0", [], None, BASE, BASE + 900)


def test_broker_boot_fails_on_the_ra_wal_replay_timeout(tmp_path: Path):
  """hpcperfstats02 2026-12-16: five BOOT FAILED restarts after a deploy."""
  (f,) = K.check_broker_boot(boot_ctx(tmp_path, failed=5, awaits=5, restarts=5))
  assert f.severity == "fail"
  assert "'BOOT FAILED'" in f.message and "RestartCount=5" in f.message
  assert "'ra_log_segment_writer,await'" in f.message
  assert f.actual["restart_count"] == 5


def test_broker_boot_fails_on_either_token(tmp_path: Path):
  (f,) = K.check_broker_boot(boot_ctx(tmp_path, awaits=1))
  assert f.severity == "fail"


def test_broker_boot_clean_is_info(tmp_path: Path):
  (f,) = K.check_broker_boot(boot_ctx(tmp_path))
  assert f.severity == "info" and "pass" in f.tags


def test_broker_boot_restart_without_token_warns(tmp_path: Path):
  (f,) = K.check_broker_boot(boot_ctx(tmp_path, restarts=2))
  assert f.severity == "warn" and f.actual == 2


def test_broker_boot_old_container_is_not_this_deploy(tmp_path: Path):
  """A pool deploy keeps the broker; its log may hold an older boot."""
  age = C.BROKER_RECREATE_SLACK_S + 60
  (f,) = K.check_broker_boot(boot_ctx(tmp_path, failed=3, age=age))
  assert f.severity == "n/a"


@pytest.mark.parametrize("rc", ["1", "124"])
def test_broker_boot_without_a_capture_is_skipped(tmp_path: Path, rc: str):
  (f,) = K.check_broker_boot(boot_ctx(tmp_path, failed=1, rc=rc))
  assert f.severity == "skipped"
  (g,) = K.check_broker_boot(
    K.context_for(tmp_path / "none")("t0", [], None, BASE, BASE + 900)
  )
  assert g.severity == "skipped"


def test_broker_boot_runs_at_t0_only():
  spec = next(s for s in K.CHECKS if s.id == "LISTEND-BROKER-BOOT")
  assert spec.tiers == ("t0",)


def test_row_11_measure_queue_leftover_warns(tmp_path: Path):
  """ls6/vista/horizon: <queue>_measure quorum, 363-991 ready, 0 consumers."""
  (tmp_path / "rabbitmq_queues.txt").write_text(
    f"{QUEUE}\tquorum\t0\t12\t16\n{QUEUE}_measure\tquorum\t991\t0\t0\n"
  )
  (tmp_path / "rabbitmq_queues.rc").write_text("0\n")
  cls = K.context_for(tmp_path)
  c = cls("t0", [], None, BASE, BASE + HOUR)
  (f,) = K.check_broker_unconsumed(c)
  assert f.severity == "warn" and f.actual == [f"{QUEUE}_measure"]


MEASURE = "stampede3" + C.CAMPAIGN_QUEUE_SUFFIX


def test_broker_unconsumed_fails_naming_only_the_non_campaign_queue():
  rows = rabbit(queue(MEASURE, ready=9, consumers=0), queue("other", 5, 0, 0))
  (f,) = K.check_broker_unconsumed(ctx([], rabbitmq=rows))
  assert f.severity == "fail" and f.actual == ["other"]
  assert MEASURE not in f.message


def test_broker_unconsumed_campaign_queue_one_leg_is_info():
  rows = rabbit(queue(), queue(MEASURE, ready=9, consumers=0))
  (f,) = K.check_broker_unconsumed(ctx([], rabbitmq=rows))
  assert f.severity == "info" and MEASURE in f.message


def test_broker_unconsumed_campaign_queue_leftover_warns():
  """ls6/vista/horizon killed-harness leftovers held 363-991 ready."""
  rows = rabbit(queue(), queue(MEASURE, ready=991, consumers=0))
  (f,) = K.check_broker_unconsumed(ctx([], rabbitmq=rows))
  assert f.severity == "warn" and f.actual == [MEASURE]
  assert C.CAMPAIGN_QUEUE_READY_WARN < 363


def _valkey(rh: int, rot: int, ident: int) -> dict:
  def p(n: int) -> dict:
    return {"count": n, "truncated": False, "age_histogram": {}}

  return {
    "valkey": {
      "prefixes": {
        "recent_host": p(rh),
        "ingest_rotation": p(rot),
        "monitor_identity": p(ident),
      }
    }
  }


def test_row_12_valkey_key_deficit_fails():
  """stampede3: 1521 / 1522 against 2128 recent_host (28 % short)."""
  (f,) = K.check_valkey_facts(
    ctx([], facts=_valkey(2128, 1521, 1522), end=25 * HOUR)
  )
  assert f.severity == "fail"
  assert f.actual["ingest_rotation"] == 1521


def test_row_12_valkey_within_22_keys_passes():
  """ls6: 666 recent_host, other families within 22."""
  c = ctx([], facts=_valkey(666, 644, 650), end=25 * HOUR)
  assert sev(c, K.check_valkey_facts) == "info"


def test_valkey_key_families_too_early_after_valkey_restart():
  """horizon T0 2026-12-06: 72 of 984 keys 19 min after a full redeploy.

  The redeploy restarted Valkey; hosts rewrite ingest_rotation and
  monitor_identity only on their next ``$`` rotation, so the deficit is
  too early before one rotation period and graded after it.
  """
  facts = _valkey(984, 72, 72)
  (f,) = K.check_valkey_facts(ctx([], facts=facts, end=19 * 60.0))
  assert f.severity == "skipped" and f.tags == [TOO_EARLY_TAG]
  late = ctx([], tier="t2", facts=facts, end=24 * HOUR)
  assert sev(late, K.check_valkey_facts) == "fail"


def test_valkey_join_lag_fails_even_when_young():
  """ls6 T0 2026-12-06: 289 of 664 fresh hosts lag recent_host."""
  facts = {
    **_valkey(664, 36, 37),
    "current_vs_recent_host": {
      "fresh_hosts": 664,
      "missing": 0,
      "lagging": 289,
    },
  }
  assert sev(ctx([], facts=facts, end=19 * 60.0), K.check_valkey_facts) == (
    "fail"
  )


# One pass and one fail per remaining check.


def test_log_window_short():
  assert sev(ctx(healthy(5)), K.check_log_window) == "info"
  c = ctx(healthy(5), log_first=BASE + 900)
  assert sev(c, K.check_log_window) == "warn"


def test_restarted_needs_clean_previous_exit():
  prev = {"boot": {}, "last_census": None}
  c = ctx(healthy(5), tier="t1", prev_summary=prev, restarted="uptime_s fell")
  assert sev(c, K.check_restarted) == "warn"
  bad = [
    x.replace("previous_exit=clean", "previous_exit=crashed")
    for x in healthy(5)
  ]
  c = ctx(bad, tier="t1", prev_summary=prev, restarted="uptime_s fell")
  assert sev(c, K.check_restarted) == "fail"
  assert sev(ctx([], tier="t1", prev_summary=prev), K.check_restarted) == "info"


def test_boot_ready_missing_after_limit_fails_and_early_skips():
  lines = [census(60), census(120), census(180)]
  assert sev(ctx(lines), K.check_boot_ready) == "fail"
  (f,) = K.check_boot_ready(ctx([], end=30.0))
  assert f.severity == "skipped" and TOO_EARLY_TAG in f.tags


def test_one_instance():
  assert sev(ctx(healthy(2)), K.check_one_instance) == "info"
  lines = [ln(i, "listend is already running") for i in range(2)]
  assert sev(ctx(lines), K.check_one_instance) == "fail"


@pytest.mark.parametrize(
  ("prev", "code", "reason", "want"),
  [
    ("clean", "143", "shutdown", "info"),
    ("crashed", "-", "-", "fail"),
    ("clean", "1", "error", "fail"),
    ("drain_killed", "-", "-", "warn"),
    ("none", "-", "-", "n/a"),
  ],
)
def test_previous_exit(prev, code, reason, want):
  line = (
    BOOT_OK.replace("previous_exit=clean", f"previous_exit={prev}")
    .replace("exit_code=143", f"exit_code={code}")
    .replace("exit_reason=shutdown", f"exit_reason={reason}")
  )
  assert sev(ctx([ln(5, line)]), K.check_previous_exit) == want


def test_last_exit_record():
  ok = {
    "last_exit": {"present": True, "record": {"state": "running", "pid": 7}}
  }
  assert sev(ctx(healthy(2), facts=ok), K.check_last_exit_record) == "info"
  stop = {"last_exit": {"present": True, "record": {"state": "exited"}}}
  assert sev(ctx(healthy(2), facts=stop), K.check_last_exit_record) == "fail"
  gone = {"last_exit": {"present": False}}
  assert sev(ctx(healthy(2), facts=gone), K.check_last_exit_record) == "fail"


def test_roles():
  assert sev(ctx(healthy(2)), K.check_roles) == "info"
  lines = [x for x in healthy(2) if "role=archive-N" not in x]
  assert sev(ctx(lines), K.check_roles) == "fail"
  lines = [*healthy(2), ln(3, "listend thread_start role=idle-monitor")]
  assert sev(ctx(sorted(lines)), K.check_roles) == "fail"


def test_config():
  assert sev(ctx(healthy(2)), K.check_config) == "info"
  lines = [
    *healthy(2),
    ln(1, "listend amqp consumer=0 prefetch=32 frame_max=8"),
  ]
  assert sev(ctx(sorted(lines)), K.check_config) == "fail"
  lines = [*healthy(2), ln(1, "WARN: estimated Django PG slot peak 900")]
  assert sev(ctx(sorted(lines)), K.check_config) == "warn"


def test_psycopg_impl():
  """hpcperfstats04 2026-12-08: the 3.14t pipeline loaded psycopg's ctypes
  implementation; a free-threaded listend boot that reports
  ``psycopg_impl=python`` fails, a GIL one warns."""
  assert sev(ctx(healthy(2)), K.check_psycopg_impl) == "info"
  slow = PYTHON_ABI.replace("impl=c", "impl=python")
  assert sev(ctx([ln(0, slow)]), K.check_psycopg_impl) == "fail"
  gil = slow.replace("Py_GIL_DISABLED=1", "Py_GIL_DISABLED=0")
  assert sev(ctx([ln(0, gil)]), K.check_psycopg_impl) == "warn"
  old = PYTHON_ABI.replace(" psycopg_impl=c", "")
  assert sev(ctx([ln(0, old)]), K.check_psycopg_impl) == "n/a"


def test_archive_pool():
  assert sev(ctx(healthy(2)), K.check_archive_pool) == "info"
  lines = healthy(2, alive="consume:16/16,archive:31/32,db:0/0")
  assert sev(ctx(lines), K.check_archive_pool) == "fail"
  lines = [ln(0, "listend amqp consumers=16")]
  lines.append(ln(1, "listend archive pool started threads=16"))
  assert sev(ctx(lines), K.check_archive_pool) == "fail"


def test_archive_pool_unknown_consumers_while_broker_refuses():
  """hpcperfstats02 2026-12-21: the broker never booted, so listend logged
  no consumer count and its census said ``consuming=0/0``; the check failed
  with "expected 2 x 0 consumers" instead of treating the count as
  unknown."""
  lines = [ln(1, "listend archive pool started threads=32")]
  lines.append(census(60, consuming="0/0"))
  c = ctx(sorted(lines))
  assert c.consumers is None
  assert sev(c, K.check_archive_pool) != "fail"


def test_db_pool():
  assert sev(ctx(healthy(2)), K.check_db_pool) == "info"
  lines = [*healthy(2), ln(1, "listend db ingest pool started workers=32")]
  assert sev(ctx(sorted(lines)), K.check_db_pool) == "fail"


def test_queue_declare():
  assert sev(ctx(healthy(2)), K.check_queue_declare) == "info"
  c = ctx(healthy(2), rabbitmq=rabbit(queue(kind="classic")))
  assert sev(c, K.check_queue_declare) == "fail"
  lines = [
    ln(
      1,
      "ACTION_REQUIRED kind=queue_declare_rejected Error establishing"
      " RabbitMQ connection: 406",
    )
  ]
  assert sev(ctx(lines), K.check_queue_declare) == "fail"


def test_broker_consumers():
  assert sev(ctx(healthy(2)), K.check_broker_consumers) == "info"
  c = ctx(healthy(2), rabbitmq=rabbit(queue(consumers=12)))
  assert sev(c, K.check_broker_consumers) == "fail"


def test_broker_unconsumed_passes_when_all_consumed():
  assert sev(ctx([]), K.check_broker_unconsumed) == "info"


def test_consume_progress():
  assert sev(ctx(healthy(5)), K.check_consume_progress) == "info"
  lines = [ln(5, BOOT_OK), census(60), census(120)]
  c = ctx(lines, rabbitmq=rabbit(queue(ready=50)))
  assert sev(c, K.check_consume_progress) == "fail"
  assert sev(ctx(lines), K.check_consume_progress) == "n/a"


def test_consume_stall():
  assert sev(ctx(healthy(2)), K.check_consume_stall) == "info"
  lines = healthy(2, busy_idle_s="consume:900,archive:0,db:0")
  assert sev(ctx(lines), K.check_consume_stall) == "fail"
  c = ctx(healthy(2, last_msg_age_s=900), rabbitmq=rabbit(queue(ready=9)))
  assert sev(c, K.check_consume_stall) == "fail"


def test_broker_ready_growth_across_tiers_fails():
  prev = {"rabbitmq": {"ready": 10, "pinned": False}}
  c = ctx(
    healthy(30),
    tier="t1",
    prev_summary=prev,
    rabbitmq=rabbit(queue(ready=500)),
  )
  assert sev(c, K.check_broker_backlog) == "fail"


def test_archive_stall():
  assert sev(ctx(healthy(2)), K.check_archive_stall) == "info"
  lines = healthy(2, busy_idle_s="consume:0,archive:400,db:0")
  assert sev(ctx(lines), K.check_archive_stall) == "fail"


def test_archive_progress():
  assert sev(ctx(healthy(3)), K.check_archive_progress) == "info"
  assert sev(
    ctx(healthy(3, archive_err_total=1)), K.check_archive_progress
  ) == ("fail")
  assert sev(ctx(healthy(3, archived_total=0)), K.check_archive_progress) == (
    "fail"
  )


def test_ack():
  assert sev(ctx(healthy(3)), K.check_ack) == "info"
  assert sev(ctx(healthy(3, acked_total=10**6)), K.check_ack) == "fail"
  lines = [
    *healthy(3),
    ln(50, "threadsafe basic_ack failed: (406, 'unknown delivery tag 9')"),
  ]
  assert sev(ctx(sorted(lines)), K.check_ack) == "fail"


def test_unacked_pinned():
  assert sev(ctx(healthy(2)), K.check_unacked_pinned) == "info"
  c = ctx(healthy(2), rabbitmq=rabbit(queue(unacked=512)))
  assert sev(c, K.check_unacked_pinned) == "warn"
  prev = {"rabbitmq": {"ready": 0, "pinned": True}}
  c = ctx(
    healthy(2),
    tier="t1",
    prev_summary=prev,
    rabbitmq=rabbit(queue(unacked=512)),
  )
  assert sev(c, K.check_unacked_pinned) == "fail"


def test_nack():
  assert sev(ctx(healthy(3)), K.check_nack) == "info"
  assert sev(ctx(healthy(3, nack_error_total=2)), K.check_nack) == "fail"
  lines = [
    ln(
      5,
      "ACTION_REQUIRED kind=archive_write_failed Error processing"
      " message; leaving on server: [Errno 28]",
    )
  ]
  assert sev(ctx(lines), K.check_nack) == "fail"


def test_archive_hold():
  """A full archive disk holds deliveries; the smoke fails on it."""
  assert sev(ctx(healthy(3)), K.check_archive_hold) == "info"
  assert (
    sev(ctx(healthy(3, archive_hold_total=4)), K.check_archive_hold) == "fail"
  )
  stop = ln(
    5,
    "ACTION_REQUIRED kind=archive_write_failed listend archive hold:"
    " consume stopped until the archive write succeeds: [Errno 28] No"
    " space left on device error_type=OSError suppressed_n=0",
    "archive-3",
  )
  assert sev(ctx([stop]), K.check_archive_hold) == "fail"
  waiting = ln(9, "listend archive hold waiting held=2 paused_s=600 retry_s=5")
  assert sev(ctx([*healthy(3), waiting]), K.check_archive_hold) == "fail"
  assert sev(ctx([]), K.check_archive_hold) == "skipped"


def test_broker_policy():
  """The ingest queue must not keep a quorum delivery limit."""
  assert sev(ctx(healthy(3)), K.check_broker_policy) == "info"
  missing = healthy(3, broker_policy="missing")
  assert sev(ctx(missing), K.check_broker_policy) == "fail"
  line = ln(
    5,
    "ACTION_REQUIRED kind=broker_policy_missing listend broker policy"
    " queue=stats state=missing detail=shadowed_by=site suppressed_n=0",
    "amqp-consumer-0",
  )
  assert sev(ctx([*missing, line]), K.check_broker_policy) == "fail"
  older = healthy(3, broker_policy="-")
  assert sev(ctx([*older, line]), K.check_broker_policy) == "fail"
  assert sev(ctx(older), K.check_broker_policy) == "skipped"
  assert sev(ctx([]), K.check_broker_policy) == "skipped"


def test_broker_policy_check_that_failed_once_at_boot():
  """A boot timeout that a later check cleared is not a failure."""
  line = ln(
    5,
    "ACTION_REQUIRED kind=broker_policy_missing listend broker policy"
    " queue=ls6 state=missing detail=error_type=TimeoutError",
    "amqp-consumer-0",
  )
  found = K.check_broker_policy(ctx([line, *healthy(3)]))
  assert [f.severity for f in found] == ["info"]
  assert "1 earlier check" in found[0].message


def test_rotation():
  assert sev(ctx(healthy(3), tier="t1"), K.check_rotation) == "info"
  lines = healthy(3, last_rotate_age_s=30000)
  assert sev(ctx(lines, tier="t1"), K.check_rotation) == "fail"
  flat = [census(60, consumed_total=1), census(120, consumed_total=900)]
  assert sev(ctx(flat, tier="t1"), K.check_rotation) == "fail"


def test_rotation_segments():
  good = {
    "archive": {
      "newest_hosts": [
        {"host": "c1", "digit_segments": 3, "segments_truncated": False}
      ]
    }
  }
  c = ctx(healthy(3), tier="t2", facts=good)
  assert sev(c, K.check_rotation_segments) == "info"
  bad = {
    "archive": {
      "newest_hosts": [
        {"host": "c1", "digit_segments": 0, "segments_truncated": False}
      ]
    }
  }
  c = ctx(healthy(3), tier="t2", facts=bad)
  assert sev(c, K.check_rotation_segments) == "fail"


def test_valkey():
  assert sev(ctx(healthy(3)), K.check_valkey) == "info"
  assert sev(ctx(healthy(3, valkey_drop_total=1)), K.check_valkey) == "fail"
  assert sev(ctx(healthy(3, recent_host_idle_s=900)), K.check_valkey) == "fail"
  err = [ln(5, BOOT_OK.replace("valkey=ok", "valkey=err"))]
  assert sev(ctx(err), K.check_valkey) == "fail"


def test_valkey_join_skips_hosts_silent_since_before_the_start():
  """hpcperfstats02/03 T0 2026-12-07: 1 of 665 and 2 of 861 fresh hosts
  had no recent_host. Each host's current file was older than the time
  since StartedAt: written before the redeploy, whose Valkey restart
  empties recent_host, and the host had not sent since."""
  samples = [
    {"host": "a.x", "current_age_s": 1357.8, "recent_host_age_s": None},
    {"host": "b.x", "current_age_s": 1467.0, "recent_host_age_s": None},
  ]
  facts = {
    "collected_at": BASE + 1200.0,
    "current_vs_recent_host": {
      "fresh_hosts": 861,
      "missing": 2,
      "lagging": 0,
      "samples": samples,
      "samples_truncated": 0,
    },
  }
  (f,) = K.check_valkey_facts(ctx([], facts=facts, end=1200.0))
  assert f.severity == "info"
  assert f.actual["join"]["before_start"] == 2
  samples[0]["current_age_s"] = 600.0
  assert sev(ctx([], facts=facts, end=1200.0), K.check_valkey_facts) == ("warn")


def test_valkey_facts_join_lag_fails():
  facts = {
    "current_vs_recent_host": {"fresh_hosts": 100, "missing": 5, "lagging": 0}
  }
  assert sev(ctx([], facts=facts), K.check_valkey_facts) == "fail"
  facts["current_vs_recent_host"]["missing"] = 1
  assert sev(ctx([], facts=facts), K.check_valkey_facts) == "warn"


def _db_on(n: int = 3, **last: object) -> list[str]:
  lines = [
    x.replace("db_ingest=off", "db_ingest=on")
    for x in healthy(n, **last)
    if "db ingest disabled" not in x
  ]
  return sorted([*lines, ln(1, "listend db ingest pool started workers=32")])


def test_live_db_off_is_na():
  for fn in (
    K.check_live_db_submit,
    K.check_live_db_write,
    K.check_live_db_backpressure,
  ):
    assert sev(ctx(healthy(3), tier="t1"), fn) == "n/a"


def test_live_db_submit():
  lines = _db_on(3, db_submit_total=600, db_ok_total=600)
  assert sev(ctx(lines), K.check_live_db_submit) == "info"
  lines = _db_on(3, db_submit_total=600, db_drop_total=60)
  assert sev(ctx(lines), K.check_live_db_submit) == "fail"
  assert sev(ctx(_db_on(3)), K.check_live_db_submit) == "fail"


def test_live_db_submit_drop_fail_cites_the_drop_stack_samples():
  """hpcperfstats01 2026-12-21: drop bursts no py-spy could catch. The
  drop finding carries the parse threads' stack samples as evidence; the
  sample's failure WARNING is not a sample."""
  stack = (
    "listend db ingest drop stack shard=7 qsize=93 bytes=268000000"
    " drops=5812 suppressed_n=4 n=1 threads=listend-db-7"
    " stack=threading.py:373:wait < listend_db_ingest.py:1203:_flush"
  )
  failed = "WARNING listend db ingest drop stack failed: RuntimeError: x"
  lines = _db_on(3, db_submit_total=600, db_drop_total=60)
  lines = sorted([*lines, ln(100, stack, "archive-3"), ln(101, failed)])
  (f,) = K.check_live_db_submit(ctx(lines))
  assert f.severity == "fail"
  assert stack in (f.body_excerpt or "")
  assert failed not in (f.body_excerpt or "")


def test_live_db_write():
  lines = _db_on(3, db_submit_total=600, db_ok_total=600)
  assert sev(ctx(lines), K.check_live_db_write) == "info"
  lines = _db_on(3, db_submit_total=600, db_ok_total=500, db_err_total=3)
  assert sev(ctx(lines), K.check_live_db_write) == "fail"
  lines = _db_on(3) + [
    ln(9 + i, "ERROR: listend db ingest worker dead; respawning index=1")
    for i in range(2)
  ]
  assert sev(ctx(sorted(lines)), K.check_live_db_write) == "fail"


def test_live_db_backpressure():
  lines = _db_on(30)
  assert sev(ctx(lines, tier="t1"), K.check_live_db_backpressure) == "info"
  paused = "; db_ingest queue_drops=0 pause_enters=1 pause_s=600 paused=1"
  lines = [status(600 * i, extra=paused) for i in (1, 2)]
  lines = sorted(_db_on(30) + lines)
  assert sev(ctx(lines, tier="t1"), K.check_live_db_backpressure) == "fail"


def _codon(status: str | None, abi: str = "cp314t", **last: object):
  token = "" if status is None else f" codon_parse={status}"
  return [
    x.replace("db_workers=0", f"db_workers=32{token}").replace(
      "abi=cp314t", f"abi={abi}"
    )
    for x in _db_on(3, **last)
  ]


def test_live_db_codon_enabled_is_info():
  got = K.check_live_db_codon(ctx(_codon("enabled")))[0]
  assert (got.severity, got.message) == (
    "info",
    "codon_parse=enabled on abi=cp314t",
  )


def test_live_db_codon_disabled_on_the_pipeline_interpreter_fails():
  got = K.check_live_db_codon(ctx(_codon("disabled")))[0]
  assert got.severity == "fail"
  assert "codon_parse=disabled on abi=cp314t" in got.message


def test_live_db_codon_disabled_on_a_gil_interpreter_warns():
  assert sev(ctx(_codon("disabled", abi="cp314")), K.check_live_db_codon) == (
    "warn"
  )


def test_live_db_codon_without_the_token_is_skipped():
  assert sev(ctx(_codon(None)), K.check_live_db_codon) == "skipped"


def test_live_db_codon_fails_on_a_parse_failure_line():
  warn = ln(
    30,
    "WARN: listend db ingest sample parse failed host=c1.x"
    " error_type=RuntimeError error=codon worker EOF suppressed_n=0",
    "listend-db-3",
  )
  lines = [*_codon("enabled"), warn]
  got = K.check_live_db_codon(ctx(sorted(lines)))[0]
  assert got.severity == "fail"
  assert "1 WARN lines" in got.message


def test_live_db_codon_fails_when_parse_errors_rise():
  lines = _codon("enabled", db_parse_err_total=4)
  got = K.check_live_db_codon(ctx(lines))[0]
  assert got.severity == "fail"
  assert "db_parse_err_total +4" in got.message


def test_live_db_codon_is_na_with_live_db_off():
  assert sev(ctx(healthy(3)), K.check_live_db_codon) == "n/a"


def _complete_sample(db_n: int, missing: list[str], **kw: object) -> dict:
  row = {
    "segment": "/a/c1.x/1796000000",
    "host": "c1.x",
    "second": 1796000600,
    "expected_n": 3,
    "db_n": db_n,
    "missing_n": len(missing),
    "missing": missing,
    "extra_n": 0,
    "db_error": None,
  }
  row.update(kw)
  return row


def _complete_facts(*samples: dict, parse_errors=()) -> dict:
  return {
    "live_db_complete": {
      "listend_started_at": BASE,
      "scan": {
        "hosts": 9,
        "hosts_with_segment": 1,
        "oversize": 0,
        "truncated": False,
      },
      "segments": 1,
      "parse_errors": list(parse_errors),
      "samples": list(samples),
    }
  }


def test_live_db_complete_fails_on_an_incomplete_sample():
  facts = _complete_facts(
    _complete_sample(3, []),
    _complete_sample(2, ["mem/MemFree/"], second=1796001200),
  )
  got = K.check_live_db_complete(ctx(_db_on(3), tier="t1", facts=facts))[0]
  assert got.severity == "fail"
  assert "c1.x @1796001200 has 2 of 3 keys, missing mem/MemFree/" in (
    got.message
  )


def test_live_db_complete_passes_when_every_sample_is_complete():
  facts = _complete_facts(_complete_sample(3, []), _complete_sample(3, []))
  got = K.check_live_db_complete(ctx(_db_on(3), tier="t2", facts=facts))[0]
  assert got.severity == "info"
  assert got.message == "2 sampled seconds complete"


def test_live_db_complete_fails_on_an_absent_settled_live_sample():
  """hpcperfstats04 2026-12-18: listend wrote every sample 6 h early, so
  the live segment's seconds were absent; this check graded them info."""
  facts = _complete_facts(
    _complete_sample(3, []),
    _complete_sample(0, ["a/b/", "c/d/", "e/f/"], second=1796001200),
  )
  got = K.check_live_db_complete(ctx(_db_on(3), tier="t1", facts=facts))[0]
  assert got.severity == "fail"
  assert got.message.startswith(
    "1 of 2 settled live seconds are not in host_data"
  )
  assert "c1.x @1796001200" in got.message


def test_live_db_complete_is_na_with_live_db_off():
  facts = _complete_facts(_complete_sample(2, ["mem/MemFree/"]))
  got = K.check_live_db_complete(ctx(healthy(3), tier="t1", facts=facts))
  assert got[0].severity == "n/a"


@pytest.mark.parametrize(
  "facts",
  [
    None,
    {"live_db_complete": {"skipped": "no live segment opened after"}},
    _complete_facts(_complete_sample(2, ["m/e/"], db_error="timeout")),
    _complete_facts(parse_errors=["/a/c1.x/1: ValueError: bad"]),
  ],
)
def test_live_db_complete_skips_without_a_readable_sample(facts):
  got = K.check_live_db_complete(ctx(_db_on(3), tier="t1", facts=facts))
  assert got[0].severity == "skipped"


def test_census_alive():
  assert sev(ctx(healthy(10), end=601.0), K.check_census_alive) == "info"
  lines = [census(60), census(500)]
  assert sev(ctx(lines, end=560.0), K.check_census_alive) == "fail"
  lines = [*healthy(2), ln(100, "listend census census_error=KeyError")]
  assert sev(ctx(sorted(lines), end=130.0), K.check_census_alive) == "fail"


def test_census_status_gap_fails():
  lines = [census(60 * m) for m in range(1, 41)]
  lines += [status(60), status(2000)]
  assert sev(ctx(sorted(lines), end=2400.0), K.check_census_alive) == "fail"


def test_census_totals():
  assert sev(ctx(healthy(3)), K.check_census_totals) == "info"
  lines = [census(60, consumed_total=900), census(120, consumed_total=10)]
  assert sev(ctx(lines), K.check_census_totals) == "fail"


def test_queue_probe():
  rows = [status(600 * i) for i in range(1, 4)]
  assert sev(ctx(rows), K.check_queue_probe) == "info"
  rows = [status(600 * i, waiting="n/a") for i in range(1, 4)]
  assert sev(ctx(rows), K.check_queue_probe) == "fail"


def test_reconnect_rising():
  assert sev(ctx(healthy(8)), K.check_reconnect_rising) == "info"
  lines = [census(60 * i, reconnect_total=i) for i in range(1, 8)]
  assert sev(ctx(lines), K.check_reconnect_rising) == "fail"


def test_watcher():
  ok = [
    ln(300 * i, "[rabbitmq-watcher] mem_used_gib=1.0", "", "rw")
    for i in range(13)
  ]
  assert sev(ctx([], watcher=ok), K.check_watcher) == "info"
  band = [
    *ok,
    ln(
      100, "[rabbitmq-watcher] ERROR threshold_gib=40 mem_used_gib=41", "", "rw"
    ),
  ]
  assert sev(ctx([], watcher=sorted(band)), K.check_watcher) == "fail"
  assert sev(ctx([], watcher=ok[:2]), K.check_watcher) == "fail"


@pytest.mark.parametrize(
  ("tier", "tokens", "want"),
  [
    ("t1", "limit=1000000000000 alarm=0", "info"),
    ("t1", "limit=1000000000000 alarm=1", "fail"),
    ("t0", "limit=50000000 alarm=0", "warn"),
    ("t1", "limit=50000000 alarm=0", "fail"),
    ("t1", "", "skipped"),
  ],
)
def test_broker_disk_limit(tier, tokens, want):
  tokens = tokens.replace("limit=", "disk_free_limit_bytes=").replace(
    "alarm=", "disk_free_bytes=9 disk_alarm="
  )
  lines = [
    ln(0, "[rabbitmq-watcher] mem_used_gib=1.0", "", "rw"),
    ln(300, f"[rabbitmq-watcher] mem_used_gib=1.0 {tokens}", "", "rw"),
  ]
  c = ctx([], watcher=lines)
  c.tier = tier
  assert sev(c, K.check_broker_disk_limit) == want


def test_watcher_lines_come_from_the_tier_log(tmp_path: Path):
  (tmp_path / "pipeline.log").write_text(
    ln(10, "[rabbitmq-watcher] mem_used_gib=1.0", "main", "rabbitmq_watcher")
    + "\n"
    + ln(20, "Error while consuming from RabbitMQ: (1, 1)")
    + "\n"
  )
  c = K.context_for(tmp_path)("t0", [], None, BASE, BASE + 60)
  (rec,) = c.watcher
  assert "WATCHER-LINE" in rec.sig_ids


def test_component_errors():
  assert sev(ctx(healthy(2)), K.check_component_errors) == "info"
  lines = [
    *healthy(2),
    ln(9, "ERROR: unexpected KeyError in archive 12"),
    ln(10, "ERROR: unexpected KeyError in archive 13"),
  ]
  (f,) = K.check_component_errors(ctx(sorted(lines)))
  assert f.severity == "fail" and f.actual == {"lines": 2}


# Images without the listend telemetry lines.


def test_old_image_log_skips_every_census_dependent_check():
  """An image that logs only the 600 s line and boot lines grades nothing."""
  lines = [
    ln(0, "listend amqp consumers=16"),
    ln(1, "listend archive pool started threads=32"),
    ln(2, "Beginning Consume from queue: stats", "amqp-consumer-0"),
  ] + [status(600 * i) for i in range(1, 6)]
  facts = {"last_exit": {"present": False}}
  c = ctx(lines, end=3300.0, facts=facts)
  for spec in K.CHECKS:
    if spec.id not in K.CENSUS_DEPENDENT:
      continue
    (f,) = spec.fn(c)
    assert f.severity == "skipped", (spec.id, f.severity, f.message)


def test_too_early_marks_every_component():
  c = ctx([], end=60.0)
  assert set(K.too_early(c)) == {x.name for x in C.REGISTRY}
  assert K.too_early(ctx(healthy(3))) == {}


def test_summary_extra_records_ready_and_pinned():
  c = ctx(healthy(2), rabbitmq=rabbit(queue(ready=3, unacked=512)))
  assert K.summary_extra(c) == {"rabbitmq": {"ready": 3, "pinned": True}}


def test_context_reads_capture_from_the_tier_dir(tmp_path: Path):
  c = K.context_for(tmp_path)("t0", [], None, BASE, BASE + 1)
  assert c.rabbitmq["status"] == "missing"
  assert os.fspath(c.tier_dir) == os.fspath(tmp_path)


def _broker_wait(sec: float, waited: float, attempts: int) -> str:
  return ln(
    sec,
    f"listend broker_wait waited_s={waited} attempts={attempts}"
    f" suppressed_n={max(0, attempts - 1)}"
    " error_type=AMQPConnectionError error=Connection refused",
  )


def test_boot_ready_window_starts_at_broker_ready():
  """hpcperfstats03 T0: the broker accepted 85 s after listend started."""
  lines = [census(60), _broker_wait(0, 0.0, 1), _broker_wait(30, 30.0, 31)]
  lines += [ln(85, "listend broker_ready waited_s=85.0 attempts=86")]
  (f,) = K.check_boot_ready(ctx(sorted(lines), end=150.0))
  assert f.severity == "skipped" and TOO_EARLY_TAG in f.tags
  assert "after broker_ready" in f.message
  lines.append(ln(95, BOOT_OK))
  (f,) = K.check_boot_ready(ctx(sorted(lines), end=150.0))
  assert f.severity == "info"
  assert "broker accepted after 85.0s" in f.message


def test_boot_ready_missing_while_broker_refuses_fails_with_reason():
  lines = [census(60), census(120)]
  lines += [_broker_wait(30 * i, 30.0 * i, 30 * i + 1) for i in range(5)]
  (f,) = K.check_boot_ready(ctx(sorted(lines), end=150.0))
  assert f.severity == "fail"
  assert "broker still refused connections (5 broker_wait lines" in f.message
  assert "error_type=AMQPConnectionError" in f.message


def test_rate_limited_connect_errors_count_their_suppressed_lines():
  lines = [
    ln(10, "Error establishing RabbitMQ connection: x error_type=E"),
    ln(
      40,
      "Error establishing RabbitMQ connection: x error_type=E suppressed_n=15",
    ),
    ln(50, BOOT_OK.replace("consuming=16/16", "consuming=9/16")),
  ]
  (f,) = K.check_boot_ready(ctx(lines))
  assert f.severity == "fail" and f.actual["connect_errors"] == 17
  (f,) = K.check_amqp_errors(ctx(lines))
  assert f.severity == "fail" and f.actual["connect_errors"] == 17


def test_consuming_counts_throttled_connect_errors_with_suppressed_n():
  """One connect-error line per throttle window stands for every held one."""
  lines = healthy(10)
  lines += [census(600 + 60 * i, consuming="3/16") for i in range(1, 4)]
  lines += [
    ln(601, "Error establishing RabbitMQ connection: x error_type=E"),
    ln(
      660,
      "Error establishing RabbitMQ connection: x error_type=E suppressed_n=79",
    ),
  ]
  (f,) = K.check_consuming(ctx(sorted(lines)))
  assert f.severity == "fail" and f.actual["connect_errors"] == 81
  assert "81 'Error establishing RabbitMQ connection'" in f.message


def test_broker_wait_lines_do_not_fail_amqp_errors():
  lines = [_broker_wait(30 * i, 30.0 * i, 30 * i + 1) for i in range(3)]
  lines += [ln(85, "listend broker_ready waited_s=85.0 attempts=86")]
  lines += [ln(95, BOOT_OK)]
  (f,) = K.check_amqp_errors(ctx(lines))
  assert f.severity == "info" and f.actual["broker_wait_lines"] == 3


def _sentinel_facts(missing=(), series_n=2, errors=(None,)) -> dict:
  hosts = [
    {
      "host": f"c{i}.x",
      "series_n": 0 if i or e else series_n,
      "missing_n": 0,
      "db_error": e,
    }
    for i, e in enumerate(errors)
  ]
  return {
    "sentinel_summary": {
      "window": {"lo": BASE, "hi": BASE + 3600.0},
      "hosts": hosts,
      "series_n": series_n,
      "covered_n": series_n - len(missing),
      "missing_n": len(missing),
      "missing": list(missing),
    }
  }


def _sentinel_missing(host="c0.x", code=-14) -> dict:
  return {
    "host": host,
    "type": "host_cpu_hw",
    "event": "fp_arith_inst_retired_256b_packed_double",
    "dev": "",
    "code": code,
    "rows": 40,
    "first": BASE + 100.0,
    "last": BASE + 3000.0,
  }


def test_sentinel_summary_fails_on_codes_without_a_summary_run():
  """A lost host_sentinel_summary merge leaves -13 / -14 rows that Job
  Detail cannot explain; the merge only logs ERROR."""
  facts = _sentinel_facts([_sentinel_missing(), _sentinel_missing(code=-13)])
  got = K.check_sentinel_summary(ctx(healthy(3), tier="t1", facts=facts))[0]
  assert got.severity == "fail"
  assert got.message.startswith(
    "2 of 2 sentinel series (-13 / -14) in host_data have no"
    " host_sentinel_summary run"
  )
  assert "c0.x host_cpu_hw/fp_arith_inst_retired_256b_packed_double" in (
    got.message
  )


def test_sentinel_summary_passes_when_every_series_has_a_run():
  got = K.check_sentinel_summary(
    ctx(healthy(3), tier="t2", facts=_sentinel_facts())
  )[0]
  assert got.severity == "info"
  assert (
    got.message == "2 sentinel series (-13 / -14) on 1 hosts all summarized"
  )


def test_sentinel_summary_is_na_before_the_fleet_sends_codes():
  got = K.check_sentinel_summary(
    ctx(healthy(3), tier="t0", facts=_sentinel_facts(series_n=0))
  )[0]
  assert got.severity == "n/a"
  assert "no sampled host sent -13 / -14" in got.message


@pytest.mark.parametrize(
  "facts",
  [
    None,
    {"sentinel_summary": {"skipped": "no archive host"}},
    _sentinel_facts(series_n=0, errors=("timeout", "timeout")),
  ],
)
def test_sentinel_summary_skips_without_a_readable_host(facts):
  got = K.check_sentinel_summary(ctx(healthy(3), tier="t1", facts=facts))
  assert got[0].severity == "skipped"


def test_sentinel_summary_is_registered_for_every_tier():
  spec = next(s for s in K.CHECKS if s.id == "LISTEND-SENTINEL-SUMMARY")
  assert set(spec.tiers) == {"t0", "t1", "t2"}


def test_space_pause_fails_while_paused_and_warns_after_it():
  assert sev(ctx(healthy(3)), K.check_space_pause) == "info"
  paused = healthy(3, space_paused_s=900)
  got = K.check_space_pause(ctx(paused))[0]
  assert got.severity == "fail"
  assert "consume stopped for 900 s" in got.message
  over = [
    *healthy(3),
    ln(
      30,
      "listend space pause: consume stopped free=3.2T floor=3.3T"
      " resume=3.8T suppressed_n=0",
    ),
  ]
  assert sev(ctx(over), K.check_space_pause) == "warn"
  assert sev(ctx([]), K.check_space_pause) == "skipped"


@pytest.mark.parametrize(
  ("last", "want", "text"),
  [
    ({}, "info", "least 170000 s"),
    ({"spool_left_min_s": -5}, "info", "least -5 s"),
    ({"space_paused_s": 600}, "info", "least 170000 s"),
    (
      {"space_paused_s": 600, "spool_left_min_s": 500},
      "fail",
      "c1.x can spool 500 s more",
    ),
    (
      {"hold_paused_s": 90, "spool_left_min_s": -5},
      "fail",
      "c1.x can spool 0 s more",
    ),
    (
      {
        "space_paused_s": 90_000,
        "spool_left_min_s": "-",
        "spool_unknown_n": 7,
      },
      "fail",
      "7 nodes without a report can spool 82800 s more",
    ),
    ({"spool_fallback_n": 2}, "warn", "2 nodes cannot use their disk spool"),
    ({"spool_dropped": 3}, "warn", "dropped 3 samples"),
  ],
)
def test_spool_deadline(last, want, text):
  got = K.check_spool_deadline(ctx(healthy(3, **last)))[0]
  assert (got.severity, text in got.message) == (want, True), got.message


def test_repeat_headers_fails_on_a_sample_archived_twice():
  facts = {
    "repeat_headers": {
      "hosts_read": 2,
      "headers": 40,
      "repeat_n": 1,
      "repeats": [
        {"host": "c1.x", "header": "1796000000.5 7 c1.x", "copies": 2}
      ],
    }
  }
  got = K.check_repeat_headers(ctx(healthy(3), facts=facts))[0]
  assert got.severity == "fail"
  assert "1796000000.5 7 c1.x x2" in got.message
  facts["repeat_headers"].update(repeat_n=0, repeats=[])
  assert sev(ctx(healthy(3), facts=facts), K.check_repeat_headers) == "info"
  assert sev(ctx(healthy(3)), K.check_repeat_headers) == "skipped"

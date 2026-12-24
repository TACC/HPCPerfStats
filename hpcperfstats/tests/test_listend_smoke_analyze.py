"""listend_smoke analyzer CLI end to end, without Django.

A tier dir is built the way the deploy smoke wrapper leaves it:
``pipeline.log``, ``facts.json``, ``log_capture_end`` and the
``rabbitmq_queues.txt`` / ``.rc`` and ``rabbitmq_boot.txt`` / ``.rc``
captures. ``python3 -m
listend_smoke.analyze`` then writes ``summary.json``, ``report.json`` and
``report.md``, prints ``listend-smoke: exit=<n> report=<path>`` last and
exits with that code.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from hpcperfstats.tests.sync_smoke_import import HARNESS_PARENT
from hpcperfstats.tests.test_listend_smoke_checks import (
  BASE,
  QUEUE,
  healthy,
  ln,
  status,
)

# isort: off
# smoke_core resolves only after sync_smoke_import put it on sys.path.
from smoke_core import report as R
# isort: on

DEPLOY_ID = "20261204T180700Z-90722294517c"
FACTS = {
  "schema_version": 1,
  "archive": {
    "hosts": 1,
    "short_name_hosts": 0,
    "current_present": 1,
    "age_histogram": {},
    "newest_hosts": [
      {
        "host": "c1.example",
        "current_age_s": 5,
        "size": 10,
        "digit_segments": 2,
        "segments_truncated": False,
      }
    ],
  },
  "last_exit": {"present": True, "record": {"state": "running", "pid": 7}},
  "sentinel_summary": {
    "window": {"lo": BASE, "hi": BASE + 3600.0},
    "hosts": [
      {"host": "c1.example", "series_n": 1, "missing_n": 0, "db_error": None}
    ],
    "series_n": 1,
    "covered_n": 1,
    "missing_n": 0,
    "missing": [],
  },
  "repeat_headers": {
    "hosts_read": 1,
    "headers": 9,
    "repeat_n": 0,
    "repeats": [],
  },
  "errors": [],
}
WATCHER = (
  "[rabbitmq-watcher] mem_used_gib=1.0 mem_used_bytes=1 connections=9"
  " disk_free_bytes=9000000000000 disk_free_limit_bytes=1000000000000"
  " disk_alarm=0"
)


def tier_dir(
  root: Path, tier: str, lines: list[str], end: float, facts: dict | None
) -> Path:
  deploy = root / "deploy" / DEPLOY_ID
  d = deploy / f"listend_{tier}"
  d.mkdir(parents=True)
  os.chmod(deploy, 0o700)
  os.chmod(d, 0o700)
  watcher = [
    ln(300 * i + 2, WATCHER, "main", "rabbitmq_watcher")
    for i in range(int(end // 300) + 1)
  ]
  files = {
    "pipeline.log": "\n".join(sorted(lines + watcher)) + "\n",
    "log_capture_end": f"{int(BASE + end)}\n",
    "rabbitmq_queues.txt": f"{QUEUE}\tquorum\t0\t5\t16\n",
    "rabbitmq_queues.rc": "0\n",
    "rabbitmq_boot.txt": f"created={int(BASE) - 120}\nrestart_count=0\n"
    "boot_failed=0\nsegment_writer_await=0\n",
    "rabbitmq_boot.rc": "0\n",
  }
  if facts is not None:
    files["facts.json"] = json.dumps(facts)
  for name, text in files.items():
    (d / name).write_text(text)
    os.chmod(d / name, 0o600)
  return d


def analyze(d: Path, tier: str = "t0") -> subprocess.CompletedProcess:
  argv = [
    sys.executable,
    "-m",
    "listend_smoke.analyze",
    "--tier",
    tier,
    "--tier-dir",
    str(d),
    "--deploy-id",
    DEPLOY_ID,
    "--started-at",
    str(int(BASE)),
  ]
  env = {
    "PATH": os.environ.get("PATH", "/usr/bin"),
    "PYTHONPATH": str(HARNESS_PARENT),
    "PYTHONDONTWRITEBYTECODE": "1",
  }
  return subprocess.run(
    argv, capture_output=True, text=True, env=env, cwd=d.parent, timeout=120
  )


def report_of(res: subprocess.CompletedProcess, d: Path) -> dict:
  last = res.stdout.strip().splitlines()[-1]
  assert last == f"listend-smoke: exit={res.returncode} report={d}/report.json"
  return json.loads((d / "report.json").read_text())


def _key_family(count: int) -> dict:
  return {"count": count, "truncated": False, "age_histogram": {}}


FULL_FACTS = {
  **FACTS,
  "valkey": {
    "prefixes": {
      "recent_host": _key_family(987),
      "ingest_rotation": _key_family(980),
      "monitor_identity": _key_family(981),
    }
  },
  "current_vs_recent_host": {
    "fresh_hosts": 987,
    "missing": 0,
    "lagging": 0,
    "samples": [],
  },
}


def _not_pass(doc: dict) -> dict[str, tuple[str, str]]:
  return {
    f["id"]: (f["severity"], f["message"])
    for f in doc["findings"]
    if f["severity"] in ("warn", "skipped", "fail")
  }


def test_fully_healthy_tier_exits_0(tmp_path: Path):
  """Every input present, two steady hours: nothing warns or skips."""
  d = tier_dir(tmp_path, "t0", healthy(120), 7300.0, FULL_FACTS)
  res = analyze(d)
  doc = report_of(res, d)
  assert R.validate_report(doc) == []
  assert _not_pass(doc) == {}
  assert res.returncode == 0 == doc["summary"]["exit_code"]
  by_id = {f["id"]: f for f in doc["findings"]}
  for cid in ("LISTEND-VALKEY-FACTS", "LISTEND-LOG-VOLUME", "LISTEND-WATCHER"):
    assert by_id[cid]["severity"] == "info", cid
  na = {i for i, f in by_id.items() if f["severity"] == "n/a"}
  assert na == {
    "LISTEND-LIVE-DB-SUBMIT",
    "LISTEND-LIVE-DB-WRITE",
    "LISTEND-LIVE-DB-CODON",
  }


def test_report_trend_carries_the_listend_counters(tmp_path: Path):
  d = tier_dir(tmp_path, "t0", healthy(60, reconnect_total=2), 3700.0, FACTS)
  trend = report_of(analyze(d), d)["summary"]["trend"]
  assert {
    k: trend[k]
    for k in (
      "consumed_total",
      "archived_total",
      "acked_total",
      "reconnect_total",
      "restarts",
      "previous_exit",
    )
  } == {
    "consumed_total": 12000,
    "archived_total": 12000,
    "acked_total": 12000,
    "reconnect_total": 2,
    "restarts": 0,
    "previous_exit": "clean",
  }


def test_partial_facts_tier_exits_1(tmp_path: Path):
  """No Valkey facts and under a steady hour: only those checks degrade."""
  d = tier_dir(tmp_path, "t0", healthy(60), 3700.0, FACTS)
  res = analyze(d)
  doc = report_of(res, d)
  assert R.validate_report(doc) == []
  assert res.returncode == 1 == doc["summary"]["exit_code"]
  assert _not_pass(doc) == {
    "LISTEND-VALKEY-FACTS": ("skipped", "facts valkey missing")
  }
  by_id = {f["id"]: f for f in doc["findings"]}
  assert by_id["LISTEND-LOG-VOLUME"]["severity"] == "n/a"
  assert "steady window" in by_id["LISTEND-LOG-VOLUME"]["message"]
  assert by_id["LISTEND-BROKER-CONSUMERS"]["severity"] == "info"
  assert by_id["LISTEND-WATCHER"]["severity"] == "info"
  assert not [i for i in by_id if i.startswith("LISTEND-COVERAGE-")]
  assert doc["meta"]["listend_lines"] > 0
  summary = json.loads((d / "summary.json").read_text())
  assert summary["rabbitmq"] == {"ready": 0, "pinned": False}
  for name in ("summary.json", "report.json", "report.md"):
    assert (d / name).stat().st_mode & 0o077 == 0


def test_calibration_fault_exits_2(tmp_path: Path):
  """stampede3 backlog shape: waiting 9 and 426 on consecutive lines with
  archive_q_depth 420 and 497."""
  lines = [
    *healthy(60),
    status(3610, waiting=9, depth=420),
    status(3650, waiting=426, depth=497),
  ]
  d = tier_dir(tmp_path, "t0", lines, 3700.0, FACTS)
  res = analyze(d)
  doc = report_of(res, d)
  assert res.returncode == 2
  fails = {f["id"] for f in doc["findings"] if f["severity"] == "fail"}
  assert "LISTEND-BROKER-BACKLOG" in fails


def test_missing_facts_is_harness_exit_3(tmp_path: Path):
  d = tier_dir(tmp_path, "t0", healthy(5), 400.0, None)
  res = analyze(d)
  doc = report_of(res, d)
  assert res.returncode == 3
  assert "LISTEND-HARNESS-FACTS" in {f["id"] for f in doc["findings"]}

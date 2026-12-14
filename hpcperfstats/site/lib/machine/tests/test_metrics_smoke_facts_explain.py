"""Compose-backed: every metrics_smoke fact template has an index path.

The deploy smoke runs ``tests/metrics_smoke/collect_facts.py`` read-only on
production ``job_data`` / ``metrics_data``. Each template that names an index
in ``TEMPLATES`` must read every table through an Index Scan, Index Only Scan
or Bitmap Heap Scan (the table node of a bitmap index path), so a missing or
renamed index fails here instead of turning into a sequential scan under the
collector's statement_timeout.
``enable_seqscan = off`` makes the planner show the index path it has even on
the near-empty test database (it cannot invent one that does not exist).
``host_data`` is a hypertable whose plan reads its chunks, so the test puts
one row in the ``nvidia_gpu_flops_rows`` window (rolled back with the test)
and counts that chunk as ``host_data``.
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest

CHECKOUT = Path(__file__).resolve().parents[5]
BUNDLE_LIB = CHECKOUT / "tests" / "lib" / "deploy_smoke_common.sh"
INDEX_NODES = {"Index Scan", "Index Only Scan", "Bitmap Heap Scan"}
TABLES = {
  "host_data",
  "job_data",
  "metrics_data",
  "job_plot_artifact",
  "job_detail_artifact",
  "metrics_scheduler_state",
}


def _compose_network() -> bool:
  return os.environ.get("HPCPERFSTATS_COMPOSE_NETWORK", "").strip().lower() in (
    "1",
    "yes",
    "true",
  )


def _bundle() -> dict[str, Any]:
  """Exec the ``facts_bundle metrics`` program the wrapper streams."""
  if not BUNDLE_LIB.is_file():
    pytest.skip(f"metrics_smoke harness not in this tree: {BUNDLE_LIB}")
  from hpcperfstats.tests.test_smoke_collector_base import load_bundle

  return vars(load_bundle("metrics"))


def _nodes(plan: dict):
  """Yield every node of an EXPLAIN (FORMAT JSON) plan tree."""
  yield plan
  for child in plan.get("Plans", []):
    yield from _nodes(child)


def _template_params(ns: dict[str, Any]) -> dict[str, dict[str, Any]]:
  """Bind each template with the keys its section builder passes."""
  from datetime import timedelta

  from django.utils import timezone

  now = timezone.now()
  today = timezone.localtime(now).replace(hour=0, minute=0, second=0)
  w = ns["compute_windows"](now, today, 7.0)
  window = {"start": w["coverage_start"], "end": w["coverage_end"]}
  cap = ns["BACKFILL_COUNT_CAP"]
  floor = {"min_runtime": ns["MIN_RUNTIME_S"]}
  gate = {"gate_reason": "x"}
  power = {"contract": 20, "limit": ns["POWER_METRICS_JOB_LIMIT"]}
  gpu = _gpu_window(ns, now)
  return {
    "fresh_coverage": {"contract": 19, **window, **floor, **gate},
    "backfill_null": {"cap": cap, **floor},
    "backfill_below_contract": {"contract": 19, "cap": cap, **floor},
    "backfill_dirty": floor,
    "failed_final": {"reason": "x", **window},
    "partial_final": {
      "contract": 19,
      "cutoff": w["quiescence_cutoff"],
      "fresh_start": w["fresh_start"],
      "previous_fresh_start": w["fresh_start"] - timedelta(days=1),
      "now": w["now"],
    },
    "artifacts": {**window, **floor, **gate},
    "backfill_cursor": {"key": ns["SCHEDULER_CURSOR_KEY"]},
    "nvidia_gpu_flops_rows": gpu,
    "opa_traffic": {
      "start": gpu["start"],
      "end": gpu["end"],
      "event": ns["OPA_TRAFFIC_EVENT"],
      "examples": ns["OPA_TRAFFIC_EXAMPLES"],
    },
    "power_metrics_rows": power,
    "power_metrics_jobs": {
      **power,
      "min_wh": ns["POWER_MIN_ENERGY_WH"],
      "module_reason": ns["POWER_MODULE_REASON"],
    },
  }


def _gpu_window(ns: dict[str, Any], now: Any) -> dict[str, Any]:
  """Params ``collect_nvidia_gpu_flops_rows`` binds at ``now``."""
  from datetime import timedelta

  end = now - timedelta(minutes=ns["GPU_FLOPS_LAG_MIN"])
  return {
    "start": end - timedelta(minutes=ns["GPU_FLOPS_WINDOW_MIN"]),
    "end": end,
    "flops_event": ns["GPU_FLOPS_EVENT"],
    "ref_event": ns["GPU_FLOPS_REF_EVENT"],
    "examples": ns["GPU_FLOPS_EXAMPLES"],
  }


def _seed_host_data_chunk(cur: Any, window: dict[str, Any]) -> set[str]:
  """Put one ``nvidia_gpu`` row in the window and return the chunk names.

  ``host_data`` is a hypertable: the plan reads its chunks, and with no chunk
  in the window the planner excludes them all and reads no table. The row is
  rolled back with the test transaction.
  """
  mid = window["start"] + (window["end"] - window["start"]) / 2
  cur.execute(
    "INSERT INTO host_data (time, host, type, event, dev, value)"
    " VALUES (%s, 'explain-h', 'nvidia_gpu', %s, '0', 1.0)",
    [mid, window["ref_event"]],
  )
  cur.execute("SELECT show_chunks('host_data')::text")
  return {row[0].rsplit(".", 1)[-1] for row in cur.fetchall()}


@pytest.mark.skipif(
  not _compose_network(),
  reason=(
    "Requires Docker Compose network (PostgreSQL at host 'db'). "
    "Run: tests/run_db_pytest_workflow.sh"
  ),
)
@pytest.mark.django_db
def test_every_indexed_template_plans_index_scans_only() -> None:
  from django.db import connection

  ns = _bundle()
  params = _template_params(ns)
  indexed = {n: t for n, t in ns["TEMPLATES"].items() if t[1] is not None}
  assert set(indexed) <= set(params), set(indexed) - set(params)
  failures: list[str] = []
  with connection.cursor() as cur:
    chunks = _seed_host_data_chunk(cur, params["nvidia_gpu_flops_rows"])
    cur.execute("SET LOCAL enable_seqscan = off")
    for name, (sql, index) in indexed.items():
      cur.execute(f"EXPLAIN (FORMAT JSON) {sql}", params[name])
      raw = cur.fetchone()[0]
      plan = (json.loads(raw) if isinstance(raw, str) else raw)[0]["Plan"]
      read: dict[str, set[str]] = {}
      for node in _nodes(plan):
        rel = node.get("Relation Name")
        rel = "host_data" if rel in chunks else rel
        if rel in TABLES:
          read.setdefault(rel, set()).add(node["Node Type"])
      if not read:
        failures.append(f"{name}: reads none of {sorted(TABLES)}")
      for rel, kinds in read.items():
        if not kinds <= INDEX_NODES:
          failures.append(f"{name} ({index}): {rel} via {sorted(kinds)}")
  assert not failures, "\n".join(failures)

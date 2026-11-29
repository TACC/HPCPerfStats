"""Shared oracle helpers for db-offload Phase T compose tests."""

from __future__ import annotations

import os
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from hpcperfstats.dbload.lib.sync_timedb_parsing import (
  HOST_PROC_PEAK_KEYS,
  _nullable_int_max,
  merge_proc_row_dicts,
)
from hpcperfstats.site.lib.machine.models import host_data, job_data, proc_data


def compose_network_enabled() -> bool:
  return os.environ.get("HPCPERFSTATS_COMPOSE_NETWORK", "").strip().lower() in (
    "1",
    "yes",
    "true",
  )


def skip_unless_compose_db() -> None:
  import pytest

  if not compose_network_enabled():
    pytest.skip(
      "Requires Docker Compose network (PostgreSQL at host 'db'). "
      "Run: tests/run_db_pytest_workflow.sh"
    )


def proc_row_dict(**overrides: Any) -> dict[str, Any]:
  base: dict[str, Any] = {
    "jid": "900001",
    "host": "n001.test",
    "proc": "bash",
    "device": "bash/1",
    "uid": 1000,
    "vm_peak": 100,
    "vm_size": 100,
    "vm_lck": 0,
    "vm_hwm": 100,
    "vm_rss": 100,
    "vm_data": 100,
    "vm_stk": 100,
    "vm_exe": 100,
    "vm_lib": 100,
    "vm_pte": 100,
    "vm_swap": 0,
    "threads": 1,
  }
  base.update(overrides)
  return base


def proc_model(**overrides: Any) -> proc_data:
  return proc_data(**proc_row_dict(**overrides))


def peak_fields(row: proc_data) -> dict[str, Any]:
  return {k: getattr(row, k) for k in HOST_PROC_PEAK_KEYS}


def oracle_merge_peak_rows(
  existing: dict[str, Any],
  incoming: dict[str, Any],
) -> dict[str, Any]:
  return merge_proc_row_dicts(dict(existing), dict(incoming))


def oracle_sequential_second_presence(
  pairs: Iterable[tuple[str, int]],
) -> dict[tuple[str, int], bool]:
  """Reference: one exists() query per (host, unix_second)."""
  from hpcperfstats.dbload.lib import sync_timedb_host_itimes as hi

  hi.reset_host_itimes_caches()
  out: dict[tuple[str, int], bool] = {}
  for host, unix_second in pairs:
    key = (str(host).strip(), int(unix_second))
    out[key] = bool(hi.host_timestamp_second_present_in_db(key[0], key[1]))
  return out


def seed_minimal_job(
  *,
  jid: str,
  start,
  end,
  host_list: list[str],
) -> None:
  job_data.objects.create(
    jid=jid,
    submit_time=start,
    start_time=start,
    end_time=end,
    username="dboff",
    host_list=host_list,
    state="COMPLETED",
  )


def seed_host_data_second(host: str, unix_second: int) -> None:
  ts = datetime.fromtimestamp(int(unix_second), tz=UTC)
  host_data.objects.create(
    jid="900001",
    host=host,
    time=ts,
    type="cpu_counter_metrics",
    event="APERF",
    dev="",
    unit="count",
    value=1.0,
  )


def seed_host_data_seconds(host: str, unix_seconds: set[int]) -> None:
  for sec in unix_seconds:
    seed_host_data_second(host, sec)


def peak_merge_proc_objs_with_existing(
  proc_objs: list,
  *,
  lookup_chunk_size: int = 256,
) -> list:
  """
  Python reference for the SQL peak merge: raise peak fields from DB rows.

  Groups by ``(jid, host)`` and loads existing ``proc_data`` rows with
  ``proc__in`` slices of ``lookup_chunk_size``; each matching object gets
  ``GREATEST`` of its peak fields and the stored ones. Mutates in place and
  returns the same list.
  """
  if not proc_objs:
    return proc_objs
  # Imported here so tests can monkeypatch the model module attribute.
  from hpcperfstats.site.lib.machine.models import proc_data as model

  chunk_size = max(1, int(lookup_chunk_size))
  existing: dict[tuple[Any, Any, Any], Any] = {}
  by_jh: dict[tuple[Any, Any], list] = {}
  for obj in proc_objs:
    by_jh.setdefault((obj.jid, obj.host), []).append(obj)
  for (jid, host), group in by_jh.items():
    procs = list(dict.fromkeys(obj.proc for obj in group))
    for i in range(0, len(procs), chunk_size):
      for row in model.objects.filter(
        jid=jid, host=host, proc__in=procs[i : i + chunk_size]
      ).only("jid", "host", "proc", *HOST_PROC_PEAK_KEYS):
        existing[(row.jid, row.host, row.proc)] = row
  for obj in proc_objs:
    prior = existing.get((obj.jid, obj.host, obj.proc))
    if prior is not None:
      for key in HOST_PROC_PEAK_KEYS:
        setattr(
          obj,
          key,
          _nullable_int_max(getattr(prior, key, None), getattr(obj, key, None)),
        )
  return proc_objs


def peak_merge_then_insert(
  objs: list[proc_data],
  *,
  insert_fn: Any,
  lookup_chunk_size: int = 256,
) -> None:
  peak_merge_proc_objs_with_existing(objs, lookup_chunk_size=lookup_chunk_size)
  insert_fn(objs)

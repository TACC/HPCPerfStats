"""Every host_data write path marks late rows' ended jobs metrics-dirty.

The Codon COPY branch of ``_write_stats_payload_to_db`` (sync_timedb's
normal path and listend's live flush), its ``emit=insert`` fallback and the
``db_skip`` start resolve returned before ``_invalidate_jid_caches``, so no
production ingest stamped ``job_data.metrics_dirty_at`` or cleared the jid
and plot caches after the Codon parser landed (2026-10-24). A COPY batch
carries no jid list: its jobs come from one ``job_data`` query over the
hosts and time span of the rows the COPY inserted (user decision
2026-12-22, option B), and a ``db_skip`` file stamps with its host and
head/tail span.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import pytest

from hpcperfstats.dbload import sync_timedb as st
from hpcperfstats.site.lib.machine import cache_utils

T0 = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 20, 10, 5, tzinfo=UTC)
T2 = datetime(2026, 12, 20, 11, 0, tzinfo=UTC)
HOST = "c001-001.example.edu"


@pytest.fixture
def stamp(monkeypatch):
  """Record the host spans queried and the jids invalidated and stamped."""
  calls: dict[str, list] = {
    "spans": [],
    "derived": [],
    "plots": [],
    "dirty": [],
  }

  def _jids(spans):
    calls["spans"].append(dict(spans))
    return {"77"}

  monkeypatch.setattr(cache_utils, "jids_for_host_spans", _jids, raising=False)
  monkeypatch.setattr(
    cache_utils,
    "invalidate_jid_derived_cache_keys",
    lambda jids, **_k: calls["derived"].append(set(jids)),
  )
  monkeypatch.setattr(
    cache_utils,
    "invalidate_job_plot_cache_keys_for_jids",
    lambda jids, **_k: calls["plots"].append(set(jids)),
  )
  monkeypatch.setattr(
    cache_utils,
    "mark_jids_metrics_dirty",
    lambda jids: calls["dirty"].append(set(jids)) or 1,
  )
  monkeypatch.setattr(st, "_note_ingest_write_progress", lambda *_a: None)
  monkeypatch.setattr(st, "_write_proc_copy_payload", lambda _p: None)
  return calls


def _copy_writer(monkeypatch, *spans_per_slice):
  """Fake ``_write_host_copy_payload`` returning one span map per slice."""
  queue = list(spans_per_slice)
  monkeypatch.setattr(
    st, "_write_host_copy_payload", lambda _part: queue.pop(0)
  )


def test_copy_ingest_marks_ended_job_dirty(monkeypatch, stamp):
  """The sync COPY branch stamps and invalidates the jobs of its rows."""
  _copy_writer(monkeypatch, {HOST: (T0, T1)})
  out = st._write_stats_payload_to_db(
    "/archive/c001/1766224800",
    {"host_copy": b"row\n", "proc_copy": b""},
    {},
    copy_unique=True,
  )
  assert out == ("/archive/c001/1766224800", True, True)
  assert stamp["spans"] == [{HOST: (T0, T1)}]
  assert stamp["dirty"] == [{"77"}]
  assert stamp["derived"] == [{"77"}]
  assert stamp["plots"] == [{"77"}]


def test_copy_ingest_queries_once_with_spans_merged_across_slices(
  monkeypatch, stamp
):
  """One job_data query per write batch, spanning every slice's rows."""
  monkeypatch.setattr(st, "_INGEST_WRITE_FRAME_SLICE_ROWS", 1)
  _copy_writer(
    monkeypatch,
    {HOST: (T1, T2)},
    {HOST: (T0, T1), "c002.example.edu": (T1, T1)},
  )
  st._write_stats_payload_to_db(
    "/f", {"host_copy": b"a\nb\n", "proc_copy": b""}, {}
  )
  assert stamp["spans"] == [{HOST: (T0, T2), "c002.example.edu": (T1, T1)}]
  assert stamp["dirty"] == [{"77"}]


def test_copy_ingest_with_no_new_rows_runs_no_query(monkeypatch, stamp):
  """A COPY whose rows all existed (ON CONFLICT DO NOTHING) stamps nothing."""
  _copy_writer(monkeypatch, {})
  st._write_stats_payload_to_db(
    "/f", {"host_copy": b"dup\n", "proc_copy": b""}, {}
  )
  assert stamp["spans"] == []
  assert stamp["dirty"] == []


def test_listend_flush_marks_ended_job_dirty(monkeypatch, stamp):
  """listend's live flush goes through the shared COPY branch and stamps."""
  from hpcperfstats.dbload.lib import (
    listend_db_ingest as ldi,
    sync_timedb_host_data_insert as hdi,
    sync_timedb_ingest_write_stage as ws,
  )

  monkeypatch.setattr(hdi, "host_rows_to_copy_bytes", lambda _f: b"row\n")
  monkeypatch.setattr(
    ws, "submit_ingest_write_and_wait", ws._execute_write_payload
  )
  _copy_writer(monkeypatch, {HOST: (T0, T1)})
  frame = pd.DataFrame({"time": [T0], "host": [HOST], "jid": ["77"]})
  ldi._submit_listend_write_frames(
    worker_idx=0, stats_frames=[frame], proc_frames=[]
  )
  assert stamp["spans"] == [{HOST: (T0, T1)}]
  assert stamp["dirty"] == [{"77"}]


def test_emit_insert_fallback_marks_payload_jids_dirty(monkeypatch, stamp):
  """The per-row INSERT requeue path stamps the jids its rows carry."""
  monkeypatch.setattr(st, "_insert_proc_data_individually", lambda _df: None)
  monkeypatch.setattr(st, "_insert_host_data_individually", lambda _df: None)
  stats = pd.DataFrame({"time": [T0], "host": [HOST], "jid": ["5"]})
  out = st._write_stats_payload_to_db("/f", stats, {}, emit="insert")
  assert out == ("/f", True, True)
  assert stamp["dirty"] == [{"5"}]
  assert stamp["spans"] == []


def test_db_skip_file_marks_ended_job_dirty(tmp_path, monkeypatch, stamp):
  """A file whose rows are already in the DB stamps its host and span."""
  raw = tmp_path / str(int(T0.timestamp()))
  raw.write_text(
    f"{T0.timestamp():.3f} 77 {HOST}\ncpu 0 1 2\n"
    f"{T2.timestamp():.3f} 77 {HOST}\ncpu 0 3 4\n"
  )
  monkeypatch.setattr(st, "head_timestamp_present_in_db", lambda *_a: True)
  monkeypatch.setattr(
    st, "_try_db_complete_head_tail_fast_path", lambda *_a, **_k: (-1, True)
  )
  monkeypatch.setattr(
    st, "_need_archival_and_archive_skip_meta", lambda _p: (False, {})
  )
  done, result = st._resolve_streaming_ingest_start_impl(str(raw), lambda: 0.0)
  assert done is True
  assert result[-1]["outcome"] == "db_skip"
  assert stamp["spans"] == [{HOST: (T0, T2)}]
  assert stamp["dirty"] == [{"77"}]


def test_stamp_failure_never_fails_the_ingest_and_warns_rate_limited(
  monkeypatch, stamp
):
  """A DB or cache failure while stamping logs one WARN per interval."""
  lines: list[str] = []

  def _boom(_spans):
    raise RuntimeError("db gone")

  monkeypatch.setattr(cache_utils, "jids_for_host_spans", _boom, raising=False)
  monkeypatch.setattr(st, "log_print", lambda msg, **_k: lines.append(msg))
  monkeypatch.setattr(st, "_DIRTY_STAMP_LOG_STATE", {}, raising=False)
  for _ in range(3):
    _copy_writer(monkeypatch, {HOST: (T0, T1)})
    out = st._write_stats_payload_to_db(
      "/f", {"host_copy": b"row\n", "proc_copy": b""}, {}
    )
    assert out == ("/f", True, True)
  warns = [m for m in lines if "ingest dirty stamp failed" in m]
  assert len(warns) == 1
  assert "RuntimeError: db gone" in warns[0]
  assert stamp["dirty"] == []


def test_invalidate_jid_caches_skips_an_empty_set(stamp):
  st._invalidate_jid_caches(set())
  assert stamp["dirty"] == [] and stamp["derived"] == []


def test_fqdn_spans_match_short_and_full_host_list_names(monkeypatch):
  """host_data holds the FQDN; job_data.host_list holds the accounting name.

  The candidate names invert ``update_metrics._fqdn_hosts_for_job``: a
  ``host_list`` entry without a dot is the FQDN minus ``.<host_name_ext>``.
  """
  monkeypatch.setattr(
    cache_utils.cfg, "get_host_name_ext", lambda: "example.edu"
  )
  assert cache_utils.host_list_names_for_fqdn(HOST) == [HOST, "c001-001"]
  assert cache_utils.host_list_names_for_fqdn("other.site.org") == [
    "other.site.org"
  ]


def test_jids_for_host_spans_empty_runs_no_query():
  assert cache_utils.jids_for_host_spans({}) == set()


def test_jids_for_host_spans_bounds_the_query_by_all_hosts_and_spans(
  monkeypatch,
):
  """One query: an overlap of every host name and the union of the spans
  (GIN + end_time btree) over the per-host terms."""
  from hpcperfstats.site.lib.machine import models

  monkeypatch.setattr(
    cache_utils.cfg, "get_host_name_ext", lambda: "example.edu"
  )
  seen: list[dict] = []

  class _QS:
    def filter(self, *args, **kwargs):
      seen.append({"args": args, "kwargs": kwargs})
      return self

    def values_list(self, *_a, **_k):
      return ["77", "77"]

  monkeypatch.setattr(models.job_data, "objects", _QS())
  got = cache_utils.jids_for_host_spans(
    {HOST: (T1, T2), "c002-002.example.edu": (T0, T1)}
  )
  assert got == {"77"}
  outer = seen[0]["kwargs"]
  assert sorted(outer["host_list__overlap"]) == sorted(
    [HOST, "c001-001", "c002-002.example.edu", "c002-002"]
  )
  assert (outer["end_time__gte"], outer["start_time__lte"]) == (T0, T2)
  assert len(seen) == 2

"""Compose-backed (real PostgreSQL + Timescale) ingest dirty-stamp contract.

The COPY insert returns the per-host span of the rows it inserted (conflict
rows report nothing), and ``cache_utils.jids_for_host_spans`` finds the
ended jobs whose ``host_list`` (short or FQDN spelling) and window overlap
that span. Run inside the compose network::

  tests/run_db_pytest_workflow.sh --skip-browser-e2e -- \
    hpcperfstats/site/lib/machine/tests/test_ingest_dirty_stamp_compose.py
"""

from __future__ import annotations

import os
from datetime import timedelta

import pytest
from django.utils import timezone


def _compose_network() -> bool:
  return os.environ.get("HPCPERFSTATS_COMPOSE_NETWORK", "").strip().lower() in (
    "1",
    "yes",
    "true",
  )


pytestmark = pytest.mark.skipif(
  not _compose_network(),
  reason=(
    "Requires the compose network (PostgreSQL at host 'db'). "
    "Run: tests/run_db_pytest_workflow.sh -- <this file>"
  ),
)

EXT = "ds.example"


def _job(jid: str, end, hosts: list[str]):
  from hpcperfstats.site.lib.machine.models import job_data

  return job_data.objects.create(
    jid=jid,
    submit_time=end - timedelta(hours=3),
    start_time=end - timedelta(hours=2),
    end_time=end,
    runtime=7200.0,
    username="ds",
    host_list=hosts,
  )


@pytest.mark.django_db(transaction=True)
def test_jids_for_host_spans_matches_both_host_list_spellings(monkeypatch):
  """Short and FQDN host_list entries match; other hosts and windows not."""
  from hpcperfstats.site.lib.machine import cache_utils
  from hpcperfstats.site.lib.machine.models import job_data

  monkeypatch.setattr(cache_utils.cfg, "get_host_name_ext", lambda: EXT)
  end = timezone.now() - timedelta(days=20)
  _job("ds-short", end, ["dshost1"])
  _job("ds-fqdn", end, [f"dshost1.{EXT}"])
  _job("ds-other-host", end, ["dshost2"])
  _job("ds-earlier", end - timedelta(days=3), ["dshost1"])
  try:
    got = cache_utils.jids_for_host_spans(
      {f"dshost1.{EXT}": (end - timedelta(minutes=30), end)}
    )
    assert got == {"ds-short", "ds-fqdn"}
  finally:
    job_data.objects.filter(jid__startswith="ds-").delete()


@pytest.mark.django_db(transaction=True)
def test_copy_insert_returns_span_of_inserted_rows_only():
  """A first COPY reports its host span; the same rows again report none."""
  from hpcperfstats.dbload.lib import sync_timedb_host_data_insert as hdi
  from hpcperfstats.site.lib.machine.models import host_data

  host = f"dscopy.{EXT}"
  t0 = timezone.now().replace(microsecond=0) - timedelta(days=2)
  t1 = t0 + timedelta(minutes=10)
  rows = [
    host_data(
      time=t,
      host=host,
      jid="ds-1",
      type="cpu",
      dev="",
      event="user",
      unit="%",
      value=1.0,
    )
    for t in (t0, t1)
  ]
  payload = hdi.host_data_objs_to_copy_bytes(rows)
  try:
    first = hdi._write_host_copy_payload(payload)
    assert set(first) == {host}
    assert (first[host][0], first[host][1]) == (t0, t1)
    assert hdi._write_host_copy_payload(payload) == {}
  finally:
    host_data.objects.filter(host=host).delete()

"""The monitor's trailing ``%spool`` line: parse, census and ingest no-op.

Every message body of a monitor with the spool report ends in one
``%spool v=1 t=... left_s=...`` line holding the node's remaining spool time
at send time.
"""

from __future__ import annotations

import re

import pytest

import hpcperfstats.listend as ld
from hpcperfstats.dbload.lib import archive_space_forecast

HOST = "c401-001.demo.cluster.local"
NOW = 1_795_350_000.0


def trailer(t=NOW, left_s=7200, bind="records", v=1, dropped=0, fallback=0):
  return (
    f"%spool v={v} t={t:.6f} left_s={left_s} bind={bind} unsent_records=1"
    " cap_records=100 spool_bytes=0 guard_bytes=0 disk_avail_bytes=-1"
    f" rate_records_per_s=0.1 rate_bytes_per_s=10 dropped={dropped}"
    f" fallback={fallback}\n"
  ).encode()


def body(ts=1795343696.5, tail=b"", host=HOST):
  return f"\n{ts} 100 {host}\ncpu 0 1 2 3\n".encode() + tail


@pytest.fixture(autouse=True)
def spool_state(monkeypatch, tmp_path):
  monkeypatch.setattr(ld, "_spool_by_host", {})
  monkeypatch.setattr(ld, "_space_pause_since", None)
  monkeypatch.setattr(ld, "_archive_hold_since", None)
  monkeypatch.setattr(ld.cfg, "get_archive_dir_path", lambda: str(tmp_path))
  monkeypatch.setattr(ld, "_enqueue_recent_host_update", lambda h: None)
  ld._release_sticky_archive_writer()
  yield
  ld._release_sticky_archive_writer()


def _tokens(now=NOW):
  return dict(re.findall(r"(\w+)=(\S+)", ld._spool_census_tokens(now)))


def test_trailer_is_read_on_append_and_on_a_full_duplicate():
  ld.append_monitor_payload_to_archive(body(tail=trailer(left_s=900)))
  assert _tokens()["spool_left_min_s"] == "900"
  again = ld.append_monitor_payload_to_archive(
    body(tail=trailer(t=NOW + 5, left_s=800))
  )
  assert again.length == 0
  assert _tokens(NOW + 5)["spool_left_min_s"] == "800"


def test_newest_send_time_wins_when_messages_arrive_out_of_order():
  ld._note_spool_headroom(HOST, body(tail=trailer(t=NOW, left_s=500)), NOW)
  old = trailer(t=NOW - 60, left_s=9000)
  ld._note_spool_headroom(HOST, body(tail=old), NOW)
  assert _tokens()["spool_left_min_s"] == "500"


def test_remaining_time_counts_down_from_the_send_time():
  ld._note_spool_headroom(HOST, body(tail=trailer(left_s=1000)), NOW)
  assert _tokens(NOW + 400)["spool_left_min_s"] == "600"


@pytest.mark.parametrize(
  "tail",
  [
    b"",
    trailer(v=2),
    b"%spool v=1 t=17953",
    b"%spool v=1 t=x left_s=5 bind=records\n",
    trailer(left_s="nan"),
    trailer() + b"cpu 0 1 2 3\n",
  ],
  ids=["none", "v2", "truncated", "garbled", "nan", "not_last_line"],
)
def test_a_body_without_a_valid_trailer_is_unknown(tail):
  ld._note_spool_headroom(HOST, body(tail=tail), NOW)
  got = _tokens()
  assert (got["spool_left_min_s"], got["spool_unknown_n"]) == ("-", "1")


def test_census_names_the_smallest_host_and_counts_states():
  other = "c401-002.demo.cluster.local"
  ld._note_spool_headroom(HOST, body(tail=trailer(left_s=1000)), NOW)
  ld._note_spool_headroom(
    other,
    body(tail=trailer(left_s=300, bind="warmup", dropped=4, fallback=1)),
    NOW,
  )
  ld._note_spool_headroom("old-daemon", body(), NOW)
  assert _tokens() == {
    "spool_left_min_s": "300",
    "spool_left_min_host": other,
    "spool_unknown_n": "1",
    "spool_warmup_n": "1",
    "spool_fallback_n": "1",
    "spool_dropped": "4",
  }


def test_a_host_silent_before_the_pause_is_left_out_but_paused_hosts_stay(
  monkeypatch,
):
  """A node that is down must not look like a node about to lose data; a
  node that is silent because listend stopped consuming must."""
  seen = ld.SPOOL_HOST_SEEN_S
  ld._note_spool_headroom("down", body(tail=trailer(left_s=1)), NOW - seen - 1)
  ld._note_spool_headroom(HOST, body(tail=trailer(left_s=9000)), NOW)
  assert _tokens()["spool_left_min_host"] == HOST
  later = NOW + 2 * seen
  assert _tokens(later)["spool_left_min_s"] == "-"
  monkeypatch.setattr(ld, "_space_pause_since", ld.time.monotonic() - 2 * seen)
  assert _tokens(later)["spool_left_min_s"] == str(9000 - int(2 * seen))


def test_ingest_parsers_ignore_the_trailer():
  """The line changes no parsed row, in file ingest or in the live path."""
  from hpcperfstats.dbload.lib.sync_timedb_parsing import parse_stats_lines

  schema = [f"1 {HOST}\n", "!cpu user,E system,E\n"]
  samples = [
    line
    for i in range(3)
    for line in (f"{1795343696 + 60 * i}.5 100 {HOST}\n", f"cpu 0 {i} {i}\n")
  ]
  marked = [*samples]
  marked.insert(2, trailer().decode())
  marked.append(trailer().decode())

  def _parse(lines):
    return parse_stats_lines([*schema, *lines], 0, None, None)

  plain, with_mark = _parse(samples), _parse(marked)
  assert repr(plain) == repr(with_mark)


def test_smallest_spool_time_is_published_for_the_space_forecast(tmp_path):
  def reported():
    return archive_space_forecast._node_spool(str(tmp_path), None, NOW)

  ld._publish_spool_report(NOW)
  assert reported()[1] is False
  ld._note_spool_headroom("h1", body(tail=trailer(left_s=7200)), NOW)
  ld._note_spool_headroom("h2", body(tail=trailer(left_s=3600)), NOW)
  ld._publish_spool_report(NOW)
  assert reported() == (3600.0, True)

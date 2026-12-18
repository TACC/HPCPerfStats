"""Codon feed kernel vs CPython IncrementalStatsParser on the formerly CPython-only paths.

Covers legacy CTL/CTR decode, the resume emission gate, ``%jobs`` shared state
across file-session windows, and ``proc``/``host_proc`` field rules. The kernel
source (``dbload/codon/feed_collapse.py``) runs under CPython here; the baked
``.so`` runs the same corpora in the codon-build bake smoke.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from hpcperfstats.tests.test_codon_feed_delta_collapse_arc import (
  _assert_rows_match,
  _load_feed_collapse,
)

_COLS = [
  "time",
  "host",
  "jid",
  "type",
  "dev",
  "event",
  "value",
  "wid",
  "mult",
  "unit",
]


def _cpython_rows(lines: list[str], start_idx: int = 0) -> dict[tuple, tuple]:
  """Rows from the CPython parser + ``compute_deltas_and_arc`` (the oracle)."""
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    IncrementalStatsParser,
    compute_deltas_and_arc,
    stats_payload_to_records,
  )

  parser = IncrementalStatsParser(start_idx)
  parser.feed_lines(list(lines))
  records = stats_payload_to_records(parser.finish()[0])
  df = (
    pd.DataFrame(records, columns=_COLS)
    if records
    else pd.DataFrame(columns=_COLS)
  )
  out = compute_deltas_and_arc(df)
  return {
    (r["host"], r["type"], str(r["dev"] or ""), r["event"], float(r["time"])): (
      float(r["value"]),
      float(r["delta"]),
      float(r["arc"]),
    )
    for _, r in out.iterrows()
  }


def _rows_from_cols(cols: Any) -> dict[tuple, tuple]:
  times, hosts, _j, types, devs, events, _u, values, deltas, arcs = cols
  return {
    (hosts[i], types[i], devs[i], events[i], times[i]): (
      values[i],
      deltas[i],
      arcs[i],
    )
    for i in range(len(times))
  }


def _codon_rows(
  mod: Any, lines: list[str], start_idx: int = 0
) -> dict[tuple, tuple]:
  cols = mod.feed_delta_collapse_arc(lines, {}, {}, start_idx)[0]
  return _rows_from_cols(cols)


def _legacy_corpus() -> list[str]:
  from hpcperfstats.dbload.lib.sync_timedb_parsing_legacy import (
    EVENTMAPS_BY_TYPE,
  )

  pmc = next(k for k in EVENTMAPS_BY_TYPE["intel_8pmc3"] if isinstance(k, int))
  knl = next(iter(EVENTMAPS_BY_TYPE["intel_knl_mc"]))
  amd_a, amd_b = list(EVENTMAPS_BY_TYPE["amd64_pmc"])[:2]
  lines = [
    "!intel_8pmc3 CTL0 CTL1 CTR0 CTR1 "
    "FIXED_CTR0,W=48 FIXED_CTR1,W=48 FIXED_CTR2,W=48",
    "!intel_knl_mc CTL0 CTR0,W=48",
    "!amd64_pmc CTL0 CTL1 CTR0,W=48 CTR1,W=48",
    "!cpu user,W=64,U=1 sys,W=64",
  ]
  for step in range(3):
    t = 1710000000 + 10 * step
    lines += [
      f"{t}.0 9 hosta",
      # CTL1 = 7 is not in the eventmap, so CPython names it OTHER.
      f"intel_8pmc3 0 {pmc} 7 {1000 + 50 * step} {2000 + 5 * step} "
      f"{10 + step} {20 + 2 * step} {30 + 3 * step}",
      f"intel_knl_mc 1 {knl} {500 + 9 * step}",
      f"amd64_pmc 0 {amd_a} {amd_b} {70 + step} {80 + 4 * step}",
      # Both CTLs select one name: the later CTR value wins (dict last-write).
      f"amd64_pmc 1 {amd_b} {amd_b} {90 + step} {95 + 2 * step}",
      # Legacy schemas drop @fast lines.
      "intel_8pmc3 1 @fast 1 2 3",
      f"cpu 0 {100 + step} {5 + step}",
    ]
  return lines


def test_legacy_ctl_ctr_decode_matches_cpython() -> None:
  mod = _load_feed_collapse()
  lines = _legacy_corpus()
  got = _codon_rows(mod, lines)
  types = {k[1] for k in got}
  assert {"intel_8pmc3", "intel_knl_mc_dclk", "amd64_pmc", "cpu"} <= types
  assert "intel_knl_mc" not in types
  assert any(k[3] == "OTHER" for k in got)
  _assert_rows_match(got, _cpython_rows(lines))


def test_legacy_literal_tables_match_cpython() -> None:
  from hpcperfstats.dbload.lib import sync_timedb_parsing_legacy as lp
  from hpcperfstats.dbload.lib.monitor_naming import legacy as leg

  mod = _load_feed_collapse()
  maps = lp.EVENTMAPS_BY_TYPE
  want_int = {
    t: {k: v for k, v in m.items() if isinstance(k, int)}
    for t, m in maps.items()
  }
  want_str = {
    t: {k: v for k, v in m.items() if isinstance(k, str)}
    for t, m in maps.items()
    if any(isinstance(k, str) for k in m)
  }
  assert want_int == mod.LEGACY_EVENTMAP_INT
  assert want_str == mod.LEGACY_EVENTMAP_STR
  assert mod.LEGACY_TYPE_NORMALIZE == lp._LEGACY_KNL_TYPE_NORMALIZE
  assert set(mod.LEGACY_REMOVED_SYMBOLS) == set(leg.REMOVED_LEGACY_SYMBOLS)
  assert set(mod.LEGACY_HARDWARE_DECODE_TYPES) == set(
    leg.LEGACY_HARDWARE_DECODE_TYPES
  )


def test_legacy_fixed_ctr_without_mapping_fails_like_cpython() -> None:
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    IncrementalStatsParser,
  )

  lines = [
    "!amd64_pmc FIXED_CTR0,W=48",
    "1710000000.0 9 hosta",
    "amd64_pmc 0 5",
  ]
  with pytest.raises(KeyError):
    IncrementalStatsParser(0).feed_lines(lines)
  with pytest.raises(KeyError):
    _load_feed_collapse().feed_delta_collapse_arc(lines, {}, {})


def _shared_corpus(base: int = 1710000000) -> list[str]:
  lines = ["!cpu user,W=64,U=1", "!host_mem_job MemUsed,U=1"]
  for step in range(6):
    t = base + 10 * step
    if step % 2 == 0:
      lines.append("%jobs jids=9,10")
      lines.append("%affinity jid=9 cpus=0-1 gpus=- cg=sched")
    lines += [
      f"{t}.0 9 hosta",
      f"cpu 0 {100 + 7 * step}",
      f"host_mem_job 0 {50 + step}",
    ]
  return lines


@pytest.mark.parametrize("start_idx", [0, 3, 9, 14, 20, 40])
def test_resume_emission_gate_rows_match_cpython(start_idx: int) -> None:
  mod = _load_feed_collapse()
  lines = _legacy_corpus() + _shared_corpus(1710000100)[1:]
  _assert_rows_match(
    _codon_rows(mod, lines, start_idx), _cpython_rows(lines, start_idx)
  )


@pytest.mark.parametrize("start_idx", [0, 2, 4, 6, 10, 13])
def test_resume_emission_gate_marks_and_stamps_match_cpython(
  start_idx: int,
) -> None:
  """Marks bound to a header below the gate are dropped; arm state survives."""
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    IncrementalStatsParser,
  )

  mod = _load_feed_collapse()
  lines = _shared_corpus()
  parser = IncrementalStatsParser(start_idx)
  parser.feed_lines(list(lines))
  want = sorted(
    (m["kind"], float(m["time"]), m["host"]) for m in parser.take_ready_marks()
  )
  marks = mod.feed_delta_collapse_arc(lines, {}, {}, start_idx)[4]
  got = sorted((m["kind"], float(m["time"]), m["host"]) for m in marks)
  assert got == want
  emitted = [
    float(s.split()[0])
    for i, s in enumerate(lines)
    if i >= start_idx and s[:1].isdigit()
  ]
  assert all(t >= emitted[0] for _k, t, _h in got)
  _assert_rows_match(
    _codon_rows(mod, lines, start_idx), _cpython_rows(lines, start_idx)
  )


def test_window_split_keeps_shared_stamp_across_boundary() -> None:
  """``%jobs`` before a window's first header still stamps that window ``j:``."""
  mod = _load_feed_collapse()
  lines = _shared_corpus()
  whole = _codon_rows(mod, lines)
  assert any(k[2].startswith("j:") for k in whole)
  # The file session flushes on the step-2 header, so its %jobs stays behind.
  cut = next(i for i, s in enumerate(lines) if s.startswith("1710000020.0"))
  win1, win2 = lines[:cut], lines[:2] + lines[cut:]
  out1 = mod.feed_delta_collapse_arc(win1, {}, {})
  arm = mod.trailing_jobs_arm(win1)
  assert arm is True
  out2 = mod.feed_delta_collapse_arc(win2, out1[2], out1[3], 0, [], arm)
  split = _rows_from_cols(out1[0]) | _rows_from_cols(out2[0])
  _assert_rows_match(split, whole)
  assert mod.trailing_jobs_arm(lines[: cut - 2]) is False


def _proc_corpus(typ: str) -> list[str]:
  return [
    f"!{typ} uid vm_peak vm_size vm_hwm threads bogus",
    "1710000000.0 9 hosta",
    f"{typ} a.out/11/0x1/0x1 1000 4096 8192 2048 4 77",
    "1710000010.0 9 hosta",
    f"{typ} a.out/11/0x1/0x1 1000 nan 9000 x 5 78",
    "1710000020.0 9 hosta",
    f"{typ} a.out/11/0x1/0x1 1000 5000 abc 1024 6 79",
  ]


@pytest.mark.parametrize("typ", ["proc", "host_proc"])
def test_proc_rows_match_cpython(typ: str) -> None:
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    IncrementalStatsParser,
  )

  mod = _load_feed_collapse()
  lines = _proc_corpus(typ)
  parser = IncrementalStatsParser(0)
  parser.feed_lines(list(lines))
  procs = parser.finish()[1]
  ident = {"time", "host", "jid", "proc", "device"}
  want = [
    {k: v for k, v in p.items() if k not in ident and v is not None}
    for p in procs
  ]
  assert want and "vm_size" not in want[0], "non-numeric last write is NULL"
  cols, proc = mod.feed_delta_collapse_arc(lines, {}, {})[:2]
  assert not cols[0], "proc lines must not become hardware stats rows"
  pj, ph, pp, pf, _pd = proc
  assert (pj, ph, pp) == (["9"], ["hosta"], ["a.out"])
  assert [dict(f) for f in pf] == want


def _spaced_dev_corpus(tiered: bool) -> list[str]:
  full, fast = ("@full ", "@fast ") if tiered else ("", "")
  return [
    "!beegfs_client vfs_read_bytes,E,U=B fs_size,U=B",
    "!host_proc uid vm_rss threads",
    "1710000000.0 9 hosta",
    f"beegfs_client /mnt/my fs {full}100 5000",
    f"host_proc gunicorn: worker/41/0-3/0 {full}1000 2048 4",
    f"host_proc kworker/u8:2/77/0-3/0 {full}0 16 1",
    "1710000010.0 9 hosta",
    f"beegfs_client /mnt/my fs {fast}300 5000",
    f"host_proc gunicorn: worker/41/0-3/0 {fast}1000 4096 5",
  ]


@pytest.mark.parametrize("tiered", [True, False])
def test_device_with_spaces_and_slashes_matches_cpython(tiered: bool) -> None:
  """Regression: the monitor does not escape spaces in a device (host_proc
  comm ``gunicorn: worker``, a BeeGFS mount path) and a comm may contain
  ``/``. Both engines used to take the device as one token (the BeeGFS row
  was dropped for its value count, the proc row's values shifted by one) and
  the proc name up to the first ``/``."""
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    IncrementalStatsParser,
  )

  lines = _spaced_dev_corpus(tiered)
  mod = _load_feed_collapse()
  want = _cpython_rows(lines)
  _assert_rows_match(_codon_rows(mod, lines), want)
  reads = sorted((k[4], v) for k, v in want.items() if k[3] == "vfs_read_bytes")
  assert [r[1][0] for r in reads] == [100.0, 300.0]
  assert reads[1][1][1] == 200.0

  parser = IncrementalStatsParser(0)
  parser.feed_lines(list(lines))
  procs = {p["proc"]: p for p in parser.finish()[1]}
  assert set(procs) == {"gunicorn: worker", "kworker/u8:2"}
  assert procs["gunicorn: worker"]["device"] == "gunicorn: worker/41/0-3/0"
  assert (
    procs["gunicorn: worker"]["vm_rss"],
    procs["kworker/u8:2"]["uid"],
  ) == (
    4096,
    0,
  )
  _cols, proc = mod.feed_delta_collapse_arc(lines, {}, {})[:2]
  pp, pf, pd = proc[2:]
  assert sorted(pp) == sorted(procs)
  assert sorted(pd) == sorted(p["device"] for p in procs.values())
  by_name = dict(zip(pp, pf, strict=True))
  for name, row in procs.items():
    assert by_name[name]["vm_rss"] == row["vm_rss"]
    assert by_name[name]["threads"] == row["threads"]


def test_schemaless_malformed_proc_row_keeps_one_token_device() -> None:
  """A row with no ``!`` schema keeps a one-token device in both engines, so
  non-numeric values stay values (NULL), not device words."""
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    IncrementalStatsParser,
  )

  lines = ["1709123456 job1 cn001", "proc foo garbage x 3 4 5 6 7 8 9"]
  parser = IncrementalStatsParser(0)
  parser.feed_lines(list(lines))
  procs = parser.finish()[1]
  assert [(p["proc"], p["device"], p["uid"]) for p in procs] == [
    ("foo", "foo", None)
  ]
  proc = _load_feed_collapse().feed_delta_collapse_arc(lines, {}, {})[1]
  assert (proc[2], proc[4]) == (["foo"], ["foo"])
  assert "uid" not in proc[3][0]


def test_leading_whitespace_and_non_alpha_types_match_cpython() -> None:
  mod = _load_feed_collapse()
  lines = [
    "!cpu user,W=64,U=1",
    "!_x a,W=64",
    "1710000000.0 9 hosta",
    "   cpu 0 1",
    "_x 0 5",
    "1710000010.0 9 hosta",
    "\tcpu 0 4",
    "_x 0 9",
  ]
  _assert_rows_match(_codon_rows(mod, lines), _cpython_rows(lines))


# ---- real baked pyext (skipped unless a bake from this tree is mounted) ----


def _source_shape(lines: list[str], start_idx: int) -> Counter:
  cols = _load_feed_collapse().feed_delta_collapse_arc(
    lines, {}, {}, start_idx
  )[0]
  return Counter(zip(cols[3], cols[4], cols[5], strict=True))


def _all_corpus() -> list[str]:
  return _legacy_corpus() + _shared_corpus(1710000100)[1:]


@pytest.mark.parametrize("start_idx", [0, 9, 20, 40])
def test_pyext_line_batch_matches_source(pyext: Any, start_idx: int) -> None:
  lines = _all_corpus()
  stats = pyext.parse_stats_lines_codon(lines, 0, start_idx=start_idx)["stats"]
  got = Counter(zip(stats["type"], stats["dev"], stats["event"], strict=True))
  assert got == _source_shape(lines, start_idx)
  # The gate is reset when absent, so a sticky slot never keeps it.
  plain = pyext.parse_stats_lines_codon(lines, 0)["stats"]
  assert len(plain["type"]) == sum(_source_shape(lines, 0).values())


@pytest.mark.parametrize("flush_bytes", [64, 1 << 20])
@pytest.mark.parametrize("start_idx", [0, 9, 20, 40])
def test_pyext_file_session_gate_and_window_arm_match_source(
  pyext: Any, tmp_path: Path, flush_bytes: int, start_idx: int
) -> None:
  lines = _all_corpus()
  path = tmp_path / "stats.txt"
  path.write_text("\n".join(lines) + "\n")
  assert pyext.parse_stats_file_codon_open(str(path), flush_bytes, start_idx, 0)
  got: Counter = Counter()
  while (frame := pyext.parse_stats_file_codon_next(0, 0)) is not None:
    for ln in frame["stats"]["host_copy"].decode().splitlines():
      c = ln.split("\t")
      got[(c[3], c[4], c[5])] += 1
  assert got == _source_shape(lines, start_idx)


@pytest.mark.parametrize("tiered", [True, False])
def test_pyext_spaced_device_matches_source(pyext: Any, tiered: bool) -> None:
  """The baked kernel keeps a spaced device and a ``/`` comm whole."""
  lines = _spaced_dev_corpus(tiered)
  out = pyext.parse_stats_lines_codon(lines, 0)
  stats = out["stats"]
  got = Counter(zip(stats["type"], stats["dev"], stats["event"], strict=True))
  assert got == _source_shape(lines, 0)
  assert ("beegfs_client", "vfs_read_bytes") in {(t, e) for t, _d, e in got}
  assert sorted(set(out["procs"]["proc"])) == [
    "gunicorn: worker",
    "kworker/u8:2",
  ]


def test_pyext_line_batch_carry_keys_survive_round_trip(pyext: Any) -> None:
  """Regression: carry keys join fields with NUL; the pyext used to copy them
  NUL-terminated, so ``h\\0cpu\\0...`` arrived as ``h`` and every carried
  delta/arc on the live (line-batch) path came back NULL."""
  key = "h\0cpu\x000\0user"
  reserved = "\0restart\0h"
  lines = ["!cpu user,E,W=64,U=cs", "20.0 J1 h", "cpu 0 150"]
  out = pyext.parse_stats_lines_codon(
    lines,
    0,
    carry_raw={
      key: [100.0, 64.0, 1.0, 10.0, 0.0, 0.0],
      reserved: [1.0, 2.0, 3.0],
    },
    carry_arc={"h\0cpu\0\0user": 10.0},
  )
  assert out["stats"]["delta"] == [50.0]
  assert out["stats"]["arc"] == [5.0]
  assert out["carry_raw"][key] == [150.0, 64.0, 1.0, 20.0, 0.0, 0.0]
  assert out["carry_raw"][reserved] == [1.0, 2.0, 3.0]
  assert "h" not in out["carry_raw"]


def test_pyext_line_batch_times_are_aware_utc(pyext: Any) -> None:
  """hpcperfstats04 2026-12-18: the pyext built naive local datetimes, which
  every consumer reads as UTC, so listend live rows landed 6 h early in a
  CST container; ``.timestamp()`` comparisons hid it."""
  from datetime import UTC, datetime

  out = pyext.parse_stats_lines_codon(
    ["!cpu user,E,W=64,U=cs", "1797610794.5 J1 h", "cpu 0 150"], 0
  )
  t = out["stats"]["time"][0]
  assert t.tzinfo is not None and t.utcoffset().total_seconds() == 0
  assert t == datetime.fromtimestamp(1797610794.5, tz=UTC)


def _pyext_sentinel_rows(pyext: Any, flushes: list[list[str]]) -> dict:
  carry_raw: dict = {"\0cfg\0bridge_max": [3.0]}
  carry_arc: dict = {}
  rows: dict = {}
  for lines in flushes:
    out = pyext.parse_stats_lines_codon(
      list(lines), 0, carry_raw=carry_raw, carry_arc=carry_arc
    )
    carry_raw, carry_arc = out["carry_raw"], out["carry_arc"]
    s = out["stats"]
    for i in range(len(s["type"])):
      key = (s["host"][i], s["type"][i], s["dev"][i], s["event"][i])
      t = s["time"][i]
      rows[(*key, t.timestamp() if hasattr(t, "timestamp") else float(t))] = (
        s["value"][i],
        s["delta"][i],
        s["arc"][i],
      )
  return rows


def test_pyext_sentinel_corpora_match_source(pyext: Any) -> None:
  from hpcperfstats.tests.test_codon_feed_delta_collapse_arc import (
    _assert_rows_match,
    _codon_sentinel_rows,
    _restart_drop_corpora,
    _sentinel_corpora,
  )

  mod = _load_feed_collapse()
  corpora = {**_sentinel_corpora(), **_restart_drop_corpora()}
  for name, flushes in corpora.items():
    want = _codon_sentinel_rows(mod, flushes)
    got = _pyext_sentinel_rows(pyext, flushes)
    assert want, name
    _assert_rows_match(
      {
        k: tuple(float("nan") if x is None else x for x in v)
        for k, v in got.items()
      },
      want,
    )


def test_pyext_counter_delta_blank_corpora_match_source(pyext: Any) -> None:
  """The baked delta step opens no delta and no carry from a DCGM blank,
  across flushes and next to value sentinels, like the kernel source."""
  from hpcperfstats.tests.test_codon_dcgm_blank_parity import (
    _blank_delta_corpora,
    _carry_counters,
    _codon_blank_run,
    _same_or_both_nan,
  )
  from hpcperfstats.tests.test_codon_feed_delta_collapse_arc import (
    _assert_rows_match,
  )

  mod = _load_feed_collapse()
  for name, flushes in _blank_delta_corpora().items():
    want, want_carry = _codon_blank_run(mod, flushes)
    got = _pyext_sentinel_rows(pyext, flushes)
    assert got, name
    _assert_rows_match(
      {
        k: tuple(float("nan") if x is None else x for x in v)
        for k, v in got.items()
      },
      want,
    )
    carry_raw: dict = {"\0cfg\0bridge_max": [3.0]}
    for lines in flushes:
      carry_raw = pyext.parse_stats_lines_codon(
        list(lines), 0, carry_raw=carry_raw, carry_arc={}
      )["carry_raw"]
    got_carry = _carry_counters(carry_raw)
    assert set(got_carry) == set(want_carry), name
    for key, wc in want_carry.items():
      gc = got_carry[key]
      assert len(gc) == len(wc), (name, key)
      same = map(_same_or_both_nan, gc, wc, strict=True)
      assert all(same), (name, key, gc, wc)


def test_pyext_matches_cpython_whole_file_path(pyext: Any) -> None:
  """The baked line batch and the CPython contents path (Codon off) give the
  same rows when ``$`` restarts or ``$build`` decide the deltas."""
  from hpcperfstats.tests.test_codon_feed_delta_collapse_arc import (
    _assert_rows_match,
    _cpython_whole_file_rows,
    _whole_file_corpora,
  )

  for name, lines in _whole_file_corpora().items():
    got = _pyext_sentinel_rows(pyext, [lines])
    assert got, name
    _assert_rows_match(
      {
        k: tuple(float("nan") if x is None else x for x in v)
        for k, v in got.items()
      },
      _cpython_whole_file_rows(lines),
    )


def test_pyext_overlapping_jid_gpu_payloads_keep_one_reading(
  pyext: Any,
) -> None:
  """The baked collapse takes one copy of a GPU reading two jid payloads of
  one shared-node burst both carried (it summed them: 148 % from 74 %)."""
  from hpcperfstats.tests.test_codon_feed_delta_collapse_arc import (
    _assert_rows_match,
  )
  from hpcperfstats.tests.test_keep_dev_type_set_parity import (
    _cpython_rows,
    _overlapping_gpu_tick_lines,
  )

  lines = _overlapping_gpu_tick_lines()
  got = _pyext_sentinel_rows(pyext, [lines])
  for typ in ("nvidia_gpu", "amd_gpu"):
    vals = {v[0] for k, v in got.items() if k[1:4] == (typ, "0", "gpu_util")}
    assert vals == {74.0}, typ
  py = _cpython_rows(lines)
  want = {
    (r.host, r.type, r.dev, r.event, float(r.time)): (r.value, r.delta, r.arc)
    for r in py.itertuples()
  }
  _assert_rows_match(
    {
      k: tuple(float("nan") if x is None else x for x in v)
      for k, v in got.items()
    },
    want,
  )


def test_pyext_resent_sample_counts_once(pyext: Any) -> None:
  """The baked delta step drops a whole sample delivered twice in one batch
  (hs04 2026-11-09: every value doubled, ``host_cpu`` 2 CPUs summed x2)."""
  from hpcperfstats.tests.test_codon_feed_delta_collapse_arc import (
    _assert_rows_match,
  )
  from hpcperfstats.tests.test_duplicate_sample_collapse_parity import (
    resent_sample_lines,
  )
  from hpcperfstats.tests.test_keep_dev_type_set_parity import _cpython_rows

  lines = resent_sample_lines()
  got = _pyext_sentinel_rows(pyext, [lines])
  cpu = {
    k[4]: v[0] for k, v in got.items() if k[1:4] == ("host_cpu", "", "user")
  }
  assert cpu == {1000.0: 3000.0, 1010.0: 3300.0, 1020.0: 3600.0}
  py = _cpython_rows(lines)
  want = {
    (r.host, r.type, r.dev, r.event, float(r.time)): (r.value, r.delta, r.arc)
    for r in py.itertuples()
  }
  _assert_rows_match(
    {
      k: tuple(float("nan") if x is None else x for x in v)
      for k, v in got.items()
    },
    want,
  )


def test_pyext_file_session_seeds_bridge_max(
  pyext: Any, tmp_path: Path
) -> None:
  """``bridge_max`` seeds the cleared slot carry: 3 missed samples bridge at
  3 and break at 2."""
  lines = ["!host_ib rx_bytes,E,W=64,U=B", "$hostname hostA"]
  for t, v in ((100, 0), (110, -3), (120, -3), (130, -3), (140, 40)):
    lines += [f"{t} J1 hostA", f"host_ib mlx5_0.1 {v}"]
  path = tmp_path / "stats.txt"
  path.write_text("\n".join(lines) + "\n")

  def delta_at_140(bridge_max: int) -> str:
    assert pyext.parse_stats_file_codon_open(
      str(path), 1 << 20, 0, 0, bridge_max=bridge_max
    )
    deltas = {}
    while (frame := pyext.parse_stats_file_codon_next(0, 0)) is not None:
      for ln in frame["stats"]["host_copy"].decode().splitlines():
        c = ln.split("\t")  # HOST_DATA_COPY_COLUMNS: delta is column 8
        deltas[float(c[7])] = c[8]
    return deltas[40.0]

  assert float(delta_at_140(3)) == 40.0
  assert delta_at_140(2) == "\\N"


# A host_proc comm made of raw bytes, as hpcperfstats01 ingested from
# v572-232 on 2026-11-30 (the kernel comm was ``\xff\xfe(x) Z 1``).
_NON_ASCII_STATS = (
  b"!host_cpu user,E,U=cs system,E,U=cs\n"
  b"!host_proc uid vm_rss threads\n"
  b"1795946197.0 9 hosta\n"
  b"host_cpu 0 1000 200\n"
  b"host_proc python/41/0-3/0 1000 2048 4\n"
  b"host_proc \xff\xfe(x) Z 1/3886044/0-27/0 0 5056 1\n"
  b"1795946257.0 9 hosta\n"
  b"host_cpu 0 1100 260\n"
  b"host_proc \xff\xfe(x) Z 1/3886044/0-27/0 0 5060 1\n"
)


def test_non_ascii_stats_bytes_decode_to_question_mark_both_engines() -> None:
  """Regression: both engines turn each stats byte >= 0x80 into ``?`` and
  parse the line like any other (Codon used to keep U+FFFD, a non-ASCII str
  the pyext cannot read)."""
  from hpcperfstats.dbload.lib.sync_timedb_parsing import (
    IncrementalStatsParser,
    _decode_stats_readline,
  )

  mod = _load_feed_collapse()
  raws = _NON_ASCII_STATS.splitlines(keepends=True)
  decoded = [_decode_stats_readline(r) for r in raws]
  assert decoded == [mod.stats_file_decode_line(r) for r in raws]
  assert "host_proc ??(x) Z 1/3886044/0-27/0 0 5056 1\n" in decoded
  lines = [ln.rstrip("\n") for ln in decoded]
  _assert_rows_match(_codon_rows(mod, lines), _cpython_rows(lines))
  parser = IncrementalStatsParser(0)
  parser.feed_lines(lines)
  assert {p["proc"] for p in parser.finish()[1]} == {"python", "??(x) Z 1"}


@pytest.mark.parametrize("emit_insert", [0, 1])
def test_pyext_file_session_non_ascii_bytes_parse(
  pyext: Any, tmp_path: Path, emit_insert: int
) -> None:
  """Regression (hpcperfstats01 2026-11-30): the baked kernel decoded these
  bytes to U+FFFD, whose Codon str carries its kind in the length word; the
  COPY window raised a bare ``MemoryError`` and the INSERT window crashed."""
  path = tmp_path / "stats.txt"
  path.write_bytes(_NON_ASCII_STATS)
  assert pyext.parse_stats_file_codon_open(str(path), 1 << 20, 0, 0)
  procs: set[str] = set()
  host_rows = 0
  while (
    frame := pyext.parse_stats_file_codon_next(0, emit_insert=emit_insert)
  ) is not None:
    stats = frame["stats"]
    if emit_insert:
      procs |= set(frame["procs"]["proc"])
      host_rows += len(stats["type"])
    else:
      proc_copy = stats["proc_copy"].decode("ascii").splitlines()
      procs |= {ln.split("\t")[2] for ln in proc_copy}
      host_rows += len(stats["host_copy"].decode("ascii").splitlines())
  assert procs == {"python", "??(x) Z 1"}
  assert host_rows > 0

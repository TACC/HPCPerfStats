"""Union merge and sealed-ingest spool read each source archive once.

hpcperfstats01 2026-12-10 (build dab82eda): day_close ``reconcile_merge`` for
2025-04-04 ran 24 h and copied 646 of 1,387 members, because every member ran
its own ``zstd -d -c <day>.tar.zst | tar -x ... <key>``, decompressing the
whole 11 GB zst (about 155 GB of tar) per member. Each source archive now gets
one ``tar -x -T <list>`` pass for all of its members (DE-47).
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tarfile
import time

import pytest

import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
from hpcperfstats.dbload.lib import sync_timedb_day_close_cooperation as coop
from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
  DayCloseYieldError,
)

pytestmark = pytest.mark.skipif(
  not shutil.which("zstd"), reason="zstd not on PATH"
)

DAY = "2025-04-04"


def _write_tar(path, rows):
  """Write ``(stored name, bytes)`` rows as a plain tar."""
  with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as tf:
    for name, data in rows:
      info = tarfile.TarInfo(name)
      info.size = len(data)
      info.mtime = 1
      tf.addfile(info, io.BytesIO(data))


def _write_zst(path, rows, tmp_path):
  """Write ``rows`` as a sealed ``.tar.zst`` (plain zstd of a tar)."""
  plain = tmp_path / "zst-src.tar"
  _write_tar(plain, rows)
  subprocess.run(["zstd", "-q", "-f", "-o", str(path), str(plain)], check=True)
  plain.unlink()


def _members(tar_path):
  """Return ``{key: bytes}`` of the tar's file members, in archive order."""
  with tarfile.open(tar_path) as tf:
    return {
      helpers.get_tar_member_name(m.name): tf.extractfile(m).read()
      for m in tf.getmembers()
      if m.isfile()
    }


@pytest.fixture
def popen_calls(monkeypatch):
  """Record the argv of every subprocess the helpers start."""
  calls: list[list[str]] = []
  real = subprocess.Popen

  class _Recording(real):
    def __init__(self, args, *a, **kw):
      calls.append([str(x) for x in args])
      super().__init__(args, *a, **kw)

  monkeypatch.setattr(subprocess, "Popen", _Recording)
  return calls


def _extract_runs(calls):
  return [c for c in calls if "-x" in c and "-T" in c]


def _decompress_runs(calls):
  return [c for c in calls if os.path.basename(c[0]) == "zstd" and "-d" in c]


@pytest.fixture
def quiet_rebuild(monkeypatch):
  monkeypatch.setattr(
    helpers, "invalidate_after_daily_tar_mutation", lambda *_a, **_k: None
  )


def _rebuild(tar, zst, union, sources=None, **kw):
  return helpers.rebuild_daily_tar_member_union_in_place(
    str(tar),
    str(zst),
    union,
    log_fn=None,
    stall_warn_s=9999,
    stall_yield_s=99999,
    union_sources=sources,
    **kw,
  )


def _day(tmp_path, n=6):
  """Open tar with h/t0..t{n-1}, sealed zst with h/z0..z{n-1} and h/t0."""
  tar = tmp_path / f"{DAY}.tar"
  zst = tmp_path / f"{DAY}.tar.zst"
  tar_rows = [(f"h/t{i}", b"T" * (i + 1)) for i in range(n)]
  zst_rows = [
    (f"./hpcperfstats/archive/h/z{i}", b"Z" * (i + 2)) for i in range(n)
  ]
  _write_tar(tar, tar_rows)
  _write_zst(zst, [*zst_rows, ("h/t0", b"zz")], tmp_path)
  union = {f"h/t{i}": i + 1 for i in range(n)}
  union.update({f"h/z{i}": i + 2 for i in range(n)})
  return tar, zst, union


@pytest.mark.usefixtures("quiet_rebuild")
def test_union_merge_reads_each_source_archive_once(tmp_path, popen_calls):
  """N members from two archives: one extract per archive, one zstd -d."""
  tar, zst, union = _day(tmp_path, n=6)
  sources = {k: ("tar" if "/t" in k else "zst") for k in union}
  assert _rebuild(tar, zst, union, sources) is True
  assert len(_extract_runs(popen_calls)) == 2
  assert len(_decompress_runs(popen_calls)) == 1
  merged = _members(tar)
  assert list(merged) == sorted(union)
  assert merged["h/t0"] == b"T" and merged["h/z5"] == b"Z" * 7
  assert not [p for p in os.listdir(tmp_path) if p.startswith("hps_union")]


@pytest.mark.usefixtures("quiet_rebuild")
def test_unknown_source_member_missing_from_tar_comes_from_zst(
  tmp_path, popen_calls
):
  """No chosen source: tar first, then the zst for what the tar lacks."""
  tar, zst, union = _day(tmp_path, n=3)
  assert _rebuild(tar, zst, union, None) is True
  assert len(_extract_runs(popen_calls)) == 2
  merged = _members(tar)
  assert merged["h/t0"] == b"T"
  assert merged["h/z1"] == b"Z" * 3


@pytest.mark.usefixtures("quiet_rebuild")
def test_member_chosen_from_tar_is_never_read_from_zst(tmp_path):
  """A ``tar``-sourced key absent from the tar fails the merge."""
  tar, zst, union = _day(tmp_path, n=2)
  union["h/z0"] = 2
  sources = dict.fromkeys(union, "tar")
  before = tar.read_bytes()
  assert _rebuild(tar, zst, union, sources) is False
  assert tar.read_bytes() == before
  assert not os.path.exists(f"{tar}.merge.tmp")


def test_extract_keeps_the_key_spelling_with_the_wanted_size(tmp_path):
  """Every prefix spelling is extracted; the size picks the copy."""
  tar = tmp_path / f"{DAY}.tar"
  _write_tar(
    tar,
    [
      ("./hpcperfstats/archive/h/a", b"long-copy!"),
      ("h/a", b"short"),
      ("h/b", b"bbb"),
      ("r/xh/c", b"other"),
    ],
  )
  work, tree, found = helpers._extract_member_copies(
    str(tar), {"h/a": 10, "h/b": 7, "h/c": 5}, str(tmp_path)
  )
  try:
    assert set(found) == {"h/a"}
    with open(found["h/a"], "rb") as fh:
      assert fh.read() == b"long-copy!"
    assert os.path.relpath(found["h/a"], tree).startswith("hpcperfstats/")
    left = [os.path.join(r, f) for r, _d, fs in os.walk(tree) for f in fs]
    assert left == [found["h/a"]]
  finally:
    shutil.rmtree(work)


def test_extract_fails_closed_on_a_truncated_archive(tmp_path):
  """A tar error other than not-found extracts nothing usable."""
  tar = tmp_path / f"{DAY}.tar"
  _write_tar(tar, [("h/a", b"a" * 4000), ("h/b", b"b" * 4000)])
  with open(tar, "r+b") as fh:
    fh.truncate(3000)
  work, _tree, found = helpers._extract_member_copies(
    str(tar), {"h/a": 4000, "h/b": 4000}, str(tmp_path)
  )
  shutil.rmtree(work)
  assert found == {}


@pytest.mark.usefixtures("quiet_rebuild")
def test_merge_cleans_its_extract_dir_on_exception(tmp_path, monkeypatch):
  tar, zst, union = _day(tmp_path, n=2)

  def boom(*_a, **_k):
    raise RuntimeError("append exploded")

  monkeypatch.setattr(helpers, "_gnu_tar_append_extracted_member", boom)
  assert _rebuild(tar, zst, union) is False
  assert not [p for p in os.listdir(tmp_path) if p.startswith("hps_union")]
  assert not os.path.exists(f"{tar}.merge.tmp")


def _slow_tar(tmp_path, monkeypatch, sleep_s):
  """Point the helpers at a tar that waits ``sleep_s`` before running."""
  script = tmp_path / "slow-tar"
  script.write_text(f'#!/bin/sh\nsleep {sleep_s}\nexec tar "$@"\n')
  script.chmod(0o755)
  monkeypatch.setattr(helpers, "_tar_list_executable", lambda: str(script))


@pytest.mark.usefixtures("quiet_rebuild")
def test_hot_path_yield_mid_extract_kills_the_pass_and_cleans_up(
  tmp_path, monkeypatch
):
  """The extract pass polls for a hot-path yield while it runs."""
  tar, zst, union = _day(tmp_path, n=2)
  _slow_tar(tmp_path, monkeypatch, 3)
  polls = []

  def yield_on_second_poll(tar_path, *, last_poll_monotonic, **_kw):
    polls.append(tar_path)
    if len(polls) >= 2:
      raise DayCloseYieldError(
        tar_path, phase="tar_merge", reason="ingest_tar_hot"
      )
    return last_poll_monotonic, False

  monkeypatch.setattr(
    coop, "check_day_close_yield_or_continue", yield_on_second_poll
  )
  with pytest.raises(DayCloseYieldError):
    _rebuild(tar, zst, union)
  assert not [p for p in os.listdir(tmp_path) if p.startswith("hps_union")]
  assert not os.path.exists(f"{tar}.merge.tmp")


@pytest.mark.usefixtures("quiet_rebuild")
def test_long_extract_pass_is_not_judged_stalled(tmp_path, monkeypatch):
  """A pass longer than the stall window is progress, not a stall yield."""
  tar, zst, union = _day(tmp_path, n=2)
  _slow_tar(tmp_path, monkeypatch, 2)
  t0 = time.monotonic()

  def fast_clock():
    return (time.monotonic() - t0) * 1000.0

  ok = helpers.rebuild_daily_tar_member_union_in_place(
    str(tar),
    str(zst),
    union,
    log_fn=None,
    monotonic_fn=fast_clock,
    stall_warn_s=1e9,
    stall_yield_s=1500.0,
    union_sources={k: "tar" if "/t" in k else "zst" for k in union},
  )
  assert ok is True


@pytest.mark.usefixtures("quiet_rebuild")
def test_union_extract_space_denial_extracts_nothing(
  tmp_path, monkeypatch, popen_calls
):
  """The extract pass is admitted by archive_space_admit for its bytes."""
  tar, zst, union = _day(tmp_path, n=3)
  ops = []

  def admit(path, need, *, op, log_fn=None):
    ops.append((op, need))
    return op != "union_extract"

  monkeypatch.setattr(helpers, "archive_space_admit", admit)
  sources = {k: "tar" if "/t" in k else "zst" for k in union}
  assert _rebuild(tar, zst, union, sources) is False
  assert ("union_extract", 1 + 2 + 3) in ops
  assert _extract_runs(popen_calls) == []
  assert not [p for p in os.listdir(tmp_path) if p.startswith("hps_union")]


def _sealed_day(tmp_path):
  zst = tmp_path / f"{DAY}.tar.zst"
  rows = [
    ("./hpcperfstats/archive/c1/100", b"a" * 5),
    ("hpcperfstats/archive/c1/200", b"b" * 50),
    ("hpcperfstats/archive/c2/300", b"c" * 7),
    ("hpcperfstats/archive/c2/300.v2", b"c" * 9),
    ("hpcperfstats/archive/c3/400", b"d" * 3),
  ]
  _write_zst(zst, rows, tmp_path)
  return zst


def test_sealed_spool_yields_in_listing_order_from_one_pass(
  tmp_path, popen_calls
):
  """Oversize and preserved copies are skipped; one extract for the rest."""
  zst = _sealed_day(tmp_path)
  spool = tmp_path / "spool"
  spool.mkdir()
  skipped = []
  out = []
  for name, path in helpers._iter_sealed_daily_archive_spooled_members(
    str(zst),
    str(spool),
    max_bytes=20,
    on_member_skipped=lambda: skipped.append(1),
  ):
    with open(path, "rb") as fh:
      out.append((name, fh.read()))
    os.remove(path)
  assert out == [("c1/100", b"a" * 5), ("c2/300", b"c" * 7), ("c3/400", b"ddd")]
  assert len(skipped) == 2
  assert len(_extract_runs(popen_calls)) == 1
  assert not [p for p in os.listdir(spool) if p.startswith("hps_union")]


def test_sealed_spool_cleans_extract_dir_when_closed_early(tmp_path):
  zst = _sealed_day(tmp_path)
  spool = tmp_path / "spool"
  spool.mkdir()
  gen = helpers._iter_sealed_daily_archive_spooled_members(
    str(zst), str(spool), max_bytes=0
  )
  name, _path = next(gen)
  assert name == "c1/100"
  gen.close()
  assert not [p for p in os.listdir(spool) if p.startswith("hps_union")]


def test_sealed_spool_space_denial_raises_before_extracting(
  tmp_path, monkeypatch, popen_calls
):
  zst = _sealed_day(tmp_path)
  spool = tmp_path / "spool"
  spool.mkdir()
  monkeypatch.setattr(helpers, "archive_space_admit", lambda *_a, **_k: False)
  with pytest.raises(RuntimeError) as err:
    list(
      helpers._iter_sealed_daily_archive_spooled_members(
        str(zst), str(spool), max_bytes=0
      )
    )
  msg = str(err.value)
  assert f"env:ENOSPC day={DAY} need_bytes={5 + 50 + 7 + 3} " in msg
  assert f"archive={zst}" in msg
  assert "rerun the sealed-archive ingest for this day once space frees" in msg
  assert _extract_runs(popen_calls) == []

"""Legacy daily ``.tar.gz`` migration: the day_close ``migrate_legacy_gz`` stage.

A gz-only day is converted by one streaming pass (gz -> zst tmp, hashed),
pass 1 re-reads the tmp, a no-clobber link places it, and the gz unlink gate
(pass 2, map, identity) removes the gz. A gz + zst day is dropped when the
zst already holds every gz chosen copy, else union-merged (largest size, then
newer member mtime, then the zst copy). Every gz may be the last copy, so
every failure keeps the gz.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import textwrap

import pytest

from hpcperfstats.dbload.lib import (
  sync_timedb_archive_helpers as helpers,
  sync_timedb_queue_orchestrator as qo,
  sync_timedb_sealed_member_map as smm,
)

pytestmark = pytest.mark.skipif(
  not shutil.which("zstd"), reason="zstd not on PATH"
)

DAY = "2020-02-10"
_P = "hpcperfstats/archive/"


def _tar_bytes(rows):
  buf = io.BytesIO()
  with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
    for name, data, mtime in rows:
      info = tarfile.TarInfo(_P + name)
      info.size = len(data)
      info.mtime = mtime
      tf.addfile(info, io.BytesIO(data))
  return buf.getvalue()


def _gz(path, rows):
  path.write_bytes(gzip.compress(_tar_bytes(rows), mtime=0))


def _zst(path, rows):
  subprocess.run(
    ["zstd", "-q", "-f", "-o", str(path)], input=_tar_bytes(rows), check=True
  )


def _listing(path):
  digest = helpers.stream_archive_member_digests(str(path))
  return {m.key: (m.size, m.sha256) for m in digest.members}


def _sha(data):
  return hashlib.sha256(data).hexdigest()


@pytest.fixture
def daily(tmp_path, monkeypatch):
  d = tmp_path / "daily"
  d.mkdir()
  smm._CACHE.clear()
  helpers._GZ_GATE_LOG_STATE.clear()
  qo._LEGACY_GZ_NEGATIVE_CACHE.clear()
  qo._BOOT_FULL_DISCOVER_PENDING.clear()
  monkeypatch.setattr(
    qo, "_day_close_live_ingest_or_populate", lambda *a: False
  )
  monkeypatch.setattr(
    qo, "_day_close_append_or_hot_active", lambda *a, **k: False
  )
  monkeypatch.setattr(qo.cfg, "get_archive_seal_parallel_workers", lambda: 2)
  monkeypatch.setattr(
    qo.cfg, "get_archive_keep_uncompressed_tar", lambda: False
  )
  monkeypatch.setattr(helpers, "archive_space_admit", lambda *a, **k: True)
  return d


def _paths(daily):
  tar = daily / f"{DAY}.tar"
  return tar, daily / f"{DAY}.tar.gz", daily / f"{DAY}.tar.zst"


def _run(daily, lines=None):
  sink = lines if lines is not None else []
  return qo._run_day_close_job(
    str(daily / f"{DAY}.tar"),
    tgz_archive_dir=str(daily),
    archive_data_dir=str(daily.parent),
    log_fn=lambda m, **k: sink.append(str(m)),
  )


def _stage(daily, **kw):
  tar = _paths(daily)[0]
  return helpers.migrate_one_daily_legacy_gz(
    str(tar),
    keep_tar=kw.pop("keep_tar", False),
    zstd_threads=1,
    compress_level=3,
    log_fn=kw.pop("log_fn", None),
    **kw,
  )


ROWS = [("c1/100", b"a" * 50, 100), ("c1/200", b"b" * 70, 200)]


def test_migrate_stage_converts_gz_only_byte_identical(daily):
  tar, gz, zst = _paths(daily)
  _gz(gz, ROWS)
  raw = gzip.decompress(gz.read_bytes())
  lines = []
  assert _run(daily, lines) == "complete", lines
  assert not gz.exists() and not tar.exists()
  assert (
    subprocess.run(
      ["zstd", "-dc", str(zst)], capture_output=True, check=True
    ).stdout
    == raw
  )
  assert smm.sealed_members_lookup(str(zst), request_rebuild=False) == {
    "c1/100": 50,
    "c1/200": 70,
  }
  assert any(
    "stage_exit" in ln and "stage=migrate_legacy_gz" in ln and "result=ok" in ln
    for ln in lines
  ), lines
  assert not list(daily.glob("*.tmp"))


def test_migrate_never_creates_open_tar(daily, monkeypatch):
  tar, gz, _ = _paths(daily)
  _gz(gz, ROWS)
  seen = []
  real = helpers.stream_archive_member_digests

  def spy(path, **kw):
    seen.append(
      tar.exists() or any(".migrate." in p.name for p in daily.iterdir())
    )
    return real(path, **kw)

  monkeypatch.setattr(helpers, "stream_archive_member_digests", spy)
  assert _stage(daily).result == "converted"
  assert seen and not any(seen) and not tar.exists()


def test_migrate_stage_keeps_gz_when_verify_hash_differs(daily, monkeypatch):
  """Bad compressor output fails pass 1: gz kept, tmp removed."""
  _, gz, zst = _paths(daily)
  _gz(gz, ROWS)
  monkeypatch.setattr(
    helpers,
    "_compress_argv",
    lambda out, threads, level: [
      "sh",
      "-c",
      'cat >/dev/null; printf garbage | zstd -q -o "$0"',
      out,
    ],
  )
  out = _stage(daily)
  assert out.result == "fail" and gz.exists() and not zst.exists()
  assert not list(daily.glob("*.tmp"))


def test_migrate_stage_fail_on_corrupt_gz_keeps_gz(daily):
  _, gz, zst = _paths(daily)
  _gz(gz, ROWS)
  data = bytearray(gz.read_bytes())
  data[len(data) // 2] ^= 0xFF
  gz.write_bytes(bytes(data))
  assert _stage(daily).result == "fail"
  assert gz.exists() and not zst.exists()
  assert not list(daily.glob("*.tmp"))


def test_stage_removes_own_tmp_on_failure(daily, monkeypatch):
  """The stage removes its tmp itself (the sweep deletes only in apply mode)."""
  _, gz, _ = _paths(daily)
  _gz(gz, ROWS)
  (daily / f"{DAY}.tar.zst.gz2zst.tmp").write_bytes(b"leftover")
  monkeypatch.setattr(
    helpers,
    "_compress_argv",
    lambda out, threads, level: ["sh", "-c", "cat >/dev/null; exit 3", out],
  )
  assert _stage(daily).result == "fail"
  assert not list(daily.glob("*.tmp")) and gz.exists()


def test_migrate_stage_drop_only_requires_sha256_match(daily):
  """Same name and size, different bytes: no drop; the union merge decides."""
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"g" * 50, 100)])
  _zst(zst, [("c1/100", b"z" * 50, 100)])
  out = _stage(daily)
  assert out.result == "merged"
  assert _listing(zst) == {"c1/100": (50, _sha(b"z" * 50))}
  assert not gz.exists()


def test_migrate_stage_drops_gz_already_in_zst(daily, monkeypatch):
  _, gz, zst = _paths(daily)
  _gz(gz, ROWS)
  _zst(zst, [*ROWS, ("c1/300", b"c", 300)])
  before = os.stat(zst).st_ino
  assert _stage(daily).result == "dropped"
  assert not gz.exists() and os.stat(zst).st_ino == before


def test_merge_largest_size_wins_per_shared_member(daily):
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"g" * 80, 100), ("c1/200", b"g" * 10, 200)])
  _zst(zst, [("c1/100", b"z" * 50, 100), ("c1/200", b"z" * 70, 200)])
  assert _stage(daily).result == "merged"
  assert _listing(zst) == {
    "c1/100": (80, _sha(b"g" * 80)),
    "c1/200": (70, _sha(b"z" * 70)),
  }


def test_merge_keeps_members_present_in_one_archive_only(daily):
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"g" * 5, 1), ("c2/100", b"only-gz", 1)])
  _zst(zst, [("c1/100", b"z" * 9, 1), ("c3/100", b"only-zst", 1)])
  assert _stage(daily).result == "merged"
  assert _listing(zst) == {
    "c1/100": (9, _sha(b"z" * 9)),
    "c2/100": (7, _sha(b"only-gz")),
    "c3/100": (8, _sha(b"only-zst")),
  }
  assert smm.sealed_members_lookup(str(zst), request_rebuild=False) == {
    "c1/100": 9,
    "c2/100": 7,
    "c3/100": 8,
  }


@pytest.mark.parametrize("newer", ["gz", "zst"])
def test_merge_equal_size_different_hash_newer_mtime_wins(daily, newer):
  _, gz, zst = _paths(daily)
  gz_m, zst_m = (200, 100) if newer == "gz" else (100, 200)
  _gz(gz, [("c1/100", b"g" * 10, gz_m)])
  _zst(zst, [("c1/100", b"z" * 10, zst_m)])
  assert _stage(daily).result == "merged"
  want = b"g" * 10 if newer == "gz" else b"z" * 10
  assert _listing(zst) == {"c1/100": (10, _sha(want))}
  assert not gz.exists()


def test_merge_equal_size_equal_mtime_different_hash_zst_wins(daily):
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"g" * 10, 100), ("c1/200", b"x" * 3, 5)])
  _zst(zst, [("c1/100", b"z" * 10, 100)])
  lines = []
  assert _stage(daily, log_fn=lambda m, **k: lines.append(m)).result == "merged"
  assert _listing(zst)["c1/100"] == (10, _sha(b"z" * 10))
  ties = [ln for ln in lines if "tie_zst_wins_n=1" in ln]
  assert len(ties) == 1 and f"day={DAY}" in ties[0]


def test_merge_chosen_set_discards_smaller_duplicates(daily):
  _, gz, zst = _paths(daily)
  _gz(
    gz, [("c1/100", b"g" * 3, 1), ("c1/100", b"g" * 30, 2), ("c2/1", b"n", 1)]
  )
  _zst(zst, [("c1/100", b"z" * 20, 1)])
  assert _stage(daily).result == "merged"
  assert _listing(zst) == {
    "c1/100": (30, _sha(b"g" * 30)),
    "c2/1": (1, _sha(b"n")),
  }
  digest = helpers.stream_archive_member_digests(str(zst))
  assert [m.key for m in digest.members].count("c1/100") == 1


def test_convert_multiset_keeps_duplicates(daily):
  _, gz, zst = _paths(daily)
  rows = [("c1/100", b"g" * 3, 1), ("c1/100", b"g" * 30, 2)]
  _gz(gz, rows)
  assert _stage(daily).result == "converted"
  digest = helpers.stream_archive_member_digests(str(zst))
  assert [(m.key, m.size) for m in digest.members] == [
    ("c1/100", 3),
    ("c1/100", 30),
  ]


def test_merge_pass1_requires_every_old_zst_member(daily, monkeypatch):
  """C3: a merged tmp missing a zst-only member is refused before replace."""
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"g" * 9, 1)])
  _zst(zst, [("c1/100", b"z" * 5, 1), ("c9/1", b"zst-only", 1)])
  before = (os.stat(zst).st_ino, zst.read_bytes())
  real = helpers._emit_chosen_members

  def lossy(chosen, *a, **k):
    chosen = {k2: v for k2, v in chosen.items() if k2 != "c9/1"}
    return real(chosen, *a, **k)

  monkeypatch.setattr(helpers, "_emit_chosen_members", lossy)
  out = _stage(daily)
  assert out.result == "fail" and "pass1" in out.reason
  assert (os.stat(zst).st_ino, zst.read_bytes()) == before and gz.exists()
  assert not list(daily.glob("*.tmp"))


def test_merge_replaces_old_zst_only_after_pass1(daily, monkeypatch):
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"g" * 9, 1)])
  _zst(zst, [("c1/100", b"z" * 5, 1)])
  ino = os.stat(zst).st_ino
  inos = []
  real = helpers.stream_archive_member_digests

  def spy(path, **kw):
    inos.append((os.path.basename(path), os.stat(zst).st_ino))
    return real(path, **kw)

  monkeypatch.setattr(helpers, "stream_archive_member_digests", spy)
  assert _stage(daily).result == "merged"
  pass1 = [i for name, i in inos if name.endswith(".gzmerge.tmp")]
  assert pass1 == [ino]


def test_merge_no_map_step_before_replace(daily, monkeypatch):
  """S7: no map write or rebuild request happens before the replace."""
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"g" * 9, 1)])
  _zst(zst, [("c1/100", b"z" * 5, 1)])
  ino = os.stat(zst).st_ino
  events = []
  real_write = helpers.write_sealed_member_map
  monkeypatch.setattr(
    helpers,
    "write_sealed_member_map",
    lambda *a, **k: (
      events.append(("map", os.stat(zst).st_ino, k.get("source")))
      or real_write(*a, **k)
    ),
  )
  monkeypatch.setattr(
    smm, "request_sealed_member_map_rebuild", lambda p: events.append(("rb",))
  )
  assert _stage(daily).result == "merged"
  assert [e for e in events if e[0] == "rb"] == []
  maps = [e for e in events if e[0] == "map"]
  assert maps and all(i != ino for _, i, _ in maps)
  assert maps[-1][2] == "gz_merge"


def test_merge_unlinks_gz_only_after_pass2_and_identity(daily, monkeypatch):
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"g" * 9, 1)])
  _zst(zst, [("c1/100", b"z" * 5, 1)])
  calls = []
  real = helpers.unlink_legacy_gz_verified
  monkeypatch.setattr(
    helpers,
    "unlink_legacy_gz_verified",
    lambda *a, **k: calls.append(k["proof"]) or real(*a, **k),
  )
  assert _stage(daily).result == "merged"
  assert calls == [helpers.GZ_PROOF_CHOSEN] and not gz.exists()


def _kept_tar(daily, rows):
  """Write a kept sealed tar and the zst's map (the seal writes both)."""
  tar, _, zst = _paths(daily)
  tar.write_bytes(_tar_bytes(rows))
  if zst.exists():
    helpers.write_sealed_member_map(
      str(zst), {_P + n: len(b) for n, b, _ in rows}, source="seal"
    )
  return tar


def test_merge_kept_tar_day_merges_under_tar_lock(daily):
  tar, gz, zst = _paths(daily)
  _gz(gz, [("c2/1", b"g", 1)])
  _zst(zst, ROWS)
  _kept_tar(daily, ROWS)
  out = _stage(daily, keep_tar=True)
  assert out.result == "merged"
  assert not tar.exists() and not gz.exists()
  assert set(_listing(zst)) == {"c1/100", "c1/200", "c2/1"}


def test_merge_deletes_kept_tar_after_pass2_before_gz_unlink(
  daily, monkeypatch
):
  tar, gz, zst = _paths(daily)
  _gz(gz, [("c2/1", b"g", 1)])
  _zst(zst, ROWS)
  _kept_tar(daily, ROWS)
  order = []
  real_gate = helpers.unlink_legacy_gz_verified

  def gate(*a, **k):
    before = k["before_unlink"]

    def wrapped(placed):
      order.append(("tar_delete", tar.exists()))
      out = before(placed)
      order.append(("tar_deleted", not tar.exists()))
      return out

    k["before_unlink"] = wrapped
    ok = real_gate(*a, **k)
    order.append(("gz_unlinked", not gz.exists()))
    return ok

  monkeypatch.setattr(helpers, "unlink_legacy_gz_verified", gate)
  assert _stage(daily, keep_tar=True).result == "merged"
  assert order == [
    ("tar_delete", True),
    ("tar_deleted", True),
    ("gz_unlinked", True),
  ]


def test_kept_tar_delete_proves_sha256(daily, monkeypatch):
  """S8: M9a refuses when a tar member differs from the zst copy (same size)."""
  tar, gz, zst = _paths(daily)
  _gz(gz, [("c2/1", b"g", 1)])
  _zst(zst, ROWS)
  _kept_tar(daily, [("c1/100", b"q" * 50, 100), ROWS[1]])
  monkeypatch.setattr(
    helpers, "legacy_gz_stage_case", lambda tar_path, keep_tar: "b"
  )
  out = _stage(daily, keep_tar=True)
  assert out.result == "kept"
  assert tar.exists() and gz.exists()


def test_case_b_requires_keep_tar_yes(daily):
  tar, gz, zst = _paths(daily)
  _gz(gz, [("c2/1", b"g", 1)])
  _zst(zst, ROWS)
  _kept_tar(daily, ROWS)
  helpers.write_sealed_member_map(
    str(zst), {_P + n: len(b) for n, b, _ in ROWS}, source="seal"
  )
  assert helpers.legacy_gz_stage_case(str(tar), keep_tar=False) is None
  assert helpers.legacy_gz_stage_case(str(tar), keep_tar=True) == "b"


def test_case_c_requires_gz_merge_map_source(daily):
  tar, gz, zst = _paths(daily)
  _gz(gz, [("c2/1", b"g", 1)])
  _zst(zst, [*ROWS, ("c2/1", b"g", 1)])
  _kept_tar(daily, ROWS)
  members = {_P + n: len(b) for n, b, _ in [*ROWS, ("c2/1", b"g", 1)]}
  helpers.write_sealed_member_map(str(zst), members, source="seal")
  assert helpers.legacy_gz_stage_case(str(tar), keep_tar=False) is None
  helpers.write_sealed_member_map(str(zst), members, source="gz_merge")
  assert helpers.legacy_gz_stage_case(str(tar), keep_tar=False) == "c"


def test_merge_resumes_stale_kept_tar_case_c(daily):
  """Kill between map write and M9a: case (c) finishes M9a and M10."""
  tar, gz, zst = _paths(daily)
  _gz(gz, [("c2/1", b"g", 1)])
  _zst(zst, [*ROWS, ("c2/1", b"g", 1)])
  _kept_tar(daily, ROWS)
  members = {_P + n: len(b) for n, b, _ in [*ROWS, ("c2/1", b"g", 1)]}
  helpers.write_sealed_member_map(str(zst), members, source="gz_merge")
  assert _stage(daily).result in ("dropped", "merged")
  assert not tar.exists() and not gz.exists()


def test_entry_predicates_do_no_t2_reads(daily, monkeypatch):
  """Item 3: cases (a)-(c) decide without decompressing an archive."""
  tar, gz, zst = _paths(daily)
  _gz(gz, [("c2/1", b"g", 1)])
  _zst(zst, ROWS)
  _kept_tar(daily, ROWS)
  helpers.write_sealed_member_map(
    str(zst), {_P + n: len(b) for n, b, _ in ROWS}, source="seal"
  )

  def boom(*a, **k):
    raise AssertionError("T2 read in an entry predicate")

  monkeypatch.setattr(helpers, "stream_archive_member_digests", boom)
  monkeypatch.setattr(helpers, "zstd_test", boom)
  monkeypatch.setattr(
    helpers, "_scan_compressed_archive_members_and_readable", boom
  )
  for keep in (True, False):
    helpers.legacy_gz_stage_case(str(tar), keep_tar=keep)
  tar.unlink()
  assert helpers.legacy_gz_stage_case(str(tar), keep_tar=False) == "a"


def _raw_day(daily, names_sizes):
  """Closed raw files of DAY under ``<archive>/<host>.ext/<epoch>``."""
  import datetime as dt

  epoch = int(dt.datetime.fromisoformat(DAY + "T12:00:00").timestamp())
  out = []
  for i, size in enumerate(names_sizes):
    host = daily.parent / "c1.ext"
    host.mkdir(exist_ok=True)
    path = host / str(epoch + i)
    path.write_bytes(b"r" * size)
    out.append(path)
  return out


def test_migrate_stage_hands_off_when_raw_present(daily, monkeypatch):
  """Q12: closed raw not in the gz -> no migrate; no_tar_handoff runs."""
  _, gz, zst = _paths(daily)
  _gz(gz, ROWS)
  raw = daily.parent / "host" / "c9" / "1"
  raw.parent.mkdir(parents=True)
  raw.write_bytes(b"r")
  monkeypatch.setattr(
    qo.jd, "closed_raw_paths_for_day", lambda root, day: [str(raw)]
  )
  monkeypatch.setattr(qo.jr, "day_close_is_complete", lambda *a, **k: False)
  lines = []
  _run(daily, lines)
  assert gz.exists() and not zst.exists()
  assert any("stage=no_tar_handoff" in ln for ln in lines), lines


def test_migrate_when_all_closed_raw_already_in_gz(daily, monkeypatch):
  """B2/R2: closed raw that is a gz member (same key, size <=) migrates."""
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"a" * 50, 100)])
  raw = daily.parent / "host" / "c1" / "100"
  raw.parent.mkdir(parents=True)
  raw.write_bytes(b"a" * 50)
  monkeypatch.setattr(
    qo.jd, "closed_raw_paths_for_day", lambda root, day: [str(raw)]
  )
  _run(daily)
  assert zst.exists() and not gz.exists()
  members = smm.sealed_members_lookup(str(zst), request_rebuild=False)
  assert smm.raw_path_in_sealed_members(str(raw), members)


def test_migrate_raw_check_negative_cache_skips_second_stream(
  daily, monkeypatch
):
  _, gz, _ = _paths(daily)
  _gz(gz, ROWS)
  raw = daily.parent / "host" / "c9" / "1"
  raw.parent.mkdir(parents=True)
  raw.write_bytes(b"r")
  monkeypatch.setattr(
    qo.jd, "closed_raw_paths_for_day", lambda root, day: [str(raw)]
  )
  streams = []
  real = helpers.stream_archive_member_digests
  monkeypatch.setattr(
    helpers,
    "stream_archive_member_digests",
    lambda p, **k: streams.append(p) or real(p, **k),
  )
  _run(daily)
  _run(daily)
  assert len(streams) == 1


@pytest.mark.parametrize(
  "setup,reason",
  [
    ("slot", "seal_slot_busy"),
    ("single_flight", "migrate_single_flight"),
    ("discover", "full_discover_pending"),
    ("space", "env:ENOSPC"),
    ("append", "inflight_append"),
    ("one_worker", "seal_workers_below_2"),
  ],
)
def test_migrate_stage_yields(daily, monkeypatch, setup, reason):
  """Yields: no attempt bump (outcome yielded), locks and slot released."""
  tar, gz, zst = _paths(daily)
  _gz(gz, ROWS)
  held = []
  if setup == "slot":
    for other in ("2020-02-01", "2020-02-02"):
      assert helpers.try_claim_seal_slot(str(daily / f"{other}.tar"))
      held.append(str(daily / f"{other}.tar"))
  elif setup == "single_flight":
    assert qo._LEGACY_GZ_MIGRATE_ACTIVE.acquire(blocking=False)
  elif setup == "discover":
    qo._BOOT_FULL_DISCOVER_PENDING.set()
  elif setup == "space":
    monkeypatch.setattr(helpers, "archive_space_admit", lambda *a, **k: False)
  elif setup == "append":
    monkeypatch.setattr(
      qo, "_day_close_append_or_hot_active", lambda *a, **k: True
    )
  elif setup == "one_worker":
    monkeypatch.setattr(qo.cfg, "get_archive_seal_parallel_workers", lambda: 1)
  lines = []
  try:
    assert _run(daily, lines) == "yielded"
  finally:
    for other in held:
      helpers.release_seal_slot(other)
    if setup == "single_flight":
      qo._LEGACY_GZ_MIGRATE_ACTIVE.release()
    qo._BOOT_FULL_DISCOVER_PENDING.clear()
  assert gz.exists() and not zst.exists()
  assert any(
    "stage=migrate_legacy_gz" in ln and "result=yielded" in ln and reason in ln
    for ln in lines
  ), lines
  assert helpers.try_claim_seal_slot(str(tar))
  helpers.release_seal_slot(str(tar))
  assert qo._LEGACY_GZ_MIGRATE_ACTIVE.acquire(blocking=False)
  qo._LEGACY_GZ_MIGRATE_ACTIVE.release()


def test_migrate_stage_waits_when_one_seal_worker(daily, monkeypatch):
  """Q16: one seal worker -> wait before any lock or slot, one log line."""
  _, gz, _ = _paths(daily)
  _gz(gz, ROWS)
  monkeypatch.setattr(qo.cfg, "get_archive_seal_parallel_workers", lambda: 1)
  qo._LEGACY_GZ_WAIT_LOG_STATE.clear()
  claims = []
  monkeypatch.setattr(
    qo, "try_claim_seal_slot", lambda t: claims.append(t) or True
  )
  lines = []
  for _ in range(3):
    assert _run(daily, lines) == "yielded"
  waits = [ln for ln in lines if "migrate_legacy_gz wait" in ln]
  assert len(waits) == 1 and "archive_seal_parallel_workers=1" in waits[0]
  assert claims == []


def test_merge_admit_uses_gz_plus_zst_size(daily, monkeypatch):
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"g" * 9, 1)])
  _zst(zst, [("c1/100", b"z" * 5, 1)])
  asked = []
  monkeypatch.setattr(
    helpers,
    "archive_space_admit",
    lambda path, need, **k: asked.append((need, k.get("op"))) or False,
  )
  lines = []
  assert _run(daily, lines) == "yielded"
  assert asked == [
    (gz.stat().st_size + zst.stat().st_size, "migrate_legacy_gz")
  ]


def test_migrate_stage_fail_returns_bumping_outcome(daily):
  """A failed convert returns legacy_gz_fail (drain bumps the attempt)."""
  _, gz, _ = _paths(daily)
  gz.write_bytes(b"not a gzip stream")
  assert _run(daily) == "legacy_gz_fail"
  assert gz.exists()


_KILL_CHILD = textwrap.dedent(
  """
  import os, signal, sys
  sys.path.insert(0, {root!r})
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as h
  step, tar = sys.argv[1:]
  die = lambda *a, **k: os.kill(os.getpid(), signal.SIGKILL)
  n = {{}}

  def after(name, fn, when):
    def wrapped(*a, **k):
      out = fn(*a, **k)
      n[name] = n.get(name, 0) + 1
      if n[name] == when:
        die()
      return out
    return wrapped

  def before(name, fn, when):
    def wrapped(*a, **k):
      n[name] = n.get(name, 0) + 1
      if n[name] == when:
        die()
      return fn(*a, **k)
    return wrapped

  kind, _, num = step.partition(":")
  num = int(num or 1)
  if kind == "stream_mid":
    real = h._HashingTeeReader.read
    def read(self, size=-1, _c=[0]):
      _c[0] += 1
      if _c[0] == 3:
        die()
      return real(self, size)
    h._HashingTeeReader.read = read
  elif kind == "stream_after":
    h.stream_archive_member_digests = after(
      "s", h.stream_archive_member_digests, num)
  elif kind == "link":
    os.link = after("l", os.link, 1)
  elif kind == "replace":
    os.replace = after("r", os.replace, num)
  elif kind == "map":
    h.write_sealed_member_map = after("m", h.write_sealed_member_map, 1)
  elif kind == "unlink_tar":
    os.unlink = before("u", os.unlink, num)
  elif kind == "fsync_dir":
    h._fsync_dir = after("f", h._fsync_dir, num)
  keep = os.path.exists(tar)
  h.migrate_one_daily_legacy_gz(
    tar, keep_tar=keep, zstd_threads=1, compress_level=3, log_fn=None)
  """
)


def _kill(tmp_path, daily, step):
  root = os.path.dirname(os.path.dirname(os.path.dirname(helpers.__file__)))
  script = tmp_path / "child.py"
  script.write_text(_KILL_CHILD.format(root=root))
  return subprocess.run(
    [sys.executable, str(script), step, str(daily / f"{DAY}.tar")],
    capture_output=True,
    text=True,
  )


def _assert_copy_survives(daily, want_keys):
  _, gz, zst = _paths(daily)
  keys = set()
  if gz.exists():
    keys |= set(_listing(gz))
  if zst.exists():
    keys |= set(_listing(zst))
  assert keys >= want_keys


# Convert: K1 stream, K2 pass 1, K3 link, K4 pass 2, K5 map, K6 unlink.
_CONVERT_STEPS = [
  "stream_mid",
  "stream_after:1",
  "stream_after:2",
  "link",
  "fsync_dir:1",
  "stream_after:3",
  "map",
  "fsync_dir:2",
]


@pytest.mark.parametrize("step", _CONVERT_STEPS)
def test_migrate_kill_at_every_step_keeps_a_copy(daily, tmp_path, step):
  _tar, gz, zst = _paths(daily)
  _gz(gz, ROWS)
  proc = _kill(tmp_path, daily, step)
  assert proc.returncode == -signal.SIGKILL, (step, proc.stderr)
  _assert_copy_survives(daily, {"c1/100", "c1/200"})
  if not gz.exists():
    assert step == "fsync_dir:2"
  # On restart the sweep removes the tmp and the next claim converges.
  for tmp in daily.glob("*.gz2zst.tmp"):
    tmp.unlink()
  out = _stage(daily)
  assert out.result in ("converted", "dropped") or not gz.exists(), out
  assert not gz.exists() and set(_listing(zst)) == {"c1/100", "c1/200"}
  assert smm.sealed_members_lookup(str(zst), request_rebuild=False)


# Merge: M1 gz, M2 zst, M4 emit, M5 pass 1, M7 replace, M9 pass 2, M8 map,
# M10 unlink.
_MERGE_STEPS = [
  "stream_after:1",
  "stream_after:2",
  "stream_mid",
  "stream_after:3",
  "replace:1",
  "stream_after:4",
  "map",
  "fsync_dir:2",
]


@pytest.mark.parametrize("step", _MERGE_STEPS)
def test_merge_kill_at_every_step_keeps_gz_and_a_complete_zst(
  daily, tmp_path, step
):
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"g" * 9, 1), ("c2/1", b"gz-only", 1)])
  _zst(zst, [("c1/100", b"z" * 5, 1), ("c3/1", b"zst-only", 1)])
  proc = _kill(tmp_path, daily, step)
  assert proc.returncode == -signal.SIGKILL, (step, proc.stderr)
  assert set(_listing(zst)) >= {"c1/100", "c3/1"}
  if not gz.exists():
    assert set(_listing(zst)) == {"c1/100", "c2/1", "c3/1"}
  for tmp in daily.glob("*.tmp"):
    tmp.unlink()
  _stage(daily)
  assert not gz.exists()
  assert _listing(zst) == {
    "c1/100": (9, _sha(b"g" * 9)),
    "c2/1": (7, _sha(b"gz-only")),
    "c3/1": (8, _sha(b"zst-only")),
  }


@pytest.mark.parametrize(
  "step", ["replace:1", "stream_after:4", "unlink_tar:1", "fsync_dir:2"]
)
def test_merge_kill_at_every_kept_tar_step(daily, tmp_path, step):
  """Q19b: the zst always holds every member the kept tar held."""
  tar, gz, zst = _paths(daily)
  _gz(gz, [("c2/1", b"g", 1)])
  _zst(zst, ROWS)
  _kept_tar(daily, ROWS)
  helpers.write_sealed_member_map(
    str(zst), {_P + n: len(b) for n, b, _ in ROWS}, source="seal"
  )
  proc = _kill(tmp_path, daily, step)
  assert proc.returncode == -signal.SIGKILL, (step, proc.stderr)
  assert set(_listing(zst)) >= {"c1/100", "c1/200"}
  if not gz.exists():
    assert not tar.exists()
  for tmp in daily.glob("*.tmp"):
    tmp.unlink()
  out = _stage(daily, keep_tar=True)
  if step in ("replace:1", "stream_after:4"):
    # No gz_merge map yet: not case (c); the stale tar takes the seal guard
    # and reconcile route, and the gz stays meanwhile.
    assert out.result == "skipped" and gz.exists()
    return
  assert not gz.exists()
  assert set(_listing(zst)) == {"c1/100", "c1/200", "c2/1"}


def test_append_after_merge_restores_from_zst(daily):
  """Q19b: after a kept-tar merge a late append restores from the zst."""
  tar, gz, zst = _paths(daily)
  _gz(gz, [("c2/1", b"g", 1)])
  _zst(zst, ROWS)
  _kept_tar(daily, ROWS)
  assert _stage(daily, keep_tar=True).result == "merged"
  assert not tar.exists()
  assert helpers.ensure_daily_tar_restored_for_append(
    str(tar), 1, space_gate="growth"
  )
  with tarfile.open(tar) as tf:
    keys = {helpers.get_tar_member_name(m.name) for m in tf}
  assert keys == {"c1/100", "c1/200", "c2/1"}


def test_r2_raw_deleted_after_merge_where_zst_copy_won(
  daily, monkeypatch, dl3_prefix_drain
):
  """Review-2 item 4: raw equal to the gz copy, the larger zst copy wins the
  merge; the raw is covered (deletable, not re-appended) once the worker has
  proven it is a prefix of the zst copy."""
  _, gz, zst = _paths(daily)
  _gz(gz, [("c1/100", b"a" * 50, 100)])
  _zst(zst, [("c1/100", b"a" * 80, 100)])
  raw = daily.parent / "host" / "c1" / "100"
  raw.parent.mkdir(parents=True)
  raw.write_bytes(b"a" * 50)
  monkeypatch.setattr(
    qo.jd, "closed_raw_paths_for_day", lambda root, day: [str(raw)]
  )
  _run(daily)
  assert zst.exists() and not gz.exists()
  assert _listing(zst) == {"c1/100": (80, _sha(b"a" * 80))}
  members = smm.sealed_members_lookup(str(zst), request_rebuild=False)
  assert members == {"c1/100": 80}
  assert not smm.raw_path_in_sealed_members(str(raw), members, str(zst))
  assert helpers.filter_files_to_add_to_archive(
    [str(raw)], members, archive_path=str(zst)
  ) == [str(raw)]
  dl3_prefix_drain()
  assert smm.raw_path_in_sealed_members(str(raw), members, str(zst))
  assert helpers.get_verified_files_to_remove(
    [str(raw)], members, archive_path=str(zst)
  ) == [str(raw)]
  assert (
    helpers.filter_files_to_add_to_archive(
      [str(raw)], members, archive_path=str(zst)
    )
    == []
  )

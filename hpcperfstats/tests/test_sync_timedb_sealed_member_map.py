"""Unit tests for sync_timedb_sealed_member_map (T0 sealed member lookups)."""

from __future__ import annotations

import os

from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm


def test_write_then_lookup_and_identity_invalidation(tmp_path):
  sealed = tmp_path / "2026-01-01.tar.zst"
  sealed.write_bytes(b"sealed")
  assert smm.write_sealed_member_map(str(sealed), {"h/1": 3}, source="seal")
  smm._CACHE.clear()
  assert smm.sealed_members_lookup(str(sealed), request_rebuild=False) == {
    "h/1": 3
  }
  st = os.stat(sealed)
  os.utime(sealed, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
  assert smm.sealed_members_lookup(str(sealed), request_rebuild=False) is None


def test_write_skipped_when_file_changed_since_read(tmp_path):
  sealed = tmp_path / "2026-01-02.tar.zst"
  sealed.write_bytes(b"a")
  before = smm.archive_identity(str(sealed))
  sealed.write_bytes(b"bb")
  assert not smm.write_sealed_member_map(
    str(sealed), {"x": 1}, source="rebuild", identity=before
  )


def test_raw_path_membership_requires_same_size(tmp_path):
  raw = tmp_path / "1"
  raw.write_text("abc")
  name = "/".join(raw.parts[-2:])
  assert smm.raw_path_in_sealed_members(str(raw), {name: 3})
  assert not smm.raw_path_in_sealed_members(str(raw), {name: 4})


# --- DE-36: ``./``-prefixed tar member names are the same file ---


def test_parse_tar_tvf_normalizes_dot_slash_member_name():
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _parse_tar_tvf_size_and_name,
  )

  line = "-rw-r--r-- 0/0 12 2026-01-01 00:00 ./host/file"
  assert _parse_tar_tvf_size_and_name(line) == ("host/file", 12)
  bsd = "-rw-r--r--  0 0  0  7 Jan  1 00:00 ./host/file"
  assert _parse_tar_tvf_size_and_name(bsd) == ("host/file", 7)


def test_get_tar_member_name_normalizes_dot_segments():
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    get_tar_member_name,
  )

  assert get_tar_member_name("/./a/b") == "a/b"
  assert get_tar_member_name("/a/b") == "a/b"
  assert get_tar_member_name("/a//b") == "a/b"


def _write_legacy_map(sealed, entries):
  """Persist a map as an older build did (keys stored verbatim)."""
  from hpcperfstats.dbload.lib.sync_timedb_persistence import (
    save_persistence_document,
  )

  map_path = smm.sealed_member_map_path(str(sealed))
  os.makedirs(os.path.dirname(map_path), exist_ok=True)
  save_persistence_document(
    map_path,
    smm.SEALED_MEMBER_MAP_KIND,
    {
      "sealed_path": str(sealed),
      "zst_identity": smm.archive_identity(str(sealed)),
      "entries": entries,
      "members_sha256": smm._members_sha256(entries),
      "source": "sweep",
      "written_at": 0.0,
    },
  )
  smm._CACHE.clear()


def test_sealed_members_lookup_merges_dot_slash_spellings_max_size(tmp_path):
  sealed = tmp_path / "2026-10-17.tar.zst"
  sealed.write_bytes(b"sealed")
  _write_legacy_map(sealed, {"./h/1": 9, "h/1": 4, "./h/2": 5, "h/3": 6})
  assert smm.sealed_members_lookup(str(sealed), request_rebuild=False) == {
    "h/1": 9,
    "h/2": 5,
    "h/3": 6,
  }


def test_raw_path_in_sealed_members_matches_dot_slash_spelling(tmp_path):
  raw = tmp_path / "1"
  raw.write_text("abc")
  name = str(raw).lstrip("/")
  sealed = tmp_path / "2026-10-18.tar.zst"
  sealed.write_bytes(b"sealed")
  _write_legacy_map(sealed, {"./" + name: 3})
  members = smm.sealed_members_lookup(str(sealed), request_rebuild=False)
  assert smm.raw_path_in_sealed_members(str(raw), members)
  assert smm.raw_path_in_sealed_members("/." + str(raw), members)


def test_write_sealed_member_map_normalizes_spellings(tmp_path):
  sealed = tmp_path / "2026-10-19.tar.zst"
  sealed.write_bytes(b"sealed")
  assert smm.write_sealed_member_map(
    str(sealed), {"./h/1": 2, "h/1": 8}, source="seal"
  )
  smm._CACHE.clear()
  assert smm.sealed_members_lookup(str(sealed), request_rebuild=False) == {
    "h/1": 8
  }


def _tar_with_members(tar_path, members):
  """Write ``(name, payload)`` members to ``tar_path`` in order."""
  import io
  import tarfile

  with tarfile.open(tar_path, "w") as tf:
    for name, payload in members:
      info = tarfile.TarInfo(name)
      info.size = len(payload)
      tf.addfile(info, io.BytesIO(payload))


def test_dedupe_merges_dot_slash_spellings_keeps_largest(tmp_path):
  import tarfile

  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    dedupe_tar_keep_largest_file_per_member,
    get_existing_archive_members,
  )

  tar_path = tmp_path / "2026-10-17.tar"
  _tar_with_members(tar_path, [("./p/q", b"old"), ("p/q", b"grown-copy")])
  assert dedupe_tar_keep_largest_file_per_member(str(tar_path), log_fn=None)
  assert get_existing_archive_members(str(tar_path)) == {"p/q": 10}
  with tarfile.open(tar_path, "r") as tf:
    assert [m.name for m in tf.getmembers() if m.isfile()] == ["p/q"]


def test_sealed_spool_extracts_dot_slash_stored_member(tmp_path):
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    atomic_seal_tar_to_zst,
    iter_sealed_daily_archive_member_paths,
  )

  tar_path = tmp_path / "2026-10-17.tar"
  zst_path = tmp_path / "2026-10-17.tar.zst"
  _tar_with_members(
    tar_path,
    [("./host.example/1", b"old\n"), ("./host.example/2", b"two\n")],
  )
  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=3,
    keep_uncompressed_tar=False,
    log_fn=None,
  )
  got = {}
  for name, path in iter_sealed_daily_archive_member_paths(str(zst_path)):
    assert path.startswith(str(tmp_path / ".sync_archive_ingest_spool"))
    with open(path, encoding="utf-8") as fh:
      got[name] = fh.read()
  assert got == {"host.example/1": "old\n", "host.example/2": "two\n"}


def test_union_rebuild_copies_dot_slash_stored_members(tmp_path, monkeypatch):
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  tar_path = tmp_path / "2026-10-17.tar"
  zst_path = tmp_path / "2026-10-17.tar.zst"
  _tar_with_members(
    tar_path,
    [("./h/1", b"old"), ("h/1", b"grown-copy"), ("./h/2", b"two")],
  )
  monkeypatch.setattr(
    ah, "invalidate_after_daily_tar_mutation", lambda *_a, **_k: None
  )
  union = ah.get_existing_archive_members(str(tar_path))
  assert union == {"h/1": 10, "h/2": 3}
  assert ah.rebuild_daily_tar_member_union_in_place(
    str(tar_path),
    str(zst_path),
    union,
    log_fn=lambda *a, **k: None,
    stall_warn_s=9999,
    stall_yield_s=99999,
  )
  assert ah.get_existing_archive_members(str(tar_path)) == union


# --- DE-37: members compare by ``<node>/<epoch>`` whatever the prefix ---


def test_member_key_is_node_and_epoch_for_any_prefix():
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _member_key_rows,
    _parse_tar_tvf_size_and_name,
    get_tar_member_name,
  )

  for spelling in (
    "/hpcperfstats/archive/c001.vista/1757912400",
    "./hpcperfstats/archive/c001.vista/1757912400",
    "/./hpcperfstats/archive/c001.vista/1757912400",
    "/mnt/old_root/c001.vista/1757912400",
    "c001.vista/1757912400",
  ):
    assert get_tar_member_name(spelling) == "c001.vista/1757912400"
  line = "-rw-r--r-- 0/0 9 2026-01-01 00:00 /mnt/old_root/c001.vista/17"
  parsed = _parse_tar_tvf_size_and_name(line)
  assert _member_key_rows("/d/x.tar", [parsed]) == [("c001.vista/17", 9)]


def test_raw_path_in_sealed_members_matches_absolute_prefix_spelling(tmp_path):
  raw = tmp_path / "c001.vista" / "17"
  raw.parent.mkdir()
  raw.write_text("abc")
  sealed = tmp_path / "2026-10-20.tar.zst"
  sealed.write_bytes(b"sealed")
  _write_legacy_map(sealed, {"/mnt/old_root/c001.vista/17": 3})
  members = smm.sealed_members_lookup(str(sealed), request_rebuild=False)
  assert members == {"c001.vista/17": 3}
  assert smm.raw_path_in_sealed_members(str(raw), members)


def test_extract_by_key_matches_whole_components_only(tmp_path):
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _extract_member_copies,
  )

  tar_path = tmp_path / "2026-10-21.tar"
  _tar_with_members(tar_path, [("r/xh/1", b"other")])
  out = tmp_path / "out"
  out.mkdir()
  _work, _tree, found = _extract_member_copies(
    str(tar_path), {"h/1": 5}, str(out)
  )
  assert found == {}
  assert not any(out.rglob("*1"))


def test_sealed_spool_extracts_largest_copy_across_prefixes(tmp_path):
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    atomic_seal_tar_to_zst,
    iter_sealed_daily_archive_member_paths,
  )

  tar_path = tmp_path / "2026-10-22.tar"
  zst_path = tmp_path / "2026-10-22.tar.zst"
  _tar_with_members(
    tar_path,
    [
      ("./hpcperfstats/archive/h/1", b"old\n"),
      ("/mnt/old_root/h/1", b"grown copy\n"),
      ("hpcperfstats/archive/xh/1", b"other\n"),
    ],
  )
  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=3,
    keep_uncompressed_tar=False,
    log_fn=None,
  )
  got = {}
  for name, path in iter_sealed_daily_archive_member_paths(str(zst_path)):
    with open(path, encoding="utf-8") as fh:
      got[name] = fh.read()
  assert got == {"h/1": "grown copy\n", "xh/1": "other\n"}


def test_member_key_collision_warns_once_per_archive(tmp_path, monkeypatch):
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  lines = []
  monkeypatch.setattr(ah, "log_print", lambda msg, **_k: lines.append(msg))
  tar_path = tmp_path / "2026-10-23.tar"
  _tar_with_members(
    tar_path,
    [
      ("./hpcperfstats/archive/h/1", b"a"),
      ("hpcperfstats/archive/h/1", b"bb"),
      ("mnt/old_root/h/1", b"ccc"),
    ],
  )
  for _ in range(2):
    assert ah._read_tar_file_member_sizes_unlocked(str(tar_path)) == {"h/1": 3}
  warns = [line for line in lines if "member key collision" in line]
  assert len(warns) == 1, lines
  assert "hpcperfstats/archive/h/1" in warns[0]
  assert "mnt/old_root/h/1" in warns[0]


def test_members_store_reload_rekeys_full_name_day_files(tmp_path):
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
  )
  from hpcperfstats.dbload.lib.sync_timedb_persistence import (
    save_persistence_document,
  )

  store = SyncTimedbArchiveMembersStore(str(tmp_path))
  path = store._day_path("2026-10-17")
  os.makedirs(os.path.dirname(path), exist_ok=True)
  save_persistence_document(
    path,
    "archive_members_day",
    {
      "schema_version": 1,
      "day_token": "2026-10-17",
      "identities": {
        "ident": {
          "members": {
            "./hpcperfstats/archive/h/1": 4,
            "hpcperfstats/archive/h/1": 9,
          },
          "complete": True,
        }
      },
    },
  )
  reloaded = SyncTimedbArchiveMembersStore(str(tmp_path))
  assert reloaded.lookup_complete_map("2026-10-17", "ident") == {"h/1": 9}


# DL-3 size >= coverage with the cached prefix proof (R2-3, R2-5).


def _prefix_day(tmp_path, archived=b"abcdef", raw=b"abc"):
  """An open tar holding ``h/1`` = ``archived`` and raw ``h/1`` = ``raw``."""
  import io
  import tarfile

  tar = tmp_path / "2026-03-01.tar"
  with tarfile.open(tar, "w") as tf:
    info = tarfile.TarInfo("hpcperfstats/archive/h/1")
    info.size = len(archived)
    tf.addfile(info, io.BytesIO(archived))
  host = tmp_path / "h"
  host.mkdir(exist_ok=True)
  raw_path = host / "1"
  raw_path.write_bytes(raw)
  return str(tar), str(raw_path)


def test_prefix_cache_hits_and_invalidates(tmp_path, dl3_prefix_drain):
  tar, raw = _prefix_day(tmp_path)
  assert smm.raw_member_coverage(raw, 6, tar) == smm.DL3_PREFIX_PENDING
  assert dl3_prefix_drain() == 1
  assert smm.raw_member_coverage(raw, 6, tar) == smm.COVERED
  # A hit reads nothing and queues nothing.
  assert smm.raw_member_coverage(raw, 6, tar) == smm.COVERED
  assert smm._REBUILD_QUEUE.empty()
  # The raw grew (new raw identity): a miss, queued again.
  with open(raw, "ab") as fh:
    fh.write(b"d")
  assert smm.raw_member_coverage(raw, 6, tar) == smm.DL3_PREFIX_PENDING
  dl3_prefix_drain()
  assert smm.raw_member_coverage(raw, 6, tar) == smm.COVERED
  # The archive changed (new archive identity): a miss.
  st = os.stat(tar)
  os.utime(tar, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
  assert smm.raw_member_coverage(raw, 6, tar) == smm.DL3_PREFIX_PENDING
  # Another member key is another entry.
  other = os.path.join(os.path.dirname(raw), "2")
  with open(other, "wb") as fh:
    fh.write(b"abc")
  assert smm.raw_member_coverage(other, 6, tar) == smm.DL3_PREFIX_PENDING


def test_prefix_cache_lru_bound(tmp_path, dl3_prefix_drain, monkeypatch):
  monkeypatch.setattr(smm, "_PREFIX_CACHE_MAX", 2)
  tar, _raw = _prefix_day(tmp_path)
  host = os.path.join(str(tmp_path), "h")
  raws = []
  for n in range(3):
    path = os.path.join(host, f"x{n}")
    with open(path, "wb") as fh:
      fh.write(b"a" * (n + 1))
    raws.append(path)
    smm.raw_member_coverage(path, 9, tar)
  dl3_prefix_drain()
  assert len(smm._PREFIX_CACHE) == 2


def test_prefix_check_never_reads_on_caller_path(
  tmp_path, dl3_prefix_drain, monkeypatch
):
  """A miss queues one request per archive and reads no archive bytes."""
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  tar, raw = _prefix_day(tmp_path)
  raw2 = os.path.join(os.path.dirname(raw), "2")
  with open(raw2, "wb") as fh:
    fh.write(b"zz")
  streams = []

  def no_read(path, wanted):
    streams.append((path, dict(wanted)))
    return {}

  monkeypatch.setattr(helpers, "stream_member_prefix_digests", no_read)
  real_open = open

  def guarded_open(path, *a, **k):
    assert os.path.normpath(str(path)) != os.path.normpath(tar), path
    return real_open(path, *a, **k)

  monkeypatch.setattr("builtins.open", guarded_open)
  assert smm.raw_member_coverage(raw, 6, tar) == smm.DL3_PREFIX_PENDING
  assert smm.raw_member_coverage(raw2, 6, tar) == smm.DL3_PREFIX_PENDING
  assert smm.raw_path_in_sealed_members(raw, {"h/1": 6}, tar) is False
  monkeypatch.setattr("builtins.open", real_open)
  assert streams == []
  assert smm._REBUILD_QUEUE.qsize() == 1, "one queued pass per archive"
  dl3_prefix_drain()
  assert len(streams) == 1, "the worker batches every request in one pass"
  assert streams[0][1] == {"h/1": {3}, "h/2": {2}}


def test_prefix_worker_runs_under_a_seal_slot(
  tmp_path, dl3_prefix_drain, monkeypatch
):
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  tar, raw = _prefix_day(tmp_path)
  monkeypatch.setattr(
    helpers.cfg, "get_archive_seal_parallel_workers", lambda: 1
  )
  held = []
  seen = []
  real = helpers.stream_member_prefix_digests

  def spy(path, wanted):
    seen.append(len(helpers._SEAL_SLOTS_HELD))
    return real(path, wanted)

  monkeypatch.setattr(helpers, "stream_member_prefix_digests", spy)
  assert helpers.try_claim_seal_slot(str(tmp_path / "2026-03-02.tar"))
  held.append(str(tmp_path / "2026-03-02.tar"))
  try:
    assert smm.raw_member_coverage(raw, 6, tar) == smm.DL3_PREFIX_PENDING
    dl3_prefix_drain()
    assert seen == [], "no free seal slot: the worker waits, nothing read"
    assert smm._REBUILD_QUEUE.qsize() == 1
  finally:
    for path in held:
      helpers.release_seal_slot(path)
  dl3_prefix_drain()
  assert seen == [1]
  assert not helpers._SEAL_SLOTS_HELD
  assert smm.raw_member_coverage(raw, 6, tar) == smm.COVERED


def test_prefix_read_failure_is_not_covered(
  tmp_path, dl3_prefix_drain, monkeypatch
):
  """An unreadable archive ends as not covered (raw kept), not pending."""
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  tar, raw = _prefix_day(tmp_path)

  def boom(path, wanted):
    raise RuntimeError("zstd exit 1")

  monkeypatch.setattr(helpers, "stream_member_prefix_digests", boom)
  smm.raw_member_coverage(raw, 6, tar)
  dl3_prefix_drain()
  assert smm.raw_member_coverage(raw, 6, tar) == smm.NOT_COVERED
  assert smm._REBUILD_QUEUE.empty()


def test_preserved_copy_suffix_format_is_pinned(tmp_path):
  """``<name>.vN`` with N >= 2, next free suffix; the regex is shared by the
  writer, the coverage lookup and the sealed-archive ingest skip."""
  rx = smm.PRESERVED_COPY_SUFFIX_RE
  assert rx.search("h/1000.v2") and rx.search("h/1000.v10")
  assert not rx.search("h/1000") and not rx.search("h/1000.v")
  assert not rx.search("h/1000.v1") and not rx.search("h/v2")
  raw = str(tmp_path / "h" / "1000")
  base = os.path.abspath(raw).lstrip("/")
  assert smm.preserved_copy_name(raw, {"h/1000": 9}) == base + ".v2"
  assert (
    smm.preserved_copy_name(raw, {"h/1000": 9, "h/1000.v2": 3}) == base + ".v3"
  )


def test_raw_covered_by_exact_size_preserved_copy(tmp_path, dl3_prefix_drain):
  raw = tmp_path / "h" / "1"
  raw.parent.mkdir()
  raw.write_bytes(b"abc")
  members = {"h/1": 9, "h/1.v2": 5, "h/1.v3": 3}
  assert smm.raw_path_in_sealed_members(str(raw), members, "/none.tar")
  assert smm._REBUILD_QUEUE.empty(), "an exact copy needs no prefix proof"
  assert not smm.raw_path_in_sealed_members(
    str(raw), {"h/1": 9, "h/1.v2": 5}, None
  )

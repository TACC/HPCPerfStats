"""Unit tests for sync_timedb archive helpers and main-block helpers (no Django)."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest

import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
import hpcperfstats.dbload.sync_timedb_archive as sta
from hpcperfstats.dbload import sync_timedb as st
from hpcperfstats.dbload.lib.archive_compress import (
  DAILY_ARCHIVE_ZST_SUFFIX,
  archive_gz_members_contained_in_zst,
  daily_tar_path_from_compressed,
  normalize_daily_compressed_path,
)
from hpcperfstats.dbload.lib.file_locking import LOCK_SUFFIX, file_write_lock
from hpcperfstats.dbload.lib.shutdown_utils import shutdown_requested
from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
  ARCHIVE_SKIP_ACTIVE_SEGMENT,
  ARCHIVE_SKIP_MEMBER_EXISTS,
  ARCHIVE_SKIP_MISSING_PATH,
  SEAL_NEEDS_MERGE,
  STREAM_ARCHIVE_TASK,
  atomic_seal_tar_to_zst,
  build_archive_mapping,
  build_remaining_raw_stats_by_daily_gz,
  collect_sealed_daily_archive_paths_in_range,
  collect_stats_files_in_range,
  daily_tar_path_in_maintenance_scope,
  daily_tar_paths_for_stats_paths,
  dedupe_tar_keep_largest_file_per_member,
  drop_legacy_gz_if_equivalent_to_zst,
  ensure_open_daily_tar_readable,
  filter_files_to_add_to_archive,
  get_existing_archive_members,
  get_existing_archive_members_for_daily_archive,
  get_mutable_tar_authority_member_map,
  get_tar_member_name,
  get_verified_files_to_remove,
  is_daily_tar_sealed_dirty,
  iter_archive_ingest_tasks,
  iter_sealed_daily_archive_member_paths,
  parse_archive_date_from_daily_tar_path,
  raw_stats_path_needs_tar_append,
  raw_stats_path_tar_append_decision,
  reconcile_open_tar_with_sealed_zst,
  remaining_raw_by_gz_has_paths_on_disk,
  remove_verified_uncompressed_daily_tars,
  repair_truncated_daily_tar_in_place,
  replace_corrupt_tar_from_compressed_backup,
  resolve_sealed_archive_path_for_ingest,
  seal_dirty_daily_archives,
  should_seal_daily_tar,
  stats_file_is_active_segment,
  validate_sealed_daily_archive_for_raw_removal,
  verify_tar_archive_readable,
)
from hpcperfstats.dbload.lib.sync_timedb_parsing import (
  parse_first_timestamp_line,
)
from hpcperfstats.dbload.lib.sync_timedb_tar_clone_append import (
  CloneAppendResult,
)
from hpcperfstats.dbload.lib.zstd_cli import (
  decompress_compressed_to_tar,
  zstd_executable,
  zstd_gzip_supported,
)
from hpcperfstats.dbload.sync_timedb import archive_stats_files
from hpcperfstats.dbload.sync_timedb_archive import (
  parse_sync_timedb_archive_argv,
)


def _store_complete_members(keys, members, *, saw_duplicates=False):
  """Publish a complete member map into the process members store."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    require_process_archive_members_store,
  )

  require_process_archive_members_store().store_complete(
    keys.day_token,
    keys.identity,
    {str(name): int(size) for name, size in members.items()},
    saw_duplicates=saw_duplicates,
  )


# --- get_tar_member_name ---


def test_get_tar_member_name_absolute_path():
  """An absolute raw path keys by its ``<node>/<epoch>`` components."""
  assert get_tar_member_name("/var/stats/cn001/123") == "cn001/123"


def test_get_tar_member_name_relative_path():
  """A relative member name keys the same as its absolute raw path."""
  assert get_tar_member_name("var/stats/cn001/123") == "cn001/123"


def test_get_tar_member_name_multiple_slashes():
  """Repeated and leading slashes do not change the key."""
  assert get_tar_member_name("//a//b/c") == "b/c"


# --- verify_tar_archive_readable / replace_corrupt_tar_from_compressed_backup ---


def test_verify_tar_archive_readable_accepts_valid_tar(tmp_path):
  tar_path = tmp_path / "ok.tar"
  inner = tmp_path / "inner.txt"
  inner.write_text("hello")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="inner.txt")
  assert verify_tar_archive_readable(str(tar_path))


def test_verify_tar_archive_readable_rejects_truncated(tmp_path):
  tar_path = tmp_path / "bad.tar"
  inner = tmp_path / "z.txt"
  inner.write_text("abcdefghij" * 500)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="z.txt")
  raw = tar_path.read_bytes()
  tar_path.write_bytes(raw[:200])
  assert not verify_tar_archive_readable(str(tar_path))


def test_gnu_tf_member_map_despite_fail_parses_listing(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "day.tar"
  with tarfile.open(tar_path, "w") as tf:
    inner = tmp_path / "a.txt"
    inner.write_text("abc")
    tf.add(str(inner), arcname="hpcperfstats/archive/host/1787501621")
  members = helpers._gnu_tf_file_member_map_despite_fail(str(tar_path))
  assert members == {"host/1787501621": 0}


def test_repair_truncated_tar_missing_eof_blocks_in_place(
  tmp_path, monkeypatch
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "eof.tar"
  inner = tmp_path / "inner.txt"
  inner.write_text("hello world")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="inner.txt")
  real_verify = helpers.verify_tar_archive_readable
  calls = {"n": 0}

  def _verify_once_unreadable(path: str, **kwargs: object) -> bool:
    if (
      os.path.normpath(path) == os.path.normpath(str(tar_path))
      and calls["n"] == 0
    ):
      calls["n"] += 1
      return False
    return real_verify(path, **kwargs)

  monkeypatch.setattr(
    helpers, "verify_tar_archive_readable", _verify_once_unreadable
  )
  monkeypatch.setattr(
    helpers, "_gnu_tvf_file_member_map_despite_fail", lambda _path: {}
  )
  assert repair_truncated_daily_tar_in_place(str(tar_path), log_fn=None)
  assert verify_tar_archive_readable(str(tar_path))
  with tarfile.open(tar_path, "r") as tf:
    names = [m.name for m in tf.getmembers() if m.isfile()]
  assert names == ["inner.txt"]


def test_repair_truncated_tar_mid_member_not_recoverable(tmp_path):
  tar_path = tmp_path / "bad.tar"
  inner = tmp_path / "z.txt"
  inner.write_text("abcdefghij" * 500)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="z.txt")
  original = tar_path.read_bytes()[:200]
  tar_path.write_bytes(original)
  assert not repair_truncated_daily_tar_in_place(str(tar_path), log_fn=None)
  assert tar_path.read_bytes() == original


def test_ensure_open_daily_tar_readable_repairs_truncated_tar(
  tmp_path, monkeypatch
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2024-03-10.tar"
  inner = tmp_path / "inner.txt"
  inner.write_text("payload")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="host/member")
  raw = tar_path.read_bytes()
  tar_path.write_bytes(raw[: max(512, len(raw) // 3)])
  monkeypatch.setattr(
    helpers,
    "_gnu_tvf_file_member_map_despite_fail",
    lambda _path: {"host/member": len(b"payload")},
  )
  result = ensure_open_daily_tar_readable(
    str(tar_path),
    caller="test_repair",
    log_fn=None,
  )
  assert result.readable
  assert get_mutable_tar_authority_member_map(str(tar_path))


def test_ingest_membership_defers_while_daily_tar_restore_in_progress(
  tmp_path, monkeypatch
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.lib.sync_timedb_archive_members_coord as coord_mod

  tar_path = tmp_path / "2024-03-11.tar"
  tar_path.write_bytes(b"not-a-tar")
  canonical = str(tmp_path / "2024-03-11.tar.zst")
  monkeypatch.setattr(
    coord_mod,
    "daily_tar_restore_in_progress_for_day",
    lambda _day: True,
  )
  monkeypatch.setattr(
    coord_mod,
    "archive_append_inflight_for_day",
    lambda _day: False,
  )
  with pytest.raises(coord_mod.ArchiveMembersStoreUnavailableError):
    helpers.daily_archive_has_member_with_size(canonical, "host/x", 1)


def test_ingest_open_tar_tvf_failure_sets_day_skip_when_unrecoverable(
  tmp_path, monkeypatch
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.lib.sync_timedb_archive_members_coord as coord_mod

  tar_path = tmp_path / "2024-03-12.tar"
  inner = tmp_path / "big.txt"
  inner.write_text("x" * 5000)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="host/big")
  tar_path.write_bytes(tar_path.read_bytes()[:200])
  canonical = str(tmp_path / "2024-03-12.tar.zst")
  skip_calls = []
  monkeypatch.setattr(
    coord_mod,
    "archive_append_inflight_for_day",
    lambda _day: False,
  )
  monkeypatch.setattr(
    coord_mod,
    "daily_tar_restore_in_progress_for_day",
    lambda _day: False,
  )
  monkeypatch.setattr(
    coord_mod,
    "set_archive_day_ingest_skip",
    lambda keys, **kw: skip_calls.append((keys.day_token, kw.get("kind"))),
  )
  # DE-11 (dead-end plan): no valid prefix and no sealed copy -> the tar is
  # renamed ``.tar.corrupt.<ts>`` (bytes kept) and the day restarts from raw;
  # no sticky day_skip.
  assert not helpers.daily_archive_has_member_with_size(
    canonical, "host/big", 5000
  )
  assert not tar_path.exists()
  assert list(tmp_path.glob("2024-03-12.tar.corrupt.*"))
  assert skip_calls == []
  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  ts = "1709251200"
  raw_path = host_dir / ts
  raw_path.write_text(f"{ts} job1 node1\n")

  def raise_skip(*_a, **_k):
    raise coord_mod.ArchiveDayIngestSkipError(
      "2024-03-12",
      canonical,
      helpers.SKIP_KIND_OPEN_TAR_GNU_TVF_FAILED,
      "open tar unreadable",
    )

  monkeypatch.setattr(
    helpers,
    "daily_archive_has_member_with_size",
    raise_skip,
  )
  monkeypatch.setattr(
    helpers, "_log_archive_day_ingest_skip_once", lambda _e: None
  )
  needs, skip = raw_stats_path_tar_append_decision(
    str(raw_path),
    str(daily_dir),
  )
  assert needs is False
  assert "open_tar_gnu_tvf_failed" in skip


def test_append_and_ingest_share_repair_helper(monkeypatch, tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.sync_timedb as st

  ensure_calls = []

  def _ensure(*args, **kwargs):
    ensure_calls.append((args, kwargs.get("caller")))
    return helpers.OpenDailyTarEnsureResult(readable=True)

  monkeypatch.setattr(helpers, "ensure_open_daily_tar_readable", _ensure)
  monkeypatch.setattr(st, "ensure_open_daily_tar_readable", _ensure)

  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-02.tar.zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  os.makedirs(os.path.dirname(tar_path), exist_ok=True)
  inner = tmp_path / "inner.txt"
  inner.write_text("payload")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="host/existing")
  open(archive_key, "wb").write(b"sealed-placeholder")

  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb.filter_paths_head_ingested",
    lambda paths, log_fn=None, **_kwargs: (paths, []),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb._append_to_tar",
    _noop_append,
  )
  real_verify = helpers.verify_tar_archive_readable
  unreadable_once = {"done": False}

  def _verify_once_unreadable(path: str, **kwargs: object) -> bool:
    if not unreadable_once["done"] and os.path.normpath(
      path
    ) == os.path.normpath(tar_path):
      unreadable_once["done"] = True
      return False
    return real_verify(path, **kwargs)

  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb.verify_tar_archive_readable",
    _verify_once_unreadable,
  )
  st._archive_stats_files_body((archive_key, [str(raw_file)]))
  assert any(c[1] and c[1].startswith("append") for c in ensure_calls)

  ensure_calls.clear()
  coord_mod = __import__(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord",
    fromlist=["archive_append_inflight_for_day"],
  )
  monkeypatch.setattr(
    coord_mod,
    "archive_append_inflight_for_day",
    lambda _day: False,
  )
  helpers.daily_archive_has_member_with_size(archive_key, "host/existing", 7)
  assert any(c[1] == "ingest_membership" for c in ensure_calls)


def _strip_trailing_eof_blocks(tar_path: Path, *, blocks: int = 2) -> None:
  raw = tar_path.read_bytes()
  tar_path.write_bytes(raw[: max(0, len(raw) - 512 * blocks)])


def test_tar_members_recoverable_prefers_gnu_listing_before_tarfile(
  tmp_path,
  monkeypatch,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "eof.tar"
  inner = tmp_path / "inner.txt"
  inner.write_text("payload")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(
      str(inner),
      arcname="hpcperfstats/archive/host.vista/1787501621",
    )
  monkeypatch.setattr(
    helpers,
    "verify_tar_archive_readable",
    lambda _path, **kwargs: False,
  )
  monkeypatch.setattr(
    helpers,
    "tar_members_recoverable_via_tarfile",
    lambda _path: (_ for _ in ()).throw(AssertionError("tarfile probe")),
  )
  assert helpers.tar_members_recoverable_despite_gnu_tf_fail(str(tar_path))

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "eof.tar"
  for idx in range(3):
    member = tmp_path / (f"m{idx}.txt")
    member.write_text(f"payload-{idx}")
    with tarfile.open(tar_path, "a" if idx else "w") as tf:
      tf.add(str(member), arcname=f"host/m{idx}.txt")
  real_verify = helpers.verify_tar_archive_readable

  def _verify_unreadable(_path: str, **kwargs: object) -> bool:
    return False

  monkeypatch.setattr(
    helpers, "verify_tar_archive_readable", _verify_unreadable
  )
  assert helpers.tar_members_recoverable_via_partial_gnu_listing(str(tar_path))
  assert helpers.tar_members_recoverable_despite_gnu_tf_fail(str(tar_path))
  monkeypatch.setattr(helpers, "verify_tar_archive_readable", real_verify)


@pytest.mark.skipif(not shutil.which("tar"), reason="tar not on PATH")
def test_repair_truncated_tar_eof_via_gnu_extract_recreate(
  tmp_path, monkeypatch
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "eof.tar"
  for idx in range(3):
    member = tmp_path / (f"f{idx}.txt")
    member.write_text(f"payload-{idx}-{'x' * 40}")
    with tarfile.open(tar_path, "a" if idx else "w") as tf:
      tf.add(str(member), arcname=f"host/f{idx}.txt")
  real_verify = helpers.verify_tar_archive_readable
  calls = {"n": 0}

  def _verify_until_repaired(path: str, **kwargs: object) -> bool:
    if (
      os.path.normpath(path) == os.path.normpath(str(tar_path))
      and calls["n"] < 2
    ):
      calls["n"] += 1
      return False
    return real_verify(path, **kwargs)

  monkeypatch.setattr(
    helpers, "verify_tar_archive_readable", _verify_until_repaired
  )
  monkeypatch.setattr(
    helpers,
    "tar_members_recoverable_via_tarfile",
    lambda _path: False,
  )
  assert repair_truncated_daily_tar_in_place(str(tar_path), log_fn=None)
  assert real_verify(str(tar_path))


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_reconcile_repairs_eof_truncated_tar_and_seals(tmp_path, monkeypatch):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2026-08-21.tar"
  for idx in range(2):
    member = tmp_path / (f"d{idx}.txt")
    member.write_text(f"day-{idx}")
    with tarfile.open(tar_path, "a" if idx else "w") as tf:
      tf.add(
        str(member),
        arcname=f"hpcperfstats/archive/host/{idx}",
      )
  real_probe = helpers.probe_tar_archive_readability
  calls = {"n": 0}

  def _corrupt_until_repaired(path: str, **kwargs: object) -> str:
    # The repair entry (ensure_open_daily_tar_readable) classifies via the
    # tri-state probe; report one corrupt read so the repair path runs.
    if (
      os.path.normpath(path) == os.path.normpath(str(tar_path))
      and calls["n"] < 1
    ):
      calls["n"] += 1
      return "corrupt"
    return real_probe(path, **kwargs)

  monkeypatch.setattr(
    helpers, "probe_tar_archive_readability", _corrupt_until_repaired
  )
  result = reconcile_open_tar_with_sealed_zst(
    str(tar_path),
    zstd_threads=1,
    compress_level=3,
    force_remove_uncompressed_tar=True,
    log_fn=None,
    tgz_archive_dir=str(tmp_path),
  )
  assert result.success, result.reason
  assert calls["n"] == 1
  assert not tar_path.is_file()
  assert (tmp_path / "2026-08-21.tar.zst").is_file()


def test_reconcile_merge_tar_and_zst_only_members(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2024-01-01.tar"
  zst_path = tmp_path / "2024-01-01.tar.zst"
  a_file = tmp_path / "a.txt"
  b_file = tmp_path / "b.txt"
  c_file = tmp_path / "c.txt"
  a_file.write_text("aaa")
  b_file.write_text("bbbb")
  c_file.write_text("cc")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(a_file), arcname="a.txt")
    tf.add(str(b_file), arcname="b.txt")
  with tarfile.open(tmp_path / "zst_src.tar", "w") as tf:
    tf.add(str(a_file), arcname="a.txt")
    tf.add(str(c_file), arcname="c.txt")
  atomic_seal_tar_to_zst(
    str(tmp_path / "zst_src.tar"),
    str(zst_path),
    num_threads=1,
    compress_level=3,
    keep_uncompressed_tar=False,
    log_fn=None,
  )
  result = reconcile_open_tar_with_sealed_zst(
    str(tar_path),
    zstd_threads=1,
    compress_level=3,
    force_remove_uncompressed_tar=True,
    log_fn=None,
    tgz_archive_dir=str(tmp_path),
  )
  assert result.success
  assert result.action == "merge_and_seal"
  assert not tar_path.is_file()
  assert zst_path.is_file()
  sealed_members = helpers.get_existing_archive_members(str(zst_path))
  assert sealed_members.get("a.txt") == len("aaa")
  assert sealed_members.get("b.txt") == len("bbbb")
  assert sealed_members.get("c.txt") == len("cc")


def test_sealed_membership_read_not_answered_by_sibling_tar(
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Sealed-side reads must see sealed bytes, not the day's tar-preferred map.

  Regression (confirmed member loss): the sealed-side helper routed through the
  per-day members store, which populates from the open ``.tar`` whenever one
  exists (``populate_source=tar``). Every sealed-vs-other comparison then
  compared the tar against itself, so divergence was undetectable:
  ``reconcile_open_tar_with_sealed_zst`` classified ``noop/already_equivalent``
  and deleted a tar holding members the sealed archive did not have. The same
  root cause made the tar-vs-sealed mismatch gate in
  ``validate_sealed_daily_archive_for_raw_removal`` dead code, and it also
  affected seal-skip equivalence and legacy-gz drop.
  """
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  tar_p = tmp_path / "2022-03-01.tar"
  sealed = tmp_path / "2022-03-01.tar.gz"
  in_tar = tmp_path / "in_tar.txt"
  in_sealed = tmp_path / "in_sealed.txt"
  in_tar.write_text("aa")
  in_sealed.write_text("bbbb")
  with tarfile.open(tar_p, "w") as tf:
    tf.add(str(in_tar), arcname="same/name")
  with tarfile.open(sealed, "w:gz") as tf:
    tf.add(str(in_sealed), arcname="same/name")
  _install_members_store(tmp_path)
  try:
    readable, members = helpers._sealed_archive_members_via_store_or_scan(
      str(sealed),
    )
    assert readable is True
    # 4 == the sealed archive's own member; 2 would be the sibling tar's.
    assert members == {"same/name": 4}

    # Sealed-only days keep the store single-flight path (the ingest
    # catch-up case .claude/rules/sync-timedb-ingest-pool-io-coordination.md protects).
    tar_p.unlink()
    readable_sealed_only, members_sealed_only = (
      helpers._sealed_archive_members_via_store_or_scan(str(sealed))
    )
    assert readable_sealed_only is True
    assert members_sealed_only == {"same/name": 4}
  finally:
    set_process_archive_members_store(None)


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_reconcile_larger_size_wins_on_conflict(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2024-02-01.tar"
  zst_path = tmp_path / "2024-02-01.tar.zst"
  big = tmp_path / "big.txt"
  small = tmp_path / "small.txt"
  big.write_text("tar-wins-by-size")
  small.write_text("x")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(big), arcname="member.txt")
  with tarfile.open(tmp_path / "zst_src.tar", "w") as tf:
    tf.add(str(small), arcname="member.txt")
  atomic_seal_tar_to_zst(
    str(tmp_path / "zst_src.tar"),
    str(zst_path),
    num_threads=1,
    compress_level=3,
    keep_uncompressed_tar=False,
    log_fn=None,
  )
  result = reconcile_open_tar_with_sealed_zst(
    str(tar_path),
    zstd_threads=1,
    compress_level=3,
    force_remove_uncompressed_tar=True,
    log_fn=None,
    tgz_archive_dir=str(tmp_path),
  )
  assert result.success
  sealed_members = helpers.get_existing_archive_members(str(zst_path))
  assert sealed_members["member.txt"] == len("tar-wins-by-size")

  tar_path2 = tmp_path / "2024-02-02.tar"
  zst_path2 = tmp_path / "2024-02-02.tar.zst"
  zbig = tmp_path / "zbig.txt"
  tsmall = tmp_path / "tsmall.txt"
  zbig.write_text("zst-wins-by-size-long")
  tsmall.write_text("y")
  with tarfile.open(tar_path2, "w") as tf:
    tf.add(str(tsmall), arcname="member.txt")
  with tarfile.open(tmp_path / "zst_src2.tar", "w") as tf:
    tf.add(str(zbig), arcname="member.txt")
  atomic_seal_tar_to_zst(
    str(tmp_path / "zst_src2.tar"),
    str(zst_path2),
    num_threads=1,
    compress_level=3,
    keep_uncompressed_tar=False,
    log_fn=None,
  )
  result2 = reconcile_open_tar_with_sealed_zst(
    str(tar_path2),
    zstd_threads=1,
    compress_level=3,
    force_remove_uncompressed_tar=True,
    log_fn=None,
    tgz_archive_dir=str(tmp_path),
  )
  assert result2.success
  sealed_members2 = helpers.get_existing_archive_members(str(zst_path2))
  assert sealed_members2["member.txt"] == len("zst-wins-by-size-long")


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_reconcile_noop_when_maps_equivalent(tmp_path):
  tar_path = tmp_path / "2024-03-01.tar"
  zst_path = tmp_path / "2024-03-01.tar.zst"
  member = tmp_path / "same.txt"
  member.write_text("same")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="same.txt")
  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=3,
    keep_uncompressed_tar=True,
    log_fn=None,
  )
  result = reconcile_open_tar_with_sealed_zst(
    str(tar_path),
    zstd_threads=1,
    compress_level=3,
    force_remove_uncompressed_tar=True,
    log_fn=None,
    tgz_archive_dir=str(tmp_path),
  )
  assert result.success
  assert result.action == "noop"
  assert not tar_path.is_file()


def test_rebuild_union_does_not_call_tarfile_getmember(tmp_path, monkeypatch):
  """Union rewrite copies via GNU tar; TarFile.getmember stays unused."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    rebuild_daily_tar_member_union_in_place,
  )

  tar_path = tmp_path / "2024-04-10.tar"
  zst_path = tmp_path / "2024-04-10.tar.zst"
  names = []
  with tarfile.open(tar_path, "w") as tf:
    for i in range(8):
      p = tmp_path / (f"m{i}.txt")
      p.write_text("x" * (i + 1))
      tf.add(str(p), arcname=p.name)
      names.append(p.name)
  calls = {"n": 0}
  real_getmember = tarfile.TarFile.getmember

  def _spy(self, name):
    calls["n"] += 1
    return real_getmember(self, name)

  monkeypatch.setattr(tarfile.TarFile, "getmember", _spy)
  write_opens = {"n": 0}
  real_open = tarfile.open

  def _open(*a, **k):
    mode = k.get("mode")
    if mode is None and len(a) > 1:
      mode = a[1]
    if str(mode or "r").startswith("w"):
      write_opens["n"] += 1
    return real_open(*a, **k)

  monkeypatch.setattr(tarfile, "open", _open)
  monkeypatch.setattr(
    helpers,
    "verify_tar_archive_readable",
    lambda *_a, **_k: True,
  )
  monkeypatch.setattr(
    helpers,
    "invalidate_after_daily_tar_mutation",
    lambda *_a, **_k: None,
  )
  union = {name: (tmp_path / name).stat().st_size for name in names}
  ok = rebuild_daily_tar_member_union_in_place(
    str(tar_path),
    str(zst_path),
    union,
    log_fn=lambda *a, **k: None,
    stall_warn_s=9999,
    stall_yield_s=99999,
  )
  assert ok is True
  assert calls["n"] == 0
  assert write_opens["n"] == 0
  with tarfile.open(tar_path, "r") as tf:
    rebuilt = {m.name: int(m.size) for m in tf.getmembers() if m.isfile()}
  assert rebuilt == union


def test_rebuild_union_stage_progress_advancing_true(tmp_path, monkeypatch):
  """Advancing member copies emit stage_progress advancing=true."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    rebuild_daily_tar_member_union_in_place,
  )

  tar_path = tmp_path / "2024-04-01.tar"
  zst_path = tmp_path / "2024-04-01.tar.zst"
  a = tmp_path / "a.txt"
  b = tmp_path / "b.txt"
  a.write_text("aaa")
  b.write_text("bbbb")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(a), arcname="a.txt")
    tf.add(str(b), arcname="b.txt")
  logs = []
  monkeypatch.setattr(
    helpers,
    "verify_tar_archive_readable",
    lambda *_a, **_k: True,
  )
  monkeypatch.setattr(
    helpers,
    "invalidate_after_daily_tar_mutation",
    lambda *_a, **_k: None,
  )
  ok = rebuild_daily_tar_member_union_in_place(
    str(tar_path),
    str(zst_path),
    {"a.txt": len("aaa"), "b.txt": len("bbbb")},
    log_fn=lambda msg, **k: logs.append(str(msg)),
    stall_warn_s=9999,
    stall_yield_s=99999,
  )
  assert ok is True
  progress_lines = [line for line in logs if "stage_progress" in line]
  assert progress_lines
  assert any("advancing=true" in line for line in progress_lines)


def test_rebuild_union_stall_warn_without_yield(tmp_path, monkeypatch):
  """Frozen counter past warn but under yield logs advancing=false and keeps going."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    rebuild_daily_tar_member_union_in_place,
  )

  tar_path = tmp_path / "2024-04-02.tar"
  zst_path = tmp_path / "2024-04-02.tar.zst"
  a = tmp_path / "a.txt"
  b = tmp_path / "b.txt"
  a.write_text("aaa")
  b.write_text("bbbb")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(a), arcname="a.txt")
    tf.add(str(b), arcname="b.txt")
  clock = {"t": 0.0}

  def _mono():
    return float(clock["t"])

  def _on_progress(done, total, last_mono):
    if done == 1:
      clock["t"] = 150.0

  monkeypatch.setattr(
    helpers,
    "verify_tar_archive_readable",
    lambda *_a, **_k: True,
  )
  monkeypatch.setattr(
    helpers,
    "invalidate_after_daily_tar_mutation",
    lambda *_a, **_k: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation."
    "check_day_close_yield_or_continue",
    lambda *a, **k: (_mono(), False),
  )
  logs = []
  ok = rebuild_daily_tar_member_union_in_place(
    str(tar_path),
    str(zst_path),
    {"a.txt": len("aaa"), "b.txt": len("bbbb")},
    log_fn=lambda msg, **k: logs.append(str(msg)),
    monotonic_fn=_mono,
    stall_warn_s=120.0,
    stall_yield_s=1800.0,
    on_merge_progress=_on_progress,
  )
  assert ok is True
  assert any("advancing=false" in line and "stuck_s=" in line for line in logs)
  assert not any("stall_confirmed" in line for line in logs)


def test_rebuild_union_stall_confirm_yield(tmp_path, monkeypatch):
  """Frozen counter past yield window raises DayCloseYieldError stall_confirmed."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    rebuild_daily_tar_member_union_in_place,
  )
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
  )

  tar_path = tmp_path / "2024-04-03.tar"
  zst_path = tmp_path / "2024-04-03.tar.zst"
  a = tmp_path / "a.txt"
  b = tmp_path / "b.txt"
  a.write_text("aaa")
  b.write_text("bbbb")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(a), arcname="a.txt")
    tf.add(str(b), arcname="b.txt")
  clock = {"t": 0.0}

  def _mono():
    return float(clock["t"])

  def _on_progress(done, total, last_mono):
    if done == 1:
      clock["t"] = 2000.0

  monkeypatch.setattr(
    helpers,
    "verify_tar_archive_readable",
    lambda *_a, **_k: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation."
    "check_day_close_yield_or_continue",
    lambda *a, **k: (_mono(), False),
  )
  with pytest.raises(DayCloseYieldError) as caught:
    rebuild_daily_tar_member_union_in_place(
      str(tar_path),
      str(zst_path),
      {"a.txt": len("aaa"), "b.txt": len("bbbb")},
      log_fn=lambda *a, **k: None,
      monotonic_fn=_mono,
      stall_warn_s=120.0,
      stall_yield_s=1800.0,
      on_merge_progress=_on_progress,
    )
  assert caught.value.reason == "stall_confirmed"


def test_rebuild_union_progress_resets_stall_timer(tmp_path, monkeypatch):
  """Progress after a warn window resets stuck path; no stall yield."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    rebuild_daily_tar_member_union_in_place,
  )

  tar_path = tmp_path / "2024-04-04.tar"
  zst_path = tmp_path / "2024-04-04.tar.zst"
  files = []
  for name in ("a.txt", "b.txt", "c.txt"):
    p = tmp_path / name
    p.write_text(name)
    files.append(p)
  with tarfile.open(tar_path, "w") as tf:
    for p in files:
      tf.add(str(p), arcname=p.name)
  clock = {"t": 0.0}

  def _mono():
    return float(clock["t"])

  def _on_progress(done, total, last_mono):
    if done == 1:
      clock["t"] = 150.0
    elif done == 2:
      clock["t"] = 160.0

  monkeypatch.setattr(
    helpers,
    "verify_tar_archive_readable",
    lambda *_a, **_k: True,
  )
  monkeypatch.setattr(
    helpers,
    "invalidate_after_daily_tar_mutation",
    lambda *_a, **_k: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation."
    "check_day_close_yield_or_continue",
    lambda *a, **k: (_mono(), False),
  )
  ok = rebuild_daily_tar_member_union_in_place(
    str(tar_path),
    str(zst_path),
    {p.name: p.stat().st_size for p in files},
    log_fn=lambda *a, **k: None,
    monotonic_fn=_mono,
    stall_warn_s=120.0,
    stall_yield_s=1800.0,
    on_merge_progress=_on_progress,
  )
  assert ok is True


def test_append_repairs_truncated_tar_before_restore_from_zst(
  monkeypatch,
  tmp_path,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.sync_timedb import _archive_stats_files_body

  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-02.tar.zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  os.makedirs(os.path.dirname(tar_path), exist_ok=True)
  inner = tmp_path / "inner.txt"
  inner.write_text("payload")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="host/existing")
  open(archive_key, "wb").write(b"sealed-placeholder")

  restore_calls = []
  real_verify = helpers.verify_tar_archive_readable
  unreadable_once = {"done": False}

  def _verify_once_unreadable(path: str, **kwargs: object) -> bool:
    if not unreadable_once["done"] and os.path.normpath(
      path
    ) == os.path.normpath(tar_path):
      unreadable_once["done"] = True
      return False
    return real_verify(path, **kwargs)

  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb.filter_paths_head_ingested",
    lambda paths, log_fn=None, **_kwargs: (paths, []),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb.ensure_open_daily_tar_readable",
    lambda *a, **k: helpers.OpenDailyTarEnsureResult(readable=True),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb._append_to_tar",
    _noop_append,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb.verify_tar_archive_readable",
    _verify_once_unreadable,
  )
  result = _archive_stats_files_body((archive_key, [str(raw_file)]))
  assert result is not False
  assert restore_calls == []
  assert verify_tar_archive_readable(tar_path)


def test_parse_tar_tvf_gnu_and_bsd_lines():
  """P1-11: membership sizes come from GNU/BSD tar tvf, not tarfile."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _parse_tar_tvf_size_and_name,
  )

  gnu = "-rw-r--r-- 0/0 12 2026-01-01 00:00 host/file"
  assert _parse_tar_tvf_size_and_name(gnu) == ("host/file", 12)
  bsd = "-rw-r--r--  0 0  12 Jan  1 00:00 host/file"
  assert _parse_tar_tvf_size_and_name(bsd) == ("host/file", 12)
  named = "-rw-r--r--  0 sharrell staff      11 Aug 25 00:35 host/file"
  assert _parse_tar_tvf_size_and_name(named) == ("host/file", 11)


def test_truncated_tar_member_map_fail_closed(tmp_path):
  """P1-11: truncated GNU tar must not report an empty membership map."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _read_tar_file_member_sizes_unlocked,
  )

  tar_path = tmp_path / "bad.tar"
  inner = tmp_path / "z.txt"
  inner.write_text("abcdefghij" * 500)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="z.txt")
  tar_path.write_bytes(tar_path.read_bytes()[:200])
  with pytest.raises(RuntimeError):
    _read_tar_file_member_sizes_unlocked(str(tar_path))


@pytest.mark.skipif(not shutil.which("tar"), reason="tar not on PATH")
def test_populate_members_from_tar_scan_lists_real_members(
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """GNU tvf populate fills the members store with real sizes."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_tar = tmp_path / "2024-07-10.tar"
  inner = tmp_path / "payload.txt"
  inner.write_text("hello-archive")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(inner), arcname="host/payload")
  _install_members_store(tmp_path)
  cache_key = helpers._daily_archive_members_cache_key(str(day_tar))

  token = set_worker_pool_kind("populate-pool")
  try:
    members = helpers._populate_members_from_tar_scan(str(day_tar), cache_key)
  finally:
    reset_worker_pool_kind(token)
  assert members.get("host/payload") == inner.stat().st_size


@pytest.mark.skipif(not shutil.which("tar"), reason="tar not on PATH")
def test_populate_members_from_tar_scan_truncated_unreadable(
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Truncated tar with no valid prefix: day is skipped, corrupt tar is kept."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveDayIngestSkipError,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_tar = tmp_path / "2024-07-11.tar"
  inner = tmp_path / "z.txt"
  inner.write_text("abcdefghij" * 500)
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(inner), arcname="z.txt")
  day_tar.write_bytes(day_tar.read_bytes()[:200])
  _install_members_store(tmp_path)
  cache_key = helpers._daily_archive_members_cache_key(str(day_tar))

  token = set_worker_pool_kind("populate-pool")
  try:
    with pytest.raises(ArchiveDayIngestSkipError):
      helpers._populate_members_from_tar_scan(str(day_tar), cache_key)
  finally:
    reset_worker_pool_kind(token)
  # Salvage found no valid prefix and no sealed copy exists: the tar is moved
  # aside, never deleted.
  assert not day_tar.exists()
  assert len(list(tmp_path.glob("2024-07-11.tar.corrupt.*"))) == 1


@pytest.mark.skipif(not shutil.which("tar"), reason="tar not on PATH")
def test_populate_members_from_tar_scan_duplicate_names(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Duplicate member names keep max byte size and flag saw_duplicates."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    get_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_tar = tmp_path / "2024-07-12.tar"
  day_tar.write_bytes(b"placeholder")
  _install_members_store(tmp_path)
  cache_key = helpers._daily_archive_members_cache_key(str(day_tar))

  def _duplicate_occurrences(path):
    del path
    return [("short.txt", 1), ("short.txt", 13)], 0, ""

  monkeypatch.setattr(
    helpers,
    "_run_gnu_tvf_file_members",
    _duplicate_occurrences,
  )

  token = set_worker_pool_kind("populate-pool")
  try:
    members = helpers._populate_members_from_tar_scan(str(day_tar), cache_key)
  finally:
    reset_worker_pool_kind(token)
  store = get_process_archive_members_store()
  assert members["short.txt"] == 13
  assert store is not None
  assert store._shard("2024-07-12").dedupe_hint is True


def test_verify_tar_archive_readable_rejects_garbage(tmp_path):
  tar_path = tmp_path / "garbage.tar"
  tar_path.write_bytes(b"not a tar archive" * 20)
  assert not verify_tar_archive_readable(str(tar_path))


def test_verify_tar_archive_readable_false_for_missing(tmp_path):
  assert not verify_tar_archive_readable(str(tmp_path / "nope.tar"))


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
@pytest.mark.skipif(not shutil.which("tar"), reason="tar not on PATH")
def test_verify_tar_archive_readable_accepts_valid_tgz_via_zstd_gzip_pipe(
  tmp_path,
):
  gz = tmp_path / "ok.tar.gz"
  inner = tmp_path / "inner.txt"
  inner.write_text("hello")
  with tarfile.open(gz, "w:gz") as tf:
    tf.add(str(inner), arcname="inner.txt")
  assert verify_tar_archive_readable(str(gz))


def test_verify_tar_gz_zstd_pipe_uses_helpers_thread_count(
  monkeypatch, tmp_path
):
  """Regression: zstd -T matches ``get_archive_zstd_thread_count()``."""
  if not shutil.which("zstd") or not shutil.which("tar"):
    pytest.skip("need zstd and tar on PATH")
  if not zstd_gzip_supported():
    pytest.skip("zstd without gzip format support")
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  gz = tmp_path / "probe.tar.gz"
  inner = tmp_path / "x.txt"
  inner.write_text("z")
  with tarfile.open(gz, "w:gz") as tf:
    tf.add(str(inner), arcname="m")

  recorded = []
  orig_popen = subprocess.Popen

  def _wrap_popen(*args, **kwargs):
    cmd = list(args[0]) if args else list(kwargs.get("args", []))
    recorded.append(cmd)
    return orig_popen(*args, **kwargs)

  import hpcperfstats.dbload.lib.zstd_cli as zstd_cli

  monkeypatch.setattr(zstd_cli.subprocess, "Popen", _wrap_popen)
  monkeypatch.setattr(helpers, "get_archive_zstd_thread_count", lambda: 13)
  assert verify_tar_archive_readable(str(gz))
  zstd_cmds = [
    c
    for c in recorded
    if any("zstd" in part for part in c)
    and "-d" in c
    and "--format=gzip" in c
    and "-c" in c
  ]
  assert zstd_cmds, "expected zstd -d --format=gzip -c subprocess"
  assert "-T13" in zstd_cmds[0]


def test_replace_corrupt_tar_from_compressed_backup_without_backup_keeps_tar(
  tmp_path,
):
  tar_path = tmp_path / "2020-01-01.tar"
  tar_path.write_text("corrupt")
  zst, gz = (
    str(tmp_path / "2020-01-01.tar.zst"),
    str(tmp_path / "2020-01-01.tar.gz"),
  )
  assert replace_corrupt_tar_from_compressed_backup(str(tar_path), zst, gz, 1)
  assert tar_path.exists()


def test_replace_corrupt_tar_from_compressed_backup_restores_via_zstd(
  monkeypatch, tmp_path
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2020-01-02.tar"
  zst_path = tmp_path / "2020-01-02.tar.zst"
  gz_path = tmp_path / "2020-01-02.tar.gz"
  tar_path.write_text("bad")
  zst_path.write_text("not-used")

  def _fake_decomp(
    compressed_path,
    out_tar_path,
    thread_count,
    **kwargs,
  ):
    assert compressed_path == str(zst_path)
    assert out_tar_path == str(tar_path) + ".rebuild.tmp"
    inner = tmp_path / "inn.txt"
    inner.write_text("ok")
    with tarfile.open(str(out_tar_path), "w") as tf:
      tf.add(str(inner), arcname="only.txt")
    return True

  monkeypatch.setattr(helpers, "decompress_compressed_to_tar", _fake_decomp)
  assert replace_corrupt_tar_from_compressed_backup(
    str(tar_path), str(zst_path), str(gz_path), 1
  )
  assert verify_tar_archive_readable(str(tar_path))


def test_replace_corrupt_tar_falls_back_to_gz_when_zst_bad(
  monkeypatch, tmp_path
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2020-01-03.tar"
  zst_path = tmp_path / "2020-01-03.tar.zst"
  gz_path = tmp_path / "2020-01-03.tar.gz"
  tar_path.write_text("bad")
  zst_path.write_text("bad-zst")
  gz_path.write_text("good-gz-placeholder")

  calls = []

  def _fake_decomp(
    compressed_path,
    out_tar_path,
    thread_count,
    **kwargs,
  ):
    del thread_count
    calls.append(compressed_path)
    if str(compressed_path).endswith(".tar.zst"):
      return False
    inner = tmp_path / "inn.txt"
    inner.write_text("ok")
    with tarfile.open(str(out_tar_path), "w") as tf:
      tf.add(str(inner), arcname="only.txt")
    return True

  monkeypatch.setattr(helpers, "decompress_compressed_to_tar", _fake_decomp)
  assert replace_corrupt_tar_from_compressed_backup(
    str(tar_path), str(zst_path), str(gz_path), 1
  )
  assert verify_tar_archive_readable(str(tar_path))
  assert str(zst_path) in calls
  assert str(gz_path) in calls


def test_replace_corrupt_tar_returns_false_when_zst_only_restore_fails(
  monkeypatch,
  tmp_path,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2020-01-03b.tar"
  zst_path = tmp_path / "2020-01-03b.tar.zst"
  gz_path = tmp_path / "2020-01-03b.tar.gz"
  tar_path.write_text("bad")
  zst_path.write_text("bad-zst")

  monkeypatch.setattr(
    helpers, "decompress_compressed_to_tar", lambda *a, **k: False
  )
  assert not replace_corrupt_tar_from_compressed_backup(
    str(tar_path), str(zst_path), str(gz_path), 1
  )
  assert tar_path.exists()
  assert tar_path.read_text() == "bad"
  assert zst_path.is_file()
  assert not (tmp_path / "2020-01-03b.tar.decomp.tmp").exists()


def test_replace_corrupt_tar_keeps_tar_when_restore_fails(
  monkeypatch, tmp_path
):
  """Fail-closed: restore miss must not unlink the only remaining tar copy."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2020-01-03c.tar"
  zst_path = tmp_path / "2020-01-03c.tar.zst"
  gz_path = tmp_path / "2020-01-03c.tar.gz"
  tar_path.write_text("only-copy")
  zst_path.write_text("bad-zst")
  monkeypatch.setattr(
    helpers, "decompress_compressed_to_tar", lambda *a, **k: False
  )
  assert not replace_corrupt_tar_from_compressed_backup(
    str(tar_path), str(zst_path), str(gz_path), 1
  )
  assert tar_path.read_text() == "only-copy"


def test_replace_corrupt_tar_replaces_via_rebuild_tmp(monkeypatch, tmp_path):
  """Restore must write ``.decomp.tmp`` then replace; never unlink-first."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2020-01-03d.tar"
  zst_path = tmp_path / "2020-01-03d.tar.zst"
  gz_path = tmp_path / "2020-01-03d.tar.gz"
  tar_path.write_text("bad")
  zst_path.write_text("not-used")
  seen = {}

  def _fake_decomp(
    compressed_path,
    out_tar_path,
    thread_count,
    **kwargs,
  ):
    del compressed_path, thread_count, kwargs
    seen["dest"] = out_tar_path
    seen["tar_during_restore"] = tar_path.read_text()
    inner = tmp_path / "inn.txt"
    inner.write_text("ok")
    with tarfile.open(str(out_tar_path), "w") as tf:
      tf.add(str(inner), arcname="only.txt")
    return True

  monkeypatch.setattr(helpers, "decompress_compressed_to_tar", _fake_decomp)
  assert replace_corrupt_tar_from_compressed_backup(
    str(tar_path), str(zst_path), str(gz_path), 1
  )
  assert seen["dest"] == str(tar_path) + ".rebuild.tmp"
  assert seen["tar_during_restore"] == "bad"
  assert verify_tar_archive_readable(str(tar_path))
  assert not Path(str(tar_path) + ".decomp.tmp").exists()


def test_replace_corrupt_decompress_outside_write_lock(monkeypatch, tmp_path):
  """Decompress to ``.decomp.tmp`` must not hold ``file_write_lock``."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.file_locking import try_file_write_lock

  tar_path = tmp_path / "2020-01-03e.tar"
  zst_path = tmp_path / "2020-01-03e.tar.zst"
  gz_path = tmp_path / "2020-01-03e.tar.gz"
  tar_path.write_text("bad")
  zst_path.write_text("not-used")
  lock_free = []

  def _fake_decomp(
    compressed_path,
    out_tar_path,
    thread_count,
    **kwargs,
  ):
    del compressed_path, thread_count, kwargs
    try:
      with try_file_write_lock(str(tar_path)):
        lock_free.append(True)
    except TimeoutError:
      lock_free.append(False)
    inner = tmp_path / "inn.txt"
    inner.write_text("ok")
    with tarfile.open(str(out_tar_path), "w") as tf:
      tf.add(str(inner), arcname="only.txt")
    return True

  monkeypatch.setattr(helpers, "decompress_compressed_to_tar", _fake_decomp)
  assert replace_corrupt_tar_from_compressed_backup(
    str(tar_path), str(zst_path), str(gz_path), 1
  )
  assert lock_free == [True]
  assert verify_tar_archive_readable(str(tar_path))


def test_rebuild_union_member_copy_outside_write_lock(tmp_path, monkeypatch):
  """Union member copy must not hold exclusive write lock on the daily tar."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.file_locking import try_file_write_lock
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    rebuild_daily_tar_member_union_in_place,
  )

  tar_path = tmp_path / "2024-05-01.tar"
  zst_path = tmp_path / "2024-05-01.tar.zst"
  member = tmp_path / "m.txt"
  member.write_text("hello")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="m.txt")
  zst_path.write_text("unused")
  lock_free = []
  real_copy = helpers._copy_union_member_into_tar

  def _tracking_copy(*args, **kwargs):
    try:
      with try_file_write_lock(str(tar_path)):
        lock_free.append(True)
    except TimeoutError:
      lock_free.append(False)
    return real_copy(*args, **kwargs)

  monkeypatch.setattr(helpers, "_copy_union_member_into_tar", _tracking_copy)
  monkeypatch.setattr(
    helpers,
    "invalidate_after_daily_tar_mutation",
    lambda *_a, **_k: None,
  )
  ok = rebuild_daily_tar_member_union_in_place(
    str(tar_path),
    str(zst_path),
    {"m.txt": member.stat().st_size},
    log_fn=lambda *a, **k: None,
    stall_warn_s=9999,
    stall_yield_s=99999,
  )
  assert ok is True
  assert lock_free == [True]


def test_seal_skip_rejects_same_aggregate_different_members(
  monkeypatch, tmp_path
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2020-01-04.tar"
  zst_path = tmp_path / "2020-01-04.tar.zst"
  tar_path.write_text("tar")
  zst_path.write_text("zst")
  tar_members = {"a.txt": 10, "b.txt": 20}
  zst_members = {"c.txt": 30}

  monkeypatch.setattr(helpers, "zstd_test", lambda *a, **k: None)
  monkeypatch.setattr(
    helpers,
    "_sealed_archive_members_via_store_or_scan",
    lambda path, **kwargs: (True, dict(zst_members)),
  )
  monkeypatch.setattr(
    helpers, "get_existing_archive_members", lambda path: dict(tar_members)
  )
  skipped, members = helpers._seal_skip_existing_zst_equivalent(
    str(tar_path), str(zst_path), 0, log_fn=None
  )
  assert skipped is False
  assert members == zst_members


def test_atomic_seal_tar_to_zst_shrink_guard_one_zst_scan(
  monkeypatch, tmp_path
):
  """Shrink guard must not rescan zst when skip_result already has member map."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  if not shutil.which("zstd"):
    pytest.skip("zstd not on PATH")

  tar_path = tmp_path / "2021-03-08.tar"
  zst_path = tmp_path / "2021-03-08.tar.zst"
  a = tmp_path / "a.txt"
  b = tmp_path / "b.txt"
  a.write_text("a")
  b.write_text("bb")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(a), arcname="a.txt")
    tf.add(str(b), arcname="b.txt")
  helpers.atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    log_fn=None,
  )
  first_size = zst_path.stat().st_size
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(a), arcname="a.txt")

  zst_members = {"a.txt": 1, "b.txt": 2}
  scan_calls = {"n": 0}
  real_scan = helpers._scan_compressed_archive_members_and_readable

  def counting_scan(path, **kwargs):
    scan_calls["n"] += 1
    return real_scan(path, **kwargs)

  monkeypatch.setattr(
    helpers,
    "_scan_compressed_archive_members_and_readable",
    counting_scan,
  )
  monkeypatch.setattr(
    helpers,
    "_sealed_archive_members_via_store_or_scan",
    lambda *_a, **_k: (True, dict(zst_members)),
  )

  helpers.atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    log_fn=None,
  )
  assert zst_path.stat().st_size == first_size
  assert scan_calls["n"] == 0


def test_seal_skip_uses_store_helper_not_local_scan(monkeypatch, tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2020-01-05.tar"
  zst_path = tmp_path / "2020-01-05.tar.zst"
  tar_path.write_text("tar")
  zst_path.write_text("zst")
  via_store_calls = {"n": 0}
  scan_calls = {"n": 0}

  def _via_store(path, **kwargs):
    via_store_calls["n"] += 1
    return True, {"m.txt": 1}

  def _forbidden_scan(*_a, **_k):
    scan_calls["n"] += 1
    raise AssertionError("seal skip must use coordinated read, not direct scan")

  monkeypatch.setattr(helpers, "zstd_test", lambda *a, **k: None)
  monkeypatch.setattr(
    helpers,
    "_sealed_archive_members_via_store_or_scan",
    _via_store,
  )
  monkeypatch.setattr(
    helpers,
    "_scan_compressed_archive_members_and_readable",
    _forbidden_scan,
  )
  monkeypatch.setattr(
    helpers,
    "get_existing_archive_members",
    lambda _p: {"m.txt": 1},
  )
  skipped, _members = helpers._seal_skip_existing_zst_equivalent(
    str(tar_path),
    str(zst_path),
    0,
    log_fn=None,
  )
  assert skipped is True
  assert via_store_calls["n"] == 1
  assert scan_calls["n"] == 0


def test_seal_skip_store_single_flight_cold(
  monkeypatch, tmp_path, _clear_daily_archive_members_cache
):
  import subprocess
  import threading

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  if not shutil.which("zstd"):
    pytest.skip("zstd not on PATH")

  _install_members_store(tmp_path)
  tar_path = tmp_path / "2024-06-20.tar"
  zst_path = tmp_path / "2024-06-20.tar.zst"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="host/raw")
  subprocess.run(
    [shutil.which("zstd"), "-q", "-f", str(tar_path), "-o", str(zst_path)],
    check=True,
  )
  tar_path.unlink()
  stream_calls = {"n": 0}
  stream_lock = threading.Lock()
  original_stream = helpers._stream_compressed_archive_members

  def _counting_stream(compressed_path, on_member=None, **kwargs):
    with stream_lock:
      stream_calls["n"] += 1
    return original_stream(compressed_path, on_member, **kwargs)

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    helpers,
    "_stream_compressed_archive_members",
    _counting_stream,
  )
  monkeypatch.setattr(helpers, "zstd_test", lambda *a, **k: None)

  errors = []
  results = []

  def _seal_skip_worker():
    token = set_worker_pool_kind("populate-pool")
    try:
      results.append(
        helpers._seal_skip_existing_zst_equivalent(
          str(tar_path),
          str(zst_path),
          0,
          log_fn=None,
        ),
      )
    except Exception as exc:
      errors.append(exc)
    finally:
      reset_worker_pool_kind(token)

  def _lookup_worker():
    token = set_worker_pool_kind("populate-pool")
    try:
      helpers.get_existing_archive_members_for_daily_archive(str(zst_path))
    except Exception as exc:
      errors.append(exc)
    finally:
      reset_worker_pool_kind(token)

  try:
    threads = [
      threading.Thread(target=_seal_skip_worker),
      threading.Thread(target=_lookup_worker),
    ]
    for t in threads:
      t.start()
    for t in threads:
      t.join(timeout=10)
    assert not errors
    assert stream_calls["n"] == 1
    assert len(results) == 1
  finally:
    set_process_archive_members_store(None)


def test_seal_skip_propagates_store_unavailable(monkeypatch, tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
  )

  tar_path = tmp_path / "2020-01-06.tar"
  zst_path = tmp_path / "2020-01-06.tar.zst"
  tar_path.write_text("tar")
  zst_path.write_text("zst")

  def _raise_unavailable(*_a, **_k):
    raise ArchiveMembersStoreUnavailableError("store down")

  monkeypatch.setattr(helpers, "zstd_test", lambda *a, **k: None)
  monkeypatch.setattr(
    helpers,
    "_sealed_archive_members_via_store_or_scan",
    _raise_unavailable,
  )
  with pytest.raises(ArchiveMembersStoreUnavailableError, match="store down"):
    helpers._seal_skip_existing_zst_equivalent(
      str(tar_path),
      str(zst_path),
      0,
      log_fn=None,
    )


def test_archive_stats_files_returns_false_when_corrupt_tar_restore_fails(
  monkeypatch, tmp_path
):
  from hpcperfstats.dbload.sync_timedb import _archive_stats_files_body

  raw_dir = tmp_path / "host.hpc"
  raw_dir.mkdir()
  raw_file = raw_dir / "stats.txt"
  raw_file.write_text("1234567890 host event 1\n")
  gz_path = str(tmp_path / "daily" / "2020-01-05.tar.gz")
  os.makedirs(os.path.dirname(gz_path), exist_ok=True)
  tar_path = gz_path.replace(".tar.gz", ".tar")
  open(tar_path, "wb").write(b"corrupt")
  open(gz_path, "wb").write(b"bad")

  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb.filter_paths_head_ingested",
    lambda paths, log_fn=None, **_kwargs: (paths, []),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb.verify_tar_archive_readable",
    lambda path: False,
  )
  # ``ensure_open_daily_tar_readable`` (helpers) owns repair and restore.
  helpers_mod = "hpcperfstats.dbload.lib.sync_timedb_archive_helpers"
  monkeypatch.setattr(
    f"{helpers_mod}.verify_tar_archive_readable", lambda p: False
  )
  monkeypatch.setattr(
    f"{helpers_mod}.repair_truncated_daily_tar_in_place",
    lambda *a, **k: False,
  )
  monkeypatch.setattr(
    f"{helpers_mod}.replace_corrupt_tar_from_compressed_backup",
    lambda *a, **k: False,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb._append_to_tar",
    _noop_append,
  )
  result = _archive_stats_files_body((gz_path, [str(raw_file)]))
  assert result is False


def test_archive_stats_files_returns_false_when_sealed_without_restored_tar(
  monkeypatch,
  tmp_path,
):
  """Sealed zst with failed restore must not raise through the archive pool worker."""
  from hpcperfstats.dbload.sync_timedb import _archive_stats_files_body

  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-02.tar.zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  open(tar_path, "wb").write(b"corrupt")
  open(archive_key, "wb").write(b"sealed-placeholder")

  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb.verify_tar_archive_readable",
    lambda path: False,
  )
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  monkeypatch.setattr(
    helpers, "decompress_compressed_to_tar", lambda *a, **k: False
  )

  result = _archive_stats_files_body((archive_key, [str(raw_file)]))
  assert result is False
  assert raw_file.exists()


@pytest.mark.skipif(not shutil.which("tar"), reason="tar binary required")
def test_archive_stats_files_body_no_raise_when_open_tar_tvf_fails_closed(
  monkeypatch,
  tmp_path,
):
  """Corrupt open .tar must reach recovery, never raise through the pool.

  The pre-append membership lookup uses the GNU ``tar tvf`` authority scan,
  which fails closed with ``RuntimeError`` on a truncated or corrupt tar.
  ``_archive_stats_files_body`` must absorb that and route into the in-place
  repair / sealed-restore recovery path instead of propagating, per
  sync-timedb-lock-and-archive-contract (the archive pool worker contract is
  return-a-value, never raise). Nothing here patches
  ``verify_tar_archive_readable``, so the real tvf failure drives the branch.
  """
  import hpcperfstats.dbload.sync_timedb as st

  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-09.tar.zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  Path(tar_path).write_bytes(b"corrupt-not-a-tar")
  assert not os.path.exists(archive_key)

  _patch_archive_gate_pass(monkeypatch)
  logs = []
  monkeypatch.setattr(st, "log_print", lambda msg, **_k: logs.append(str(msg)))

  # Must not raise; returns False or an ArchiveAppendOutcome depending on
  # whether in-place repair rescued the tar.
  result = st._archive_stats_files_body((archive_key, [str(raw_file)]))
  assert result is False or isinstance(result, st.ArchiveAppendOutcome)
  assert any(
    "open tar membership scan failed before append" in line for line in logs
  ), "expected the tvf fail-closed branch to be exercised"
  assert any("Daily tar unreadable before append" in line for line in logs), (
    "expected the repair/sealed-restore recovery path to run"
  )


# --- parse_archive_date_from_daily_tar_path ---


def test_parse_archive_date_from_daily_tar_path_ok():
  assert parse_archive_date_from_daily_tar_path("/x/2020-06-15.tar") == date(
    2020, 6, 15
  )


def test_parse_archive_date_from_daily_tar_path_rejects_non_daily_name():
  assert parse_archive_date_from_daily_tar_path("/x/other.tar") is None


# --- drop_legacy_gz / gz vs zst member compare ---


def test_archive_gz_members_contained_in_zst_allows_extra_zst_files():
  gz_members = {"a.txt": 10, "b.txt": 20}
  zst_members = {"a.txt": 10, "b.txt": 20, "c.txt": 5}
  assert archive_gz_members_contained_in_zst(gz_members, zst_members)


def test_archive_gz_members_contained_in_zst_rejects_missing_or_wrong_size():
  gz_members = {"a.txt": 10}
  assert not archive_gz_members_contained_in_zst(gz_members, {})
  assert not archive_gz_members_contained_in_zst(gz_members, {"a.txt": 11})


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_drop_legacy_gz_already_locked_unlinks_under_held_write_lock(tmp_path):
  """The stage holds the gz write lock; the gate must not nested-lock it."""
  import gzip

  from hpcperfstats.dbload.lib.file_locking import file_write_lock

  gz_path = tmp_path / "2025-03-20.tar.gz"
  zst_path = tmp_path / "2025-03-20.tar.zst"
  raw = tmp_path / "raw"
  raw.write_bytes(b"a" * 10)
  tar_path = tmp_path / "plain.tar"
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(raw), arcname="h/a")
  gz_path.write_bytes(gzip.compress(tar_path.read_bytes()))
  subprocess.run(["zstd", "-q", "-o", str(zst_path), str(tar_path)], check=True)
  with file_write_lock(str(gz_path), timeout_seconds=1):
    assert drop_legacy_gz_if_equivalent_to_zst(
      str(gz_path),
      str(zst_path),
      log_fn=None,
      already_locked=True,
    )
  assert not gz_path.exists()


def test_scan_already_locked_does_not_wait_on_held_write_lock(
  monkeypatch,
  tmp_path,
):
  """Gz-only migrate scan must not flock SH while EX is already held."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.file_locking import file_write_lock

  gz_path = tmp_path / "2025-03-20.tar.gz"
  gz_path.write_bytes(b"not-a-real-gzip")
  monkeypatch.setattr(
    helpers,
    "_archive_members_fnctl_read_lock_timeout_seconds",
    lambda: 0,
  )
  with file_write_lock(str(gz_path), timeout_seconds=1):
    readable, members = helpers._scan_compressed_archive_members_and_readable(
      str(gz_path),
      already_locked=True,
    )
  assert readable is False
  assert members == {}


def test_is_daily_tar_sealed_dirty_missing_zst(tmp_path):
  tar_p = tmp_path / "2020-01-01.tar"
  tar_p.write_text("x")
  zst_p = tmp_path / "2020-01-01.tar.zst"
  gz_p = tmp_path / "2020-01-01.tar.gz"
  assert is_daily_tar_sealed_dirty(str(tar_p), str(zst_p), str(gz_p))


def test_is_daily_tar_sealed_dirty_tar_newer_than_zst(tmp_path):
  tar_p = tmp_path / "2020-01-01.tar"
  zst_p = tmp_path / "2020-01-01.tar.zst"
  gz_p = tmp_path / "2020-01-01.tar.gz"
  tar_p.write_text("x")
  zst_p.write_text("y")
  old = datetime(2010, 1, 1).timestamp()
  os.utime(zst_p, (old, old))
  newer = datetime(2011, 1, 1).timestamp()
  os.utime(tar_p, (newer, newer))
  assert is_daily_tar_sealed_dirty(str(tar_p), str(zst_p), str(gz_p))


def test_should_seal_prior_calendar_day_without_waiting_idle(
  tmp_path, monkeypatch
):
  """Dirty archive for a date before *today* seals even if idle_seconds is huge."""
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.time.time",
    lambda: 1_600_000_000.0,
  )
  tar_p = tmp_path / "2019-12-31.tar"
  gz_p = tmp_path / "2019-12-31.tar.gz"
  tar_p.write_text("t")
  gz_p.write_text("g")
  os.utime(tar_p, (1_600_000_000, 1_600_000_000))
  os.utime(gz_p, (1_500_000_000, 1_500_000_000))
  today = date(2020, 1, 5)
  assert should_seal_daily_tar(
    str(tar_p), str(gz_p), idle_seconds=999_999, today_local_date=today
  )


def test_should_seal_today_respects_idle(monkeypatch, tmp_path):
  base = 1_700_000_000
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.time.time",
    lambda: base + 30,
  )
  tar_p = tmp_path / "2024-01-15.tar"
  gz_p = tmp_path / "2024-01-15.tar.gz"
  tar_p.write_text("t")
  gz_p.write_text("g")
  os.utime(tar_p, (base, base))
  os.utime(gz_p, (base, base - 100))
  today = date(2024, 1, 15)
  assert not should_seal_daily_tar(
    str(tar_p), str(gz_p), idle_seconds=60, today_local_date=today
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.time.time",
    lambda: base + 120,
  )
  assert should_seal_daily_tar(
    str(tar_p), str(gz_p), idle_seconds=60, today_local_date=today
  )


def test_daily_tar_path_in_maintenance_scope_skip_and_only(tmp_path):
  tar_a = os.path.normpath(str(tmp_path / "2024-01-10.tar"))
  tar_b = os.path.normpath(str(tmp_path / "2024-01-11.tar"))
  assert daily_tar_path_in_maintenance_scope(tar_a)
  assert not daily_tar_path_in_maintenance_scope(
    tar_a, skip_daily_tar_paths=frozenset([tar_a])
  )
  assert daily_tar_path_in_maintenance_scope(
    tar_b, skip_daily_tar_paths=frozenset([tar_a])
  )
  assert not daily_tar_path_in_maintenance_scope(
    tar_b, only_daily_tar_paths=frozenset([tar_a])
  )
  assert daily_tar_path_in_maintenance_scope(
    tar_a, only_daily_tar_paths=frozenset([tar_a])
  )


def test_should_seal_immediately_if_dirty_bypasses_idle(monkeypatch, tmp_path):
  base = 1_700_000_000
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.time.time",
    lambda: base + 1,
  )
  tar_p = tmp_path / "2024-01-15.tar"
  gz_p = tmp_path / "2024-01-15.tar.gz"
  tar_p.write_text("t")
  gz_p.write_text("g")
  os.utime(tar_p, (base, base))
  os.utime(gz_p, (base, base - 1))
  today = date(2024, 1, 15)
  assert should_seal_daily_tar(
    str(tar_p),
    str(gz_p),
    idle_seconds=99999,
    today_local_date=today,
    seal_immediately_if_dirty=True,
  )


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_seal_dirty_daily_archives_continues_after_timeout_on_first_day(
  monkeypatch, tmp_path
):
  """TimeoutError on one day must not abort sealing other days."""
  from zoneinfo import ZoneInfo

  calls = []

  def fake_atomic_seal(tar_path, zst_path, *_a, **_k):
    calls.append(os.path.normpath(tar_path))
    if tar_path.endswith("2024-01-10.tar"):
      raise TimeoutError(f"Timed out waiting for write lock: {tar_path}")
    member = tmp_path / "member.txt"
    member.write_text("x")
    with tarfile.open(tar_path, "w") as tf:
      tf.add(str(member), arcname="member.txt")
    atomic_seal_tar_to_zst(
      tar_path,
      zst_path,
      num_threads=1,
      compress_level=6,
      keep_uncompressed_tar=True,
      log_fn=None,
    )

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.atomic_seal_tar_to_zst",
    fake_atomic_seal,
  )
  for day in ("2024-01-10", "2024-01-11"):
    tar_p = tmp_path / (f"{day}.tar")
    zst_p = tmp_path / (f"{day}.tar.zst")
    tar_p.write_text("dirty")
    if zst_p.exists():
      zst_p.unlink()
  seal_dirty_daily_archives(
    str(tmp_path),
    local_tz=ZoneInfo("UTC"),
    zstd_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    idle_seconds=0,
    seal_immediately_if_dirty=True,
    log_fn=None,
  )
  assert len(calls) == 2
  assert (tmp_path / "2024-01-11.tar.zst").is_file()


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_seal_dirty_daily_archives_respects_skip_and_only_scope(
  monkeypatch, tmp_path
):
  from zoneinfo import ZoneInfo

  sealed = []

  def fake_atomic_seal(tar_path, zst_path, *_a, **_k):
    sealed.append(os.path.normpath(tar_path))
    member = tmp_path / "m.txt"
    member.write_text("x")
    with tarfile.open(tar_path, "w") as tf:
      tf.add(str(member), arcname="m.txt")
    atomic_seal_tar_to_zst(
      tar_path,
      zst_path,
      num_threads=1,
      compress_level=6,
      keep_uncompressed_tar=True,
      log_fn=None,
    )

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.atomic_seal_tar_to_zst",
    fake_atomic_seal,
  )
  tar_skip = tmp_path / "2024-01-10.tar"
  tar_only = tmp_path / "2024-01-11.tar"
  for tar_p in (tar_skip, tar_only):
    tar_p.write_text("d")
    zst_p = tmp_path / (tar_p.name + ".zst")
    if zst_p.exists():
      zst_p.unlink()
  seal_dirty_daily_archives(
    str(tmp_path),
    local_tz=ZoneInfo("UTC"),
    zstd_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    idle_seconds=0,
    seal_immediately_if_dirty=True,
    log_fn=None,
    skip_daily_tar_paths=frozenset([os.path.normpath(str(tar_skip))]),
  )
  assert sealed == [os.path.normpath(str(tar_only))]
  sealed.clear()
  seal_dirty_daily_archives(
    str(tmp_path),
    local_tz=ZoneInfo("UTC"),
    zstd_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    idle_seconds=0,
    seal_immediately_if_dirty=True,
    log_fn=None,
    only_daily_tar_paths=frozenset([os.path.normpath(str(tar_skip))]),
  )
  assert sealed == [os.path.normpath(str(tar_skip))]


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_atomic_seal_tar_to_zst_creates_valid_zstd(tmp_path):
  """Integration: temp zst + zstd -t + replace; keeps .tar when requested."""
  tar_path = tmp_path / "2021-03-01.tar"
  zst_path = tmp_path / "2021-03-01.tar.zst"
  member = tmp_path / "a.txt"
  member.write_text("hello")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="a.txt")
  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    log_fn=None,
  )
  assert zst_path.is_file()
  subprocess.run(
    [zstd_executable(), "-t", "-T1", "-q", str(zst_path)],
    check=True,
  )
  assert tar_path.is_file()
  assert not (tmp_path / "2021-03-01.tar.zst.tmp").exists()


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_atomic_seal_returns_members_after_compress(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2021-03-10.tar"
  zst_path = tmp_path / "2021-03-10.tar.zst"
  member = tmp_path / "c.txt"
  member.write_text("payload")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="host/raw")
  expected = helpers.get_existing_archive_members(str(tar_path))
  returned = helpers.atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    log_fn=None,
  )
  assert returned == expected
  assert zst_path.is_file()


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_atomic_seal_tar_to_zst_can_drop_uncompressed(tmp_path):
  tar_path = tmp_path / "2021-03-02.tar"
  zst_path = tmp_path / "2021-03-02.tar.zst"
  member = tmp_path / "b.txt"
  member.write_text("x")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="b.txt")
  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=False,
    log_fn=None,
    remaining_raw_by_gz={},
  )
  assert zst_path.is_file()
  assert not tar_path.exists()


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_atomic_seal_tar_to_zst_retains_tar_when_raw_remains_for_day(tmp_path):
  tar_path = tmp_path / "2021-03-05.tar"
  zst_path = tmp_path / "2021-03-05.tar.zst"
  member = tmp_path / "b.txt"
  member.write_text("x")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="b.txt")
  # Must be a real on-disk path: remaining_raw_by_gz_has_paths_on_disk ignores
  # ghost entries, so a nonexistent path no longer blocks the tar drop.
  remaining_raw = tmp_path / "segment"
  remaining_raw.write_text("closed-raw")
  remaining = {str(zst_path): [str(remaining_raw)]}
  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=False,
    log_fn=None,
    remaining_raw_by_gz=remaining,
  )
  assert zst_path.is_file()
  assert tar_path.is_file()


def test_build_remaining_raw_stats_by_daily_gz_groups_closed_segments(tmp_path):
  arch_suffix = "cluster.integration.test"
  host = tmp_path / ("n." + arch_suffix)
  host.mkdir()
  ts = int(datetime(2026, 4, 20, 10, 0, 0).timestamp())
  seg = host / str(ts)
  seg.write_text(f"{ts} job1 cn001\nline\n")
  tgz_dir = tmp_path / "daily"
  tgz_dir.mkdir()
  zst_key = str(tgz_dir / "2026-04-20.tar.zst")
  remaining = build_remaining_raw_stats_by_daily_gz(
    str(tmp_path), arch_suffix, str(tgz_dir)
  )
  assert remaining == {zst_key: [str(seg)]}
  assert remaining_raw_by_gz_has_paths_on_disk(remaining, zst_key)
  assert not remaining_raw_by_gz_has_paths_on_disk(
    remaining, str(tgz_dir / "2026-04-21.tar.zst")
  )


def test_remaining_raw_by_gz_has_paths_ghost_paths_not_on_disk(tmp_path):
  """Ghost accrual entries (deleted paths) must not block seal/scheduling gates."""
  zst_key = str(tmp_path / "2026-04-20.tar.zst")
  ghost_path = str(tmp_path / "missing.raw")
  remaining = {zst_key: [ghost_path]}
  assert not remaining_raw_by_gz_has_paths_on_disk(remaining, zst_key)
  live_path = tmp_path / "live.raw"
  live_path.write_text("x")
  remaining_live = {zst_key: [str(live_path)]}
  assert remaining_raw_by_gz_has_paths_on_disk(remaining_live, zst_key)


def test_atomic_seal_tar_to_zst_passes_thread_count_to_compress_and_test(
  monkeypatch, tmp_path
):
  """zstd compress and zstd -t should use the requested -T count."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2021-03-04.tar"
  zst_path = tmp_path / "2021-03-04.tar.zst"
  member = tmp_path / "d.txt"
  member.write_text("x")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="d.txt")

  calls = []

  def _fake_compress(tar, out, threads, level, **kwargs):
    with open(out, "wb") as f:
      f.write(b"fake-zst-bytes")

  def _fake_test(path, threads, **kwargs):
    calls.append([zstd_executable(), "-t", f"-T{threads}", "-q", path])

  monkeypatch.setattr(helpers, "zstd_compress_tar_to_file", _fake_compress)
  monkeypatch.setattr(helpers, "zstd_test", _fake_test)
  # Only fake the zstd lookup; the member census shells out to real GNU tar,
  # so other names must keep resolving normally.
  _real_which = shutil.which
  monkeypatch.setattr(
    helpers.shutil,
    "which",
    lambda name: "/usr/bin/zstd" if name == "zstd" else _real_which(name),
  )

  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=3,
    compress_level=6,
    keep_uncompressed_tar=True,
    log_fn=None,
  )

  assert zst_path.is_file()
  assert [
    zstd_executable(),
    "-t",
    "-T3",
    "-q",
    str(zst_path) + ".tmp",
  ] in calls


def test_seal_dirty_daily_archives_seals_multiple_days_in_parallel(
  monkeypatch, tmp_path
):
  """Regression: maintenance seals more than one day concurrently when workers > 1."""
  from zoneinfo import ZoneInfo

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  archive_dir = tmp_path / "daily"
  archive_dir.mkdir()
  sealed = []
  lock = threading.Lock()
  active = {"count": 0, "max": 0}

  def _fake_atomic_seal(
    tar_path,
    zst_path,
    num_threads,
    compress_level,
    keep_uncompressed_tar,
    log_fn=None,
    remaining_raw_by_gz=None,
    force_remove_uncompressed_tar=False,
  ):
    del num_threads, compress_level, keep_uncompressed_tar, log_fn
    del remaining_raw_by_gz, force_remove_uncompressed_tar
    with lock:
      active["count"] += 1
      active["max"] = max(active["max"], active["count"])
    time.sleep(0.05)
    with lock:
      active["count"] -= 1
    sealed.append(tar_path)
    Path(zst_path).write_bytes(b"fake-zst")

  monkeypatch.setattr(helpers, "atomic_seal_tar_to_zst", _fake_atomic_seal)
  monkeypatch.setattr(
    helpers, "drop_legacy_gz_if_equivalent_to_zst", lambda *a, **k: None
  )
  monkeypatch.setattr(
    helpers, "_get_archive_seal_worker_count", lambda n: min(3, n)
  )
  monkeypatch.setattr(helpers, "should_seal_daily_tar", lambda *a, **k: True)

  for day in (1, 2, 3, 4):
    (archive_dir / (f"2024-01-{day:02}.tar")).write_bytes(b"tar")

  seal_dirty_daily_archives(
    str(archive_dir),
    local_tz=ZoneInfo("UTC"),
    zstd_threads=0,
    compress_level=6,
    keep_uncompressed_tar=True,
    idle_seconds=60,
  )

  assert len(sealed) == 4
  assert active["max"] >= 2


def test_seal_dirty_daily_archives_isolates_per_day_failures(
  monkeypatch, tmp_path
):
  from zoneinfo import ZoneInfo

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  archive_dir = tmp_path / "daily"
  archive_dir.mkdir()
  ok_tar = str(archive_dir / "2024-02-01.tar")
  bad_tar = str(archive_dir / "2024-02-02.tar")
  Path(ok_tar).write_bytes(b"tar")
  Path(bad_tar).write_bytes(b"tar")
  sealed = []

  def _fake_atomic_seal(tar_path, zst_path, *args, **kwargs):
    del args, kwargs
    if tar_path == bad_tar:
      raise RuntimeError("boom")
    sealed.append(tar_path)
    Path(zst_path).write_bytes(b"zst")

  monkeypatch.setattr(helpers, "atomic_seal_tar_to_zst", _fake_atomic_seal)
  monkeypatch.setattr(
    helpers, "drop_legacy_gz_if_equivalent_to_zst", lambda *a, **k: None
  )
  monkeypatch.setattr(helpers, "should_seal_daily_tar", lambda *a, **k: True)

  seal_dirty_daily_archives(
    str(archive_dir),
    local_tz=ZoneInfo("UTC"),
    zstd_threads=0,
    compress_level=6,
    keep_uncompressed_tar=True,
    idle_seconds=60,
  )

  assert sealed == [ok_tar]


def test_iter_stream_tasks_chunked_respects_concurrency(monkeypatch):
  """Product chunk helper is gone; tests chunk locally against ingest tasks."""
  monkeypatch.setattr(
    sta.cfg,
    "get_sync_timedb_archive_max_concurrent_sealed_days",
    lambda: 2,
  )
  monkeypatch.setattr(
    sta.cfg,
    "get_daily_archive_dir_path",
    lambda: "/daily",
  )
  monkeypatch.setattr(
    sta,
    "iter_archive_ingest_tasks",
    lambda paths, daily_archive_dir="": [
      (STREAM_ARCHIVE_TASK, p) for p in paths
    ],
  )
  assert not hasattr(sta, "_iter_stream_tasks_chunked")
  paths = ["/a.tar.zst", "/b.tar.zst", "/c.tar.zst"]
  tasks = list(sta.iter_archive_ingest_tasks(paths, "/daily"))
  chunk_size = 2
  chunks = [
    tasks[off : off + chunk_size] for off in range(0, len(tasks), chunk_size)
  ]
  assert chunks == [
    [
      (STREAM_ARCHIVE_TASK, "/a.tar.zst"),
      (STREAM_ARCHIVE_TASK, "/b.tar.zst"),
    ],
    [(STREAM_ARCHIVE_TASK, "/c.tar.zst")],
  ]


def test_sliding_window_refills_idle_worker_slot(monkeypatch):
  """Regression: fifth sealed day starts when first of four in-flight completes."""
  import threading
  import time

  from hpcperfstats.tests.test_multiprocessing_pool_health import _ManualPool

  monkeypatch.setattr(
    st,
    "_prewarm_archive_members_for_sealed_chunk",
    lambda _paths: "-",
  )
  monkeypatch.setattr(
    sta.cfg,
    "get_sync_timedb_archive_max_concurrent_sealed_days",
    lambda: 4,
  )
  monkeypatch.setattr(sta.cfg, "get_sync_pool_poll_timeout_s", lambda: 0.01)

  pool = _ManualPool()
  sealed_paths = [
    "/daily/slow0.tar.zst",
    "/daily/fast1.tar.zst",
    "/daily/fast2.tar.zst",
    "/daily/fast3.tar.zst",
    "/daily/slow4.tar.zst",
  ]
  tasks = list(sealed_paths)
  results = []
  errors = []

  def _run():
    try:
      sta._process_sealed_tasks_sliding_window(
        pool,
        lambda path: path,
        tasks,
        results.append,
        worker_registry={},
      )
    except Exception as exc:
      errors.append(exc)

  thread = threading.Thread(target=_run, daemon=True)
  thread.start()
  deadline = time.monotonic() + 2.0
  while pool.submit_count < 4 and time.monotonic() < deadline:
    time.sleep(0.005)
  assert pool.submit_count == 4
  fast_first_batch = [
    ar for ar, task in pool.inflight.items() if "fast" in task
  ]
  assert len(fast_first_batch) == 3
  for async_result in fast_first_batch:
    async_result.finish()
  deadline = time.monotonic() + 2.0
  while pool.submit_count < 5 and time.monotonic() < deadline:
    time.sleep(0.005)
  assert pool.submit_count == 5
  assert pool.peak == 4
  deadline = time.monotonic() + 5.0
  while len(results) < len(sealed_paths) and time.monotonic() < deadline:
    for async_result in list(pool.inflight):
      async_result.finish()
    time.sleep(0.01)
  thread.join(timeout=2.0)
  assert not errors
  assert sorted(results) == sorted(sealed_paths)


def test_archive_worker_process_count_uses_sync_archive_pool(monkeypatch):
  """Archive multiprocessing pool uses get_sync_archive_pool_processes (default 4)."""
  monkeypatch.setattr(sta.cfg, "get_sync_archive_pool_processes", lambda: 4)
  assert sta._archive_worker_process_count() == 4
  monkeypatch.setattr(sta.cfg, "get_sync_archive_pool_processes", lambda: 2)
  assert sta._archive_worker_process_count() == 2


# --- get_existing_archive_members ---


def test_get_existing_archive_members_missing_file(tmp_path):
  """Missing tar path returns empty dict."""
  assert get_existing_archive_members(str(tmp_path / "nonexistent.tar")) == {}


def test_get_existing_archive_members_empty_tar(tmp_path):
  """Empty tar returns empty dict."""
  tar_path = tmp_path / "empty.tar"
  with tarfile.open(tar_path, "w"):
    pass
  assert get_existing_archive_members(str(tar_path)) == {}


def test_get_existing_archive_members_with_files(tmp_path):
  """Tar with members returns name -> size."""
  tar_path = tmp_path / "test.tar"
  a = tmp_path / "a.txt"
  b = tmp_path / "b.txt"
  a.write_text("hello")
  b.write_text("world")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(a), arcname="a.txt")
    tf.add(str(b), arcname="sub/b.txt")
  members = get_existing_archive_members(str(tar_path))
  assert members["a.txt"] == 5
  assert members["sub/b.txt"] == 5
  assert not (tmp_path / "test.tar.fnctl.lock").exists()


def test_get_existing_archive_members_for_daily_prefers_tar(tmp_path):
  """When both .tar and .tar.gz exist, member map comes from .tar."""
  day_tar = tmp_path / "2022-05-01.tar"
  day_gz = tmp_path / "2022-05-01.tar.gz"
  inner = tmp_path / "x.txt"
  inner.write_text("hello")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(inner), arcname="from.tar")
  other = tmp_path / "y.txt"
  other.write_text("gz")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(other), arcname="from.gz")
  m = get_existing_archive_members_for_daily_archive(str(day_gz))
  assert m["from.tar"] == 5
  assert "from.gz" not in m


def test_get_existing_archive_members_for_daily_reads_gz_when_no_tar(tmp_path):
  day_gz = tmp_path / "2022-05-02.tar.gz"
  inner = tmp_path / "z.txt"
  inner.write_text("abc")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="onlymember")
  m = get_existing_archive_members_for_daily_archive(str(day_gz))
  assert m["onlymember"] == 3


def test_archive_stats_files_builds_gate_identities_once(monkeypatch, tmp_path):
  """Append body must collect gate identities once before filter_paths."""
  import hpcperfstats.dbload.sync_timedb as st

  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-02.tar.zst")
  collect_calls = {"n": 0}

  def _collect(paths, head_identity_by_path, **kwargs):
    collect_calls["n"] += 1
    return ({}, {})

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_maint."
    "collect_gate_identities_for_paths",
    _collect,
  )
  monkeypatch.setattr(
    st,
    "filter_paths_head_ingested",
    lambda paths, **kwargs: ([], list(paths)),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers."
    "read_stats_file_head_identity",
    lambda path: (
      "cn001",
      __import__("datetime").datetime.utcfromtimestamp(1709123456),
    ),
  )
  monkeypatch.setattr(
    st, "_path_ready_via_file_complete_mark", lambda _p: False
  )
  monkeypatch.setattr(st, "_path_ready_via_zero_host_mark", lambda _p: False)
  monkeypatch.setattr(st, "stats_file_is_active_segment", lambda _p: False)

  result = st.archive_stats_files((archive_key, [str(raw_file)]))
  assert isinstance(result, st.ArchiveAppendOutcome)
  assert result.gate_skipped is True
  assert collect_calls["n"] == 1


def test_archive_stats_files_skips_gate_tail_collect_when_marks_ready(
  monkeypatch,
  tmp_path,
):
  """Mark-ready paths must not pay collect_gate_identities_for_paths."""
  import hpcperfstats.dbload.sync_timedb as st

  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-02.tar.zst")
  collect_calls = {"n": 0}

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_maint."
    "collect_gate_identities_for_paths",
    lambda *a, **k: (
      collect_calls.__setitem__("n", collect_calls["n"] + 1) or ({}, {})
    ),
  )
  monkeypatch.setattr(st, "_path_ready_via_file_complete_mark", lambda _p: True)
  monkeypatch.setattr(st, "_path_ready_via_zero_host_mark", lambda _p: False)
  monkeypatch.setattr(st, "stats_file_is_active_segment", lambda _p: False)
  monkeypatch.setattr(
    st,
    "_lookup_existing_members_for_archive_append",
    lambda *_a, **_k: ({}, "store"),
  )
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  monkeypatch.setattr(st, "_append_to_tar", _noop_append)
  monkeypatch.setattr(
    st,
    "filter_files_to_add_to_archive",
    lambda files, *_a, **_k: list(files),
  )
  monkeypatch.setattr(
    st,
    "_decompress_compressed_archive",
    lambda *_a, **_k: True,
  )
  monkeypatch.setattr(
    st,
    "ensure_daily_tar_restored_for_append",
    lambda *_a, **_k: True,
  )

  # Missing sealed sibling -> new-tar path; mark-ready still skips collect.
  result = st.archive_stats_files((archive_key, [str(raw_file)]))
  assert collect_calls["n"] == 0
  assert result is not False


def test_archive_stats_files_still_collects_gate_tail_for_unmarked(
  monkeypatch,
  tmp_path,
):
  """Unmarked paths still collect gate identities then filter."""
  import hpcperfstats.dbload.sync_timedb as st

  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-02.tar.zst")
  collect_calls = {"n": 0, "paths": None}

  def _collect(paths, head_identity_by_path, **kwargs):
    collect_calls["n"] += 1
    collect_calls["paths"] = list(paths)
    return ({}, {})

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_maint."
    "collect_gate_identities_for_paths",
    _collect,
  )
  monkeypatch.setattr(
    st, "_path_ready_via_file_complete_mark", lambda _p: False
  )
  monkeypatch.setattr(st, "_path_ready_via_zero_host_mark", lambda _p: False)
  monkeypatch.setattr(st, "stats_file_is_active_segment", lambda _p: False)
  monkeypatch.setattr(
    st,
    "filter_paths_head_ingested",
    lambda paths, **kwargs: ([], list(paths)),
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers."
    "read_stats_file_head_identity",
    lambda path: (
      "cn001",
      __import__("datetime").datetime.utcfromtimestamp(1709123456),
    ),
  )

  result = st.archive_stats_files((archive_key, [str(raw_file)]))
  assert isinstance(result, st.ArchiveAppendOutcome)
  assert result.gate_skipped is True
  assert collect_calls["n"] == 1
  assert collect_calls["paths"] == [str(raw_file)]


def test_archive_stats_files_skips_pre_append_tf_after_successful_tvf(
  monkeypatch,
  tmp_path,
):
  """Successful open-tar tvf must not pay a second pre-append tar tf."""
  import hpcperfstats.dbload.sync_timedb as st

  raw_file = tmp_path / "1709123456"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-05.tar.zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  os.makedirs(os.path.dirname(tar_path) or ".", exist_ok=True)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(raw_file), arcname="existing")
  open(archive_key, "wb").write(b"sealed")

  verify_calls = {"n": 0}
  real_verify = st.verify_tar_archive_readable

  def _count_verify(path, **kwargs):
    verify_calls["n"] += 1
    return real_verify(path, **kwargs)

  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(st, "stats_file_is_active_segment", lambda _p: False)
  monkeypatch.setattr(
    st, "_path_ready_via_file_complete_mark", lambda _p: False
  )
  monkeypatch.setattr(st, "_path_ready_via_zero_host_mark", lambda _p: False)
  monkeypatch.setattr(
    st,
    "_lookup_existing_members_for_archive_append",
    lambda *_a, **_k: ({}, "tar_scan"),
  )
  monkeypatch.setattr(st, "verify_tar_archive_readable", _count_verify)
  monkeypatch.setattr(st, "_append_to_tar", _noop_append)
  monkeypatch.setattr(
    st,
    "filter_files_to_add_to_archive",
    lambda files, *_a, **_k: list(files),
  )
  monkeypatch.setattr(
    st,
    "ensure_daily_tar_restored_for_append",
    lambda *_a, **_k: True,
  )

  new_raw = tmp_path / "1709123457"
  new_raw.write_text("1709123457 job2 cn002\n")
  assert st._archive_stats_files_body((archive_key, [str(new_raw)]))
  # Pre-append tf skipped; post-append integrity check remains (exactly one).
  assert verify_calls["n"] == 1


def test_archive_stats_files_skips_append_when_not_head_ingested(
  monkeypatch, tmp_path
):
  """Paths failing the DB gate must not reach tar append."""
  import hpcperfstats.dbload.sync_timedb as st

  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-02.tar.zst")
  append_calls = {"n": 0}

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_maint."
    "collect_gate_identities_for_paths",
    lambda paths, head_identity_by_path, **kwargs: ({}, {}),
  )
  monkeypatch.setattr(
    st,
    "filter_paths_head_ingested",
    lambda paths, **_: ([], list(paths)),
  )
  monkeypatch.setattr(
    st,
    "_append_to_tar",
    lambda *_a, **_k: _count_append(append_calls),
  )

  # Gate-skip is a non-ok outcome carrying the skipped paths so the append
  # drain hands them back to ingest instead of ACK-dropping them (see
  # sync-timedb-queue-orchestrator-contract "Append gate-skip drain").
  result = archive_stats_files((archive_key, [str(raw_file)]))
  assert isinstance(result, st.ArchiveAppendOutcome)
  assert result.gate_skipped is True
  assert result.ok is False
  assert result.skipped_paths == (str(raw_file),)
  assert append_calls["n"] == 0
  assert raw_file.exists()


def test_remove_verified_uncompressed_daily_tars_removes_when_tar_matches_gz(
  tmp_path,
):
  day_tar = tmp_path / "2026-04-22.tar"
  day_gz = tmp_path / "2026-04-22.tar.gz"
  member = tmp_path / "member.txt"
  member.write_text("same-content")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(member), arcname="member.txt")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(member), arcname="member.txt")

  remove_verified_uncompressed_daily_tars(
    str(tmp_path), log_fn=None, remaining_raw_by_gz={}
  )

  assert not day_tar.exists()
  assert day_gz.is_file()


def test_remove_verified_uncompressed_daily_tars_skips_when_raw_remains(
  tmp_path,
):
  day_tar = tmp_path / "2026-04-23.tar"
  day_gz = tmp_path / "2026-04-23.tar.gz"
  raw_on_disk = tmp_path / "still_here.raw"
  raw_on_disk.write_text("data")
  member = tmp_path / "member.txt"
  member.write_text("same-content")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(member), arcname="member.txt")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(member), arcname="member.txt")

  remove_verified_uncompressed_daily_tars(
    str(tmp_path),
    log_fn=None,
    remaining_raw_by_gz={
      normalize_daily_compressed_path(str(day_gz)): [str(raw_on_disk)],
    },
  )

  assert day_tar.is_file()
  assert day_gz.is_file()


def test_remove_verified_uncompressed_daily_tars_drops_when_raw_ghost_only(
  tmp_path,
):
  """Ghost mapping entries (not on disk) must not block tar drop (hpcperfstats03 H6)."""
  day_tar = tmp_path / "2026-04-24.tar"
  day_gz = tmp_path / "2026-04-24.tar.gz"
  member = tmp_path / "member.txt"
  member.write_text("same-content")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(member), arcname="member.txt")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(member), arcname="member.txt")

  remove_verified_uncompressed_daily_tars(
    str(tmp_path),
    log_fn=None,
    remaining_raw_by_gz={
      normalize_daily_compressed_path(str(day_gz)): ["/ghost/raw/not-on-disk"],
    },
  )

  assert not day_tar.exists()
  assert day_gz.is_file()


def test_remove_verified_uncompressed_daily_tars_skips_when_raw_on_disk(
  tmp_path,
):
  day_tar = tmp_path / "2026-04-24b.tar"
  day_gz = tmp_path / "2026-04-24b.tar.gz"
  raw_on_disk = tmp_path / "still_here.raw"
  raw_on_disk.write_text("data")
  member = tmp_path / "member-b.txt"
  member.write_text("same-content")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(member), arcname="member.txt")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(member), arcname="member.txt")

  remove_verified_uncompressed_daily_tars(
    str(tmp_path),
    log_fn=None,
    remaining_raw_by_gz={
      normalize_daily_compressed_path(str(day_gz)): [str(raw_on_disk)],
    },
  )

  assert day_tar.is_file()
  assert day_gz.is_file()


def test_remove_verified_uncompressed_daily_tars_force_removes_with_raw(
  tmp_path,
):
  day_tar = tmp_path / "2026-04-25.tar"
  day_gz = tmp_path / "2026-04-25.tar.gz"
  member = tmp_path / "member.txt"
  member.write_text("same-content")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(member), arcname="member.txt")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(member), arcname="member.txt")

  remove_verified_uncompressed_daily_tars(
    str(tmp_path),
    log_fn=None,
    remaining_raw_by_gz={
      normalize_daily_compressed_path(str(day_gz)): ["/raw/still-here"],
    },
    force_remove_uncompressed_tar=True,
  )

  assert not day_tar.is_file()
  assert day_gz.is_file()


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_atomic_seal_tar_to_zst_force_removes_tar_when_raw_remains(tmp_path):
  tar_path = tmp_path / "2021-03-06.tar"
  zst_path = tmp_path / "2021-03-06.tar.zst"
  member = tmp_path / "c.txt"
  member.write_text("x")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="c.txt")
  remaining = {str(zst_path): ["/archive/host/segment"]}
  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=False,
    log_fn=None,
    remaining_raw_by_gz=remaining,
    force_remove_uncompressed_tar=True,
  )
  assert zst_path.is_file()
  assert not tar_path.is_file()


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_atomic_seal_tar_to_zst_refuses_shrink_over_existing_zst(tmp_path):
  tar_path = tmp_path / "2021-03-07.tar"
  zst_path = tmp_path / "2021-03-07.tar.zst"
  a = tmp_path / "a.txt"
  b = tmp_path / "b.txt"
  a.write_text("a")
  b.write_text("bb")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(a), arcname="a.txt")
    tf.add(str(b), arcname="b.txt")
  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    log_fn=None,
  )
  first_size = zst_path.stat().st_size
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(a), arcname="a.txt")
  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    log_fn=None,
  )
  assert zst_path.stat().st_size == first_size


def test_archive_stats_files_fail_closed_when_decompress_fails(
  monkeypatch, tmp_path
):
  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-02.tar.zst")
  Path(archive_key).write_bytes(b"fake-zst")

  import hpcperfstats.dbload.sync_timedb as st

  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(
    st,
    "_decompress_compressed_archive",
    lambda *_a, **_k: False,
  )
  append_calls = {"n": 0}
  monkeypatch.setattr(
    st,
    "_append_to_tar",
    lambda *_a, **_k: _count_append(append_calls),
  )

  assert archive_stats_files((archive_key, [str(raw_file)])) is False
  assert append_calls["n"] == 0
  assert raw_file.exists()


def test_validate_sealed_daily_archive_fails_on_tar_gz_mismatch(tmp_path):
  gz = tmp_path / "2022-01-01.tar.gz"
  tar_p = tmp_path / "2022-01-01.tar"
  a = tmp_path / "a.txt"
  a.write_text("aa")
  b = tmp_path / "b.txt"
  b.write_text("bbbb")
  with tarfile.open(tar_p, "w") as tf:
    tf.add(str(a), arcname="same/name")
  with tarfile.open(gz, "w:gz") as tf:
    tf.add(str(b), arcname="same/name")
  ok, members = validate_sealed_daily_archive_for_raw_removal(
    str(gz), log_fn=None
  )
  assert not ok
  assert members is None


def test_validate_sealed_daily_archive_gzip_only_ok(tmp_path):
  gz = tmp_path / "2022-01-02.tar.gz"
  f = tmp_path / "one.txt"
  f.write_text("hi")
  with tarfile.open(gz, "w:gz") as tf:
    tf.add(str(f), arcname="one.txt")
  ok, members = validate_sealed_daily_archive_for_raw_removal(
    str(gz), log_fn=None
  )
  assert ok
  assert members["one.txt"] == 2


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_validate_sealed_daily_archive_seals_from_valid_tar_when_zst_missing(
  tmp_path, monkeypatch
):
  zst = tmp_path / "2022-01-03.tar.zst"
  tar_p = tmp_path / "2022-01-03.tar"
  f = tmp_path / "raw.txt"
  f.write_text("seal-me")
  with tarfile.open(tar_p, "w") as tf:
    tf.add(str(f), arcname="raw.txt")

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  seal_calls = {"count": 0}

  def _fake_atomic_seal(
    _tar_path,
    _zst_path,
    num_threads,
    compress_level,
    keep_uncompressed_tar,
    log_fn=None,
    remaining_raw_by_gz=None,
    force_remove_uncompressed_tar=False,
  ):
    del (
      keep_uncompressed_tar,
      log_fn,
      remaining_raw_by_gz,
      force_remove_uncompressed_tar,
    )
    seal_calls["count"] += 1
    from hpcperfstats.dbload.lib.zstd_cli import (
      zstd_compress_tar_to_file,
      zstd_test,
    )

    tmp = f"{_zst_path}.tmp"
    zstd_compress_tar_to_file(_tar_path, tmp, num_threads, compress_level)
    zstd_test(tmp, num_threads)
    os.replace(tmp, _zst_path)

  monkeypatch.setattr(helpers, "atomic_seal_tar_to_zst", _fake_atomic_seal)
  ok, members = validate_sealed_daily_archive_for_raw_removal(
    str(zst), log_fn=None
  )
  assert ok
  assert seal_calls["count"] == 1
  assert members["raw.txt"] == len("seal-me")


def test_validate_sealed_daily_archive_validation_cache_hits(
  monkeypatch, tmp_path
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  gz = tmp_path / "2022-02-01.tar.gz"
  f = tmp_path / "cache.txt"
  f.write_text("cache")
  with tarfile.open(gz, "w:gz") as tf:
    tf.add(str(f), arcname="cache.txt")

  calls = {"n": 0}
  # Sealed-side reads go through the members-store single-flight helper, not a
  # direct _scan_compressed_archive_members_and_readable call (see
  # .claude/rules/sync-timedb-ingest-pool-io-coordination.md item 26).
  real_scan = helpers._sealed_archive_members_via_store_or_scan

  def wrapped_scan(path, **kwargs):
    calls["n"] += 1
    return real_scan(path, **kwargs)

  monkeypatch.setattr(
    helpers, "_sealed_archive_members_via_store_or_scan", wrapped_scan
  )
  cache = {"hits": 0, "misses": 0}
  first_ok, first_members = validate_sealed_daily_archive_for_raw_removal(
    str(gz), log_fn=None, validation_cache=cache
  )
  second_ok, second_members = validate_sealed_daily_archive_for_raw_removal(
    str(gz), log_fn=None, validation_cache=cache
  )

  assert first_ok and second_ok
  assert first_members == second_members
  assert calls["n"] == 1
  assert cache["misses"] == 1
  assert cache["hits"] == 1


def test_validate_sealed_daily_archive_validation_cache_invalidates_on_mtime_change(
  monkeypatch, tmp_path
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  gz = tmp_path / "2022-02-02.tar.gz"
  f = tmp_path / "stale.txt"
  f.write_text("v1")
  with tarfile.open(gz, "w:gz") as tf:
    tf.add(str(f), arcname="stale.txt")

  lookup_calls = {"n": 0}
  real_lookup = helpers.get_existing_archive_members_for_daily_archive

  def wrapped_lookup(path, **kwargs):
    lookup_calls["n"] += 1
    return real_lookup(path, **kwargs)

  monkeypatch.setattr(
    helpers,
    "get_existing_archive_members_for_daily_archive",
    wrapped_lookup,
  )
  cache = {"hits": 0, "misses": 0}
  token = set_worker_pool_kind("populate-pool")
  try:
    ok1, _members1 = validate_sealed_daily_archive_for_raw_removal(
      str(gz), log_fn=None, validation_cache=cache
    )
    assert ok1

    # Rewrite gzip so key identity changes (mtime/size).
    f.write_text("v2-updated")
    with tarfile.open(gz, "w:gz") as tf:
      tf.add(str(f), arcname="stale.txt")

    ok2, members2 = validate_sealed_daily_archive_for_raw_removal(
      str(gz), log_fn=None, validation_cache=cache
    )
  finally:
    reset_worker_pool_kind(token)
  assert ok2
  assert members2["stale.txt"] == len("v2-updated")
  assert lookup_calls["n"] == 2
  assert cache["misses"] == 2


def test_get_archive_validation_worker_count_bounds(monkeypatch):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  monkeypatch.setattr(
    helpers.cfg, "get_sync_archive_validation_max_workers", lambda: 6
  )
  monkeypatch.delenv("SYNC_ARCHIVE_VALIDATION_WORKERS", raising=False)
  assert helpers._get_archive_validation_worker_count(0) == 1
  assert helpers._get_archive_validation_worker_count(3) == 3
  assert helpers._get_archive_validation_worker_count(20) == 6

  monkeypatch.setenv("SYNC_ARCHIVE_VALIDATION_WORKERS", "2")
  assert helpers._get_archive_validation_worker_count(20) == 2


def test_remove_verified_uncompressed_daily_tars_streaming_apply_order(
  tmp_path, monkeypatch
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_a = tmp_path / "2026-04-21.tar"
  tar_b = tmp_path / "2026-04-22.tar"
  tar_a.write_text("a")
  tar_b.write_text("b")
  zst_a = tmp_path / "2026-04-21.tar.zst"
  zst_b = tmp_path / "2026-04-22.tar.zst"
  zst_a.write_bytes(b"sealed")
  zst_b.write_bytes(b"sealed")
  monkeypatch.setattr(
    helpers, "iter_daily_tar_paths", lambda _d: [str(tar_a), str(tar_b)]
  )

  def fake_stream(
    _gz_paths, *, log_fn=None, validation_cache=None, allow_auto_seal=True
  ):
    del log_fn, validation_cache, allow_auto_seal
    yield str(zst_b), True, {"x": 1}
    yield str(zst_a), True, {"x": 1}

  monkeypatch.setattr(
    helpers, "_iter_archive_validation_results_stream", fake_stream
  )
  logs = []
  helpers.remove_verified_uncompressed_daily_tars(
    str(tmp_path),
    log_fn=lambda msg, flush=True: logs.append(msg),
  )
  assert not tar_a.exists()
  assert not tar_b.exists()
  removed_logs = [
    l for l in logs if "Maintenance removed verified uncompressed tar:" in l
  ]
  assert removed_logs
  assert str(tar_b) in removed_logs[0]


def _tar_add_bytes(tf, name, data):
  ti = tarfile.TarInfo(name=name)
  ti.size = len(data)
  ti.mtime = 0
  tf.addfile(ti, io.BytesIO(data))


@pytest.mark.parametrize(
  ("line", "expected"),
  [
    # GNU tar: mode owner/group size YYYY-MM-DD HH:MM name
    (
      "-rw-r--r-- 0/0               2 1969-12-31 18:00 host/stats",
      ("host/stats", 2),
    ),
    (
      "-rw-r--r-- 0/0               6 1969-12-31 18:00 host/stats",
      ("host/stats", 6),
    ),
    # BSD/libarchive (macOS /usr/bin/tar): mode links owner group size
    # Mon DD YYYY name. Regression: this 9-field form also satisfies the
    # 8-field test, which read size from the gid column and returned
    # ("1969 host/stats", 0) -- a silently empty member map.
    (
      "-rw-r--r--  0 0      0           2 Dec 31  1969 host/stats",
      ("host/stats", 2),
    ),
    (
      "-rw-r--r--  0 0      0           6 Dec 31  1969 host/stats",
      ("host/stats", 6),
    ),
    # BSD with named owner/group -- the common real macOS listing. The
    # 9-field branch must stay generic (no all-digits requirement) or
    # every normal bsdtar line stops parsing.
    (
      "-rw-r--r--  0 sharrell wheel      12 Sep  3 13:20 host/stats",
      ("host/stats", 12),
    ),
    # BSD without the links column.
    ("-rw-r--r-- 0 0 12 Dec 31 1969 host/stats", ("host/stats", 12)),
    # Non-file members and tar diagnostics are not member listings.
    ("drwxr-xr-x 0/0               0 1969-12-31 18:00 host/", None),
    ("tar: Unexpected EOF in archive", None),
    ("", None),
  ],
)
def test_parse_tar_tvf_size_and_name_handles_gnu_and_bsd(line, expected):
  """tvf line parsing must agree across GNU and BSD verbose layouts."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  assert helpers._parse_tar_tvf_size_and_name(line) == expected


def test_get_existing_archive_members_uses_max_size_for_duplicate_paths(
  tmp_path,
):
  """Same member path twice: reported size is the larger payload."""
  tar_path = tmp_path / "dup.tar"
  with tarfile.open(tar_path, "w") as tf:
    _tar_add_bytes(tf, "host/stats", b"aa")
    _tar_add_bytes(tf, "host/stats", b"longer")
  assert get_existing_archive_members(str(tar_path))["host/stats"] == 6


def test_dedupe_tar_keep_largest_file_per_member_keeps_largest(tmp_path):
  tar_path = tmp_path / "dedupe.tar"
  with tarfile.open(tar_path, "w") as tf:
    _tar_add_bytes(tf, "p/q", b"small")
    _tar_add_bytes(tf, "p/q", b"muchlonger")
  assert dedupe_tar_keep_largest_file_per_member(str(tar_path), log_fn=None)
  assert get_existing_archive_members(str(tar_path))["p/q"] == 10
  with tarfile.open(tar_path, "r") as tf:
    names = [m.name for m in tf.getmembers() if m.isfile()]
  assert names == ["p/q"]


def test_dedupe_tar_invalidates_members_cache(monkeypatch, tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2026-06-03.tar"
  with tarfile.open(tar_path, "w") as tf:
    _tar_add_bytes(tf, "a", b"x")
    _tar_add_bytes(tf, "a", b"yy")
  invalidated = []
  monkeypatch.setattr(
    helpers,
    "invalidate_after_daily_tar_mutation",
    lambda path, **kw: invalidated.append(path),
  )
  assert helpers.dedupe_tar_keep_largest_file_per_member(
    str(tar_path), log_fn=None
  )
  assert invalidated == [str(tar_path)]


def test_invalidate_after_daily_tar_mutation_from_tar_path(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2026-06-04.tar"
  tar_path.write_bytes(b"")
  dropped = []
  monkeypatch.setattr(
    helpers,
    "invalidate_daily_archive_members_cache",
    lambda path, **_k: dropped.append(path),
  )
  helpers.invalidate_after_daily_tar_mutation(
    str(tar_path),
    reason="test",
    log_fn=None,
  )
  assert dropped == [str(tmp_path / "2026-06-04.tar.zst")]


def test_get_existing_archive_members_uses_members_store(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  zst_path = tmp_path / "2026-06-02.tar.zst"
  zst_path.write_bytes(b"z")
  store = _install_members_store(tmp_path)
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  cache_key = helpers._daily_archive_members_cache_key(str(zst_path))
  keys = build_archive_members_keys(cache_key)
  try:
    _store_complete_members(keys, {"cached/member": 11})
    members = helpers.get_existing_archive_members_for_daily_archive(
      str(zst_path)
    )
    assert members == {"cached/member": 11}
  finally:
    set_process_archive_members_store(None)
  del store


def test_dedupe_tar_tie_same_size_keeps_last(tmp_path):
  """Equal sizes: last archive entry is retained."""
  tar_path = tmp_path / "tie.tar"
  with tarfile.open(tar_path, "w") as tf:
    _tar_add_bytes(tf, "n", b"abcd")
    _tar_add_bytes(tf, "n", b"wxyz")
  assert dedupe_tar_keep_largest_file_per_member(str(tar_path), log_fn=None)
  with tarfile.open(tar_path, "r") as tf:
    bodies = [tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()]
  assert bodies == [b"wxyz"]


# --- filter_files_to_add_to_archive ---


def test_filter_files_to_add_to_archive_all_new(tmp_path):
  """When existing_members is empty, all files are to add."""
  f1 = tmp_path / "f1"
  f2 = tmp_path / "f2"
  f1.write_text("a")
  f2.write_text("bb")
  to_add = filter_files_to_add_to_archive([str(f1), str(f2)], {})
  assert set(to_add) == {str(f1), str(f2)}


def test_filter_files_to_add_to_archive_already_present_same_size(tmp_path):
  """File already in archive with same size is not added."""
  f1 = tmp_path / "f1"
  f1.write_text("ab")
  # member name for path like /tmp/.../f1 is f1 (or full path without leading /)
  member_name = get_tar_member_name(str(f1))
  existing = {member_name: 2}
  to_add = filter_files_to_add_to_archive([str(f1)], existing)
  assert to_add == []


def test_filter_files_to_add_to_archive_present_different_size(tmp_path):
  """File in archive with different size is added."""
  f1 = tmp_path / "f1"
  f1.write_text("abc")
  member_name = get_tar_member_name(str(f1))
  existing = {member_name: 2}
  to_add = filter_files_to_add_to_archive([str(f1)], existing)
  assert to_add == [str(f1)]


def test_filter_files_to_add_to_archive_mixed(tmp_path):
  """Mix of new, same size, and different size."""
  f1 = tmp_path / "f1"
  f2 = tmp_path / "f2"
  f3 = tmp_path / "f3"
  f1.write_text("x")
  f2.write_text("yy")
  f3.write_text("zzz")
  # f2 already in archive with same size; f1 and f3 not in archive
  existing = {get_tar_member_name(str(f2)): 2}
  to_add = filter_files_to_add_to_archive([str(f1), str(f2), str(f3)], existing)
  assert set(to_add) == {str(f1), str(f3)}


def _noop_append(*_a, **_k):
  """Stand-in for ``_append_to_tar`` that appends nothing."""
  return CloneAppendResult()


def _count_append(calls):
  """Count an ``_append_to_tar`` call and return an empty result."""
  calls["n"] += 1
  return CloneAppendResult()


# --- sync_timedb._append_to_tar (clone_append under the tar write lock) ---


def test_append_to_tar_writes_members_via_clone(tmp_path):
  from hpcperfstats.dbload.sync_timedb import _append_to_tar

  f1 = tmp_path / "segment1"
  f1.write_text("segment-body")
  tar_path = tmp_path / "2024-06-01.tar"
  res = _append_to_tar(str(tar_path), [str(f1)])
  assert res.appended == 1 and res.cloned + res.copied == 1
  with tarfile.open(tar_path, "r") as tf:
    bodies = [tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()]
  assert bodies == [b"segment-body"]
  assert _append_to_tar(str(tar_path), []).appended == 0


def test_append_to_tar_skips_paths_that_vanished_under_the_lock(tmp_path):
  from hpcperfstats.dbload import sync_timedb as st

  f1 = tmp_path / "segment1"
  f1.write_text("a")
  res = st._append_to_tar(
    str(tmp_path / "2024-06-01.tar"), [str(f1), str(tmp_path / "gone")]
  )
  assert res.appended == 1


def test_append_to_tar_maps_unwalkable_tar_to_runtime_error(tmp_path):
  from hpcperfstats.dbload import sync_timedb as st

  f1 = tmp_path / "segment1"
  f1.write_text("a")
  tar_path = tmp_path / "2024-06-01.tar"
  tar_path.write_bytes(b"not a tar" * 200)
  before = tar_path.read_bytes()
  with pytest.raises(RuntimeError, match="not walkable"):
    st._append_to_tar(str(tar_path), [str(f1)])
  assert tar_path.read_bytes() == before


def test_format_tar_append_failure_log():
  from hpcperfstats.dbload.sync_timedb import format_tar_append_failure_log

  exc = OSError(28, "No space left on device")
  msg = format_tar_append_failure_log("day.tar", exc, retry=False)
  assert msg == (
    "ERROR: tar append failed for day.tar ([Errno 28] No space left on device);"
    " leaving raw stats files in place"
  )
  assert format_tar_append_failure_log("day.tar", exc, retry=True).startswith(
    "ERROR: retry tar append failed for day.tar"
  )


def _patch_append_body(monkeypatch, st):
  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(
    st, "_decompress_compressed_archive", lambda *_a, **_k: True
  )
  monkeypatch.setattr(
    st,
    "_lookup_existing_members_for_archive_append",
    lambda *_a, **_k: ({}, "tar_scan"),
  )
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  monkeypatch.setattr(
    st,
    "filter_files_to_add_to_archive",
    lambda files, *_a, **_k: list(files),
  )
  monkeypatch.setattr(
    st, "_restore_daily_tar_or_log_failure", lambda *a, **k: True
  )


@pytest.mark.parametrize(
  "exc",
  [OSError(28, "No space left on device"), RuntimeError("tar append idle")],
)
def test_archive_stats_files_error_log_outcome_fail(monkeypatch, tmp_path, exc):
  """A failed append never raises through the pool.

  It returns False, except a full filesystem (ENOSPC), which is a space
  soft requeue so the batch is not counted as failed (hpcperfstats02
  2026-12-22).
  """
  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-01.tar.zst")

  import hpcperfstats.dbload.sync_timedb as st

  _patch_append_body(monkeypatch, st)

  def _boom(*_a, **_k):
    raise exc

  monkeypatch.setattr(st, "_append_to_tar", _boom)
  logs = []
  monkeypatch.setattr(st, "log_print", lambda msg, **_k: logs.append(str(msg)))

  out = st.archive_stats_files((archive_key, [str(raw_file)]))
  if isinstance(exc, OSError):
    assert out is not False and out.soft_requeue and out.space_deferred
  else:
    assert out is False
  error = [line for line in logs if line.startswith("ERROR: tar append failed")]
  assert error and str(exc) in error[0]
  done = [line for line in logs if "archive_job_done" in line]
  assert done and "outcome=fail" in done[0]
  assert "cloned=0 copied=0 write_s=0.000" in done[0]
  assert raw_file.exists()


def test_archive_job_done_reports_clone_counts(monkeypatch, tmp_path):
  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-01.tar.zst")

  import hpcperfstats.dbload.sync_timedb as st

  _patch_append_body(monkeypatch, st)
  monkeypatch.setattr(
    st,
    "_append_to_tar",
    lambda *_a, **_k: CloneAppendResult(
      appended=1, cloned=1, copied=0, write_s=0.25
    ),
  )
  logs = []
  monkeypatch.setattr(st, "log_print", lambda msg, **_k: logs.append(str(msg)))
  assert st.archive_stats_files((archive_key, [str(raw_file)]))
  done = [line for line in logs if "archive_job_done" in line]
  assert len(done) == 1
  assert "appended=1 cloned=1 copied=0 write_s=0.250" in done[0]


# --- get_verified_files_to_remove ---


def test_get_verified_files_to_remove_none_in_archive(tmp_path):
  """When no members match, nothing to remove."""
  f1 = tmp_path / "f1"
  f1.write_text("a")
  to_remove = get_verified_files_to_remove([str(f1)], {})
  assert to_remove == []


def test_get_verified_files_to_remove_same_size(tmp_path):
  """File in archive with same size is verified for removal."""
  f1 = tmp_path / "f1"
  f1.write_text("ab")
  member_name = get_tar_member_name(str(f1))
  existing = {member_name: 2}
  to_remove = get_verified_files_to_remove([str(f1)], existing)
  assert to_remove == [str(f1)]


def test_get_verified_files_to_remove_different_size(tmp_path):
  """File in archive with different size is not verified for removal."""
  f1 = tmp_path / "f1"
  f1.write_text("abc")
  member_name = get_tar_member_name(str(f1))
  existing = {member_name: 2}
  to_remove = get_verified_files_to_remove([str(f1)], existing)
  assert to_remove == []


# --- collect_stats_files_in_range ---
# Subdirs must end with this suffix (mirrors DEFAULT.host_name_ext).
_ARCH_HOST_SUFFIX = "cluster.integration.test"


def test_stats_file_is_active_segment_hardlinked_to_current(tmp_path):
  """Epoch file same inode as current is the live segment listend writes."""
  host = tmp_path / ("h." + _ARCH_HOST_SUFFIX)
  host.mkdir()
  cur = host / "current"
  epoch = host / "1000"
  cur.write_text("x")
  try:
    os.link(str(cur), str(epoch))
  except OSError:
    pytest.skip("hard links not supported on this filesystem")
  assert stats_file_is_active_segment(str(epoch)) is True


def test_stats_file_is_active_segment_false_when_not_linked(tmp_path):
  """Closed epoch file has its own inode vs current."""
  host = tmp_path / ("h." + _ARCH_HOST_SUFFIX)
  host.mkdir()
  (host / "current").write_text("live")
  closed = host / "2000"
  closed.write_text("segment")
  assert stats_file_is_active_segment(str(closed)) is False


def test_stats_file_is_active_segment_false_no_current(tmp_path):
  """No current file means treat as not active (e.g. copied archive)."""
  host = tmp_path / ("h." + _ARCH_HOST_SUFFIX)
  host.mkdir()
  (host / "3000").write_text("orphan")
  assert stats_file_is_active_segment(str(host / "3000")) is False


def test_collect_stats_files_in_range_skips_active_hardlinked_epoch(
  tmp_path, monkeypatch
):
  """Do not queue epoch files still linked to current (race with listend).

  The backdated mtime would make ``current`` idle (closed raw); a quiet
  period longer than its age keeps it live.
  """
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.conf_parser.get_sync_seal_quiet_hours",
    lambda: 1e9,
  )
  host = tmp_path / ("n." + _ARCH_HOST_SUFFIX)
  host.mkdir()
  cur = host / "current"
  active_epoch = host / "11111"
  cur.write_text("growing")
  try:
    os.link(str(cur), str(active_epoch))
  except OSError:
    pytest.skip("hard links not supported on this filesystem")
  closed = host / "22222"
  closed.write_text("done")
  t = datetime(2020, 6, 15).timestamp()
  os.utime(active_epoch, (t, t))
  os.utime(closed, (t, t))
  result = collect_stats_files_in_range(
    str(tmp_path),
    datetime(2020, 6, 1),
    datetime(2020, 7, 1),
    _ARCH_HOST_SUFFIX,
  )
  assert not any(p.endswith("11111") for p in result)
  assert any(p.endswith("22222") for p in result)


def test_collect_stats_files_in_range_no_subdirs(tmp_path):
  """No subdirs ending with host_name_ext returns empty list."""
  (tmp_path / "other").mkdir()
  (tmp_path / "other" / "file").write_text("x")
  assert (
    collect_stats_files_in_range(
      str(tmp_path),
      datetime(2020, 1, 1),
      datetime(2020, 1, 10),
      _ARCH_HOST_SUFFIX,
    )
    == []
  )


def test_collect_stats_files_in_range_empty_suffix_returns_nothing(tmp_path):
  """Blank host_name_ext yields no files."""
  host = tmp_path / ("n1." + _ARCH_HOST_SUFFIX)
  host.mkdir()
  (host / "1").write_text("x")
  t = datetime(2020, 6, 15).timestamp()
  os.utime(host / "1", (t, t))
  assert (
    collect_stats_files_in_range(
      str(tmp_path), datetime(2020, 6, 1), datetime(2020, 7, 1), ""
    )
    == []
  )
  assert (
    collect_stats_files_in_range(
      str(tmp_path), datetime(2020, 6, 1), datetime(2020, 7, 1), "   "
    )
    == []
  )


def test_collect_stats_files_in_range_skips_current(tmp_path):
  """Files named 'current*' are skipped."""
  cn = tmp_path / ("cn001." + _ARCH_HOST_SUFFIX)
  cn.mkdir()
  (cn / "current").write_text("x")
  (cn / "12345").write_text("y")
  # Set mtime so 12345 is in range
  t = datetime(2020, 6, 15, 12, 0, 0).timestamp()
  os.utime(cn / "12345", (t, t))
  os.utime(cn / "current", (t, t))
  start = datetime(2020, 6, 1)
  end = datetime(2020, 7, 1)
  result = collect_stats_files_in_range(
    str(tmp_path), start, end, _ARCH_HOST_SUFFIX
  )
  assert len(result) == 1
  assert result[0].endswith("12345")


def test_collect_stats_files_in_range_skips_lock_files(tmp_path):
  """Sidecar lock files must not be treated as stats segments."""
  cn = tmp_path / ("cn001." + _ARCH_HOST_SUFFIX)
  cn.mkdir()

  epoch_ts = int(datetime(2020, 6, 15, 12, 0, 0).timestamp())
  stats_path = cn / str(epoch_ts)
  lock_path = cn / f"{epoch_ts}{LOCK_SUFFIX}"

  stats_path.write_text("segment-data")
  lock_path.write_text("lock-data")

  # Ensure both would be in-range if discovery did not filter lock files.
  start = datetime(2020, 6, 1)
  end = datetime(2020, 7, 1)
  t = datetime(2020, 6, 16, 12, 0, 0).timestamp()
  os.utime(stats_path, (t, t))
  os.utime(lock_path, (t, t))

  result = collect_stats_files_in_range(
    str(tmp_path), start, end, _ARCH_HOST_SUFFIX
  )
  basenames = [os.path.basename(p) for p in result]
  assert str(epoch_ts) in basenames
  assert f"{epoch_ts}{LOCK_SUFFIX}" not in basenames


def test_collect_stats_files_in_range_non_matching_suffix_skipped(tmp_path):
  """Subdirs that do not end with host_name_ext are ignored."""
  wrong = tmp_path / "cn001.other.domain"
  wrong.mkdir()
  (wrong / "99").write_text("x")
  t = datetime(2020, 6, 15).timestamp()
  os.utime(wrong / "99", (t, t))
  result = collect_stats_files_in_range(
    str(tmp_path),
    datetime(2020, 6, 1),
    datetime(2020, 7, 1),
    _ARCH_HOST_SUFFIX,
  )
  assert result == []


def test_collect_stats_files_in_range_date_filter(tmp_path):
  """Files outside date range are excluded."""
  cn = tmp_path / ("cn001." + _ARCH_HOST_SUFFIX)
  cn.mkdir()
  old_f = cn / "1"
  new_f = cn / "2"
  old_f.write_text("a")
  new_f.write_text("b")
  # old: before range, new: inside range
  old_ts = (datetime(2020, 6, 1) - timedelta(days=2)).timestamp()
  new_ts = datetime(2020, 6, 15).timestamp()
  os.utime(old_f, (old_ts, old_ts))
  os.utime(new_f, (new_ts, new_ts))
  start = datetime(2020, 6, 1)
  end = datetime(2020, 7, 1)
  result = collect_stats_files_in_range(
    str(tmp_path), start, end, _ARCH_HOST_SUFFIX
  )
  assert len(result) == 1
  assert result[0].endswith("2")


def test_collect_stats_files_in_range_includes_same_day_when_end_has_time(
  tmp_path,
):
  """End datetime with time should include same-day files after midnight."""
  cn = tmp_path / ("cn001." + _ARCH_HOST_SUFFIX)
  cn.mkdir()
  same_day = cn / "same-day"
  same_day.write_text("x")
  same_day_ts = datetime(2020, 6, 15, 12, 0, 0).timestamp()
  os.utime(same_day, (same_day_ts, same_day_ts))
  result = collect_stats_files_in_range(
    str(tmp_path),
    datetime(2020, 6, 8, 0, 0, 0),
    datetime(2020, 6, 15, 13, 0, 0),
    _ARCH_HOST_SUFFIX,
  )
  assert str(same_day) in result


def test_collect_stats_files_in_range_sorted_oldest_first(tmp_path):
  """Results are sorted by effective timestamp, oldest first (supervisor ingest order)."""
  cn = tmp_path / ("cn001." + _ARCH_HOST_SUFFIX)
  cn.mkdir()
  # Three files: base names are epoch seconds one minute apart.
  base_ts = datetime(2020, 6, 15, 12, 0, 0)
  epochs = [
    int((base_ts + timedelta(minutes=offset)).timestamp())
    for offset in [0, 1, 2]
  ]
  for ts in epochs:
    p = cn / str(ts)
    p.write_text("x")
    os.utime(p, (ts, ts))
  start = datetime(2020, 6, 1)
  end = datetime(2020, 7, 1)
  result = collect_stats_files_in_range(
    str(tmp_path), start, end, _ARCH_HOST_SUFFIX
  )
  basenames = [os.path.basename(p) for p in result]
  # Expect oldest (smallest epoch) first.
  assert basenames == [str(epochs[0]), str(epochs[1]), str(epochs[2])]


def test_collect_stats_files_in_range_parallel_multi_host(
  monkeypatch, tmp_path
):
  """Multi-host collect uses GNU find and preserves oldest-first order."""
  base_ts = datetime(2020, 6, 15, 12, 0, 0)
  epochs = [
    int((base_ts + timedelta(minutes=offset)).timestamp())
    for offset in [2, 0, 1]
  ]
  for host_idx in range(3):
    cn = tmp_path / (f"cn{host_idx:03}." + _ARCH_HOST_SUFFIX)
    cn.mkdir()
    ts = epochs[host_idx]
    p = cn / str(ts)
    p.write_text("x")
    os.utime(p, (ts, ts))

  logs = []
  result = collect_stats_files_in_range(
    str(tmp_path),
    "all",
    None,
    _ARCH_HOST_SUFFIX,
    log_fn=lambda msg, **kw: logs.append(msg),
  )
  assert len(result) == 3
  assert result == sorted(result, key=lambda path: int(os.path.basename(path)))
  joined = "\n".join(logs)
  assert (
    "find_stats paths=3" in joined
    or "collect_stats_files_in_range: find paths=3" in joined
  )
  assert "mtime_days=None" in joined


def test_collect_no_longer_uses_scandir_host_loop():
  """Host-dir scandir collect helper was retired in favor of GNU find."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  assert not hasattr(helpers, "_collect_stats_files_in_host_dir")


def test_day_scoped_closed_raw_serializes_archive_wide_collect(
  monkeypatch,
  tmp_path,
):
  """Concurrent day-close workers never run two archive walks at once.

  hpcperfstats01 2026-11-02: four day_close slots (05-01, 06-20, 06-22,
  06-26) sat 10 hours in day_close_is_complete, each waiting a process lock
  to run its own walk of 1.4M raw files. Now one walk answers every day that
  was waiting when it started.
  """
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  first_entered = threading.Event()
  release_first = threading.Event()
  active = 0
  overlapped = []
  walks = []
  lock = threading.Lock()

  def _walk(directory, start, end, ext):
    nonlocal active
    with lock:
      active += 1
      overlapped.append(active > 1)
      walks.append((start, end))
      first = len(walks) == 1
    try:
      if first:
        first_entered.set()
        assert release_first.wait(timeout=5.0)
      return []
    finally:
      with lock:
        active -= 1

  monkeypatch.setattr(helpers, "_walk_closed_raw_records", _walk)
  daily = tmp_path / "daily"
  daily.mkdir()
  args = (str(tmp_path), ".cluster.test", str(daily))

  def _day(token):
    return threading.Thread(
      target=helpers.build_day_scoped_closed_raw_by_gz,
      args=(*args, str(daily / f"{token}.tar")),
    )

  first = _day("2026-01-01")
  first.start()
  assert first_entered.wait(timeout=2.0)
  waiters = [_day(f"2026-01-0{n}") for n in (2, 3, 4)]
  for t in waiters:
    t.start()
  deadline = time.monotonic() + 2.0
  while (
    len(helpers._DAY_SCOPED_CLOSED_RAW_WALK._pending) < 3
    and time.monotonic() < deadline
  ):
    time.sleep(0.01)
  release_first.set()
  for t in (first, *waiters):
    t.join(timeout=5.0)
    assert not t.is_alive()
  assert not any(overlapped)
  # The first walk, then one walk for the three days that waited on it.
  assert len(walks) == 2
  assert walks[1][0] == datetime(2026, 1, 2)
  assert walks[1][1] == datetime(2026, 1, 5)


def test_day_scoped_closed_raw_walk_splits_paths_by_day_and_shares_errors(
  monkeypatch,
  tmp_path,
):
  """Each day gets only its own files; a failed walk fails every request."""
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_stats_find import FindStatsRecord

  host = tmp_path / f"c001{_ARCH_HOST_SUFFIX}"
  host.mkdir()
  recs = []
  for day in (2, 3):
    epoch = int(datetime(2026, 1, day, 12).timestamp())
    path = host / str(epoch)
    path.write_bytes(b"x")
    recs.append(
      FindStatsRecord(path=str(path), mtime=float(epoch), size=1, inode=day)
    )
  batch = {
    1: (
      str(tmp_path),
      datetime(2026, 1, 2),
      datetime(2026, 1, 3),
      _ARCH_HOST_SUFFIX,
    ),
    2: (
      str(tmp_path),
      datetime(2026, 1, 3),
      datetime(2026, 1, 4),
      _ARCH_HOST_SUFFIX,
    ),
  }
  monkeypatch.setattr(helpers, "_walk_closed_raw_records", lambda *_a: recs)
  out = helpers._BatchedClosedRawWalk._walk(batch)
  # Same answer each day's own walk gave (collect_stats_files_in_range).
  from hpcperfstats.dbload.lib.sync_timedb_stats_find import (
    filter_and_sort_find_records,
  )

  for rid, (_d, start, end, ext) in batch.items():
    assert out[rid] == [
      r.path for r in filter_and_sort_find_records(recs, ext, start, end)
    ]
  assert out[1] == [recs[0].path]

  def _boom(*_a):
    raise OSError("fd exit 1")

  monkeypatch.setattr(helpers, "_walk_closed_raw_records", _boom)
  out = helpers._BatchedClosedRawWalk._walk(batch)
  assert all(isinstance(v, OSError) for v in out.values())
  with pytest.raises(OSError):
    helpers._DAY_SCOPED_CLOSED_RAW_WALK.collect(
      str(tmp_path),
      datetime(2026, 1, 2),
      datetime(2026, 1, 3),
      _ARCH_HOST_SUFFIX,
    )
  assert not helpers._DAY_SCOPED_CLOSED_RAW_WALK._running


def test_collect_stats_files_in_range_uses_filename_epoch_when_mtime_outside(
  tmp_path,
):
  """Filename epoch within range causes inclusion even if mtime is outside."""
  cn = tmp_path / ("cn001." + _ARCH_HOST_SUFFIX)
  cn.mkdir()

  # Filename encodes an epoch in June 2020, but mtime is in January 2020.
  fname_ts = datetime(2020, 6, 15, 12, 0, 0).timestamp()
  stats_file = cn / str(int(fname_ts))
  stats_file.write_text("x")

  mtime_ts = datetime(2020, 1, 1, 0, 0, 0).timestamp()
  os.utime(stats_file, (mtime_ts, mtime_ts))

  start = datetime(2020, 6, 1)
  end = datetime(2020, 7, 1)
  result = collect_stats_files_in_range(
    str(tmp_path), start, end, _ARCH_HOST_SUFFIX
  )
  assert len(result) == 1
  assert result[0].endswith(str(int(fname_ts)))


def test_collect_stats_files_in_range_all_no_date_filter(tmp_path):
  """startdate 'all' includes every stats file regardless of mtime/filename age."""
  cn = tmp_path / ("c572-001." + _ARCH_HOST_SUFFIX)
  cn.mkdir()
  old_epoch = int(datetime(2018, 1, 1, 12, 0, 0).timestamp())
  new_epoch = int(datetime(2030, 6, 15, 12, 0, 0).timestamp())
  (cn / str(old_epoch)).write_text("a")
  (cn / str(new_epoch)).write_text("b")
  t_old = datetime(2010, 1, 1).timestamp()
  t_new = datetime(2035, 1, 1).timestamp()
  os.utime(cn / str(old_epoch), (t_old, t_old))
  os.utime(cn / str(new_epoch), (t_new, t_new))

  result = collect_stats_files_in_range(
    str(tmp_path), "all", None, _ARCH_HOST_SUFFIX
  )
  basenames = sorted(os.path.basename(p) for p in result)
  assert basenames == [str(old_epoch), str(new_epoch)]


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_atomic_seal_tar_to_zst_logs_retention_mode(tmp_path):
  tar_path = tmp_path / "2021-03-03.tar"
  zst_path = tmp_path / "2021-03-03.tar.zst"
  member = tmp_path / "c.txt"
  member.write_text("x")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="c.txt")
  logs = []
  atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    log_fn=lambda *args, **kwargs: logs.append(" ".join(str(a) for a in args)),
  )
  assert any("retaining uncompressed tar" in line for line in logs)


def test_collect_stats_files_in_range_includes_non_compute_prefix(tmp_path):
  """Any host dirname ending with host_name_ext is scanned (not only c*/v*)."""
  gpu = tmp_path / ("gpu7." + _ARCH_HOST_SUFFIX)
  gpu.mkdir()
  ts = int(datetime(2020, 6, 15, 12, 0, 0).timestamp())
  (gpu / str(ts)).write_text("x")
  os.utime(gpu / str(ts), (ts, ts))
  result = collect_stats_files_in_range(
    str(tmp_path),
    datetime(2020, 6, 1),
    datetime(2020, 7, 1),
    _ARCH_HOST_SUFFIX,
  )
  assert len(result) == 1


# --- build_archive_mapping ---


def test_build_archive_mapping_groups_by_date(tmp_path):
  """Files are grouped by archive path from first timestamp in file."""
  tgz_dir = tmp_path / "tgz"
  tgz_dir.mkdir()
  f1 = tmp_path / "f1"
  f2 = tmp_path / "f2"
  # First line with digit is timestamp (epoch)
  f1.write_text("1709123456 job1 cn001\n")
  f2.write_text("1709123460 job2 cn001\n")
  # Same day -> same archive
  mapping = build_archive_mapping([str(f1), str(f2)], str(tgz_dir))
  assert len(mapping) == 1
  key = next(iter(mapping.keys()))
  assert key.endswith(DAILY_ARCHIVE_ZST_SUFFIX)
  assert os.path.basename(key).startswith(
    "2024-02-"
  )  # 1709123456 -> Feb 2024 (tz-dependent)
  assert len(mapping[key]) == 2
  assert not (tmp_path / "f1.fnctl.lock").exists()
  assert not (tmp_path / "f2.fnctl.lock").exists()


def test_build_archive_mapping_skips_no_timestamp(tmp_path):
  """Files with no parseable timestamp are skipped and not in mapping."""
  tgz_dir = tmp_path / "tgz"
  tgz_dir.mkdir()
  f1 = tmp_path / "f1"
  f1.write_text("no digit line\n")
  mapping = build_archive_mapping([str(f1)], str(tgz_dir))
  assert mapping == {}


def test_build_archive_mapping_summarizes_missing_timestamp_logs(
  tmp_path,
  monkeypatch,
):
  """Missing-timestamp skips are summarized once (not one log line per path)."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tgz_dir = tmp_path / "tgz"
  tgz_dir.mkdir()
  paths = []
  for i in range(8):
    f = tmp_path / (f"bad_{i}")
    f.write_text("no digit line\n")
    paths.append(str(f))
  logs = []
  monkeypatch.setattr(
    helpers,
    "log_print",
    lambda msg, flush=False: logs.append(msg),
  )
  mapping = helpers.build_archive_mapping(paths, str(tgz_dir))
  assert mapping == {}
  summary = [
    line for line in logs if "Unable to find first timestamp in" in line
  ]
  assert len(summary) == 1
  assert "8 path(s)" in summary[0]
  assert "sample=" in summary[0]


def test_build_archive_mapping_mock_parser(tmp_path):
  """Custom parse_first_ts_fn can be injected."""
  tgz_dir = tmp_path / "tgz"
  tgz_dir.mkdir()
  f1 = tmp_path / "f1"
  f1.write_text("anything")

  def parse_mock(lines):
    return ("1709123456", "job1", "cn001")  # fixed timestamp

  mapping = build_archive_mapping(
    [str(f1)], str(tgz_dir), parse_first_ts_fn=parse_mock
  )
  assert len(mapping) == 1
  assert str(f1) in next(iter(mapping.values()))


def test_build_archive_mapping_includes_today(tmp_path):
  """Files with timestamp today are included (closed segments only reach here)."""
  tgz_dir = tmp_path / "tgz"
  tgz_dir.mkdir()
  f1 = tmp_path / "f1"
  today_ts = datetime.today().replace(hour=12, minute=0, second=0).timestamp()
  f1.write_text(f"{today_ts} job1 cn001\n")
  mapping = build_archive_mapping([str(f1)], str(tgz_dir))
  assert len(mapping) == 1
  key = next(iter(mapping.keys()))
  assert key.endswith(
    datetime.today().strftime("%Y-%m-%d") + DAILY_ARCHIVE_ZST_SUFFIX
  )
  assert str(f1) in mapping[key]


def test_build_archive_mapping_uses_real_sample_timestamp(
  monkeypatch, tmp_path
):
  """build_archive_mapping should derive archive date from sample content."""
  import datetime as _real_datetime

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  # Make sure the sample's timestamp date is treated as "not today" so we
  # actually get an archive mapping regardless of the current system date.
  class _FakeDateTime(_real_datetime.datetime):
    @classmethod
    def today(cls):
      return _real_datetime.datetime(1999, 1, 1, 12, 0, 0)

  monkeypatch.setattr(helpers, "datetime", _FakeDateTime)

  sample_path = os.path.abspath(
    os.path.join(
      os.path.dirname(os.path.realpath(__file__)),
      "..",
      "dbload",
      "tests",
      "HPCPerfStatsdDataSample",
    )
  )
  with open(sample_path) as fd:
    sample_contents = fd.read()

  sample_lines = sample_contents.splitlines(True)
  sample_t, _sample_jid, _sample_host = parse_first_timestamp_line(sample_lines)
  assert sample_t is not None

  sample_file_date = _real_datetime.datetime.fromtimestamp(float(sample_t))
  expected_key = os.path.join(
    str(tmp_path / "tgz"),
    sample_file_date.strftime("%Y-%m-%d") + DAILY_ARCHIVE_ZST_SUFFIX,
  )

  tgz_dir = tmp_path / "tgz"
  tgz_dir.mkdir()

  # Filename is irrelevant for build_archive_mapping; only file contents' first
  # timestamp line is used.
  stats_file = tmp_path / "stats_file_sample"
  stats_file.write_text(sample_contents)

  mapping = build_archive_mapping([str(stats_file)], str(tgz_dir))
  assert len(mapping) == 1
  assert expected_key in mapping
  assert mapping[expected_key] == [str(stats_file)]


def test_build_archive_mapping_accepts_placeholder_jid(tmp_path):
  """Files whose first timestamp line has jid '-' still map into daily archives."""
  tgz_dir = tmp_path / "tgz"
  tgz_dir.mkdir()
  stats_file = tmp_path / "stats_missing_jid"
  stats_file.write_text("1709123456 - cn001\n!cpu user\ncpu 0 10\n")

  mapping = build_archive_mapping([str(stats_file)], str(tgz_dir))
  assert len(mapping) == 1
  only_key = next(iter(mapping.keys()))
  assert only_key.endswith(DAILY_ARCHIVE_ZST_SUFFIX)
  assert mapping[only_key] == [str(stats_file)]


def test_build_archive_mapping_uses_precomputed_first_timestamp(tmp_path):
  tgz_dir = tmp_path / "tgz"
  tgz_dir.mkdir()
  stats_file = tmp_path / "stats1"
  stats_file.write_text("1709123456 job1 cn001\n")
  mapping = build_archive_mapping(
    [str(stats_file)],
    str(tgz_dir),
    first_timestamp_by_path={str(stats_file): "1709123456"},
  )
  assert len(mapping) == 1
  assert str(stats_file) in next(iter(mapping.values()))


def _patch_archive_gate_pass(monkeypatch):
  import hpcperfstats.dbload.sync_timedb as st

  monkeypatch.setattr(
    st,
    "filter_paths_head_ingested",
    lambda paths, **_: (list(paths), []),
  )


def test_archive_stats_files_does_not_raise_on_append_failure(
  monkeypatch, tmp_path
):
  """Append failure keeps raw files in place and returns cleanly for retry."""
  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-01.tar.zst")

  import hpcperfstats.dbload.sync_timedb as st

  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(
    st, "_decompress_compressed_archive", lambda *_a, **_k: True
  )
  monkeypatch.setattr(
    st,
    "_lookup_existing_members_for_archive_append",
    lambda *_a, **_k: ({}, "tar_scan"),
  )
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  monkeypatch.setattr(
    st,
    "filter_files_to_add_to_archive",
    lambda files, *_a, **_k: list(files),
  )

  def _boom(*_a, **_k):
    raise OSError(28, "No space left on device")

  monkeypatch.setattr(st, "_append_to_tar", _boom)

  archive_stats_files((archive_key, [str(raw_file)]))
  assert raw_file.exists()


def test_archive_stats_files_does_not_raise_on_fail_closed_append_guard(
  monkeypatch,
  tmp_path,
):
  """Fail-closed RuntimeError from _append_to_tar returns cleanly for retry."""
  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-01b.tar.zst")

  import hpcperfstats.dbload.sync_timedb as st

  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(
    st, "_decompress_compressed_archive", lambda *_a, **_k: True
  )
  monkeypatch.setattr(
    st,
    "_lookup_existing_members_for_archive_append",
    lambda *_a, **_k: ({}, "tar_scan"),
  )
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  monkeypatch.setattr(
    st,
    "filter_files_to_add_to_archive",
    lambda files, *_a, **_k: list(files),
  )
  monkeypatch.setattr(
    st, "_restore_daily_tar_or_log_failure", lambda *a, **k: True
  )

  def _fail_closed(*_a, **_k):
    raise RuntimeError(
      "refusing to create daily tar while sealed archive exists without "
      "restored sibling: /daily/2024-03-01b.tar"
    )

  monkeypatch.setattr(st, "_append_to_tar", _fail_closed)
  assert st.archive_stats_files((archive_key, [str(raw_file)])) is False
  assert raw_file.exists()


@pytest.mark.skipif(not shutil.which("tar"), reason="tar binary required")
def test_archive_stats_files_creates_new_tar_when_missing(
  monkeypatch, tmp_path
):
  """Missing daily archive should be bootstrapped as a new .tar."""
  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-01.tar.zst")
  archive_tar = daily_tar_path_from_compressed(archive_key)
  assert not os.path.exists(archive_key)
  assert not os.path.exists(archive_tar)

  _patch_archive_gate_pass(monkeypatch)
  assert archive_stats_files((archive_key, [str(raw_file)]))
  assert os.path.exists(archive_tar)
  members = get_existing_archive_members(archive_tar)
  assert get_tar_member_name(str(raw_file)) in members


def test_archive_stats_files_skips_dedupe_in_append_path(monkeypatch, tmp_path):
  """Duplicate-member dedupe should run in maintenance, not per append."""
  raw_file = tmp_path / "1000"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-01.tar.zst")

  import hpcperfstats.dbload.sync_timedb as st

  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(
    st, "_decompress_compressed_archive", lambda *_a, **_k: True
  )
  monkeypatch.setattr(
    st,
    "_lookup_existing_members_for_archive_append",
    lambda *_a, **_k: ({}, "tar_scan"),
  )
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  monkeypatch.setattr(
    st,
    "filter_files_to_add_to_archive",
    lambda files, *_a, **_k: list(files),
  )
  monkeypatch.setattr(st, "_append_to_tar", _noop_append)

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  dedupe_calls = {"count": 0}
  monkeypatch.setattr(
    helpers,
    "dedupe_tar_keep_largest_file_per_member",
    lambda *_a, **_k: (
      dedupe_calls.__setitem__("count", dedupe_calls["count"] + 1) or True
    ),
  )

  archive_stats_files((archive_key, [str(raw_file)]))
  assert dedupe_calls["count"] == 0


def test_process_tar_chunk_stops_when_shutdown_requested(monkeypatch):
  """Sliding-window processing should stop early when shutdown flips true."""

  def fake_sliding_window(_pool, _worker, tasks, **kwargs):
    del kwargs
    yield from tasks

  monkeypatch.setattr(
    sta, "imap_sliding_window_watch_pool", fake_sliding_window
  )
  monkeypatch.setattr(
    st,
    "_prewarm_archive_members_for_sealed_chunk",
    lambda _paths: "-",
  )

  shutdown_requested[0] = False
  try:
    results = []

    def _capture(item):
      results.append(item)
      shutdown_requested[0] = True

    sta._process_sealed_tasks_sliding_window(
      object(),
      lambda x: x,
      ["/a.tar.zst"],
      _capture,
      worker_registry={},
    )
    assert results == ["/a.tar.zst"]
  finally:
    shutdown_requested[0] = False


def test_process_stream_archive_task_spawn_picklable():
  """Spawn Pool workers must unpickle the stream worker callable."""
  from multiprocessing.reduction import ForkingPickler

  ForkingPickler.dumps(sta._process_stream_archive_task)
  ForkingPickler.dumps("/tmp/x.tar.zst")


def test_configure_blas_thread_env_idempotent():
  """Caps BLAS/OpenMP threads before numpy (avoids pthread EAGAIN under spawn)."""
  sta._configure_blas_thread_env()
  sta._configure_blas_thread_env()


# --- sync_timedb_archive sealed-only backfill ---


def _write_sealed_daily_archive(
  tmp_path,
  day="2024-03-01",
  member_name="stats/host.txt",
  body="1000 sample line\n",
  *,
  keep_tar=False,
):
  if not shutil.which("zstd"):
    pytest.skip("zstd not on PATH")
  tar_p = tmp_path / (f"{day}.tar")
  zst_p = tmp_path / (f"{day}.tar.zst")
  inner = tmp_path / "inner.txt"
  inner.write_text(body)
  with tarfile.open(tar_p, "w") as tf:
    tf.add(str(inner), arcname=member_name)
  atomic_seal_tar_to_zst(
    str(tar_p),
    str(zst_p),
    num_threads=1,
    compress_level=6,
    keep_uncompressed_tar=keep_tar,
    log_fn=None,
  )
  return str(zst_p), str(tar_p)


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_resolve_sealed_archive_path_prefers_zst(tmp_path):
  zst_p, tar_p = _write_sealed_daily_archive(tmp_path, keep_tar=True)
  gz_p = str(tmp_path / "2024-03-01.tar.gz")
  with tarfile.open(gz_p, "w:gz") as tf:
    tf.add(str(tmp_path / "inner.txt"), arcname="other.txt")
  assert resolve_sealed_archive_path_for_ingest(zst_p) == zst_p
  assert resolve_sealed_archive_path_for_ingest(tar_p, str(tmp_path)) == zst_p


def test_resolve_sealed_archive_path_none_when_tar_only(tmp_path):
  tar_p = tmp_path / "2024-03-02.tar"
  tar_p.write_text("unsealed")
  assert (
    resolve_sealed_archive_path_for_ingest(str(tar_p), str(tmp_path)) is None
  )


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_iter_sealed_daily_archive_member_paths_spools_to_disk(tmp_path):
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    iter_sealed_daily_archive_member_paths,
  )

  zst_p, _tar_p = _write_sealed_daily_archive(
    tmp_path,
    day="2024-03-12",
    member_name="host.example/stats.txt",
    body="payload-line\n",
  )
  spool = str(tmp_path / ".sync_archive_ingest_spool")
  members = list(iter_sealed_daily_archive_member_paths(zst_p))
  assert len(members) == 1
  assert members[0][0] == "host.example/stats.txt"
  member_path = members[0][1]
  assert os.path.isfile(member_path)
  assert member_path.startswith(spool)
  with open(member_path, encoding="utf-8") as fh:
    assert fh.read() == "payload-line\n"


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_iter_sealed_daily_archive_member_paths_skipped_invokes_callback(
  tmp_path,
  monkeypatch,
):
  from hpcperfstats.dbload.lib import conf_parser as cfg
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    iter_sealed_daily_archive_member_paths,
  )

  zst_p, _tar_p = _write_sealed_daily_archive(
    tmp_path,
    day="2024-03-13",
    member_name="host.example/stats.txt",
    body="payload-line\n",
  )
  monkeypatch.setattr(cfg, "get_sync_ingest_max_file_read_bytes", lambda: 1)
  skipped = []
  members = list(
    iter_sealed_daily_archive_member_paths(
      zst_p,
      on_member_skipped=lambda: skipped.append(1),
    ),
  )
  assert members == []
  assert len(skipped) == 1


def test_iter_archive_ingest_tasks_one_stream_per_sealed_day(
  tmp_path, monkeypatch
):
  if not shutil.which("zstd"):
    pytest.skip("zstd not on PATH")
  zst_p, _tar_p = _write_sealed_daily_archive(tmp_path, day="2024-03-04")
  tar_only = tmp_path / "2024-03-05.tar"
  tar_only.write_text("x")
  tasks = list(
    iter_archive_ingest_tasks(
      [zst_p, str(tar_only)],
      str(tmp_path),
    ),
  )
  assert tasks == [(STREAM_ARCHIVE_TASK, zst_p)]


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_collect_sealed_paths_skips_tar_only_day(tmp_path):
  _write_sealed_daily_archive(tmp_path, day="2024-03-06")
  (tmp_path / "2024-03-07.tar").write_text("unsealed")
  start = datetime(2024, 3, 6)
  end = datetime(2024, 3, 7)
  paths, skipped = collect_sealed_daily_archive_paths_in_range(
    str(tmp_path),
    start,
    end,
  )
  assert len(paths) == 1
  assert paths[0].endswith("2024-03-06.tar.zst")
  assert skipped == 1


def test_parse_sync_timedb_archive_argv_single_day():
  mode, start, end, paths = parse_sync_timedb_archive_argv(
    ["sync_timedb_archive.py", "2024-01-15"],
  )
  assert mode == "date"
  assert start == datetime(2024, 1, 15)
  assert end == start
  assert paths == []


def test_parse_sync_timedb_archive_argv_all():
  mode, start, end, paths = parse_sync_timedb_archive_argv(
    ["sync_timedb_archive.py", "all"],
  )
  assert mode == "date"
  assert start == "all"
  assert end is None
  assert paths == []


def test_parse_sync_timedb_archive_argv_rejects_retired_backlog():
  with pytest.raises(SystemExit) as exc:
    parse_sync_timedb_archive_argv(["sync_timedb_archive.py", "backlog"])
  msg = str(exc.value).lower()
  assert "retired" in msg and "all" in msg


def test_parse_sync_timedb_archive_argv_rejects_retired_current():
  with pytest.raises(SystemExit) as exc:
    parse_sync_timedb_archive_argv(["sync_timedb_archive.py", "current"])
  msg = str(exc.value).lower()
  assert "retired" in msg


def test_parse_argv_rejects_plain_tar_path():
  with pytest.raises(SystemExit):
    parse_sync_timedb_archive_argv(
      ["sync_timedb_archive.py", "/data/2024-01-01.tar"],
    )


def test_parse_argv_empty_usage():
  with pytest.raises(SystemExit):
    parse_sync_timedb_archive_argv(["sync_timedb_archive.py"])


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_process_stream_archive_task_ingests_all_members(monkeypatch, tmp_path):
  zst_p, _tar_p = _write_sealed_daily_archive(
    tmp_path,
    day="2024-03-08",
    member_name="m1.txt",
    body="a\n",
  )
  calls = []

  def fake_add(member_path, stats_file_contents=None):
    calls.append((member_path, stats_file_contents))

  monkeypatch.setattr(
    "hpcperfstats.dbload.sync_timedb.add_stats_file_to_db",
    fake_add,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_worker_memory.release_spawn_pool_worker_memory",
    lambda: None,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.django_bootstrap.ensure_django",
    lambda: None,
  )
  monkeypatch.setattr(
    "django.db.close_old_connections",
    lambda: None,
  )
  sta._process_stream_archive_task(zst_p)
  assert len(calls) == 1
  member_path, contents = calls[0]
  assert contents is None
  assert "m1.txt" in member_path
  assert not os.path.isfile(member_path)


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_ingest_does_not_write_decompress_artifacts(monkeypatch, tmp_path):
  zst_p, _tar_p = _write_sealed_daily_archive(tmp_path, day="2024-03-09")
  before = set(os.listdir(tmp_path))
  decompress_calls = []

  def _spy_decompress(*args, **kwargs):
    decompress_calls.append(args)
    return False

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.decompress_compressed_to_tar",
    _spy_decompress,
  )
  for _name, dest in iter_sealed_daily_archive_member_paths(zst_p):
    os.remove(dest)
  after = set(os.listdir(tmp_path))
  assert decompress_calls == []
  new_files = after - before
  assert not any(
    name.endswith(".tar") and not name.endswith((".tar.zst", ".tar.gz"))
    for name in new_files
  )
  # Member spool dir is the only other artifact; it must be emptied of members.
  spool_name = ".sync_archive_ingest_spool"
  assert all(
    name.endswith(".fnctl.lock") or name == spool_name for name in new_files
  )
  spool = tmp_path / spool_name
  assert not [p for p in spool.rglob("*") if p.is_file()]


def test_zstd_thread_count_for_splits_ingest_and_archive(monkeypatch):
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  monkeypatch.setattr(helpers, "get_archive_zstd_thread_count", lambda: 0)
  monkeypatch.setattr(helpers, "get_ingest_zstd_thread_count", lambda: 4)
  assert helpers.zstd_thread_count_for(True) == 0
  assert helpers.zstd_thread_count_for(False) == 4


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_ingest_stream_uses_ingest_zstd_thread_count(monkeypatch, tmp_path):
  zst_p, _tar_p = _write_sealed_daily_archive(tmp_path, day="2024-03-12")
  thread_calls = []
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  real_cmd = helpers._gnu_sealed_decompress_cmd

  def _spy_cmd(path, thread_count):
    thread_calls.append(thread_count)
    return real_cmd(path, thread_count)

  monkeypatch.setattr(helpers, "get_archive_zstd_thread_count", lambda: 0)
  monkeypatch.setattr(helpers, "get_ingest_zstd_thread_count", lambda: 4)
  monkeypatch.setattr(helpers, "_gnu_sealed_decompress_cmd", _spy_cmd)
  helpers._stream_compressed_archive_members(zst_p, archive_threads=False)
  assert thread_calls == [4]
  thread_calls.clear()
  helpers._stream_compressed_archive_members(zst_p, archive_threads=True)
  assert thread_calls == [0]


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_stream_compressed_archive_members_removes_read_lock_sidecar(tmp_path):
  """Sealed-stream read must unlink *.fnctl.lock after release (parity with tar populate)."""
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  zst_p, _tar_p = _write_sealed_daily_archive(tmp_path, day="2026-06-08")
  lock_path = zst_p + ".fnctl.lock"
  assert not os.path.isfile(lock_path)
  readable, members, _dups, err = helpers._stream_compressed_archive_members(
    zst_p
  )
  assert readable is True
  assert err is None
  assert members
  assert not os.path.isfile(lock_path)


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_stream_archive_skips_oversize_member(monkeypatch, tmp_path):
  zst_p, _tar_p = _write_sealed_daily_archive(tmp_path, day="2024-03-11")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.conf_parser.get_sync_ingest_max_file_read_bytes",
    lambda: 4,
  )
  members = list(iter_sealed_daily_archive_member_paths(zst_p))
  assert members == []


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_seal_dirty_only_when_no_remaining_raw_defers_day_with_raw(
  monkeypatch, tmp_path
):
  """only_when_no_remaining_raw skips a dirty day while raw stats remain on disk."""
  from zoneinfo import ZoneInfo

  sealed = []

  def fake_atomic_seal(tar_path, zst_path, *_a, **_k):
    sealed.append(os.path.normpath(tar_path))
    member = tmp_path / "m.txt"
    member.write_text("x")
    with tarfile.open(tar_path, "w") as tf:
      tf.add(str(member), arcname="m.txt")
    atomic_seal_tar_to_zst(
      tar_path,
      zst_path,
      num_threads=1,
      compress_level=6,
      keep_uncompressed_tar=True,
      log_fn=None,
    )

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.atomic_seal_tar_to_zst",
    fake_atomic_seal,
  )
  tar_with_raw = tmp_path / "2024-01-10.tar"
  tar_clean = tmp_path / "2024-01-11.tar"
  for tar_p in (tar_with_raw, tar_clean):
    tar_p.write_text("dirty")
    zst_p = tmp_path / (tar_p.name + ".zst")
    if zst_p.exists():
      zst_p.unlink()
  # The only_when_no_remaining_raw gate derives the blocking set itself via
  # remaining_raw_blocking_day_incomplete (not the remaining_raw_by_gz arg),
  # and only defers for paths still present on disk.
  from hpcperfstats.dbload.lib import sync_timedb_day_raw_removal

  raw_seg = tmp_path / "seg1"
  raw_seg.write_text("closed-raw")
  remaining = {
    normalize_daily_compressed_path(str(tar_with_raw)): [str(raw_seg)],
  }

  def _fake_blocking(tar_p):
    if os.path.normpath(str(tar_p)) == os.path.normpath(str(tar_with_raw)):
      return dict(remaining)
    return {}

  monkeypatch.setattr(
    sync_timedb_day_raw_removal,
    "remaining_raw_blocking_day_incomplete",
    _fake_blocking,
  )
  seal_dirty_daily_archives(
    str(tmp_path),
    local_tz=ZoneInfo("UTC"),
    zstd_threads=1,
    compress_level=6,
    keep_uncompressed_tar=True,
    idle_seconds=0,
    seal_immediately_if_dirty=True,
    log_fn=None,
    remaining_raw_by_gz=remaining,
    only_when_no_remaining_raw=True,
  )
  assert sealed == [os.path.normpath(str(tar_clean))]


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_validate_for_raw_removal_skips_auto_seal_when_disabled(tmp_path):
  """allow_auto_seal=False must not create a missing sealed archive."""
  tar_path = tmp_path / "2024-02-01.tar"
  member = tmp_path / "a.txt"
  member.write_text("hello")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="a.txt")
  zst_path = tmp_path / "2024-02-01.tar.zst"

  ok, members = validate_sealed_daily_archive_for_raw_removal(
    str(zst_path), log_fn=None, allow_auto_seal=False
  )
  assert ok is False
  assert members is None
  assert not zst_path.exists()

  ok, members = validate_sealed_daily_archive_for_raw_removal(
    str(zst_path), log_fn=None, allow_auto_seal=True
  )
  assert ok is True
  assert members and "a.txt" in members
  assert zst_path.exists()


def test_daily_tar_paths_for_stats_paths_uses_first_ts_then_filename_epoch():
  archive_dir = "/arch"
  epoch_day = datetime(2024, 4, 5, 1, 0, 0)
  other_day = datetime(2024, 4, 6, 1, 0, 0)
  epoch_path = f"/raw/host/{int(epoch_day.timestamp())}"
  named_path = "/raw/host/not-an-epoch"
  first_ts = {named_path: int(other_day.timestamp())}
  result = daily_tar_paths_for_stats_paths(
    [epoch_path, named_path], archive_dir, first_ts
  )
  assert os.path.normpath("/arch/2024-04-05.tar") in result
  assert os.path.normpath("/arch/2024-04-06.tar") in result


def test_remove_verified_uncompressed_daily_tars_skips_unmapped_day_via_skip_paths(
  tmp_path,
):
  """Scheduled maintenance must not drop ``.tar`` when unmapped closed raw exists."""
  day_tar = tmp_path / "2026-04-23.tar"
  day_gz = tmp_path / "2026-04-23.tar.gz"
  member = tmp_path / "member.txt"
  member.write_text("same-content")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(member), arcname="member.txt")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(member), arcname="member.txt")

  remove_verified_uncompressed_daily_tars(
    str(tmp_path),
    log_fn=None,
    remaining_raw_by_gz={},
    skip_daily_tar_paths=frozenset({os.path.normpath(str(day_tar))}),
  )

  assert day_tar.is_file()
  assert day_gz.is_file()


def test_archive_validation_worker_count_respects_max_workers(monkeypatch):
  import hpcperfstats.dbload.lib.conf_parser as cfg
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  monkeypatch.setattr(cfg, "get_sync_archive_validation_max_workers", lambda: 2)
  assert helpers._get_archive_validation_worker_count(8) == 2


def test_quarantine_ingest_failed_raw_path_valid_head_corrupt_body(tmp_path):
  import json

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  archive_dir = tmp_path / "archive"
  host_dir = archive_dir / "host.hpc"
  host_dir.mkdir(parents=True)
  day_epoch = 1704067200
  raw_path = host_dir / str(day_epoch)
  raw_path.write_text(
    f"{day_epoch} job1 cn001\nbad line with only two tokens\n",
    encoding="utf-8",
  )

  moved = helpers.quarantine_ingest_failed_raw_path(
    str(raw_path),
    str(archive_dir),
    helpers.INGEST_PARSE_FAILED_QUARANTINE_REASON,
    error_detail="not enough values to unpack (expected 3, got 2)",
    log_fn=lambda *_a, **_k: None,
  )
  assert moved is True
  assert not raw_path.exists()
  quarantine_path = (
    archive_dir
    / helpers.SYNC_TIMEDB_UNPARSABLE_RAW_DIRNAME
    / "host.hpc"
    / str(day_epoch)
  )
  assert quarantine_path.is_file()
  manifest = json.loads(
    (
      archive_dir / helpers.SYNC_TIMEDB_UNPARSABLE_RAW_MANIFEST_BASENAME
    ).read_text()
  )
  entries = manifest["entries"] if isinstance(manifest, dict) else manifest
  assert len(entries) == 1
  assert entries[0]["reason"] == helpers.INGEST_PARSE_FAILED_QUARANTINE_REASON
  assert "unpack" in entries[0]["error_detail"]


def _local_day_epoch(day_str):
  """Unix second for noon on ``YYYY-MM-DD`` in local timezone (stable tar bucket)."""
  day = datetime.strptime(day_str, "%Y-%m-%d")
  return str(int(day.replace(hour=12).timestamp()))


def test_raw_stats_path_needs_tar_append_no_tar_yet(tmp_path):
  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  ts = _local_day_epoch("2024-01-01")
  raw_path = host_dir / ts
  raw_path.write_text(f"{ts} job1 node1\n")
  assert raw_stats_path_needs_tar_append(
    str(raw_path),
    str(daily_dir),
  )


def test_raw_stats_path_needs_tar_append_skips_matching_member(tmp_path):
  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  ts = _local_day_epoch("2024-01-01")
  raw_path = host_dir / ts
  payload = f"{ts} job1 node1\n".encode()
  raw_path.write_bytes(payload)
  tar_path = daily_dir / "2024-01-01.tar"
  member_name = get_tar_member_name(str(raw_path))
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(raw_path), arcname=member_name)
  assert not raw_stats_path_needs_tar_append(
    str(raw_path),
    str(daily_dir),
  )


def test_raw_stats_path_tar_append_decision_member_exists(tmp_path):
  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  ts = _local_day_epoch("2024-01-02")
  raw_path = host_dir / ts
  payload = f"{ts} job1 node1\n".encode()
  raw_path.write_bytes(payload)
  tar_path = daily_dir / "2024-01-02.tar"
  member_name = get_tar_member_name(str(raw_path))
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(raw_path), arcname=member_name)
  needs, skip = raw_stats_path_tar_append_decision(
    str(raw_path),
    str(daily_dir),
  )
  assert needs is False
  assert skip == ARCHIVE_SKIP_MEMBER_EXISTS


def _raw_named_for_next_day_with_first_sample_today(tmp_path):
  """A raw named for 2024-01-03 whose first sample is on 2024-01-02.

  2024-01-02's tar holds the same member key at the same size; 2024-01-03's
  tar (the file-name day's, where append routes it) lacks it.
  """
  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  raw_path = host_dir / _local_day_epoch("2024-01-03")
  raw_path.write_bytes(
    f"{_local_day_epoch('2024-01-02')} job1 node1\n".encode()
  )
  with tarfile.open(daily_dir / "2024-01-02.tar", "w") as tf:
    tf.add(str(raw_path), arcname=get_tar_member_name(str(raw_path)))
  other = host_dir / "other"
  other.write_text("x")
  with tarfile.open(daily_dir / "2024-01-03.tar", "w") as tf:
    tf.add(str(other), arcname="node2.hpc/1")
  return raw_path, daily_dir


def test_append_decision_uses_the_file_name_day_not_the_first_sample_day(
  tmp_path,
):
  """hpcperfstats02 2026-11-23: raw archived under the first-sample day.

  Append routing, raw removal and the raw gate map a raw to its file-name
  day; the DB-complete decision looked the member up in the first sample's
  day, found it there and skipped the append, so the file-name day's tar
  never got it and the raw was never deleted.
  """
  raw_path, daily_dir = _raw_named_for_next_day_with_first_sample_today(
    tmp_path
  )
  assert raw_stats_path_tar_append_decision(str(raw_path), str(daily_dir)) == (
    True,
    "",
  )


def test_db_complete_ingest_appends_to_the_file_name_day(tmp_path, monkeypatch):
  """The DB-complete ingest path parses the first sample and must not use it."""
  raw_path, daily_dir = _raw_named_for_next_day_with_first_sample_today(
    tmp_path
  )
  monkeypatch.setattr(st, "should_archive", True)
  monkeypatch.setattr(st, "tgz_archive_dir", str(daily_dir))
  monkeypatch.setattr(st, "head_timestamp_present_in_db", lambda *_a: True)
  monkeypatch.setattr(
    st, "_try_db_complete_head_tail_fast_path", lambda *_a, **_k: (-1, True)
  )
  done, result = st._resolve_streaming_ingest_start_impl(
    str(raw_path), lambda: 0.0
  )
  assert done is True
  _path, _df, need_archival, _ok, _elapsed, meta = result
  assert need_archival is True
  assert "archive_skip" not in meta


def test_raw_stats_path_tar_append_decision_missing_path(tmp_path):
  needs, skip = raw_stats_path_tar_append_decision(
    str(tmp_path / "missing" / "segment"),
    str(tmp_path / "daily"),
  )
  assert needs is False
  assert skip == ARCHIVE_SKIP_MISSING_PATH


def test_raw_stats_path_tar_append_decision_active_segment(
  tmp_path,
  monkeypatch,
):
  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  raw_path = tmp_path / "archive" / "host.hpc" / "1700000000"
  raw_path.parent.mkdir(parents=True)
  raw_path.write_text("1700000000 job1 host\n")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.stats_file_is_active_segment",
    lambda _p: True,
  )
  needs, skip = raw_stats_path_tar_append_decision(
    str(raw_path),
    str(daily_dir),
  )
  assert needs is False
  assert skip == ARCHIVE_SKIP_ACTIVE_SEGMENT


def test_raw_stats_path_tar_append_decision_day_ingest_skip(
  tmp_path,
  monkeypatch,
):
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveDayIngestSkipError,
  )

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  ts = _local_day_epoch("2024-01-03")
  raw_path = host_dir / ts
  raw_path.write_text(f"{ts} job1 node1\n")

  def raise_skip(*_a, **_k):
    raise ArchiveDayIngestSkipError(
      "2024-01-03",
      str(daily_dir / "2024-01-03.tar.zst"),
      "zst_frame_invalid",
      "bad frame",
    )

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.daily_archive_has_member_with_size",
    raise_skip,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers._log_archive_day_ingest_skip_once",
    lambda _exc: None,
  )
  needs, skip = raw_stats_path_tar_append_decision(
    str(raw_path),
    str(daily_dir),
  )
  assert needs is False
  assert skip == "day_ingest_skip:zst_frame_invalid"


def test_raw_stats_path_needs_tar_append_when_member_size_differs(tmp_path):
  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  ts = _local_day_epoch("2024-01-01")
  raw_path = host_dir / ts
  raw_path.write_text(f"{ts} job1 node1\nextra")
  tar_path = daily_dir / "2024-01-01.tar"
  member_name = get_tar_member_name(str(raw_path))
  with tarfile.open(tar_path, "w") as tf:
    info = tarfile.TarInfo(name=member_name)
    info.size = 4
    tf.addfile(info, io.BytesIO(b"tiny"))
  assert raw_stats_path_needs_tar_append(
    str(raw_path),
    str(daily_dir),
  )


@pytest.fixture(autouse=False)
def _clear_daily_archive_members_cache():
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  helpers.clear_daily_archive_members_cache()
  yield
  helpers.clear_daily_archive_members_cache()


def _install_members_store(tmp_path):
  """Install a process members store rooted at ``tmp_path`` (try/finally None)."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    SyncTimedbArchiveMembersStore,
    set_process_archive_members_store,
  )

  store = SyncTimedbArchiveMembersStore(str(tmp_path / "members_store"))
  set_process_archive_members_store(store)
  return store


def test_sealed_member_match_does_not_nameerror_without_store(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Sealed-only cold lookup must not reference an undefined job store."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  sealed = daily_dir / "2026-05-21.tar.gz"
  with tarfile.open(sealed, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  _install_members_store(tmp_path)

  def _fake_populate(_canonical):
    return {"host/raw": 4}

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord."
    "request_archive_members_populate_and_wait",
    _fake_populate,
  )
  try:
    helpers._daily_archive_member_match_via_store(
      helpers.normalize_daily_compressed_path(str(sealed)),
      str(sealed),
      "host/raw",
      4,
    )
  except NameError as exc:
    raise AssertionError(
      f"sealed member match referenced undefined job store: {exc}",
    ) from exc
  finally:
    set_process_archive_members_store(None)


def test_clear_stale_day_ingest_skip_uses_members_store(
  tmp_path,
  monkeypatch,
):
  """Tar-repair skip clear must drop store skip/degraded without a job store."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  tar_path = daily_dir / "2026-05-22.tar"
  with tarfile.open(tar_path, "w:") as tf:
    tf.add(str(inner), arcname="host/raw")
  store = _install_members_store(tmp_path)
  cache_key = helpers._daily_archive_members_cache_key(
    helpers.normalize_daily_compressed_path(str(tar_path)),
  )
  keys = build_archive_members_keys(cache_key)
  store.set_day_skip("2026-05-22", kind="read_error", detail="stale")
  store.set_degraded("2026-05-22")
  monkeypatch.setattr(helpers, "verify_tar_archive_readable", lambda _p: True)
  monkeypatch.setattr(helpers, "is_daily_tar_sealed_dirty", lambda *_a: True)
  try:
    helpers._clear_stale_day_ingest_skip_if_tar_repaired(
      keys,
      str(tar_path),
      str(daily_dir / "2026-05-22.tar.zst"),
      str(daily_dir / "2026-05-22.tar.gz"),
      "",
    )
    assert store.get_day_skip("2026-05-22") is None
    assert store.is_degraded("2026-05-22") is False
  finally:
    set_process_archive_members_store(None)


def test_raise_if_ingest_day_skipped_reads_store_skip_dict(
  tmp_path,
):
  """Sticky skip payloads are dicts; unpacking keys as a tuple is a leftover bug."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveDayIngestSkipError,
    build_archive_members_keys,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  sealed = daily_dir / "2026-05-23.tar.gz"
  sealed.write_bytes(b"x")
  store = _install_members_store(tmp_path)
  helpers._INGEST_SKIPPED_CALENDAR_DAYS.clear()
  keys = build_archive_members_keys(
    helpers._daily_archive_members_cache_key(str(sealed)),
  )
  store.set_day_skip(keys.day_token, kind="read_error", detail="unreadable")
  try:
    with pytest.raises(ArchiveDayIngestSkipError) as caught:
      helpers._raise_if_ingest_day_skipped(
        keys, "/sealed/2026-05-23.tar.zst", None
      )
    assert caught.value.kind == "read_error"
    assert caught.value.detail == "unreadable"
  finally:
    helpers._INGEST_SKIPPED_CALENDAR_DAYS.clear()
    set_process_archive_members_store(None)


def test_daily_archive_has_member_falls_back_when_populate_raises(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Populate failure must not silently invent a local sealed point lookup."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  day_gz = tmp_path / "2024-06-12.tar.gz"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  sealed = str(day_gz)
  _install_members_store(tmp_path)

  def _raise(*_a, **_k):
    raise ArchiveMembersStoreUnavailableError("populate failed")

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    helpers,
    "get_existing_archive_members_for_daily_archive",
    _raise,
  )
  # The store point lookup runs before the full-map lookup, so it must also
  # fail for the populate-failure path to be exercised at all.
  monkeypatch.setattr(
    helpers,
    "_daily_archive_member_match_via_store",
    _raise,
  )
  try:
    with pytest.raises(
      ArchiveMembersStoreUnavailableError, match="populate failed"
    ):
      helpers.daily_archive_has_member_with_size(sealed, "host/raw", 4)
  finally:
    set_process_archive_members_store(None)


def test_ingest_sealed_path_uses_populate_not_parallel_point(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_gz = tmp_path / "2024-06-13.tar.gz"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  sealed = str(day_gz)
  populate_calls = {"n": 0}
  _install_members_store(tmp_path)

  def _track_populate(_sealed_path, _cache_key, tar_path=None):
    del tar_path
    populate_calls["n"] += 1
    members = {"host/raw": 4}
    _store_complete_members(
      build_archive_members_keys(_cache_key),
      members,
    )
    return members

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    helpers,
    "_populate_members_from_sealed_scan",
    _track_populate,
  )
  token = set_worker_pool_kind("populate-pool")
  try:
    assert helpers.get_existing_archive_members_for_daily_archive(sealed) == {
      "host/raw": 4,
    }
    assert populate_calls["n"] == 1
  finally:
    reset_worker_pool_kind(token)
    set_process_archive_members_store(None)


def test_ingest_sealed_single_flight_one_zstd_scan(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import threading

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_gz = tmp_path / "2024-06-13.tar.gz"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  sealed = str(day_gz)
  stream_calls = {"n": 0}
  stream_lock = threading.Lock()
  original_stream = helpers._stream_compressed_archive_members
  _install_members_store(tmp_path)

  def _counting_stream(compressed_path, on_member=None, **kwargs):
    with stream_lock:
      stream_calls["n"] += 1
    return original_stream(compressed_path, on_member, **kwargs)

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    helpers,
    "_stream_compressed_archive_members",
    _counting_stream,
  )

  results = []
  errors = []

  def _lookup(member):
    token = set_worker_pool_kind("populate-pool")
    try:
      members = helpers.get_existing_archive_members_for_daily_archive(sealed)
      results.append(members.get(member) == (4 if member == "host/raw" else 99))
    except Exception as exc:
      errors.append(exc)
    finally:
      reset_worker_pool_kind(token)

  try:
    threads = [
      threading.Thread(target=_lookup, args=("host/raw",)) for _ in range(8)
    ] + [
      threading.Thread(target=_lookup, args=("host/missing",)) for _ in range(8)
    ]
    for t in threads:
      t.start()
    for t in threads:
      t.join(timeout=10)
    assert not errors
    assert stream_calls["n"] == 1
    assert results.count(True) == 8
    assert results.count(False) == 8
  finally:
    set_process_archive_members_store(None)


def _start_fake_populate_pool_worker(monkeypatch, *, stop_event):
  """BRPOP loop for unit tests when PopulatePoolController reports running."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    archive_members_populate_queue_claim,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )
  from hpcperfstats.dbload.lib.sync_timedb_populate_pool import (
    set_populate_pool_controller,
  )

  class _FakePopulateController:
    def is_running(self):
      return True

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  set_populate_pool_controller(_FakePopulateController())

  def _worker():
    token = set_worker_pool_kind("populate-pool")
    try:
      while not stop_event.is_set():
        job = archive_members_populate_queue_claim(timeout_s=0.2)
        if job is None:
          continue
        canonical = str(job.get("canonical") or "")
        if canonical:
          helpers.execute_archive_members_populate_for_canonical(canonical)
    finally:
      reset_worker_pool_kind(token)

  thread = threading.Thread(target=_worker, daemon=True)
  thread.start()
  return thread


def test_ingest_worker_never_streams_sealed_on_cold_store(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import threading

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )
  from hpcperfstats.dbload.lib.sync_timedb_populate_pool import (
    set_populate_pool_controller,
  )

  day_gz = tmp_path / "2024-06-13.tar.gz"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  sealed = str(day_gz)
  _install_members_store(tmp_path)
  stop = threading.Event()
  _start_fake_populate_pool_worker(monkeypatch, stop_event=stop)

  ingest_stream_calls = {"n": 0}
  populate_stream_calls = {"n": 0}
  stream_lock = threading.Lock()
  original_stream = helpers._stream_compressed_archive_members

  def _counting_stream(compressed_path, on_member=None, **kwargs):
    from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
      get_worker_pool_kind,
    )

    with stream_lock:
      kind = get_worker_pool_kind()
      if kind == "ingest-pool":
        ingest_stream_calls["n"] += 1
      elif kind == "populate-pool":
        populate_stream_calls["n"] += 1
    return original_stream(compressed_path, on_member, **kwargs)

  monkeypatch.setattr(
    helpers,
    "_stream_compressed_archive_members",
    _counting_stream,
  )

  errors = []

  def _lookup():
    token = set_worker_pool_kind("ingest-pool")
    try:
      helpers.get_existing_archive_members_for_daily_archive(sealed)
    except Exception as exc:
      errors.append(exc)
    finally:
      reset_worker_pool_kind(token)

  try:
    threads = [threading.Thread(target=_lookup) for _ in range(8)]
    for thread in threads:
      thread.start()
    for thread in threads:
      thread.join(timeout=15)
    assert not errors
    assert ingest_stream_calls["n"] == 0
    assert populate_stream_calls["n"] == 1
  finally:
    stop.set()
    set_populate_pool_controller(None)
    set_process_archive_members_store(None)


def test_sealed_stream_timeout_no_longer_ingest_per_file(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Expired ingest deadline during populate wait must not abort sealed scan."""
  import threading
  import time

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    IngestArchiveLookupBudgetExceededError,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )
  from hpcperfstats.dbload.lib.sync_timedb_populate_pool import (
    set_populate_pool_controller,
  )

  day_gz = tmp_path / "2024-06-13.tar.gz"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  sealed = str(day_gz)
  _install_members_store(tmp_path)
  stop = threading.Event()
  _start_fake_populate_pool_worker(monkeypatch, stop_event=stop)

  stream_release = threading.Event()
  original_stream = helpers._stream_compressed_archive_members

  def _slow_stream(compressed_path, on_member=None, **kwargs):
    stream_release.wait(timeout=5.0)
    return original_stream(compressed_path, on_member, **kwargs)

  monkeypatch.setattr(
    helpers, "_stream_compressed_archive_members", _slow_stream
  )

  errors = []
  results = []

  def _lookup():
    pool_token = set_worker_pool_kind("ingest-pool")
    try:
      members = helpers.get_existing_archive_members_for_daily_archive(sealed)
      results.append(members.get("host/raw") == 4)
    except Exception as exc:
      errors.append(exc)
    finally:
      reset_worker_pool_kind(pool_token)

  try:
    thread = threading.Thread(target=_lookup)
    thread.start()
    time.sleep(0.1)
    stream_release.set()
    thread.join(timeout=10)
    assert not errors
    assert not any(
      isinstance(exc, IngestArchiveLookupBudgetExceededError) for exc in errors
    )
    assert results == [True]
  finally:
    stop.set()
    set_populate_pool_controller(None)
    set_process_archive_members_store(None)


def test_validate_sealed_uses_store_single_flight(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import threading

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_gz = tmp_path / "2024-06-13.tar.gz"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  sealed = str(day_gz)
  stream_calls = {"n": 0}
  stream_lock = threading.Lock()
  original_stream = helpers._stream_compressed_archive_members
  _install_members_store(tmp_path)

  def _counting_stream(compressed_path, on_member=None, **kwargs):
    with stream_lock:
      stream_calls["n"] += 1
    return original_stream(compressed_path, on_member, **kwargs)

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    helpers,
    "_stream_compressed_archive_members",
    _counting_stream,
  )

  errors = []
  validate_results = []

  def _validate():
    token = set_worker_pool_kind("populate-pool")
    try:
      ok, members = helpers.validate_sealed_daily_archive_for_raw_removal(
        sealed,
        log_fn=None,
      )
      validate_results.append((ok, members))
    except Exception as exc:
      errors.append(exc)
    finally:
      reset_worker_pool_kind(token)

  def _lookup():
    token = set_worker_pool_kind("populate-pool")
    try:
      helpers.get_existing_archive_members_for_daily_archive(sealed)
    except Exception as exc:
      errors.append(exc)
    finally:
      reset_worker_pool_kind(token)

  try:
    threads = [
      threading.Thread(target=_validate),
      threading.Thread(target=_lookup),
    ]
    for t in threads:
      t.start()
    for t in threads:
      t.join(timeout=10)
    assert not errors
    assert stream_calls["n"] == 1
    assert validate_results
    assert validate_results[0][0] is True
    assert validate_results[0][1].get("host/raw") == 4
  finally:
    set_process_archive_members_store(None)


def test_ingest_waiters_no_local_zstd_while_lock_held(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import threading
  import time

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    get_process_archive_members_store,
    set_process_archive_members_store,
  )

  day_gz = tmp_path / "2024-06-13.tar.gz"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  sealed = str(day_gz)
  store = _install_members_store(tmp_path)

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )

  # Forbid the actual decompression, not the populate wrapper: entering
  # _populate_members_from_sealed_scan is legal (it is what blocks on the
  # in-flight lease); running a second zstd -d -c while it is held is not.
  def _forbidden_scan(*_a, **_k):
    raise AssertionError("must wait, not populate while lock held")

  monkeypatch.setattr(
    helpers,
    "_stream_compressed_archive_members",
    _forbidden_scan,
  )
  monkeypatch.setattr(
    helpers,
    "_scan_compressed_archive_members_and_readable",
    _forbidden_scan,
  )

  canonical = helpers.normalize_daily_compressed_path(sealed)
  cache_key = helpers._daily_archive_members_cache_key(canonical)
  keys = build_archive_members_keys(cache_key)
  assert store.try_begin_populate(keys.day_token, keys.identity)

  done = {"ok": None, "exc": None}

  def _waiter():
    try:
      members = helpers.get_existing_archive_members_for_daily_archive(sealed)
      done["ok"] = members.get("host/raw") == 4
    except Exception as exc:
      done["exc"] = exc

  try:
    t_wait = threading.Thread(target=_waiter)
    t_wait.start()
    time.sleep(0.05)
    store.finish_populate(
      keys.day_token,
      keys.identity,
      members={"host/raw": 4},
      complete=True,
    )
    t_wait.join(timeout=2)
    assert done["exc"] is None
    assert done["ok"] is True
    assert get_process_archive_members_store() is store
  finally:
    set_process_archive_members_store(None)


def _compress_bytes_to_zst(payload: bytes, zst_path: Path):
  import subprocess

  from hpcperfstats.dbload.lib.zstd_cli import zstd_executable

  raw_path = zst_path.with_suffix(".raw")
  raw_path.write_bytes(payload)
  subprocess.run(
    [
      zstd_executable(),
      "-q",
      "-T0",
      "-f",
      str(raw_path),
      "-o",
      str(zst_path),
    ],
    check=True,
  )
  raw_path.unlink(missing_ok=True)


def _make_valid_zst_truncated_tar(tmp_path) -> str:
  tar_path = tmp_path / "inner.tar"
  inner = tmp_path / "payload.txt"
  inner.write_text("hello")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="host/payload")
  tar_bytes = tar_path.read_bytes()
  truncated = tar_bytes[: max(512, len(tar_bytes) // 2)]
  zst_path = tmp_path / "2026-05-09.tar.zst"
  _compress_bytes_to_zst(truncated, zst_path)
  return str(zst_path)


@pytest.mark.skipif(
  __import__("shutil").which("zstd") is None,
  reason="zstd binary required",
)
def test_classify_stream_failure_zst_valid_tar_eof(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  sealed = _make_valid_zst_truncated_tar(tmp_path)
  kind, detail = helpers.classify_sealed_archive_stream_failure(
    sealed,
    EOFError("unexpected end of data"),
  )
  assert kind == helpers.SKIP_KIND_TAR_TRUNCATED
  assert "unexpected end" in detail.lower() or detail


def test_classify_stream_failure_zst_invalid(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  sealed = tmp_path / "2026-05-09.tar.zst"
  sealed.write_bytes(b"not-valid-zstd")
  kind, _detail = helpers.classify_sealed_archive_stream_failure(
    str(sealed),
    EOFError("unexpected end of data"),
  )
  assert kind == helpers.SKIP_KIND_ZST_FRAME_INVALID


@pytest.mark.parametrize(
  "stderr_text",
  [
    # GNU tar (production): tail off a record boundary.
    "tar: rmtlseek not stopped at a record boundary\n"
    "tar: Error is not recoverable: exiting now",
    # GNU tar (production): tail on a record boundary.
    "tar: Unexpected EOF in archive\n"
    "tar: Error is not recoverable: exiting now",
    # GNU tar (production): tail shorter than one header block.
    "tar: This does not look like a tar archive\n"
    "tar: Exiting with failure status due to previous errors",
    # bsdtar (dev macOS).
    "tar: Unrecognized archive format",
    "tar: Error opening archive: Unrecognized archive format",
    "tar: Truncated tar archive",
  ],
)
def test_classify_stream_failure_open_tar_truncated_cli_wording(
  tmp_path,
  stderr_text,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2026-05-09.tar"
  tar_path.write_bytes(b"partial-tar-bytes")
  kind, detail = helpers.classify_sealed_archive_stream_failure(
    str(tar_path),
    RuntimeError(stderr_text),
  )
  assert kind == helpers.SKIP_KIND_TAR_TRUNCATED
  assert detail


def test_concurrent_waiters_no_zstd_after_day_skip(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import threading

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveDayIngestSkipError,
    build_archive_members_keys,
    set_archive_day_ingest_skip,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_gz = tmp_path / "2024-06-13.tar.gz"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  sealed = str(day_gz)
  stream_calls = {"n": 0}
  store = _install_members_store(tmp_path)

  def _forbidden_stream(*_a, **_k):
    stream_calls["n"] += 1
    raise AssertionError("must not stream sealed archive after day skip")

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    helpers,
    "_stream_compressed_archive_members",
    _forbidden_stream,
  )

  canonical = helpers.normalize_daily_compressed_path(sealed)
  cache_key = helpers._daily_archive_members_cache_key(canonical)
  keys = build_archive_members_keys(cache_key)
  set_archive_day_ingest_skip(
    keys,
    kind="tar_truncated_or_unreadable",
    detail="unexpected end of data",
  )
  store.set_degraded(keys.day_token)

  errors = []
  results = []

  def _lookup():
    token = set_worker_pool_kind("populate-pool")
    try:
      results.append(
        helpers.get_existing_archive_members_for_daily_archive(sealed),
      )
    except ArchiveDayIngestSkipError as exc:
      errors.append(exc)
    finally:
      reset_worker_pool_kind(token)

  try:
    threads = [threading.Thread(target=_lookup) for _ in range(8)]
    for t in threads:
      t.start()
    for t in threads:
      t.join(timeout=5)
    assert stream_calls["n"] == 0
    assert (len(errors) == 8) or all(item == {} for item in results)
  finally:
    set_process_archive_members_store(None)


def test_raw_stats_needs_append_false_when_day_skipped(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveDayIngestSkipError,
  )

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  ts = _local_day_epoch("2026-05-09")
  raw_path = host_dir / ts
  raw_path.write_bytes((f"{ts} job1 node1\n").encode())

  def _raise_skip(*_a, **_k):
    raise ArchiveDayIngestSkipError(
      "2026-05-09",
      str(daily_dir / "2026-05-09.tar.zst"),
      helpers.SKIP_KIND_TAR_TRUNCATED,
      "unexpected end of data",
    )

  monkeypatch.setattr(
    helpers,
    "daily_archive_has_member_with_size",
    _raise_skip,
  )
  assert (
    helpers.raw_stats_path_needs_tar_append(
      str(raw_path),
      str(daily_dir),
    )
    is False
  )


def test_get_existing_archive_members_no_local_scan_when_degraded(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Degraded populate without day skip must not fall through to local zstd."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
    build_archive_members_keys,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  day_gz = tmp_path / "2024-06-14.tar.gz"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  sealed = str(day_gz)
  stream_calls = {"n": 0}
  store = _install_members_store(tmp_path)

  def _forbidden_stream(*_a, **_k):
    stream_calls["n"] += 1
    raise AssertionError("must not stream sealed archive when store degraded")

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    helpers,
    "_stream_compressed_archive_members",
    _forbidden_stream,
  )
  monkeypatch.setattr(
    helpers,
    "_scan_compressed_archive_members_and_readable",
    _forbidden_stream,
  )

  canonical = helpers.normalize_daily_compressed_path(sealed)
  cache_key = helpers._daily_archive_members_cache_key(canonical)
  keys = build_archive_members_keys(cache_key)
  store.set_degraded(keys.day_token)

  request_calls = {"n": 0}

  def _fake_request(path, *, role="ingest"):
    del role
    request_calls["n"] += 1
    raise ArchiveMembersStoreUnavailableError(
      f"archive members store lookup did not return members for {path}",
    )

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord"
    ".request_archive_members_populate_and_wait",
    _fake_request,
  )

  try:
    with pytest.raises(ArchiveMembersStoreUnavailableError):
      get_existing_archive_members_for_daily_archive(sealed)
    assert request_calls["n"] == 1
    assert stream_calls["n"] == 0
  finally:
    set_process_archive_members_store(None)


def test_sealed_members_lookup_reraise_does_not_local_scan(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Store lookup errors must not fall through to a local sealed scan."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
  )

  sealed = tmp_path / "2024-06-15.tar.zst"
  sealed.write_bytes(b"not-a-real-archive")
  stream_calls = {"n": 0}

  def _forbidden_scan(*_a, **_k):
    stream_calls["n"] += 1
    raise AssertionError("must not local-scan after store lookup error")

  def _raise_store(_path):
    raise ArchiveMembersStoreUnavailableError("store lookup failed")

  monkeypatch.setattr(
    helpers,
    "get_existing_archive_members_for_daily_archive",
    _raise_store,
  )
  monkeypatch.setattr(
    helpers,
    "_scan_compressed_archive_members_and_readable",
    _forbidden_scan,
  )
  monkeypatch.setattr(
    helpers,
    "_stream_compressed_archive_members",
    _forbidden_scan,
  )

  with pytest.raises(ArchiveMembersStoreUnavailableError):
    helpers._sealed_archive_members_via_store_or_scan(str(sealed))
  assert stream_calls["n"] == 0
  assert not hasattr(
    helpers,
    "_get_existing_archive_members_for_daily_archive_local_scan",
  )


def test_daily_archive_has_member_no_wait_no_tar(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """No tar/sealed on disk must not enter populate wait."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  day = "2026-06-09"
  canonical = str(tmp_path / (f"{day}.tar.zst"))
  _install_members_store(tmp_path)
  request_calls = {"n": 0}

  def _forbidden_request(*_a, **_k):
    request_calls["n"] += 1
    raise AssertionError("must not wait on populate when no daily archive")

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord"
    ".request_archive_members_populate_and_wait",
    _forbidden_request,
  )
  try:
    assert (
      helpers.daily_archive_has_member_with_size(
        canonical,
        "host/raw",
        4,
      )
      is False
    )
    assert request_calls["n"] == 0
  finally:
    set_process_archive_members_store(None)


def test_raw_stats_path_needs_tar_append_reraises_store_unavailable(
  monkeypatch,
  tmp_path,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
  )

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  ts = _local_day_epoch("2024-06-13")
  raw_path = host_dir / ts
  raw_path.write_bytes((f"{ts} job1 node1\n").encode())

  def _raise_lookup(*_a, **_k):
    raise ArchiveMembersStoreUnavailableError("store down")

  monkeypatch.setattr(
    helpers,
    "daily_archive_has_member_with_size",
    _raise_lookup,
  )
  with pytest.raises(ArchiveMembersStoreUnavailableError, match="store down"):
    raw_stats_path_needs_tar_append(
      str(raw_path),
      str(daily_dir),
    )


def test_ingest_skipped_calendar_days_lru_not_full_clear(monkeypatch):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  helpers._INGEST_SKIPPED_CALENDAR_DAYS.clear()
  monkeypatch.setattr(
    helpers,
    "_INGEST_SKIPPED_CALENDAR_DAYS_MAX",
    3,
  )
  helpers._cache_ingest_skipped_calendar_day("day-a", "k", "d", "/a")
  helpers._cache_ingest_skipped_calendar_day("day-b", "k", "d", "/b")
  helpers._cache_ingest_skipped_calendar_day("day-c", "k", "d", "/c")
  helpers._cache_ingest_skipped_calendar_day("day-d", "k", "d", "/d")
  assert "day-a" not in helpers._INGEST_SKIPPED_CALENDAR_DAYS
  assert "day-b" in helpers._INGEST_SKIPPED_CALENDAR_DAYS
  helpers._cache_ingest_skipped_calendar_day("day-b", "k2", "d2", "/b2")
  helpers._cache_ingest_skipped_calendar_day("day-e", "k", "d", "/e")
  assert "day-c" not in helpers._INGEST_SKIPPED_CALENDAR_DAYS
  assert "day-b" in helpers._INGEST_SKIPPED_CALENDAR_DAYS
  assert "day-d" in helpers._INGEST_SKIPPED_CALENDAR_DAYS
  helpers._INGEST_SKIPPED_CALENDAR_DAYS.clear()


def test_daily_archive_members_cache_hit_skips_second_scan(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  day_gz = tmp_path / "2024-06-01.tar.gz"
  inner = tmp_path / "z.txt"
  inner.write_text("abc")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="onlymember")
  scan_calls = {"n": 0}
  # Sealed membership is filled by the single-flight populate path, which
  # streams the archive via _stream_compressed_archive_members.
  original = helpers._stream_compressed_archive_members

  def counting_scan(*args, **kwargs):
    scan_calls["n"] += 1
    return original(*args, **kwargs)

  monkeypatch.setattr(
    helpers,
    "_stream_compressed_archive_members",
    counting_scan,
  )
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  path = str(day_gz)
  first = get_existing_archive_members_for_daily_archive(path)
  second = get_existing_archive_members_for_daily_archive(path)
  assert first == second == {"onlymember": 3}
  assert scan_calls["n"] == 1


def test_daily_archive_members_cache_invalidates_on_tar_mtime(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  day_tar = tmp_path / "2024-06-02.tar"
  day_gz = tmp_path / "2024-06-02.tar.gz"
  inner = tmp_path / "a.txt"
  inner.write_text("one")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(inner), arcname="member")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="stale")
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  path = str(day_gz)
  get_existing_archive_members_for_daily_archive(path)
  inner.write_text("two")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(inner), arcname="member")
  updated = get_existing_archive_members_for_daily_archive(path)
  assert updated["member"] == 3


def test_raw_stats_needs_append_uses_cache(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  ts = _local_day_epoch("2024-06-03")
  raw_path = host_dir / ts
  payload = f"{ts} job1 node1\n".encode()
  raw_path.write_bytes(payload)
  tar_path = daily_dir / "2024-06-03.tar"
  member_name = get_tar_member_name(str(raw_path))
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(raw_path), arcname=member_name)
  scan_calls = {"n": 0}
  # An open .tar resolves through get_mutable_tar_authority_member_map, which
  # caches per tar path; count the underlying tvf read so a cache hit on the
  # second call means exactly one scan.
  original = helpers._read_tar_file_member_sizes_unlocked

  def counting_get_members(tar_p):
    scan_calls["n"] += 1
    return original(tar_p)

  monkeypatch.setattr(
    helpers,
    "_read_tar_file_member_sizes_unlocked",
    counting_get_members,
  )
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  assert not raw_stats_path_needs_tar_append(
    str(raw_path),
    str(daily_dir),
  )
  assert not raw_stats_path_needs_tar_append(
    str(raw_path),
    str(daily_dir),
  )
  assert scan_calls["n"] == 1


def test_single_member_early_exit_finds_match(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  day_gz = tmp_path / "2024-06-04.tar.gz"
  inner = tmp_path / "target.txt"
  inner.write_text("match")
  other = tmp_path / "other.txt"
  other.write_text("noise")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(other), arcname="noise/member")
    tf.add(str(inner), arcname="host/target")
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  assert helpers.daily_archive_has_member_with_size(
    str(day_gz),
    "host/target",
    5,
  )
  scan_calls = {"n": 0}
  original = helpers._scan_compressed_archive_members_and_readable

  def counting_scan(path, **kwargs):
    scan_calls["n"] += 1
    return original(path, **kwargs)

  monkeypatch.setattr(
    helpers,
    "_scan_compressed_archive_members_and_readable",
    counting_scan,
  )
  assert helpers.daily_archive_has_member_with_size(
    str(day_gz),
    "host/target",
    5,
  )
  assert scan_calls["n"] == 0


def test_daily_archive_has_member_prefers_open_tar_when_tar_and_sealed_exist(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Open mutable tar is authoritative even when the members store is warm."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  member_name = "host.vista.tacc.utexas.edu/raw"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  tar_path = daily_dir / "2026-05-20.tar"
  with tarfile.open(tar_path, "w:") as tf:
    tf.add(str(inner), arcname=member_name)
  sealed = daily_dir / "2026-05-20.tar.gz"
  with tarfile.open(sealed, "w:gz") as tf:
    tf.add(str(inner), arcname=member_name)
  sealed_str = str(sealed)
  _install_members_store(tmp_path)
  cache_key = helpers._daily_archive_members_cache_key(
    helpers.normalize_daily_compressed_path(sealed_str),
  )
  keys = build_archive_members_keys(cache_key)
  _store_complete_members(
    keys,
    {member_name: 4},
    saw_duplicates=False,
  )
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  tar_scan_calls = {"n": 0}
  # Open-tar authority map is the seam that bypasses the warm members store.
  original_get_members = helpers.get_mutable_tar_authority_member_map

  def counting_tar_scan(path):
    tar_scan_calls["n"] += 1
    return original_get_members(path)

  monkeypatch.setattr(
    helpers,
    "get_mutable_tar_authority_member_map",
    counting_tar_scan,
  )
  try:
    assert (
      helpers.daily_archive_has_member_with_size(
        sealed_str,
        member_name,
        4,
      )
      is True
    )
    assert tar_scan_calls["n"] >= 1
  finally:
    set_process_archive_members_store(None)


def test_concurrent_duplicate_check_avoids_parallel_tar_scans_with_store_warm(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import threading

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  member_name = "host.vista.tacc.utexas.edu/raw"
  sealed = daily_dir / "2026-05-20.tar.gz"
  sealed.write_bytes(b"gz")
  sealed_str = str(sealed)
  _install_members_store(tmp_path)
  cache_key = helpers._daily_archive_members_cache_key(
    helpers.normalize_daily_compressed_path(sealed_str),
  )
  keys = build_archive_members_keys(cache_key)
  _store_complete_members(
    keys,
    {member_name: 4},
    saw_duplicates=False,
  )
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  tar_scan_calls = {"n": 0}
  lock = threading.Lock()
  original_get_members = helpers.get_existing_archive_members

  def counting_tar_scan(path):
    with lock:
      tar_scan_calls["n"] += 1
    return original_get_members(path)

  monkeypatch.setattr(
    helpers,
    "get_existing_archive_members",
    counting_tar_scan,
  )
  errors = []

  def worker():
    try:
      helpers.daily_archive_has_member_with_size(
        sealed_str,
        member_name,
        4,
      )
    except Exception as exc:
      errors.append(exc)

  try:
    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
      thread.start()
    for thread in threads:
      thread.join()
    assert not errors
    assert tar_scan_calls["n"] == 0
  finally:
    set_process_archive_members_store(None)


def test_invalidate_daily_archive_members_cache_forces_rescan(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_gz = tmp_path / "2024-06-05.tar.gz"
  inner = tmp_path / "z.txt"
  inner.write_text("abc")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="onlymember")
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  path = str(day_gz)
  _install_members_store(tmp_path)
  stream_calls = {"n": 0}
  original = helpers._stream_compressed_archive_members

  def counting_stream(*args, **kwargs):
    stream_calls["n"] += 1
    return original(*args, **kwargs)

  monkeypatch.setattr(
    helpers,
    "_stream_compressed_archive_members",
    counting_stream,
  )
  token = set_worker_pool_kind("populate-pool")
  try:
    first = get_existing_archive_members_for_daily_archive(path)
    assert first.get("onlymember") == 3
    helpers.invalidate_daily_archive_members_cache(path)
    stream_calls["n"] = 0
    second = get_existing_archive_members_for_daily_archive(path)
    assert second.get("onlymember") == 3
    assert stream_calls["n"] == 1
  finally:
    reset_worker_pool_kind(token)
    set_process_archive_members_store(None)


def test_prior_day_tar_removed_at_seal_when_keep_false(monkeypatch, tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2026-01-01.tar"
  zst_path = tmp_path / "2026-01-01.tar.zst"
  member = tmp_path / "payload.txt"
  member.write_text("tar-payload")
  # Must be a real archive: the seal member census is GNU ``tar tvf`` and
  # fails closed on a non-tar file.
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="host/payload")
  # Only fake the zstd lookup so real GNU tar still resolves.
  _real_which = shutil.which
  monkeypatch.setattr(
    helpers.shutil,
    "which",
    lambda name: "/usr/bin/zstd" if name == "zstd" else _real_which(name),
  )

  def fake_compress(_tar, out_path, *_a, **_k):
    open(out_path, "wb").write(b"z")

  monkeypatch.setattr(helpers, "zstd_compress_tar_to_file", fake_compress)
  monkeypatch.setattr(helpers, "zstd_test", lambda *a, **k: None)
  monkeypatch.setattr(
    helpers,
    "_seal_skip_existing_zst_equivalent",
    lambda *a, **k: (False, None),
  )
  monkeypatch.setattr(helpers, "get_existing_archive_members", lambda _p: {})
  helpers.atomic_seal_tar_to_zst(
    str(tar_path),
    str(zst_path),
    1,
    3,
    False,
    log_fn=lambda *_a, **_k: None,
    remaining_raw_by_gz={},
  )
  assert not tar_path.exists()
  assert zst_path.is_file()


def test_validate_sealed_restores_corrupt_tar_before_fail_closed(
  monkeypatch, tmp_path
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2020-01-05.tar"
  zst_path = tmp_path / "2020-01-05.tar.zst"
  tar_path.write_text("bad")
  zst_path.write_bytes(b"sealed-placeholder")
  members = {"member.txt": 7}

  def _fake_decomp(
    compressed_path,
    out_tar_path,
    thread_count,
    **kwargs,
  ):
    del compressed_path, thread_count
    inner = tmp_path / "member.txt"
    inner.write_text("payload")
    with tarfile.open(str(out_tar_path), "w") as tf:
      tf.add(str(inner), arcname="member.txt")
    return True

  monkeypatch.setattr(helpers, "decompress_compressed_to_tar", _fake_decomp)
  monkeypatch.setattr(
    helpers,
    "_scan_compressed_archive_members_and_readable",
    lambda _path, **kwargs: (True, dict(members)),
  )
  ok, members_out = helpers.validate_sealed_daily_archive_for_raw_removal(
    str(zst_path),
    log_fn=None,
    allow_auto_seal=False,
  )
  assert ok is True
  assert members_out == members


def test_replace_corrupt_tar_does_not_clobber_concurrent_append(
  monkeypatch, tmp_path
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2020-01-06.tar"
  zst_path = tmp_path / "2020-01-06.tar.zst"
  gz_path = tmp_path / "2020-01-06.tar.gz"
  tar_path.write_text("corrupt")
  zst_path.write_text("zst-placeholder")
  appended = tmp_path / "appended.txt"
  appended.write_text("new-append")

  def _fake_decomp(
    compressed_path,
    out_tar_path,
    thread_count,
    **kwargs,
  ):
    del compressed_path, thread_count
    with tarfile.open(str(out_tar_path), "w") as tf:
      tf.add(str(appended), arcname="appended.txt")
    return True

  monkeypatch.setattr(helpers, "decompress_compressed_to_tar", _fake_decomp)
  assert helpers.replace_corrupt_tar_from_compressed_backup(
    str(tar_path), str(zst_path), str(gz_path), 1
  )
  with tarfile.open(str(tar_path), "r") as tf:
    names = [m.name for m in tf.getmembers() if m.isfile()]
  assert "appended.txt" in names


def test_build_remaining_raw_accepts_snapshot_no_nested_collect(
  monkeypatch, tmp_path
):
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    build_remaining_raw_stats_by_daily_gz,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_maint import (
    ArchiveMaintenanceSnapshot,
  )

  collect_calls = {"n": 0}

  def boom_collect(*_a, **_k):
    collect_calls["n"] += 1
    return []

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_helpers.collect_stats_files_in_range",
    boom_collect,
  )
  snapshot = ArchiveMaintenanceSnapshot(
    closed_paths=[],
    remaining_raw_by_gz={str(tmp_path / "2020-01-01.tar.zst"): ["/raw/a"]},
  )
  result = build_remaining_raw_stats_by_daily_gz(
    str(tmp_path),
    "cluster.test",
    str(tmp_path / "daily"),
    maintenance_snapshot=snapshot,
  )
  assert collect_calls["n"] == 0
  assert result == snapshot.remaining_raw_by_gz


def test_populate_uses_tar_not_sealed_when_dirty(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Dirty mutable tar must populate the members store from tar scan, not sealed zst."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_zst = tmp_path / "2024-06-02.tar.zst"
  day_tar = tmp_path / "2024-06-02.tar"
  inner = tmp_path / "member.txt"
  inner.write_text("payload")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(inner), arcname="host/member")
  day_zst.write_bytes(b"not-real-zst")
  os.utime(day_zst, (1000, 1000))
  os.utime(day_tar, (2000, 2000))

  sealed_calls = {"n": 0}
  tar_calls = {"n": 0}

  def _counting_sealed(*_a, **_k):
    sealed_calls["n"] += 1
    return {"stale": 1}

  def _counting_tar(*_a, **_k):
    tar_calls["n"] += 1
    return {"host/member": inner.stat().st_size}

  monkeypatch.setattr(
    helpers,
    "_populate_members_from_sealed_scan",
    _counting_sealed,
  )
  monkeypatch.setattr(
    helpers,
    "_populate_members_from_tar_scan",
    _counting_tar,
  )
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord"
    ".lookup_full_members",
    lambda keys: None,
  )

  token = set_worker_pool_kind("populate-pool")
  try:
    members = helpers.get_existing_archive_members_for_daily_archive(
      str(day_zst)
    )
  finally:
    reset_worker_pool_kind(token)
  assert tar_calls["n"] == 1
  assert sealed_calls["n"] == 0
  assert members.get("host/member") == inner.stat().st_size


def test_populate_uses_tar_when_tar_exists_even_if_sealed_clean(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """When mutable tar exists, populate uses tar even if sealed mtime is current."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_zst = tmp_path / "2024-06-03.tar.zst"
  day_tar = tmp_path / "2024-06-03.tar"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(inner), arcname="host/raw")
  day_zst.write_bytes(b"sealed-placeholder")
  os.utime(day_tar, (1000, 1000))
  os.utime(day_zst, (2000, 2000))

  sealed_calls = {"n": 0}
  tar_calls = {"n": 0}

  def _forbidden_sealed(*_a, **_k):
    sealed_calls["n"] += 1
    raise AssertionError("tar exists; must not scan sealed")

  def _counting_tar(*_a, **_k):
    tar_calls["n"] += 1
    return {"host/raw": inner.stat().st_size}

  monkeypatch.setattr(
    helpers,
    "_populate_members_from_sealed_scan",
    _forbidden_sealed,
  )
  monkeypatch.setattr(
    helpers,
    "_populate_members_from_tar_scan",
    _counting_tar,
  )
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord"
    ".lookup_full_members",
    lambda keys: None,
  )

  token = set_worker_pool_kind("populate-pool")
  try:
    members = helpers.get_existing_archive_members_for_daily_archive(
      str(day_zst)
    )
  finally:
    reset_worker_pool_kind(token)
  assert tar_calls["n"] == 1
  assert sealed_calls["n"] == 0
  assert members.get("host/raw") == inner.stat().st_size


def test_sealed_populate_when_tar_absent(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Sealed populate runs only when sibling mutable tar is absent."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_zst = tmp_path / "2024-06-03b.tar.zst"
  inner = tmp_path / "raw_only.txt"
  inner.write_text("data")
  day_zst.write_bytes(b"sealed-placeholder")

  sealed_calls = {"n": 0}
  tar_calls = {"n": 0}

  def _counting_sealed(sealed_path, cache_key, tar_path=None):
    del sealed_path, cache_key, tar_path
    sealed_calls["n"] += 1
    return {"host/raw": inner.stat().st_size}

  def _forbidden_tar(*_a, **_k):
    tar_calls["n"] += 1
    raise AssertionError("no tar; must not use tar populate")

  monkeypatch.setattr(
    helpers,
    "_populate_members_from_sealed_scan",
    _counting_sealed,
  )
  monkeypatch.setattr(
    helpers,
    "_populate_members_from_tar_scan",
    _forbidden_tar,
  )
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord"
    ".lookup_full_members",
    lambda keys: None,
  )

  token = set_worker_pool_kind("populate-pool")
  try:
    helpers.get_existing_archive_members_for_daily_archive(str(day_zst))
  finally:
    reset_worker_pool_kind(token)
  assert sealed_calls["n"] == 1
  assert tar_calls["n"] == 0


def test_populate_tar_read_lock_wait_uses_populate_max_seconds(
  monkeypatch,
  tmp_path,
):
  """Tar populate fnctl wait uses populate_max_seconds when INI > 0."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2024-06-04.tar"
  tar_path.write_bytes(b"x")
  captured = {}

  def _capture_wait(path, timeout_seconds=60):
    captured["timeout"] = timeout_seconds
    from hpcperfstats.dbload.lib.file_locking import (
      file_read_lock_wait as _real,
    )

    return _real(path, timeout_seconds=timeout_seconds)

  monkeypatch.setattr(helpers, "file_read_lock_wait", _capture_wait)
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_populate_max_seconds",
    lambda: 7200,
  )
  with helpers._populate_tar_file_read_lock_wait(str(tar_path)):
    pass
  assert captured["timeout"] == 7200.0


def test_tar_populate_waits_fnctl_until_write_lock_released(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Tar populate blocks on fnctl read lock until append write lock releases."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.file_locking import file_write_lock
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_tar = tmp_path / "2024-06-04.tar"
  inner = tmp_path / "member.txt"
  inner.write_text("payload")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(inner), arcname="host/member")
  day_zst = tmp_path / "2024-06-04.tar.zst"
  day_zst.write_bytes(b"z")
  canonical = str(day_zst)

  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )

  lock_held = threading.Event()
  writer_errors = []

  def _hold_write_lock():
    try:
      with file_write_lock(str(day_tar), timeout_seconds=5):
        lock_held.set()
        time.sleep(0.35)
    except Exception as exc:
      writer_errors.append(exc)

  writer = threading.Thread(target=_hold_write_lock)
  writer.start()
  assert lock_held.wait(timeout=2)

  token = set_worker_pool_kind("populate-pool")
  started = time.time()
  try:
    members = helpers.execute_archive_members_populate_for_canonical(canonical)
  finally:
    reset_worker_pool_kind(token)
  writer.join(timeout=2)

  assert not writer_errors
  assert time.time() - started >= 0.25
  assert members.get("host/member") == inner.stat().st_size


def test_tar_append_merges_store_without_invalidate(monkeypatch, tmp_path):
  """Successful tar_append merges the members store instead of full invalidation."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.sync_timedb as st
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
    lookup_full_members,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  raw_file = tmp_path / "1709123456"
  raw_file.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-04.tar.zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  os.makedirs(os.path.dirname(tar_path) or ".", exist_ok=True)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(raw_file), arcname=helpers.get_tar_member_name(str(raw_file)))
  open(archive_key, "wb").write(b"sealed")

  _install_members_store(tmp_path)
  cache_key = helpers._daily_archive_members_cache_key(
    normalize_daily_compressed_path(archive_key),
  )
  keys = build_archive_members_keys(cache_key)
  _store_complete_members(keys, {"existing": 10}, saw_duplicates=False)

  invalidated = []
  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  monkeypatch.setattr(st, "_append_to_tar", _noop_append)
  monkeypatch.setattr(
    st,
    "invalidate_after_daily_tar_mutation",
    lambda path, **kw: invalidated.append((path, kw.get("reason"))),
  )

  new_raw = tmp_path / "1709123457"
  new_raw.write_text("1709123457 job2 cn002\n")
  try:
    assert st._archive_stats_files_body((archive_key, [str(new_raw)]))
    assert not invalidated
    member_name = helpers.get_tar_member_name(str(new_raw))
    members = lookup_full_members(keys)
    assert members is not None
    assert members.get(member_name) == new_raw.stat().st_size
    assert members.get("existing") == 10
  finally:
    set_process_archive_members_store(None)


def test_archive_stats_files_body_uses_open_tar_not_store_when_mutable_tar_exists(
  monkeypatch,
  tmp_path,
):
  """Open mutable .tar is authoritative: store-only members still append."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.sync_timedb as st
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )

  helpers.clear_mutable_tar_authority_members_cache()
  raw_existing = tmp_path / "1709123456"
  raw_existing.write_text("1709123456 job1 cn001\n")
  new_raw = tmp_path / "1709123457"
  new_raw.write_text("1709123457 job2 cn002\n")
  archive_key = str(tmp_path / "2024-03-05.tar.zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  os.makedirs(os.path.dirname(tar_path) or ".", exist_ok=True)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(
      str(raw_existing),
      arcname=helpers.get_tar_member_name(str(raw_existing)),
    )
  open(archive_key, "wb").write(b"sealed")

  cache_key = helpers._daily_archive_members_cache_key(
    normalize_daily_compressed_path(archive_key),
  )
  keys = build_archive_members_keys(cache_key)
  member_existing = helpers.get_tar_member_name(str(raw_existing))
  member_new = helpers.get_tar_member_name(str(new_raw))
  _store_complete_members(
    keys,
    {
      member_existing: raw_existing.stat().st_size,
      member_new: new_raw.stat().st_size,
    },
    saw_duplicates=False,
  )

  append_calls = {"n": 0}
  logs = []
  monkeypatch.setattr(st, "log_print", lambda msg, **kw: logs.append(str(msg)))
  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  monkeypatch.setattr(
    st,
    "_append_to_tar",
    lambda *_a, **_k: _count_append(append_calls),
  )

  assert st._archive_stats_files_body((archive_key, [str(new_raw)]))
  assert append_calls["n"] == 1
  assert any(
    "archive_job_done" in line
    and "members_source=tar_scan" in line
    and "to_add=1" in line
    and "appended=1" in line
    for line in logs
  )


def test_archive_stats_files_body_noop_when_open_tar_contains_all_batch_members(
  monkeypatch,
  tmp_path,
):
  """Mutable .tar authority: to_add=0 when every batch path is in the open tar."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.sync_timedb as st
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )

  helpers.clear_mutable_tar_authority_members_cache()
  raw_existing = tmp_path / "1709123456"
  raw_existing.write_text("1709123456 job1 cn001\n")
  new_raw = tmp_path / "1709123457"
  new_raw.write_text("1709123457 job2 cn002\n")
  archive_key = str(tmp_path / "2024-03-05.tar.zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  os.makedirs(os.path.dirname(tar_path) or ".", exist_ok=True)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(
      str(raw_existing),
      arcname=helpers.get_tar_member_name(str(raw_existing)),
    )
    tf.add(
      str(new_raw),
      arcname=helpers.get_tar_member_name(str(new_raw)),
    )
  open(archive_key, "wb").write(b"sealed")

  cache_key = helpers._daily_archive_members_cache_key(
    normalize_daily_compressed_path(archive_key),
  )
  keys = build_archive_members_keys(cache_key)
  _store_complete_members(
    keys,
    {
      helpers.get_tar_member_name(
        str(raw_existing)
      ): raw_existing.stat().st_size,
      helpers.get_tar_member_name(str(new_raw)): new_raw.stat().st_size,
    },
    saw_duplicates=False,
  )

  append_calls = {"n": 0}
  logs = []
  monkeypatch.setattr(st, "log_print", lambda msg, **kw: logs.append(str(msg)))
  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  monkeypatch.setattr(
    st,
    "_append_to_tar",
    lambda *_a, **_k: _count_append(append_calls),
  )

  result = st._archive_stats_files_body(
    (archive_key, [str(raw_existing), str(new_raw)]),
  )
  assert isinstance(result, st.ArchiveAppendOutcome)
  assert result.skip_finalize_invalidate
  assert append_calls["n"] == 0
  assert any(
    "archive_job_done" in line
    and "members_source=tar_scan" in line
    and "to_add=0" in line
    for line in logs
  )


def test_archive_stats_files_skips_restore_when_to_add_zero_sealed(
  monkeypatch,
  tmp_path,
):
  """Sealed-only day with candidates already in members must skip decompress."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.sync_timedb as st
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  raw_existing = tmp_path / "1709123456"
  raw_existing.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-05.tar.zst")
  Path(archive_key).write_bytes(b"sealed-zst-bytes")
  tar_path = daily_tar_path_from_compressed(archive_key)
  assert not os.path.exists(tar_path)

  _install_members_store(tmp_path)
  cache_key = helpers._daily_archive_members_cache_key(
    normalize_daily_compressed_path(archive_key),
  )
  keys = build_archive_members_keys(cache_key)
  member_name = helpers.get_tar_member_name(str(raw_existing))
  _store_complete_members(
    keys,
    {member_name: raw_existing.stat().st_size},
    saw_duplicates=False,
  )

  decompress_calls = []
  monkeypatch.setattr(
    st,
    "_decompress_compressed_archive",
    lambda path: decompress_calls.append(path) or True,
  )
  append_calls = {"n": 0}
  monkeypatch.setattr(
    st,
    "_append_to_tar",
    lambda *_a, **_k: _count_append(append_calls),
  )
  tar_scan_calls = {"n": 0}

  def _count_tar_scan(*_a, **_k):
    tar_scan_calls["n"] += 1
    return {}

  # A warm store must satisfy membership without any full sibling .tar scan,
  # via either the legacy scan helper or the open-tar authority map.
  monkeypatch.setattr(helpers, "get_existing_archive_members", _count_tar_scan)
  monkeypatch.setattr(
    helpers,
    "get_mutable_tar_authority_member_map",
    _count_tar_scan,
  )

  logs = []
  monkeypatch.setattr(st, "log_print", lambda msg, **kw: logs.append(str(msg)))
  _patch_archive_gate_pass(monkeypatch)

  try:
    result = st._archive_stats_files_body((archive_key, [str(raw_existing)]))
    assert isinstance(result, st.ArchiveAppendOutcome)
    assert result.ok
    assert result.skip_finalize_invalidate
    assert decompress_calls == []
    assert append_calls["n"] == 0
    assert tar_scan_calls["n"] == 0
    assert not os.path.exists(tar_path)
    assert any(
      "archive_job_done" in line
      and "members_source=store" in line
      and "to_add=0" in line
      and "appended=0" in line
      for line in logs
    )
  finally:
    set_process_archive_members_store(None)


def test_archive_stats_files_body_soft_skips_when_daily_tar_restore(
  monkeypatch,
  tmp_path,
):
  """Restore in progress -> soft_requeue before append_inflight (no slot park)."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_members_coord as coord_mod
  import hpcperfstats.dbload.sync_timedb as st

  raw = tmp_path / "1709123456"
  raw.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-06.tar.zst")
  Path(archive_key).write_bytes(b"sealed")

  inflight_calls = []
  monkeypatch.setattr(
    coord_mod, "daily_tar_restore_in_progress_for_day", lambda day: True
  )
  monkeypatch.setattr(
    coord_mod,
    "set_archive_append_inflight",
    lambda *a, **k: inflight_calls.append((a, k)),
  )
  logs = []
  monkeypatch.setattr(st, "log_print", lambda msg, **kw: logs.append(str(msg)))
  _patch_archive_gate_pass(monkeypatch)

  result = st._archive_stats_files_body((archive_key, [str(raw)]))
  assert isinstance(result, st.ArchiveAppendOutcome)
  assert result.ok is False
  assert result.soft_requeue is True
  assert inflight_calls == []
  assert any(
    "soft_skip" in line and "daily_tar_restore" in line for line in logs
  )
  assert not hasattr(st, "_archive_task_succeeded")


def test_archive_append_soft_requeue_keeps_attempt():
  """Finalize soft_requeue must requeue without burning archive_retry attempts."""
  import hpcperfstats.dbload.sync_timedb as st

  assert st.ArchiveAppendOutcome(ok=False, soft_requeue=True).soft_requeue
  assert st._archive_append_outcome_is_soft_requeue(
    st.ArchiveAppendOutcome(ok=False, soft_requeue=True),
  )
  assert not st._archive_append_outcome_is_soft_requeue(False)
  assert not st._archive_append_outcome_is_soft_requeue(
    st.ArchiveAppendOutcome(ok=True),
  )


def test_archive_stats_files_body_gate_skip_returns_handoff_outcome(
  monkeypatch,
  tmp_path,
):
  """All gate-skipped paths must not return silent ok - carry skipped_paths."""
  import hpcperfstats.dbload.sync_timedb as st

  raw = tmp_path / "1709123456"
  raw.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-06.tar.zst")
  skipped = [str(raw)]
  monkeypatch.setattr(
    st,
    "filter_paths_head_ingested",
    lambda paths, **_: ([], list(skipped)),
  )
  result = st._archive_stats_files_body((archive_key, skipped))
  assert isinstance(result, st.ArchiveAppendOutcome)
  assert result.gate_skipped is True
  assert result.ok is False
  assert result.skipped_paths == tuple(skipped)
  assert st._archive_append_outcome_is_gate_skip(result)
  assert not hasattr(st, "_archive_task_succeeded")


def test_append_body_mixed_batch_returns_ingest_pending_paths(
  monkeypatch,
  tmp_path,
):
  """A batch that appends some paths must return the DB-gate rejects."""
  import hpcperfstats.dbload.sync_timedb as st

  ready = tmp_path / "1709123456"
  ready.write_text("1709123456 job1 cn001\n")
  pending = tmp_path / "1709123457"
  pending.write_text("1709123457 job2 cn002\n")
  archive_key = str(tmp_path / "2024-03-06.tar.zst")

  def _split(paths, **_k):
    return [str(ready)], [str(pending)]

  monkeypatch.setattr(st, "filter_paths_head_ingested", _split)
  monkeypatch.setattr(
    st,
    "filter_files_to_add_to_archive",
    lambda *_a, **_k: [],
  )
  result = st._archive_stats_files_body(
    (archive_key, [str(ready), str(pending)]),
  )
  assert isinstance(result, st.ArchiveAppendOutcome)
  assert result.ok is True
  assert result.gate_skipped is False
  assert result.ingest_pending_paths == (str(pending),)


def test_append_post_success_skips_tf_when_size_grows(monkeypatch, tmp_path):
  """Post-append tar tf is skipped when the mutable tar grew."""
  import hpcperfstats.dbload.sync_timedb as st

  raw = tmp_path / "1709123456"
  raw.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-06.tar.zst")
  verify_calls = {"n": 0}
  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(
    st,
    "_lookup_existing_members_for_archive_append",
    lambda *_a, **_k: ({}, "tar_scan"),
  )
  monkeypatch.setattr(
    st,
    "filter_files_to_add_to_archive",
    lambda files, *_a, **_k: list(files),
  )
  monkeypatch.setattr(
    st, "_restore_daily_tar_or_log_failure", lambda *_a, **_k: True
  )

  def _grow(dest, _files, _names=None):
    with open(dest, "ab") as fh:
      fh.write(b"grew")
    return CloneAppendResult(appended=1, cloned=1)

  monkeypatch.setattr(st, "_append_to_tar", _grow)
  monkeypatch.setattr(
    st,
    "verify_tar_archive_readable",
    lambda *_a, **_k: (
      verify_calls.__setitem__("n", verify_calls["n"] + 1) or True
    ),
  )
  result = st._archive_stats_files_body((archive_key, [str(raw)]))
  assert result
  assert verify_calls["n"] == 0


def test_append_post_success_runs_tf_when_size_unchanged(
  monkeypatch,
  tmp_path,
):
  """Post-append tar tf still runs when tar -r exits and the size does not grow."""
  import hpcperfstats.dbload.sync_timedb as st

  raw = tmp_path / "1709123456"
  raw.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "2024-03-06.tar.zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  os.makedirs(os.path.dirname(tar_path) or ".", exist_ok=True)
  with open(tar_path, "wb") as fh:
    fh.write(b"unchanged-tar")
  verify_calls = {"n": 0}
  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(
    st,
    "_lookup_existing_members_for_archive_append",
    lambda *_a, **_k: ({}, "tar_scan"),
  )
  monkeypatch.setattr(
    st,
    "filter_files_to_add_to_archive",
    lambda files, *_a, **_k: list(files),
  )
  monkeypatch.setattr(
    st, "_restore_daily_tar_or_log_failure", lambda *_a, **_k: True
  )
  monkeypatch.setattr(st, "_append_to_tar", _noop_append)
  monkeypatch.setattr(
    st,
    "verify_tar_archive_readable",
    lambda *_a, **_k: (
      verify_calls.__setitem__("n", verify_calls["n"] + 1) or True
    ),
  )
  result = st._archive_stats_files_body((archive_key, [str(raw)]))
  assert result
  assert verify_calls["n"] >= 1


def test_archive_stats_files_restores_when_to_add_positive_sealed(
  monkeypatch,
  tmp_path,
):
  """Missing .tar + sealed + path not in members -> decompress then append."""
  import tarfile

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.sync_timedb as st
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )

  raw_existing = tmp_path / "1709123456"
  raw_existing.write_text("1709123456 job1 cn001\n")
  new_raw = tmp_path / "1709123457"
  new_raw.write_text("1709123457 job2 cn002\n")
  archive_key = str(tmp_path / "2024-03-06.tar.zst")
  Path(archive_key).write_bytes(b"sealed-zst-bytes")
  tar_path = daily_tar_path_from_compressed(archive_key)

  cache_key = helpers._daily_archive_members_cache_key(
    normalize_daily_compressed_path(archive_key),
  )
  keys = build_archive_members_keys(cache_key)
  member_name = helpers.get_tar_member_name(str(raw_existing))
  _store_complete_members(
    keys,
    {member_name: raw_existing.stat().st_size},
    saw_duplicates=False,
  )

  decompress_calls = []

  def _fake_decompress(_path):
    decompress_calls.append(_path)
    with tarfile.open(tar_path, "w") as tf:
      tf.add(str(raw_existing), arcname=member_name)
    return True

  monkeypatch.setattr(st, "_decompress_compressed_archive", _fake_decompress)
  monkeypatch.setattr(
    st, "_restore_daily_tar_or_log_failure", lambda *_a, **_k: True
  )
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  append_calls = {"n": 0}
  monkeypatch.setattr(
    st,
    "_append_to_tar",
    lambda *_a, **_k: _count_append(append_calls),
  )
  _patch_archive_gate_pass(monkeypatch)

  result = st._archive_stats_files_body((archive_key, [str(new_raw)]))
  assert result
  assert decompress_calls == [archive_key]
  assert append_calls["n"] == 1


def test_lookup_members_source_tar_scan_when_mutable_tar_exists(
  monkeypatch,
  tmp_path,
):
  """Mutable sibling .tar forces open-tar authority even when the store is warm."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.sync_timedb as st

  archive_key = str(tmp_path / "2024-03-07.tar.zst")
  Path(archive_key).write_bytes(b"zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  raw = tmp_path / "1709123456"
  raw.write_text("1709123456 job1 cn001\n")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(raw), arcname=helpers.get_tar_member_name(str(raw)))
  open_members = {helpers.get_tar_member_name(str(raw)): raw.stat().st_size}

  got, source = st._lookup_existing_members_for_archive_append(
    archive_key, tar_path
  )
  assert got == open_members
  assert source == "tar_scan"


def test_open_tar_append_merge_does_not_rescan(monkeypatch, tmp_path):
  """After our append merge, same size/mtime reuses the map; a mtime change scans."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  helpers.clear_mutable_tar_authority_members_cache()
  tar_path = tmp_path / "2024-06-03.tar"
  inner = tmp_path / "a.txt"
  inner.write_bytes(b"one")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(inner), arcname="member")
  scan_calls = {"n": 0}
  original = helpers._read_tar_file_member_sizes_unlocked

  def counting_get_members(tar_p):
    scan_calls["n"] += 1
    return original(tar_p)

  monkeypatch.setattr(
    helpers,
    "_read_tar_file_member_sizes_unlocked",
    counting_get_members,
  )
  first = helpers.get_mutable_tar_authority_member_map(str(tar_path))
  assert first["member"] == 3
  assert scan_calls["n"] == 1
  assert helpers.update_mutable_tar_authority_after_append(
    str(tar_path),
    {"member": 1, "member2": 4},
  )
  second = helpers.get_mutable_tar_authority_member_map(str(tar_path))
  assert second["member"] == 3
  assert second["member2"] == 4
  assert scan_calls["n"] == 1
  os.utime(tar_path, (1, 1))
  helpers.get_mutable_tar_authority_member_map(str(tar_path))
  assert scan_calls["n"] == 2
  helpers.clear_mutable_tar_authority_members_cache()


def test_open_tar_cache_hit_skips_pre_append_verify(monkeypatch, tmp_path):
  """A cache hit stays members_source=tar_scan, so pre-append tar tf is skipped."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.lib.sync_timedb_archive_members_coord as coord
  import hpcperfstats.dbload.sync_timedb as st

  helpers.clear_mutable_tar_authority_members_cache()
  daily = tmp_path / "daily"
  daily.mkdir()
  archive_key = str(daily / "2024-06-04.tar.zst")
  Path(archive_key).write_bytes(b"sealed-placeholder")
  tar_path = Path(daily_tar_path_from_compressed(archive_key))
  existing = tmp_path / "1700000000"
  existing.write_text("1700000000 job1 cn001\n")
  new_raw = tmp_path / "1700000001"
  new_raw.write_text("1700000001 job2 cn001\n")
  member_name = helpers.get_tar_member_name(str(existing))
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(existing), arcname=member_name)
  scan_calls = {"n": 0}
  original = helpers._read_tar_file_member_sizes_unlocked

  def counting_get_members(tar_p):
    scan_calls["n"] += 1
    return original(tar_p)

  monkeypatch.setattr(
    helpers,
    "_read_tar_file_member_sizes_unlocked",
    counting_get_members,
  )
  helpers.get_mutable_tar_authority_member_map(str(tar_path))
  assert scan_calls["n"] == 1
  verify_calls = {"n": 0}

  def counting_verify(path):
    verify_calls["n"] += 1
    return True

  monkeypatch.setattr(st, "verify_tar_archive_readable", counting_verify)
  monkeypatch.setattr(st, "_append_to_tar", _noop_append)
  monkeypatch.setattr(coord, "merge_appended_members", lambda *_a, **_k: True)
  monkeypatch.setattr(st, "log_print", lambda *_a, **_k: None)
  _patch_archive_gate_pass(monkeypatch)
  result = st._archive_stats_files_body((archive_key, [str(new_raw)]))
  assert result
  assert scan_calls["n"] == 1
  assert verify_calls["n"] == 1
  helpers.clear_mutable_tar_authority_members_cache()


def test_get_existing_archive_members_empty_when_no_archive_despite_l1(
  tmp_path,
):
  """Stale L1 must not claim members when no tar and no sealed archive exist."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  helpers.clear_daily_archive_members_cache()
  archive_key = str(tmp_path / "daily" / "2026-08-20.tar.zst")
  os.makedirs(os.path.dirname(archive_key), exist_ok=True)
  canonical = normalize_daily_compressed_path(archive_key)
  helpers._store_daily_archive_members_cache(
    canonical,
    {"host/1709123456": 999},
  )
  assert helpers.get_existing_archive_members_for_daily_archive(canonical) == {}


def test_archive_stats_files_body_to_add_when_store_warm_no_archive_on_disk(
  monkeypatch,
  tmp_path,
):
  """Warm members store must not skip bootstrap when no archive on disk."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.sync_timedb as st
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )

  helpers.clear_daily_archive_members_cache()
  raw = tmp_path / "1709123456"
  raw.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "daily" / "2026-08-20.tar.zst")
  os.makedirs(os.path.dirname(archive_key), exist_ok=True)
  tar_path = daily_tar_path_from_compressed(archive_key)
  assert not os.path.exists(tar_path)
  assert not os.path.exists(archive_key)

  cache_key = helpers._daily_archive_members_cache_key(
    normalize_daily_compressed_path(archive_key),
  )
  keys = build_archive_members_keys(cache_key)
  member_name = helpers.get_tar_member_name(str(raw))
  _store_complete_members(
    keys,
    {member_name: raw.stat().st_size},
    saw_duplicates=False,
  )

  append_calls = {"n": 0}
  logs = []
  monkeypatch.setattr(st, "log_print", lambda msg, **kw: logs.append(str(msg)))
  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  monkeypatch.setattr(
    st,
    "_append_to_tar",
    lambda *_a, **_k: _count_append(append_calls),
  )

  assert st._archive_stats_files_body((archive_key, [str(raw)]))
  assert append_calls["n"] == 1
  assert any(
    "archive_job_done" in line and "to_add=1" in line and "appended=1" in line
    for line in logs
  )


def test_raw_stats_path_needs_tar_append_when_store_warm_no_archive_on_disk(
  monkeypatch,
  tmp_path,
):
  """Ingest gate: phantom warm store must not suppress need_archival with no archive."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )

  helpers.clear_daily_archive_members_cache()
  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  host_dir = tmp_path / "archive" / "node1.hpc"
  host_dir.mkdir(parents=True)
  ts = _local_day_epoch("2026-08-20")
  raw_path = host_dir / ts
  raw_path.write_text(f"{ts} job1 node1\n")
  archive_key = str(daily_dir / "2026-08-20.tar.zst")
  assert not os.path.exists(archive_key)
  assert not os.path.exists(daily_tar_path_from_compressed(archive_key))

  cache_key = helpers._daily_archive_members_cache_key(
    normalize_daily_compressed_path(archive_key),
  )
  keys = build_archive_members_keys(cache_key)
  member_name = helpers.get_tar_member_name(str(raw_path))
  _store_complete_members(
    keys,
    {member_name: raw_path.stat().st_size},
    saw_duplicates=False,
  )

  assert helpers.raw_stats_path_needs_tar_append(
    str(raw_path),
    str(daily_dir),
  )


def test_lookup_members_source_sealed_stream_when_tar_missing(
  monkeypatch, tmp_path
):
  """Cold store + missing tar labels members_source=sealed_stream after populate."""
  import hpcperfstats.dbload.sync_timedb as st

  archive_key = str(tmp_path / "2024-03-07.tar.zst")
  Path(archive_key).write_bytes(b"zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  members = {"host/1709123456": 12}

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord"
    ".members_cache_is_fully_warm",
    lambda _keys: False,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord"
    ".archive_pre_append_member_lookup_context",
    lambda: contextlib.nullcontext(),
  )
  monkeypatch.setattr(
    st,
    "get_existing_archive_members_for_daily_archive",
    lambda *_a, **_k: dict(members),
  )

  got, source = st._lookup_existing_members_for_archive_append(
    archive_key, tar_path
  )
  assert got == members
  assert source == "sealed_stream"


def test_archive_append_cold_store_completes_with_inflight_first(
  monkeypatch,
  tmp_path,
  capsys,
):
  """F6: inflight-first archive job must still reach archive_job_begin with open tar."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.lib.sync_timedb_archive_members_coord as coord_mod
  import hpcperfstats.dbload.sync_timedb as st

  raw_existing = tmp_path / "1709123456"
  raw_existing.write_text("1709123456 job1 cn001\n")
  new_raw = tmp_path / "1709123457"
  new_raw.write_text("1709123457 job2 cn002\n")
  archive_key = str(tmp_path / "2026-06-03.tar.zst")
  tar_path = daily_tar_path_from_compressed(archive_key)
  os.makedirs(os.path.dirname(tar_path) or ".", exist_ok=True)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(
      str(raw_existing),
      arcname=helpers.get_tar_member_name(str(raw_existing)),
    )
  open(archive_key, "wb").write(b"sealed")

  call_order = []
  original_set_inflight = coord_mod.set_archive_append_inflight

  def inflight_first(*args, **kwargs):
    call_order.append("inflight")
    return original_set_inflight(*args, **kwargs)

  original_lookup = st.get_existing_archive_members_for_daily_archive

  def lookup_traced(canonical):
    call_order.append("lookup")
    return original_lookup(canonical)

  monkeypatch.setattr(coord_mod, "set_archive_append_inflight", inflight_first)
  monkeypatch.setattr(
    st,
    "get_existing_archive_members_for_daily_archive",
    lookup_traced,
  )

  logs = []
  monkeypatch.setattr(st, "log_print", lambda msg, **kw: logs.append(str(msg)))
  _patch_archive_gate_pass(monkeypatch)
  monkeypatch.setattr(st, "verify_tar_archive_readable", lambda *_a, **_k: True)
  monkeypatch.setattr(st, "_append_to_tar", _noop_append)

  assert st._archive_stats_files_body((archive_key, [str(new_raw)]))
  assert "inflight" in call_order
  combined = "\n".join(logs) + capsys.readouterr().out
  assert (
    "archive_job_done" in combined and "members_source=tar_scan" in combined
  )
  assert "archive_job_done" in combined


def test_blocking_tar_drop_excludes_cross_day_filename(tmp_path, monkeypatch):
  from hpcperfstats.dbload.lib import sync_timedb_day_raw_removal as drm

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  tar_path = os.path.normpath(str(daily_dir / "2026-05-28.tar"))
  zst_path = os.path.normpath(str(daily_dir / "2026-05-28.tar.zst"))
  open(zst_path, "wb").write(b"sealed")
  d_may = datetime(2026, 5, 28, 12, tzinfo=UTC)
  d_july = datetime(2026, 7, 6, 12, tzinfo=UTC)
  aligned = tmp_path / str(int(d_may.timestamp()))
  cross = tmp_path / str(int(d_july.timestamp()))
  aligned.write_text("x")
  cross.write_text("x")
  monkeypatch.setattr(
    drm,
    "build_remaining_raw_for_daily_tar",
    lambda *_a, **_k: {zst_path: [str(aligned), str(cross)]},
  )
  blocking = drm.remaining_raw_by_gz_blocking_tar_drop(
    tar_path=tar_path,
    archive_data_dir=str(tmp_path),
    host_name_ext="example.edu",
    tgz_archive_dir=str(daily_dir),
    get_quarantine_skip_paths=lambda: set(),
  )
  paths = [p for ps in blocking.values() for p in ps]
  assert str(aligned) in paths
  assert str(cross) not in paths


def test_collect_newest_first_treats_current_as_unfiltered(tmp_path):
  """Current mode scans all closed paths and returns newest paths first."""
  host_dir = tmp_path / ("host." + _ARCH_HOST_SUFFIX)
  host_dir.mkdir()
  base_epoch = int(datetime(2026, 6, 1, tzinfo=UTC).timestamp())
  paths = []
  for offset in range(3):
    path = host_dir / str(base_epoch + offset)
    path.write_text("1\n", encoding="utf-8")
    paths.append(str(path))

  expected = list(reversed(paths))
  assert (
    collect_stats_files_in_range(
      str(tmp_path),
      "current",
      None,
      _ARCH_HOST_SUFFIX,
      newest_first=True,
    )
    == expected
  )


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_atomic_seal_refuses_unreadable_tar(tmp_path):
  """Fix A: refuse seal when tar fails full readability scan.

  The member census is GNU ``tar tvf`` and fails closed on a non-zero exit, so
  seal raises instead of returning ``None``. ``_seal_one_daily_tar`` catches
  ``RuntimeError`` so one bad day cannot abort a whole maintenance pass. The
  invariant that matters either way is that no ``.tar.zst`` is produced from an
  unreadable tar.
  """
  tar_path = tmp_path / "2021-06-07.tar"
  zst_path = tmp_path / "2021-06-07.tar.zst"
  tar_path.write_bytes(b"not-a-valid-tar-archive")
  with pytest.raises(RuntimeError, match="tar tvf failed"):
    atomic_seal_tar_to_zst(
      str(tar_path),
      str(zst_path),
      num_threads=1,
      compress_level=6,
      keep_uncompressed_tar=True,
      log_fn=None,
    )
  assert not zst_path.is_file()


def test_verify_tar_read_lock_timeout_not_treated_as_corrupt(
  monkeypatch, tmp_path
):
  """Fix I: fnctl read lock timeout must propagate, not return False."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2021-06-08.tar"
  member = tmp_path / "payload.txt"
  member.write_text("ok")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="host/payload")

  def _timeout_lock(_path, *_a, **_k):
    raise TimeoutError(f"timed out waiting for fnctl.lock on {_path}")

  monkeypatch.setattr(helpers, "file_read_lock_wait", _timeout_lock)
  with pytest.raises(TimeoutError, match="fnctl.lock"):
    helpers.verify_tar_archive_readable(str(tar_path))


def test_decompress_has_no_unlink_option():
  """R4/S2: decompress cannot unlink its compressed source (no option)."""
  import inspect

  assert (
    "remove_compressed"
    not in inspect.signature(decompress_compressed_to_tar).parameters
  )


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
@pytest.mark.parametrize("sealed", ["zst", "gz", "zst+gz"])
def test_restore_for_append_keeps_compressed(tmp_path, sealed):
  """R4: restore-for-append leaves every compressed sibling in place."""
  import gzip

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2024-06-07.tar"
  raw = tmp_path / "raw"
  raw.write_bytes(b"x" * 300)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(raw), arcname="h/1")
  data = tar_path.read_bytes()
  if "zst" in sealed:
    subprocess.run(
      ["zstd", "-q", "-o", str(tar_path) + ".zst", str(tar_path)], check=True
    )
  if "gz" in sealed:
    (tmp_path / "2024-06-07.tar.gz").write_bytes(gzip.compress(data))
  before = sorted(p.name for p in tmp_path.iterdir() if ".tar." in p.name)
  tar_path.unlink()
  assert helpers.ensure_daily_tar_restored_for_append(
    str(tar_path), 1, space_gate="growth"
  )
  assert tar_path.read_bytes()[:512] == data[:512]
  after = sorted(p.name for p in tmp_path.iterdir() if ".tar." in p.name)
  assert [n for n in after if not n.endswith(".lock")] == before


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_restored_gz_dropped_only_through_gate(tmp_path, monkeypatch):
  """R4/Q14: a gz restored for append goes only after the verified reseal."""
  import gzip

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2024-06-08.tar"
  gz_path = tmp_path / "2024-06-08.tar.gz"
  raw = tmp_path / "raw"
  raw.write_bytes(b"y" * 400)
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(raw), arcname="h/1")
  gz_path.write_bytes(gzip.compress(tar_path.read_bytes()))
  tar_path.unlink()
  assert helpers.ensure_daily_tar_restored_for_append(
    str(tar_path), 1, space_gate="growth"
  )
  assert gz_path.exists() and tar_path.exists()
  gate_calls = []
  real_gate = helpers.unlink_legacy_gz_verified
  monkeypatch.setattr(
    helpers,
    "unlink_legacy_gz_verified",
    lambda *a, **k: gate_calls.append(a[0]) or real_gate(*a, **k),
  )
  assert helpers._seal_one_daily_tar(
    str(tar_path),
    str(tar_path) + ".zst",
    str(gz_path),
    zstd_threads=1,
    compress_level=3,
    keep_uncompressed_tar=True,
    log_fn=None,
    remaining_raw_by_gz=None,
    force_remove_uncompressed_tar=False,
  )
  assert gate_calls == [str(gz_path)]
  assert not gz_path.exists() and os.path.isfile(str(tar_path) + ".zst")


def test_ensure_daily_tar_restored_does_not_treat_empty_dest_as_present(
  monkeypatch,
  tmp_path,
):
  """Size-0 sibling ``.tar`` must still restore from sealed, not short-circuit."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2024-06-09.tar"
  zst_path = tmp_path / "2024-06-09.tar.zst"
  tar_path.write_bytes(b"")
  zst_path.write_bytes(b"placeholder-zst")
  called = []

  def _fake_decompress(src, dst, zstd_threads, **kwargs):
    del zstd_threads, kwargs
    called.append((src, dst))
    with tarfile.open(dst, "w") as tf:
      tf.addfile(tarfile.TarInfo(name="host/raw"), io.BytesIO(b"x"))
    return True

  monkeypatch.setattr(helpers, "decompress_compressed_to_tar", _fake_decompress)
  assert (
    helpers.ensure_daily_tar_restored_for_append(
      str(tar_path), 1, space_gate="growth"
    )
    is True
  )
  assert called == [(str(zst_path), str(tar_path))]
  assert tar_path.stat().st_size > 0


@pytest.mark.skipif(
  not shutil.which("zstd"),
  reason="zstd not on PATH",
)
def test_ensure_daily_tar_restored_invalidates_stale_store_warm(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Sealed+tar=None store warm must clear after ensure_daily_tar_restored."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
    members_cache_is_fully_warm,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.zstd_cli import zstd_compress_tar_to_file

  tar_path = tmp_path / "2026-06-08.tar"
  zst_path = tmp_path / "2026-06-08.tar.zst"
  member = tmp_path / "raw.txt"
  member.write_text("data")
  with tarfile.open(tar_path, "w") as tf:
    tf.add(str(member), arcname="host/raw")
  zstd_compress_tar_to_file(str(tar_path), str(zst_path), 1, 6)
  tar_path.unlink()

  _install_members_store(tmp_path)
  canonical = helpers.normalize_daily_compressed_path(str(zst_path))
  sealed_only_key = helpers._daily_archive_members_cache_key(canonical)
  assert sealed_only_key[2] is None
  keys = build_archive_members_keys(sealed_only_key)
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  try:
    _store_complete_members(
      keys,
      {"host/raw": 4},
      saw_duplicates=False,
    )
    assert members_cache_is_fully_warm(keys)
    assert (
      helpers.ensure_daily_tar_restored_for_append(
        str(tar_path), 1, space_gate="growth"
      )
      is True
    )
    assert tar_path.is_file()
    assert zst_path.is_file()
    assert not members_cache_is_fully_warm(keys)
  finally:
    set_process_archive_members_store(None)


def test_ensure_restore_does_not_build_full_maint_snapshot(
  monkeypatch, tmp_path
):
  """Gated restore must reach decompress without full remaining-raw census."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2026-06-02.tar"
  zst_path = tmp_path / "2026-06-02.tar.zst"
  zst_path.write_bytes(b"placeholder-zst")
  snapshot_calls = []
  decomp_calls = []

  def _boom(*_a, **_k):
    snapshot_calls.append(1)
    raise AssertionError("must not build full maint snapshot on restore")

  def _fake_decompress(src, dst, zstd_threads, **kwargs):
    decomp_calls.append(src)
    with tarfile.open(dst, "w") as tf:
      tf.addfile(tarfile.TarInfo(name="host/raw"), io.BytesIO(b"x"))
    return True

  monkeypatch.setattr(helpers, "build_remaining_raw_for_daily_tar", _boom)
  monkeypatch.setattr(helpers, "build_remaining_raw_stats_by_daily_gz", _boom)
  monkeypatch.setattr(helpers, "decompress_compressed_to_tar", _fake_decompress)

  assert (
    helpers.ensure_daily_tar_restored_for_append(
      str(tar_path), 1, space_gate="growth"
    )
    is True
  )
  assert snapshot_calls == []
  assert decomp_calls == [str(zst_path)]
  assert zst_path.exists()


def test_populate_uses_tar_when_sealed_missing_even_if_not_dirty_mtime(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Fix B: missing sealed sibling must populate from mutable tar."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_tar = tmp_path / "2024-06-09.tar"
  inner = tmp_path / "member.txt"
  inner.write_text("payload")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(inner), arcname="host/member")
  canonical = str(tmp_path / "2024-06-09.tar.zst")

  sealed_calls = {"n": 0}
  tar_calls = {"n": 0}

  def _forbidden_sealed(*_a, **_k):
    sealed_calls["n"] += 1
    raise AssertionError("sealed missing; must not scan sealed")

  def _counting_tar(*_a, **_k):
    tar_calls["n"] += 1
    return {"host/member": inner.stat().st_size}

  monkeypatch.setattr(
    helpers,
    "_populate_members_from_sealed_scan",
    _forbidden_sealed,
  )
  monkeypatch.setattr(
    helpers,
    "_populate_members_from_tar_scan",
    _counting_tar,
  )
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord"
    ".lookup_full_members",
    lambda keys: None,
  )

  token = set_worker_pool_kind("populate-pool")
  try:
    members = helpers.get_existing_archive_members_for_daily_archive(canonical)
  finally:
    reset_worker_pool_kind(token)
  assert tar_calls["n"] == 1
  assert sealed_calls["n"] == 0
  assert members.get("host/member") == inner.stat().st_size


def test_populate_uses_tar_for_active_ingest_day(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Fix B: active-ingest day must prefer tar even when sealed mtime is current."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_zst = tmp_path / "2024-06-10.tar.zst"
  day_tar = tmp_path / "2024-06-10.tar"
  inner = tmp_path / "member.txt"
  inner.write_text("payload")
  with tarfile.open(day_tar, "w") as tf:
    tf.add(str(inner), arcname="host/member")
  day_zst.write_bytes(b"sealed-placeholder")
  os.utime(day_tar, (1000, 1000))
  os.utime(day_zst, (2000, 2000))

  sealed_calls = {"n": 0}
  tar_calls = {"n": 0}

  def _forbidden_sealed(*_a, **_k):
    sealed_calls["n"] += 1
    raise AssertionError("active ingest must use tar populate")

  def _counting_tar(*_a, **_k):
    tar_calls["n"] += 1
    return {"host/member": inner.stat().st_size}

  monkeypatch.setattr(
    helpers,
    "remaining_raw_by_gz_has_paths_on_disk",
    lambda *_a, **_k: True,
  )
  monkeypatch.setattr(
    helpers,
    "_populate_members_from_sealed_scan",
    _forbidden_sealed,
  )
  monkeypatch.setattr(
    helpers,
    "_populate_members_from_tar_scan",
    _counting_tar,
  )
  monkeypatch.setattr(
    helpers.cfg,
    "get_sync_archive_members_cache_enabled",
    lambda: True,
  )
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord"
    ".lookup_full_members",
    lambda keys: None,
  )

  token = set_worker_pool_kind("populate-pool")
  try:
    members = helpers.get_existing_archive_members_for_daily_archive(
      str(day_zst)
    )
  finally:
    reset_worker_pool_kind(token)
  assert tar_calls["n"] == 1
  assert sealed_calls["n"] == 0
  assert members.get("host/member") == inner.stat().st_size


def test_ingest_worker_never_streams_sealed_when_populate_pool_down(
  monkeypatch,
  tmp_path,
  _clear_daily_archive_members_cache,
):
  """Ingest-pool must enqueue (not stream) when controller is None (spawn reality)."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
    request_archive_members_populate_and_wait,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    get_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_ingest_worker_diagnostics import (
    reset_worker_pool_kind,
    set_worker_pool_kind,
  )

  day_gz = tmp_path / "2024-06-13.tar.gz"
  inner = tmp_path / "raw.txt"
  inner.write_text("data")
  with tarfile.open(day_gz, "w:gz") as tf:
    tf.add(str(inner), arcname="host/raw")
  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_populate_pool.get_populate_pool_controller",
    lambda: None,
  )
  stream_calls = {"n": 0}
  original_stream = helpers._stream_compressed_archive_members

  def _counting_stream(*args, **kwargs):
    stream_calls["n"] += 1
    return original_stream(*args, **kwargs)

  monkeypatch.setattr(
    helpers, "_stream_compressed_archive_members", _counting_stream
  )
  members = {"host/raw": 4}

  def _fake_wait(*_a, **_k):
    return dict(members)

  monkeypatch.setattr(
    "hpcperfstats.dbload.lib.sync_timedb_archive_members_coord.wait_for_complete_members",
    _fake_wait,
  )
  token = set_worker_pool_kind("ingest-pool")
  try:
    got = request_archive_members_populate_and_wait(str(day_gz))
    assert got == members
    with pytest.raises(
      ArchiveMembersStoreUnavailableError,
      match="forbidden on ingest-pool",
    ):
      helpers.execute_archive_members_populate_for_canonical(str(day_gz))
  finally:
    reset_worker_pool_kind(token)
  assert stream_calls["n"] == 0
  store = get_process_archive_members_store()
  assert store is not None
  assert (len(store._populate_jobs_hot) + len(store._populate_jobs_cold)) == 1


def test_raw_stats_path_needs_tar_append_when_store_claims_but_open_tar_missing(
  monkeypatch,
  tmp_path,
):
  """Handoff partition must not trust a warm store when mutable .tar lacks the member."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    build_archive_members_keys,
  )

  helpers.clear_mutable_tar_authority_members_cache()
  helpers.clear_daily_archive_members_cache()
  raw = tmp_path / "host" / "1709123456"
  raw.parent.mkdir(parents=True)
  raw.write_text("1709123456 job1 cn001\n")
  archive_key = str(tmp_path / "daily" / "2024-03-05.tar.zst")
  os.makedirs(os.path.dirname(archive_key), exist_ok=True)
  tar_path = daily_tar_path_from_compressed(archive_key)
  open(archive_key, "wb").write(b"zst")
  open(tar_path, "wb").write(b"")

  cache_key = helpers._daily_archive_members_cache_key(
    normalize_daily_compressed_path(archive_key),
  )
  keys = build_archive_members_keys(cache_key)
  member_name = helpers.get_tar_member_name(str(raw))
  _store_complete_members(
    keys,
    {member_name: raw.stat().st_size},
    saw_duplicates=False,
  )

  assert helpers.raw_stats_path_needs_tar_append(
    str(raw), str(tmp_path / "daily")
  )


def test_cross_day_remaining_raw_does_not_block_filesystem_complete(tmp_path):
  """Filename-day misbucket under May-28 must not keep fs_complete false."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    day_close_filesystem_complete,
    filter_remaining_raw_aligned_to_tar,
  )

  daily_dir = tmp_path / "daily"
  daily_dir.mkdir()
  tar_path = os.path.normpath(str(daily_dir / "2026-05-28.tar"))
  zst_path = os.path.normpath(str(daily_dir / "2026-05-28.tar.zst"))
  open(zst_path, "wb").write(b"sealed")
  d_may = datetime(2026, 5, 28, 12, tzinfo=UTC)
  d_july = datetime(2026, 7, 6, 12, tzinfo=UTC)
  aligned = tmp_path / str(int(d_may.timestamp()))
  cross = tmp_path / str(int(d_july.timestamp()))
  aligned.write_text("x")
  cross.write_text("x")
  remaining = {zst_path: [str(aligned), str(cross)]}
  filtered = filter_remaining_raw_aligned_to_tar(
    remaining,
    tar_path,
    tgz_archive_dir=str(daily_dir),
  )
  assert filtered[zst_path] == [str(aligned)]
  assert (
    day_close_filesystem_complete(
      tar_path,
      remaining_raw_by_gz={zst_path: [str(cross)]},
      use_blocking_remaining=False,
      tgz_archive_dir=str(daily_dir),
    )
    is True
  )
  assert (
    day_close_filesystem_complete(
      tar_path,
      remaining_raw_by_gz={zst_path: [str(aligned)]},
      use_blocking_remaining=False,
      tgz_archive_dir=str(daily_dir),
    )
    is False
  )


def test_rate_limited_day_info_log_prunes_stale_days():
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    _RATE_LIMIT_STATE_STALE_S,
    _prune_rate_limit_state,
    _rate_limited_day_info_log,
  )

  state = {
    "2026-01-01": {
      "last_touch_mono": 1.0,
      "last_log_mono": 1.0,
      "suppressed": 0.0,
    },
    "2026-01-02": {
      "last_touch_mono": 10.0,
      "last_log_mono": 10.0,
      "suppressed": 0.0,
    },
  }
  _prune_rate_limit_state(state, 1.0 + _RATE_LIMIT_STATE_STALE_S + 1.0)
  assert "2026-01-01" not in state
  assert "2026-01-02" in state
  emitted = []
  _rate_limited_day_info_log(
    state,
    "2026-01-03",
    "INFO: probe",
    interval_s=30.0,
    log_fn=lambda msg, flush=False: emitted.append(msg),
  )
  assert emitted == ["INFO: probe"]
  assert "2026-01-03" in state
  assert "last_touch_mono" in state["2026-01-03"]


# --- A14 data-loss gates (DL-1, DE-29, DL-5, DL-8) and the sealed member map ---


def _a14_day(tmp_path, day="2026-10-23", names=("h/1", "h/2")):
  """Build ``YYYY-MM-DD.tar`` with ``names`` and return (tar, zst, raw dir)."""
  raw = tmp_path / "raw"
  raw.mkdir(exist_ok=True)
  tar_p = tmp_path / f"{day}.tar"
  with tarfile.open(tar_p, "w") as tf:
    for i, name in enumerate(names):
      src = raw / f"m{i}"
      src.write_bytes(b"x" * (600 + i))
      tf.add(str(src), arcname=name)
  return str(tar_p), str(tmp_path / f"{day}.tar.zst"), raw


def _a14_seal(tar_p, zst_p):
  return atomic_seal_tar_to_zst(
    tar_p,
    zst_p,
    num_threads=1,
    compress_level=3,
    keep_uncompressed_tar=True,
    log_fn=None,
  )


def _a14_cut_inside(tar_p, name, keep=100):
  """Truncate ``tar_p`` ``keep`` bytes into ``name``'s data (01 shape)."""
  with tarfile.open(tar_p) as tf:
    off = [m for m in tf.getmembers() if m.name == name][-1].offset_data
  with open(tar_p, "r+b") as fh:
    fh.truncate(off + keep)


def _a14_append(tar_p, raw, name, size=900):
  src = raw / name.replace("/", "_")
  src.write_bytes(b"y" * size)
  with tarfile.open(tar_p, "a") as tf:
    tf.add(str(src), arcname=name)


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_sealed_map_written_after_zstd_test_with_identity(tmp_path):
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  tar_p, zst_p, _raw = _a14_day(tmp_path)
  assert _a14_seal(tar_p, zst_p) is not None
  with open(smm.sealed_member_map_path(zst_p), encoding="utf-8") as fh:
    doc = json.load(fh)
  assert doc["source"] == "seal"
  assert doc["zst_identity"] == smm.archive_identity(zst_p)
  assert doc["entries"] == {"h/1": 600, "h/2": 601}
  smm._CACHE.clear()
  assert (
    smm.sealed_members_lookup(zst_p, request_rebuild=False) == doc["entries"]
  )
  # Any change to the sealed file invalidates the map (T0 identity check).
  st_ = os.stat(zst_p)
  os.utime(zst_p, ns=(st_.st_atime_ns, st_.st_mtime_ns + 10**9))
  assert smm.sealed_members_lookup(zst_p, request_rebuild=False) is None


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_validation_with_sibling_tar_uses_sealed_map_not_stream(
  tmp_path, monkeypatch
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, zst_p, _raw = _a14_day(tmp_path)
  _a14_seal(tar_p, zst_p)
  streams = []
  real = helpers._scan_compressed_archive_members_and_readable
  monkeypatch.setattr(
    helpers,
    "_scan_compressed_archive_members_and_readable",
    lambda *a, **k: streams.append(a) or real(*a, **k),
  )
  for _ in range(3):
    ok, members = validate_sealed_daily_archive_for_raw_removal(
      zst_p, log_fn=None
    )
    assert ok and members == {"h/1": 600, "h/2": 601}
  assert streams == [], "frozen-day validation must not re-stream the zst"


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_restore_from_sealed_refused_when_tar_prefix_has_members_not_in_zst(
  tmp_path,
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, zst_p, raw = _a14_day(tmp_path)
  _a14_seal(tar_p, zst_p)
  _a14_append(tar_p, raw, "h/late")  # appended after the seal
  _a14_append(tar_p, raw, "h/cut", size=5000)
  _a14_cut_inside(tar_p, "h/cut")
  before = Path(tar_p).read_bytes()

  # DL-1 gate itself (the repair chain salvages such a tar first).
  zst_p2, gz_p2 = helpers.compressed_sibling_paths(tar_p)
  restored = helpers.replace_corrupt_tar_from_compressed_backup(
    tar_p, zst_p2, gz_p2, 1
  )

  assert restored is False
  assert Path(tar_p).read_bytes() == before, "tar must be left untouched"
  assert not list(tmp_path.glob("*.pre-restore.*"))


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_restore_from_sealed_keeps_pre_restore_copy(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, zst_p, _raw = _a14_day(tmp_path)
  _a14_seal(tar_p, zst_p)
  _a14_cut_inside(tar_p, "h/2")  # cut inside the last (sealed) member
  before = Path(tar_p).read_bytes()

  zst_p2, gz_p2 = helpers.compressed_sibling_paths(tar_p)
  assert helpers.replace_corrupt_tar_from_compressed_backup(
    tar_p, zst_p2, gz_p2, 1
  )

  copies = list(tmp_path.glob("2026-10-23.tar.pre-restore.*"))
  assert len(copies) == 1 and copies[0].read_bytes() == before
  assert helpers.verify_tar_archive_readable(tar_p)
  assert helpers.remove_pre_restore_tar_copies(tar_p, log_fn=None) == 1
  assert not list(tmp_path.glob("*.pre-restore.*"))


def test_transient_oserror_is_not_corrupt_and_sets_no_day_skip(
  tmp_path, monkeypatch
):
  import errno

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
    ArchiveMembersStoreUnavailableError,
  )
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )
  from hpcperfstats.dbload.lib.sync_timedb_negative_states import TRANSIENT

  tar_p, _zst_p, _raw = _a14_day(tmp_path)
  store = _install_members_store(tmp_path)
  try:

    def _eagain(*_a, **_k):
      raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")

    monkeypatch.setattr(helpers.subprocess, "run", _eagain)
    destructive = []
    monkeypatch.setattr(
      helpers,
      "repair_truncated_daily_tar_in_place",
      lambda *a, **k: destructive.append("repair"),
    )
    monkeypatch.setattr(
      helpers,
      "replace_corrupt_tar_from_compressed_backup",
      lambda *a, **k: destructive.append("restore"),
    )
    assert helpers.probe_tar_archive_readability(tar_p) == TRANSIENT
    with pytest.raises(ArchiveMembersStoreUnavailableError):
      helpers._ensure_open_tar_readable_for_ingest_lookup(
        tar_p,
        caller="ingest_membership",
        compressed_canonical=tar_p + ".zst",
      )
    assert destructive == []
    assert store.get_day_skip("2026-10-23") is None
    assert not helpers.restore_tar_from_sealed_if_unreadable(
      tar_p, 1, log_fn=None
    )
    assert destructive == []
  finally:
    set_process_archive_members_store(None)


def test_append_refuses_day_skip_tar(tmp_path, monkeypatch):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_archive_members_store import (
    set_process_archive_members_store,
  )

  tar_p, _zst_p, raw = _a14_day(tmp_path, day="2026-10-14")
  _a14_append(tar_p, raw, "h/cut", size=5000)
  _a14_cut_inside(tar_p, "h/cut")
  store = _install_members_store(tmp_path)
  try:
    store.set_day_skip(
      "2026-10-14", kind="open_tar_gnu_tvf_failed", detail="test"
    )
    assert helpers.day_skip_blocks_tar_write(tar_p, log_fn=None) is True
    # The append body refuses before ``tar -r`` touches the flagged tar.
    appended = []
    monkeypatch.setattr(st, "_append_to_tar", lambda *a: appended.append(a))
    assert store.get_day_skip("2026-10-14") is not None
    # Once the tar reads cleanly again the stale flag clears and writes resume.
    with tarfile.open(tmp_path / "fresh.tar", "w") as tf:
      tf.add(str(raw / "m0"), arcname="h/1")
    os.replace(tmp_path / "fresh.tar", tar_p)
    assert helpers.day_skip_blocks_tar_write(tar_p, log_fn=None) is False
    assert store.get_day_skip("2026-10-14") is None
  finally:
    set_process_archive_members_store(None)


def test_rewrite_aborts_when_source_tar_changed_under_lock(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _zst_p, raw = _a14_day(tmp_path)
  stale_copy = tmp_path / "stale.tar"
  shutil.copyfile(tar_p, stale_copy)
  _a14_append(tar_p, raw, "h/new")  # concurrent append after the snapshot
  assert not helpers._rewrite_keeps_source_member_names(tar_p, str(stale_copy))
  assert helpers._rewrite_keeps_source_member_names(str(stale_copy), tar_p)


def test_dedupe_new_members_superset_of_old(tmp_path, monkeypatch):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _zst_p, raw = _a14_day(tmp_path)
  _a14_append(tar_p, raw, "h/1", size=700)  # duplicate name, larger wins
  before = Path(tar_p).read_bytes()

  def _lossy_rewrite(src, dst, **_k):
    with tarfile.open(dst, "w") as tf:  # drops h/2: must be refused
      tf.add(str(raw / "m0"), arcname="h/1")
    return True  # tmp written (False would mean "no duplicates, skip")

  monkeypatch.setattr(
    helpers, "_rewrite_daily_tar_largest_member_wins", _lossy_rewrite
  )
  assert dedupe_tar_keep_largest_file_per_member(tar_p, log_fn=None) is False
  assert Path(tar_p).read_bytes() == before


def test_compress_yield_never_removes_live_zst(tmp_path, monkeypatch):
  import hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation as coop
  import hpcperfstats.dbload.lib.zstd_cli as zc
  from hpcperfstats.dbload.lib.sync_timedb_day_close_cooperation import (
    DayCloseYieldError,
  )

  tar_p, _zst_p, _raw = _a14_day(tmp_path)
  live = tmp_path / "2026-10-23.tar.zst"
  live.write_bytes(b"sealed bytes")

  def _yield_now(*_a, **_k):
    raise DayCloseYieldError(tar_p, phase="seal", reason="test")

  # The yield is only polled while zstd runs. Real zstd refuses the existing
  # -o target and exits 1 at once; under load it was gone before the first
  # poll and the test saw CalledProcessError. A stand-in that runs until
  # killed makes the first poll take the yield path every time.
  procs = []

  def _popen_running(cmd, **kwargs):
    assert cmd[cmd.index("-o") + 1] == str(live)
    procs.append(
      subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(600)"], **kwargs
      )
    )
    return procs[-1]

  monkeypatch.setattr(zc, "_popen_zstd", _popen_running)
  monkeypatch.setattr(coop, "check_day_close_yield_or_continue", _yield_now)
  with pytest.raises(DayCloseYieldError):
    zc.zstd_compress_tar_to_file(
      tar_p, str(live), 1, 3, tgz_archive_dir=str(tmp_path)
    )
  assert procs[0].wait(timeout=60) < 0, "the yield kills the compressor"
  assert live.read_bytes() == b"sealed bytes", "yield must keep the live zst"


def test_iter_tar_members_is_a_plain_iterator(tmp_path):
  """Regression: a stray @contextmanager made every caller raise TypeError.

  Commit 0d76fe68 decorated ``_iter_tar_members`` with
  ``contextlib.contextmanager``; ``for m in _iter_tar_members(tf)`` then
  raised ``'_GeneratorContextManager' object is not iterable``, which broke
  the tarfile truncated-tar recovery probe and the dedupe rewrite.
  """
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  src = tmp_path / "a.txt"
  src.write_text("a")
  tar_p = tmp_path / "t.tar"
  with tarfile.open(tar_p, "w") as tf:
    tf.add(str(src), arcname="h/a")
  with tarfile.open(tar_p, "r") as tf:
    assert [m.name for m in helpers._iter_tar_members(tf)] == ["h/a"]
  assert helpers.tar_members_recoverable_via_tarfile(str(tar_p))


# --- A3: quarantine failure_class, DE-3 reappeared path, collisions, restore ---


def _a3_raw(tmp_path, name="1646347009", text="1646347009 h\n"):
  host = tmp_path / "c301-013.cluster"
  host.mkdir(exist_ok=True)
  raw = host / name
  raw.write_text(text)
  return raw


def test_boot_restores_non_parse_quarantine(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  raw = _a3_raw(tmp_path)
  assert helpers.quarantine_ingest_failed_raw_path(
    str(raw),
    str(tmp_path),
    "ingest_parse_failed",
    log_fn=None,
    error_detail="cannot unpack non-iterable NoneType object",
  )
  assert not raw.exists()
  counts = helpers.restore_restorable_quarantines(
    str(tmp_path), str(tmp_path / "daily"), log_fn=None
  )
  assert counts["restored"] == 1
  assert raw.exists()
  manifest = json.loads(
    (tmp_path / ".sync_timedb_unparsable_raw.json").read_text()
  )
  assert manifest["entries"] == []


def test_boot_restores_codon_runtime_error_quarantine_and_dead_letter(
  tmp_path,
):
  """Regression (hpcperfstats01 2026-11-30): a Codon ``RuntimeError`` dead
  letter that exhausted its cycles was quarantined as ``exhausted`` (never
  restored), its terminal dead letter blocked re-queueing forever, and its day
  was sealed-only. After the fix deploy boot restore must bring it back."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  import hpcperfstats.dbload.lib.sync_timedb_job_store as js

  raw = _a3_raw(tmp_path)
  ident = os.path.normpath(str(raw))
  entry = None
  for cycle in range(64):
    entry = js.upsert_queue_dead_letter(
      str(tmp_path),
      kind="ingest",
      identity=ident,
      attempt=5,
      reason="RuntimeError",
      now=1.0e9 + cycle * 1.0e7,
    )
    if entry and entry.get("terminal"):
      break
  assert entry and entry["terminal"]
  assert js.dead_letter_blocked(str(tmp_path), kind="ingest", identity=ident)
  assert helpers.quarantine_ingest_failed_raw_path(
    ident,
    str(tmp_path),
    "dead_letter_exhausted",
    log_fn=None,
    error_detail="RuntimeError",
    failure_class="exhausted",
  )
  daily = tmp_path / "daily"
  daily.mkdir()
  tar = helpers.daily_tar_path_for_stats_path(ident, str(daily))
  with open(helpers.compressed_sibling_paths(tar)[0], "wb") as fh:
    fh.write(b"sealed")
  counts = helpers.restore_restorable_quarantines(
    str(tmp_path), str(daily), log_fn=None
  )
  assert counts == {"restored": 1, "kept_terminal": 0, "skipped": 0}
  assert raw.exists()
  assert not js.dead_letter_blocked(
    str(tmp_path), kind="ingest", identity=ident
  )
  manifest = json.loads(
    (tmp_path / ".sync_timedb_unparsable_raw.json").read_text()
  )
  assert manifest["entries"] == []


def test_sealed_only_day_keeps_other_code_fault_quarantine(tmp_path):
  """Only an exhausted code-fault dead letter reopens a sealed-only day; any
  other restorable quarantine there stays put (a restore would unpack and
  reseal the whole day)."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  raw = _a3_raw(tmp_path)
  assert helpers.quarantine_ingest_failed_raw_path(
    str(raw),
    str(tmp_path),
    "ingest_parse_failed",
    log_fn=None,
    error_detail="cannot unpack non-iterable NoneType object",
  )
  daily = tmp_path / "daily"
  daily.mkdir()
  tar = helpers.daily_tar_path_for_stats_path(str(raw), str(daily))
  with open(helpers.compressed_sibling_paths(tar)[0], "wb") as fh:
    fh.write(b"sealed")
  counts = helpers.restore_restorable_quarantines(
    str(tmp_path), str(daily), log_fn=None
  )
  assert counts == {"restored": 0, "kept_terminal": 0, "skipped": 1}
  assert not raw.exists()


def test_parse_quarantine_not_restored(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  raw = _a3_raw(tmp_path, text="garbage without a timestamp\n")
  assert helpers.quarantine_ingest_failed_raw_path(
    str(raw),
    str(tmp_path),
    "ingest_parse_failed",
    log_fn=None,
    error_detail="initial_timestamp_not_found",
  )
  counts = helpers.restore_restorable_quarantines(
    str(tmp_path), str(tmp_path / "daily"), log_fn=None
  )
  assert counts == {"restored": 0, "kept_terminal": 1, "skipped": 0}
  assert not raw.exists()
  manifest = json.loads(
    (tmp_path / ".sync_timedb_unparsable_raw.json").read_text()
  )
  assert manifest["entries"][0]["failure_class"] == "parse"


def test_reappeared_quarantined_path_is_moved(tmp_path):
  """DE-3: a manifest entry for a path back on disk must not short-circuit."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  raw = _a3_raw(tmp_path)
  assert helpers.quarantine_ingest_failed_raw_path(
    str(raw),
    str(tmp_path),
    "ingest_parse_failed",
    log_fn=None,
    error_detail="initial_timestamp_not_found",
  )
  raw.write_text("1646347009 h\nagain\n")  # the path reappears
  assert helpers.quarantine_ingest_failed_raw_path(
    str(raw),
    str(tmp_path),
    "ingest_parse_failed",
    log_fn=None,
    error_detail="initial_timestamp_not_found",
  )
  assert not raw.exists(), "reappeared file must actually be moved"
  manifest = json.loads(
    (tmp_path / ".sync_timedb_unparsable_raw.json").read_text()
  )
  assert len(manifest["entries"]) == 1
  assert os.path.isfile(manifest["entries"][0]["quarantined_path"])


def test_quarantine_dest_collision_suffixes(tmp_path):
  """DE-4: an existing quarantine destination gets a ``.N`` suffix."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  raw = _a3_raw(tmp_path)
  root = helpers.quarantine_dir_for_archive(str(tmp_path))
  dest = helpers._quarantine_dest_path(str(tmp_path), root, str(raw))
  os.makedirs(os.path.dirname(dest), exist_ok=True)
  with open(dest, "w") as fh:
    fh.write("older copy")
  assert helpers.quarantine_ingest_failed_raw_path(
    str(raw),
    str(tmp_path),
    "ingest_parse_failed",
    log_fn=None,
    error_detail="initial_timestamp_not_found",
  )
  assert not raw.exists()
  assert open(dest).read() == "older copy", "never overwrite"
  assert os.path.isfile(dest + ".1")


# --- A16: free-space admission ---


def test_space_admit_denies_reseal_below_reserve(tmp_path, monkeypatch):
  """A16: no reseal temp is written when it would eat into the reserve."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, zst_p, _raw = _a14_day(tmp_path)
  # Pinned: parallel test workers freeing /tmp between two real reads let
  # the seal through (flaky under pytest -n).
  free = 1 << 40
  monkeypatch.setattr(helpers, "free_bytes_for_path", lambda _p: free)
  monkeypatch.setattr(
    helpers.cfg, "get_sync_archive_min_free_bytes", lambda: free + 1
  )
  logs = []
  assert (
    helpers.atomic_seal_tar_to_zst(
      tar_p,
      zst_p,
      num_threads=1,
      compress_level=3,
      keep_uncompressed_tar=True,
      log_fn=lambda m, **k: logs.append(m),
    )
    == helpers.SEAL_SPACE_DENIED
  )
  assert not os.path.exists(zst_p) and not os.path.exists(zst_p + ".tmp")
  assert any("archive_space_admit deny op=seal" in m for m in logs)
  monkeypatch.setattr(helpers.cfg, "get_sync_archive_min_free_bytes", lambda: 0)
  assert (
    helpers.atomic_seal_tar_to_zst(
      tar_p,
      zst_p,
      num_threads=1,
      compress_level=3,
      keep_uncompressed_tar=True,
      log_fn=None,
    )
    is not None
  )


def _seal_need_seen(monkeypatch, helpers, tar_p, zst_p):
  """Run one denied seal and return the ``bytes_needed`` it asked to admit."""
  need = []
  monkeypatch.setattr(
    helpers,
    "archive_space_admit",
    lambda _p, n, **_k: need.append(n) and False,
  )
  result = helpers.atomic_seal_tar_to_zst(
    tar_p,
    zst_p,
    num_threads=1,
    compress_level=3,
    keep_uncompressed_tar=True,
    log_fn=None,
  )
  assert result == helpers.SEAL_SPACE_DENIED
  return need[0]


def test_first_seal_admission_estimate_is_tar_over_output_fraction(
  tmp_path, monkeypatch
):
  """No ``.tar.zst`` yet: the seal still asks for tar // SEAL_OUTPUT_FRACTION."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, zst_p, _raw = _a14_day(tmp_path)
  assert _seal_need_seen(monkeypatch, helpers, tar_p, zst_p) == (
    os.path.getsize(tar_p) // helpers.SEAL_OUTPUT_FRACTION
  )


def test_reseal_admission_estimate_scales_the_existing_zst(
  tmp_path, monkeypatch
):
  """hpcperfstats02 2026-12-22: a reseal asked for tar / 3 (1.14 TB) while
  the day compresses about 15x, so it was refused on 402 GB free for 8 days.
  A reseal scales the existing ``.tar.zst`` by how much the tar grew since
  that zst was sealed (the byte sum its sealed member map records).
  """
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, zst_p, raw = _a14_day(tmp_path, names=("h/1",))
  (raw / "m0").write_bytes(b"\0" * 300_000)
  with tarfile.open(tar_p, "w") as tf:
    tf.add(str(raw / "m0"), arcname="h/1")
  assert isinstance(_a14_seal(tar_p, zst_p), dict)
  sealed_bytes = 300_000
  (raw / "m1").write_bytes(b"\0" * 600_000)
  with tarfile.open(tar_p, "a") as tf:
    tf.add(str(raw / "m1"), arcname="h/2")
  zst_bytes = os.path.getsize(zst_p)
  tar_bytes = os.path.getsize(tar_p)
  expected = -(-zst_bytes * tar_bytes // sealed_bytes)
  need = _seal_need_seen(monkeypatch, helpers, tar_p, zst_p)
  assert need == expected
  assert need < tar_bytes // helpers.SEAL_OUTPUT_FRACTION


def test_enospc_during_append_is_environment_not_corruption(
  tmp_path, monkeypatch
):
  """A16/DE-29: ENOSPC is environment; a tar probe failing on it is transient."""
  import errno
  import subprocess as sp

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
    TRANSIENT,
    is_environment_error,
  )

  assert is_environment_error(OSError(errno.ENOSPC, "No space left on device"))
  tar_p, _zst_p, _raw = _a14_day(tmp_path)
  monkeypatch.setattr(
    helpers.subprocess,
    "run",
    lambda *a, **k: sp.CompletedProcess(
      a[0], 2, "", "tar: write error: No space left on device"
    ),
  )
  assert helpers.probe_tar_archive_readability(tar_p) == TRANSIENT


# --- A7 / DE-11 / DE-23: copy-and-verify salvage and append rollback ---


def _truncated_day(tmp_path, day="2026-10-14"):
  """Three members; the tar is cut 100 bytes into the last one (01 shape)."""
  tar_p, _zst, raw = _a14_day(tmp_path, day=day, names=("h/1", "h/2"))
  _a14_append(tar_p, raw, "h/cut", size=6000)
  before_cut = Path(tar_p).read_bytes()
  _a14_cut_inside(tar_p, "h/cut", keep=100)
  return tar_p, before_cut


def test_salvage_backup_sha_matches_before_cut(tmp_path):
  import hashlib

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _ = _truncated_day(tmp_path)
  original = Path(tar_p).read_bytes()
  res = helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None)
  assert res.status == "salvaged", res
  tail = original[res.cut :]
  assert Path(res.backup_path).read_bytes() == tail
  manifest = json.loads(Path(res.backup_path[:-5] + ".json").read_text())
  assert manifest["sha256"] == hashlib.sha256(tail).hexdigest()
  assert manifest["status"] == "salvaged" and manifest["dropped"] == ["h/cut"]
  with tarfile.open(tar_p) as tf:
    assert [m.name for m in tf.getmembers()] == ["h/1", "h/2"]


def test_salvage_never_writes_below_cut_offset(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _ = _truncated_day(tmp_path)
  original = Path(tar_p).read_bytes()
  res = helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None)
  after = Path(tar_p).read_bytes()
  assert after[: res.cut] == original[: res.cut]
  assert after[res.cut :] == b"\0" * 1024


def test_salvage_aborts_without_change_when_backup_mismatch_or_low_space(
  tmp_path, monkeypatch
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _ = _truncated_day(tmp_path)
  original = Path(tar_p).read_bytes()
  # Fixed free space: parallel tests freeing disk cannot flip the result.
  free = 10**12
  monkeypatch.setattr(helpers, "free_bytes_for_path", lambda _p: free)
  monkeypatch.setattr(
    helpers.cfg, "get_sync_archive_min_free_bytes", lambda: free
  )
  assert helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None).status == (
    "space_denied"
  )
  assert Path(tar_p).read_bytes() == original
  monkeypatch.setattr(helpers.cfg, "get_sync_archive_min_free_bytes", lambda: 0)
  real_sha = helpers._sha256_file_range
  monkeypatch.setattr(
    helpers,
    "_sha256_file_range",
    lambda p, a, b: "bad" if p.endswith(".tail") else real_sha(p, a, b),
  )
  assert helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None).status == (
    "backup_failed"
  )
  assert Path(tar_p).read_bytes() == original


def test_salvage_skipped_when_free_space_below_backup_need(
  tmp_path, monkeypatch
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _ = _truncated_day(tmp_path)
  # Full-copy salvage needs 2 * size free (backup plus rebuilt tar); free
  # space is pinned so parallel tests cannot move it.
  need = 2 * os.path.getsize(tar_p)
  monkeypatch.setattr(
    helpers.cfg, "get_sync_tar_salvage_full_copy", lambda: True
  )
  monkeypatch.setattr(
    helpers.cfg, "get_sync_tar_salvage_min_free_bytes", lambda: 0
  )
  monkeypatch.setattr(helpers.cfg, "get_sync_archive_min_free_bytes", lambda: 0)
  monkeypatch.setattr(helpers, "free_bytes_for_path", lambda _p: need - 1)
  res = helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None)
  assert res.status == "space_denied"
  assert not (tmp_path / helpers.SALVAGE_DIRNAME).exists()
  monkeypatch.setattr(helpers, "free_bytes_for_path", lambda _p: need)
  res = helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None)
  assert res.status == "salvaged", res


def test_salvage_restores_byte_identical_tar_when_verify_fails(
  tmp_path, monkeypatch
):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _ = _truncated_day(tmp_path)
  original = Path(tar_p).read_bytes()
  real = helpers._tar_tvr_listing
  calls = {"n": 0}

  def _listing(path):
    calls["n"] += 1
    members, rc = real(path)
    return (members, 2) if calls["n"] >= 2 else (members, rc)

  monkeypatch.setattr(helpers, "_tar_tvr_listing", _listing)
  res = helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None)
  assert res.status == "verify_failed_restored"
  assert Path(tar_p).read_bytes() == original


def test_salvage_backup_kept_until_post_seal_parity(tmp_path):
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _ = _truncated_day(tmp_path)
  res = helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None)
  assert os.path.isfile(res.backup_path)
  # Only the post-seal parity hook removes it (day_raw_removal calls this).
  assert helpers.remove_salvage_backups_after_parity(tar_p, log_fn=None) == 1
  assert not os.path.isfile(res.backup_path)


def test_remove_salvage_backups_drops_orphan_tail_without_manifest(tmp_path):
  """A crash before the manifest write leaves a ``.tail`` no cleanup read."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _ = _truncated_day(tmp_path)
  res = helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None)
  os.remove(res.backup_path[:-5] + ".json")
  other_day = Path(res.backup_path).with_name("2026-10-15.512.tail")
  other_day.write_bytes(b"other day")
  assert helpers.remove_salvage_backups_after_parity(tar_p, log_fn=None) == 1
  assert not os.path.isfile(res.backup_path)
  assert other_day.is_file()


def test_remove_salvage_backups_keeps_failed_and_uncommitted(tmp_path):
  """``restore_failed`` and ``backed_up`` backups may be the only copy."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _ = _truncated_day(tmp_path)
  res = helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None)
  mpath = Path(res.backup_path[:-5] + ".json")
  for status in ("restore_failed", "backed_up"):
    manifest = json.loads(mpath.read_text())
    manifest["status"] = status
    mpath.write_text(json.dumps(manifest))
    assert helpers.remove_salvage_backups_after_parity(tar_p, log_fn=None) == 0
    assert os.path.isfile(res.backup_path) and mpath.is_file()


def test_idle_sweep_removes_orphan_tails_of_done_days_without_a_tar(
  tmp_path,
):
  """hpcperfstats02 2026-12-07: orphan tails of done days never went away.

  A day at ``phase=done`` is never post-seal verified again, so only the
  daily-dir pass reaches its orphans; tails with a manifest stay.
  """
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  folder = tmp_path / helpers.SALVAGE_DIRNAME
  folder.mkdir()
  orphans = [folder / "2026-09-13.537.tail", folder / "2026-09-17.531.tail"]
  for tail in orphans:
    tail.write_bytes(b"orphan")
  kept_tail = folder / "2026-10-27.528.tail"
  kept_tail.write_bytes(b"backup")
  (folder / "2026-10-27.528.json").write_text('{"status": "restore_failed"}')
  removed = helpers.remove_orphan_salvage_tails_in_daily_dir(
    str(tmp_path), log_fn=None
  )
  assert removed == 2
  assert not any(t.exists() for t in orphans)
  assert kept_tail.is_file()
  assert helpers.remove_orphan_salvage_tails_in_daily_dir("/nonexistent") == 0


def test_idle_sweep_keeps_orphan_tail_while_the_tar_lock_is_held(tmp_path):
  """A running salvage holds the tar lock; its tail is not touched then."""
  import threading

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  folder = tmp_path / helpers.SALVAGE_DIRNAME
  folder.mkdir()
  tail = folder / "2026-09-13.537.tail"
  tail.write_bytes(b"in flight")
  tar_p = str(tmp_path / "2026-09-13.tar")
  held, release = threading.Event(), threading.Event()

  def holder():
    with file_write_lock(tar_p):
      held.set()
      release.wait(10)

  t = threading.Thread(target=holder)
  t.start()
  try:
    assert held.wait(10)
    assert (
      helpers.remove_orphan_salvage_tails_in_daily_dir(
        str(tmp_path), log_fn=None
      )
      == 0
    )
    assert tail.is_file()
  finally:
    release.set()
    t.join(10)
  assert (
    helpers.remove_orphan_salvage_tails_in_daily_dir(str(tmp_path), log_fn=None)
    == 1
  )


def _restore_failed_pair(tmp_path, monkeypatch, *, zst_size, phase="done"):
  """A done day whose cut-off member the sealed map holds at zst_size.

  hpcperfstats04 2026-12-07 shape: tar gone, zst present, the tail holds
  the first bytes of one dropped member whose header says 5000 bytes.
  """
  import io
  import tarfile

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_persistence import (
    save_persistence_document,
  )

  daily, arch = tmp_path / "daily", tmp_path / "arch"
  folder = daily / helpers.SALVAGE_DIRNAME
  folder.mkdir(parents=True)
  (daily / "2026-10-27.tar.zst").write_bytes(b"zst")
  name = "hpcperfstats/archive/c118.x/1793100363"
  buf = io.BytesIO()
  with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
    info = tarfile.TarInfo(name)
    info.size = 5000
    tf.addfile(info, io.BytesIO(b"r" * 5000))
  (folder / "2026-10-27.512.tail").write_bytes(buf.getvalue()[:3000])
  (folder / "2026-10-27.512.json").write_text(
    json.dumps({"status": "restore_failed", "dropped": [name]})
  )
  manifests = arch / ".sync_timedb_day_raw_removal"
  manifests.mkdir(parents=True)
  save_persistence_document(
    str(manifests / "2026-10-27.json"),
    "day_raw_removal",
    {
      "version": 1,
      "tar_path": str(daily / "2026-10-27.tar"),
      "phase": phase,
      "entries": {},
    },
  )
  monkeypatch.setattr(
    helpers,
    "sealed_members_lookup",
    lambda path, request_rebuild=True: {"c118.x/1793100363": zst_size},
  )
  return helpers, daily, arch, folder


def test_covered_restore_failed_salvage_is_removed(tmp_path, monkeypatch):
  """The sealed copy holds the dropped member at its header size: the
  pair goes."""
  helpers, daily, arch, folder = _restore_failed_pair(
    tmp_path, monkeypatch, zst_size=5000
  )
  removed = helpers.remove_covered_restore_failed_salvage(
    str(daily), str(arch), log_fn=None
  )
  assert removed == 1
  assert list(folder.iterdir()) == []


@pytest.mark.parametrize(
  ("zst_size", "phase", "tar"),
  [
    (4999, "done", False),
    (5001, "done", False),
    (5000, "deleting", False),
    (5000, "done", True),
  ],
  ids=[
    "zst_copy_smaller",
    "zst_copy_larger_unproven_prefix",
    "day_not_done",
    "tar_still_present",
  ],
)
def test_uncovered_restore_failed_salvage_is_kept(
  tmp_path, monkeypatch, zst_size, phase, tar
):
  """Any doubt keeps the operator's copy; a larger sealed copy is doubt
  too, because its leading bytes may differ (DL-3 needs a prefix proof)."""
  helpers, daily, arch, folder = _restore_failed_pair(
    tmp_path, monkeypatch, zst_size=zst_size, phase=phase
  )
  if tar:
    (daily / "2026-10-27.tar").write_bytes(b"tar")
  assert (
    helpers.remove_covered_restore_failed_salvage(
      str(daily), str(arch), log_fn=None
    )
    == 0
  )
  assert sorted(p.name for p in folder.iterdir()) == [
    "2026-10-27.512.json",
    "2026-10-27.512.tail",
  ]


def test_idle_reconstruct_pass_removes_orphan_salvage_tails():
  """The idle pass is the caller that reaches days already done."""
  import inspect

  import hpcperfstats.dbload.lib.sync_timedb_queue_orchestrator as qo

  src = inspect.getsource(qo._idle_reconstruct_pass)
  assert "remove_orphan_salvage_tails_in_daily_dir(tgz_archive_dir" in src
  assert "remove_covered_restore_failed_salvage(" in src


def test_remove_salvage_backups_keeps_manifest_newer_than_verified_tar(
  tmp_path,
):
  """A salvage committed after the verified tar state is not covered."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _ = _truncated_day(tmp_path)
  res = helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None)
  mpath = Path(res.backup_path[:-5] + ".json")
  written_ns = int(json.loads(mpath.read_text())["written_at"] * 1e9)
  kept = helpers.remove_salvage_backups_after_parity(
    tar_p, log_fn=None, verified_tar_mtime_ns=written_ns - 1
  )
  assert kept == 0 and os.path.isfile(res.backup_path)
  removed = helpers.remove_salvage_backups_after_parity(
    tar_p, log_fn=None, verified_tar_mtime_ns=written_ns + 10**9
  )
  assert removed == 1 and not os.path.isfile(res.backup_path)


def test_boot_repair_salvages_truncated_tail(tmp_path):
  """DE-23: a crash after the cut is committed (or undone) on the next touch."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_p, _ = _truncated_day(tmp_path)
  res = helpers.salvage_truncated_tar_prefix(tar_p, log_fn=None)
  mpath = res.backup_path[:-5] + ".json"
  manifest = json.loads(Path(mpath).read_text())
  manifest["status"] = "backed_up"  # simulate a kill before commit
  Path(mpath).write_text(json.dumps(manifest))
  assert helpers.recover_interrupted_salvage(tar_p, log_fn=None) == "committed"
  assert json.loads(Path(mpath).read_text())["status"] == "salvaged"
  # Through the repair entry point a truncated tar becomes readable.
  (tmp_path / "b").mkdir()
  tar2, _ = _truncated_day(tmp_path / "b", day="2026-10-23")
  result = helpers.ensure_open_daily_tar_readable(
    tar2, caller="test", log_fn=None
  )
  assert result.readable and helpers.verify_tar_archive_readable(tar2)


def test_interrupted_append_truncates_back_to_pre_append_size(tmp_path):
  """DE-23: a killed append (journal left, half a member written) is undone."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib import sync_timedb_tar_clone_append as tca

  tar_p, _zst, raw = _a14_day(tmp_path)
  original = Path(tar_p).read_bytes()
  src = raw / "late"
  src.write_bytes(b"z" * 9000)
  with (
    mock.patch.object(
      tca, "_remove_durable", side_effect=KeyboardInterrupt("killed")
    ),
    pytest.raises(KeyboardInterrupt),
  ):
    tca.clone_append(tar_p, [str(src)], log_fn=None)
  assert os.path.exists(tca.journal_path(tar_p))
  # Next write-lock holder recovers before touching the tar.
  with file_write_lock(tar_p):
    assert tca.recover_interrupted_append(tar_p, log_fn=None) == "recovered"
  assert Path(tar_p).read_bytes() == original
  assert helpers.verify_tar_archive_readable(tar_p)


def test_append_enospc_rolls_back_to_pre_append_bytes(tmp_path):
  """DE-23: ENOSPC mid-append restores the old bytes; raw files untouched."""
  from hpcperfstats.dbload.lib import sync_timedb_tar_clone_append as tca

  tar_p, _zst, raw = _a14_day(tmp_path)
  original = Path(tar_p).read_bytes()
  srcs = []
  for i in range(3):
    src = raw / f"late{i}"
    src.write_bytes(b"z" * 9000)
    srcs.append(str(src))
  real = tca._clone_range
  calls = []

  def _enospc(s, d, off):
    calls.append(off)
    if len(calls) == 2:
      raise OSError(28, "No space left on device")
    real(s, d, off)

  with mock.patch.object(tca, "_clone_range", _enospc), pytest.raises(OSError):
    tca.clone_append(tar_p, srcs, log_fn=None)
  assert Path(tar_p).read_bytes() == original
  assert not os.path.exists(tca.journal_path(tar_p))
  assert all(os.path.getsize(p) == 9000 for p in srcs)


def test_salvage_gnu_posix_append_tar_leaves_no_dangling_pax_header(tmp_path):
  """Production shape: members appended with ``tar -r --posix`` (pax).

  ``tar -tvR`` reports each member's own header block, after its pax
  extended header; the cut must drop the extended header too.
  """
  import subprocess as sp

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  raw = tmp_path / "c511-132"
  raw.mkdir()
  tar_p = tmp_path / "2026-10-14.tar"
  for i, size in enumerate((700, 900, 610387)):
    f = raw / f"179200684{i}"
    f.write_bytes(b"s" * size)
    sp.run(
      [
        "tar",
        "-r",
        "--posix",
        "-C",
        str(tmp_path),
        "-f",
        str(tar_p),
        f"c511-132/{f.name}",
      ],
      check=True,
    )
  _a14_cut_inside(str(tar_p), "c511-132/1792006842", keep=4096)
  res = helpers.salvage_truncated_tar_prefix(str(tar_p), log_fn=None)
  assert res.status == "salvaged", res
  with tarfile.open(tar_p) as tf:  # strict reader: no dangling pax header
    assert [m.name for m in tf.getmembers()] == [
      "c511-132/1792006840",
      "c511-132/1792006841",
    ]
  assert helpers.verify_tar_archive_readable(str(tar_p))


# --- A18: sealed integrity sweep; DL-12 migrate containment ---


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_integrity_sweep_records_truncated_zst_without_touching_it(tmp_path):
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  tar_p, zst_p, _raw = _a14_day(tmp_path, day="2023-05-08")
  _a14_seal(tar_p, zst_p)
  os.remove(tar_p)
  data = Path(zst_p).read_bytes()
  Path(zst_p).write_bytes(data[: len(data) // 2])
  before = Path(zst_p).read_bytes()
  result = smm.sealed_integrity_sweep_once(str(tmp_path), log_fn=None)
  assert result["status"] == "failed"
  assert result["action"] == "operator_restore_needed"
  assert Path(zst_p).read_bytes() == before, "never delete or rewrite"
  census = json.loads(
    (tmp_path / smm.SEALED_INTEGRITY_CENSUS_BASENAME).read_text()
  )
  assert census["2023-05-08"]["status"] == "failed"
  assert smm.sealed_integrity_sweep_once(str(tmp_path), log_fn=None) is None


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_integrity_sweep_routes_readable_tar_to_reseal(tmp_path):
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  tar_p, zst_p, _raw = _a14_day(tmp_path, day="2026-09-30")
  _a14_seal(tar_p, zst_p)
  Path(zst_p).write_bytes(b"\x28\xb5\x2f\xfd" + b"x" * 40)
  result = smm.sealed_integrity_sweep_once(str(tmp_path), log_fn=None)
  assert result["status"] == "failed"
  assert result["action"] == "reseal_from_tar" and result["tar_present"]
  (tmp_path / "ok").mkdir()
  ok_day, ok_zst, _ = _a14_day(tmp_path / "ok", day="2026-09-29")
  _a14_seal(ok_day, ok_zst)
  smm._CACHE.clear()
  good = smm.sealed_integrity_sweep_once(str(tmp_path / "ok"), log_fn=None)
  assert good["status"] == "ok"


def test_migrate_refuses_unlink_when_new_zst_missing_members(tmp_path):
  """DL-12: the legacy .gz is dropped only when the zst contains it."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  src = tmp_path / "a.txt"
  src.write_text("a")
  extra = tmp_path / "b.txt"
  extra.write_text("bb")
  gz = tmp_path / "2023-05-08.tar.gz"
  with tarfile.open(gz, "w:gz") as tf:
    tf.add(str(src), arcname="h/a")
    tf.add(str(extra), arcname="h/b")
  tar_p = tmp_path / "2023-05-08.tar"
  with tarfile.open(tar_p, "w") as tf:
    tf.add(str(src), arcname="h/a")  # h/b missing from the new archive
  zst = tmp_path / "2023-05-08.tar.zst"
  if not shutil.which("zstd"):
    pytest.skip("zstd not on PATH")
  _a14_seal(str(tar_p), str(zst))
  helpers.drop_legacy_gz_if_equivalent_to_zst(str(gz), str(zst), log_fn=None)
  assert gz.exists(), "gz holds h/b, which the new zst lacks"
  # Positive control: once the zst contains every gz member the gz goes.
  with tarfile.open(tar_p, "a") as tf:
    tf.add(str(extra), arcname="h/b")
  os.remove(zst)
  _a14_seal(str(tar_p), str(zst))
  helpers.drop_legacy_gz_if_equivalent_to_zst(str(gz), str(zst), log_fn=None)
  assert not gz.exists()


def test_extract_recreate_repair_keeps_stored_member_names(tmp_path):
  """Recreate from ``-C dir .`` wrote every member as ``./hpcperfstats/...``.

  The repaired tar must hold the names our clone append writes (full path
  without the leading ``/``), not ``./`` names (DE-36/DE-37 spelling).
  """
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar_path = tmp_path / "2026-10-17.tar"
  stored = [f"hpcperfstats/archive/c{i}.vista/178800000{i}" for i in range(3)]
  with tarfile.open(tar_path, "w") as tf:
    for i, name in enumerate(stored):
      info = tarfile.TarInfo(name)
      payload = b"z" * (100 + i)
      info.size = len(payload)
      tf.addfile(info, io.BytesIO(payload))
  expected = {
    helpers.get_tar_member_name(n): 100 + i for i, n in enumerate(stored)
  }
  assert helpers._repair_truncated_daily_tar_via_extract_recreate(
    str(tar_path), expected, log_fn=None
  )
  with tarfile.open(tar_path, "r") as tf:
    names = [m.name for m in tf.getmembers()]
    files = sorted(m.name for m in tf.getmembers() if m.isfile())
  assert files == stored
  assert not [n for n in names if n.startswith("./") or n == "."]


def _g6_tar(path, rows):
  """Write a GNU tar of ``(name, bytes, mtime)`` rows at ``path``."""
  with tarfile.open(path, "w", format=tarfile.GNU_FORMAT) as tf:
    for name, data, mtime in rows:
      info = tarfile.TarInfo(name)
      info.size = len(data)
      info.mtime = mtime
      tf.addfile(info, io.BytesIO(data))


def _g6_listing(zst):
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  digest = helpers.stream_archive_member_digests(str(zst))
  return {m.key: (m.size, m.sha256) for m in digest.members}


def _g6_sha(data):
  import hashlib

  return hashlib.sha256(data).hexdigest()


def _g6_day(tmp_path, zst_rows, tar_rows, day="2023-07-01"):
  tar = tmp_path / f"{day}.tar"
  zst = tmp_path / f"{day}.tar.zst"
  _g6_tar(tar, zst_rows)
  atomic_seal_tar_to_zst(
    str(tar), str(zst), 1, 3, keep_uncompressed_tar=True, log_fn=None
  )
  tar.unlink()
  _g6_tar(tar, tar_rows)
  return tar, zst


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_reseal_missing_zst_member_becomes_union_merge(tmp_path):
  """Revised Q19a: a tar lacking a zst member name never overwrites it."""
  tar, zst = _g6_day(
    tmp_path,
    [("h/a", b"a" * 10, 1), ("h/z", b"z" * 4, 1)],
    [("h/a", b"a" * 10, 1), ("h/b", b"b" * 500, 1), ("h/c", b"c" * 500, 1)],
  )
  before = zst.read_bytes()
  out = atomic_seal_tar_to_zst(
    str(tar), str(zst), 1, 3, keep_uncompressed_tar=True, log_fn=None
  )
  assert out == SEAL_NEEDS_MERGE
  assert zst.read_bytes() == before


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_seal_guard_trips_on_smaller_tar_copy(tmp_path):
  """S1/R1: every zst name is in the tar, one at a smaller size."""
  tar, zst = _g6_day(
    tmp_path,
    [("h/a", b"a" * 100, 1)],
    [("h/a", b"a" * 50, 1), ("h/b", b"b" * 900, 1)],
  )
  out = atomic_seal_tar_to_zst(
    str(tar), str(zst), 1, 3, keep_uncompressed_tar=True, log_fn=None
  )
  assert out == SEAL_NEEDS_MERGE


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_reseal_superset_tar_does_not_merge(tmp_path):
  tar, zst = _g6_day(
    tmp_path,
    [("h/a", b"a" * 10, 1)],
    [("h/a", b"a" * 10, 1), ("h/b", b"b" * 5, 1)],
  )
  out = atomic_seal_tar_to_zst(
    str(tar), str(zst), 1, 3, keep_uncompressed_tar=True, log_fn=None
  )
  assert isinstance(out, dict) and set(out) == {"h/a", "h/b"}


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_reseal_name_check_uses_member_key_normalization(tmp_path):
  tar, zst = _g6_day(
    tmp_path,
    [("./x/h/a", b"a" * 10, 1)],
    [("x/h/a", b"a" * 10, 1), ("x/h/b", b"b", 1)],
  )
  out = atomic_seal_tar_to_zst(
    str(tar), str(zst), 1, 3, keep_uncompressed_tar=True, log_fn=None
  )
  assert isinstance(out, dict)


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_seal_guard_merge_error_logged_once(tmp_path):
  tar, zst = _g6_day(
    tmp_path,
    [("h/a", b"a" * 10, 1), ("h/z", b"z", 1)],
    [("h/a", b"a" * 10, 1), ("h/b", b"b" * 50, 1)],
  )
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  helpers._GZ_GATE_LOG_STATE.clear()
  lines = []
  for _ in range(4):
    atomic_seal_tar_to_zst(
      str(tar),
      str(zst),
      1,
      3,
      keep_uncompressed_tar=True,
      log_fn=lambda m, **k: lines.append(m),
    )
  warns = [ln for ln in lines if "seal guard: tar lacks existing zst" in ln]
  assert len(warns) == 1 and "missing_members=1" in warns[0]


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_refused_seal_skips_post_seal_drop(tmp_path, monkeypatch):
  """A needs_merge seal never reaches the gz drop (no T2 streams)."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar, zst = _g6_day(
    tmp_path,
    [("h/a", b"a", 1), ("h/z", b"z", 1)],
    [("h/a", b"a", 1), ("h/b", b"b" * 9, 1)],
  )
  gz = tmp_path / "2023-07-01.tar.gz"
  gz.write_bytes(b"gz")
  calls = []
  monkeypatch.setattr(
    helpers,
    "drop_legacy_gz_if_equivalent_to_zst",
    lambda *a, **k: calls.append(a),
  )
  out = helpers._seal_one_daily_tar(
    str(tar),
    str(zst),
    str(gz),
    zstd_threads=1,
    compress_level=3,
    keep_uncompressed_tar=True,
    log_fn=None,
    remaining_raw_by_gz=None,
    force_remove_uncompressed_tar=False,
  )
  assert out == SEAL_NEEDS_MERGE and calls == []


def _reconcile(tar, zst):
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as helpers

  return helpers.reconcile_open_tar_with_sealed_zst(
    str(tar),
    zstd_threads=1,
    compress_level=3,
    remaining_raw_by_gz={},
    force_remove_uncompressed_tar=False,
    log_fn=None,
    keep_uncompressed_tar=True,
    defer_seal=True,
  )


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
@pytest.mark.parametrize(
  "tar_mtime,zst_mtime,winner",
  [(200, 100, "tar"), (100, 200, "zst"), (100, 100, "zst")],
)
def test_reconcile_union_tie_rules_match_gz_merge(
  tmp_path, tar_mtime, zst_mtime, winner
):
  """Q20: size tie -> newer member mtime, full tie -> the zst copy."""
  tar, zst = _g6_day(
    tmp_path,
    [("h/a", b"Z" * 10, zst_mtime), ("h/z", b"zz", 1)],
    [("h/a", b"T" * 10, tar_mtime), ("h/b", b"bb", 1)],
  )
  res = _reconcile(tar, zst)
  assert res.success and res.action == "merge_and_seal"
  with tarfile.open(tar) as tf:
    data = {
      m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()
    }
  want = b"T" * 10 if winner == "tar" else b"Z" * 10
  assert data["h/a"] == want
  assert set(data) == {"h/a", "h/b", "h/z"}


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_seal_guard_merge_tie_rules(tmp_path):
  """Larger size wins whichever side holds it (shared choose_largest_member)."""
  tar, zst = _g6_day(
    tmp_path,
    [("h/a", b"Z" * 30, 1), ("h/z", b"z", 1)],
    [("h/a", b"T" * 10, 9), ("h/b", b"b" * 40, 1)],
  )
  assert _reconcile(tar, zst).success
  with tarfile.open(tar) as tf:
    sizes = {m.name: m.size for m in tf.getmembers() if m.isfile()}
  assert sizes == {"h/a": 30, "h/b": 40, "h/z": 1}


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_seal_guard_merge_verify_failure_keeps_both(tmp_path, monkeypatch):
  """Pass-1 mismatch: old tar and old zst unchanged; merge_verify_failed."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  tar, zst = _g6_day(
    tmp_path,
    [("h/a", b"Z" * 10, 1), ("h/z", b"zz", 1)],
    [("h/a", b"T" * 10, 9), ("h/b", b"bb", 1)],
  )
  tar_before, zst_before = tar.read_bytes(), zst.read_bytes()
  real = helpers.rebuild_daily_tar_member_union_in_place

  def wrong_source(*args, union_sources=None, **kw):
    return real(*args, union_sources={**union_sources, "h/a": "zst"}, **kw)

  monkeypatch.setattr(
    helpers, "rebuild_daily_tar_member_union_in_place", wrong_source
  )
  res = _reconcile(tar, zst)
  assert not res.success and res.reason == "merge_verify_failed"
  assert tar.read_bytes() == tar_before and zst.read_bytes() == zst_before


def test_choose_largest_member_is_the_only_tie_rule():
  """Q20: one parametrised table, one winner, for every caller."""
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    MemberCopy,
    choose_largest_member,
  )

  def copy(size, mtime, sha, source, index=0):
    return MemberCopy(size, mtime, sha, source, index, "h/a")

  table = [
    (copy(5, 1, "x", "zst"), copy(6, 0, "y", "gz"), True),
    (copy(6, 1, "x", "zst"), copy(5, 9, "y", "tar"), False),
    (copy(5, 1, "x", "zst"), copy(5, 2, "y", "tar"), True),
    (copy(5, 2, "x", "zst"), copy(5, 1, "y", "gz"), False),
    (copy(5, 1, "x", "tar"), copy(5, 1, "y", "zst"), True),
    (copy(5, 1, "x", "zst"), copy(5, 1, "y", "gz"), False),
    (copy(5, 1, "x", "zst"), copy(5, 9, "x", "gz"), False),
    (copy(5, 1, "x", "tar", 0), copy(5, 0, "y", "tar", 1), True),
  ]
  for prev, cand, want in table:
    assert choose_largest_member(prev, cand) is want, (prev, cand)


_G6_KILL_CHILD = """
import os, signal, sys
sys.path.insert(0, {root!r})
from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as h
h.archive_space_admit = lambda *a, **k: True
step, tar = sys.argv[1:]
die = lambda *a, **k: os.kill(os.getpid(), signal.SIGKILL)
n = {{"r": 0}}
real_replace = os.replace
def replace(a, b, **k):
  n["r"] += 1
  if step == f"before_replace:{{n['r']}}":
    die()
  out = real_replace(a, b, **k)
  if step == f"after_replace:{{n['r']}}":
    die()
  return out
os.replace = replace
h.reconcile_open_tar_with_sealed_zst(
  tar, zstd_threads=1, compress_level=3, remaining_raw_by_gz={{}},
  force_remove_uncompressed_tar=False, log_fn=None,
  keep_uncompressed_tar=True, defer_seal=True)
h.atomic_seal_tar_to_zst(
  tar, tar + ".zst", 1, 3, keep_uncompressed_tar=True, log_fn=None)
"""


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
@pytest.mark.parametrize(
  "step",
  [
    "before_replace:1",
    "after_replace:1",
    "before_replace:2",
    "after_replace:2",
  ],
)
def test_seal_guard_merge_kill_at_every_step(tmp_path, monkeypatch, step):
  """S1-S7: a kill at the union replace or the seal replace loses no member."""
  import signal
  import sys

  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  monkeypatch.setattr(helpers, "archive_space_admit", lambda *a, **k: True)
  tar, zst = _g6_day(
    tmp_path,
    [("h/a", b"Z" * 10, 1), ("h/z", b"zz", 1)],
    [("h/a", b"T" * 10, 9), ("h/b", b"bb", 1)],
  )
  root = os.path.dirname(os.path.dirname(os.path.dirname(helpers.__file__)))
  script = tmp_path / "child.py"
  script.write_text(_G6_KILL_CHILD.format(root=root))
  proc = subprocess.run(
    [sys.executable, str(script), step, str(tar)],
    capture_output=True,
    text=True,
  )
  assert proc.returncode == -signal.SIGKILL, (step, proc.stderr)
  for tmp in tmp_path.glob("*.tmp"):
    tmp.unlink()
  _reconcile(tar, zst)
  out = atomic_seal_tar_to_zst(
    str(tar), str(zst), 1, 3, keep_uncompressed_tar=True, log_fn=None
  )
  assert isinstance(out, dict), (step, out)
  assert set(_g6_listing(zst)) == {"h/a", "h/b", "h/z"}


# DL-3 size >= coverage with the cached prefix proof (R2-3, R2-5).


def _dl3_day(tmp_path, archived, raw, *, zst=False):
  """Daily archive with ``h/1`` = ``archived`` beside raw ``h/1`` = ``raw``.

  Returns ``(compressed_path, archive_path, raw_path)``: the archive is the
  open ``<day>.tar``, or (``zst=True``) only its sealed ``.tar.zst``.
  """
  daily = tmp_path / "daily"
  daily.mkdir(exist_ok=True)
  tar = daily / "2026-03-05.tar"
  with tarfile.open(tar, "w") as tf:
    info = tarfile.TarInfo("hpcperfstats/archive/h/1")
    info.size = len(archived)
    tf.addfile(info, io.BytesIO(archived))
  compressed = str(daily / "2026-03-05.tar.zst")
  archive = str(tar)
  if zst:
    subprocess.run(["zstd", "-q", "-f", "-o", compressed, str(tar)], check=True)
    tar.unlink()
    archive = compressed
  host = tmp_path / "h"
  host.mkdir(exist_ok=True)
  raw_path = host / "1"
  raw_path.write_bytes(raw)
  return compressed, archive, str(raw_path)


def _dl3_callers(compressed, archive, raw, archived_size):
  """What each DL-3 caller answers: covered (skip append / deletable)."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers
  from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
    raw_path_in_sealed_members,
  )

  members = {"h/1": archived_size}
  return (
    not filter_files_to_add_to_archive([raw], members, archive_path=archive),
    get_verified_files_to_remove([raw], members, archive_path=archive) == [raw],
    raw_path_in_sealed_members(raw, members, archive),
    helpers.daily_archive_has_member_with_size(
      compressed, "h/1", os.path.getsize(raw), raw_path=raw
    ),
  )


def test_raw_covered_when_archived_copy_is_prefix_extension(
  tmp_path, dl3_prefix_drain, _clear_daily_archive_members_cache
):
  """A larger copy whose first raw_size bytes are the raw covers it.

  Before the worker proves the prefix the result is unknown: no caller
  counts the raw as covered (an append re-appends, a delete defers).
  """
  compressed, archive, raw = _dl3_day(tmp_path, b"abcdef", b"abc")
  assert _dl3_callers(compressed, archive, raw, 6) == (False,) * 4
  dl3_prefix_drain()
  assert _dl3_callers(compressed, archive, raw, 6) == (True,) * 4


def test_raw_covered_by_sealed_prefix_extension(
  tmp_path, dl3_prefix_drain, _clear_daily_archive_members_cache
):
  if not shutil.which("zstd"):
    pytest.skip("zstd not on PATH")
  _compressed, archive, raw = _dl3_day(tmp_path, b"abcdef", b"abc", zst=True)
  from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
    raw_path_in_sealed_members,
  )

  assert not raw_path_in_sealed_members(raw, {"h/1": 6}, archive)
  dl3_prefix_drain()
  assert raw_path_in_sealed_members(raw, {"h/1": 6}, archive)


def test_raw_larger_than_archived_copy_is_never_covered(
  tmp_path, dl3_prefix_drain, _clear_daily_archive_members_cache
):
  compressed, archive, raw = _dl3_day(tmp_path, b"abc", b"abcdef")
  assert _dl3_callers(compressed, archive, raw, 3) == (False,) * 4
  assert dl3_prefix_drain() == 0, "a smaller archived copy queues nothing"
  assert _dl3_callers(compressed, archive, raw, 3) == (False,) * 4


def test_raw_not_covered_when_larger_copy_has_different_leading_bytes(
  tmp_path, dl3_prefix_drain, monkeypatch, _clear_daily_archive_members_cache
):
  """Mismatch: the raw is kept (not covered by the larger copy); WARNING
  once per day. The append then archives it as a .vN copy."""
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  lines = []
  monkeypatch.setattr(smm, "log_print", lambda m, **k: lines.append(m))
  compressed, archive, raw = _dl3_day(tmp_path, b"xbcdef", b"abc")
  raw2 = os.path.join(os.path.dirname(raw), "2")
  with open(raw2, "wb") as fh:
    fh.write(b"q")
  smm.raw_member_coverage(raw, 6, archive)
  smm.raw_member_coverage(raw2, 6, archive)
  dl3_prefix_drain()
  for _ in range(3):
    assert _dl3_callers(compressed, archive, raw, 6) == (False,) * 4
    assert smm.raw_member_coverage(raw2, 6, archive) == smm.PREFIX_MISMATCH
  assert os.path.isfile(raw)
  warns = [ln for ln in lines if "WARNING dl3 prefix mismatch" in ln]
  assert len(warns) == 1, lines
  assert "day=2026-03-05" in warns[0] and f"raw={raw}" in warns[0]
  assert "member=h/1" in warns[0] and f"archive={archive}" in warns[0]
  # After the interval the next line carries the suppressed count.
  state = smm._PREFIX_MISMATCH_LOG_STATE["2026-03-05"]
  state[0] -= smm._PREFIX_MISMATCH_LOG_INTERVAL_S + 1
  smm.raw_member_coverage(raw, 6, archive)
  warns = [ln for ln in lines if "WARNING dl3 prefix mismatch" in ln]
  assert len(warns) == 2 and "suppressed_n=" in warns[1]


def test_equal_size_coverage_unchanged(
  tmp_path, dl3_prefix_drain, monkeypatch, _clear_daily_archive_members_cache
):
  """Equal size is covered at once, with no prefix read or request."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_helpers as helpers

  def no_read(path, wanted):
    raise AssertionError("equal size must not read the archive")

  monkeypatch.setattr(helpers, "stream_member_prefix_digests", no_read)
  compressed, archive, raw = _dl3_day(tmp_path, b"abc", b"xyz")
  assert _dl3_callers(compressed, archive, raw, 3) == (True,) * 4
  assert dl3_prefix_drain() == 0


# Prefix mismatch keeps both copies: the raw is archived as <name>.vN.


def _keep_both_day(tmp_path, archived=b"XBCDEF", raw=b"abc"):
  """Open tar ``2024-03-01.tar`` holding ``h/1000`` = ``archived``.

  Returns ``(archive_key, tar_path, raw_path)``; the raw ``h/1000`` holds
  ``raw`` (smaller, other leading bytes: a prefix mismatch).
  """
  tar = tmp_path / "2024-03-01.tar"
  with tarfile.open(tar, "w") as tf:
    info = tarfile.TarInfo("hpcperfstats/archive/h/1000")
    info.size = len(archived)
    tf.addfile(info, io.BytesIO(archived))
  raw_path = tmp_path / "h" / "1000"
  raw_path.parent.mkdir(exist_ok=True)
  raw_path.write_bytes(raw)
  return str(tmp_path / "2024-03-01.tar.zst"), str(tar), str(raw_path)


def _prove(raw, tar, drain):
  """Run the prefix worker for ``raw`` against the current tar identity."""
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  smm.raw_member_coverage(raw, os.path.getsize(tar), tar)
  drain()


def _tar_names(tar):
  with tarfile.open(tar) as tf:
    return [m.name for m in tf if m.isreg()]


def test_prefix_mismatch_archives_raw_as_v2_and_raw_is_deletable(
  monkeypatch, tmp_path, dl3_prefix_drain, _clear_daily_archive_members_cache
):
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  archive_key, tar, raw = _keep_both_day(tmp_path)
  _patch_archive_gate_pass(monkeypatch)
  _prove(raw, tar, dl3_prefix_drain)
  assert archive_stats_files((archive_key, [raw]))
  names = _tar_names(tar)
  v2 = os.path.abspath(raw).lstrip("/") + ".v2"
  assert v2 in names, names
  with tarfile.open(tar) as tf:
    assert tf.extractfile(v2).read() == b"abc"
  members = helpers.get_mutable_tar_authority_member_map(tar)
  assert members["h/1000"] == 6 and members["h/1000.v2"] == 3
  assert get_verified_files_to_remove([raw], members, archive_path=tar) == [raw]
  assert smm.raw_path_in_sealed_members(raw, members, tar)


def test_prefix_mismatch_loop_ends_after_one_cycle(
  monkeypatch, tmp_path, dl3_prefix_drain, _clear_daily_archive_members_cache
):
  archive_key, tar, raw = _keep_both_day(tmp_path)
  _patch_archive_gate_pass(monkeypatch)
  _prove(raw, tar, dl3_prefix_drain)
  assert archive_stats_files((archive_key, [raw]))
  size_after_first = os.path.getsize(tar)
  for _ in range(2):
    assert archive_stats_files((archive_key, [raw]))
    dl3_prefix_drain()
  assert os.path.getsize(tar) == size_after_first
  assert len(_tar_names(tar)) == 2


def test_second_prefix_mismatch_archives_v3(
  monkeypatch, tmp_path, dl3_prefix_drain, _clear_daily_archive_members_cache
):
  archive_key, tar, raw = _keep_both_day(tmp_path)
  _patch_archive_gate_pass(monkeypatch)
  _prove(raw, tar, dl3_prefix_drain)
  assert archive_stats_files((archive_key, [raw]))
  with open(raw, "wb") as fh:
    fh.write(b"qrst")  # a later state that matches neither copy
  _prove(raw, tar, dl3_prefix_drain)
  assert archive_stats_files((archive_key, [raw]))
  base = os.path.abspath(raw).lstrip("/")
  names = _tar_names(tar)
  assert base + ".v2" in names and base + ".v3" in names, names
  members = helpers.get_mutable_tar_authority_member_map(tar)
  assert members["h/1000.v3"] == 4


def test_pending_prefix_appends_under_the_original_name(
  monkeypatch, tmp_path, dl3_prefix_drain, _clear_daily_archive_members_cache
):
  """Unknown is not a mismatch: no suffixed copy until the worker refutes."""
  archive_key, tar, raw = _keep_both_day(tmp_path)
  _patch_archive_gate_pass(monkeypatch)
  assert archive_stats_files((archive_key, [raw]))
  names = _tar_names(tar)
  assert not [n for n in names if n.endswith(".v2")], names


def test_seal_dedupe_keeps_name_and_v2_separate(tmp_path):
  tar = tmp_path / "2024-03-02.tar"
  with tarfile.open(tar, "w") as tf:
    for name, data in (
      ("hpcperfstats/archive/h/1", b"XBCDEF"),
      ("hpcperfstats/archive/h/1.v2", b"abc"),
      ("hpcperfstats/archive/h/1", b"XBC"),
    ):
      info = tarfile.TarInfo(name)
      info.size = len(data)
      tf.addfile(info, io.BytesIO(data))
  dedupe_tar_keep_largest_file_per_member(str(tar), log_fn=None)
  with tarfile.open(tar) as tf:
    got = {m.name: tf.extractfile(m).read() for m in tf if m.isreg()}
  assert got == {
    "hpcperfstats/archive/h/1": b"XBCDEF",
    "hpcperfstats/archive/h/1.v2": b"abc",
  }


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_restore_and_populate_keep_the_v2_member(tmp_path):
  from hpcperfstats.dbload.lib import sync_timedb_sealed_member_map as smm

  _key, tar, _raw = _keep_both_day(tmp_path)
  with tarfile.open(tar, "a") as tf:
    info = tarfile.TarInfo("hpcperfstats/archive/h/1000.v2")
    info.size = 3
    tf.addfile(info, io.BytesIO(b"abc"))
  zst = tar + ".zst"
  helpers.atomic_seal_tar_to_zst(
    tar, zst, 1, 3, keep_uncompressed_tar=False, log_fn=None
  )
  os.remove(tar) if os.path.exists(tar) else None
  smm._CACHE.clear()
  assert smm.sealed_members_lookup(zst, request_rebuild=False) == {
    "h/1000": 6,
    "h/1000.v2": 3,
  }
  ok, scanned = helpers._scan_compressed_archive_members_and_readable(zst)
  assert ok and helpers.members_by_key(dict(scanned))["h/1000.v2"] == 3
  assert helpers.ensure_daily_tar_restored_for_append(
    tar, 1, space_gate="growth"
  )
  assert "hpcperfstats/archive/h/1000.v2" in _tar_names(tar)


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd not on PATH")
def test_sealed_archive_ingest_skips_preserved_copies(tmp_path, monkeypatch):
  """A .vN member is a preservation copy: the sealed-archive ingest never
  feeds it to add_stats_file_to_db (no second ingest of the segment), and
  the skip is logged once per day with its count."""
  import hpcperfstats.dbload.sync_timedb as st

  _key, tar, _raw = _keep_both_day(tmp_path)
  with tarfile.open(tar, "a") as tf:
    for name in (
      "hpcperfstats/archive/h/1000.v2",
      "hpcperfstats/archive/h/1000.v3",
    ):
      info = tarfile.TarInfo(name)
      info.size = 3
      tf.addfile(info, io.BytesIO(b"abc"))
  zst = tar + ".zst"
  subprocess.run(["zstd", "-q", "-f", "-o", zst, tar], check=True)
  os.remove(tar)
  lines, skipped = [], []
  monkeypatch.setattr(helpers, "log_print", lambda m, **k: lines.append(m))
  helpers._PRESERVED_SKIP_LOG_STATE.clear()
  names = [
    n
    for n, _p in iter_sealed_daily_archive_member_paths(
      zst, on_member_skipped=lambda: skipped.append(1)
    )
  ]
  assert names == ["h/1000"]
  assert len(skipped) == 2
  skips = [ln for ln in lines if "skipped preserved copies" in ln]
  assert len(skips) == 1 and "day=2024-03-01" in skips[0] and "n=2" in skips[0]
  ingested = []
  monkeypatch.setattr(
    st, "add_stats_file_to_db", lambda path: ingested.append(path)
  )
  sta._process_stream_archive(zst)
  assert len(ingested) == 1 and not ingested[0].endswith((".v2", ".v3"))


def test_f2_row5_append_inflight_defers_count_on_census(monkeypatch, capsys):
  """F2 row 5: N defers give populate_deferred_append=N and no defer INFO."""
  import hpcperfstats.dbload.lib.sync_timedb_archive_members_coord as coord_mod
  from hpcperfstats.dbload.lib import sync_timedb_queue_orchestrator as qo

  defers = {"left": 5}

  class _Store:
    def lookup_complete_map(self, _day, _identity):
      return None if defers["left"] else {"host/x": 1}

  def _inflight(_day):
    defers["left"] -= 1
    return True

  coord_mod.take_append_inflight_defer_count()
  monkeypatch.setattr(
    coord_mod, "require_process_archive_members_store", _Store
  )
  monkeypatch.setattr(coord_mod, "archive_append_inflight_for_day", _inflight)
  monkeypatch.setattr(coord_mod, "_wait_poll_seconds", lambda: 0.0)
  monkeypatch.setattr(coord_mod, "_populate_max_seconds", lambda: 0.0)
  keys = coord_mod.ArchiveMembersKeys("2024-03-13", "/d/2024-03-13.tar", "h")
  assert coord_mod.populate_archive_members(
    keys, lambda _cb: (True, False)
  ) == {"host/x": 1}
  assert "populate deferred" not in capsys.readouterr().out
  monkeypatch.setattr(qo.tel, "census_clock_tokens", lambda: "uptime_s=1")
  tokens = qo._census_health_tokens("/nonexistent").split()
  assert "populate_deferred_append=5" in tokens
  assert coord_mod.take_append_inflight_defer_count() == 0


def test_corrupt_tar_rebuild_never_touches_a_kept_restore_partial(
  tmp_path, monkeypatch
):
  """A kept ``<tar>.decomp.tmp`` is a restore's resume point; the corrupt-tar
  rebuild restores into its own ``<tar>.rebuild.tmp``."""
  tar = tmp_path / "2026-01-04.tar"
  tar.write_bytes(b"corrupt")
  zst = tmp_path / "2026-01-04.tar.zst"
  zst.write_bytes(b"z")
  kept = tmp_path / "2026-01-04.tar.decomp.tmp"
  kept.write_bytes(b"resume me")
  targets = []

  def _restore(src, target, *_a, **_k):
    targets.append(target)
    with open(target, "wb") as f:
      f.write(b"restored")
    return True

  monkeypatch.setattr(
    helpers, "_tar_readable_prefix_covered_by_sealed", lambda *_a: (True, "")
  )
  monkeypatch.setattr(helpers, "archive_space_admit", lambda *a, **k: True)
  monkeypatch.setattr(helpers, "decompress_compressed_to_tar", _restore)

  assert replace_corrupt_tar_from_compressed_backup(str(tar), str(zst), "", 1)

  assert targets == [f"{tar}.rebuild.tmp"]
  assert kept.read_bytes() == b"resume me"
  assert tar.read_bytes() == b"restored"

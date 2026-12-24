"""Gz unlink gate: the only code that may remove a daily legacy ``.tar.gz``.

Ranch is not a complete backup of every gz day, so every ``.tar.gz`` may be
the last copy of its members. ``unlink_legacy_gz_verified`` re-reads the
placed zst (pass 2), proves the expected members by name, size and sha256,
writes the sealed member map only after that, rechecks the gz and zst
identity under the gz then zst write lock, and only then unlinks the gz.

The static scan pins that no other call in the package can remove, rename
over or move a daily gz; the runtime guard (``conftest.py``) fails any test
in which package code does so outside the gate.
"""

from __future__ import annotations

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
  sync_timedb_sealed_member_map as smm,
)
from hpcperfstats.tests import gz_unlink_guard as guard

pytestmark = pytest.mark.skipif(
  not shutil.which("zstd"), reason="zstd not on PATH"
)

_H = "dbload/lib/sync_timedb_archive_helpers.py"
_TMP = "temp of the same writer (suffix .tmp/.rebuild.tmp), never a .tar.gz"
_TAR = "daily open .tar (`<day>.tar`), never a .tar.gz"
_LOCK = "fcntl lock sidecar `<path>.fnctl.lock`"
_RAW = "raw stats file under the archive tree"
_STAGE = "staging/extract dir under the daily or spool dir"
_SIDE = "JSON sidecar or its write temp"
_WEB = "web static tree staging/backup dir"

# Every destructive call in the package whose target is not provably a
# non-gz name, with the reason it cannot name a daily ``.tar.gz``. The gate
# is the only gz entry. Keep this list exact: new calls and stale entries
# both fail ``test_gz_unlink_only_through_gate_static``.
ALLOWLIST = {
  ("dbload/lib/archive_space_budget.py", "_update_budget", "os.remove", "tmp"): _SIDE + " (.sync_timedb_space_budget.json)",
  ("dbload/lib/archive_space_budget.py", "_update_budget", "os.replace", "path"): _SIDE + " (.sync_timedb_space_budget.json)",
  ("dbload/lib/archive_space_budget.py", "_update_budget", "os.replace", "tmp"): _SIDE + " (.sync_timedb_space_budget.json)",
  ("dbload/lib/archive_space_budget.py", "restored_tars", "os.remove", "marker"): _SIDE + " (stale marker under .sync_timedb_restored_tars/)",
  ("dbload/lib/archive_space_budget.py", "tag_restored_tar", "os.replace", "marker"): _SIDE + " (marker under .sync_timedb_restored_tars/)",
  ("dbload/lib/archive_space_budget.py", "tag_restored_tar", "os.replace", "tmp"): _SIDE + " (marker under .sync_timedb_restored_tars/)",
  ("dbload/lib/file_locking.py", "_maybe_reset_stale_lock_file", "os.remove", "lock_path"): _LOCK,
  ("dbload/lib/file_locking.py", "file_write_lock", "os.remove", "lock_path"): _LOCK,
  ("dbload/lib/invalidate_archive_members_ops.py", "invalidate_archive_members_sidecars", "os.unlink", "path"): "members-store day JSON under .sync_timedb_archive_members/",
  (_H, "_extract_member_copies", "os.remove", "path"): _STAGE + " (extracted copy that is not the wanted key and size)",
  (_H, "_extract_member_copies", "os.replace", "path"): _STAGE + " (numbered backup of a repeated name)",
  (_H, "_extract_member_copies", "os.replace", "stored"): _STAGE + " (numbered backup back under its name)",
  (_H, "_extract_member_copies", "shutil.rmtree", "work"): _STAGE,
  (_H, "_iter_sealed_daily_archive_spooled_members", "os.replace", "dest"): "spooled member extract under .sync_archive_ingest_spool",
  (_H, "_iter_sealed_daily_archive_spooled_members", "os.replace", "extracted"): "spooled member extract under .sync_archive_ingest_spool",
  (_H, "_iter_sealed_daily_archive_spooled_members", "shutil.rmtree", "work"): _STAGE,
  (_H, "_kept_tar_deleter._delete", "os.unlink", "tar_path"): _TAR + " (kept tar after a verified gz merge)",
  (_H, "_merge_legacy_gz_into_zst", "os.replace", "zst_path"): "`<day>.tar.zst` replaced by the verified gz merge",
  (_H, "_quarantine_one_closed_raw_path", "shutil.move", "dest_path"): _RAW + " (quarantine destination)",
  (_H, "_quarantine_one_closed_raw_path", "shutil.move", "path_norm"): _RAW,
  (_H, "_remove_orphan_salvage_tails", "os.remove", "tail"): "orphan salvage `.tail` (no `.json`: the cut never ran) under .sync_timedb_tar_salvage/",
  (_H, "_repair_truncated_daily_tar_via_extract_recreate", "os.replace", "new_tar"): _TMP,
  (_H, "_repair_truncated_daily_tar_via_extract_recreate", "os.replace", "tar_path"): _TAR,
  (_H, "_repair_truncated_daily_tar_via_extract_recreate", "shutil.rmtree", "work_root"): _STAGE,
  (_H, "_salvage_write_manifest", "os.replace", "path"): _SIDE,
  (_H, "_salvage_write_manifest", "os.replace", "tmp"): _SIDE,
  (_H, "atomic_seal_tar_to_zst", "os.remove", "tar_path"): _TAR,
  (_H, "atomic_seal_tar_to_zst", "os.remove", "tmp_zst"): "`<day>.tar.zst.tmp`",
  (_H, "atomic_seal_tar_to_zst", "os.replace", "corrupt_copy"): "`<day>.tar.zst.corrupt.<ts>`",
  (_H, "atomic_seal_tar_to_zst", "os.replace", "tmp_zst"): "`<day>.tar.zst.tmp`",
  (_H, "atomic_seal_tar_to_zst", "os.replace", "zst_path"): "`<day>.tar.zst`",
  (_H, "dedupe_tar_keep_largest_file_per_member", "os.remove", "tmp_path"): _TMP,
  (_H, "dedupe_tar_keep_largest_file_per_member", "os.replace", "tar_path"): _TAR,
  (_H, "dedupe_tar_keep_largest_file_per_member", "os.replace", "tmp_path"): _TMP,
  (_H, "rebuild_daily_tar_member_union_in_place", "os.remove", "path"): _STAGE + " (extracted member copy, after its append)",
  (_H, "rebuild_daily_tar_member_union_in_place", "shutil.rmtree", "work"): _STAGE,
  (_H, "reconcile_open_tar_with_sealed_zst", "os.remove", "tar_path"): _TAR,
  (_H, "remove_covered_restore_failed_salvage", "os.remove", "path"): "`restore_failed` salvage `.tail` / `.json` whose dropped members the sealed map holds at the same size (day done, tar gone)",
  (_H, "remove_pre_restore_tar_copies", "os.remove", "os.path.join(folder, name)"): "`<day>.tar.pre-restore.<ts>` (name filtered by PRE_RESTORE_INFIX)",
  (_H, "remove_salvage_backups_after_parity", "os.remove", "manifest.get('backup') or ''"): "salvage backup under .sync_timedb_tar_salvage/",
  (_H, "remove_salvage_backups_after_parity", "os.remove", "path"): "salvage manifest under .sync_timedb_tar_salvage/",
  (_H, "remove_verified_uncompressed_daily_tars", "os.remove", "tar_path"): _TAR,
  (_H, "repair_truncated_daily_tar_in_place", "os.remove", "tmp_path"): _TMP,
  (_H, "repair_truncated_daily_tar_in_place", "os.replace", "tar_path"): _TAR,
  (_H, "repair_truncated_daily_tar_in_place", "os.replace", "tmp_path"): _TMP,
  (_H, "replace_corrupt_tar_from_compressed_backup", "os.remove", "rebuild"): _TMP,
  (_H, "replace_corrupt_tar_from_compressed_backup", "os.replace", "f'{tar_path}{PRE_RESTORE_INFIX}{int(time.time())}'"): "`<day>.tar.pre-restore.<ts>`",
  (_H, "replace_corrupt_tar_from_compressed_backup", "os.replace", "rebuild"): _TMP,
  (_H, "replace_corrupt_tar_from_compressed_backup", "os.replace", "tar_path"): _TAR,
  (_H, "restore_restorable_quarantines", "shutil.move", "original"): _RAW,
  (_H, "restore_restorable_quarantines", "shutil.move", "qpath"): _RAW + " (quarantine copy)",
  (_H, "salvage_truncated_tar_prefix", "os.remove", "backup"): "salvage tail backup under .sync_timedb_tar_salvage/",
  (_H, "salvage_truncated_tar_prefix", "os.replace", "corrupt"): "`<day>.tar.corrupt.<ts>`",
  (_H, "salvage_truncated_tar_prefix", "os.replace", "tar_path"): _TAR,
  (_H, "unlink_legacy_gz_verified", "os.unlink", "gz_path"): "THE GATE: the one daily .tar.gz unlink, after pass 2 and the identity recheck",
  ("dbload/lib/sync_timedb_archive_scratch.py", "sweep_dead_archive_scratch", "os.remove", "path"): "name matched SCRATCH_NAME_RE / RESUME_SIDECAR_RE / WRITE_TEMP_RE (scratch temps only)",
  ("dbload/lib/sync_timedb_archive_scratch.py", "sweep_dead_archive_scratch", "shutil.rmtree", "path"): "name matched STAGING_DIR_RE (staging dirs only)",
  ("dbload/lib/sync_timedb_day_raw_removal.py", "_apply_batch_delete_body", "os.remove", "path"): _RAW + " (DL-3 gate)",
  ("dbload/lib/sync_timedb_persistence.py", "_save_json_atomic", "os.replace", "path"): _SIDE,
  ("dbload/lib/sync_timedb_persistence.py", "_save_json_atomic", "os.replace", "tmp_path"): _SIDE,
  ("dbload/lib/sync_timedb_persistence.py", "_save_json_atomic", "os.unlink", "tmp_path"): _SIDE,
  ("dbload/lib/sync_timedb_persistence.py", "_unlink_path", "os.remove", "path"): "registered persistence sidecar (contract reset)",
  ("dbload/lib/sync_timedb_queue_orchestrator.py", "_drop_empty_open_tar", "os.remove", "tar_path"): _TAR,
  ("dbload/lib/sync_timedb_queue_orchestrator.py", "_run_day_close_job", "os.remove", "tar_path"): _TAR,
  ("dbload/lib/sync_timedb_sealed_member_map.py", "sealed_integrity_sweep_once", "os.replace", "census_path"): _SIDE,
  ("dbload/lib/sync_timedb_sealed_member_map.py", "sealed_integrity_sweep_once", "os.replace", "tmp"): _SIDE,
  ("dbload/lib/sync_timedb_tar_clone_append.py", "_create_new_tar", "os.unlink", "tmp"): "`.atomic.<day>.tar` new-tar temp",
  ("dbload/lib/sync_timedb_tar_clone_append.py", "_remove_durable", "os.unlink", "path"): "`<day>.tar.append_journal`",
  ("dbload/lib/sync_timedb_tar_clone_append.py", "_write_durable", "os.replace", "path"): "`<day>.tar.append_journal`",
  ("dbload/lib/sync_timedb_tar_clone_append.py", "_write_durable", "os.replace", "tmp"): "`.atomic.` journal temp",
  ("dbload/lib/sync_timedb_tar_clone_append.py", "_write_durable", "os.unlink", "tmp"): "`.atomic.` journal temp",
  ("dbload/lib/sync_timedb_tar_clone_append.py", "recover_interrupted_append", "os.replace", "aside"): "`<day>.tar.append_journal.corrupt.<ts>`",
  ("dbload/lib/sync_timedb_tar_clone_append.py", "recover_interrupted_append", "os.replace", "jpath"): "`<day>.tar.append_journal`",
  ("dbload/lib/zstd_cli.py", "_write_resume_sidecar", "os.replace", "path"): "restore resume sidecar `<tmp>.resume.json`",
  ("dbload/lib/zstd_cli.py", "_write_resume_sidecar", "os.replace", "tmp"): "restore resume sidecar write temp `<tmp>.resume.json.tmp`",
  ("dbload/lib/zstd_cli.py", "discard_restore_partial", "os.remove", "path"): "restore temp `<day>.tar.decomp.tmp` (or the rebuild's) and its resume sidecar",
  ("dbload/lib/zstd_cli.py", "decompress_compressed_to_tar._run_owned_restore", "os.replace", "tar_path"): _TAR,
  ("dbload/lib/zstd_cli.py", "decompress_compressed_to_tar._run_owned_restore", "os.replace", "tmp_path"): "`<day>.tar.decomp.tmp`",
  ("dbload/lib/zstd_cli.py", "zstd_compress_tar_to_file", "os.remove", "zst_path"): "compress output path (a `.zst.tmp`) on idle kill",
  ("dbload/sync_acct.py", "_move_unimportable_joblist", "os.replace", "dest"): "accounting joblist",
  ("dbload/sync_acct.py", "_move_unimportable_joblist", "os.replace", "path"): "accounting joblist",
  ("dbload/sync_acct.py", "persist_accounting_daily_file", "os.replace", "path"): "accounting daily file",
  ("dbload/sync_acct.py", "persist_accounting_daily_file", "os.replace", "tmp_path"): "accounting daily file temp",
  ("dbload/sync_timedb_archive.py", "_process_stream_archive", "os.remove", "member_path"): "extracted member copy of a sealed stream",
  ("listend.py", "_release_sticky_archive_writer", "os.remove", "lock_path"): _LOCK,
  ("listend.py", "_rotate_current", "os.unlink", "current_path"): "host `current` raw segment link",
  ("render_syslog_ng_generated.py", "main", "os.replace", "out_path"): "generated syslog-ng config",
  ("render_syslog_ng_generated.py", "main", "os.replace", "tmp"): "generated syslog-ng config temp",
  ("seal_syslog_daily.py", "seal_day", "os.replace", "tar_path"): "`<day>-syslog.tar.gz` (syslog archive, not a daily stats archive)",
  ("seal_syslog_daily.py", "seal_day", "os.replace", "tmp"): "syslog archive temp",
  ("seal_syslog_daily.py", "seal_day", "os.unlink", "p"): "per-host syslog file already sealed",
  ("seal_syslog_daily.py", "seal_day", "os.unlink", "tmp"): "syslog archive temp",
  ("site/lib/spa_static_root_heal.py", "_atomic_replace_frontend", "shutil.rmtree", "backup"): _WEB,
  ("site/lib/spa_static_root_heal.py", "_atomic_replace_frontend", "shutil.rmtree", "staging"): _WEB,
  ("site/lib/staticfiles_ram_publish.py", "_restore_backup", "shutil.rmtree", "child"): _WEB,
  ("site/lib/staticfiles_ram_publish.py", "publish_tree_to_ram", "shutil.rmtree", "backup"): _WEB,
  ("site/lib/staticfiles_ram_publish.py", "publish_tree_to_ram", "shutil.rmtree", "staging"): _WEB,
}  # fmt: skip


def test_gz_unlink_only_through_gate_static():
  """Every destructive call is non-gz by suffix or allowlisted with a reason."""
  found = {tuple(row) for row in guard.scan_destructive_calls()}
  unlisted = sorted(found - set(ALLOWLIST))
  stale = sorted(set(ALLOWLIST) - found)
  assert not unlisted, f"destructive calls without a reason: {unlisted}"
  assert not stale, f"allowlist entries with no call: {stale}"
  gz_entries = [k for k, why in ALLOWLIST.items() if why.startswith("THE GATE")]
  assert gz_entries == [(_H, guard.GATE_FUNCTION, "os.unlink", "gz_path")], (
    gz_entries
  )


def test_gz_unlink_gate_static_scans_subprocess_argv():
  """S2: subprocess argv that deletes (rm, zstd --rm, find -delete) is found."""
  src = textwrap.dedent(
    """
    import subprocess
    subprocess.run(["rm", "-f", gz])
    subprocess.Popen(["zstd", "-d", "--rm", gz])
    subprocess.run(["find", d, "-name", "*.tar.gz", "-delete"])
    subprocess.run(["zstd", "-dc", gz])
    """
  )
  assert guard.scan_delete_argv(src, "x.py") == ["x.py:3", "x.py:4", "x.py:5"]
  assert guard.scan_package_delete_argv() == []


def test_gz_unlink_only_through_gate_runtime(
  tmp_path, _daily_gz_unlink_gate_guard
):
  """Package code that unlinks a daily gz outside the gate fails the test."""
  gz = tmp_path / "2026-01-02.tar.gz"
  gz.write_bytes(b"x")
  fake = guard.PACKAGE_ROOT / "dbload" / "lib" / "_fake_module.py"
  code = compile("import os\nos.remove(p)\n", str(fake), "exec")
  with pytest.raises(AssertionError, match="outside the gate"):
    exec(code, {"p": str(gz)})
  assert gz.exists()
  assert len(_daily_gz_unlink_gate_guard) == 1
  _daily_gz_unlink_gate_guard.clear()
  # The syslog archive is not a daily stats archive.
  syslog = tmp_path / "2026-01-02-syslog.tar.gz"
  syslog.write_bytes(b"x")
  exec(code, {"p": str(syslog)})
  assert not syslog.exists()


def _members(items):
  """Return ``[(name, bytes, mtime)]`` rows for ``_tar_bytes``."""
  return [(f"hpcperfstats/archive/{n}", b, m) for n, b, m in items]


def _tar_bytes(rows):
  buf = io.BytesIO()
  with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
    for name, data, mtime in rows:
      info = tarfile.TarInfo(name)
      info.size = len(data)
      info.mtime = mtime
      tf.addfile(info, io.BytesIO(data))
  return buf.getvalue()


def _write_gz(path, rows):
  import gzip

  path.write_bytes(gzip.compress(_tar_bytes(rows), mtime=0))


def _write_zst(path, rows):
  subprocess.run(
    ["zstd", "-q", "-f", "-o", str(path)],
    input=_tar_bytes(rows),
    check=True,
  )


_ROWS = [("c1/100", b"a" * 50, 100), ("c1/200", b"b" * 70, 200)]


@pytest.fixture
def day(tmp_path):
  gz = tmp_path / "2026-03-01.tar.gz"
  zst = tmp_path / "2026-03-01.tar.zst"
  rows = _members(_ROWS)
  _write_gz(gz, rows)
  _write_zst(zst, rows)
  smm._CACHE.clear()
  return gz, zst, rows


def _expected(path):
  digest = helpers.stream_archive_member_digests(str(path))
  chosen, _ = helpers.chosen_member_copies(("gz", digest))
  return digest, {k: (c.size, c.sha256) for k, c in chosen.items()}


def test_gate_unlinks_after_pass2_and_identity(day):
  gz, zst, _ = day
  _digest, expected = _expected(gz)
  lines = []
  ok = helpers.unlink_legacy_gz_verified(
    str(gz),
    str(zst),
    proof=helpers.GZ_PROOF_CHOSEN,
    gz_identity=helpers.file_identity(str(gz)),
    expected=expected,
    log_fn=lambda m, **k: lines.append(m),
  )
  assert ok and not gz.exists() and zst.exists()
  assert any("Removed legacy gzip archive" in ln for ln in lines)
  members = smm.sealed_members_lookup(str(zst), request_rebuild=False)
  assert members == {"c1/100": 50, "c1/200": 70}


def test_gate_multiset_proof_requires_byte_identical_stream(day):
  gz, zst, rows = day
  digest, _ = _expected(gz)
  _write_zst(zst, rows + _members([("c1/300", b"c", 300)]))
  ok = helpers.unlink_legacy_gz_verified(
    str(gz),
    str(zst),
    proof=helpers.GZ_PROOF_MULTISET,
    gz_identity=helpers.file_identity(str(gz)),
    expected=digest,
    log_fn=None,
  )
  assert not ok and gz.exists()


def test_gate_keeps_gz_when_placed_zst_differs(day):
  gz, zst, rows = day
  _, expected = _expected(gz)
  same_size_other_bytes = [(rows[0][0], b"z" * 50, 100), rows[1]]
  _write_zst(zst, same_size_other_bytes)
  lines = []
  ok = helpers.unlink_legacy_gz_verified(
    str(gz),
    str(zst),
    proof=helpers.GZ_PROOF_CHOSEN,
    gz_identity=helpers.file_identity(str(gz)),
    expected=expected,
    log_fn=lambda m, **k: lines.append(m),
  )
  assert not ok and gz.exists()
  assert any("ERROR legacy gz kept" in ln and "pass2" in ln for ln in lines)


def test_gate_keeps_gz_when_placed_zst_is_corrupt(day):
  gz, zst, _ = day
  _, expected = _expected(gz)
  data = bytearray(zst.read_bytes())
  data[len(data) // 2] ^= 0xFF
  zst.write_bytes(bytes(data))
  ok = helpers.unlink_legacy_gz_verified(
    str(gz),
    str(zst),
    proof=helpers.GZ_PROOF_CHOSEN,
    gz_identity=helpers.file_identity(str(gz)),
    expected=expected,
    log_fn=None,
  )
  assert not ok and gz.exists()


def test_migrate_stage_keeps_gz_when_gz_identity_changed(day):
  gz, zst, _ = day
  _, expected = _expected(gz)
  before = helpers.file_identity(str(gz))
  os.utime(gz, ns=(1, 1))
  ok = helpers.unlink_legacy_gz_verified(
    str(gz),
    str(zst),
    proof=helpers.GZ_PROOF_CHOSEN,
    gz_identity=before,
    expected=expected,
    log_fn=None,
  )
  assert not ok and gz.exists()


def test_gate_rechecks_zst_identity_under_lock(day, monkeypatch):
  """S3: a zst replaced between pass 2 and the unlink keeps the gz."""
  gz, zst, rows = day
  _, expected = _expected(gz)
  real = helpers.stream_archive_member_digests

  def pass2_then_replace(path, **kw):
    out = real(path, **kw)
    replacement = zst.with_name("other.zst")
    _write_zst(replacement, rows)
    os.replace(replacement, zst)
    return out

  monkeypatch.setattr(
    helpers, "stream_archive_member_digests", pass2_then_replace
  )
  lines = []
  ok = helpers.unlink_legacy_gz_verified(
    str(gz),
    str(zst),
    proof=helpers.GZ_PROOF_CHOSEN,
    gz_identity=helpers.file_identity(str(gz)),
    expected=expected,
    log_fn=lambda m, **k: lines.append(m),
  )
  assert not ok and gz.exists()
  assert any("zst_identity_changed" in ln for ln in lines)


def test_gate_writes_map_only_after_pass2(day, monkeypatch):
  """S6: no sealed member map is written before pass 2 passed."""
  gz, zst, _ = day
  _, expected = _expected(gz)
  order = []
  real_stream = helpers.stream_archive_member_digests
  real_write = helpers.write_sealed_member_map

  def stream(path, **kw):
    order.append("pass2_begin")
    out = real_stream(path, **kw)
    order.append("pass2_end")
    return out

  def write(*a, **kw):
    order.append("map")
    return real_write(*a, **kw)

  monkeypatch.setattr(helpers, "stream_archive_member_digests", stream)
  monkeypatch.setattr(helpers, "write_sealed_member_map", write)
  assert helpers.unlink_legacy_gz_verified(
    str(gz),
    str(zst),
    proof=helpers.GZ_PROOF_CHOSEN,
    gz_identity=helpers.file_identity(str(gz)),
    expected=expected,
    map_source="gz_convert",
    log_fn=None,
  )
  assert order == ["pass2_begin", "pass2_end", "map"]


def test_gate_error_logged_once_per_gz_identity(day):
  gz, zst, _ = day
  helpers._GZ_GATE_LOG_STATE.clear()
  lines = []
  for _ in range(5):
    helpers.unlink_legacy_gz_verified(
      str(gz),
      str(zst),
      proof=helpers.GZ_PROOF_CHOSEN,
      gz_identity=helpers.file_identity(str(gz)),
      expected={"c1/999": (1, "0" * 64)},
      log_fn=lambda m, **k: lines.append(m),
    )
  errors = [ln for ln in lines if "ERROR legacy gz kept" in ln]
  assert len(errors) == 1 and gz.exists()


def test_post_seal_drop_goes_through_gate_two_pass(day, monkeypatch):
  """Q14: same name and size with different bytes keeps the gz."""
  gz, zst, rows = day
  _write_zst(zst, [(rows[0][0], b"q" * 50, 100), rows[1]])
  calls = []
  real_gate = helpers.unlink_legacy_gz_verified
  monkeypatch.setattr(
    helpers,
    "unlink_legacy_gz_verified",
    lambda *a, **k: calls.append(a) or real_gate(*a, **k),
  )
  assert not helpers.drop_legacy_gz_if_equivalent_to_zst(
    str(gz), str(zst), log_fn=None
  )
  assert gz.exists() and not calls
  _write_zst(zst, rows)
  assert helpers.drop_legacy_gz_if_equivalent_to_zst(
    str(gz), str(zst), log_fn=None
  )
  assert not gz.exists() and len(calls) == 1


def test_drop_only_chosen_set_accepts_smaller_duplicates(tmp_path):
  """Item 5: an append-built gz with a smaller duplicate copy is droppable."""
  gz = tmp_path / "2026-03-02.tar.gz"
  zst = tmp_path / "2026-03-02.tar.zst"
  small = _members([("c1/100", b"a" * 10, 90)])
  rows = _members(_ROWS)
  _write_gz(gz, small + rows)
  _write_zst(zst, rows)
  assert helpers.drop_legacy_gz_if_equivalent_to_zst(
    str(gz), str(zst), log_fn=None
  )
  assert not gz.exists()


def test_drop_keeps_gz_when_gz_copy_is_larger(tmp_path):
  gz = tmp_path / "2026-03-03.tar.gz"
  zst = tmp_path / "2026-03-03.tar.zst"
  rows = _members(_ROWS)
  _write_gz(gz, [(rows[0][0], b"a" * 80, 100), rows[1]])
  _write_zst(zst, rows)
  assert not helpers.drop_legacy_gz_if_equivalent_to_zst(
    str(gz), str(zst), log_fn=None
  )
  assert gz.exists()


_KILL_CHILD = textwrap.dedent(
  """
  import os, signal, sys
  sys.path.insert(0, {root!r})
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as h
  step, gz, zst = sys.argv[1:]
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

  if step == "pass1_gz":
    h.stream_archive_member_digests = after(
      "s", h.stream_archive_member_digests, 1)
  elif step == "pass1_zst":
    h.stream_archive_member_digests = after(
      "s", h.stream_archive_member_digests, 2)
  elif step == "pass2":
    h.stream_archive_member_digests = after(
      "s", h.stream_archive_member_digests, 3)
  elif step == "map":
    h.write_sealed_member_map = after("m", h.write_sealed_member_map, 1)
  elif step == "before_unlink":
    h.file_identity = after("i", h.file_identity, 5)
  elif step == "after_unlink":
    h._fsync_dir = after("f", h._fsync_dir, 1)
  h.drop_legacy_gz_if_equivalent_to_zst(gz, zst, log_fn=None)
  """
)


@pytest.mark.parametrize(
  "step,unlinked",
  [
    ("pass1_gz", False),
    ("pass1_zst", False),
    ("pass2", False),
    ("map", False),
    ("before_unlink", False),
    ("after_unlink", True),
  ],
)
def test_post_seal_drop_kill_points(day, tmp_path, step, unlinked):
  """S3: a kill at each gate step keeps the gz or leaves a proven zst."""
  gz, zst, _rows = day
  root = os.path.dirname(os.path.dirname(os.path.dirname(helpers.__file__)))
  script = tmp_path / "child.py"
  script.write_text(_KILL_CHILD.format(root=root))
  proc = subprocess.run(
    [sys.executable, str(script), step, str(gz), str(zst)],
    capture_output=True,
    text=True,
  )
  assert proc.returncode == -signal.SIGKILL, (step, proc.stderr)
  assert gz.exists() is not unlinked, step
  digest = helpers.stream_archive_member_digests(str(zst))
  assert [(m.key, m.size) for m in digest.members] == [
    ("c1/100", 50),
    ("c1/200", 70),
  ]

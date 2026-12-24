"""
Per-day post-seal raw removal: async verify; ingest-thread batched delete.

Attributes:
  MANIFEST_SUBDIR: Attribute.
  MANIFEST_VERSION: Attribute.
  QUARANTINE_SKIP_REASONS: Attribute.
  QUARANTINE_SKIP_STATUSES: Attribute.
  REPAIR_REQUIRED_STATUSES: Non-terminal, non-retryable statuses that block
    ``phase=done`` until repaired (DE-25).
  RETRYABLE_SKIP_REASONS: Attribute.
  RETRYABLE_SKIP_STATUSES: Attribute.
  VERIFY_STAGE_NONE: Attribute.
  VERIFY_STAGE_POST_SEAL: Attribute.
  VERIFY_STAGE_PRE_SEAL: Attribute.
  _LIVE_DAY_STATES: The one in-memory ``_DayRawRemovalState`` per manifest
    path while any coordinator or background verify still holds it, so
    every claim of a day reads and saves the same manifest (DE-40).
  _LIVE_DAY_STATES_LOCK: Guards ``_LIVE_DAY_STATES`` and a direct manifest
    edit of a day with no live state.
  _UNMANIFESTED_RAW_LOGGED: Last ``(adopted_sealed, adopted_unarchived)``
    logged per day, so a sealed-only day's unmanifested-raw line repeats
    only when its counts change.
  _UNMANIFESTED_RAW_SCANS: Per sealed-only tar, the unlisted raw its last
    day listing found, keyed by the ``(zst, manifest)`` archive identities,
    so a day is re-listed only after its zst or manifest changes.
  _UNMANIFESTED_RAW_SCANS_LOCK: Guards ``_UNMANIFESTED_RAW_SCANS``.
  _log_day_raw_verify_complete: Attribute.
  remaining_raw_blocking_day_incomplete: Attribute.
  RAW_GATE_MAX_HOLD_FACTOR: The raw gate holds a day for a live segment at
    most this many times ``live_segment_idle_s()`` from its persisted
    ``first_raw_gate_block_at``; then the day seals and the segment takes
    the late path.
  _RAW_GATE_HELD: Daily ``.tar`` paths with a live segment named for the
    day -> True once the hold ended (census ``raw_gate_held=`` counts the
    False ones). Under space pressure only the oldest listed day is
    released; a released day stays listed until its ``.tar`` is gone, so
    days are released one at a time.
  _RAW_GATE_RELEASE_LOGGED: Per day, the reason of the last logged raw gate
    release, so the ``day_close raw_gate expired`` line repeats only when it
    changes.
  _RAW_GATE_LOCK: Guards ``_RAW_GATE_HELD`` and ``_RAW_GATE_RELEASE_LOGGED``.
"""

from __future__ import annotations

import copy
import os
import threading
import time
import weakref
from collections.abc import Callable
from datetime import date
from typing import Any

from django.db import close_old_connections

import hpcperfstats.dbload.lib.conf_parser as cfg
from hpcperfstats.dbload.lib import (
  sync_timedb_job_discover as jd,
  sync_timedb_space_pressure as space,
)
from hpcperfstats.dbload.lib.archive_compress import compressed_sibling_paths
from hpcperfstats.dbload.lib.file_locking import (
  cleanup_orphan_fnctl_lock_sidecars,
  try_file_write_lock,
)
from hpcperfstats.dbload.lib.print_utils import janitorial_logging
from hpcperfstats.dbload.lib.shutdown_utils import shutdown_requested
from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
  EMPTY_TAR_MAX_BYTES,
  build_day_scoped_closed_raw_by_gz,
  build_remaining_raw_for_daily_tar,
  calendar_date_from_daily_tar_path,
  classify_removable_raw_paths_for_daily_gz,
  classify_removable_raw_paths_for_open_tar,
  ensure_daily_tar_restored_for_append,
  filter_remaining_raw_aligned_to_tar,
  get_mutable_tar_authority_member_map,
  live_segment_idle_s,
  quarantine_dir_for_archive,
  remaining_raw_by_gz_has_paths_on_disk,
  remove_pre_restore_tar_copies,
  remove_salvage_backups_after_parity,
  remove_verified_uncompressed_daily_tars,
  restorable_quarantine_paths_for_day,
  stats_file_is_active_segment,
  stats_path_aligned_to_daily_tar,
  validate_open_tar_for_raw_removal,
  validate_post_seal_tar_zst_parity,
)
from hpcperfstats.dbload.lib.sync_timedb_ingest_readiness import (
  filter_paths_head_ingested,
)
from hpcperfstats.dbload.lib.sync_timedb_liveness import stage_heartbeat
from hpcperfstats.dbload.lib.sync_timedb_persistence import (
  load_persistence_document,
  save_persistence_document,
)
from hpcperfstats.dbload.lib.sync_timedb_sealed_member_map import (
  COVERED,
  DL3_PREFIX_PENDING,
  archive_identity,
  raw_coverage_in_members,
  raw_path_in_sealed_members,
  sealed_members_lookup,
)
from hpcperfstats.dbload.lib.sync_timedb_session_executor import (
  SessionSingleFlightExecutor,
  iter_bounded_thread_pool,
)

MANIFEST_VERSION = 1
MANIFEST_SUBDIR = ".sync_timedb_day_raw_removal"

import contextlib

from hpcperfstats.dbload.lib.sync_timedb_manifest_contract import (
  PHASE_DELETING,
  PHASE_DONE,
  PHASE_VERIFICATION_COMPLETE,
  PHASE_VERIFYING,
)

RETRYABLE_SKIP_REASONS = frozenset(
  {
    "not_head_tail_ingested",
    "not_sample_ingested",  # legacy manifests
    "not_head_ingested",  # legacy manifests
    "not_in_sealed_archive",
    "size_mismatch",
  }
)
RETRYABLE_SKIP_STATUSES = frozenset(
  {
    "skipped_not_head_tail_ingested",
    "skipped_not_sample_ingested",  # legacy manifests
    "skipped_not_head_ingested",  # legacy manifests
    "skipped_not_in_archive",
    "skipped_size_mismatch",
  }
)
QUARANTINE_SKIP_REASONS = frozenset({"quarantine"})
QUARANTINE_SKIP_STATUSES = frozenset({"skipped_quarantine"})
# DE-25: on-disk raw in these statuses is neither verified nor terminal. It
# needs a repair (reseal, stable fingerprint, segment rotation) and must keep
# the day out of ``phase=done``; only quarantine is terminal.
REPAIR_REQUIRED_STATUSES = frozenset(
  {
    "skipped_seal_invalid",
    "skipped_fingerprint_changed",
    "skipped_active_segment",
  }
)
_UNMANIFESTED_RAW_LOGGED: dict[str, tuple[int, int]] = {}
_UNMANIFESTED_RAW_SCANS: dict[str, tuple[tuple[Any, Any], list[str]]] = {}
_UNMANIFESTED_RAW_SCANS_LOCK = threading.Lock()
_LIVE_DAY_STATES: weakref.WeakValueDictionary[str, _DayRawRemovalState] = (
  weakref.WeakValueDictionary()
)
_LIVE_DAY_STATES_LOCK = threading.Lock()
RAW_GATE_MAX_HOLD_FACTOR = 2
_RAW_GATE_HELD: dict[str, bool] = {}
_RAW_GATE_RELEASE_LOGGED: dict[str, str] = {}
_RAW_GATE_LOCK = threading.Lock()

VERIFY_STAGE_NONE = "none"
VERIFY_STAGE_PRE_SEAL = "pre_seal_complete"
VERIFY_STAGE_POST_SEAL = "post_seal_complete"


class RawGateCheckError(OSError):
  """
  The raw gate could not list the day or read its open tar's members.

  An ``OSError`` subclass, so a tar drop that meets it keeps the ``.tar``;
  day close returns ``raw_gate_check_failed`` for it, which requeues the job
  without an attempt bump, bounded by the ``env_defer`` counter.
  """


def unarchived_raw_for_day(
  archive_data_dir: str,
  tar_path: str,
) -> tuple[list[str], list[str]]:
  """
  List the day's raw on disk that no archive copy holds, and its live segments.

  The day close raw gate: the seal, the post-delete reseal and every tar drop
  refuse while either list is non-empty. A closed file counts as archived
  when the open tar or the sealed member map covers it (DL-3 raw coverage).
  A quarantined file the restore would move back into the day
  (``restorable_quarantine_paths_for_day``: ``code_fault`` / ``env_*``) is
  closed raw too, listed by its quarantined path; a terminal quarantine is
  never listed. The day comes from
  the name-only host listing ``jd.closed_raw_paths_for_day``, never the
  shared day-scoped collect, which serializes behind verify passes and stats
  the whole archive (hpcperfstats04 2026-10-29: 08-27's seal waited 14+
  minutes on it). Live segments (``stats_file_is_active_segment``) are listed
  whatever their coverage: they still grow (hpcperfstats02 2026-12-13: a
  ``current`` named for 2026-11-16 was sealed past and its tar dropped).

  Args:
    archive_data_dir (str): Raw stats archive root.
    tar_path (str): Daily ``.tar`` path (it may be absent).

  Returns:
    tuple[list[str], list[str]]: ``(closed, live)``: unarchived closed raw
    paths and the day's live segments.

  Raises:
    RawGateCheckError: When the day listing or the quarantine manifest read
      fails, the open tar member read fails, or the open tar is larger than
      ``EMPTY_TAR_MAX_BYTES`` and its member read returned nothing (a failed
      scan is not an empty tar).

  Examples:
    >>> unarchived_raw_for_day("/nope", "/nope/2020-01-10.tar")
    ([], [])
  """
  day = calendar_date_from_daily_tar_path(tar_path)
  if day is None:
    return [], []
  try:
    named = jd.closed_raw_paths_for_day(
      archive_data_dir, day, include_live=True
    )
    live = [path for path in named if stats_file_is_active_segment(path)]
    closed = [
      path for path in named if path not in live
    ] + restorable_quarantine_paths_for_day(archive_data_dir, day)
    if not closed:
      return [], live
    tar_size = os.path.getsize(tar_path) if os.path.isfile(tar_path) else 0
    in_tar = (
      (get_mutable_tar_authority_member_map(tar_path) or {}) if tar_size else {}
    )
  except (OSError, RuntimeError, ValueError) as exc:
    raise RawGateCheckError(f"raw gate check failed tar={tar_path}") from exc
  if not in_tar and tar_size > EMPTY_TAR_MAX_BYTES:
    raise RawGateCheckError(f"open tar member read failed tar={tar_path}")
  in_zst = sealed_members_lookup(tar_path + ".zst") or {}
  unarchived = [
    path
    for path in closed
    if not raw_path_in_sealed_members(path, in_tar, tar_path)
    and not raw_path_in_sealed_members(path, in_zst, tar_path + ".zst")
  ]
  return unarchived, live


def raw_gate_held_count() -> int:
  """
  Return how many days the raw gate holds open for a live segment.

  Census token ``raw_gate_held=``; days whose ``.tar`` is gone are pruned.

  Returns:
    int: Held day count.

  Examples:
    >>> raw_gate_held_count() >= 0
    True
  """
  with _RAW_GATE_LOCK:
    for tar in [t for t in _RAW_GATE_HELD if not os.path.isfile(t)]:
      del _RAW_GATE_HELD[tar]
    return sum(not released for released in _RAW_GATE_HELD.values())


def _log_day_raw_verify_complete(
  log_fn: Any,
  *,
  label: str,
  day_iso: str,
  verified: int,
  skipped: int,
) -> None:
  """Emit the day-raw verify-complete INFO line.

  ``label=""`` is post-seal verify. ``label="pre-seal"`` is the pre-seal
  pass. Missing ``log_fn`` is a no-op.

  Args:
    log_fn (Any): Logger callable, or None.
    label (str): Empty or ``pre-seal``.
    day_iso (str): Calendar day ISO token.
    verified (int): Verified path count from the manifest.
    skipped (int): Skipped path count from the manifest.

  Returns:
    None

  Examples:
    >>> logs = []
    >>> _log_day_raw_verify_complete(
    ...   lambda msg, **_k: logs.append(msg),
    ...   label="",
    ...   day_iso="2026-01-02",
    ...   verified=3,
    ...   skipped=1,
    ... )
    >>> logs[0]
    'Day raw removal verify complete day=2026-01-02 verified=3 skipped=1'
  """
  if not log_fn:
    return
  prefix = "Day raw removal verify complete"
  if label:
    prefix = f"Day raw removal {label} verify complete"
  log_fn(
    f"{prefix} day={day_iso} verified={verified} skipped={skipped}",
    flush=True,
  )


def day_removal_manifest_dir(archive_data_dir: str) -> str:
  """
  Day removal manifest dir.

  Args:
    archive_data_dir (str): String for archive data dir.

  Returns:
    str: str produced by this call.

  Examples:
    >>> day_removal_manifest_dir("x")  # doctest: +SKIP
  """
  return os.path.join(archive_data_dir, MANIFEST_SUBDIR)


def day_removal_manifest_path(archive_data_dir: str, day_date: date) -> str:
  """
  Day removal manifest path.

  Args:
    archive_data_dir (str): String for archive data dir.
    day_date (date): Day date.

  Returns:
    str: str produced by this call.

  Examples:
    >>> day_removal_manifest_path("x", None)  # doctest: +SKIP
  """
  return os.path.join(
    day_removal_manifest_dir(archive_data_dir),
    f"{day_date.isoformat()}.json",
  )


def _path_fingerprint(path: str) -> dict[str, int] | None:
  """
  Internal helper to handle path fingerprint.

  Args:
    path (str): String for path.

  Returns:
    Optional[Dict[str, int]]: Optional[Dict[str, int]] - the result, or None
    when unavailable.

  Examples:
    >>> _path_fingerprint("x")  # doctest: +SKIP
  """
  try:
    st = os.stat(path)
    return {"mtime": int(st.st_mtime_ns), "size": int(st.st_size)}
  except OSError:
    return None


def _new_manifest(tar_path: str) -> dict[str, Any]:
  """
  Internal helper to handle new manifest.

  Args:
    tar_path (str): String for tar path.

  Returns:
    Dict[str, Any]: Dict[str, Any] produced by this call.

  Examples:
    >>> _new_manifest("x")  # doctest: +SKIP
  """
  return {
    "version": MANIFEST_VERSION,
    "tar_path": os.path.normpath(tar_path),
    "phase": PHASE_VERIFYING,
    "verify_stage": VERIFY_STAGE_NONE,
    "worker_stage": "",
    "members_done": 0,
    "members_total": 0,
    "last_progress_ts": None,
    "started_at": time.time(),
    "completed_at": None,
    "verified_count": 0,
    "skipped_count": 0,
    "deleted_count": 0,
    "entries": {},
  }


def _load_manifest(path: str, tar_path: str) -> dict[str, Any]:
  """
  Internal helper to load the manifest.

  Args:
    path (str): String for path.
    tar_path (str): String for tar path.

  Returns:
    Dict[str, Any]: Dict[str, Any] produced by this call.

  Examples:
    >>> _load_manifest("x", "x")  # doctest: +SKIP
  """
  payload = load_persistence_document(path, "day_raw_removal", default=None)
  if not isinstance(payload, dict):
    return _new_manifest(tar_path)
  payload.setdefault("version", MANIFEST_VERSION)
  payload.setdefault("entries", {})
  payload.setdefault("tar_path", os.path.normpath(tar_path))
  payload.setdefault("verify_stage", VERIFY_STAGE_NONE)
  return payload


def _save_manifest(path: str, payload: dict[str, Any]) -> None:
  """
  Internal helper to save the manifest.

  Args:
    path (str): String for path.
    payload (Dict[str, Any]): Mapping for payload.

  Returns:
    None

  Examples:
    >>> _save_manifest("x", {})  # doctest: +SKIP
  """
  save_persistence_document(path, "day_raw_removal", payload)


def _entry_fingerprint(entry: dict[str, Any]) -> dict[str, int] | None:
  """
  Internal helper to handle entry fingerprint.

  Args:
    entry (Dict[str, Any]): Mapping for entry.

  Returns:
    Optional[Dict[str, int]]: Optional[Dict[str, int]] - the result, or None
    when unavailable.

  Examples:
    >>> _entry_fingerprint({})  # doctest: +SKIP
  """
  if "mtime" not in entry or "size" not in entry:
    return None
  return {"mtime": int(entry["mtime"]), "size": int(entry["size"])}


def mark_absent_verified_entries_deleted(entries: dict[str, Any]) -> int:
  """
  Record verified, not-deleted entries whose raw path is gone as deleted.

  Bookkeeping for a day being finalized to ``phase=done`` (DE-24 close and
  the tar-drop finish): the same ``already_absent`` marking as
  ``apply_batch_delete``, keyed by the manifest path. An entry whose raw
  still exists (``os.path.lexists``) is never touched, and nothing is
  deleted from disk.

  Args:
    entries (dict[str, Any]): Manifest ``entries`` (raw path -> entry
      dict), updated in place; non-dict entries are skipped.

  Returns:
    int: Number of entries newly marked deleted.

  Examples:
    >>> entries = {
    ...   "/nonexistent/c001/1767355200": {"status": "verified"},
    ...   "/": {"status": "verified"},
    ... }
    >>> mark_absent_verified_entries_deleted(entries)
    1
    >>> entries["/nonexistent/c001/1767355200"]["delete_reason"]
    'already_absent'
    >>> "deleted" in entries["/"]
    False
  """
  marked = 0
  for path, entry in entries.items():
    if (
      isinstance(entry, dict)
      and entry.get("status") == "verified"
      and not entry.get("deleted")
      and not os.path.lexists(path)
    ):
      entry["deleted"] = True
      entry["delete_reason"] = "already_absent"
      marked += 1
  return marked


def mark_day_removal_manifest_done(manifest_path: str) -> None:
  """
  Set a complete day's manifest to ``phase=done`` (the DE-24 close).

  Also marks every verified entry whose raw is gone ``already_absent``.
  When a claim or background verify still holds the day's live state, the
  edit goes into that state and is saved from it, so its next save keeps
  ``done`` (DE-40); otherwise the file is edited while no state can load it.

  Args:
    manifest_path (str): ``.sync_timedb_day_raw_removal/YYYY-MM-DD.json``.

  Returns:
    None

  Examples:
    >>> import shutil, tempfile
    >>> d = tempfile.mkdtemp()
    >>> path = day_removal_manifest_path(d, date(2026, 1, 2))
    >>> doc = _new_manifest(os.path.join(d, "2026-01-02.tar"))
    >>> doc["phase"] = "deleting"
    >>> _save_manifest(path, doc)
    >>> mark_day_removal_manifest_done(path)
    >>> load_persistence_document(path, "day_raw_removal")["phase"]
    'done'
    >>> shutil.rmtree(d)
  """
  with _LIVE_DAY_STATES_LOCK:
    state = _LIVE_DAY_STATES.get(os.path.normpath(manifest_path))
    if state is None:
      doc = load_persistence_document(manifest_path, "day_raw_removal")
      doc.update(phase=PHASE_DONE, completed_at=time.time())
      mark_absent_verified_entries_deleted(doc.get("entries") or {})
      _save_manifest(manifest_path, doc)
      return
    with state._lock:
      state._manifest.update(phase=PHASE_DONE, completed_at=time.time())
      mark_absent_verified_entries_deleted(state._manifest.get("entries", {}))
  state._persist_manifest()


class _DayRawRemovalState:
  """
  Per-calendar-day verify/delete state backed by a JSON manifest.

  Attributes:
    _closed_raw_pass_memo: Attribute.
    _closed_raw_pass_memo_active: Attribute.
    _lock: Attribute.
    _manifest: Attribute.
    _manifest_path: Attribute.
    _pipeline_future: Attribute.
    _save_lock: Serializes manifest writes, so snapshots reach disk in the
      order they were taken.
    _validation_cache: Attribute.
    _verify_sealed_members: Attribute.
    archive_data_dir: Attribute.
    classify_quarantine_skip_path: Attribute.
    day_date: Attribute.
    get_allow_day_scoped_closed_raw: Attribute.
    get_ingest_active_skip_paths: Attribute.
    get_maintenance_snapshot: Attribute.
    get_quarantine_skip_paths: Attribute.
    host_name_ext: Attribute.
    ingest_ready_fn: Attribute.
    log_fn: Attribute.
    tar_path: Attribute.
    tgz_archive_dir: Attribute.
  """

  def __init__(
    self,
    *,
    tar_path: str,
    archive_data_dir: str,
    host_name_ext: str,
    tgz_archive_dir: str,
    log_fn: Any,
    get_quarantine_skip_paths: Callable[[], set[str]],
    ingest_ready_fn: Callable[[str], bool] | None = None,
    get_maintenance_snapshot: Callable[[], Any] | None = None,
    get_ingest_active_skip_paths: Callable[[], set[str]] | None = None,
    classify_quarantine_skip_path: Callable[[str], str] | None = None,
    get_allow_day_scoped_closed_raw: Callable[[], bool] | None = None,
  ) -> None:
    """
    Initialize a new instance.

    Args:
      tar_path (str): String for tar path.
      archive_data_dir (str): String for archive data dir.
      host_name_ext (str): String for host name ext.
      tgz_archive_dir (str): String for tgz archive dir.
      log_fn (Any): Callable invoked by this helper.
      get_quarantine_skip_paths (Callable[[], Set[str]]): Get quarantine skip
      paths.
      ingest_ready_fn (Optional[Callable[[str], bool]]): Ingest ready fn, or
      None when absent.
      get_maintenance_snapshot (Optional[Callable[[], Any]]): Get maintenance
      snapshot, or None when absent.
      get_ingest_active_skip_paths (Optional[Callable[[], Set[str]]]): Get
      ingest active skip paths, or None when absent.
      classify_quarantine_skip_path (Optional[Callable[[str], str]]): Classify
      quarantine skip path, or None when absent.
      get_allow_day_scoped_closed_raw (Optional[Callable[[], bool]]): Get
      allow day scoped closed raw, or None when absent.

    Returns:
      None

    Raises:
      ValueError: Raised when ``__init__`` hits a ``ValueError`` failure path.

    Examples:
      >>> __init__(0)  # doctest: +SKIP
    """
    self.tar_path = os.path.normpath(tar_path)
    self.archive_data_dir = archive_data_dir
    self.host_name_ext = host_name_ext
    self.tgz_archive_dir = tgz_archive_dir
    self.log_fn = log_fn
    self.get_quarantine_skip_paths = get_quarantine_skip_paths
    self.ingest_ready_fn = ingest_ready_fn
    self.get_maintenance_snapshot = get_maintenance_snapshot
    self.get_ingest_active_skip_paths = get_ingest_active_skip_paths
    self.classify_quarantine_skip_path = classify_quarantine_skip_path
    self.get_allow_day_scoped_closed_raw = get_allow_day_scoped_closed_raw or (
      lambda: True
    )
    day_date = calendar_date_from_daily_tar_path(self.tar_path)
    if day_date is None:
      raise ValueError(f"invalid daily tar path: {tar_path}")
    self.day_date = day_date
    self._manifest_path = day_removal_manifest_path(archive_data_dir, day_date)
    self._lock = threading.Lock()
    self._save_lock = threading.Lock()
    self._manifest = _load_manifest(self._manifest_path, self.tar_path)
    self._validation_cache = {"hits": 0, "misses": 0}
    self._pipeline_future = None
    self._verify_sealed_members = None
    # Memoize day-scoped closed_raw within one apply_batch_delete / handoff
    # pass (soak: uncached rebuild logged hundreds of times per tick).
    self._closed_raw_pass_memo: dict[str, list[str]] | None = None
    self._closed_raw_pass_memo_active: bool = False

  def _persist_manifest(self) -> None:
    """
    Write the current manifest to disk.

    The snapshot is taken under ``_save_lock``, so a write never lands after
    a write of a newer snapshot (DE-40). The manifest lock is held only for
    the copy, never for the file write.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._manifest["members_done"] = 4
      >>> st._persist_manifest()
      >>> _load_manifest(st._manifest_path, st.tar_path)["members_done"]
      4
      >>> shutil.rmtree(d)
    """
    with self._save_lock:
      with self._lock:
        snapshot = copy.deepcopy(self._manifest)
      _save_manifest(self._manifest_path, snapshot)

  def phase(self) -> str:
    """
    Return the current phase for this object.

    Returns:
      str: str produced by this call.

    Examples:
      >>> _DayRawRemovalState().phase()  # doctest: +SKIP
    """
    with self._lock:
      return str(self._manifest.get("phase") or PHASE_VERIFYING)

  def verify_stage(self) -> str:
    """
    Verify stage.

    Returns:
      str: str produced by this call.

    Examples:
      >>> _DayRawRemovalState().verify_stage()  # doctest: +SKIP
    """
    with self._lock:
      return str(self._manifest.get("verify_stage") or VERIFY_STAGE_NONE)

  def pre_seal_verification_complete(self) -> bool:
    """
    Pre seal verification complete.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> _DayRawRemovalState().pre_seal_verification_complete()  # doctest: +SKIP
    """
    stage = self.verify_stage()
    if stage in (VERIFY_STAGE_PRE_SEAL, VERIFY_STAGE_POST_SEAL):
      return True
    # Legacy manifests from post-seal-only verify before verify-before-seal.
    return self.phase() in (
      PHASE_VERIFICATION_COMPLETE,
      PHASE_DELETING,
      PHASE_DONE,
    )

  def post_seal_verification_complete(self) -> bool:
    """
    Post seal verification complete.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st.post_seal_verification_complete()
      False
      >>> st._manifest["verify_stage"] = VERIFY_STAGE_POST_SEAL
      >>> st.post_seal_verification_complete()
      True
      >>> shutil.rmtree(d)
    """
    return self.verify_stage() == VERIFY_STAGE_POST_SEAL

  def verification_complete(self) -> bool:
    """
    Verification complete.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> _DayRawRemovalState().verification_complete()  # doctest: +SKIP
    """
    return self.phase() in (
      PHASE_VERIFICATION_COMPLETE,
      PHASE_DELETING,
      PHASE_DONE,
    )

  def delete_phase_done(self) -> bool:
    """
    Delete the phase done.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> _DayRawRemovalState().delete_phase_done()  # doctest: +SKIP
    """
    return self.phase() == PHASE_DONE

  def _resolve_maintenance_snapshot(self) -> Any:
    """
    Internal helper to resolve the maintenance snapshot.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> _DayRawRemovalState()._resolve_maintenance_snapshot()  # doctest: +SKIP
    """
    if self.get_maintenance_snapshot is None:
      return None
    try:
      return self.get_maintenance_snapshot()
    except Exception:
      return None

  def _build_remaining_raw_for_daily_tar(self) -> dict[str, list[str]]:
    """
    Day-scoped or snapshot remaining_raw for this daily tar.

    Within one day_close job (or delete/handoff pass), reuse the memoized map so
    completion helpers do not rebuild/log ``day-scoped closed_raw`` many times.

    Returns:
      Dict[str, List[str]]: Mapping of compressed path to closed raw paths.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._build_remaining_raw_for_daily_tar() == {
      ...   os.path.join(d, "2026-01-02.tar.zst"): [raw]
      ... }
      True
      >>> shutil.rmtree(d)
    """
    if (
      self._closed_raw_pass_memo_active
      and self._closed_raw_pass_memo is not None
    ):
      return self._closed_raw_pass_memo
    snap = self._resolve_maintenance_snapshot()
    if snap is None and not self.get_allow_day_scoped_closed_raw():
      remaining: dict[str, list[str]] = {}
    else:
      remaining = build_remaining_raw_for_daily_tar(
        self.archive_data_dir,
        self.host_name_ext,
        self.tgz_archive_dir,
        self.tar_path,
        maintenance_snapshot=snap,
        allow_full_snapshot=False,
        log_fn=self.log_fn,
      )
    if self._closed_raw_pass_memo_active:
      self._closed_raw_pass_memo = remaining
    return remaining

  def _clear_closed_raw_pass_memo(self) -> None:
    """
    Drop day-scoped closed_raw memo for the next day_close job or delete pass.

    Returns:
      None

    Examples:
      >>> _DayRawRemovalState()._clear_closed_raw_pass_memo()  # doctest: +SKIP
    """
    self._closed_raw_pass_memo = None
    self._closed_raw_pass_memo_active = False

  def _begin_closed_raw_pass_memo(self) -> None:
    """
    Start a fresh closed_raw memo window for one day_close job (or delete pass).

    Returns:
      None

    Examples:
      >>> _DayRawRemovalState()._begin_closed_raw_pass_memo()  # doctest: +SKIP
    """
    self._closed_raw_pass_memo = None
    self._closed_raw_pass_memo_active = True

  def _closed_raw_paths_on_disk(self) -> list[str]:
    """
    Closed raw paths still on disk for this day (memoized per delete pass).

    Returns:
      List[str]: Flat list of closed raw paths.

    Examples:
      >>> _DayRawRemovalState()._closed_raw_paths_on_disk()  # doctest: +SKIP
    """
    if self.delete_phase_done():
      blocking = self._blocking_manifest_paths_on_disk()
      if blocking:
        return blocking
      return []
    if self.verification_complete() or self.phase() == PHASE_DELETING:
      seen: set[str] = set()
      paths: list[str] = []
      for path in self._blocking_manifest_paths_on_disk():
        if path not in seen:
          seen.add(path)
          paths.append(path)
      for path in self._manifest_retryable_paths_on_disk():
        if path not in seen:
          seen.add(path)
          paths.append(path)
      return paths
    remaining = self._build_remaining_raw_for_daily_tar()
    paths = []
    for raw_list in (remaining or {}).values():
      paths.extend(raw_list or [])
    return paths

  def _has_closed_raw_existing_on_disk(self) -> bool:
    """
    Internal helper to check whether closed raw existing on disk is present.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._has_closed_raw_existing_on_disk()
      False
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st._has_closed_raw_existing_on_disk()
      True
      >>> shutil.rmtree(d)
    """
    if self._only_quarantine_terminal_on_disk():
      self._finalize_quarantine_terminal_done()
      return False
    if self.delete_phase_done():
      if self._blocking_manifest_paths_on_disk():
        return True
      if self._unmanifested_closed_raw_paths():
        return True
      if self._ghost_deleted_paths_on_disk():
        return False
      return False
    if self.verification_complete():
      if self._blocking_manifest_paths_on_disk():
        return True
      if self._ghost_deleted_paths_on_disk():
        return True
      return bool(self._manifest_retryable_paths_on_disk())
    remaining = self._build_remaining_raw_for_daily_tar()
    zst_path, _gz_path = compressed_sibling_paths(self.tar_path)
    return remaining_raw_by_gz_has_paths_on_disk(remaining, zst_path)

  def _filter_accrual_paths_blocking_tar_drop(
    self,
    remaining: dict[str, list[str]],
  ) -> dict[str, list[str]]:
    """
    Internal helper to handle filter accrual paths blocking tar drop.

    Args:
      remaining (Dict[str, List[str]]): Mapping for remaining.

    Returns:
      Dict[str, List[str]]: Dict[str, List[str]] produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> gone = os.path.join(d, "c001.cluster", "1767358800")
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> zst = os.path.join(d, "2026-01-02.tar.zst")
      >>> st._filter_accrual_paths_blocking_tar_drop({zst: [raw, gone]}) == {
      ...   zst: [raw]
      ... }
      True
      >>> st.get_quarantine_skip_paths = lambda: {raw}
      >>> st._filter_accrual_paths_blocking_tar_drop({zst: [raw, gone]})
      {}
      >>> shutil.rmtree(d)
    """
    if not remaining:
      return {}
    skip_paths = set(self.get_quarantine_skip_paths() or ())
    with self._lock:
      entries = dict(self._manifest.get("entries", {}))
    filtered: dict[str, list[str]] = {}
    for gz_path, raw_list in remaining.items():
      blockers: list[str] = []
      for path in raw_list or []:
        if not os.path.isfile(path):
          continue
        if path in skip_paths:
          continue
        entry = entries.get(path)
        if entry is not None and self._entry_is_quarantine_terminal_skip(entry):
          continue
        blockers.append(path)
      if blockers:
        filtered[gz_path] = blockers
    return filter_remaining_raw_aligned_to_tar(
      filtered,
      self.tar_path,
      tgz_archive_dir=self.tgz_archive_dir,
    )

  def _remaining_raw_paths_blocking_tar_drop(
    self, *, note_gate_block: bool = False
  ) -> dict[str, list[str]]:
    """
    Accrual map whose on-disk paths block ``.tar`` unlink.

    Manifest- and quarantine-aware; in ``verification_complete`` /
    ``deleting`` / ``done`` with an open tar it adds the raw gate
    (``raw_gate_blockers``).

    Args:
      note_gate_block (bool): Start or clear the raw gate hold clock (the
        tar drop calls only).

    Returns:
      Dict[str, List[str]]: Dict[str, List[str]] produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._remaining_raw_paths_blocking_tar_drop() == {
      ...   os.path.join(d, "2026-01-02.tar.zst"): [raw]
      ... }
      True
      >>> shutil.rmtree(d)
    """
    if self._only_quarantine_terminal_on_disk():
      self._finalize_quarantine_terminal_done()
      return {}
    if self.delete_phase_done() or self.verification_complete():
      blocking = (
        self._blocking_manifest_paths_on_disk()
        or self._adopt_unmanifested_raw()
        or self._raw_gate_paths(note=note_gate_block)
      )
      zst_path, _gz_path = compressed_sibling_paths(self.tar_path)
      return {zst_path: blocking} if blocking else {}
    return self._filter_accrual_paths_blocking_tar_drop(
      self._build_remaining_raw_for_daily_tar(),
    )

  def _raw_gate_paths(self, *, note: bool) -> list[str]:
    """
    Return the raw gate blockers of a day whose open ``.tar`` exists.

    ``_adopt_unmanifested_raw`` covers only sealed-only days, so without this
    a ``verification_complete`` / ``deleting`` / ``done`` manifest let all
    three tar drops (in-seal, ``try_finish_tar_drop_if_ready``,
    ``apply_batch_delete`` completion) trust the manifest while raw it never
    listed sat on disk (hpcperfstats02 2026-12-14: 2026-11-16's tar dropped
    with an unmanifested ``current`` segment on disk).

    Args:
      note (bool): Start or clear ``first_raw_gate_block_at`` (seal and tar
        drop stages only).

    Returns:
      list[str]: Unarchived closed raw plus the live segments still holding
      the day; empty without an open tar.

    Raises:
      RawGateCheckError: From ``unarchived_raw_for_day`` (the drop fails
        closed).

    Examples:
      >>> _DayRawRemovalState()._raw_gate_paths(note=False)
      ... # doctest: +SKIP
      []
    """
    if not os.path.isfile(self.tar_path):
      return []
    closed, live = self.raw_gate_blockers(note=note)
    return closed + live

  def raw_gate_blockers(self, *, note: bool) -> tuple[list[str], list[str]]:
    """
    Return what holds this day's seal and tar drop: ``(closed, live)``.

    ``closed`` (unarchived closed raw named for the day) blocks with no cap
    (``sync-timedb-db-before-archive-contract.md``, unmapped closed raw).
    ``live`` (the day's live segments) blocks until each goes idle
    (``live_segment_idle_s``), or until ``RAW_GATE_MAX_HOLD_FACTOR`` x
    ``live_segment_idle_s()`` after the persisted ``first_raw_gate_block_at``,
    or, under space pressure, while no older day is held; then it is empty
    and the segment takes the late path.

    Args:
      note (bool): Persist ``first_raw_gate_block_at`` on the first pass a
        live segment alone holds the day, and drop it once none does (seal
        and tar drop stages; unarchived closed raw leaves the clock alone).

    Returns:
      tuple[list[str], list[str]]: Closed unarchived raw and live segments
      that still hold the day.

    Raises:
      RawGateCheckError: From ``unarchived_raw_for_day``.

    Examples:
      >>> _DayRawRemovalState().raw_gate_blockers(note=True)
      ... # doctest: +SKIP
      ([], [])
    """
    closed, live = unarchived_raw_for_day(self.archive_data_dir, self.tar_path)
    if note and not closed:
      self._note_raw_gate_block(bool(live))
    held = bool(live) and not self._raw_gate_released(len(live))
    with _RAW_GATE_LOCK:
      if live:
        _RAW_GATE_HELD[self.tar_path] = not held
      else:
        _RAW_GATE_HELD.pop(self.tar_path, None)
    return closed, live if held else []

  def _note_raw_gate_block(self, blocked: bool) -> None:
    """
    Start or clear the persisted live-segment hold clock of this day.

    Args:
      blocked (bool): A live segment holds the day on this pass.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._note_raw_gate_block(True)
      >>> "first_raw_gate_block_at" in st._manifest
      True
      >>> st._note_raw_gate_block(False)
      >>> "first_raw_gate_block_at" in st._manifest
      False
      >>> shutil.rmtree(d)
    """
    with self._lock:
      if blocked == ("first_raw_gate_block_at" in self._manifest):
        return
      if blocked:
        self._manifest["first_raw_gate_block_at"] = time.time()
      else:
        self._manifest.pop("first_raw_gate_block_at", None)
    if not blocked:
      with _RAW_GATE_LOCK:
        _RAW_GATE_RELEASE_LOGGED.pop(self.day_date.isoformat(), None)
    self._persist_manifest()

  def _raw_gate_released(self, live_n: int) -> bool:
    """
    Return True when the live-segment hold of this day has ended.

    It ends ``RAW_GATE_MAX_HOLD_FACTOR`` x ``live_segment_idle_s()`` after the
    persisted ``first_raw_gate_block_at`` (a restart keeps the clock), or
    under space pressure when no older day is held (the oldest held day seals
    first). The first release per day and reason logs
    ``day_close raw_gate expired day= n= reason= held_s=``.

    Args:
      live_n (int): Live segments named for the day.

    Returns:
      bool: True when the live segments no longer hold the day.

    Examples:
      >>> _DayRawRemovalState()._raw_gate_released(1)  # doctest: +SKIP
      False
    """

    with self._lock:
      first = self._manifest.get("first_raw_gate_block_at")
    held_s = time.time() - float(first) if first is not None else 0.0
    reason = ""
    if (
      first is not None
      and held_s >= RAW_GATE_MAX_HOLD_FACTOR * live_segment_idle_s()
    ):
      reason = "max_hold"
    elif space.under_pressure(self.tgz_archive_dir):
      with _RAW_GATE_LOCK:
        older = [
          t
          for t in _RAW_GATE_HELD
          if os.path.basename(t) < os.path.basename(self.tar_path)
          and os.path.isfile(t)
        ]
      reason = "" if older else "space_pressure"
    if not reason:
      return False
    day = self.day_date.isoformat()
    with _RAW_GATE_LOCK:
      fresh = _RAW_GATE_RELEASE_LOGGED.get(day) != reason
      _RAW_GATE_RELEASE_LOGGED[day] = reason
    if fresh and self.log_fn:
      with janitorial_logging():
        self.log_fn(
          f"day_close raw_gate expired day={day} n={live_n} reason={reason} "
          f"held_s={held_s:.0f}",
          flush=True,
        )
    return True

  def _count_quarantine_accrual_paths_on_disk(self) -> int:
    """
    Internal helper to count the quarantine accrual paths on disk.

    Returns:
      int: int produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._count_quarantine_accrual_paths_on_disk()
      0
      >>> st.get_quarantine_skip_paths = lambda: {raw}
      >>> st._count_quarantine_accrual_paths_on_disk()
      1
      >>> shutil.rmtree(d)
    """
    if self.verification_complete() or self.phase() == PHASE_DELETING:
      blocking = self._remaining_raw_paths_blocking_tar_drop()
      skip_paths = set(self.get_quarantine_skip_paths() or ())
      with self._lock:
        entries = dict(self._manifest.get("entries", {}))
      count = 0
      for paths in (blocking or {}).values():
        for path in paths or []:
          if not os.path.isfile(path):
            continue
          if path in skip_paths:
            count += 1
            continue
          entry = entries.get(path)
          if entry is not None and self._entry_is_quarantine_terminal_skip(
            entry
          ):
            count += 1
      return count
    remaining = self._build_remaining_raw_for_daily_tar()
    skip_paths = set(self.get_quarantine_skip_paths() or ())
    with self._lock:
      entries = dict(self._manifest.get("entries", {}))
    count = 0
    for paths in (remaining or {}).values():
      for path in paths or []:
        if not os.path.isfile(path):
          continue
        if path in skip_paths:
          count += 1
          continue
        entry = entries.get(path)
        if entry is not None and self._entry_is_quarantine_terminal_skip(entry):
          count += 1
    return count

  def _log_tar_drop_skip(self, reason: str, *, sealed_ok: bool = True) -> None:
    """
    Internal helper to log the tar drop skip.

    Args:
      reason (str): String for reason.
      sealed_ok (bool): Boolean flag for sealed ok.

    Returns:
      None

    Examples:
      >>> _DayRawRemovalState()._log_tar_drop_skip("x", True)  # doctest: +SKIP
    """
    if not self.log_fn:
      return
    blocking = self._remaining_raw_paths_blocking_tar_drop()
    remaining_n = sum(
      1
      for paths in (blocking or {}).values()
      for path in (paths or [])
      if os.path.isfile(path)
    )
    quarantine_n = self._count_quarantine_accrual_paths_on_disk()
    sealed = "ok" if sealed_ok else "missing"
    with janitorial_logging():
      self.log_fn(
        f"tar_drop_skip day={self.day_date.isoformat()} reason={reason} remaining_n={remaining_n} quarantine_n={quarantine_n} sealed={sealed} validation=ok",
        flush=True,
      )

  def _blocking_raw_is_sealed_under_pressure(
    self, blocking: dict[str, list[str]]
  ) -> bool:
    """
    Return True when space pressure lets the tar go before its raw.

    Raw the sealed map covers (DL-3) may still wait for its DB proof; the
    tar adds no copy of it. Every raw file named for the day must be covered
    (the raw gate finds none unarchived and no live segment); one missing
    from the ``.tar.zst`` keeps the tar, so the day never needs a restore.

    Args:
      blocking (dict[str, list[str]]): Raw paths that hold the tar drop.

    Returns:
      bool: True when the tar may be dropped although raw remains.

    Raises:
      RawGateCheckError: The raw gate could not list the day.

    Examples:
      >>> _DayRawRemovalState()._blocking_raw_is_sealed_under_pressure({})
      ... # doctest: +SKIP
      False
    """
    if not space.under_pressure(self.tar_path):
      return False
    zst_path, _gz_path = compressed_sibling_paths(self.tar_path)
    members = sealed_members_lookup(zst_path)
    if members is None or not all(
      raw_path_in_sealed_members(path, members, zst_path)
      for paths in blocking.values()
      for path in paths
      if os.path.exists(path)
    ):
      return False
    closed, live = self.raw_gate_blockers(note=False)
    return not closed and not live

  def try_finish_tar_drop_if_ready(self) -> bool:
    """
    Drop ``.tar`` when sealed and no closed raw files remain on disk.

    Under space pressure raw the sealed copy covers does not hold the tar
    (``_blocking_raw_is_sealed_under_pressure``); the manifest then stays
    open, because that raw is still to be deleted.

    Returns:
      bool: True when the tar is gone.

    Examples:
      >>> _DayRawRemovalState().try_finish_tar_drop_if_ready()  # doctest: +SKIP
    """
    if not os.path.isfile(self.tar_path):
      return True
    zst_path, gz_path = compressed_sibling_paths(self.tar_path)
    if not (os.path.isfile(zst_path) or os.path.isfile(gz_path)):
      self._log_tar_drop_skip("sealed_missing", sealed_ok=False)
      return False
    remaining_raw = self._remaining_raw_paths_blocking_tar_drop(
      note_gate_block=True
    )
    raw_left = remaining_raw_by_gz_has_paths_on_disk(remaining_raw, zst_path)
    if raw_left and not self._blocking_raw_is_sealed_under_pressure(
      remaining_raw
    ):
      self._log_tar_drop_skip("remaining_raw_on_disk")
      return False
    remove_verified_uncompressed_daily_tars(
      self.tgz_archive_dir,
      log_fn=self.log_fn,
      remaining_raw_by_gz={} if raw_left else remaining_raw,
      force_remove_uncompressed_tar=False,
      only_daily_tar_paths={self.tar_path},
    )
    if os.path.isfile(self.tar_path):
      return False
    if raw_left:
      if self.log_fn:
        self.log_fn(
          "Day raw removal tar drop under space pressure "
          f"day={self.day_date.isoformat()} (all remaining raw is sealed)",
          flush=True,
        )
      return True
    with self._lock:
      if self._manifest.get("phase") != PHASE_DONE:
        self._manifest["phase"] = PHASE_DONE
        self._manifest["completed_at"] = time.time()
      # A later restore of the day starts a fresh live-segment hold.
      self._manifest.pop("first_raw_gate_block_at", None)
      mark_absent_verified_entries_deleted(self._manifest.get("entries", {}))
    self._persist_manifest()
    if self.log_fn:
      self.log_fn(
        f"Day raw removal tar drop complete day={self.day_date.isoformat()}",
        flush=True,
      )
    return True

  def _entry_is_retryable_skip(self, entry: dict[str, Any]) -> bool:
    """
    Internal helper to handle entry is retryable skip.

    Args:
      entry (Dict[str, Any]): Mapping for entry.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> _DayRawRemovalState()._entry_is_retryable_skip({})  # doctest: +SKIP
    """
    if not isinstance(entry, dict):
      return False
    reason = str(entry.get("reason") or "")
    status = str(entry.get("status") or "")
    return reason in RETRYABLE_SKIP_REASONS or status in RETRYABLE_SKIP_STATUSES

  def _entry_is_quarantine_terminal_skip(self, entry: dict[str, Any]) -> bool:
    """
    Internal helper to handle entry is quarantine terminal skip.

    Args:
      entry (Dict[str, Any]): Mapping for entry.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._entry_is_quarantine_terminal_skip(
      ...   {"status": "skipped_quarantine", "reason": "quarantine"}
      ... )
      True
      >>> st._entry_is_quarantine_terminal_skip({"status": "verified"})
      False
      >>> shutil.rmtree(d)
    """
    if not isinstance(entry, dict):
      return False
    reason = str(entry.get("reason") or "")
    status = str(entry.get("status") or "")
    return (
      reason in QUARANTINE_SKIP_REASONS or status in QUARANTINE_SKIP_STATUSES
    )

  def _needs_retry_after_ingest(self) -> bool:
    """
    Internal helper to handle needs retry after ingest.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> _DayRawRemovalState()._needs_retry_after_ingest()  # doctest: +SKIP
    """
    if self.phase() != PHASE_DONE:
      return False
    with self._lock:
      entries = dict(self._manifest.get("entries", {}))
    for path in self._closed_raw_paths_on_disk():
      if not os.path.isfile(path):
        continue
      entry = entries.get(path)
      if entry is None or self._entry_is_retryable_skip(entry):
        return True
    return False

  def _reset_for_reverify(self) -> None:
    """
    Internal helper to handle reset for reverify.

    Returns:
      None

    Examples:
      >>> _DayRawRemovalState()._reset_for_reverify()  # doctest: +SKIP
    """
    with self._lock:
      self._manifest = _new_manifest(self.tar_path)

    self._persist_manifest()

  def _all_closed_raw_terminal_or_gone(self) -> bool:
    """
    Internal helper to handle all closed raw terminal or gone.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._all_closed_raw_terminal_or_gone()
      False
      >>> st._record_entry(raw, "z", "skipped_quarantine", "quarantine")
      >>> st._all_closed_raw_terminal_or_gone()
      True
      >>> shutil.rmtree(d)
    """
    if self.verification_complete() and not self.delete_phase_done():
      return not any(
        self._entry_blocks_done(path, entry)
        for path, entry in self._manifest_entries_on_disk()
      )
    with self._lock:
      entries = dict(self._manifest.get("entries", {}))
    for path in self._closed_raw_paths_on_disk():
      if not os.path.isfile(path):
        continue
      entry = entries.get(path)
      if entry is None or self._entry_blocks_done(path, entry):
        return False
    return True

  def _entry_blocks_done(self, path: str, entry: dict[str, Any]) -> bool:
    """
    Return True when an on-disk manifest entry keeps the day out of done.

    DE-25: only ``skipped_quarantine`` is terminal. Retryable skips, verified
    entries still on disk, and ``REPAIR_REQUIRED_STATUSES`` all block, except
    a segment that is *still* the host's active segment (it is not closed raw
    yet, so it never blocked day close).

    Args:
      path (str): Raw path (exists on disk).
      entry (dict[str, Any]): Its manifest entry.

    Returns:
      bool: True when ``phase=done`` must not be written.

    Examples:
      >>> _DayRawRemovalState()._entry_blocks_done(  # doctest: +SKIP
      ...   "/r/1", {"status": "skipped_seal_invalid"}
      ... )
      True
    """
    if self._entry_is_quarantine_terminal_skip(entry):
      return False
    if str(entry.get("status") or "") == "skipped_active_segment":
      return not stats_file_is_active_segment(path)
    return True

  def reopen_done_with_blocking_raw_on_disk(self) -> bool:
    """
    Reopen a ``phase=done`` manifest that still has blocking raw on disk.

    DE-25: older releases wrote ``phase=done`` with ``skipped_seal_invalid``
    (and friends) raw still on disk; the ``phase_done_sealed`` shortcut then
    skipped reclassify and seal forever (01: 31,637, 04: 57,485 entries).
    Reopen to ``verification_complete`` and drop ``verify_stage`` back to
    pre-seal so the next claim reseals and re-runs post-seal parity.

    Returns:
      bool: True when the manifest was reopened.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st.reopen_done_with_blocking_raw_on_disk()
      False
      >>> st._record_entry(raw, "z", "skipped_seal_invalid", "seal_invalid")
      >>> st._manifest["phase"] = PHASE_DONE
      >>> st._manifest["verify_stage"] = VERIFY_STAGE_POST_SEAL
      >>> st.reopen_done_with_blocking_raw_on_disk()
      True
      >>> st.phase(), st.verify_stage(), st._manifest["reverify_cycles"]
      ('verification_complete', 'pre_seal_complete', 1)
      >>> shutil.rmtree(d)
    """
    if self.phase() != PHASE_DONE:
      return False
    blocking = [
      path
      for path, entry in self._manifest_entries_on_disk()
      if self._entry_blocks_done(path, entry)
    ] or self._adopt_unmanifested_raw()
    if not blocking:
      return False
    with self._lock:
      self._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
      if self._manifest.get("verify_stage") == VERIFY_STAGE_POST_SEAL:
        self._manifest["verify_stage"] = VERIFY_STAGE_PRE_SEAL
      self._manifest["completed_at"] = None
      self._manifest["reverify_cycles"] = (
        int(self._manifest.get("reverify_cycles") or 0) + 1
      )
    self._persist_manifest()
    if self.log_fn:
      self.log_fn(
        f"Day raw removal reopen done day={self.day_date.isoformat()} "
        f"blocking_on_disk={len(blocking)} reason=blocking_raw_on_disk",
        flush=True,
      )
    return True

  def reopen_verify_if_tar_grew_since_verify(self) -> bool:
    """
    Reopen verify when the open tar changed after pre-seal verify (late raw).

    DE-26: in ``verification_complete`` / ``deleting`` / ``done`` the closed
    raw census is manifest-only (no find on giant days, H22), so raw that
    arrived and was appended after verify was never classified and the day
    could close around it. An append changes the tar identity (it may not
    grow the size: GNU tar fills the trailing record padding first), so one
    ``stat`` (T0) against the identity recorded at verify detects it; verify
    then reruns once. A day-close rewrite (merge, dedupe) costs at most one
    extra verify per mutation.

    Returns:
      bool: True when the manifest went back to ``verifying``.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> open(st.tar_path, "w").close()
      >>> st._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
      >>> st._manifest["verified_tar_identity"] = archive_identity(st.tar_path)
      >>> st.reopen_verify_if_tar_grew_since_verify()
      False
      >>> with open(st.tar_path, "a") as tar_file:
      ...   _ = tar_file.write("late raw member")
      >>> st.reopen_verify_if_tar_grew_since_verify()
      True
      >>> st.phase(), st.verify_stage()
      ('verifying', 'none')
      >>> shutil.rmtree(d)
    """
    with self._lock:
      recorded = self._manifest.get("verified_tar_identity")
      phase = str(self._manifest.get("phase") or "")
    if not isinstance(recorded, dict) or phase not in (
      PHASE_VERIFICATION_COMPLETE,
      PHASE_DELETING,
      PHASE_DONE,
    ):
      return False
    live = archive_identity(self.tar_path)
    if live is None or live == recorded:
      return False
    with self._lock:
      self._manifest["phase"] = PHASE_VERIFYING
      self._manifest["verify_stage"] = VERIFY_STAGE_NONE
      self._manifest.pop("verified_tar_identity", None)
      # Rebuild the classify list so late raw is included (a stale cursor
      # would "complete" without seeing it). Late raw is progress, not a
      # repair loop, so it does not count toward ``reverify_cycles``.
      self._manifest.pop("pre_seal_classify_index", None)
      self._manifest.pop("pre_seal_classify_paths", None)
    self._persist_manifest()
    if self.log_fn:
      self.log_fn(
        f"Day raw removal reopen verify day={self.day_date.isoformat()} "
        f"reason=tar_changed_since_verify size={live['size']} "
        f"was={recorded.get('size')}",
        flush=True,
      )
    return True

  def reverify_exhausted(self) -> bool:
    """
    Return True when repair reopens repeated without a passing parity (A7).

    Each reopen (DE-25 frozen done, DE-26 late raw) bumps
    ``reverify_cycles``; a passing post-seal parity resets it. Past
    ``sync_noprogress_escalate_after`` the day stops looping silently
    (``settle_spent_reverify_budget``).

    Returns:
      bool: True when the bound is exceeded.

    Examples:
      >>> _DayRawRemovalState().reverify_exhausted()  # doctest: +SKIP
      False
    """
    with self._lock:
      cycles = int(self._manifest.get("reverify_cycles") or 0)
    return cycles > int(cfg.get_sync_noprogress_escalate_after())

  def settle_spent_reverify_budget(self) -> bool:
    """
    Return True when the budget is spent and tar and zst still differ.

    A spent budget is always reset: with parity the repairs worked and the
    claim goes on; without it the claim ends in the dead-letter cooldown and
    the readmitted claim starts with a full budget.

    Returns:
      bool: True when this claim must stop (``reverify_exhausted``).

    Examples:
      >>> _DayRawRemovalState().settle_spent_reverify_budget()  # doctest: +SKIP
      False
    """
    if not self.reverify_exhausted():
      return False
    parity = os.path.isfile(self.tar_path) and bool(
      validate_post_seal_tar_zst_parity(
        self.tar_path,
        log_fn=self.log_fn,
        validation_cache=self._validation_cache,
      )
    )
    with self._lock:
      self._manifest["reverify_cycles"] = 0
    self._persist_manifest()
    return not parity

  def note_sealed_archive_changed(self) -> None:
    """
    Drop ``verify_stage`` to pre-seal after the sealed archive was rewritten.

    A post-seal parity result belongs to one sealed file; a reseal makes it
    stale, so post-seal verify must run again before any delete or tar drop.

    Returns:
      None

    Examples:
      >>> _DayRawRemovalState().note_sealed_archive_changed()  # doctest: +SKIP
    """
    with self._lock:
      if self._manifest.get("verify_stage") != VERIFY_STAGE_POST_SEAL:
        return
      self._manifest["verify_stage"] = VERIFY_STAGE_PRE_SEAL
    self._persist_manifest()

  def _unmanifested_closed_raw_paths(self) -> list[str]:
    """
    Internal helper to handle unmanifested closed raw paths.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> _DayRawRemovalState()._unmanifested_closed_raw_paths()  # doctest: +SKIP
    """
    with self._lock:
      entries = dict(self._manifest.get("entries", {}))
    if self.delete_phase_done() or self.verification_complete():
      return []
    unmanifested: list[str] = []
    for path in self._closed_raw_paths_on_disk():
      if not os.path.isfile(path):
        continue
      if path not in entries:
        unmanifested.append(path)
    return unmanifested

  def _adopt_unmanifested_raw(self) -> list[str]:
    """
    Record sealed-only day raw the manifest never listed.

    A ``done`` / ``verification_complete`` manifest is read entry-only, so
    raw it never listed stayed on disk while the day claimed ``complete``
    (hpcperfstats01 2026-11-26: 09-15 listed 416 of 17,132 raw files). On a
    sealed-only day (no open ``.tar``), every unlisted day raw file is
    recorded as ``skipped_not_in_archive``: reason
    ``unmanifested_sealed_raw`` when it is a same-size member of the sealed
    member map (T0; the sealed-only reclassify and the DL-3 delete gate
    remove it), else ``unmanifested_unarchived_raw`` (late raw: handed to
    ingest/append, whose append restores the sealed day; day close then
    reseals and deletes it). An invalid map adopts nothing, since the kind
    cannot be told, and queues its rebuild for a later pass.

    The day is listed by name (``jd.closed_raw_paths_for_day``), never by
    the shared batched raw walk, and at most once per ``(zst, manifest)``
    identity pair: the job-entry check, the coordinator reopen and the
    later stages reuse that listing (hpcperfstats01 2026-11-26: eight
    clean zst-only days held every day_close slot ~30 h at
    ``stage=complete_check`` behind that walk).

    Returns:
      list[str]: Paths recorded by this call (empty when none).

    Raises:
      OSError: When the day listing cannot read the archive.

    Examples:
      >>> _DayRawRemovalState()._adopt_unmanifested_raw()
      ... # doctest: +SKIP
      ['/archive/c001.cluster/1757912400']
    """
    zst_path, _gz_path = compressed_sibling_paths(self.tar_path)
    if os.path.isfile(self.tar_path) or not os.path.isfile(zst_path):
      return []
    with self._lock:
      listed = set(self._manifest.get("entries", {}))
    key = (archive_identity(zst_path), archive_identity(self._manifest_path))
    with _UNMANIFESTED_RAW_SCANS_LOCK:
      memo = _UNMANIFESTED_RAW_SCANS.get(self.tar_path)
    if memo is None or memo[0] != key:
      unlisted = [
        path
        for path in jd.closed_raw_paths_for_day(
          self.archive_data_dir, self.day_date
        )
        if path not in listed
      ]
      memo = (key, unlisted)
      with _UNMANIFESTED_RAW_SCANS_LOCK:
        _UNMANIFESTED_RAW_SCANS[self.tar_path] = memo
    found = [
      path for path in memo[1] if path not in listed and os.path.isfile(path)
    ]
    members = sealed_members_lookup(zst_path) if found else None
    adopted = [] if members is None else found
    sealed_n = 0
    for path in adopted:
      in_sealed = raw_path_in_sealed_members(path, members, zst_path)
      sealed_n += in_sealed
      self._record_entry(
        path,
        zst_path,
        "skipped_not_in_archive",
        "unmanifested_sealed_raw"
        if in_sealed
        else "unmanifested_unarchived_raw",
      )
    counts = (sealed_n, len(adopted) - sealed_n)
    day_key = self.day_date.isoformat()
    logged = _UNMANIFESTED_RAW_LOGGED.get(day_key)
    if found and self.log_fn and logged != counts:
      _UNMANIFESTED_RAW_LOGGED[day_key] = counts
      self.log_fn(
        f"Day raw removal unmanifested raw day={day_key} "
        f"adopted_sealed={counts[0]} adopted_unarchived={counts[1]} "
        f"sealed_map={'ok' if members is not None else 'unavailable'}",
        flush=True,
      )
    return adopted

  def _manifest_entries_on_disk(self) -> list[tuple[str, dict[str, Any]]]:
    """
    Internal helper to handle manifest entries on disk.

    Returns:
      List[Tuple[str, Dict[str, Any]]]: List[Tuple[str, Dict[str, Any]]]
      produced by this call.

    Examples:
      >>> _DayRawRemovalState()._manifest_entries_on_disk()  # doctest: +SKIP
    """
    with self._lock:
      entries = dict(self._manifest.get("entries", {}))
    on_disk: list[tuple[str, dict[str, Any]]] = []
    for path, entry in entries.items():
      if os.path.isfile(path) and isinstance(entry, dict):
        on_disk.append((path, entry))
    return on_disk

  def _entry_is_verified_ghost_on_disk(self, entry: dict[str, Any]) -> bool:
    """
    Internal helper to handle entry is verified ghost on disk.

    Args:
      entry (Dict[str, Any]): Mapping for entry.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._entry_is_verified_ghost_on_disk(
      ...   {"status": "verified", "deleted": True}
      ... )
      True
      >>> st._entry_is_verified_ghost_on_disk(
      ...   {"status": "verified", "deleted": False}
      ... )
      False
      >>> shutil.rmtree(d)
    """
    if not isinstance(entry, dict):
      return False
    return (
      entry.get("deleted") is True
      and str(entry.get("status") or "") == "verified"
    )

  def _manifest_verified_pending_count(self) -> int:
    """
    Manifest-only count of verified entries not yet marked deleted.

    Returns:
      int: int produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._manifest_verified_pending_count()
      0
      >>> st._record_entry("/r/c001/1767355200", "z", "verified", "verified")
      >>> st._record_entry("/r/c001/1767358800", "z", "verified", "verified")
      >>> st._manifest["entries"]["/r/c001/1767358800"]["deleted"] = True
      >>> st._manifest_verified_pending_count()
      1
      >>> shutil.rmtree(d)
    """
    with self._lock:
      entries = self._manifest.get("entries", {})
    count = 0
    for entry in (entries or {}).values():
      if not isinstance(entry, dict):
        continue
      if str(entry.get("status") or "") != "verified":
        continue
      if entry.get("deleted"):
        continue
      count += 1
    return count

  def _manifest_has_ghost_markers(self) -> bool:
    """
    True when manifest marks verified paths deleted (ghost retry candidates).

    Returns:
      bool: True or False for this check.

    Examples:
      >>> _DayRawRemovalState()._manifest_has_ghost_markers()  # doctest: +SKIP
    """
    with self._lock:
      entries = self._manifest.get("entries", {})
    for entry in (entries or {}).values():
      if self._entry_is_verified_ghost_on_disk(entry):
        return True
    return False

  def _verified_pending_paths_on_disk(self) -> list[str]:
    """
    On-disk paths whose manifest entry is verified and not yet deleted.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> gone = os.path.join(d, "c001.cluster", "1767358800")
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._record_entry(raw, "z", "verified", "verified")
      >>> st._record_entry(gone, "z", "verified", "verified")
      >>> st._verified_pending_paths_on_disk() == [raw]
      True
      >>> shutil.rmtree(d)
    """
    with self._lock:
      entries = dict(self._manifest.get("entries", {}))
    pending: list[str] = []
    for path, entry in entries.items():
      if not isinstance(entry, dict):
        continue
      if str(entry.get("status") or "") != "verified":
        continue
      if entry.get("deleted"):
        continue
      if os.path.isfile(path):
        pending.append(path)
    return pending

  def _ghost_deleted_paths_on_disk(self) -> list[str]:
    """
    Internal helper to handle ghost deleted paths on disk.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> _DayRawRemovalState()._ghost_deleted_paths_on_disk()  # doctest: +SKIP
    """
    if not self._manifest_has_ghost_markers():
      return []
    return [
      path
      for path, entry in self._manifest_entries_on_disk()
      if self._entry_is_verified_ghost_on_disk(entry)
    ]

  def needs_ghost_delete_retry(self) -> bool:
    """
    Needs ghost delete retry.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> _DayRawRemovalState().needs_ghost_delete_retry()  # doctest: +SKIP
    """
    if self.phase() not in (
      PHASE_DONE,
      PHASE_VERIFICATION_COMPLETE,
      PHASE_DELETING,
    ):
      return False
    if not self._manifest_has_ghost_markers():
      return False
    return bool(self._ghost_deleted_paths_on_disk())

  def needs_reopen_for_verified_pending(self) -> bool:
    """
    True when ``phase=done`` but verified manifest entries remain undeleted.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._record_entry("/r/c001/1767355200", "z", "verified", "verified")
      >>> st.needs_reopen_for_verified_pending()
      False
      >>> st._manifest["phase"] = PHASE_DONE
      >>> st.needs_reopen_for_verified_pending()
      True
      >>> shutil.rmtree(d)
    """
    if self.phase() != PHASE_DONE:
      return False
    return self._manifest_verified_pending_count() > 0

  def _blocking_manifest_paths_on_disk(self) -> list[str]:
    """
    Internal helper to handle blocking manifest paths on disk.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> held = os.path.join(d, "c001.cluster", "1767358800")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> open(held, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._record_entry(raw, "z", "skipped_not_in_archive", "not_in_archive")
      >>> st._record_entry(held, "z", "skipped_quarantine", "quarantine")
      >>> st._blocking_manifest_paths_on_disk() == [raw]
      True
      >>> shutil.rmtree(d)
    """
    return [
      path
      for path, entry in self._manifest_entries_on_disk()
      if not self._entry_is_verified_ghost_on_disk(entry)
      and not self._entry_is_quarantine_terminal_skip(entry)
      and stats_path_aligned_to_daily_tar(
        path,
        self.tar_path,
        tgz_archive_dir=self.tgz_archive_dir,
      )
    ]

  def _only_quarantine_terminal_on_disk(self) -> bool:
    """
    Internal helper to handle only quarantine terminal on disk.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._only_quarantine_terminal_on_disk()
      False
      >>> st._record_entry(raw, "z", "skipped_quarantine", "quarantine")
      >>> st._only_quarantine_terminal_on_disk()
      True
      >>> shutil.rmtree(d)
    """
    on_disk = self._manifest_entries_on_disk()
    if not on_disk:
      return False
    for _path, entry in on_disk:
      if not self._entry_is_quarantine_terminal_skip(entry):
        return False
    return True

  def _finalize_quarantine_terminal_done(self) -> None:
    """
    Internal helper to handle finalize quarantine terminal done.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=print,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._finalize_quarantine_terminal_done()
      Day raw removal quarantine-terminal done day=2026-01-02 on_disk=0
      >>> st.phase(), os.path.isfile(st._manifest_path)
      ('done', True)
      >>> shutil.rmtree(d)
    """
    if self.delete_phase_done():
      return
    with self._lock:
      if self._manifest.get("phase") == PHASE_DONE:
        return
      self._manifest["phase"] = PHASE_DONE
      self._manifest["completed_at"] = time.time()
    self._persist_manifest()
    if self.log_fn:
      self.log_fn(
        f"Day raw removal quarantine-terminal done day={self.day_date.isoformat()} on_disk={len(self._manifest_entries_on_disk())}",
        flush=True,
      )

  def _prepare_ghost_delete_retry(self) -> bool:
    """
    Internal helper to prepare the ghost delete retry.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> _DayRawRemovalState()._prepare_ghost_delete_retry()  # doctest: +SKIP
    """
    ghosts = self._ghost_deleted_paths_on_disk()
    if not ghosts:
      return False
    with self._lock:
      for path in ghosts:
        entry = self._manifest.get("entries", {}).get(path)
        if isinstance(entry, dict):
          entry.pop("deleted", None)
          entry.pop("delete_failed", None)
          entry.pop("delete_reason", None)
      self._manifest["phase"] = PHASE_DELETING
    self._persist_manifest()
    if self.log_fn:
      self.log_fn(
        f"Day raw removal ghost delete retry day={self.day_date.isoformat()} paths={len(ghosts)}",
        flush=True,
      )
    return True

  def _manifest_retryable_paths_on_disk(self) -> list[str]:
    """
    Internal helper to handle manifest retryable paths on disk.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._record_entry(
      ...   raw, "z", "skipped_not_head_tail_ingested", "not_head_tail_ingested"
      ... )
      >>> st._manifest_retryable_paths_on_disk() == [raw]
      True
      >>> shutil.rmtree(d)
    """
    return [
      path
      for path, entry in self._manifest_entries_on_disk()
      if self._entry_is_retryable_skip(entry)
    ]

  def _reclassify_retryable_skips_on_disk(self) -> int:
    """
    Upgrade retryable skip entries when tar membership and DB gate now pass.

    Branch C: must run under ``phase=deleting`` (and verification_complete), not
    only after ``phase=done``. F15 refuses PHASE_DONE while retryables remain,
      so
    a done-only gate left sticky handoff forever.

    Returns:
      int: int produced by this call.

    Examples:
      A day still in ``verifying`` reclassifies nothing; with neither an open
      tar nor a sealed archive to classify against, no entry is upgraded:

      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._record_entry(
      ...   raw, "z", "skipped_not_head_tail_ingested", "not_head_tail_ingested"
      ... )
      >>> st._reclassify_retryable_skips_on_disk()
      0
      >>> st._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
      >>> st._reclassify_retryable_skips_on_disk()
      0
      >>> st._manifest["entries"][raw]["status"]
      'skipped_not_head_tail_ingested'
      >>> shutil.rmtree(d)
    """
    if self.phase() not in (
      PHASE_DONE,
      PHASE_DELETING,
      PHASE_VERIFICATION_COMPLETE,
    ):
      return 0
    # DE-13: reclassify every blocking non-verified entry; a pending (for
    # example ``delete_failed``) verified entry no longer suppresses it.
    with self._lock:
      entries_now = dict(self._manifest.get("entries", {}))
    retryable_paths = [
      path
      for path in self._blocking_manifest_paths_on_disk()
      if str((entries_now.get(path) or {}).get("status") or "") != "verified"
    ]
    if not retryable_paths:
      return 0
    zst_path, _gz_path = compressed_sibling_paths(self.tar_path)
    # Sealed day with no open tar: classify against the .tar.zst member map
    # (INV-COPY) instead of restoring the whole tar (02 2026-10-30: 09-04 and
    # 09-06, 300-600 GB each, restored by day close just to reclassify).
    sealed_only = os.path.isfile(zst_path) and not (
      os.path.isfile(self.tar_path) and os.path.getsize(self.tar_path) > 0
    )
    if not sealed_only and not ensure_daily_tar_restored_for_append(
      self.tar_path,
      cfg.get_archive_zstd_threads(),
      space_gate="finish",
    ):
      if self.log_fn:
        self.log_fn(
          f"Day raw removal reclassify deferred (tar restore failed) day={self.day_date.isoformat()}",
          flush=True,
        )
      return 0
    gate_fn = (
      self.ingest_ready_fn if cfg.get_sync_archive_require_db_ingest() else None
    )
    ok, members = (
      (False, None)
      if sealed_only
      else validate_open_tar_for_raw_removal(
        self.tar_path,
        log_fn=self.log_fn,
        validation_cache=self._validation_cache,
      )
    )
    if ok and members is not None:
      classify_iter = classify_removable_raw_paths_for_open_tar(
        self.tar_path,
        retryable_paths,
        ingest_ready_fn=gate_fn,
        log_fn=self.log_fn,
        validation_cache=self._validation_cache,
        open_tar_members=members,
      )
    else:
      with self._lock:
        entries = dict(self._manifest.get("entries", {}))
      seal_invalid_paths = [
        path
        for path in retryable_paths
        if sealed_only
        or str(entries.get(path, {}).get("status") or "")
        == "skipped_seal_invalid"
      ]
      if not seal_invalid_paths or not zst_path or not os.path.isfile(zst_path):
        return 0
      classify_iter = classify_removable_raw_paths_for_daily_gz(
        zst_path,
        seal_invalid_paths,
        ingest_ready_fn=gate_fn,
        allow_auto_seal=False,
        log_fn=self.log_fn,
        validation_cache=self._validation_cache,
      )
    upgraded = 0
    still_skipped = 0
    for path, status, reason in classify_iter:
      if status == "verified":
        with self._lock:
          prior = self._manifest.get("entries", {}).get(path)
          if isinstance(prior, dict) and prior.get("status") == "verified":
            continue
        self._record_entry(path, zst_path, status, reason)
        upgraded += 1
      else:
        still_skipped += 1
        # DE-13: replace a stale repair-required status with the current
        # classification so a now-retryable path is handed off, not frozen.
        with self._lock:
          prior = self._manifest.get("entries", {}).get(path)
          prior_status = str((prior or {}).get("status") or "")
        if prior_status in REPAIR_REQUIRED_STATUSES and status != prior_status:
          self._record_entry(path, zst_path, status, reason)
          upgraded += 1
    if upgraded:
      self._persist_manifest()
      if self.log_fn:
        self.log_fn(
          f"Day raw removal reclassify retryable skips day={self.day_date.isoformat()} upgraded={upgraded} still_skipped={still_skipped}",
          flush=True,
        )
    return upgraded

  def _manifest_only_waiting_on_ingest(self) -> bool:
    """
    True when every on-disk entry is retryable or quarantine, with >=1 retryable.

    Quarantine is transparent: mixed ``skipped_not_in_archive`` +
    ``skipped_quarantine`` (06-07) must hand off like retryable-only, not stay
    stuck at ``verification_complete``.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> held = os.path.join(d, "c001.cluster", "1767358800")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> open(held, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._record_entry(held, "z", "skipped_quarantine", "quarantine")
      >>> st._manifest_only_waiting_on_ingest()
      False
      >>> st._record_entry(
      ...   raw, "z", "skipped_not_head_tail_ingested", "not_head_tail_ingested"
      ... )
      >>> st._manifest_only_waiting_on_ingest()
      True
      >>> shutil.rmtree(d)
    """
    on_disk = self._manifest_entries_on_disk()
    if not on_disk:
      return False
    has_retryable = False
    for _path, entry in on_disk:
      if self._entry_is_retryable_skip(entry):
        has_retryable = True
        continue
      if self._entry_is_quarantine_terminal_skip(entry):
        continue
      return False
    return has_retryable

  def _only_waiting_on_ingest_blocks_completion(self) -> bool:
    """
    Internal helper to handle only waiting on ingest blocks completion.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._only_waiting_on_ingest_blocks_completion()
      False
      >>> st._record_entry(
      ...   raw, "z", "skipped_not_head_tail_ingested", "not_head_tail_ingested"
      ... )
      >>> st._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
      >>> st._only_waiting_on_ingest_blocks_completion()
      True
      >>> shutil.rmtree(d)
    """
    if self.delete_phase_done():
      return self._manifest_only_waiting_on_ingest()
    if self.verification_complete():
      return self._manifest_only_waiting_on_ingest()
    if self._unmanifested_closed_raw_paths():
      return False
    with self._lock:
      entries = dict(self._manifest.get("entries", {}))
    has_retryable = False
    for path in self._closed_raw_paths_on_disk():
      if not os.path.isfile(path):
        continue
      entry = entries.get(path)
      if entry is None:
        return False
      if self._entry_is_retryable_skip(entry):
        has_retryable = True
        continue
      if self._entry_is_quarantine_terminal_skip(entry):
        continue
      return False
    return has_retryable

  def handoff_paths_for_ingest(self) -> list[str]:
    """
    Closed raw on disk whose manifest entry is missing or retryable.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> _DayRawRemovalState().handoff_paths_for_ingest()  # doctest: +SKIP
    """
    if self.delete_phase_done():
      return self._manifest_retryable_paths_on_disk()
    # Pre-ingest: no day-scoped census - known manifest retryables only.
    if not self.get_allow_day_scoped_closed_raw():
      return self._manifest_retryable_paths_on_disk()
    if self.verification_complete():
      return self._manifest_retryable_paths_on_disk()
    with self._lock:
      entries = dict(self._manifest.get("entries", {}))
    paths: list[str] = []
    for path in self._closed_raw_paths_on_disk():
      if not os.path.isfile(path):
        continue
      entry = entries.get(path)
      if entry is None or self._entry_is_retryable_skip(entry):
        paths.append(path)
    return paths

  def should_handoff_day_close_to_ingest(self) -> bool:
    """
    Return True if handoff day close to ingest.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._record_entry(
      ...   raw, "z", "skipped_not_head_tail_ingested", "not_head_tail_ingested"
      ... )
      >>> st.should_handoff_day_close_to_ingest()
      False
      >>> st._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
      >>> st.should_handoff_day_close_to_ingest()
      True
      >>> shutil.rmtree(d)
    """
    if not self.verification_complete():
      return False
    if not self._only_waiting_on_ingest_blocks_completion():
      return False
    return bool(self.handoff_paths_for_ingest())

  def complete_handoff_to_ingest(self) -> list[str]:
    """
    Mark waiting-on-ingest done when needed; return paths for ingest requeue.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> _DayRawRemovalState().complete_handoff_to_ingest()  # doctest: +SKIP
    """
    paths = self.handoff_paths_for_ingest()
    if not paths:
      return []
    if not self.delete_phase_done():
      self._mark_done_waiting_on_ingest()
    return list(paths)

  def _mark_done_waiting_on_ingest(self) -> None:
    """
    Internal helper to handle mark done waiting on ingest.

    Returns:
      None

    Examples:
      >>> _DayRawRemovalState()._mark_done_waiting_on_ingest()  # doctest: +SKIP
    """
    handoff_paths = self.handoff_paths_for_ingest()
    if not handoff_paths:
      return
    retryable_count = 0
    with self._lock:
      entries = dict(self._manifest.get("entries", {}))
    for path in self._closed_raw_paths_on_disk():
      if not os.path.isfile(path):
        continue
      entry = entries.get(path)
      if isinstance(entry, dict) and self._entry_blocks_done(path, entry):
        retryable_count += 1
    # F15 / DE-25: no PHASE_DONE while blocking closed raw remains on disk.
    if retryable_count > 0:
      if self.log_fn:
        self.log_fn(
          f"Day raw removal waiting_on_ingest (raw remains) day={self.day_date.isoformat()} retryable={retryable_count} phase={self.phase()}",
          flush=True,
        )
      return
    with self._lock:
      self._manifest["phase"] = PHASE_DONE
      self._manifest["completed_at"] = time.time()
    self._persist_manifest()
    if self.log_fn:
      self.log_fn(
        f"Day raw removal deferring to done (waiting_on_ingest) day={self.day_date.isoformat()} retryable={retryable_count}",
        flush=True,
      )

  def paths_pending_delete(self) -> set[str]:
    """
    Paths pending delete.

    Returns:
      Set[str]: Set[str] produced by this call.

    Examples:
      >>> _DayRawRemovalState().paths_pending_delete()  # doctest: +SKIP
    """
    with self._lock:
      pending = set()
      for entry in self._manifest.get("entries", {}).values():
        if not isinstance(entry, dict):
          continue
        if entry.get("status") != "verified":
          continue
        if entry.get("deleted"):
          continue
        path = entry.get("path")
        if path:
          pending.add(path)
      return pending

  def reopen_delete_phase_if_verified_on_disk(self) -> bool:
    """
    Reopen delete when ``phase=done`` but verified entries remain undeleted.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._manifest["phase"] = PHASE_DONE
      >>> st.reopen_delete_phase_if_verified_on_disk()
      False
      >>> st._record_entry("/r/c001/1767355200", "z", "verified", "verified")
      >>> st.reopen_delete_phase_if_verified_on_disk()
      True
      >>> st.phase()
      'deleting'
      >>> shutil.rmtree(d)
    """
    if self.phase() != PHASE_DONE:
      return False
    pending_manifest_n = self._manifest_verified_pending_count()
    if pending_manifest_n == 0:
      return False
    pending_on_disk = self._verified_pending_paths_on_disk()
    with self._lock:
      self._manifest["phase"] = PHASE_DELETING
    self._persist_manifest()
    if self.log_fn:
      self.log_fn(
        f"Day raw removal pending delete reopen day={self.day_date.isoformat()} manifest_pending={pending_manifest_n} on_disk={len(pending_on_disk)}",
        flush=True,
      )
    return True

  def begin_deleting(self) -> None:
    """
    Begin deleting.

    Returns:
      None

    Examples:
      >>> _DayRawRemovalState().begin_deleting()  # doctest: +SKIP
    """
    pending_delete = self.paths_pending_delete()
    blocking = self._blocking_manifest_paths_on_disk()
    with self._lock:
      phase = self._manifest.get("phase")
      if phase == PHASE_VERIFICATION_COMPLETE or (
        phase == PHASE_DONE and (pending_delete or blocking)
      ):
        self._manifest["phase"] = PHASE_DELETING
      else:
        return
    self._persist_manifest()

  def _record_entry(
    self,
    path: str,
    daily_gz: str,
    status: str,
    reason: str,
  ) -> None:
    """
    Internal helper to handle record entry.

    Args:
      path (str): String for path.
      daily_gz (str): String for daily gz.
      status (str): String for status.
      reason (str): String for reason.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> raw = "/r/c001/1767355200"
      >>> st._record_entry(raw, "z", "skipped_not_in_archive", "not_in_archive")
      >>> st._record_entry(raw, "z", "verified", "verified")
      >>> st._manifest["entries"][raw]["status"]
      'verified'
      >>> st._manifest["verified_count"], st._manifest["skipped_count"]
      (1, 0)
      >>> shutil.rmtree(d)
    """
    stage_heartbeat(self.day_date.isoformat())
    fp = _path_fingerprint(path)
    entry = {
      "path": path,
      "daily_gz": daily_gz,
      "status": status,
      "reason": reason,
      "deleted": False,
    }
    if fp is not None:
      entry.update(fp)
    with self._lock:
      entries = self._manifest.setdefault("entries", {})
      prior = entries.get(path)
      if isinstance(prior, dict):
        if prior.get("status") == "verified":
          return
        if prior.get("status") == status:
          return
        prior_status = str(prior.get("status") or "")
        if prior_status != "verified" and status == "verified":
          self._manifest["skipped_count"] = max(
            0,
            int(self._manifest.get("skipped_count", 0)) - 1,
          )
          self._manifest["verified_count"] = (
            int(self._manifest.get("verified_count", 0)) + 1
          )
      else:
        if status == "verified":
          self._manifest["verified_count"] = (
            int(self._manifest.get("verified_count", 0)) + 1
          )
        else:
          self._manifest["skipped_count"] = (
            int(self._manifest.get("skipped_count", 0)) + 1
          )
      entries[path] = entry

  def _verify_body(self) -> None:
    """
    Internal helper to handle verify body.

    Returns:
      None

    Examples:
      >>> _DayRawRemovalState()._verify_body()  # doctest: +SKIP
    """
    close_old_connections()
    with self._lock:
      phase = str(self._manifest.get("phase") or "")
      if phase in (
        PHASE_DONE,
        PHASE_VERIFICATION_COMPLETE,
        PHASE_DELETING,
      ):
        return
      self._manifest["phase"] = PHASE_VERIFYING
      if not self._manifest.get("started_at"):
        self._manifest["started_at"] = time.time()
    zst_path, _gz_path = compressed_sibling_paths(self.tar_path)
    remaining = self._build_remaining_raw_for_daily_tar()
    raw_paths: list[str] = []
    for paths in (remaining or {}).values():
      raw_paths.extend(paths or [])
    skip_paths = set(self.get_quarantine_skip_paths() or ())
    filtered = []
    for path in raw_paths:
      if stats_file_is_active_segment(path):
        self._record_entry(
          path, zst_path, "skipped_active_segment", "active_segment"
        )
        continue
      if path in skip_paths:
        self._record_entry(path, zst_path, "skipped_quarantine", "quarantine")
        continue
      filtered.append(path)
    gate_fn = (
      self.ingest_ready_fn if cfg.get_sync_archive_require_db_ingest() else None
    )
    if filtered:
      for (
        path,
        status,
        reason,
      ) in classify_removable_raw_paths_for_daily_gz(
        zst_path,
        filtered,
        ingest_ready_fn=gate_fn,
        allow_auto_seal=False,
        log_fn=self.log_fn,
        validation_cache=self._validation_cache,
        sealed_members=self._verify_sealed_members,
      ):
        self._record_entry(path, zst_path, status, reason)
    with self._lock:
      # Another claim of the shared day state may have moved on (DE-40).
      if self._manifest.get("phase") == PHASE_VERIFYING:
        self._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
    self._persist_manifest()
    _log_day_raw_verify_complete(
      self.log_fn,
      label="",
      day_iso=self.day_date.isoformat(),
      verified=int(self._manifest.get("verified_count", 0)),
      skipped=int(self._manifest.get("skipped_count", 0)),
    )

  def update_reconcile_progress(
    self,
    *,
    worker_stage: str = "",
    members_done: int | None = None,
    members_total: int | None = None,
    last_progress_ts: float | None = None,
  ) -> None:
    """
    Persist day-close reconcile progress fields on the raw-removal manifest.

    Args:
      worker_stage (str): Stage label (for example ``reconcile_merge``).
      members_done (int | None): Members copied so far.
      members_total (int | None): Union member count.
      last_progress_ts (float | None): Monotonic or wall progress timestamp.

    Returns:
      None

    Examples:
      >>> _DayRawRemovalState().update_reconcile_progress(
      ...   worker_stage="reconcile_merge"
      ... )  # doctest: +SKIP
    """
    with self._lock:
      if worker_stage:
        self._manifest["worker_stage"] = str(worker_stage)
      if members_done is not None:
        self._manifest["members_done"] = int(members_done)
      if members_total is not None:
        self._manifest["members_total"] = int(members_total)
      if last_progress_ts is not None:
        self._manifest["last_progress_ts"] = float(last_progress_ts)

    self._persist_manifest()

  def _pre_seal_seed_remaining_by_gz(self) -> dict[str, list[str]]:
    """
    Day-scoped closed_raw for pre-seal classify seeding only.

    Avoids ``build_remaining_raw_for_daily_tar`` (maintenance snapshot / full
    remaining census) on first pre_seal claim; result is persisted in
    ``pre_seal_classify_paths`` for resume.

    Returns:
      Dict[str, List[str]]: Compressed gz key to aligned closed raw paths.

    Examples:
      >>> _DayRawRemovalState()._pre_seal_seed_remaining_by_gz()  # doctest: +SKIP
    """
    if not self.get_allow_day_scoped_closed_raw():
      return {}
    return build_day_scoped_closed_raw_by_gz(
      self.archive_data_dir,
      self.host_name_ext,
      self.tgz_archive_dir,
      self.tar_path,
      log_fn=self.log_fn,
      maintenance_snapshot=None,
    )

  def _stats_path_candidates_for_tar_member(
    self,
    member_name: str,
  ) -> list[str]:
    """
    Resolve a tar member key to on-disk stats path candidates.

    Args:
      member_name (str): Member key ``<node>/<epoch>``
        (``get_tar_member_name``), resolved under ``archive_data_dir``.

    Returns:
      List[str]: Existing file paths to try, longest-first.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> st._stats_path_candidates_for_tar_member(
      ...   "c001.cluster/1767355200"
      ... ) == [raw]
      True
      >>> st._stats_path_candidates_for_tar_member("")
      []
      >>> shutil.rmtree(d)
    """
    name = str(member_name or "").strip()
    if not name:
      return []
    candidates = [os.path.join(self.archive_data_dir or "/", name)]
    if name.startswith("/"):
      candidates.append(name)
    else:
      candidates.append(os.path.join("/", name))
      candidates.append(name)
    out: list[str] = []
    seen: set[str] = set()
    for path in candidates:
      if path in seen:
        continue
      seen.add(path)
      if os.path.isfile(path):
        out.append(path)
    return out

  def _pre_seal_raw_paths_for_classify(
    self,
    members: dict[str, int],
  ) -> list[str]:
    """
    Classify seed paths without day-wide ``collect_stats_files_in_range``.

    Prefer manifest entries and tar-member path resolution; day-scoped
    collect only when no manifest or member paths resolve.

    Args:
      members (Dict[str, int]): Open daily tar member map (name -> size).

    Returns:
      List[str]: Raw stats paths to classify this pre_seal pass.

    Examples:
      >>> _DayRawRemovalState()._pre_seal_raw_paths_for_classify(
      ...   {}
      ... )  # doctest: +SKIP
    """
    seen: set[str] = set()
    out: list[str] = []

    for path, entry in self._manifest_entries_on_disk():
      if self._entry_is_verified_ghost_on_disk(entry):
        continue
      if self._entry_is_quarantine_terminal_skip(entry):
        continue
      if path and path not in seen:
        seen.add(path)
        out.append(path)
    for path in self._blocking_manifest_paths_on_disk():
      if path and path not in seen:
        seen.add(path)
        out.append(path)
    if members:
      for member_name in members:
        for path in self._stats_path_candidates_for_tar_member(member_name):
          if (
            stats_path_aligned_to_daily_tar(
              path,
              self.tar_path,
              tgz_archive_dir=self.tgz_archive_dir,
            )
            and path
            and path not in seen
          ):
            seen.add(path)
            out.append(path)
    if out:
      return out
    for paths in (self._pre_seal_seed_remaining_by_gz() or {}).values():
      for path in paths or []:
        if path and path not in seen:
          seen.add(path)
          out.append(path)
    return out

  def _pre_seal_verify_body(
    self,
    *,
    max_classify_batches: int | None = None,
  ) -> bool:
    """
    Run pre-seal verify; optionally stop after ``max_classify_batches``.

    When ``max_classify_batches`` is set (day-close claim), classify at most
    that many path batches and return False so the worker can yield/requeue
    with cursor resume. ``None`` runs all batches to completion.

    Args:
      max_classify_batches (int | None): Max classify batches this call.

    Returns:
      bool: True when pre-seal verify is complete.

    Examples:
      >>> _DayRawRemovalState()._pre_seal_verify_body()  # doctest: +SKIP
    """
    close_old_connections()
    if self.pre_seal_verification_complete():
      return True
    with self._lock:
      self._manifest["phase"] = PHASE_VERIFYING
      if not self._manifest.get("started_at"):
        self._manifest["started_at"] = time.time()
    paths_per_tick = max(1, int(cfg.get_sync_day_close_raw_paths_per_batch()))
    verify_started = time.time()
    if self.log_fn:
      self.log_fn(
        f"janitor: day_close pre_seal_verify tar_restore begin day={self.day_date.isoformat()}",
        flush=True,
      )
    if not ensure_daily_tar_restored_for_append(
      self.tar_path,
      cfg.get_archive_zstd_threads(),
      wait_for_other_owner=False,
      space_gate="finish",
    ):
      if self.log_fn:
        self.log_fn(
          "Day raw removal pre-seal verify deferred (tar restore failed) "
          f"day={self.day_date.isoformat()}",
          flush=True,
        )
      return False
    if self.log_fn:
      self.log_fn(
        f"janitor: day_close pre_seal_verify tar_restore done day={self.day_date.isoformat()}",
        flush=True,
      )
    ok, members = validate_open_tar_for_raw_removal(
      self.tar_path,
      log_fn=self.log_fn,
      validation_cache=self._validation_cache,
    )
    if not ok or members is None:
      return False
    if self.log_fn:
      self.log_fn(
        f"janitor: day_close pre_seal_verify open_tar_members n={len(members)} day={self.day_date.isoformat()}",
        flush=True,
      )
    zst_path, _gz_path = compressed_sibling_paths(self.tar_path)
    with self._lock:
      cursor = int(self._manifest.get("pre_seal_classify_index", 0))
      cached_filtered = self._manifest.get("pre_seal_classify_paths")
    if isinstance(cached_filtered, list) and cached_filtered:
      filtered = [str(p) for p in cached_filtered]
    else:
      raw_paths = self._pre_seal_raw_paths_for_classify(members)
      skip_paths = set(self.get_quarantine_skip_paths() or ())
      filtered: list[str] = []
      for path in raw_paths:
        if stats_file_is_active_segment(path):
          self._record_entry(
            path,
            zst_path,
            "skipped_active_segment",
            "active_segment",
          )
          continue
        if path in skip_paths:
          self._record_entry(path, zst_path, "skipped_quarantine", "quarantine")
          continue
        filtered.append(path)
      with self._lock:
        self._manifest["pre_seal_classify_paths"] = list(filtered)
      self._persist_manifest()
    if cursor > len(filtered):
      cursor = 0
    gate_fn = (
      self.ingest_ready_fn if cfg.get_sync_archive_require_db_ingest() else None
    )
    batches_run = 0
    while cursor < len(filtered) and not shutdown_requested[0]:
      if max_classify_batches is not None and batches_run >= int(
        max_classify_batches
      ):
        break
      batch_end = min(cursor + paths_per_tick, len(filtered))
      batch = filtered[cursor:batch_end]
      classify_paths = batch
      if batch and gate_fn is not None:
        snapshot = (
          self.get_maintenance_snapshot()
          if callable(self.get_maintenance_snapshot)
          else None
        )
        gate_identities = (
          getattr(snapshot, "gate_identities_by_path", None)
          if snapshot is not None
          else None
        )
        if gate_identities:
          gate_ready, gate_skipped = filter_paths_head_ingested(
            batch,
            log_fn=self.log_fn,
            gate_identities_by_path=gate_identities,
          )
          for path in gate_skipped:
            self._record_entry(
              path,
              zst_path,
              "skipped_not_head_tail_ingested",
              "not_head_tail_ingested",
            )
          classify_paths = gate_ready
        else:
          gate_ready = []
          gate_skipped = []
          worker_cap = max(1, int(cfg.get_sync_ingest_pool_processes()))

          def _gate_one(path: str) -> Any:
            """
            Internal helper to handle gate one.

            Args:
              path (str): String for path.

            Returns:
              Any: Value produced by this call (type depends on inputs).

            Examples:
              >>> _DayRawRemovalState()._gate_one("x")  # doctest: +SKIP
            """
            close_old_connections()
            if gate_fn(path):
              return path, True, ""
            return path, False, "not_head_tail_ingested"

          for path, ready, _err in iter_bounded_thread_pool(
            batch,
            _gate_one,
            max_workers=worker_cap,
          ):
            if ready:
              gate_ready.append(path)
            else:
              gate_skipped.append(path)
          for path in gate_skipped:
            self._record_entry(
              path,
              zst_path,
              "skipped_not_head_tail_ingested",
              "not_head_tail_ingested",
            )
          classify_paths = gate_ready
      if classify_paths:
        for (
          path,
          status,
          reason,
        ) in classify_removable_raw_paths_for_open_tar(
          self.tar_path,
          classify_paths,
          ingest_ready_fn=None,
          log_fn=self.log_fn,
          validation_cache=self._validation_cache,
          open_tar_members=members,
        ):
          self._record_entry(path, zst_path, status, reason)
      cursor = batch_end
      batches_run += 1
      with self._lock:
        self._manifest["pre_seal_classify_index"] = cursor
      self._persist_manifest()
      if self.log_fn:
        self.log_fn(
          f"janitor: day_close pre_seal_verify classify progress verified_n={cursor}/{len(filtered)} elapsed_s={time.time() - verify_started:.1f} day={self.day_date.isoformat()}",
          flush=True,
        )
    if shutdown_requested[0] or cursor < len(filtered):
      return False
    with self._lock:
      self._manifest["verify_stage"] = VERIFY_STAGE_PRE_SEAL
      self._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
      # DE-26: T0 marker for "the tar changed after this verify" (late raw).
      self._manifest["verified_tar_identity"] = archive_identity(self.tar_path)
      self._manifest.pop("pre_seal_classify_index", None)
      self._manifest.pop("pre_seal_classify_paths", None)
    self._persist_manifest()
    _log_day_raw_verify_complete(
      self.log_fn,
      label="pre-seal",
      day_iso=self.day_date.isoformat(),
      verified=int(self._manifest.get("verified_count", 0)),
      skipped=int(self._manifest.get("skipped_count", 0)),
    )
    return True

  def _post_seal_verify_body(self) -> bool:
    """
    Internal helper to handle post seal verify body.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> _DayRawRemovalState()._post_seal_verify_body()  # doctest: +SKIP
    """
    close_old_connections()
    if self.post_seal_verification_complete():
      # Parity was proven on the tar state recorded at verify; a salvage
      # written later is not covered (and reopens verify on the next lookup).
      with self._lock:
        verified = self._manifest.get("verified_tar_identity") or {}
      remove_salvage_backups_after_parity(
        self.tar_path,
        log_fn=self.log_fn,
        verified_tar_mtime_ns=int(verified.get("mtime_ns", 0)),
      )
      return True
    ok = validate_post_seal_tar_zst_parity(
      self.tar_path,
      log_fn=self.log_fn,
      validation_cache=self._validation_cache,
    )
    if ok:
      with self._lock:
        self._manifest["verify_stage"] = VERIFY_STAGE_POST_SEAL
        self._manifest["reverify_cycles"] = 0  # real progress
      self._persist_manifest()
      if self.log_fn:
        self.log_fn(
          f"Day raw removal post-seal verify complete day={self.day_date.isoformat()}",
          flush=True,
        )
      # DL-1: the sealed copy now equals the tar, so a pre-restore copy kept
      # by a corrupt-tar restore holds nothing that is not sealed.
      remove_pre_restore_tar_copies(self.tar_path, log_fn=self.log_fn)
      remove_salvage_backups_after_parity(self.tar_path, log_fn=self.log_fn)
    return ok

  def _batch_delete_completion_context(self, entries: Any) -> Any:
    """
    Single completion snapshot after the delete loop (one pass per helper).

    Args:
      entries (Any): Entries passed to this helper.

    Returns:
      Any: Value produced by this call (type depends on inputs).

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> st = _DayRawRemovalState(
      ...   tar_path=os.path.join(d, "2026-01-02.tar"),
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> pending = {"/r/c001/1767355200": {"status": "verified"}}
      >>> st._batch_delete_completion_context(pending)["raw_delete_complete"]
      False
      >>> ctx = st._batch_delete_completion_context({})
      >>> ctx["raw_delete_complete"], ctx["all_closed_raw_terminal_or_gone"]
      (True, True)
      >>> ctx["remaining_raw_by_gz"]
      {}
      >>> shutil.rmtree(d)
    """
    remaining_verified = [
      path
      for path, entry in entries.items()
      if isinstance(entry, dict)
      and entry.get("status") == "verified"
      and not entry.get("deleted")
    ]
    raw_delete_complete = not remaining_verified
    all_terminal = False
    only_waiting = False
    has_closed_raw = False
    unmanifested: list[str] = []
    remaining_raw = None
    if raw_delete_complete:
      all_terminal = self._all_closed_raw_terminal_or_gone()
      if not all_terminal:
        only_waiting = self._only_waiting_on_ingest_blocks_completion()
        unmanifested = self._unmanifested_closed_raw_paths()
        if only_waiting:
          has_closed_raw = self._has_closed_raw_existing_on_disk()
      else:
        remaining_raw = self._remaining_raw_paths_blocking_tar_drop(
          note_gate_block=True
        )
    return {
      "raw_delete_complete": raw_delete_complete,
      "all_closed_raw_terminal_or_gone": all_terminal,
      "only_waiting_on_ingest": only_waiting,
      "has_closed_raw_on_disk": has_closed_raw,
      "unmanifested_paths": unmanifested,
      "remaining_raw_by_gz": remaining_raw,
    }

  def apply_batch_delete(self) -> int:
    """
    Apply the batch delete.

    Returns:
      int: int produced by this call.

    Examples:
      >>> _DayRawRemovalState().apply_batch_delete()  # doctest: +SKIP
    """
    owns_memo = not self._closed_raw_pass_memo_active
    if owns_memo:
      self._begin_closed_raw_pass_memo()
    try:
      return self._apply_batch_delete_body()
    finally:
      if owns_memo:
        self._clear_closed_raw_pass_memo()

  def _apply_batch_delete_body(self) -> int:
    """
    Batch-delete implementation (runs under an active closed_raw memo window).

    Returns:
      int: Number of paths deleted this pass.

    Raises:
      RawGateCheckError: The completion's raw gate could not list the day or
        read the open tar; the pass is saved first and the tar is kept.

    Examples:
      >>> _DayRawRemovalState()._apply_batch_delete_body()  # doctest: +SKIP
    """
    if self.needs_ghost_delete_retry():
      self._prepare_ghost_delete_retry()
    max_deletes = cfg.get_sync_day_close_raw_removal_max_deletes_per_pass()
    deleted = 0
    with self._lock:
      entries = self._manifest.get("entries", {})
      phase = str(self._manifest.get("phase") or "")
      if phase not in (PHASE_VERIFICATION_COMPLETE, PHASE_DELETING):
        return 0
      self._manifest["phase"] = PHASE_DELETING
    # INV-COPY (DL-2/DL-3): a stored ``verified`` status is not proof. Delete
    # only when the sealed archive on disk now covers the raw file (same
    # size, or larger with a cached prefix proof), answered by the persisted
    # sealed member map (T0: stats + dict lookups; never a zst stream here).
    # A day with no sealed file covers nothing (DE-43); only an invalid map
    # of an existing sealed file leaves ``None`` and queues its rebuild.
    sealed_members, sealed_path, open_tar_members = {}, None, None
    for sealed in compressed_sibling_paths(self.tar_path):
      if os.path.isfile(sealed):
        sealed_members, sealed_path = sealed_members_lookup(sealed), sealed
        break
    day_iso = self.day_date.isoformat()
    removed_n = removed_bytes = 0
    started = time.monotonic()
    for path in sorted(entries.keys()):
      stage_heartbeat(day_iso)
      if max_deletes and deleted >= max_deletes:
        break
      with self._lock:
        entry = entries.get(path)
        if not isinstance(entry, dict):
          continue
        if entry.get("status") != "verified" or entry.get("deleted"):
          continue
      if not os.path.isfile(path):
        with self._lock:
          entry = entries.get(path)
          if isinstance(entry, dict):
            entry["deleted"] = True
            entry["delete_reason"] = "already_absent"
        deleted += 1
        continue
      fp = _path_fingerprint(path)
      with self._lock:
        entry = entries.get(path)
        if not isinstance(entry, dict):
          continue
        if _entry_fingerprint(entry) != fp:
          entry["status"] = "skipped_fingerprint_changed"
          entry["reason"] = "fingerprint_changed_before_delete"
          continue
      ingest_skip_fn = self.get_ingest_active_skip_paths
      if callable(ingest_skip_fn):
        skip_paths = set(ingest_skip_fn() or ())
      else:
        skip_paths = set(self.get_quarantine_skip_paths() or ())
        skip_paths -= self.paths_pending_delete()
      if path in skip_paths:
        classify_fn = self.classify_quarantine_skip_path
        skip_class = (
          classify_fn(path) if callable(classify_fn) else "active_ingest"
        )
        if self.log_fn:
          self.log_fn(
            f"janitor: day_close delete defer tar={self.tar_path} day={self.day_date.isoformat()} path={path} "
            f"reason=active_ingest skip_class={skip_class}",
            flush=True,
          )
        with self._lock:
          entry = entries.get(path)
          if isinstance(entry, dict):
            entry["delete_deferred"] = "active_ingest"
        continue
      coverage = (
        None
        if sealed_members is None
        else raw_coverage_in_members(path, sealed_members, sealed_path)
      )
      if coverage != COVERED:
        # DE-42: raw the open tar holds was appended after the last seal; only
        # a reseal covers it (a reset waits on an append that never runs).
        if (
          coverage not in (None, DL3_PREFIX_PENDING)
          and open_tar_members is None
        ):
          try:
            open_tar_members = get_mutable_tar_authority_member_map(
              self.tar_path
            )
          except RuntimeError:
            open_tar_members = {}
        with self._lock:
          entry = entries.get(path)
          if isinstance(entry, dict):
            if coverage is None:
              entry["delete_deferred"] = "sealed_copy_unproven"
            elif coverage == DL3_PREFIX_PENDING:
              entry["delete_deferred"] = DL3_PREFIX_PENDING
            elif raw_path_in_sealed_members(
              path, open_tar_members, self.tar_path
            ):
              entry["delete_deferred"] = "reseal_pending"
            else:
              entry["status"] = "skipped_not_in_archive"
              entry["reason"] = "not_in_sealed_archive_at_delete"
        continue
      try:
        with try_file_write_lock(path):
          os.remove(path)
        removed_n += 1
        removed_bytes += int((fp or {}).get("size", 0))
        with self._lock:
          entry = entries.get(path)
          if isinstance(entry, dict):
            entry["deleted"] = True
          self._manifest["deleted_count"] = (
            int(self._manifest.get("deleted_count", 0)) + 1
          )
        deleted += 1
      except TimeoutError:
        if self.log_fn:
          self.log_fn(
            f"janitor: day_close defer tar={self.tar_path} phase=raw_delete reason=write_lock_contended path={path}",
            flush=True,
          )
        with self._lock:
          entry = entries.get(path)
          if isinstance(entry, dict):
            entry["delete_deferred"] = "write_lock_contended"
      except OSError as exc:
        if self.log_fn:
          self.log_fn(f"Could not remove {path}: {exc}", flush=True)
        with self._lock:
          entry = entries.get(path)
          if isinstance(entry, dict):
            entry["delete_failed"] = str(exc)
    if removed_n and self.log_fn:
      self.log_fn(
        f"day raw removal deleted day={day_iso} n={removed_n} "
        f"bytes={removed_bytes} "
        f"elapsed_s={time.monotonic() - started:.1f}",
        flush=True,
      )
    with self._lock:
      entries = self._manifest.get("entries", {})
    try:
      completion = self._batch_delete_completion_context(entries)
    except RawGateCheckError as exc:
      self._persist_manifest()  # DE-42: keep this pass's deletes and tags
      raise RawGateCheckError(str(exc)) from exc
    if completion["raw_delete_complete"]:
      if not completion["all_closed_raw_terminal_or_gone"]:
        # DE-42: every branch saves this pass's resets and tags.
        if (
          completion["only_waiting_on_ingest"]
          and completion["has_closed_raw_on_disk"]
        ):
          self._mark_done_waiting_on_ingest()
        elif completion["unmanifested_paths"]:
          with self._lock:
            self._manifest["phase"] = PHASE_VERIFYING
            # DE-26: late raw must be classified again before seal.
            self._manifest["verify_stage"] = VERIFY_STAGE_NONE
        else:
          with self._lock:
            self._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
        self._persist_manifest()
        return deleted
      remove_verified_uncompressed_daily_tars(
        self.tgz_archive_dir,
        log_fn=self.log_fn,
        remaining_raw_by_gz=completion["remaining_raw_by_gz"],
        force_remove_uncompressed_tar=False,
        only_daily_tar_paths={self.tar_path},
      )
      with self._lock:
        self._manifest["phase"] = PHASE_DONE
        self._manifest["completed_at"] = time.time()
        if not os.path.isfile(self.tar_path):
          self._manifest.pop("first_raw_gate_block_at", None)
      self._persist_manifest()
      if self.log_fn:
        self.log_fn(
          f"Day raw removal delete complete day={self.day_date.isoformat()} deleted={int(self._manifest.get('deleted_count', 0))}",
          flush=True,
        )
    else:
      self._persist_manifest()
    return deleted


def remaining_raw_by_gz_blocking_tar_drop(
  *,
  tar_path: str,
  archive_data_dir: str,
  host_name_ext: str,
  tgz_archive_dir: str,
  get_quarantine_skip_paths: Callable[[], set[str]],
  get_maintenance_snapshot: Callable[[], Any] | None = None,
  log_fn: Any | None = None,
) -> dict[str, list[str]]:
  """
  Shared tar-drop blocker map for supervisor and async paths.

  Args:
    tar_path (str): String for tar path.
    archive_data_dir (str): String for archive data dir.
    host_name_ext (str): String for host name ext.
    tgz_archive_dir (str): String for tgz archive dir.
    get_quarantine_skip_paths (Callable[[], Set[str]]): Get quarantine skip
    paths.
    get_maintenance_snapshot (Optional[Callable[[], Any]]): Get maintenance
    snapshot, or None when absent.
    log_fn (Any | None): One of ``Any``, ``None``.

  Returns:
    Dict[str, List[str]]: Dict[str, List[str]] produced by this call.

  Examples:
    >>> remaining_raw_by_gz_blocking_tar_drop(0)  # doctest: +SKIP
  """
  state = _DayRawRemovalState(
    tar_path=tar_path,
    archive_data_dir=archive_data_dir,
    host_name_ext=host_name_ext,
    tgz_archive_dir=tgz_archive_dir,
    log_fn=log_fn,
    get_quarantine_skip_paths=get_quarantine_skip_paths,
    get_maintenance_snapshot=get_maintenance_snapshot,
  )
  return state._remaining_raw_paths_blocking_tar_drop()


def blocking_closed_raw_remains_for_day(
  tar_path: str,
  *,
  archive_data_dir: str | None = None,
  host_name_ext: str | None = None,
  tgz_archive_dir: str | None = None,
  get_quarantine_skip_paths: Callable[[], set[str]] | None = None,
  get_maintenance_snapshot: Callable[[], Any] | None = None,
  log_fn: Any | None = None,
) -> dict[str, list[str]]:
  """
  Canonical DECISION map: on-disk paths that still block day-close completion.

  Quarantine-skip and quarantine-terminal paths are excluded. Use for tar_drop,
  seal retain, needs_work, filesystem-complete, and decompress-unlink gates.
  Census builders (``build_remaining_raw_*``) remain inventory-only.

  Distinct from checkpoint ``checkpoint_incomplete`` (ingest DB), which means
  unprocessed ingest paths - not closed raw on disk.

  Args:
    tar_path (str): String for tar path.
    archive_data_dir (Optional[str]): Archive data dir, or None when absent.
    host_name_ext (Optional[str]): Host name ext, or None when absent.
    tgz_archive_dir (Optional[str]): Tgz archive dir, or None when absent.
    get_quarantine_skip_paths (Optional[Callable[[], Set[str]]]): Get
    quarantine skip paths, or None when absent.
    get_maintenance_snapshot (Optional[Callable[[], Any]]): Get maintenance
    snapshot, or None when absent.
    log_fn (Any | None): One of ``Any``, ``None``.

  Returns:
    Dict[str, List[str]]: Dict[str, List[str]] produced by this call.

  Examples:
    >>> blocking_closed_raw_remains_for_day(0)  # doctest: +SKIP
  """
  archive_data_dir = archive_data_dir or cfg.get_archive_dir_path()
  host_name_ext = (
    host_name_ext if host_name_ext is not None else cfg.get_host_name_ext()
  )
  tgz_archive_dir = (
    tgz_archive_dir or cfg.get_daily_archive_dir_path() or archive_data_dir
  )
  if not tar_path or not archive_data_dir or not tgz_archive_dir:
    return {}
  return remaining_raw_by_gz_blocking_tar_drop(
    tar_path=tar_path,
    archive_data_dir=archive_data_dir,
    host_name_ext=host_name_ext or "",
    tgz_archive_dir=tgz_archive_dir,
    get_quarantine_skip_paths=get_quarantine_skip_paths or (lambda: set()),
    get_maintenance_snapshot=get_maintenance_snapshot,
    log_fn=log_fn,
  )


remaining_raw_blocking_day_incomplete = blocking_closed_raw_remains_for_day


class DayRawRemovalCoordinator:
  """
  Registry of per-day verify/delete state machines.

  Attributes:
    _days: Attribute.
    _days_lock: Attribute.
    _last_closed_raw_kick_action: Attribute.
    _session_executor: Attribute.
    archive_data_dir: Attribute.
    classify_quarantine_skip_path: Attribute.
    enabled: Attribute.
    get_allow_day_scoped_closed_raw: Attribute.
    get_ingest_active_skip_paths: Attribute.
    get_maintenance_snapshot: Attribute.
    get_quarantine_skip_paths: Attribute.
    host_name_ext: Attribute.
    ingest_ready_fn: Attribute.
    log_fn: Attribute.
    on_handoff_to_ingest: Attribute.
    on_pipeline_complete: Attribute.
    process_title: Attribute.
    tgz_archive_dir: Attribute.
  """

  def __init__(
    self,
    *,
    archive_data_dir: str,
    host_name_ext: str,
    tgz_archive_dir: str,
    log_fn: Any,
    get_quarantine_skip_paths: Callable[[], set[str]],
    ingest_ready_fn: Callable[[str], bool] | None = None,
    process_title: str = "sync_timedb.py",
    on_pipeline_complete: Callable[[str], None] | None = None,
    on_handoff_to_ingest: (Callable[[str, list[str], str], None] | None) = None,
    get_maintenance_snapshot: Callable[[], Any] | None = None,
    get_ingest_active_skip_paths: Callable[[], set[str]] | None = None,
    classify_quarantine_skip_path: Callable[[str], str] | None = None,
  ) -> None:
    """
    Initialize a new instance.

    Args:
      archive_data_dir (str): String for archive data dir.
      host_name_ext (str): String for host name ext.
      tgz_archive_dir (str): String for tgz archive dir.
      log_fn (Any): Callable invoked by this helper.
      get_quarantine_skip_paths (Callable[[], Set[str]]): Get quarantine skip
      paths.
      ingest_ready_fn (Optional[Callable[[str], bool]]): Ingest ready fn, or
      None when absent.
      process_title (str): String for process title.
      on_pipeline_complete (Optional[Callable[[str], None]]): On pipeline
      complete, or None when absent.
      on_handoff_to_ingest (Optional[Callable[[str, List[str], str], None]]):
      On handoff to ingest, or None when absent.
      get_maintenance_snapshot (Optional[Callable[[], Any]]): Get maintenance
      snapshot, or None when absent.
      get_ingest_active_skip_paths (Optional[Callable[[], Set[str]]]): Get
      ingest active skip paths, or None when absent.
      classify_quarantine_skip_path (Optional[Callable[[str], str]]): Classify
      quarantine skip path, or None when absent.

    Returns:
      None

    Examples:
      >>> __init__(0)  # doctest: +SKIP
    """
    self.archive_data_dir = archive_data_dir
    self.host_name_ext = host_name_ext
    self.tgz_archive_dir = tgz_archive_dir
    self.log_fn = log_fn
    self.get_quarantine_skip_paths = get_quarantine_skip_paths
    self.ingest_ready_fn = ingest_ready_fn
    self.get_ingest_active_skip_paths = get_ingest_active_skip_paths
    self.classify_quarantine_skip_path = classify_quarantine_skip_path
    self.process_title = process_title
    self.on_pipeline_complete = on_pipeline_complete
    self.on_handoff_to_ingest = on_handoff_to_ingest
    self.get_maintenance_snapshot = get_maintenance_snapshot
    self.get_allow_day_scoped_closed_raw = lambda: True
    self.enabled = True
    self._days: dict[str, _DayRawRemovalState] = {}
    self._days_lock = threading.Lock()
    self._last_closed_raw_kick_action: str | None = None
    self._session_executor = SessionSingleFlightExecutor(
      thread_name_prefix="day-raw-removal",
      process_title=self.process_title,
      thread_role="day-raw-removal-verify",
      enabled=True,
    )
    cleanup_orphan_fnctl_lock_sidecars(
      day_removal_manifest_dir(self.archive_data_dir),
    )

  def _get_or_create_day(self, tar_path: str) -> _DayRawRemovalState:
    """
    Internal helper to return the or create day.

    Args:
      tar_path (str): String for tar path.

    Returns:
      _DayRawRemovalState: _DayRawRemovalState produced by this call.

    Examples:
      >>> DayRawRemovalCoordinator()._get_or_create_day("x")  # doctest: +SKIP
    """
    tar_norm = os.path.normpath(tar_path)
    with self._days_lock:
      cached = self._days.get(tar_norm)
    if cached is not None:
      cached.reopen_verify_if_tar_grew_since_verify()
      return cached
    day_date = calendar_date_from_daily_tar_path(tar_norm)
    manifest_key = os.path.normpath(
      day_removal_manifest_path(self.archive_data_dir, day_date)
      if day_date
      else tar_norm
    )
    with self._days_lock:
      state = self._days.get(tar_norm)
      if state is not None:
        return state
      # DE-40: claims build their own coordinator; they share the day's live
      # state so no save overwrites another claim's manifest changes.
      with _LIVE_DAY_STATES_LOCK:
        state = _LIVE_DAY_STATES.get(manifest_key) or _DayRawRemovalState(
          tar_path=tar_norm,
          archive_data_dir=self.archive_data_dir,
          host_name_ext=self.host_name_ext,
          tgz_archive_dir=self.tgz_archive_dir,
          log_fn=self.log_fn,
          get_quarantine_skip_paths=self.get_quarantine_skip_paths,
          ingest_ready_fn=self.ingest_ready_fn,
          get_maintenance_snapshot=self.get_maintenance_snapshot,
          get_ingest_active_skip_paths=self.get_ingest_active_skip_paths,
          classify_quarantine_skip_path=self.classify_quarantine_skip_path,
          get_allow_day_scoped_closed_raw=self.get_allow_day_scoped_closed_raw,
        )
        _LIVE_DAY_STATES[manifest_key] = state
      self._days[tar_norm] = state
    # DE-25: frozen done days (written by older releases) reopen once per
    # process when blocking raw is still on disk; DE-26: late raw appended
    # after verify reopens verify (T0 size check on every lookup).
    if not state.reopen_verify_if_tar_grew_since_verify():
      state.reopen_done_with_blocking_raw_on_disk()
    return state

  def phase(self, tar_path: str) -> str:
    """
    Return the current phase for this object.

    Args:
      tar_path (str): String for tar path.

    Returns:
      str: str produced by this call.

    Examples:
      >>> DayRawRemovalCoordinator().phase("x")  # doctest: +SKIP
    """
    return self._get_or_create_day(tar_path).phase()

  def verification_complete(self, tar_path: str) -> bool:
    """
    Verification complete.

    Args:
      tar_path (str): String for tar path.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> DayRawRemovalCoordinator().verification_complete(
      ...   "x"
      ... )  # doctest: +SKIP
    """
    return self._get_or_create_day(tar_path).verification_complete()

  def pre_seal_verification_complete(self, tar_path: str) -> bool:
    """
    Pre seal verification complete.

    Args:
      tar_path (str): String for tar path.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.pre_seal_verification_complete(tar)
      False
      >>> coord._get_or_create_day(tar)._manifest["verify_stage"] = (
      ...   VERIFY_STAGE_PRE_SEAL
      ... )
      >>> coord.pre_seal_verification_complete(tar)
      True
      >>> shutil.rmtree(d)
    """
    return self._get_or_create_day(tar_path).pre_seal_verification_complete()

  def post_seal_verification_complete(self, tar_path: str) -> bool:
    """
    Post seal verification complete.

    Args:
      tar_path (str): String for tar path.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.post_seal_verification_complete(tar)
      False
      >>> coord._get_or_create_day(tar)._manifest["verify_stage"] = (
      ...   VERIFY_STAGE_POST_SEAL
      ... )
      >>> coord.post_seal_verification_complete(tar)
      True
      >>> shutil.rmtree(d)
    """
    return self._get_or_create_day(tar_path).post_seal_verification_complete()

  def run_pre_seal_verify_sync(
    self,
    tar_path: str,
    *,
    max_classify_batches: int | None = None,
  ) -> bool:
    """
    Run the pre seal verify sync.

    Args:
      tar_path (str): String for tar path.
      max_classify_batches (int | None): When set, classify at most this many
        batches then return False for cursor resume (day-close claim).

    Returns:
      bool: True or False for this check.

    Examples:
      A day with no open ``.tar`` to classify against is not verified; a
      disabled coordinator answers True without doing any work:

      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.run_pre_seal_verify_sync(tar, max_classify_batches=1)
      False
      >>> coord.enabled = False
      >>> coord.run_pre_seal_verify_sync(tar)
      True
      >>> shutil.rmtree(d)
    """
    if not self.enabled:
      return True
    state = self._get_or_create_day(tar_path)
    if state.pre_seal_verification_complete():
      return True
    return state._pre_seal_verify_body(
      max_classify_batches=max_classify_batches
    )

  def update_reconcile_progress(
    self,
    tar_path: str,
    *,
    worker_stage: str = "",
    members_done: int | None = None,
    members_total: int | None = None,
    last_progress_ts: float | None = None,
  ) -> None:
    """
    Persist reconcile progress on the day raw-removal manifest.

    Args:
      tar_path (str): Daily tar path.
      worker_stage (str): Stage label.
      members_done (int | None): Members copied.
      members_total (int | None): Union size.
      last_progress_ts (float | None): Progress timestamp.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.update_reconcile_progress(
      ...   tar,
      ...   worker_stage="reconcile_merge",
      ...   members_done=3,
      ...   members_total=10,
      ... )
      >>> manifest = coord._get_or_create_day(tar)._manifest
      >>> manifest["worker_stage"], manifest["members_done"]
      ('reconcile_merge', 3)
      >>> shutil.rmtree(d)
    """
    if not self.enabled:
      return
    self._get_or_create_day(tar_path).update_reconcile_progress(
      worker_stage=worker_stage,
      members_done=members_done,
      members_total=members_total,
      last_progress_ts=last_progress_ts,
    )

  def run_post_seal_verify_sync(self, tar_path: str) -> bool:
    """
    Run the post seal verify sync.

    Args:
      tar_path (str): String for tar path.

    Returns:
      bool: True or False for this check.

    Examples:
      Without a sealed ``.tar.zst`` there is no parity to prove:

      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.run_post_seal_verify_sync(tar)
      False
      >>> coord.post_seal_verification_complete(tar)
      False
      >>> shutil.rmtree(d)
    """
    if not self.enabled:
      return True
    return self._get_or_create_day(tar_path)._post_seal_verify_body()

  def delete_phase_done(self, tar_path: str) -> bool:
    """
    Delete the phase done.

    Args:
      tar_path (str): String for tar path.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> DayRawRemovalCoordinator().delete_phase_done("x")  # doctest: +SKIP
    """
    return self._get_or_create_day(tar_path).delete_phase_done()

  def paths_pending_delete(self) -> set[str]:
    """
    Paths pending delete.

    Returns:
      Set[str]: Set[str] produced by this call.

    Examples:
      >>> DayRawRemovalCoordinator().paths_pending_delete()  # doctest: +SKIP
    """
    pending: set[str] = set()
    with self._days_lock:
      states = list(self._days.values())
    for state in states:
      pending |= state.paths_pending_delete()
    return pending

  def remaining_raw_paths_blocking_tar_drop(
    self,
    tar_path: str,
  ) -> dict[str, list[str]]:
    """
    Remaining raw paths blocking tar drop.

    Args:
      tar_path (str): String for tar path.

    Returns:
      Dict[str, List[str]]: Dict[str, List[str]] produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.remaining_raw_paths_blocking_tar_drop(tar) == {
      ...   os.path.join(d, "2026-01-02.tar.zst"): [raw]
      ... }
      True
      >>> shutil.rmtree(d)
    """
    return self._get_or_create_day(
      tar_path
    )._remaining_raw_paths_blocking_tar_drop()

  def raw_gate_blockers(self, tar_path: str) -> tuple[list[str], list[str]]:
    """
    Return the raw gate of one day for the seal stage (hold clock noted).

    Args:
      tar_path (str): Daily ``.tar`` path.

    Returns:
      tuple[list[str], list[str]]: Unarchived closed raw and the live
      segments still holding the day (see
      ``_DayRawRemovalState.raw_gate_blockers``).

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> coord.raw_gate_blockers(os.path.join(d, "2026-01-02.tar"))
      ([], [])
      >>> shutil.rmtree(d)
    """
    return self._get_or_create_day(tar_path).raw_gate_blockers(note=True)

  def try_finish_tar_drop_if_ready(self, tar_path: str) -> bool:
    """
    Return True if the try finish tar drop if is ready.

    Args:
      tar_path (str): String for tar path.

    Returns:
      bool: True or False for this check.

    Examples:
      A missing ``.tar`` is already dropped; an open ``.tar`` without a sealed
      sibling is kept:

      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=print,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.try_finish_tar_drop_if_ready(tar)
      True
      >>> open(tar, "w").close()
      >>> coord.try_finish_tar_drop_if_ready(
      ...   tar
      ... )  # doctest: +NORMALIZE_WHITESPACE
      tar_drop_skip day=2026-01-02 reason=sealed_missing remaining_n=0
      quarantine_n=0 sealed=missing validation=ok
      False
      >>> shutil.rmtree(d)
    """
    state = self._get_or_create_day(tar_path)
    if not state.try_finish_tar_drop_if_ready():
      return False
    if state.delete_phase_done():
      self._notify_delete_complete(tar_path)
    return True

  def should_handoff_to_ingest(self, tar_path: str) -> bool:
    """
    Return True if handoff to ingest.

    Args:
      tar_path (str): String for tar path.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.should_handoff_to_ingest(tar)
      False
      >>> st = coord._get_or_create_day(tar)
      >>> st._record_entry(
      ...   raw, "z", "skipped_not_head_tail_ingested", "not_head_tail_ingested"
      ... )
      >>> st._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
      >>> coord.should_handoff_to_ingest(tar)
      True
      >>> shutil.rmtree(d)
    """
    return self.handoff_eligible_after_verify(tar_path)

  def handoff_eligible_after_verify(self, tar_path: str) -> bool:
    """
    Handoff eligible after verify.

    Args:
      tar_path (str): String for tar path.

    Returns:
      bool: True or False for this check.

    Examples:
      Raw that is not yet ingested blocks handoff until verify completes:

      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> st = coord._get_or_create_day(tar)
      >>> st._record_entry(
      ...   raw, "z", "skipped_not_head_tail_ingested", "not_head_tail_ingested"
      ... )
      >>> coord.handoff_eligible_after_verify(tar)
      False
      >>> st._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
      >>> coord.handoff_eligible_after_verify(tar)
      True
      >>> shutil.rmtree(d)
    """
    return self._get_or_create_day(
      tar_path
    ).should_handoff_day_close_to_ingest()

  def has_closed_raw_on_disk(self, tar_path: str) -> bool:
    """
    Return True if closed raw on disk.

    Args:
      tar_path (str): String for tar path.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> DayRawRemovalCoordinator().has_closed_raw_on_disk(
      ...   "x"
      ... )  # doctest: +SKIP
    """
    return self._get_or_create_day(tar_path)._has_closed_raw_existing_on_disk()

  def closed_raw_paths_on_disk(self, tar_path: str) -> list[str]:
    """
    Closed raw paths on disk.

    Args:
      tar_path (str): String for tar path.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.closed_raw_paths_on_disk(tar)
      []
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> coord.closed_raw_paths_on_disk(tar) == [raw]
      True
      >>> shutil.rmtree(d)
    """
    state = self._get_or_create_day(tar_path)
    return [
      path for path in state._closed_raw_paths_on_disk() if os.path.isfile(path)
    ]

  def _closed_raw_path_is_quarantine_skip(self, path: str) -> bool:
    """
    Internal helper to handle closed raw path is quarantine skip.

    Args:
      path (str): String for path.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=lambda: {"/r/c001/1767358800"},
      ... )
      >>> coord._closed_raw_path_is_quarantine_skip("/r/c001/1767355200")
      False
      >>> coord._closed_raw_path_is_quarantine_skip("/r/c001/1767358800")
      True
      >>> coord._closed_raw_path_is_quarantine_skip(
      ...   os.path.join(quarantine_dir_for_archive(d), "c001", "1767355200")
      ... )
      True
      >>> shutil.rmtree(d)
    """
    path_norm = os.path.normpath(str(path or ""))
    if not path_norm:
      return True
    skip_paths = set(self.get_quarantine_skip_paths() or ())
    if path_norm in skip_paths:
      return True
    quarantine_root = os.path.normpath(
      quarantine_dir_for_archive(self.archive_data_dir),
    )
    return bool(
      quarantine_root and path_norm.startswith(quarantine_root + os.sep)
    )

  def paths_for_closed_raw_handoff_requeue(self, tar_path: str) -> list[str]:
    """
    Retryable/unmanifested closed raw only - not manifest-blocking verify paths.

    Args:
      tar_path (str): String for tar path.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> held = os.path.join(d, "c001.cluster", "1767358800")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> open(held, "w").close()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=lambda: {held},
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.paths_for_closed_raw_handoff_requeue(tar) == [raw]
      True
      >>> shutil.rmtree(d)
    """
    state = self._get_or_create_day(tar_path)
    paths: list[str] = []
    seen: set[str] = set()
    for path in state.handoff_paths_for_ingest():
      path_norm = os.path.normpath(str(path or ""))
      if not path_norm or path_norm in seen:
        continue
      if not os.path.isfile(path_norm):
        continue
      if self._closed_raw_path_is_quarantine_skip(path_norm):
        continue
      seen.add(path_norm)
      paths.append(path_norm)
    for path in state._unmanifested_closed_raw_paths():
      path_norm = os.path.normpath(str(path or ""))
      if not path_norm or path_norm in seen:
        continue
      if not os.path.isfile(path_norm):
        continue
      if self._closed_raw_path_is_quarantine_skip(path_norm):
        continue
      seen.add(path_norm)
      paths.append(path_norm)
    return paths

  def kick_closed_raw_unblock(self, tar_path: str, *, reason: str) -> str:
    """
    Drive delete reopen, ghost retry, verify, or ingest handoff for closed-raw
    blockers. H18: never return pure ``noop`` while closed raw remains on disk;
    retryable-only remaining raw returns ``handoff`` (not ``begin_deleting``).

    Args:
      tar_path (str): String for tar path.
      reason (str): String for reason.

    Returns:
      str: Kick outcome (``handoff``, ``delete_reopen``, ``noop``, ...).
      The verification-complete / deleting and phase=done reclassify
      ``delete_reopen`` kicks run ``apply_batch_delete`` before returning.

    Examples:
      A day whose only on-disk raw is quarantined is closed as terminal;
      retryable raw on a ``phase=done`` day is handed to ingest:

      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> handed = []
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ...   on_handoff_to_ingest=lambda tar, paths, why: handed.append(why),
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> st = coord._get_or_create_day(tar)
      >>> st._record_entry(raw, "z", "skipped_quarantine", "quarantine")
      >>> coord.kick_closed_raw_unblock(tar, reason="stuck")
      'quarantine_terminal'
      >>> st.phase()
      'done'
      >>> st._manifest["entries"].clear()
      >>> st._record_entry(
      ...   raw, "z", "skipped_not_head_tail_ingested", "not_head_tail_ingested"
      ... )
      >>> coord.kick_closed_raw_unblock(tar, reason="stuck")
      'handoff'
      >>> handed
      ['stuck']
      >>> shutil.rmtree(d)
    """
    if not self.enabled:
      return "noop"
    state = self._get_or_create_day(tar_path)
    tar_norm = os.path.normpath(tar_path)
    if state._only_quarantine_terminal_on_disk():
      state._finalize_quarantine_terminal_done()
      if self.log_fn:
        self.log_fn(
          f"Day raw removal closed-raw quarantine terminal tar={tar_norm} reason={reason or ''}",
          flush=True,
        )
      return "quarantine_terminal"
    if state.needs_ghost_delete_retry():
      if state._prepare_ghost_delete_retry():
        if self.log_fn:
          self.log_fn(
            f"Day raw removal closed-raw ghost delete kick tar={tar_norm} reason={reason or ''}",
            flush=True,
          )
        return "ghost_delete"
    if state.delete_phase_done():
      if state.reopen_delete_phase_if_verified_on_disk():
        return "delete_reopen"
      blocking = state._blocking_manifest_paths_on_disk()
      if blocking:
        retryable = set(state._manifest_retryable_paths_on_disk())
        if blocking and all(path in retryable for path in blocking):
          upgraded = state._reclassify_retryable_skips_on_disk()
          if upgraded:
            if not state.reopen_delete_phase_if_verified_on_disk():
              state.begin_deleting()
            if state.phase() == PHASE_DELETING:
              deleted = self.apply_batch_delete(tar_path)
              if self.log_fn:
                self.log_fn(
                  f"Day raw removal closed-raw delete kick tar={tar_norm} reason={reason or ''} detail=reclassify_upgraded deleted={deleted}",
                  flush=True,
                )
              return "delete_reopen"
          # H18: retryable-only remaining raw must drive ingest handoff -
          # never pure noop, and never begin_deleting (lock re-entry hang).
          paths = self.paths_for_closed_raw_handoff_requeue(tar_path) or list(
            blocking
          )
          if paths:
            self._call_on_handoff_to_ingest(
              tar_norm,
              paths,
              reason or "closed_raw_unblock_retryable",
              closed_raw=True,
            )
            if self.log_fn:
              self.log_fn(
                f"Day raw removal closed-raw handoff kick tar={tar_norm} reason={reason or ''} detail=retryable_only",
                flush=True,
              )
            return "handoff"
        elif any(path not in retryable for path in blocking):
          state.begin_deleting()
          if state.phase() == PHASE_DELETING:
            if self.log_fn:
              self.log_fn(
                f"Day raw removal closed-raw delete kick tar={tar_norm} reason={reason or ''} detail=blocking_manifest",
                flush=True,
              )
            return "delete_reopen"
      # Fall through when phase=done with no blocking / no handoff paths -
      # has_closed may still need verify/delete reopen (H18).
    if not state.verification_complete():
      self.start_async_verify(tar_path)
      if self.log_fn:
        self.log_fn(
          f"Day raw removal closed-raw verify kick tar={tar_norm} reason={reason or ''}",
          flush=True,
        )
      return "verify"
    if state.verification_complete():
      with state._lock:
        entries = state._manifest.get("entries", {})
        pending_delete = any(
          isinstance(entry, dict)
          and entry.get("status") == "verified"
          and not entry.get("deleted")
          for entry in entries.values()
        )
      # A claim that yields at wait_on_ingest right after this kick must
      # still delete or tag every verified entry (skip-only days: F15).
      if pending_delete or state._reclassify_retryable_skips_on_disk():
        state.begin_deleting()
        deleted = self.apply_batch_delete(tar_path)
        detail = (
          "verification_complete_pending"
          if pending_delete
          else "reclassify_upgraded_deleting"
        )
        if self.log_fn:
          self.log_fn(
            f"Day raw removal closed-raw delete kick tar={tar_norm} reason={reason or ''} detail={detail} deleted={deleted}",
            flush=True,
          )
        return "delete_reopen"
      if state.should_handoff_day_close_to_ingest():
        self.complete_handoff_to_ingest(
          tar_path,
          reason=reason or "closed_raw_unblock_waiting_on_ingest",
        )
        if self.log_fn:
          self.log_fn(
            f"Day raw removal closed-raw handoff kick tar={tar_norm} reason={reason or ''}",
            flush=True,
          )
        return "handoff"
    # H18: closed raw remaining on a claimed day must never end as pure noop.
    if self.has_closed_raw_on_disk(tar_path):
      if state.delete_phase_done():
        if state.reopen_delete_phase_if_verified_on_disk():
          return "delete_reopen"
      paths = self.paths_for_closed_raw_handoff_requeue(tar_path)
      if paths and self.on_handoff_to_ingest is not None:
        self._call_on_handoff_to_ingest(
          tar_norm,
          paths,
          reason or "closed_raw_unblock_has_closed",
          closed_raw=True,
        )
        if self.log_fn:
          self.log_fn(
            f"Day raw removal closed-raw handoff kick tar={tar_norm} reason={reason or ''} detail=has_closed_fallback",
            flush=True,
          )
        return "handoff"
      state.begin_deleting()
      if state.phase() == PHASE_DELETING:
        if self.log_fn:
          self.log_fn(
            f"Day raw removal closed-raw delete kick tar={tar_norm} reason={reason or ''} detail=has_closed_fallback",
            flush=True,
          )
        return "delete_reopen"
      self.start_async_verify(tar_path)
      if self.log_fn:
        self.log_fn(
          f"Day raw removal closed-raw verify kick tar={tar_norm} reason={reason or ''} detail=has_closed_fallback",
          flush=True,
        )
      return "verify"
    return "noop"

  def requeue_closed_raw_paths_for_ingest(
    self,
    tar_path: str,
    *,
    reason: str,
    paths: list[str] | None = None,
  ) -> list[str]:
    """
    Requeue handoff-eligible closed raw; kick delete/verify when manifest.

      blocks.

    Args:
      tar_path (str): String for tar path.
      reason (str): String for reason.
      paths (Optional[List[str]]): Paths, or None when absent.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> requeue_closed_raw_paths_for_ingest(0)  # doctest: +SKIP
    """
    self._last_closed_raw_kick_action = None
    if not self.enabled or self.on_handoff_to_ingest is None:
      return []
    tar_norm = os.path.normpath(tar_path)
    if paths is None:
      paths = self.paths_for_closed_raw_handoff_requeue(tar_path)
    else:
      normalized: list[str] = []
      seen: set[str] = set()
      for path in paths:
        path_norm = os.path.normpath(str(path or ""))
        if not path_norm or path_norm in seen:
          continue
        if not os.path.isfile(path_norm):
          continue
        if self._closed_raw_path_is_quarantine_skip(path_norm):
          continue
        seen.add(path_norm)
        normalized.append(path_norm)
      paths = normalized
    if paths:
      if not self._call_on_handoff_to_ingest(
        tar_norm,
        paths,
        reason,
        closed_raw=True,
      ):
        return []
      return paths
    kick_action = self.kick_closed_raw_unblock(tar_path, reason=reason)
    self._last_closed_raw_kick_action = kick_action
    return []

  def kick_closed_raw_paths_to_ingest(
    self,
    tar_path: str,
    *,
    reason: str = "",
  ) -> list[str]:
    """
    Enqueue closed-raw paths for ingest without verify-handoff gating.

    Used by H17 day_close ``wait_on_ingest`` yield when
    ``complete_handoff_to_ingest`` returns empty because
    ``should_handoff_day_close_to_ingest`` is false.

    Args:
      tar_path (str): Daily ``.tar`` path.
      reason (str): Handoff reason token for the callback.

    Returns:
      List[str]: Paths passed to ``on_handoff_to_ingest`` (may be empty).

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> handed = []
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ...   on_handoff_to_ingest=lambda tar, paths, why: handed.append(
      ...     (paths, why)
      ...   ),
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.kick_closed_raw_paths_to_ingest(tar) == [raw]
      True
      >>> handed == [([raw], "day_close_wait_on_ingest")]
      True
      >>> shutil.rmtree(d)
    """
    return self.requeue_closed_raw_paths_for_ingest(
      tar_path,
      reason=reason or "day_close_wait_on_ingest",
    )

  def _call_on_handoff_to_ingest(
    self,
    tar_norm: str,
    paths: list[str],
    reason: str,
    *,
    closed_raw: bool = False,
  ) -> bool:
    """
    Invoke ``on_handoff_to_ingest`` and swallow callback exceptions.

    Returns True when the callback is unwired or finishes. Returns False
    only when a wired callback raises.

    Args:
      tar_norm (str): Normalized daily tar path.
      paths (List[str]): Closed-raw paths to pass to the callback.
      reason (str): Handoff reason token.
      closed_raw (bool): When True, log the closed-raw failed-callback token.

    Returns:
      bool: False only when the wired callback raised.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> handed = []
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=print,
      ...   get_quarantine_skip_paths=set,
      ...   on_handoff_to_ingest=lambda tar, paths, why: handed.append(paths),
      ... )
      >>> coord._call_on_handoff_to_ingest(
      ...   "/a/2026-01-02.tar", ["/r/c001/1767355200"], "kick"
      ... )
      True
      >>> handed
      [['/r/c001/1767355200']]
      >>> coord.on_handoff_to_ingest = lambda tar, paths, why: 1 / 0
      >>> coord._call_on_handoff_to_ingest(
      ...   "/a/2026-01-02.tar", ["/r/c001/1767355200"], "kick", closed_raw=True
      ... )
      Day raw removal closed-raw handoff callback failed tar=/a/2026-01-02.tar
      False
      >>> shutil.rmtree(d)
    """
    if self.on_handoff_to_ingest is None or not paths:
      return True
    try:
      self.on_handoff_to_ingest(tar_norm, paths, reason)
    except Exception:
      if self.log_fn:
        token = (
          "Day raw removal closed-raw handoff callback failed tar=%s"
          if closed_raw
          else "Day raw removal handoff callback failed tar=%s"
        )
        self.log_fn(token % tar_norm, flush=True)
      return False
    return True

  def complete_handoff_to_ingest(
    self,
    tar_path: str,
    *,
    reason: str = "",
  ) -> list[str]:
    """
    Finalize handoff state and invoke ``on_handoff_to_ingest`` when wired.

    Args:
      tar_path (str): String for tar path.
      reason (str): String for reason.

    Returns:
      List[str]: List[str] produced by this call.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> handed = []
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ...   on_handoff_to_ingest=lambda tar, paths, why: handed.append(why),
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.complete_handoff_to_ingest(tar, reason="verify_done")
      []
      >>> st = coord._get_or_create_day(tar)
      >>> st._record_entry(
      ...   raw, "z", "skipped_not_head_tail_ingested", "not_head_tail_ingested"
      ... )
      >>> st._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
      >>> coord.complete_handoff_to_ingest(tar, reason="verify_done") == [raw]
      True
      >>> handed, st.phase()
      (['verify_done'], 'verification_complete')
      >>> shutil.rmtree(d)
    """
    state = self._get_or_create_day(tar_path)
    if not state.should_handoff_day_close_to_ingest():
      return []
    paths = state.complete_handoff_to_ingest()
    if not paths:
      return []
    tar_norm = os.path.normpath(tar_path)
    self._call_on_handoff_to_ingest(tar_norm, paths, reason)
    return paths

  def _try_handoff_to_ingest(self, tar_path: str, *, reason: str) -> bool:
    """
    Internal helper to handle try handoff to ingest.

    Args:
      tar_path (str): String for tar path.
      reason (str): String for reason.

    Returns:
      bool: True or False for this check.

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> raw = os.path.join(d, "c001.cluster", "1767355200")
      >>> os.makedirs(os.path.dirname(raw))
      >>> open(raw, "w").close()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> st = coord._get_or_create_day(tar)
      >>> st._record_entry(
      ...   raw, "z", "skipped_not_head_tail_ingested", "not_head_tail_ingested"
      ... )
      >>> st._manifest["phase"] = PHASE_VERIFICATION_COMPLETE
      >>> coord._try_handoff_to_ingest(tar, reason="verify_done")
      False
      >>> coord.on_handoff_to_ingest = lambda tar, paths, why: None
      >>> coord._try_handoff_to_ingest(tar, reason="verify_done")
      True
      >>> shutil.rmtree(d)
    """
    if not self.enabled or self.on_handoff_to_ingest is None:
      return False
    paths = self.complete_handoff_to_ingest(tar_path, reason=reason)
    return bool(paths)

  def _verify_pipeline_body(self, state: _DayRawRemovalState) -> None:
    """
    Internal helper to handle verify pipeline body.

    Args:
      state (_DayRawRemovalState): State.

    Returns:
      None

    Examples:
      >>> DayRawRemovalCoordinator()._verify_pipeline_body(
      ...   None
      ... )  # doctest: +SKIP
    """
    close_old_connections()
    if state.delete_phase_done():
      if state._needs_retry_after_ingest():
        state._reset_for_reverify()
      else:
        return
    if shutdown_requested[0]:
      return
    if not state.verification_complete():
      state._verify_body()
    if shutdown_requested[0]:
      return
    if not state.verification_complete():
      return
    self._try_handoff_to_ingest(
      state.tar_path,
      reason="verify_pipeline_complete",
    )

  def _submit_async_verify(self, state: _DayRawRemovalState) -> None:
    """
    Internal helper to handle submit async verify.

    Args:
      state (_DayRawRemovalState): State.

    Returns:
      None

    Examples:
      >>> DayRawRemovalCoordinator()._submit_async_verify(
      ...   None
      ... )  # doctest: +SKIP
    """
    if state._pipeline_future is not None and not state._pipeline_future.done():
      return
    state._pipeline_future = self._session_executor.submit(
      self._verify_pipeline_body,
      state,
    )

  def start_async_verify(
    self,
    tar_path: str,
    *,
    sealed_members: Any | None = None,
  ) -> None:
    """
    Run verify for one calendar day on a background thread (production path).

    Args:
      tar_path (str): String for tar path.
      sealed_members (Any | None): One of ``Any``, ``None``.

    Returns:
      None

    Examples:
      An empty day verifies on the background thread with nothing to record:

      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=None,
      ...   get_quarantine_skip_paths=set,
      ... )
      >>> tar = os.path.join(d, "2026-01-02.tar")
      >>> coord.start_async_verify(tar)
      >>> coord.shutdown(wait=True)
      >>> coord.phase(tar)
      'verification_complete'
      >>> shutil.rmtree(d)
    """
    if not self.enabled:
      return
    state = self._get_or_create_day(tar_path)
    state._verify_sealed_members = (
      dict(sealed_members) if sealed_members is not None else None
    )
    if state.delete_phase_done():
      if state._needs_retry_after_ingest():
        state._reset_for_reverify()
      else:
        return
    if state.verification_complete():
      return
    self._submit_async_verify(state)

  def _notify_delete_complete(self, tar_path: str) -> None:
    """
    Internal helper to handle notify delete complete.

    Args:
      tar_path (str): String for tar path.

    Returns:
      None

    Examples:
      >>> import shutil, tempfile
      >>> d = tempfile.mkdtemp()
      >>> done = []
      >>> coord = DayRawRemovalCoordinator(
      ...   archive_data_dir=d,
      ...   host_name_ext="cluster",
      ...   tgz_archive_dir=d,
      ...   log_fn=print,
      ...   get_quarantine_skip_paths=set,
      ...   on_pipeline_complete=done.append,
      ... )
      >>> coord._notify_delete_complete("/a/2026-01-02.tar")
      >>> done
      ['/a/2026-01-02.tar']
      >>> coord.on_pipeline_complete = lambda tar: 1 / 0
      >>> coord._notify_delete_complete("/a/2026-01-02.tar")
      Day raw removal on_complete failed tar=/a/2026-01-02.tar
      >>> shutil.rmtree(d)
    """
    if self.on_pipeline_complete is None:
      return
    try:
      self.on_pipeline_complete(tar_path)
    except Exception:
      if self.log_fn:
        self.log_fn(
          f"Day raw removal on_complete failed tar={tar_path}",
          flush=True,
        )

  def begin_deleting(self, tar_path: str) -> None:
    """
    Begin deleting.

    Args:
      tar_path (str): String for tar path.

    Returns:
      None

    Examples:
      >>> DayRawRemovalCoordinator().begin_deleting("x")  # doctest: +SKIP
    """
    self._get_or_create_day(tar_path).begin_deleting()

  def apply_batch_delete(self, tar_path: str) -> int:
    """
    Apply the batch delete.

    Args:
      tar_path (str): String for tar path.

    Returns:
      int: int produced by this call.

    Examples:
      >>> DayRawRemovalCoordinator().apply_batch_delete("x")  # doctest: +SKIP
    """
    state = self._get_or_create_day(tar_path)
    # One closed_raw census for reclassify + delete completion + handoff.
    state._begin_closed_raw_pass_memo()
    try:
      # 02 sticky: phase=done + verified-not-deleted no-ops without reopen.
      if state.needs_reopen_for_verified_pending():
        state.reopen_delete_phase_if_verified_on_disk()
      # Branch C: reclassify under deleting/verification_complete before delete or
      # handoff so post-ingest upgrades are not skipped (F15 keeps phase=deleting).
      upgraded = state._reclassify_retryable_skips_on_disk()
      if upgraded and self.log_fn:
        self.log_fn(
          f"Day raw removal reclassify before batch_delete tar={tar_path} upgraded={upgraded}",
          flush=True,
        )
      deleted = state.apply_batch_delete()
      if state.should_handoff_day_close_to_ingest():
        self.complete_handoff_to_ingest(
          tar_path,
          reason="batch_delete_waiting_on_ingest",
        )
      elif state.delete_phase_done():
        self._notify_delete_complete(tar_path)
      elif state.phase() == PHASE_VERIFYING:
        self.start_async_verify(tar_path)
      return deleted
    finally:
      state._clear_closed_raw_pass_memo()

  def shutdown(self, wait: bool = True) -> None:
    """
    Shut down this object and release resources.

    Args:
      wait (bool): Boolean flag for wait.

    Returns:
      None

    Examples:
      >>> DayRawRemovalCoordinator().shutdown(True)  # doctest: +SKIP
    """
    if wait:
      with self._days_lock:
        states = list(self._days.values())
      for state in states:
        future = state._pipeline_future
        if future is not None:
          with contextlib.suppress(Exception):
            future.result(timeout=30.0)
    self._session_executor.shutdown(wait=wait)

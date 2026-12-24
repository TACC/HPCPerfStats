"""
Persisted member map of each sealed daily archive (T0 "is it in the zst").

Destructive archive gates (raw delete, corrupt-tar restore, tar drop) must
prove that another copy of the bytes exists **now** without streaming a
multi-GB ``.tar.zst`` per decision. ``atomic_seal_tar_to_zst`` already knows
the member map of the tar it just compressed; after ``zstd -t`` passes it
persists that map here, keyed by the sealed file's identity
``(inode, size, mtime_ns)``. A lookup is one ``stat`` plus a cached dict:
when the live identity differs from the recorded one (or no map exists) the
map is invalid, the caller **defers**, and one background rebuild streams the
sealed bytes once (check-cost tier T2, never on a delete or claim path).

Maps live beside the daily archives in ``{daily_dir}/.sync_timedb_sealed_
members/<day>.json``. They are self-validating by identity, so a persistence
contract reset does not need to remove them.

Raw coverage (DL-3, ``raw_member_coverage``) is equal size, or a larger
archived copy of the same member key whose first ``raw_size`` bytes have the
raw file's sha256. That prefix result lives in a bounded in-process LRU keyed
by (archive identity, member key, raw identity); the background rebuild worker
fills it under a seal slot, one archive pass per batch, never on a caller's
path. Until then the raw is not covered (``dl3_prefix_pending``). A raw whose
larger copy fails the proof is archived as a preservation copy
``<name>.vN`` (``preserved_copy_name``), which then covers it at its exact
size.

Attributes:
  SEALED_MEMBER_MAP_DIRNAME: Directory (under the daily archive dir) that
    holds one JSON map per sealed day.
  SEALED_MEMBER_MAP_KIND: Persistence kind used for load/save envelopes.
  _CACHE: Process-local cache ``map_path -> (identity, members)``.
  _CACHE_LOCK: Guards ``_CACHE`` and ``_PREFIX_CACHE``.
  _CACHE_MAX: Maximum cached day maps (oldest evicted first).
  _RATIO_CACHE: ``map_path -> (mtime_ns, zst/tar ratio)`` for
    ``site_zst_tar_ratio``, pruned to the maps on disk each call.
  _REBUILD_EXECUTOR: Lazily started daemon worker thread for T2 rebuilds and
    DL-3 prefix checks.
  _REBUILD_QUEUE: Pending worker items ``(kind, normalized archive path)``,
    kind ``rebuild`` or ``prefix``.
  _REBUILD_LOCK: Guards the executor, ``_REBUILD_PENDING`` and
    ``_PREFIX_REQUESTS``.
  _REBUILD_PENDING: Worker items queued or running (deduplicated).
  _INTEGRITY_LOCK: Guards ``_INTEGRITY_SNAPSHOT``.
  _INTEGRITY_SNAPSHOT: ``(ok, failed, unchecked, oldest_check_age_s at
    taken_at, taken_at)`` from the last integrity sweep call, or None.
  COVERED: ``raw_member_coverage`` result: an archive copy holds the raw.
  NOT_COVERED: ``raw_member_coverage`` result: no copy proven (keep the raw,
    append it).
  DL3_PREFIX_PENDING: ``raw_member_coverage`` result and ``delete_deferred``
    tag: a larger archived copy exists and its prefix is not proven yet.
  PREFIX_MISMATCH: ``raw_member_coverage`` result: the worker proved the
    larger copy does not start with the raw; the append archives the raw as
    a preservation copy (``preserved_copy_name``).
  PRESERVED_COPY_SUFFIX_RE: Member-key suffix ``.vN`` (N >= 2) of a
    preservation copy: a raw kept beside a larger copy of its key whose
    prefix differs. Shared by the writer, the coverage lookup and the
    sealed-archive ingest skip.
  _PREFIX_UNREADABLE: Cached prefix result: the archive could not be read
    (not covered, no preservation copy).
  _PREFIX_MATCH: Cached prefix result: the larger copy starts with the raw.
  _PREFIX_MISMATCH: Cached prefix result: it does not, or it was unreadable.
  _PREFIX_CACHE: LRU ``(archive identity, member key, raw identity) -> result``.
  _PREFIX_CACHE_MAX: Entries kept in ``_PREFIX_CACHE``.
  _PREFIX_REQUESTS: ``archive path -> {(member key, raw path): raw identity}``
    waiting for the worker.
  _PREFIX_SLOT_RETRY_S: Seconds the worker waits after finding every seal slot
    busy before it tries a requeued prefix pass again.
  _PREFIX_MISMATCH_LOG_STATE: Rate-limit state of the mismatch WARNING, keyed
    by archive day.
  _PREFIX_MISMATCH_LOG_INTERVAL_S: Seconds between two mismatch WARNINGs for
    one day.
  SEALED_INTEGRITY_CENSUS_BASENAME: A18 census file in the daily directory.
  SEALED_INTEGRITY_FAILED_RECHECK_S: Age after which the sweep checks a
    ``failed`` day again although its ``.tar.zst`` identity is unchanged, so
    a false failure clears by itself and a real one is re-confirmed.
  SEALED_INTEGRITY_INCONCLUSIVE_RETRY_S: Seconds a day whose check was
    inconclusive goes behind every other due day, and the interval of its
    rate-limited WARN.
  _INTEGRITY_INCONCLUSIVE: ``sealed path -> monotonic time`` of the last
    inconclusive check (process-local; the census is not written).
  _INTEGRITY_INCONCLUSIVE_LOG_STATE: Rate-limit state of the inconclusive
    WARN, keyed by day.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import statistics
import threading
import time
from collections import OrderedDict
from typing import Any

from hpcperfstats.dbload.lib.print_utils import log_print
from hpcperfstats.dbload.lib.sync_timedb_negative_states import (
  action_required_tag,
  stderr_reports_environment_error,
)
from hpcperfstats.dbload.lib.sync_timedb_persistence import (
  load_persistence_document,
  save_persistence_document,
)

SEALED_MEMBER_MAP_DIRNAME = ".sync_timedb_sealed_members"
SEALED_MEMBER_MAP_KIND = "sealed_member_map"

_CACHE: OrderedDict[str, tuple[dict[str, int], dict[str, int]]] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 8
_RATIO_CACHE: dict[str, tuple[int, float | None]] = {}
_REBUILD_EXECUTOR: threading.Thread | None = None
_REBUILD_QUEUE: queue.Queue[tuple[str, str]] = queue.Queue()
_REBUILD_LOCK = threading.Lock()
_REBUILD_PENDING: set[tuple[str, str]] = set()
_INTEGRITY_LOCK = threading.Lock()
_INTEGRITY_SNAPSHOT: tuple[int, int, int, float | None, float] | None = None

COVERED = "covered"
NOT_COVERED = "not_covered"
DL3_PREFIX_PENDING = "dl3_prefix_pending"
PREFIX_MISMATCH = "prefix_mismatch"
PRESERVED_COPY_SUFFIX_RE = re.compile(r"\.v(?:[2-9]|[1-9][0-9]+)$")
_PREFIX_MATCH = "match"
_PREFIX_MISMATCH = "mismatch"
_PREFIX_UNREADABLE = "unreadable"
_PREFIX_CACHE: OrderedDict[tuple[Any, str, Any], str] = OrderedDict()
_PREFIX_CACHE_MAX = 65536
_PREFIX_REQUESTS: dict[str, dict[tuple[str, str], Any]] = {}
_PREFIX_SLOT_RETRY_S = 5.0
_PREFIX_MISMATCH_LOG_STATE: dict[str, list[float]] = {}
_PREFIX_MISMATCH_LOG_INTERVAL_S = 86400.0


def archive_identity(path: str) -> dict[str, int] | None:
  """
  Return the on-disk identity ``{ino, size, mtime_ns}`` of an archive file.

  The identity changes on any rewrite (``os.replace`` gives a new inode) and on
  any in-place append (size and mtime), so equality proves the bytes a check
  saw are the bytes on disk now.

  Args:
    path (str): Archive path (open ``.tar`` or sealed ``.tar.zst``/``.gz``).

  Returns:
    dict[str, int] | None: Identity mapping, or None when the file is absent.

  Examples:
    >>> archive_identity("/nonexistent/2026-01-01.tar.zst") is None
    True
  """
  try:
    st = os.stat(path)
  except OSError:
    return None
  return {
    "ino": int(st.st_ino),
    "size": int(st.st_size),
    "mtime_ns": int(st.st_mtime_ns),
  }


def sealed_member_map_path(sealed_path: str) -> str:
  """
  Return the JSON map path for one sealed daily archive.

  Args:
    sealed_path (str): ``YYYY-MM-DD.tar.zst`` (or legacy ``.tar.gz``) path.

  Returns:
    str: ``{dirname}/.sync_timedb_sealed_members/YYYY-MM-DD.json``.

  Examples:
    >>> sealed_member_map_path("/a/2026-01-01.tar.zst")
    '/a/.sync_timedb_sealed_members/2026-01-01.json'
  """
  norm = os.path.normpath(str(sealed_path))
  day = os.path.basename(norm).split(".", 1)[0]
  return os.path.join(
    os.path.dirname(norm), SEALED_MEMBER_MAP_DIRNAME, f"{day}.json"
  )


def _members_sha256(members: dict[str, int]) -> str:
  """
  Return a stable digest of a member map (sorted ``name:size`` lines).

  Args:
    members (dict[str, int]): Member name to byte size.

  Returns:
    str: Hex SHA-256 digest.

  Examples:
    >>> len(_members_sha256({"a": 1}))
    64
  """
  digest = hashlib.sha256()
  for name in sorted(members):
    digest.update(f"{name}:{int(members[name])}\n".encode())
  return digest.hexdigest()


def members_by_key(members: dict[str, int]) -> dict[str, int]:
  """
  Return ``members`` keyed by member key, keeping the max size.

  Every prefix spelling of one raw file (``./hpcperfstats/archive/h/1``,
  ``hpcperfstats/archive/h/1``, another root) is one ``<node>/<epoch>``
  key (``get_tar_member_name``); the largest copy wins, as in the tar
  listings.

  Args:
    members (dict[str, int]): Member name or key to byte size, as stored.

  Returns:
    dict[str, int]: Member key to the largest size.

  Examples:
    >>> members_by_key({"./a/h/1": 2, "b/h/1": 5})
    {'h/1': 5}
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    get_tar_member_name,
  )

  out: dict[str, int] = {}
  for name, size in members.items():
    key = get_tar_member_name(str(name))
    out[key] = max(int(size), out.get(key, int(size)))
  return out


def write_sealed_member_map(
  sealed_path: str,
  members: dict[str, int],
  *,
  source: str,
  identity: dict[str, int] | None = None,
) -> bool:
  """
  Persist ``members`` as the authoritative map of ``sealed_path``.

  Call only with a map taken from the sealed bytes' own source: the tar that
  was just compressed and passed ``zstd -t`` (``source=seal``) or a complete
  stream of the sealed file (``source=rebuild``). ``identity`` should be the
  sealed file identity observed before that source was read; when it no longer
  matches the file on disk the write is skipped (the file changed underneath).

  Args:
    sealed_path (str): Sealed daily archive path.
    members (dict[str, int]): Member name to byte size.
    source (str): ``seal`` or ``rebuild`` (recorded for census).
    identity (dict[str, int] | None): Identity seen before reading
      ``members``; None reads it now (seal path, under the seal lock).

  Returns:
    bool: True when the map was written.

  Examples:
    >>> write_sealed_member_map("/nonexistent.tar.zst", {}, source="seal")
    False
  """
  live = archive_identity(sealed_path)
  if live is None or (identity is not None and identity != live):
    return False
  map_path = sealed_member_map_path(sealed_path)
  clean = members_by_key(members or {})
  payload = {
    "sealed_path": os.path.normpath(str(sealed_path)),
    "zst_identity": live,
    "entries": clean,
    "members_sha256": _members_sha256(clean),
    "source": str(source),
    "written_at": time.time(),
  }
  try:
    os.makedirs(os.path.dirname(map_path), exist_ok=True)
    save_persistence_document(map_path, SEALED_MEMBER_MAP_KIND, payload)
  except OSError as exc:
    log_print(
      f"WARN: sealed_member_map write failed path={map_path} err={exc}",
      flush=True,
    )
    return False
  with _CACHE_LOCK:
    _CACHE[map_path] = (live, clean)
    _CACHE.move_to_end(map_path)
    while len(_CACHE) > _CACHE_MAX:
      _CACHE.popitem(last=False)
  return True


def sealed_members_lookup(
  sealed_path: str,
  *,
  request_rebuild: bool = True,
) -> dict[str, int] | None:
  """
  Return the member map of ``sealed_path`` when a valid map exists (T0).

  Cost: one ``stat`` plus a cached dict (one JSON read on a cache miss).
  Never decompresses. When the map is missing, unreadable, or recorded for a
  different identity the result is None and, with ``request_rebuild``, one
  background stream rebuild is queued for that day.

  Args:
    sealed_path (str): Sealed daily archive path.
    request_rebuild (bool): Queue a background rebuild when invalid.

  Returns:
    dict[str, int] | None: Member name to size, or None when unknown.

  Examples:
    >>> sealed_members_lookup("/nonexistent.tar.zst", request_rebuild=False)
  """
  live = archive_identity(sealed_path)
  if live is None:
    return None
  map_path = sealed_member_map_path(sealed_path)
  with _CACHE_LOCK:
    cached = _CACHE.get(map_path)
    if cached is not None and cached[0] == live:
      _CACHE.move_to_end(map_path)
      return cached[1]
  doc = load_persistence_document(map_path, SEALED_MEMBER_MAP_KIND)
  members = None
  if isinstance(doc, dict) and doc.get("zst_identity") == live:
    entries = doc.get("entries")
    if isinstance(entries, dict) and doc.get("members_sha256") == (
      _members_sha256(entries)
    ):
      members = members_by_key(entries)
  if members is None:
    if request_rebuild:
      request_sealed_member_map_rebuild(sealed_path)
    return None
  with _CACHE_LOCK:
    _CACHE[map_path] = (live, members)
    _CACHE.move_to_end(map_path)
    while len(_CACHE) > _CACHE_MAX:
      _CACHE.popitem(last=False)
  return members


def _map_zst_tar_ratio(map_path: str) -> float | None:
  """
  Return the sealed size over the member byte sum recorded in one map.

  Args:
    map_path (str): ``.sync_timedb_sealed_members/<day>.json`` path.

  Returns:
    float | None: ``zst_identity.size / sum(entries)``, or None when the map
    does not load or holds no bytes.

  Examples:
    >>> _map_zst_tar_ratio("/nonexistent.json") is None
    True
  """
  doc = load_persistence_document(map_path, SEALED_MEMBER_MAP_KIND)
  if not isinstance(doc, dict):
    return None
  entries = doc.get("entries")
  identity = doc.get("zst_identity")
  try:
    total = sum(int(v) for v in entries.values())
    zst = int(identity["size"])
  except AttributeError, KeyError, TypeError, ValueError:
    return None
  return zst / total if zst > 0 and total > 0 else None


def site_zst_tar_ratio(daily_dir: str) -> float | None:
  """
  Return the median zst/tar byte ratio of the site's own sealed maps (T0).

  Each map records the sealed file size and the member bytes it was sealed
  from; a map is read once per mtime and the ratio cached.

  Args:
    daily_dir (str): Daily archive directory.

  Returns:
    float | None: Median ratio, or None when no map has one.

  Examples:
    >>> site_zst_tar_ratio("/nonexistent") is None
    True
  """
  root = os.path.join(str(daily_dir), SEALED_MEMBER_MAP_DIRNAME)
  try:
    names = sorted(n for n in os.listdir(root) if n.endswith(".json"))
  except OSError:
    return None
  with _CACHE_LOCK:
    old = dict(_RATIO_CACHE)
  fresh: dict[str, tuple[int, float | None]] = {}
  for name in names:
    path = os.path.join(root, name)
    try:
      mtime = os.stat(path).st_mtime_ns
    except OSError:
      continue
    cached = old.get(path)
    fresh[path] = (
      cached
      if cached is not None and cached[0] == mtime
      else (mtime, _map_zst_tar_ratio(path))
    )
  with _CACHE_LOCK:
    _RATIO_CACHE.clear()
    _RATIO_CACHE.update(fresh)
  ratios = [r for _m, r in fresh.values() if r is not None]
  return statistics.median(ratios) if ratios else None


def sealed_member_map_source(sealed_path: str) -> str | None:
  """
  Return the ``source`` of the valid map of ``sealed_path``, or None (T0).

  ``gz_merge`` marks a zst written by the legacy gz union merge: a kept tar
  beside it that is a subset of the map is the stale tar an interrupted
  merge left (``migrate_legacy_gz`` case c), not an open tar.

  Args:
    sealed_path (str): Sealed daily archive path.

  Returns:
    str | None: ``seal``, ``rebuild``, ``gz_convert``, ``gz_merge`` or
    ``gz_drop``; None when no map is valid for the live identity.

  Examples:
    >>> sealed_member_map_source("/nonexistent.tar.zst") is None
    True
  """
  live = archive_identity(sealed_path)
  if live is None:
    return None
  doc = load_persistence_document(
    sealed_member_map_path(sealed_path), SEALED_MEMBER_MAP_KIND
  )
  if not isinstance(doc, dict) or doc.get("zst_identity") != live:
    return None
  source = doc.get("source")
  return str(source) if source else None


def _file_identity(path: str) -> tuple[int, int, int, int] | None:
  """
  Return ``(st_dev, st_ino, st_size, st_mtime_ns)`` of ``path`` (one stat).

  Args:
    path (str): File path.

  Returns:
    tuple[int, int, int, int] | None: Identity, or None when absent.

  Examples:
    >>> _file_identity("/nonexistent/1") is None
    True
  """
  try:
    st = os.stat(path)
  except OSError:
    return None
  return (int(st.st_dev), int(st.st_ino), int(st.st_size), int(st.st_mtime_ns))


def raw_member_coverage(
  raw_path: str,
  archived_size: int | None,
  archive_path: str | None = None,
) -> str:
  """
  Return whether an archived copy of ``raw_path`` holds the raw (DL-3, T0).

  Equal size covers. A larger archived copy under the same
  member key covers only when the cached prefix check proved that its first
  ``raw_size`` bytes have the raw file's sha256; a smaller copy never
  covers. A cache miss queues one prefix request for the background worker
  and answers ``DL3_PREFIX_PENDING``; a cached mismatch logs ``WARNING dl3
  prefix mismatch`` (once per day, rate limited) and answers ``NOT_COVERED``.
  Cost on the caller's path: two ``stat`` calls and a dict lookup.

  Args:
    raw_path (str): Closed raw stats file.
    archived_size (int | None): Size of the archive's copy of the raw's
      member key (largest copy), or None when the archive lacks the key.
    archive_path (str | None): Archive that holds that copy (open ``.tar``,
      ``.tar.zst`` or ``.tar.gz``); None allows equal size only.

  Returns:
    str: ``COVERED``, ``NOT_COVERED``, ``DL3_PREFIX_PENDING`` or
    ``PREFIX_MISMATCH``.

  Examples:
    >>> raw_member_coverage("/nonexistent/1", 3)
    'not_covered'
  """
  if archived_size is None:
    return NOT_COVERED
  raw_id = _file_identity(raw_path)
  if raw_id is None:
    return NOT_COVERED
  if raw_id[2] == int(archived_size):
    return COVERED
  if raw_id[2] > int(archived_size) or archive_path is None:
    return NOT_COVERED
  archive_id = _file_identity(archive_path)
  if archive_id is None:
    return NOT_COVERED
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    get_tar_member_name,
  )

  key = get_tar_member_name(str(raw_path))
  cache_key = (archive_id, key, raw_id)
  with _CACHE_LOCK:
    result = _PREFIX_CACHE.get(cache_key)
    if result is not None:
      _PREFIX_CACHE.move_to_end(cache_key)
  if result == _PREFIX_MATCH:
    return COVERED
  if result == _PREFIX_MISMATCH:
    _log_prefix_mismatch(archive_path, key, raw_path)
    return PREFIX_MISMATCH
  if result == _PREFIX_UNREADABLE:
    return NOT_COVERED
  _request_prefix_check(archive_path, key, raw_path, raw_id)
  return DL3_PREFIX_PENDING


def _log_prefix_mismatch(archive_path: str, key: str, raw_path: str) -> None:
  """
  Log ``WARNING dl3 prefix mismatch`` once per archive day, rate limited.

  Args:
    archive_path (str): Archive whose larger copy does not start with the
      raw.
    key (str): Member key.
    raw_path (str): Raw stats file kept on disk.

  Returns:
    None

  Examples:
    >>> _log_prefix_mismatch("/d/2026-01-01.tar", "h/1", "/a/h/1")
    ... # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _log_once_per_key,
  )

  day = os.path.basename(os.path.normpath(str(archive_path))).split(".", 1)[0]
  _log_once_per_key(
    _PREFIX_MISMATCH_LOG_STATE,
    day,
    f"WARNING dl3 prefix mismatch day={day} raw={raw_path} member={key} "
    f"archive={archive_path} (raw archived as a .vN copy)",
    interval_s=_PREFIX_MISMATCH_LOG_INTERVAL_S,
    log_fn=log_print,
  )


def _preserved_copy_keys(members: dict[str, int], key: str) -> list[str]:
  """
  Return the preservation-copy keys ``<key>.v2``, ``<key>.v3`` ... present.

  The writer always takes the next free suffix, so the run is contiguous.

  Args:
    members (dict[str, int]): Member key to size.
    key (str): Raw member key.

  Returns:
    list[str]: Present suffixed keys in order.

  Examples:
    >>> _preserved_copy_keys({"h/1": 5, "h/1.v2": 3}, "h/1")
    ['h/1.v2']
  """
  out: list[str] = []
  n = 2
  while f"{key}.v{n}" in members:
    out.append(f"{key}.v{n}")
    n += 1
  return out


def raw_coverage_in_members(
  raw_path: str,
  members: dict[str, int],
  archive_path: str | None = None,
) -> str:
  """
  Return the DL-3 coverage of ``raw_path`` by a member map.

  A preservation copy (``<key>.vN``) of the raw's exact size covers it;
  otherwise ``raw_member_coverage`` decides from the ``<key>`` copy (same
  size, or larger with a proven prefix).

  Args:
    raw_path (str): Closed raw stats file.
    members (dict[str, int]): Member key to size (sealed map or open-tar
      listing).
    archive_path (str | None): Archive the map describes; None allows equal
      size only.

  Returns:
    str: ``COVERED``, ``NOT_COVERED``, ``DL3_PREFIX_PENDING`` or
    ``PREFIX_MISMATCH``.

  Examples:
    >>> raw_coverage_in_members("/nonexistent/1", {"nonexistent/1": 3})
    'not_covered'
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    get_tar_member_name,
  )

  key = get_tar_member_name(str(raw_path))
  copies = _preserved_copy_keys(members, key)
  if copies:
    raw_id = _file_identity(raw_path)
    if raw_id is not None and any(members[k] == raw_id[2] for k in copies):
      return COVERED
  return raw_member_coverage(raw_path, members.get(key), archive_path)


def raw_path_in_sealed_members(
  raw_path: str,
  members: dict[str, int],
  archive_path: str | None = None,
) -> bool:
  """
  Return True when an archive copy in ``members`` covers ``raw_path``.

  Coverage is ``raw_coverage_in_members``: an exact-size preservation copy,
  the same size, or a larger copy whose prefix the worker proved; pending or
  mismatch is not covered.

  Args:
    raw_path (str): Raw stats file on disk.
    members (dict[str, int]): Member map (sealed map or open-tar listing).
    archive_path (str | None): Archive the map describes; None allows equal
      size only.

  Returns:
    bool: True when covered; False when absent, smaller, unproven, or the
    raw file cannot be stat'ed.

  Examples:
    >>> raw_path_in_sealed_members("/nonexistent/1", {"nonexistent/1": 3})
    False
  """
  return raw_coverage_in_members(raw_path, members, archive_path) == COVERED


def preserved_copy_name(raw_path: str, members: dict[str, int]) -> str:
  """
  Return the stored member name for a preservation copy of ``raw_path``.

  The raw's absolute path (the name the clone writer stores) plus the next
  free ``.vN`` suffix of its member key in ``members``, starting at
  ``.v2``.

  Args:
    raw_path (str): Raw stats file.
    members (dict[str, int]): Member key to size of the target archive.

  Returns:
    str: Stored tar member name, for example ``<abs path>.v2``.

  Examples:
    >>> preserved_copy_name("/a/h/1", {"h/1": 5})
    'a/h/1.v2'
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    get_tar_member_name,
  )

  key = get_tar_member_name(str(raw_path))
  n = 2 + len(_preserved_copy_keys(members, key))
  return f"{os.path.abspath(str(raw_path)).lstrip('/')}.v{n}"


def preserved_copy_names(
  raw_paths: list[str],
  members: dict[str, int],
  archive_path: str | None,
) -> dict[str, str]:
  """
  Return ``raw path -> stored name`` for the raws to archive as copies.

  A raw whose larger ``<key>`` copy failed the prefix proof
  (``PREFIX_MISMATCH``) is appended as ``<name>.vN`` so both versions are
  kept; every other raw keeps its own name.

  Args:
    raw_paths (list[str]): Raws about to be appended.
    members (dict[str, int]): Member key to size of the target archive.
    archive_path (str | None): Archive ``members`` describes.

  Returns:
    dict[str, str]: Stored names for the preservation copies only.

  Examples:
    >>> preserved_copy_names([], {}, None)
    {}
  """
  return {
    path: preserved_copy_name(path, members)
    for path in raw_paths
    if raw_coverage_in_members(path, members, archive_path) == PREFIX_MISMATCH
  }


def rebuild_sealed_member_map_sync(sealed_path: str) -> bool:
  """
  Stream ``sealed_path`` once and persist its member map (T2, background).

  The sealed identity is read before the stream and must still match after
  it, so a reseal racing the stream cannot be recorded under the new file.

  Args:
    sealed_path (str): Sealed daily archive path.

  Returns:
    bool: True when a complete readable stream produced a persisted map.

  Examples:
    >>> rebuild_sealed_member_map_sync("/nonexistent.tar.zst")
    False
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    _scan_compressed_archive_members_and_readable,
  )

  before = archive_identity(sealed_path)
  if before is None:
    return False
  started = time.monotonic()
  try:
    readable, members = _scan_compressed_archive_members_and_readable(
      sealed_path
    )
  except (OSError, RuntimeError, TimeoutError) as exc:
    log_print(
      f"WARN: sealed_member_map rebuild failed path={sealed_path} err={exc}",
      flush=True,
    )
    return False
  if not readable:
    log_print(
      f"WARN: sealed_member_map rebuild skipped unreadable path={sealed_path}",
      flush=True,
    )
    return False
  ok = write_sealed_member_map(
    sealed_path, dict(members), source="rebuild", identity=before
  )
  log_print(
    f"INFO: sealed_member_map rebuild path={sealed_path} ok={ok} "
    f"members={len(members)} gate=sealed_map_rebuild tier=T2 "
    f"elapsed_s={time.monotonic() - started:.1f}",
    flush=True,
  )
  return ok


def request_sealed_member_map_rebuild(sealed_path: str) -> bool:
  """
  Queue one background rebuild for ``sealed_path`` (deduplicated per path).

  Rebuilds run one at a time on a dedicated thread so the full-stream cost
  never lands on a delete, claim, or ingest path.

  Args:
    sealed_path (str): Sealed daily archive path.

  Returns:
    bool: True when a new rebuild was queued; False when one is pending.

  Examples:
    >>> request_sealed_member_map_rebuild(
    ...   "/nonexistent.tar.zst"
    ... )  # doctest: +SKIP
    True
  """
  return _enqueue_worker_item(("rebuild", os.path.normpath(str(sealed_path))))


def _request_prefix_check(
  archive_path: str, key: str, raw_path: str, raw_id: Any
) -> None:
  """
  Record one prefix request and queue its archive's worker pass.

  Requests for one archive collect in ``_PREFIX_REQUESTS`` and are served by
  a single pass, so N raw files of a day cost one archive read.

  Args:
    archive_path (str): Archive holding the larger copy.
    key (str): Member key.
    raw_path (str): Raw stats file.
    raw_id (Any): Raw identity the caller saw.

  Returns:
    None

  Examples:
    >>> _request_prefix_check("/d/x.tar", "h/1", "/a/h/1", None)
    ... # doctest: +SKIP
  """
  norm = os.path.normpath(str(archive_path))
  with _REBUILD_LOCK:
    _PREFIX_REQUESTS.setdefault(norm, {})[(key, str(raw_path))] = raw_id
  _enqueue_worker_item(("prefix", norm))


def _enqueue_worker_item(item: tuple[str, str]) -> bool:
  """
  Queue ``item`` for the worker unless it is already queued or running.

  Args:
    item (tuple[str, str]): ``(kind, normalized archive path)``.

  Returns:
    bool: True when newly queued.

  Examples:
    >>> _enqueue_worker_item(("rebuild", "/nonexistent.tar.zst"))
    ... # doctest: +SKIP
    True
  """
  with _REBUILD_LOCK:
    if item in _REBUILD_PENDING:
      return False
    _REBUILD_PENDING.add(item)
    _REBUILD_QUEUE.put(item)
  _start_worker()
  return True


def _start_worker() -> None:
  """
  Start the daemon worker thread when it is not running.

  Returns:
    None

  Examples:
    >>> _start_worker()  # doctest: +SKIP
  """
  global _REBUILD_EXECUTOR
  with _REBUILD_LOCK:
    if _REBUILD_EXECUTOR is None or not _REBUILD_EXECUTOR.is_alive():
      # Daemon thread: a T2 stream must never hold up process shutdown.
      _REBUILD_EXECUTOR = threading.Thread(
        target=_rebuild_worker, name="sealed-map-rebuild", daemon=True
      )
      _REBUILD_EXECUTOR.start()


def _serve_prefix_requests(
  archive_path: str, requests: dict[tuple[str, str], Any]
) -> None:
  """
  Prove or refute every queued prefix request of one archive in one pass.

  Hashes each requested raw file (identity checked before and after), then
  streams the archive once for the first ``raw_size`` bytes of the largest
  copy of each requested key (``stream_member_prefix_digests``: seeks in an
  uncompressed tar, one decompress of a sealed archive). Results are cached
  under the archive identity seen before the stream; an archive that changed
  during the pass caches nothing (the next caller asks again). A read
  failure caches ``unreadable`` (not covered, no preservation copy), so a
  broken archive costs one read per identity and its raw is kept.

  Args:
    archive_path (str): Normalized archive path.
    requests (dict[tuple[str, str], Any]): ``(member key, raw path) -> raw
      identity`` taken from ``_PREFIX_REQUESTS``.

  Returns:
    None

  Examples:
    >>> _serve_prefix_requests("/nonexistent/2026-01-01.tar", {})
  """
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  before = _file_identity(archive_path)
  if before is None or not requests:
    return
  raw_sha: dict[tuple[str, str], tuple[Any, str]] = {}
  wanted: dict[str, set[int]] = {}
  for (key, raw), raw_id in requests.items():
    digest = _sha256_file(raw)
    if digest is None or _file_identity(raw) != raw_id:
      continue
    raw_sha[(key, raw)] = (raw_id, digest)
    wanted.setdefault(key, set()).add(int(raw_id[2]))
  started = time.monotonic()
  try:
    prefixes = ah.stream_member_prefix_digests(archive_path, wanted)
  except Exception as exc:
    log_print(
      f"WARN: dl3 prefix read failed archive={archive_path} err={exc}",
      flush=True,
    )
    prefixes = None
  if _file_identity(archive_path) != before:
    return
  with _CACHE_LOCK:
    for (key, _raw), (raw_id, digest) in raw_sha.items():
      if prefixes is None:
        result = _PREFIX_UNREADABLE
      elif prefixes.get((key, int(raw_id[2]))) == digest:
        result = _PREFIX_MATCH
      else:
        result = _PREFIX_MISMATCH
      _PREFIX_CACHE[(before, key, raw_id)] = result
      _PREFIX_CACHE.move_to_end((before, key, raw_id))
    while len(_PREFIX_CACHE) > _PREFIX_CACHE_MAX:
      _PREFIX_CACHE.popitem(last=False)
  log_print(
    f"INFO: dl3 prefix check archive={archive_path} raws={len(raw_sha)} "
    f"tier=T2 elapsed_s={time.monotonic() - started:.1f}",
    flush=True,
  )


def _sha256_file(path: str) -> str | None:
  """
  Return the sha256 of a whole file, or None when it cannot be read.

  Args:
    path (str): File path.

  Returns:
    str | None: Hex digest.

  Examples:
    >>> _sha256_file("/nonexistent/1") is None
    True
  """
  digest = hashlib.sha256()
  try:
    with open(path, "rb") as fh:
      while chunk := fh.read(8 << 20):
        digest.update(chunk)
  except OSError:
    return None
  return digest.hexdigest()


def _run_worker_item(item: tuple[str, str]) -> bool:
  """
  Run one worker item; a prefix pass first takes a seal slot.

  The prefix pass competes with seals, not with ingest: it runs only while
  it holds one of the ``archive_seal_parallel_workers`` slots (under its own
  key, so it never shares or releases a day close's slot). With every slot
  busy the item is queued again and its requests wait. A prefix item leaves
  ``_REBUILD_PENDING`` when its requests are taken, so a request that
  arrives during the pass queues the next one.

  Args:
    item (tuple[str, str]): ``(kind, normalized archive path)``.

  Returns:
    bool: False when the item was queued again for a free slot.

  Examples:
    >>> _run_worker_item(("rebuild", "/nonexistent.tar.zst"))
    True
  """
  from hpcperfstats.dbload.lib.sync_timedb_archive_helpers import (
    release_seal_slot,
    try_claim_seal_slot,
  )

  kind, path = item
  slot = f"{path}#dl3_prefix"
  if kind == "prefix" and not try_claim_seal_slot(slot):
    _REBUILD_QUEUE.put(item)
    return False
  try:
    if kind == "rebuild":
      rebuild_sealed_member_map_sync(path)
    else:
      with _REBUILD_LOCK:
        requests = _PREFIX_REQUESTS.pop(path, {})
        _REBUILD_PENDING.discard(item)
      _serve_prefix_requests(path, requests)
  except Exception as exc:
    log_print(
      f"WARN: sealed_member_map worker crashed item={item} err={exc}",
      flush=True,
    )
  finally:
    if kind == "prefix":
      release_seal_slot(slot)
    with _REBUILD_LOCK:
      _REBUILD_PENDING.discard(item)
  return True


def sealed_map_queue_census_token() -> str:
  """
  Return the census token ``sealed_map_q=<n>`` (worker items queued or running).

  Returns:
    str: The token.

  Examples:
    >>> sealed_map_queue_census_token().startswith("sealed_map_q=")
    True
  """
  with _REBUILD_LOCK:
    return f"sealed_map_q={len(_REBUILD_PENDING)}"


def _rebuild_worker() -> None:
  """
  Drain queued rebuilds and prefix passes one at a time (daemon thread).

  Returns:
    None

  Examples:
    >>> _rebuild_worker  # doctest: +SKIP
  """
  from hpcperfstats.dbload.lib.daemon_telemetry import set_thread_role

  set_thread_role("sealed-map-rebuild", title="sync_timedb.py")
  idle = threading.Event()
  while True:
    if not _run_worker_item(_REBUILD_QUEUE.get()):
      idle.wait(_PREFIX_SLOT_RETRY_S)


SEALED_INTEGRITY_CENSUS_BASENAME = ".sync_timedb_sealed_integrity.json"
SEALED_INTEGRITY_FAILED_RECHECK_S = 86400.0
SEALED_INTEGRITY_INCONCLUSIVE_RETRY_S = 3600.0
_INTEGRITY_INCONCLUSIVE: dict[str, float] = {}
_INTEGRITY_INCONCLUSIVE_LOG_STATE: dict[str, dict[str, float]] = {}


def _load_integrity_census(path: str) -> dict[str, Any]:
  """
  Load the sealed-integrity census (empty when missing or unreadable).

  Args:
    path (str): Census JSON path.

  Returns:
    dict[str, Any]: ``day -> result`` mapping.

  Examples:
    >>> _load_integrity_census("/nonexistent.json")
    {}
  """
  try:
    with open(path, encoding="utf-8") as fh:
      doc = json.load(fh)
  except OSError, ValueError:
    return {}
  return doc if isinstance(doc, dict) else {}


def _note_integrity_snapshot(
  daily_dir: str, names: list[str], census: dict[str, Any]
) -> None:
  """
  Count the sealed archives by integrity result for the census token.

  A day counts as ``ok`` or ``failed`` while its census entry matches the
  live ``.tar.zst`` identity; any other sealed archive is unchecked.

  Args:
    daily_dir (str): Daily archive directory.
    names (list[str]): ``*.tar.zst`` basenames in ``daily_dir``.
    census (dict[str, Any]): Integrity census ``day -> result``.

  Returns:
    None

  Examples:
    >>> _note_integrity_snapshot("/nonexistent", [], {})
    >>> integrity_census_token()
    'integrity=0/0/0/-'
  """
  global _INTEGRITY_SNAPSHOT
  ok = failed = unchecked = 0
  oldest: float | None = None
  for name in names:
    entry = census.get(name.split(".", 1)[0]) or {}
    live = archive_identity(os.path.join(daily_dir, name))
    if live is None:
      continue
    if entry.get("zst_identity") != live:
      unchecked += 1
      continue
    if entry.get("status") == "ok":
      ok += 1
    else:
      failed += 1
    checked = float(entry.get("checked_at") or 0.0)
    oldest = checked if oldest is None else min(oldest, checked)
  now = time.time()
  with _INTEGRITY_LOCK:
    _INTEGRITY_SNAPSHOT = (
      ok,
      failed,
      unchecked,
      None if oldest is None else now - oldest,
      now,
    )


def integrity_census_token() -> str:
  """
  Return ``integrity=<ok>/<failed>/<unchecked>/<oldest_check_age_s>``.

  ``oldest_check_age_s`` is the age of the oldest current check (``-`` with
  none); ``integrity=-`` until the first sweep call.

  Returns:
    str: The census token.

  Examples:
    >>> integrity_census_token().startswith("integrity=")
    True
  """
  with _INTEGRITY_LOCK:
    snap = _INTEGRITY_SNAPSHOT
  if snap is None:
    return "integrity=-"
  ok, failed, unchecked, oldest, taken_at = snap
  age = "-" if oldest is None else str(int(oldest + time.time() - taken_at))
  return f"integrity={ok}/{failed}/{unchecked}/{age}"


def sealed_integrity_sweep_once(
  daily_dir: str,
  *,
  log_fn: Any = log_print,
) -> dict[str, Any] | None:
  """
  Check one sealed daily archive end to end (A18; the routine T2 consumer).

  Oldest unchecked (or changed) ``.tar.zst`` first, then ``failed`` days
  last checked over ``SEALED_INTEGRITY_FAILED_RECHECK_S`` ago, one per call,
  so the cost is bounded per idle reconstruct pass; a day whose last check
  was inconclusive goes behind the others for
  ``SEALED_INTEGRITY_INCONCLUSIVE_RETRY_S``. One full member stream
  (``zstd -d -c | tar tvf``, which verifies every frame checksum); a pass
  refreshes the sealed member map. A failure **never** deletes
  or rewrites the sealed file: it is recorded in
  ``{daily_dir}/.sync_timedb_sealed_integrity.json`` with the readable member
  count, the expected count (from the map when present), whether an open tar
  exists (``action=reseal_from_tar``; day close then reseals, DE-9) or not
  (``action=operator_restore_needed``, tagged ``ACTION_REQUIRED``), and
  logged at ERROR. A check that never judged the stream (a signalled
  child, ``OSError`` including the read-lock ``TimeoutError``,
  ``MemoryError``, an environment errno in stderr, the file gone) is
  inconclusive: no census row, one rate-limited WARN, retried later.

  Args:
    daily_dir (str): Daily archive directory.
    log_fn (Any): Logger callable.

  Returns:
    dict[str, Any] | None: The recorded result (``status=inconclusive`` is
    returned but not recorded), or None when nothing is due.

  Examples:
    >>> sealed_integrity_sweep_once("/nonexistent") is None
    True
  """
  from hpcperfstats.dbload.lib import sync_timedb_archive_helpers as ah

  census_path = os.path.join(daily_dir, SEALED_INTEGRITY_CENSUS_BASENAME)
  census = _load_integrity_census(census_path)
  try:
    names = sorted(n for n in os.listdir(daily_dir) if n.endswith(".tar.zst"))
  except OSError:
    return None
  now, mono = time.time(), time.monotonic()
  due = []
  for name in names:
    day = name.split(".", 1)[0]
    sealed = os.path.join(daily_dir, name)
    live = archive_identity(sealed)
    row = census.get(day) or {}
    fresh = row.get("zst_identity") != live
    stale_failed = (
      row.get("status") == "failed"
      and now - float(row.get("checked_at") or 0.0)
      >= SEALED_INTEGRITY_FAILED_RECHECK_S
    )
    if live is None or not (fresh or stale_failed):
      continue
    deferred = (
      mono - _INTEGRITY_INCONCLUSIVE.get(sealed, -float("inf"))
      < SEALED_INTEGRITY_INCONCLUSIVE_RETRY_S
    )
    due.append((deferred, not fresh, day, sealed, live))
  # Fresh days before rechecks, recently inconclusive days last, then by day.
  for _deferred, _recheck, day, sealed, live in sorted(due)[:1]:
    expected = sealed_members_lookup(sealed, request_rebuild=False)
    # One read: zstd -d -c verifies every frame checksum and a non-zero zstd
    # exit makes the stream unreadable, so a separate zstd -t only doubled
    # the I/O of each multi-TB check.
    readable, members, _dups, err = ah._stream_compressed_archive_members(
      sealed
    )
    if not readable and (
      err is None
      or isinstance(err, (OSError, MemoryError))
      or stderr_reports_environment_error(err)
    ):
      from hpcperfstats.dbload.lib.sync_timedb_archive_members_coord import (
        _rate_limited_day_info_log,
      )

      _INTEGRITY_INCONCLUSIVE[sealed] = time.monotonic()
      _rate_limited_day_info_log(
        _INTEGRITY_INCONCLUSIVE_LOG_STATE,
        day,
        f"WARN: sealed integrity sweep inconclusive path={sealed} "
        f"err={type(err).__name__}: {str(err or '')[:300]!r} "
        "(no census row; retried)",
        interval_s=SEALED_INTEGRITY_INCONCLUSIVE_RETRY_S,
        log_fn=log_print,
      )
      _note_integrity_snapshot(daily_dir, names, census)
      return {"zst_identity": live, "status": "inconclusive"}
    _INTEGRITY_INCONCLUSIVE.pop(sealed, None)
    ok = readable and (expected is None or members == expected)
    tar_path = sealed[: -len(".zst")]
    result = {
      "zst_identity": live,
      "checked_at": time.time(),
      "status": "ok" if ok else "failed",
      "readable_members": len(members or {}),
      "expected_members": None if expected is None else len(expected),
      "tar_present": os.path.isfile(tar_path),
    }
    if ok:
      write_sealed_member_map(
        sealed, dict(members), source="sweep", identity=live
      )
    else:
      result["action"] = (
        "reseal_from_tar"
        if result["tar_present"]
        else "operator_restore_needed"
      )
      tag = (
        action_required_tag("operator_restore_needed")
        if result["action"] == "operator_restore_needed"
        else ""
      )
      log_print(
        f"{tag}ERROR: sealed integrity sweep failed path={sealed} "
        f"readable_members={result['readable_members']} "
        f"expected_members={result['expected_members']} "
        f"action={result['action']} err={str(err or '')[:300]!r} "
        "(file left untouched)",
        flush=True,
      )
    census[day] = result
    tmp = census_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
      json.dump(census, fh, sort_keys=True)
    os.replace(tmp, census_path)
    _note_integrity_snapshot(daily_dir, names, census)
    return result
  _note_integrity_snapshot(daily_dir, names, census)
  return None
